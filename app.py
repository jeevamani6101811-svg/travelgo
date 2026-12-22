"""TravelGo — Unified Cloud-Based Travel Booking Platform (Single-File Flask Backend).

Supports two clearly separated runtime modes:
  - AWS Mode (`TRAVELGO_MODE=aws`): Uses Amazon DynamoDB and Amazon SNS via Boto3's
    default credential provider chain (IAM instance profile on Amazon EC2).
  - Local Demo Mode (`TRAVELGO_MODE=local`): Uses persistent JSON storage in
    `instance/demo_data.json` and locally simulated Amazon SNS notifications.
  - Auto Mode (`TRAVELGO_MODE=auto`, default): Uses AWS Mode when valid IAM/AWS
    credentials and DynamoDB tables are reachable; otherwise starts cleanly in
    Local Demo Mode so the application always runs out of the box.

Optional CLI commands:
  python app.py --init-aws    Create DynamoDB tables and GSIs in AWS
  python app.py --seed-aws    Seed sample travel listings (and env admin) into DynamoDB
  python app.py --reset-demo  Recreate instance/demo_data.json with fresh sample data
"""

from __future__ import annotations

import argparse
import copy
import hmac
import json
import logging
import os
import re
import secrets
import tempfile
import threading
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from functools import wraps
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import boto3
from boto3.dynamodb.conditions import Attr, Key
from botocore.config import Config as BotoConfig
from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError
from dotenv import load_dotenv
from flask import (
    Flask,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

# ---------------------------------------------------------------------------
# Environment & Logging Setup
# ---------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent
INSTANCE_DIR = BASE_DIR / "instance"
DEMO_DATA_PATH = INSTANCE_DIR / "demo_data.json"

load_dotenv(BASE_DIR / ".env")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("travelgo")


# ---------------------------------------------------------------------------
# Configuration (Zero hardcoded AWS credentials)
# ---------------------------------------------------------------------------
class Config:
    """Environment-driven application configuration for TravelGo."""

    APP_NAME = "TravelGo"
    APP_TAGLINE = "Explore the World, Book Your Journey."

    FLASK_ENV = os.environ.get("FLASK_ENV", "development")
    DEBUG = os.environ.get("FLASK_DEBUG", "false").lower() in ("true", "1", "yes")
    SECRET_KEY = os.environ.get("SECRET_KEY", "")
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = os.environ.get("SESSION_COOKIE_SECURE", "false").lower() in (
        "true",
        "1",
        "yes",
    )
    PERMANENT_SESSION_LIFETIME = timedelta(hours=8)
    MAX_CONTENT_LENGTH = 1 * 1024 * 1024  # 1 MB request cap

    # Runtime mode: 'auto' | 'aws' | 'local'
    TRAVELGO_MODE = os.environ.get("TRAVELGO_MODE", "auto").strip().lower()
    DEMO_DATA_FILE = os.environ.get("DEMO_DATA_FILE", str(DEMO_DATA_PATH))

    # Non-secret AWS configuration (credentials come from IAM role / default chain)
    AWS_REGION = os.environ.get("AWS_REGION", "us-east-1")
    DYNAMODB_USERS_TABLE = os.environ.get("DYNAMODB_USERS_TABLE", "TravelGo_Users")
    DYNAMODB_LISTINGS_TABLE = os.environ.get("DYNAMODB_LISTINGS_TABLE", "TravelGo_Listings")
    DYNAMODB_BOOKINGS_TABLE = os.environ.get("DYNAMODB_BOOKINGS_TABLE", "TravelGo_Bookings")
    DYNAMODB_ENDPOINT_URL = os.environ.get("DYNAMODB_ENDPOINT_URL") or None

    SNS_TOPIC_ARN = os.environ.get("SNS_TOPIC_ARN", "").strip()
    SNS_ENDPOINT_URL = os.environ.get("SNS_ENDPOINT_URL") or None

    # Business rules
    SERVICE_FEE_PERCENT = float(os.environ.get("SERVICE_FEE_PERCENT", "5.0"))
    CURRENCY_SYMBOL = os.environ.get("CURRENCY_SYMBOL", "$")
    MAX_PASSENGERS_PER_BOOKING = int(os.environ.get("MAX_PASSENGERS_PER_BOOKING", "10"))
    PORT = int(os.environ.get("PORT", "5000"))

    # Local demo mode sample accounts (used ONLY inside instance/demo_data.json)
    DEMO_USER_EMAIL = "demo@travelgo.local"
    DEMO_ADMIN_EMAIL = "admin@travelgo.local"


VALID_TRAVEL_TYPES = ("bus", "train", "flight", "hotel")

CATEGORY_META: dict[str, dict[str, str]] = {
    "bus": {
        "title": "Bus Booking",
        "subtitle": "Comfortable AC sleepers, luxury coaches, and express intercity buses.",
        "icon": "bi-bus-front-fill",
        "origin_label": "Departure City",
        "dest_label": "Arrival City",
        "unit_label": "Seats",
    },
    "train": {
        "title": "Train Booking",
        "subtitle": "Fast intercity rail, scenic coastal journeys, and high-speed expresses.",
        "icon": "bi-train-front-fill",
        "origin_label": "From Station / City",
        "dest_label": "To Station / City",
        "unit_label": "Passengers",
    },
    "flight": {
        "title": "Flight Booking",
        "subtitle": "Domestic and international airfare across Economy, Premium, and Business.",
        "icon": "bi-airplane-fill",
        "origin_label": "From Airport / City",
        "dest_label": "To Airport / City",
        "unit_label": "Passengers",
    },
    "hotel": {
        "title": "Hotel Booking",
        "subtitle": "Curated waterfront resorts, boutique stays, and downtown business suites.",
        "icon": "bi-building-fill",
        "origin_label": "City",
        "dest_label": "Destination City / Hotel",
        "unit_label": "Rooms",
    },
}

EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")
PHONE_RE = re.compile(r"^[0-9+\-\s()]{7,20}$")


# ---------------------------------------------------------------------------
# Custom Exceptions
# ---------------------------------------------------------------------------
class TravelGoError(Exception):
    """Base application error."""


class DatabaseError(TravelGoError):
    """Raised when DynamoDB or local persistence fails."""


class DuplicateRecordError(TravelGoError):
    """Raised when creating an item with an existing unique key."""


class InsufficientAvailabilityError(TravelGoError):
    """Raised when requested seats/rooms exceed remaining inventory."""


class NotFoundError(TravelGoError):
    """Raised when a requested entity does not exist."""


class InvalidStateError(TravelGoError):
    """Raised when an operation is invalid for the entity's current state."""


# ---------------------------------------------------------------------------
# Helpers & Security Utilities
# ---------------------------------------------------------------------------
def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _to_decimal(value: Any) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(round(float(value), 2)))


def _from_dynamo(obj: Any) -> Any:
    """Recursively convert DynamoDB Decimals to int/float for JSON & Jinja."""
    if isinstance(obj, list):
        return [_from_dynamo(item) for item in obj]
    if isinstance(obj, dict):
        return {k: _from_dynamo(v) for k, v in obj.items()}
    if isinstance(obj, Decimal):
        return int(obj) if obj % 1 == 0 else float(obj)
    return obj


def _to_dynamo(obj: Any) -> Any:
    """Recursively convert floats to Decimal for DynamoDB writes."""
    if isinstance(obj, list):
        return [_to_dynamo(item) for item in obj]
    if isinstance(obj, dict):
        return {k: _to_dynamo(v) for k, v in obj.items()}
    if isinstance(obj, float):
        return _to_decimal(obj)
    return obj


def sanitize_user(user: dict[str, Any] | None) -> dict[str, Any] | None:
    if not user:
        return None
    copy_user = dict(user)
    copy_user.pop("password_hash", None)
    return copy_user


def validate_password(password: str) -> tuple[bool, str]:
    if len(password) < 8:
        return False, "Password must be at least 8 characters long."
    if not re.search(r"[A-Z]", password):
        return False, "Password must include at least one uppercase letter."
    if not re.search(r"[a-z]", password):
        return False, "Password must include at least one lowercase letter."
    if not re.search(r"\d", password):
        return False, "Password must include at least one number."
    if not re.search(r"[^A-Za-z0-9]", password):
        return False, "Password must include at least one special character."
    return True, ""


def is_safe_redirect(target: str | None) -> bool:
    if not target:
        return False
    parsed = urlparse(target)
    return parsed.scheme == "" and parsed.netloc == "" and target.startswith("/")


def generate_csrf_token() -> str:
    if "_csrf_token" not in session:
        session["_csrf_token"] = secrets.token_urlsafe(32)
    return session["_csrf_token"]


def csrf_protect() -> None:
    if request.method not in ("POST", "PUT", "PATCH", "DELETE"):
        return
    # Allow JSON API requests authenticated via same-site session OR explicit CSRF token
    token = (
        request.form.get("csrf_token")
        or request.headers.get("X-CSRFToken")
        or request.headers.get("X-CSRF-Token")
    )
    if request.path.startswith("/api/"):
        expected = session.get("_csrf_token")
        if expected and token and hmac.compare_digest(str(expected), str(token)):
            return
        # If browser session is active on API routes, still require token or JSON same-origin check
        if token and expected:
            abort(400, description="Invalid CSRF token.")
        if not token:
            abort(400, description="Missing CSRF token header (X-CSRFToken).")
        return

    expected = session.get("_csrf_token")
    if not expected or not token or not hmac.compare_digest(str(expected), str(token)):
        abort(400, description="Invalid or missing CSRF token. Please refresh the page and try again.")


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("user_email"):
            if request.path.startswith("/api/"):
                return jsonify({"ok": False, "error": "Authentication required."}), 401
            flash("Please log in to continue.", "info")
            return redirect(url_for("login", next=request.full_path))
        return view(*args, **kwargs)

    return wrapped


def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("user_email"):
            if request.path.startswith("/api/"):
                return jsonify({"ok": False, "error": "Administrator authentication required."}), 401
            flash("Administrator login required.", "info")
            return redirect(url_for("admin_login"))
        if session.get("user_role") != "admin":
            if request.path.startswith("/api/"):
                return jsonify({"ok": False, "error": "Forbidden: administrator access required."}), 403
            flash("You do not have permission to access the admin area.", "danger")
            return redirect(url_for("index"))
        return view(*args, **kwargs)

    return wrapped


def calculate_fare(unit_price: float, passengers: int, service_fee_percent: float) -> dict[str, float]:
    subtotal = round(float(unit_price) * int(passengers), 2)
    fee = round(subtotal * (float(service_fee_percent) / 100.0), 2)
    total = round(subtotal + fee, 2)
    return {
        "unit_price": round(float(unit_price), 2),
        "passengers": int(passengers),
        "subtotal": subtotal,
        "fee": fee,
        "total": total,
    }


def _generate_booking_id() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    suffix = secrets.token_hex(3).upper()
    return f"TG-{stamp}-{suffix}"


def _filter_and_sort_listings(
    items: list[dict[str, Any]],
    *,
    travel_type: str | None = None,
    origin: str | None = None,
    destination: str | None = None,
    departure_date: str | None = None,
    passengers: int = 1,
    max_price: float | None = None,
    sort_by: str = "price_asc",
    include_inactive: bool = False,
) -> list[dict[str, Any]]:
    norm_type = (travel_type or "").strip().lower()
    origin_q = (origin or "").strip().lower()
    dest_q = (destination or "").strip().lower()
    dep_q = (departure_date or "").strip()

    results = []
    for raw in items:
        item = copy.deepcopy(raw)
        if not include_inactive and item.get("status", "active") != "active":
            continue
        if norm_type and norm_type != "all" and item.get("travel_type") != norm_type:
            continue
        if origin_q and item.get("travel_type") != "hotel":
            if origin_q not in str(item.get("origin", "")).lower():
                continue
        if dest_q:
            haystack = (
                f"{item.get('destination', '')} {item.get('title', '')} "
                f"{item.get('provider_name', '')} {item.get('origin', '')}"
            ).lower()
            if dest_q not in haystack:
                continue
        if passengers and int(item.get("available_seats", 0)) < int(passengers):
            continue
        if max_price is not None and float(item.get("price", 0)) > float(max_price):
            continue
        if dep_q:
            item["exact_date_match"] = item.get("departure_date", "") == dep_q
        else:
            item["exact_date_match"] = False
        results.append(item)

    if sort_by == "price_desc":
        results.sort(key=lambda x: float(x.get("price", 0)), reverse=True)
    elif sort_by == "rating_desc":
        results.sort(key=lambda x: float(x.get("rating", 0)), reverse=True)
    elif sort_by == "date_asc":
        results.sort(key=lambda x: (str(x.get("departure_date", "")), float(x.get("price", 0))))
    else:
        results.sort(key=lambda x: (not x.get("exact_date_match", False), float(x.get("price", 0))))
    return results


def _compute_stats(
    users: list[dict[str, Any]],
    listings: list[dict[str, Any]],
    bookings: list[dict[str, Any]],
) -> dict[str, Any]:
    confirmed = [b for b in bookings if b.get("status") == "CONFIRMED"]
    cancelled = [b for b in bookings if b.get("status") == "CANCELLED"]
    revenue = round(sum(float(b.get("total_price", 0)) for b in confirmed), 2)
    by_type = {t: 0 for t in VALID_TRAVEL_TYPES}
    for b in confirmed:
        t = b.get("travel_type", "")
        if t in by_type:
            by_type[t] += 1
    listings_by_type = {t: 0 for t in VALID_TRAVEL_TYPES}
    active_listings = 0
    for item in listings:
        if item.get("status", "active") == "active":
            active_listings += 1
            t = item.get("travel_type", "")
            if t in listings_by_type:
                listings_by_type[t] += 1
    return {
        "total_users": len(users),
        "total_bookings": len(bookings),
        "confirmed_bookings": len(confirmed),
        "cancelled_bookings": len(cancelled),
        "total_revenue": revenue,
        "by_type": by_type,
        "listings_by_type": listings_by_type,
        "active_listings": active_listings,
        "total_listings": len(listings),
    }


def _parse_listing_payload(data: dict[str, Any], *, is_update: bool = False, existing_id: str | None = None) -> dict[str, Any]:
    travel_type = str(data.get("travel_type", "")).strip().lower()
    if travel_type not in VALID_TRAVEL_TYPES:
        raise ValueError("Travel type must be one of: bus, train, flight, hotel.")

    provider_name = str(data.get("provider_name", "")).strip()
    title = str(data.get("title", "")).strip()
    origin = str(data.get("origin", "")).strip()
    destination = str(data.get("destination", "")).strip()
    departure_date = str(data.get("departure_date", "")).strip()
    departure_time = str(data.get("departure_time", "09:00")).strip()
    arrival_time = str(data.get("arrival_time", "12:00")).strip()
    duration = str(data.get("duration", "")).strip() or ("1 Night" if travel_type == "hotel" else "3h 00m")
    seat_class = str(data.get("seat_class", "Standard")).strip() or "Standard"
    description = str(data.get("description", "")).strip()
    raw_amenities = data.get("amenities", "")
    if isinstance(raw_amenities, list):
        amenities = [str(a).strip() for a in raw_amenities if str(a).strip()]
    else:
        amenities = [a.strip() for a in str(raw_amenities).split(",") if a.strip()]

    price = float(data.get("price", 0))
    total_capacity = int(data.get("total_capacity", 0))
    available_seats = int(data.get("available_seats", total_capacity))
    rating = float(data.get("rating", 4.5))
    status = str(data.get("status", "active")).strip().lower()
    if status not in ("active", "inactive"):
        status = "active"

    if not provider_name or not title or not destination or not departure_date:
        raise ValueError("Provider name, title, destination, and departure date are required.")
    if travel_type != "hotel" and not origin:
        raise ValueError("Origin city is required for bus, train, and flight listings.")
    if price <= 0 or total_capacity <= 0 or available_seats < 0 or available_seats > total_capacity:
        raise ValueError("Price and capacity must be positive, and available seats cannot exceed capacity.")
    if not (1.0 <= rating <= 5.0):
        raise ValueError("Rating must be between 1.0 and 5.0.")

    listing_id = (existing_id or str(data.get("listing_id", "")).strip().upper())
    if not listing_id:
        prefix = {"flight": "FLT", "train": "TRN", "bus": "BUS", "hotel": "HTL"}[travel_type]
        listing_id = f"{prefix}-{secrets.randbelow(900) + 100}"

    return {
        "listing_id": listing_id,
        "travel_type": travel_type,
        "provider_name": provider_name,
        "title": title,
        "origin": destination if travel_type == "hotel" else origin,
        "destination": destination,
        "departure_date": departure_date,
        "departure_time": departure_time,
        "arrival_time": arrival_time,
        "duration": duration,
        "seat_class": seat_class,
        "price": round(price, 2),
        "total_capacity": total_capacity,
        "available_seats": available_seats,
        "amenities": amenities,
        "rating": round(rating, 1),
        "status": status,
        "description": description,
    }


def build_default_seed_data() -> dict[str, Any]:
    """Generate realistic TravelGo listings, demo accounts, bookings, and SNS logs."""
    today = date.today()
    d = lambda offset: (today + timedelta(days=offset)).isoformat()
    now_iso = utc_now_iso()

    listings = [
        # Flights
        {
            "listing_id": "FLT-301",
            "travel_type": "flight",
            "provider_name": "SkyLine Airways",
            "title": "SL-402 Direct Express",
            "origin": "New York",
            "destination": "London",
            "departure_date": d(3),
            "departure_time": "09:15",
            "arrival_time": "21:20",
            "duration": "7h 05m",
            "seat_class": "Economy",
            "price": 489.00,
            "total_capacity": 180,
            "available_seats": 42,
            "amenities": ["In-flight Wi-Fi", "Meals Included", "USB Power", "Carry-on Bag"],
            "rating": 4.7,
            "status": "active",
            "description": "Nonstop transatlantic service aboard a modern Boeing 787 Dreamliner with generous legroom.",
        },
        {
            "listing_id": "FLT-302",
            "travel_type": "flight",
            "provider_name": "AeroNova",
            "title": "AN-118 Business Nonstop",
            "origin": "New York",
            "destination": "London",
            "departure_date": d(4),
            "departure_time": "18:40",
            "arrival_time": "06:35",
            "duration": "6h 55m",
            "seat_class": "Business",
            "price": 1249.00,
            "total_capacity": 40,
            "available_seats": 11,
            "amenities": ["Lie-Flat Seat", "Lounge Access", "Priority Boarding", "Gourmet Dining"],
            "rating": 4.9,
            "status": "active",
            "description": "Overnight business class experience with private suites and full airport lounge privileges.",
        },
        {
            "listing_id": "FLT-303",
            "travel_type": "flight",
            "provider_name": "BlueHorizon Air",
            "title": "BH-214 Pacific Runner",
            "origin": "San Francisco",
            "destination": "Tokyo",
            "departure_date": d(6),
            "departure_time": "11:30",
            "arrival_time": "15:50",
            "duration": "11h 20m",
            "seat_class": "Premium Economy",
            "price": 825.00,
            "total_capacity": 60,
            "available_seats": 19,
            "amenities": ["Extra Legroom", "Hot Meals", "2 Checked Bags", "Entertainment Screen"],
            "rating": 4.6,
            "status": "active",
            "description": "Direct transpacific flight with extra recline seating and curated Japanese and Western dining.",
        },
        {
            "listing_id": "FLT-304",
            "travel_type": "flight",
            "provider_name": "SkyLine Airways",
            "title": "SL-708 Coastal Jet",
            "origin": "New York",
            "destination": "Miami",
            "departure_date": d(5),
            "departure_time": "07:45",
            "arrival_time": "10:55",
            "duration": "3h 10m",
            "seat_class": "Economy",
            "price": 179.00,
            "total_capacity": 160,
            "available_seats": 54,
            "amenities": ["Free Snacks", "In-flight Wi-Fi", "Overhead Bin"],
            "rating": 4.4,
            "status": "active",
            "description": "Fast morning departure from JFK directly into Miami International Airport.",
        },
        {
            "listing_id": "FLT-305",
            "travel_type": "flight",
            "provider_name": "Meridian Air",
            "title": "MA-512 Sunbelt Express",
            "origin": "Chicago",
            "destination": "Los Angeles",
            "departure_date": d(7),
            "departure_time": "13:00",
            "arrival_time": "15:35",
            "duration": "4h 35m",
            "seat_class": "Economy",
            "price": 215.00,
            "total_capacity": 150,
            "available_seats": 38,
            "amenities": ["Streaming TV", "Complimentary Drink", "Power Outlet"],
            "rating": 4.5,
            "status": "active",
            "description": "Afternoon nonstop service connecting Chicago O'Hare and LAX with on-time reliability.",
        },
        # Trains
        {
            "listing_id": "TRN-201",
            "travel_type": "train",
            "provider_name": "Atlantic Rail",
            "title": "Acela High-Speed #2154",
            "origin": "New York",
            "destination": "Washington DC",
            "departure_date": d(3),
            "departure_time": "08:00",
            "arrival_time": "10:52",
            "duration": "2h 52m",
            "seat_class": "Business",
            "price": 124.00,
            "total_capacity": 120,
            "available_seats": 34,
            "amenities": ["High-Speed Wi-Fi", "Cafe Car", "Power Outlets", "Quiet Coach"],
            "rating": 4.8,
            "status": "active",
            "description": "Express downtown-to-downtown rail link with spacious assigned seating and zero airport hassle.",
        },
        {
            "listing_id": "TRN-202",
            "travel_type": "train",
            "provider_name": "EuroSwift Rail",
            "title": "Channel Express ES-901",
            "origin": "London",
            "destination": "Paris",
            "departure_date": d(4),
            "departure_time": "10:31",
            "arrival_time": "13:47",
            "duration": "2h 16m",
            "seat_class": "Standard Premier",
            "price": 165.00,
            "total_capacity": 200,
            "available_seats": 48,
            "amenities": ["Light Meal", "Wi-Fi", "2 Large Bags", "City Center Arrival"],
            "rating": 4.9,
            "status": "active",
            "description": "High-speed rail beneath the English Channel arriving directly at Paris Gare du Nord.",
        },
        {
            "listing_id": "TRN-203",
            "travel_type": "train",
            "provider_name": "Continental Express",
            "title": "Northeast Regional #171",
            "origin": "Boston",
            "destination": "New York",
            "departure_date": d(5),
            "departure_time": "09:10",
            "arrival_time": "13:20",
            "duration": "4h 10m",
            "seat_class": "Coach",
            "price": 68.00,
            "total_capacity": 180,
            "available_seats": 62,
            "amenities": ["Reclining Seats", "Free Wi-Fi", "Bistro Car"],
            "rating": 4.3,
            "status": "active",
            "description": "Scenic coastal route running from Boston South Station to New York Penn Station.",
        },
        {
            "listing_id": "TRN-204",
            "travel_type": "train",
            "provider_name": "Pacific Vista Rail",
            "title": "Coast Starlight #14",
            "origin": "San Francisco",
            "destination": "Los Angeles",
            "departure_date": d(7),
            "departure_time": "08:25",
            "arrival_time": "18:45",
            "duration": "10h 20m",
            "seat_class": "Observation Coach",
            "price": 89.00,
            "total_capacity": 140,
            "available_seats": 29,
            "amenities": ["Observation Lounge", "Dining Car", "Panoramic Windows"],
            "rating": 4.7,
            "status": "active",
            "description": "Breathtaking coastal rail journey hugging California cliffs with panoramic lounge seating.",
        },
        # Buses
        {
            "listing_id": "BUS-101",
            "travel_type": "bus",
            "provider_name": "BlueCoach Express",
            "title": "Executive Sleeper Coach",
            "origin": "New York",
            "destination": "Boston",
            "departure_date": d(3),
            "departure_time": "07:30",
            "arrival_time": "11:45",
            "duration": "4h 15m",
            "seat_class": "Luxury AC",
            "price": 34.00,
            "total_capacity": 48,
            "available_seats": 21,
            "amenities": ["Free Wi-Fi", "USB Charging", "Leather Seats", "Onboard Restroom"],
            "rating": 4.5,
            "status": "active",
            "description": "Direct luxury highway coach with wide 2+1 seating and real-time GPS arrival tracking.",
        },
        {
            "listing_id": "BUS-102",
            "travel_type": "bus",
            "provider_name": "MetroLink Coaches",
            "title": "Capital Flyer Direct",
            "origin": "New York",
            "destination": "Washington DC",
            "departure_date": d(4),
            "departure_time": "12:00",
            "arrival_time": "16:20",
            "duration": "4h 20m",
            "seat_class": "Standard AC",
            "price": 28.00,
            "total_capacity": 52,
            "available_seats": 31,
            "amenities": ["AC", "Wi-Fi", "Power Outlets", "Luggage Allowance"],
            "rating": 4.2,
            "status": "active",
            "description": "Affordable express coach departing Midtown Manhattan straight to Union Station.",
        },
        {
            "listing_id": "BUS-103",
            "travel_type": "bus",
            "provider_name": "GoldenGate Shuttle",
            "title": "Overnight Star Sleeper",
            "origin": "San Francisco",
            "destination": "Los Angeles",
            "departure_date": d(6),
            "departure_time": "22:30",
            "arrival_time": "06:15",
            "duration": "7h 45m",
            "seat_class": "Sleeper Cabin",
            "price": 59.00,
            "total_capacity": 32,
            "available_seats": 14,
            "amenities": ["Privacy Pods", "Blanket & Pillow", "Wi-Fi", "Bottled Water"],
            "rating": 4.7,
            "status": "active",
            "description": "Overnight boutique sleeper coach designed for restful travel between SF and LA.",
        },
        {
            "listing_id": "BUS-104",
            "travel_type": "bus",
            "provider_name": "SunRoute Travels",
            "title": "Sunshine Express 204",
            "origin": "Orlando",
            "destination": "Miami",
            "departure_date": d(5),
            "departure_time": "09:00",
            "arrival_time": "13:05",
            "duration": "4h 05m",
            "seat_class": "Premium AC",
            "price": 31.00,
            "total_capacity": 44,
            "available_seats": 18,
            "amenities": ["Extra Legroom", "Wi-Fi", "Refreshments", "USB Ports"],
            "rating": 4.4,
            "status": "active",
            "description": "Smooth intercity coach ride with reserved window and aisle seat options.",
        },
        # Hotels
        {
            "listing_id": "HTL-401",
            "travel_type": "hotel",
            "provider_name": "Grand Meridian Hotels",
            "title": "The Meridian Waterfront Suite",
            "origin": "London",
            "destination": "London",
            "departure_date": d(3),
            "departure_time": "15:00",
            "arrival_time": "11:00",
            "duration": "1 Night",
            "seat_class": "Deluxe King Room",
            "price": 229.00,
            "total_capacity": 30,
            "available_seats": 9,
            "amenities": ["Free Breakfast", "Thames View", "Spa & Pool", "High-Speed Wi-Fi"],
            "rating": 4.8,
            "status": "active",
            "description": "Contemporary riverside 5-star stay minutes from Westminster, Tower Bridge, and the Underground.",
        },
        {
            "listing_id": "HTL-402",
            "travel_type": "hotel",
            "provider_name": "Azure Bay Resorts",
            "title": "Oceanfront Palm Resort",
            "origin": "Miami",
            "destination": "Miami",
            "departure_date": d(5),
            "departure_time": "15:00",
            "arrival_time": "11:00",
            "duration": "1 Night",
            "seat_class": "Ocean View Queen",
            "price": 195.00,
            "total_capacity": 45,
            "available_seats": 16,
            "amenities": ["Private Beach", "Infinity Pool", "Fitness Center", "Free Wi-Fi"],
            "rating": 4.7,
            "status": "active",
            "description": "Sun-drenched beachfront sanctuary along Miami Beach with heated pool and rooftop terrace.",
        },
        {
            "listing_id": "HTL-403",
            "travel_type": "hotel",
            "provider_name": "Skyline Urban Stays",
            "title": "Midtown Central Grand Hotel",
            "origin": "New York",
            "destination": "New York",
            "departure_date": d(4),
            "departure_time": "15:00",
            "arrival_time": "11:00",
            "duration": "1 Night",
            "seat_class": "Executive Double",
            "price": 269.00,
            "total_capacity": 50,
            "available_seats": 12,
            "amenities": ["City Skyline View", "24/7 Concierge", "Gym", "Rooftop Bar"],
            "rating": 4.6,
            "status": "active",
            "description": "Elegant Manhattan base steps from Bryant Park, Fifth Avenue, and Grand Central Terminal.",
        },
        {
            "listing_id": "HTL-404",
            "travel_type": "hotel",
            "provider_name": "Sakura Hospitality",
            "title": "Shinjuku Horizon Hotel",
            "origin": "Tokyo",
            "destination": "Tokyo",
            "departure_date": d(6),
            "departure_time": "15:00",
            "arrival_time": "11:00",
            "duration": "1 Night",
            "seat_class": "Superior Twin Room",
            "price": 178.00,
            "total_capacity": 40,
            "available_seats": 15,
            "amenities": ["Onsen Bath", "Breakfast Buffet", "Airport Shuttle", "Free Wi-Fi"],
            "rating": 4.9,
            "status": "active",
            "description": "Serene modern retreat overlooking central Tokyo with authentic Japanese soaking baths.",
        },
        {
            "listing_id": "HTL-405",
            "travel_type": "hotel",
            "provider_name": "Seine Boutique Collection",
            "title": "Hotel Lumiere Saint-Germain",
            "origin": "Paris",
            "destination": "Paris",
            "departure_date": d(4),
            "departure_time": "14:00",
            "arrival_time": "11:00",
            "duration": "1 Night",
            "seat_class": "Classic Balcony Room",
            "price": 245.00,
            "total_capacity": 25,
            "available_seats": 7,
            "amenities": ["Balcony View", "Artisan Breakfast", "Free Wi-Fi", "Concierge"],
            "rating": 4.8,
            "status": "active",
            "description": "Charming Left Bank boutique hotel within walking distance of the Louvre and Jardin du Luxembourg.",
        },
    ]

    users = [
        {
            "email": Config.DEMO_USER_EMAIL,
            "full_name": "Alex Rivera",
            "phone": "+1 555 204 8819",
            "password_hash": generate_password_hash("TravelGo@2026"),
            "role": "user",
            "sns_status": "simulated",
            "sns_subscription_arn": "arn:aws:sns:local-demo:000000000000:TravelGo-Notifications:demo-user",
            "created_at": (datetime.now(timezone.utc) - timedelta(days=12)).isoformat(),
            "updated_at": now_iso,
        },
        {
            "email": Config.DEMO_ADMIN_EMAIL,
            "full_name": "TravelGo Administrator",
            "phone": "+1 555 010 9900",
            "password_hash": generate_password_hash("AdminGo@2026"),
            "role": "admin",
            "sns_status": "simulated",
            "sns_subscription_arn": "arn:aws:sns:local-demo:000000000000:TravelGo-Notifications:demo-admin",
            "created_at": (datetime.now(timezone.utc) - timedelta(days=30)).isoformat(),
            "updated_at": now_iso,
        },
    ]

    bookings = [
        {
            "booking_id": f"TG-{today.strftime('%Y%m%d')}-DEMO01",
            "user_email": Config.DEMO_USER_EMAIL,
            "listing_id": "FLT-301",
            "travel_type": "flight",
            "provider_name": "SkyLine Airways",
            "title": "SL-402 Direct Express",
            "origin": "New York",
            "destination": "London",
            "seat_class": "Economy",
            "travel_date": d(3),
            "return_date": d(10),
            "departure_time": "09:15",
            "arrival_time": "21:20",
            "duration": "7h 05m",
            "passengers": 1,
            "passenger_name": "Alex Rivera",
            "passenger_email": Config.DEMO_USER_EMAIL,
            "passenger_phone": "+1 555 204 8819",
            "special_requests": "Window seat preferred",
            "unit_price": 489.00,
            "subtotal": 489.00,
            "taxes_and_fees": 24.45,
            "total_price": 513.45,
            "status": "CONFIRMED",
            "sns_notification_status": "simulated",
            "created_at": (datetime.now(timezone.utc) - timedelta(days=2)).isoformat(),
            "updated_at": (datetime.now(timezone.utc) - timedelta(days=2)).isoformat(),
        },
        {
            "booking_id": f"TG-{today.strftime('%Y%m%d')}-DEMO02",
            "user_email": Config.DEMO_USER_EMAIL,
            "listing_id": "HTL-401",
            "travel_type": "hotel",
            "provider_name": "Grand Meridian Hotels",
            "title": "The Meridian Waterfront Suite",
            "origin": "London",
            "destination": "London",
            "seat_class": "Deluxe King Room",
            "travel_date": d(3),
            "return_date": d(6),
            "departure_time": "15:00",
            "arrival_time": "11:00",
            "duration": "1 Night",
            "passengers": 1,
            "passenger_name": "Alex Rivera",
            "passenger_email": Config.DEMO_USER_EMAIL,
            "passenger_phone": "+1 555 204 8819",
            "special_requests": "High floor riverside view",
            "unit_price": 229.00,
            "subtotal": 229.00,
            "taxes_and_fees": 11.45,
            "total_price": 240.45,
            "status": "CONFIRMED",
            "sns_notification_status": "simulated",
            "created_at": (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(),
            "updated_at": (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(),
        },
        {
            "booking_id": f"TG-{today.strftime('%Y%m%d')}-DEMO03",
            "user_email": Config.DEMO_USER_EMAIL,
            "listing_id": "BUS-101",
            "travel_type": "bus",
            "provider_name": "BlueCoach Express",
            "title": "Executive Sleeper Coach",
            "origin": "New York",
            "destination": "Boston",
            "seat_class": "Luxury AC",
            "travel_date": d(3),
            "return_date": "",
            "departure_time": "07:30",
            "arrival_time": "11:45",
            "duration": "4h 15m",
            "passengers": 2,
            "passenger_name": "Alex Rivera",
            "passenger_email": Config.DEMO_USER_EMAIL,
            "passenger_phone": "+1 555 204 8819",
            "special_requests": "",
            "unit_price": 34.00,
            "subtotal": 68.00,
            "taxes_and_fees": 3.40,
            "total_price": 71.40,
            "status": "CANCELLED",
            "sns_notification_status": "simulated",
            "created_at": (datetime.now(timezone.utc) - timedelta(days=4)).isoformat(),
            "updated_at": (datetime.now(timezone.utc) - timedelta(days=3)).isoformat(),
        },
    ]

    notifications = [
        {
            "notification_id": "local-sns-seed-001",
            "event_type": "USER_REGISTERED",
            "recipient_email": Config.DEMO_USER_EMAIL,
            "subject": "Welcome to TravelGo!",
            "message": "Hi Alex Rivera, welcome to TravelGo! Your traveler account is ready for flight, train, bus, and hotel bookings.",
            "status": "simulated",
            "channel": "SNS (Local Simulation)",
            "created_at": (datetime.now(timezone.utc) - timedelta(days=12)).isoformat(),
        },
        {
            "notification_id": "local-sns-seed-002",
            "event_type": "BOOKING_CONFIRMED",
            "recipient_email": Config.DEMO_USER_EMAIL,
            "subject": f"TravelGo Booking Confirmed: {bookings[0]['booking_id']}",
            "message": f"Booking {bookings[0]['booking_id']} confirmed for SL-402 Direct Express (New York → London) on {d(3)}. Total: $513.45.",
            "status": "simulated",
            "channel": "SNS (Local Simulation)",
            "created_at": (datetime.now(timezone.utc) - timedelta(days=2)).isoformat(),
        },
        {
            "notification_id": "local-sns-seed-003",
            "event_type": "BOOKING_CONFIRMED",
            "recipient_email": Config.DEMO_USER_EMAIL,
            "subject": f"TravelGo Booking Confirmed: {bookings[1]['booking_id']}",
            "message": f"Booking {bookings[1]['booking_id']} confirmed for The Meridian Waterfront Suite (London) check-in {d(3)}. Total: $240.45.",
            "status": "simulated",
            "channel": "SNS (Local Simulation)",
            "created_at": (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(),
        },
        {
            "notification_id": "local-sns-seed-004",
            "event_type": "BOOKING_CANCELLED",
            "recipient_email": Config.DEMO_USER_EMAIL,
            "subject": f"TravelGo Booking Cancelled: {bookings[2]['booking_id']}",
            "message": f"Booking {bookings[2]['booking_id']} for Executive Sleeper Coach (New York → Boston) has been cancelled and 2 seats were restored.",
            "status": "simulated",
            "channel": "SNS (Local Simulation)",
            "created_at": (datetime.now(timezone.utc) - timedelta(days=3)).isoformat(),
        },
    ]

    return {
        "meta": {
            "app": "TravelGo",
            "storage_mode": "local_demo_json",
            "initialized_at": now_iso,
        },
        "users": users,
        "listings": listings,
        "bookings": bookings,
        "notifications": notifications,
    }


# ---------------------------------------------------------------------------
# Local Demo Database Service (Persistent JSON in instance/demo_data.json)
# ---------------------------------------------------------------------------
class LocalDemoDBService:
    """Thread-safe persistent JSON datastore mirroring DynamoDB operations."""

    mode = "local"

    def __init__(self, data_path: str | Path = DEMO_DATA_PATH):
        self.data_path = Path(data_path)
        self._lock = threading.RLock()
        self.ensure_initialized()

    def ensure_initialized(self, *, force_reset: bool = False) -> None:
        with self._lock:
            self.data_path.parent.mkdir(parents=True, exist_ok=True)
            if force_reset or not self.data_path.exists():
                self._write_unlocked(build_default_seed_data())
                logger.info("Initialized local demo database at %s", self.data_path)
            else:
                try:
                    data = self._read_unlocked()
                    for key in ("users", "listings", "bookings", "notifications"):
                        if key not in data:
                            data[key] = []
                    self._write_unlocked(data)
                except Exception as exc:
                    logger.warning("Repairing unreadable demo JSON (%s); recreating defaults.", exc)
                    self._write_unlocked(build_default_seed_data())

    def _read_unlocked(self) -> dict[str, Any]:
        with self.data_path.open("r", encoding="utf-8") as fh:
            return json.load(fh)

    def _write_unlocked(self, data: dict[str, Any]) -> None:
        self.data_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(prefix="travelgo_", suffix=".tmp", dir=str(self.data_path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as tmp:
                json.dump(data, tmp, indent=2)
                tmp.flush()
                os.fsync(tmp.fileno())
            os.replace(tmp_path, self.data_path)
        except Exception:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
            raise

    # ---- Users ----
    def get_user(self, email: str) -> dict[str, Any] | None:
        email = email.strip().lower()
        with self._lock:
            data = self._read_unlocked()
            for u in data["users"]:
                if u["email"].lower() == email:
                    return copy.deepcopy(u)
            return None

    def create_user(
        self,
        *,
        email: str,
        full_name: str,
        phone: str,
        password_hash: str,
        role: str = "user",
        sns_status: str = "simulated",
        sns_subscription_arn: str = "",
    ) -> dict[str, Any]:
        email = email.strip().lower()
        now = utc_now_iso()
        with self._lock:
            data = self._read_unlocked()
            if any(u["email"].lower() == email for u in data["users"]):
                raise DuplicateRecordError("An account with this email already exists.")
            user = {
                "email": email,
                "full_name": full_name.strip(),
                "phone": phone.strip(),
                "password_hash": password_hash,
                "role": role,
                "sns_status": sns_status,
                "sns_subscription_arn": sns_subscription_arn,
                "created_at": now,
                "updated_at": now,
            }
            data["users"].append(user)
            self._write_unlocked(data)
            return copy.deepcopy(user)

    def update_user_profile(self, email: str, *, full_name: str, phone: str) -> dict[str, Any]:
        email = email.strip().lower()
        with self._lock:
            data = self._read_unlocked()
            for u in data["users"]:
                if u["email"].lower() == email:
                    u["full_name"] = full_name.strip()
                    u["phone"] = phone.strip()
                    u["updated_at"] = utc_now_iso()
                    self._write_unlocked(data)
                    return copy.deepcopy(u)
            raise NotFoundError("User not found.")

    def update_user_password(self, email: str, password_hash: str) -> None:
        email = email.strip().lower()
        with self._lock:
            data = self._read_unlocked()
            for u in data["users"]:
                if u["email"].lower() == email:
                    u["password_hash"] = password_hash
                    u["updated_at"] = utc_now_iso()
                    self._write_unlocked(data)
                    return
            raise NotFoundError("User not found.")

    def update_user_sns(self, email: str, *, status: str, subscription_arn: str = "") -> None:
        email = email.strip().lower()
        with self._lock:
            data = self._read_unlocked()
            for u in data["users"]:
                if u["email"].lower() == email:
                    u["sns_status"] = status
                    if subscription_arn:
                        u["sns_subscription_arn"] = subscription_arn
                    u["updated_at"] = utc_now_iso()
                    self._write_unlocked(data)
                    return

    def list_users(self) -> list[dict[str, Any]]:
        with self._lock:
            data = self._read_unlocked()
            users = [copy.deepcopy(u) for u in data["users"]]
            users.sort(key=lambda x: x.get("created_at", ""), reverse=True)
            return users

    # ---- Listings ----
    def get_listing(self, listing_id: str) -> dict[str, Any] | None:
        lid = listing_id.strip().upper()
        with self._lock:
            data = self._read_unlocked()
            for item in data["listings"]:
                if item["listing_id"].upper() == lid:
                    return copy.deepcopy(item)
            return None

    def list_listings(self, *, travel_type: str | None = None, include_inactive: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            data = self._read_unlocked()
            return _filter_and_sort_listings(
                data["listings"],
                travel_type=travel_type,
                include_inactive=include_inactive,
            )

    def search_listings(
        self,
        *,
        travel_type: str | None = None,
        origin: str | None = None,
        destination: str | None = None,
        departure_date: str | None = None,
        passengers: int = 1,
        max_price: float | None = None,
        sort_by: str = "price_asc",
    ) -> list[dict[str, Any]]:
        with self._lock:
            data = self._read_unlocked()
            return _filter_and_sort_listings(
                data["listings"],
                travel_type=travel_type,
                origin=origin,
                destination=destination,
                departure_date=departure_date,
                passengers=passengers,
                max_price=max_price,
                sort_by=sort_by,
            )

    def upsert_listing(self, payload: dict[str, Any]) -> dict[str, Any]:
        item = copy.deepcopy(payload)
        now = utc_now_iso()
        with self._lock:
            data = self._read_unlocked()
            for idx, existing in enumerate(data["listings"]):
                if existing["listing_id"].upper() == item["listing_id"].upper():
                    item["created_at"] = existing.get("created_at", now)
                    item["updated_at"] = now
                    data["listings"][idx] = item
                    self._write_unlocked(data)
                    return copy.deepcopy(item)
            item["created_at"] = now
            item["updated_at"] = now
            data["listings"].append(item)
            self._write_unlocked(data)
            return copy.deepcopy(item)

    def toggle_listing_status(self, listing_id: str) -> dict[str, Any]:
        lid = listing_id.strip().upper()
        with self._lock:
            data = self._read_unlocked()
            for item in data["listings"]:
                if item["listing_id"].upper() == lid:
                    item["status"] = "inactive" if item.get("status", "active") == "active" else "active"
                    item["updated_at"] = utc_now_iso()
                    self._write_unlocked(data)
                    return copy.deepcopy(item)
            raise NotFoundError("Listing not found.")

    def delete_listing(self, listing_id: str) -> None:
        lid = listing_id.strip().upper()
        with self._lock:
            data = self._read_unlocked()
            before = len(data["listings"])
            data["listings"] = [i for i in data["listings"] if i["listing_id"].upper() != lid]
            if len(data["listings"]) == before:
                raise NotFoundError("Listing not found.")
            self._write_unlocked(data)

    # ---- Bookings ----
    def create_booking_atomic(
        self,
        *,
        user_email: str,
        listing_id: str,
        passenger_name: str,
        passenger_email: str,
        passenger_phone: str,
        travel_date: str,
        return_date: str = "",
        passengers: int = 1,
        special_requests: str = "",
        service_fee_percent: float = 5.0,
    ) -> dict[str, Any]:
        lid = listing_id.strip().upper()
        qty = int(passengers)
        now = utc_now_iso()
        with self._lock:
            data = self._read_unlocked()
            target = next((i for i in data["listings"] if i["listing_id"].upper() == lid), None)
            if not target:
                raise NotFoundError("Selected travel listing no longer exists.")
            if target.get("status", "active") != "active":
                raise InvalidStateError("This travel option is currently unavailable for booking.")
            if int(target.get("available_seats", 0)) < qty:
                raise InsufficientAvailabilityError(
                    f"Only {target.get('available_seats', 0)} seat(s)/room(s) remaining for this listing."
                )

            target["available_seats"] = int(target["available_seats"]) - qty
            target["updated_at"] = now

            fare = calculate_fare(float(target["price"]), qty, service_fee_percent)
            booking = {
                "booking_id": _generate_booking_id(),
                "user_email": user_email.strip().lower(),
                "listing_id": target["listing_id"],
                "travel_type": target["travel_type"],
                "provider_name": target["provider_name"],
                "title": target["title"],
                "origin": target["origin"],
                "destination": target["destination"],
                "seat_class": target.get("seat_class", "Standard"),
                "travel_date": travel_date,
                "return_date": return_date,
                "departure_time": target.get("departure_time", ""),
                "arrival_time": target.get("arrival_time", ""),
                "duration": target.get("duration", ""),
                "passengers": qty,
                "passenger_name": passenger_name.strip(),
                "passenger_email": passenger_email.strip().lower(),
                "passenger_phone": passenger_phone.strip(),
                "special_requests": special_requests.strip(),
                "unit_price": fare["unit_price"],
                "subtotal": fare["subtotal"],
                "taxes_and_fees": fare["fee"],
                "total_price": fare["total"],
                "status": "CONFIRMED",
                "sns_notification_status": "pending",
                "created_at": now,
                "updated_at": now,
            }
            data["bookings"].append(booking)
            self._write_unlocked(data)
            return copy.deepcopy(booking)

    def get_booking(self, booking_id: str) -> dict[str, Any] | None:
        bid = booking_id.strip().upper()
        with self._lock:
            data = self._read_unlocked()
            for b in data["bookings"]:
                if b["booking_id"].upper() == bid:
                    return copy.deepcopy(b)
            return None

    def list_bookings_by_user(self, user_email: str) -> list[dict[str, Any]]:
        email = user_email.strip().lower()
        with self._lock:
            data = self._read_unlocked()
            items = [copy.deepcopy(b) for b in data["bookings"] if b["user_email"].lower() == email]
            items.sort(key=lambda x: x.get("created_at", ""), reverse=True)
            return items

    def list_all_bookings(self) -> list[dict[str, Any]]:
        with self._lock:
            data = self._read_unlocked()
            items = [copy.deepcopy(b) for b in data["bookings"]]
            items.sort(key=lambda x: x.get("created_at", ""), reverse=True)
            return items

    def cancel_booking_atomic(self, booking_id: str) -> dict[str, Any]:
        bid = booking_id.strip().upper()
        now = utc_now_iso()
        with self._lock:
            data = self._read_unlocked()
            booking = next((b for b in data["bookings"] if b["booking_id"].upper() == bid), None)
            if not booking:
                raise NotFoundError("Booking not found.")
            if booking.get("status") != "CONFIRMED":
                raise InvalidStateError("Only confirmed bookings can be cancelled.")

            booking["status"] = "CANCELLED"
            booking["updated_at"] = now

            listing = next(
                (i for i in data["listings"] if i["listing_id"].upper() == booking["listing_id"].upper()),
                None,
            )
            if listing:
                listing["available_seats"] = min(
                    int(listing.get("total_capacity", 9999)),
                    int(listing.get("available_seats", 0)) + int(booking.get("passengers", 1)),
                )
                listing["updated_at"] = now

            self._write_unlocked(data)
            return copy.deepcopy(booking)

    def delete_booking(self, booking_id: str) -> None:
        bid = booking_id.strip().upper()
        with self._lock:
            data = self._read_unlocked()
            before = len(data["bookings"])
            data["bookings"] = [b for b in data["bookings"] if b["booking_id"].upper() != bid]
            if len(data["bookings"]) == before:
                raise NotFoundError("Booking not found.")
            self._write_unlocked(data)

    def update_booking_sns_status(self, booking_id: str, status: str) -> None:
        bid = booking_id.strip().upper()
        with self._lock:
            data = self._read_unlocked()
            for b in data["bookings"]:
                if b["booking_id"].upper() == bid:
                    b["sns_notification_status"] = status
                    b["updated_at"] = utc_now_iso()
                    self._write_unlocked(data)
                    return

    # ---- Notifications (Local SNS log) ----
    def record_notification(self, entry: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            data = self._read_unlocked()
            data.setdefault("notifications", []).insert(0, copy.deepcopy(entry))
            data["notifications"] = data["notifications"][:200]
            self._write_unlocked(data)
            return copy.deepcopy(entry)

    def list_notifications(self, recipient_email: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            data = self._read_unlocked()
            items = list(data.get("notifications", []))
            if recipient_email:
                target = recipient_email.strip().lower()
                items = [n for n in items if n.get("recipient_email", "").lower() == target]
            return items[:limit]

    # ---- Stats & Health ----
    def get_dashboard_stats(self) -> dict[str, Any]:
        with self._lock:
            data = self._read_unlocked()
            return _compute_stats(data["users"], data["listings"], data["bookings"])


# ---------------------------------------------------------------------------
# AWS DynamoDB Service (IAM Roles / Default Credential Provider Chain)
# ---------------------------------------------------------------------------
class DynamoDBService:
    """Amazon DynamoDB persistence layer using Boto3 and IAM instance profiles."""

    mode = "aws"

    def __init__(
        self,
        *,
        region_name: str,
        users_table_name: str,
        listings_table_name: str,
        bookings_table_name: str,
        endpoint_url: str | None = None,
    ):
        self.region_name = region_name
        self.users_table_name = users_table_name
        self.listings_table_name = listings_table_name
        self.bookings_table_name = bookings_table_name
        self.endpoint_url = endpoint_url

        boto_cfg = BotoConfig(
            connect_timeout=4,
            read_timeout=6,
            retries={"max_attempts": 2, "mode": "standard"},
        )
        kwargs: dict[str, Any] = {"region_name": region_name, "config": boto_cfg}
        if endpoint_url:
            kwargs["endpoint_url"] = endpoint_url

        self.dynamodb = boto3.resource("dynamodb", **kwargs)
        self.client = self.dynamodb.meta.client
        self.users_table = self.dynamodb.Table(users_table_name)
        self.listings_table = self.dynamodb.Table(listings_table_name)
        self.bookings_table = self.dynamodb.Table(bookings_table_name)

        # In-memory recent event cache for AWS mode UI indicator
        self._recent_notifications: list[dict[str, Any]] = []
        self._notif_lock = threading.Lock()

    def probe_tables(self) -> None:
        """Verify AWS credentials and required DynamoDB tables are reachable."""
        for table_name in (
            self.users_table_name,
            self.listings_table_name,
            self.bookings_table_name,
        ):
            self.client.describe_table(TableName=table_name)

    # ---- Users ----
    def get_user(self, email: str) -> dict[str, Any] | None:
        try:
            resp = self.users_table.get_item(Key={"email": email.strip().lower()})
            item = resp.get("Item")
            return _from_dynamo(item) if item else None
        except (ClientError, BotoCoreError) as exc:
            logger.exception("DynamoDB get_user failed")
            raise DatabaseError("Unable to retrieve user record from DynamoDB.") from exc

    def create_user(
        self,
        *,
        email: str,
        full_name: str,
        phone: str,
        password_hash: str,
        role: str = "user",
        sns_status: str = "not_configured",
        sns_subscription_arn: str = "",
    ) -> dict[str, Any]:
        now = utc_now_iso()
        item = {
            "email": email.strip().lower(),
            "full_name": full_name.strip(),
            "phone": phone.strip(),
            "password_hash": password_hash,
            "role": role,
            "sns_status": sns_status,
            "sns_subscription_arn": sns_subscription_arn,
            "created_at": now,
            "updated_at": now,
        }
        try:
            self.users_table.put_item(
                Item=item,
                ConditionExpression="attribute_not_exists(email)",
            )
            return _from_dynamo(item)
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise DuplicateRecordError("An account with this email already exists.") from exc
            logger.exception("DynamoDB create_user failed")
            raise DatabaseError("Unable to create user account in DynamoDB.") from exc
        except BotoCoreError as exc:
            raise DatabaseError("AWS connectivity error while creating user.") from exc

    def update_user_profile(self, email: str, *, full_name: str, phone: str) -> dict[str, Any]:
        try:
            resp = self.users_table.update_item(
                Key={"email": email.strip().lower()},
                UpdateExpression="SET full_name = :n, phone = :p, updated_at = :u",
                ExpressionAttributeValues={
                    ":n": full_name.strip(),
                    ":p": phone.strip(),
                    ":u": utc_now_iso(),
                },
                ConditionExpression="attribute_exists(email)",
                ReturnValues="ALL_NEW",
            )
            return _from_dynamo(resp["Attributes"])
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise NotFoundError("User not found.") from exc
            raise DatabaseError("Unable to update user profile.") from exc

    def update_user_password(self, email: str, password_hash: str) -> None:
        try:
            self.users_table.update_item(
                Key={"email": email.strip().lower()},
                UpdateExpression="SET password_hash = :pw, updated_at = :u",
                ExpressionAttributeValues={":pw": password_hash, ":u": utc_now_iso()},
                ConditionExpression="attribute_exists(email)",
            )
        except ClientError as exc:
            raise DatabaseError("Unable to update password.") from exc

    def update_user_sns(self, email: str, *, status: str, subscription_arn: str = "") -> None:
        expr = "SET sns_status = :s, updated_at = :u"
        vals: dict[str, Any] = {":s": status, ":u": utc_now_iso()}
        if subscription_arn:
            expr += ", sns_subscription_arn = :a"
            vals[":a"] = subscription_arn
        try:
            self.users_table.update_item(
                Key={"email": email.strip().lower()},
                UpdateExpression=expr,
                ExpressionAttributeValues=vals,
            )
        except (ClientError, BotoCoreError):
            logger.exception("DynamoDB update_user_sns failed")

    def _scan_all(self, table) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        resp = table.scan()
        items.extend(resp.get("Items", []))
        while "LastEvaluatedKey" in resp:
            resp = table.scan(ExclusiveStartKey=resp["LastEvaluatedKey"])
            items.extend(resp.get("Items", []))
        return _from_dynamo(items)

    def list_users(self) -> list[dict[str, Any]]:
        try:
            users = self._scan_all(self.users_table)
            users.sort(key=lambda x: x.get("created_at", ""), reverse=True)
            return users
        except (ClientError, BotoCoreError) as exc:
            raise DatabaseError("Unable to fetch users from DynamoDB.") from exc

    # ---- Listings ----
    def get_listing(self, listing_id: str) -> dict[str, Any] | None:
        try:
            resp = self.listings_table.get_item(Key={"listing_id": listing_id.strip().upper()})
            item = resp.get("Item")
            return _from_dynamo(item) if item else None
        except (ClientError, BotoCoreError) as exc:
            raise DatabaseError("Unable to retrieve listing from DynamoDB.") from exc

    def list_listings(self, *, travel_type: str | None = None, include_inactive: bool = False) -> list[dict[str, Any]]:
        try:
            norm_type = (travel_type or "").strip().lower()
            if norm_type and norm_type != "all":
                try:
                    resp = self.listings_table.query(
                        IndexName="travel_type-index",
                        KeyConditionExpression=Key("travel_type").eq(norm_type),
                    )
                    items = _from_dynamo(resp.get("Items", []))
                except ClientError:
                    items = self._scan_all(self.listings_table)
            else:
                items = self._scan_all(self.listings_table)
            return _filter_and_sort_listings(
                items,
                travel_type=travel_type,
                include_inactive=include_inactive,
            )
        except (ClientError, BotoCoreError) as exc:
            raise DatabaseError("Unable to retrieve travel listings from DynamoDB.") from exc

    def search_listings(
        self,
        *,
        travel_type: str | None = None,
        origin: str | None = None,
        destination: str | None = None,
        departure_date: str | None = None,
        passengers: int = 1,
        max_price: float | None = None,
        sort_by: str = "price_asc",
    ) -> list[dict[str, Any]]:
        items = self.list_listings(travel_type=travel_type, include_inactive=False)
        return _filter_and_sort_listings(
            items,
            travel_type=travel_type,
            origin=origin,
            destination=destination,
            departure_date=departure_date,
            passengers=passengers,
            max_price=max_price,
            sort_by=sort_by,
        )

    def upsert_listing(self, payload: dict[str, Any]) -> dict[str, Any]:
        now = utc_now_iso()
        item = _to_dynamo(dict(payload))
        existing = self.get_listing(payload["listing_id"])
        item["created_at"] = existing.get("created_at", now) if existing else now
        item["updated_at"] = now
        try:
            self.listings_table.put_item(Item=item)
            return _from_dynamo(item)
        except (ClientError, BotoCoreError) as exc:
            raise DatabaseError("Unable to save listing to DynamoDB.") from exc

    def toggle_listing_status(self, listing_id: str) -> dict[str, Any]:
        listing = self.get_listing(listing_id)
        if not listing:
            raise NotFoundError("Listing not found.")
        new_status = "inactive" if listing.get("status", "active") == "active" else "active"
        try:
            resp = self.listings_table.update_item(
                Key={"listing_id": listing_id.strip().upper()},
                UpdateExpression="SET #st = :s, updated_at = :u",
                ExpressionAttributeNames={"#st": "status"},
                ExpressionAttributeValues={":s": new_status, ":u": utc_now_iso()},
                ReturnValues="ALL_NEW",
            )
            return _from_dynamo(resp["Attributes"])
        except (ClientError, BotoCoreError) as exc:
            raise DatabaseError("Unable to toggle listing status.") from exc

    def delete_listing(self, listing_id: str) -> None:
        try:
            self.listings_table.delete_item(
                Key={"listing_id": listing_id.strip().upper()},
                ConditionExpression="attribute_exists(listing_id)",
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise NotFoundError("Listing not found.") from exc
            raise DatabaseError("Unable to delete listing.") from exc

    # ---- Bookings (Atomic DynamoDB Transactions) ----
    def create_booking_atomic(
        self,
        *,
        user_email: str,
        listing_id: str,
        passenger_name: str,
        passenger_email: str,
        passenger_phone: str,
        travel_date: str,
        return_date: str = "",
        passengers: int = 1,
        special_requests: str = "",
        service_fee_percent: float = 5.0,
    ) -> dict[str, Any]:
        lid = listing_id.strip().upper()
        qty = int(passengers)
        listing = self.get_listing(lid)
        if not listing:
            raise NotFoundError("Selected travel listing no longer exists.")
        if listing.get("status", "active") != "active":
            raise InvalidStateError("This travel option is currently unavailable for booking.")

        fare = calculate_fare(float(listing["price"]), qty, service_fee_percent)
        now = utc_now_iso()
        booking_id = _generate_booking_id()

        booking = {
            "booking_id": booking_id,
            "user_email": user_email.strip().lower(),
            "listing_id": lid,
            "travel_type": listing["travel_type"],
            "provider_name": listing["provider_name"],
            "title": listing["title"],
            "origin": listing["origin"],
            "destination": listing["destination"],
            "seat_class": listing.get("seat_class", "Standard"),
            "travel_date": travel_date,
            "return_date": return_date,
            "departure_time": listing.get("departure_time", ""),
            "arrival_time": listing.get("arrival_time", ""),
            "duration": listing.get("duration", ""),
            "passengers": qty,
            "passenger_name": passenger_name.strip(),
            "passenger_email": passenger_email.strip().lower(),
            "passenger_phone": passenger_phone.strip(),
            "special_requests": special_requests.strip(),
            "unit_price": fare["unit_price"],
            "subtotal": fare["subtotal"],
            "taxes_and_fees": fare["fee"],
            "total_price": fare["total"],
            "status": "CONFIRMED",
            "sns_notification_status": "pending",
            "created_at": now,
            "updated_at": now,
        }

        try:
            self.client.transact_write_items(
                TransactItems=[
                    {
                        "Update": {
                            "TableName": self.listings_table_name,
                            "Key": {"listing_id": {"S": lid}},
                            "UpdateExpression": "SET available_seats = available_seats - :qty, updated_at = :u",
                            "ConditionExpression": "available_seats >= :qty AND #st = :active",
                            "ExpressionAttributeNames": {"#st": "status"},
                            "ExpressionAttributeValues": {
                                ":qty": {"N": str(qty)},
                                ":active": {"S": "active"},
                                ":u": {"S": now},
                            },
                        }
                    },
                    {
                        "Put": {
                            "TableName": self.bookings_table_name,
                            "Item": _serialize_dynamo_item(_to_dynamo(booking)),
                            "ConditionExpression": "attribute_not_exists(booking_id)",
                        }
                    },
                ]
            )
            return booking
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "TransactionCanceledException":
                raise InsufficientAvailabilityError(
                    "Not enough seats/rooms remain for this booking. Please refresh and try again."
                ) from exc
            logger.exception("DynamoDB transact_write_items failed")
            raise DatabaseError("Unable to confirm booking in DynamoDB.") from exc
        except BotoCoreError as exc:
            raise DatabaseError("AWS connectivity error while creating booking.") from exc

    def get_booking(self, booking_id: str) -> dict[str, Any] | None:
        try:
            resp = self.bookings_table.get_item(Key={"booking_id": booking_id.strip().upper()})
            item = resp.get("Item")
            return _from_dynamo(item) if item else None
        except (ClientError, BotoCoreError) as exc:
            raise DatabaseError("Unable to retrieve booking from DynamoDB.") from exc

    def list_bookings_by_user(self, user_email: str) -> list[dict[str, Any]]:
        email = user_email.strip().lower()
        try:
            try:
                resp = self.bookings_table.query(
                    IndexName="user_email-created_at-index",
                    KeyConditionExpression=Key("user_email").eq(email),
                    ScanIndexForward=False,
                )
                return _from_dynamo(resp.get("Items", []))
            except ClientError:
                resp = self.bookings_table.scan(FilterExpression=Attr("user_email").eq(email))
                items = _from_dynamo(resp.get("Items", []))
                items.sort(key=lambda x: x.get("created_at", ""), reverse=True)
                return items
        except (ClientError, BotoCoreError) as exc:
            raise DatabaseError("Unable to retrieve user bookings.") from exc

    def list_all_bookings(self) -> list[dict[str, Any]]:
        try:
            items = self._scan_all(self.bookings_table)
            items.sort(key=lambda x: x.get("created_at", ""), reverse=True)
            return items
        except (ClientError, BotoCoreError) as exc:
            raise DatabaseError("Unable to retrieve bookings.") from exc

    def cancel_booking_atomic(self, booking_id: str) -> dict[str, Any]:
        bid = booking_id.strip().upper()
        booking = self.get_booking(bid)
        if not booking:
            raise NotFoundError("Booking not found.")
        if booking.get("status") != "CONFIRMED":
            raise InvalidStateError("Only confirmed bookings can be cancelled.")
        now = utc_now_iso()
        qty = int(booking.get("passengers", 1))
        lid = booking["listing_id"]
        try:
            self.client.transact_write_items(
                TransactItems=[
                    {
                        "Update": {
                            "TableName": self.bookings_table_name,
                            "Key": {"booking_id": {"S": bid}},
                            "UpdateExpression": "SET #st = :cancelled, updated_at = :u",
                            "ConditionExpression": "#st = :confirmed",
                            "ExpressionAttributeNames": {"#st": "status"},
                            "ExpressionAttributeValues": {
                                ":cancelled": {"S": "CANCELLED"},
                                ":confirmed": {"S": "CONFIRMED"},
                                ":u": {"S": now},
                            },
                        }
                    },
                    {
                        "Update": {
                            "TableName": self.listings_table_name,
                            "Key": {"listing_id": {"S": lid}},
                            "UpdateExpression": "SET available_seats = available_seats + :qty, updated_at = :u",
                            "ExpressionAttributeValues": {
                                ":qty": {"N": str(qty)},
                                ":u": {"S": now},
                            },
                        }
                    },
                ]
            )
            booking["status"] = "CANCELLED"
            booking["updated_at"] = now
            return booking
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "TransactionCanceledException":
                raise InvalidStateError("Booking was already cancelled.") from exc
            raise DatabaseError("Unable to cancel booking in DynamoDB.") from exc

    def delete_booking(self, booking_id: str) -> None:
        try:
            self.bookings_table.delete_item(
                Key={"booking_id": booking_id.strip().upper()},
                ConditionExpression="attribute_exists(booking_id)",
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise NotFoundError("Booking not found.") from exc
            raise DatabaseError("Unable to delete booking.") from exc

    def update_booking_sns_status(self, booking_id: str, status: str) -> None:
        try:
            self.bookings_table.update_item(
                Key={"booking_id": booking_id.strip().upper()},
                UpdateExpression="SET sns_notification_status = :s, updated_at = :u",
                ExpressionAttributeValues={":s": status, ":u": utc_now_iso()},
            )
        except (ClientError, BotoCoreError):
            logger.exception("DynamoDB update_booking_sns_status failed")

    def record_notification(self, entry: dict[str, Any]) -> dict[str, Any]:
        with self._notif_lock:
            self._recent_notifications.insert(0, entry)
            self._recent_notifications = self._recent_notifications[:100]
        return entry

    def list_notifications(self, recipient_email: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        with self._notif_lock:
            items = list(self._recent_notifications)
        if recipient_email:
            target = recipient_email.strip().lower()
            items = [n for n in items if n.get("recipient_email", "").lower() == target]
        return items[:limit]

    def get_dashboard_stats(self) -> dict[str, Any]:
        return _compute_stats(self.list_users(), self.list_listings(include_inactive=True), self.list_all_bookings())


def _serialize_dynamo_item(item: dict[str, Any]) -> dict[str, Any]:
    """Convert Python dict to DynamoDB low-level AttributeValue JSON for transact_write_items."""
    from boto3.dynamodb.types import TypeSerializer

    serializer = TypeSerializer()
    return {k: serializer.serialize(v) for k, v in item.items()}


# ---------------------------------------------------------------------------
# Notification Services (Real Amazon SNS & Local Simulation)
# ---------------------------------------------------------------------------
class LocalSNSService:
    """Simulates Amazon SNS notifications locally and stores events in demo_data.json."""

    mode = "local"

    def __init__(self, db_service: LocalDemoDBService, currency_symbol: str = "$"):
        self.db = db_service
        self.currency = currency_symbol

    def _emit(self, *, event_type: str, recipient_email: str, subject: str, message: str) -> dict[str, Any]:
        entry = {
            "notification_id": f"local-sns-{uuid.uuid4().hex[:10]}",
            "event_type": event_type,
            "recipient_email": recipient_email.strip().lower(),
            "subject": subject,
            "message": message,
            "status": "simulated",
            "channel": "SNS (Local Simulation)",
            "created_at": utc_now_iso(),
        }
        self.db.record_notification(entry)
        logger.info("[LOCAL SNS SIMULATED] %s -> %s | %s", event_type, recipient_email, subject)
        return {"status": "simulated", "notification_id": entry["notification_id"]}

    def subscribe_email(self, email: str) -> dict[str, str]:
        self._emit(
            event_type="SNS_SUBSCRIPTION",
            recipient_email=email,
            subject="TravelGo SNS Email Subscription (Simulated)",
            message=f"Simulated email subscription activated for {email}. In AWS mode, Amazon SNS sends a real confirmation link.",
        )
        return {
            "status": "simulated",
            "subscription_arn": f"arn:aws:sns:local-demo:000000000000:TravelGo-Notifications:{uuid.uuid4().hex[:8]}",
        }

    def get_subscription_status(self, email: str) -> dict[str, str]:
        return {"status": "simulated", "subscription_arn": "local-demo-subscription"}

    def send_registration_notification(self, *, email: str, full_name: str) -> dict[str, Any]:
        return self._emit(
            event_type="USER_REGISTERED",
            recipient_email=email,
            subject="Welcome to TravelGo!",
            message=f"Hi {full_name}, welcome to TravelGo! Your account ({email}) is ready to book buses, trains, flights, and hotels.",
        )

    def send_booking_confirmation(self, booking: dict[str, Any]) -> dict[str, Any]:
        route = (
            booking["destination"]
            if booking["travel_type"] == "hotel"
            else f"{booking['origin']} → {booking['destination']}"
        )
        return self._emit(
            event_type="BOOKING_CONFIRMED",
            recipient_email=booking["passenger_email"],
            subject=f"TravelGo Booking Confirmed: {booking['booking_id']}",
            message=(
                f"Booking {booking['booking_id']} confirmed for {booking['provider_name']} — {booking['title']} "
                f"({route}) on {booking['travel_date']}. Passengers/Rooms: {booking['passengers']}. "
                f"Total: {self.currency}{float(booking['total_price']):,.2f}."
            ),
        )

    def send_booking_cancellation(self, booking: dict[str, Any]) -> dict[str, Any]:
        route = (
            booking["destination"]
            if booking["travel_type"] == "hotel"
            else f"{booking['origin']} → {booking['destination']}"
        )
        return self._emit(
            event_type="BOOKING_CANCELLED",
            recipient_email=booking["passenger_email"],
            subject=f"TravelGo Booking Cancelled: {booking['booking_id']}",
            message=(
                f"Your booking {booking['booking_id']} for {booking['title']} ({route}) on {booking['travel_date']} "
                f"has been CANCELLED and {booking['passengers']} seat(s)/room(s) have been restored."
            ),
        )


class SNSNotificationService:
    """Amazon SNS integration using Boto3's default credential provider chain."""

    mode = "aws"

    def __init__(
        self,
        *,
        region_name: str,
        topic_arn: str,
        db_service: DynamoDBService | None = None,
        endpoint_url: str | None = None,
        currency_symbol: str = "$",
    ):
        self.region_name = region_name
        self.topic_arn = topic_arn.strip()
        self.db = db_service
        self.currency = currency_symbol
        kwargs: dict[str, Any] = {
            "region_name": region_name,
            "config": BotoConfig(connect_timeout=4, read_timeout=6, retries={"max_attempts": 2}),
        }
        if endpoint_url:
            kwargs["endpoint_url"] = endpoint_url
        self.client = boto3.client("sns", **kwargs)

    def _publish(self, *, event_type: str, recipient_email: str, subject: str, message: str) -> dict[str, Any]:
        if not self.topic_arn:
            logger.warning("SNS_TOPIC_ARN not set; skipping publish for %s.", event_type)
            return {"status": "not_configured"}
        try:
            resp = self.client.publish(
                TopicArn=self.topic_arn,
                Subject=subject[:100],
                Message=message,
                MessageAttributes={
                    "event_type": {"DataType": "String", "StringValue": event_type},
                    "recipient_email": {"DataType": "String", "StringValue": recipient_email.strip().lower()},
                },
            )
            msg_id = resp.get("MessageId", "")
            if self.db:
                self.db.record_notification(
                    {
                        "notification_id": msg_id,
                        "event_type": event_type,
                        "recipient_email": recipient_email.strip().lower(),
                        "subject": subject,
                        "message": message,
                        "status": "sent",
                        "channel": "Amazon SNS",
                        "created_at": utc_now_iso(),
                    }
                )
            return {"status": "sent", "message_id": msg_id}
        except (ClientError, BotoCoreError) as exc:
            logger.exception("Amazon SNS publish failed (%s)", exc)
            return {"status": "failed", "error": str(exc)}

    def subscribe_email(self, email: str) -> dict[str, str]:
        if not self.topic_arn:
            return {"status": "not_configured", "subscription_arn": ""}
        try:
            resp = self.client.subscribe(
                TopicArn=self.topic_arn,
                Protocol="email",
                Endpoint=email.strip().lower(),
                ReturnSubscriptionArn=True,
            )
            arn = resp.get("SubscriptionArn", "")
            status = "pending" if arn in ("", "pending confirmation") else "confirmed"
            return {"status": status, "subscription_arn": arn}
        except (ClientError, BotoCoreError) as exc:
            logger.exception("Amazon SNS subscribe failed (%s)", exc)
            return {"status": "failed", "subscription_arn": ""}

    def get_subscription_status(self, email: str) -> dict[str, str]:
        if not self.topic_arn:
            return {"status": "not_configured", "subscription_arn": ""}
        target = email.strip().lower()
        try:
            paginator = self.client.get_paginator("list_subscriptions_by_topic")
            for page in paginator.paginate(TopicArn=self.topic_arn):
                for sub in page.get("Subscriptions", []):
                    if sub.get("Protocol") == "email" and sub.get("Endpoint", "").lower() == target:
                        arn = sub.get("SubscriptionArn", "")
                        if arn and arn != "PendingConfirmation":
                            return {"status": "confirmed", "subscription_arn": arn}
                        return {"status": "pending", "subscription_arn": arn}
            return {"status": "not_subscribed", "subscription_arn": ""}
        except (ClientError, BotoCoreError) as exc:
            logger.warning("SNS list_subscriptions_by_topic failed: %s", exc)
            return {"status": "unknown", "subscription_arn": ""}

    def send_registration_notification(self, *, email: str, full_name: str) -> dict[str, Any]:
        return self._publish(
            event_type="USER_REGISTERED",
            recipient_email=email,
            subject="Welcome to TravelGo!",
            message=(
                f"Hello {full_name},\n\n"
                f"Welcome to TravelGo — Explore the World, Book Your Journey.\n"
                f"Your account ({email}) has been created on Amazon DynamoDB.\n\n"
                "Please confirm your email subscription to continue receiving instant booking alerts."
            ),
        )

    def send_booking_confirmation(self, booking: dict[str, Any]) -> dict[str, Any]:
        route = (
            booking["destination"]
            if booking["travel_type"] == "hotel"
            else f"{booking['origin']} -> {booking['destination']}"
        )
        return self._publish(
            event_type="BOOKING_CONFIRMED",
            recipient_email=booking["passenger_email"],
            subject=f"TravelGo Booking Confirmed: {booking['booking_id']}",
            message=(
                f"Your TravelGo booking is CONFIRMED!\n\n"
                f"Booking ID: {booking['booking_id']}\n"
                f"Service: {booking['provider_name']} - {booking['title']}\n"
                f"Route/City: {route}\n"
                f"Date: {booking['travel_date']} ({booking.get('departure_time', '')})\n"
                f"Passengers/Rooms: {booking['passengers']}\n"
                f"Total Paid: {self.currency}{float(booking['total_price']):,.2f}\n\n"
                "Thank you for choosing TravelGo!"
            ),
        )

    def send_booking_cancellation(self, booking: dict[str, Any]) -> dict[str, Any]:
        route = (
            booking["destination"]
            if booking["travel_type"] == "hotel"
            else f"{booking['origin']} -> {booking['destination']}"
        )
        return self._publish(
            event_type="BOOKING_CANCELLED",
            recipient_email=booking["passenger_email"],
            subject=f"TravelGo Booking Cancelled: {booking['booking_id']}",
            message=(
                f"Your TravelGo booking has been CANCELLED.\n\n"
                f"Booking ID: {booking['booking_id']}\n"
                f"Service: {booking['provider_name']} - {booking['title']}\n"
                f"Route/City: {route}\n"
                f"Date: {booking['travel_date']}\n"
                f"Restored Seats/Rooms: {booking['passengers']}\n"
            ),
        )


# ---------------------------------------------------------------------------
# AWS Setup & Seed Utilities (Invoked via CLI flags in app.py)
# ---------------------------------------------------------------------------
def init_aws_tables(config_class=Config) -> None:
    """Create required Amazon DynamoDB tables and GSIs idempotently."""
    kwargs: dict[str, Any] = {"region_name": config_class.AWS_REGION}
    if config_class.DYNAMODB_ENDPOINT_URL:
        kwargs["endpoint_url"] = config_class.DYNAMODB_ENDPOINT_URL
    ddb = boto3.client("dynamodb", **kwargs)
    existing = set(ddb.list_tables().get("TableNames", []))

    definitions = [
        {
            "TableName": config_class.DYNAMODB_USERS_TABLE,
            "AttributeDefinitions": [{"AttributeName": "email", "AttributeType": "S"}],
            "KeySchema": [{"AttributeName": "email", "KeyType": "HASH"}],
            "BillingMode": "PAY_PER_REQUEST",
        },
        {
            "TableName": config_class.DYNAMODB_LISTINGS_TABLE,
            "AttributeDefinitions": [
                {"AttributeName": "listing_id", "AttributeType": "S"},
                {"AttributeName": "travel_type", "AttributeType": "S"},
            ],
            "KeySchema": [{"AttributeName": "listing_id", "KeyType": "HASH"}],
            "GlobalSecondaryIndexes": [
                {
                    "IndexName": "travel_type-index",
                    "KeySchema": [{"AttributeName": "travel_type", "KeyType": "HASH"}],
                    "Projection": {"ProjectionType": "ALL"},
                }
            ],
            "BillingMode": "PAY_PER_REQUEST",
        },
        {
            "TableName": config_class.DYNAMODB_BOOKINGS_TABLE,
            "AttributeDefinitions": [
                {"AttributeName": "booking_id", "AttributeType": "S"},
                {"AttributeName": "user_email", "AttributeType": "S"},
                {"AttributeName": "created_at", "AttributeType": "S"},
            ],
            "KeySchema": [{"AttributeName": "booking_id", "KeyType": "HASH"}],
            "GlobalSecondaryIndexes": [
                {
                    "IndexName": "user_email-created_at-index",
                    "KeySchema": [
                        {"AttributeName": "user_email", "KeyType": "HASH"},
                        {"AttributeName": "created_at", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                }
            ],
            "BillingMode": "PAY_PER_REQUEST",
        },
    ]

    for spec in definitions:
        name = spec["TableName"]
        if name in existing:
            logger.info("Table already exists: %s", name)
            continue
        ddb.create_table(**spec)
        waiter = ddb.get_waiter("table_exists")
        waiter.wait(TableName=name)
        logger.info("Created DynamoDB table: %s", name)


def seed_aws_data(config_class=Config) -> None:
    """Seed realistic listings (and optional env-supplied admin) into AWS DynamoDB."""
    db = DynamoDBService(
        region_name=config_class.AWS_REGION,
        users_table_name=config_class.DYNAMODB_USERS_TABLE,
        listings_table_name=config_class.DYNAMODB_LISTINGS_TABLE,
        bookings_table_name=config_class.DYNAMODB_BOOKINGS_TABLE,
        endpoint_url=config_class.DYNAMODB_ENDPOINT_URL,
    )
    seed = build_default_seed_data()
    for item in seed["listings"]:
        db.upsert_listing(item)
    logger.info("Seeded %d listings into DynamoDB.", len(seed["listings"]))

    admin_email = os.environ.get("ADMIN_EMAIL", "").strip().lower()
    admin_password = os.environ.get("ADMIN_PASSWORD", "")
    admin_name = os.environ.get("ADMIN_NAME", "TravelGo Administrator")
    if admin_email and admin_password:
        try:
            db.create_user(
                email=admin_email,
                full_name=admin_name,
                phone="+1 555 010 9900",
                password_hash=generate_password_hash(admin_password),
                role="admin",
                sns_status="not_configured" if not config_class.SNS_TOPIC_ARN else "pending",
            )
            logger.info("Created admin account %s in DynamoDB.", admin_email)
        except DuplicateRecordError:
            logger.info("Admin account %s already exists.", admin_email)


# ---------------------------------------------------------------------------
# Runtime Mode Detection (AWS vs Local Demo Mode)
# ---------------------------------------------------------------------------
def _resolve_services(config_class=Config) -> tuple[Any, Any, str, str]:
    requested = getattr(config_class, "TRAVELGO_MODE", "auto")
    reason = ""

    if requested == "local":
        local_db = LocalDemoDBService(config_class.DEMO_DATA_FILE)
        local_sns = LocalSNSService(local_db, config_class.CURRENCY_SYMBOL)
        return local_db, local_sns, "local", "Configured via TRAVELGO_MODE=local"

    def _build_aws() -> tuple[DynamoDBService, SNSNotificationService]:
        ddb_svc = DynamoDBService(
            region_name=config_class.AWS_REGION,
            users_table_name=config_class.DYNAMODB_USERS_TABLE,
            listings_table_name=config_class.DYNAMODB_LISTINGS_TABLE,
            bookings_table_name=config_class.DYNAMODB_BOOKINGS_TABLE,
            endpoint_url=config_class.DYNAMODB_ENDPOINT_URL,
        )
        sns_svc = SNSNotificationService(
            region_name=config_class.AWS_REGION,
            topic_arn=config_class.SNS_TOPIC_ARN,
            db_service=ddb_svc,
            endpoint_url=config_class.SNS_ENDPOINT_URL,
            currency_symbol=config_class.CURRENCY_SYMBOL,
        )
        return ddb_svc, sns_svc

    if requested == "aws":
        ddb_svc, sns_svc = _build_aws()
        return ddb_svc, sns_svc, "aws", "Configured via TRAVELGO_MODE=aws (IAM / default credential chain)"

    # Auto-detect AWS availability safely without blocking startup
    try:
        ddb_svc, sns_svc = _build_aws()
        creds = boto3.Session().get_credentials()
        if creds is None and not config_class.DYNAMODB_ENDPOINT_URL:
            raise NoCredentialsError()
        ddb_svc.probe_tables()
        logger.info("AWS DynamoDB tables verified — running in AWS Mode.")
        return ddb_svc, sns_svc, "aws", "AWS credentials and DynamoDB tables detected"
    except (NoCredentialsError, ClientError, BotoCoreError, Exception) as exc:
        reason = f"AWS unavailable ({type(exc).__name__}); using persistent Local Demo Mode"
        logger.info("%s (%s)", reason, config_class.DEMO_DATA_FILE)
        local_db = LocalDemoDBService(config_class.DEMO_DATA_FILE)
        local_sns = LocalSNSService(local_db, config_class.CURRENCY_SYMBOL)
        return local_db, local_sns, "local", reason


# ---------------------------------------------------------------------------
# Flask Application Factory
# ---------------------------------------------------------------------------
def create_app(
    config_class=Config,
    db_service=None,
    sns_service=None,
) -> Flask:
    app = Flask(__name__)
    app.config.from_object(config_class)

    if not app.config.get("SECRET_KEY") or str(app.config["SECRET_KEY"]).startswith("replace-with"):
        app.config["SECRET_KEY"] = secrets.token_hex(32)

    if db_service is not None and sns_service is not None:
        resolved_mode = getattr(db_service, "mode", "local")
        mode_reason = "Injected service instance"
    else:
        db_service, sns_service, resolved_mode, mode_reason = _resolve_services(config_class)

    app.extensions["db"] = db_service
    app.extensions["sns"] = sns_service
    app.extensions["mode"] = resolved_mode
    app.extensions["mode_reason"] = mode_reason

    def get_db():
        return app.extensions["db"]

    def get_sns():
        return app.extensions["sns"]

    def is_local_mode() -> bool:
        return app.extensions["mode"] == "local"

    # Security hooks
    app.before_request(csrf_protect)

    @app.after_request
    def set_security_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        return response

    # Template globals & filters
    @app.context_processor
    def inject_globals():
        notif_count = 0
        user_email = session.get("user_email")
        if user_email:
            try:
                if session.get("user_role") == "admin":
                    notif_count = len(get_db().list_notifications(limit=50))
                else:
                    notif_count = len(get_db().list_notifications(recipient_email=user_email, limit=50))
            except Exception:
                notif_count = 0
        return {
            "app_name": app.config["APP_NAME"],
            "app_tagline": app.config["APP_TAGLINE"],
            "currency": app.config["CURRENCY_SYMBOL"],
            "csrf_token": generate_csrf_token,
            "runtime_mode": app.extensions["mode"],
            "is_local_mode": is_local_mode(),
            "mode_reason": app.extensions["mode_reason"],
            "notif_count": notif_count,
            "demo_user_email": Config.DEMO_USER_EMAIL,
            "demo_admin_email": Config.DEMO_ADMIN_EMAIL,
            "current_user": {
                "email": session.get("user_email"),
                "name": session.get("user_name"),
                "role": session.get("user_role"),
            }
            if user_email
            else None,
        }

    @app.template_filter("currency")
    def format_currency(value):
        try:
            return f"{app.config['CURRENCY_SYMBOL']}{float(value):,.2f}"
        except (ValueError, TypeError):
            return f"{app.config['CURRENCY_SYMBOL']}0.00"

    @app.template_filter("short_date")
    def short_date(value):
        return str(value)[:10] if value else "—"

    # -----------------------------------------------------------------------
    # HTML Routes — Public Discovery & Search
    # -----------------------------------------------------------------------
    @app.route("/")
    def index():
        db_error = False
        featured = []
        counts = {t: 0 for t in VALID_TRAVEL_TYPES}
        try:
            all_listings = get_db().list_listings(include_inactive=False)
            for item in all_listings:
                t = item.get("travel_type", "")
                if t in counts:
                    counts[t] += 1
            featured = sorted(all_listings, key=lambda x: float(x.get("rating", 0)), reverse=True)[:6]
        except DatabaseError as exc:
            logger.error("Homepage DB load failed: %s", exc)
            db_error = True
        return render_template(
            "index.html",
            featured=featured,
            counts=counts,
            db_error=db_error,
            today_str=date.today().isoformat(),
        )

    @app.route("/search")
    def search():
        travel_type = request.args.get("type", "all").strip().lower()
        if travel_type not in (*VALID_TRAVEL_TYPES, "all"):
            travel_type = "all"
        origin = request.args.get("origin", "").strip()
        destination = request.args.get("destination", "").strip()
        departure_date = request.args.get("departure_date", "").strip()
        return_date = request.args.get("return_date", "").strip()
        sort_by = request.args.get("sort_by", "price_asc").strip()
        try:
            passengers = max(1, min(int(request.args.get("passengers", 1)), app.config["MAX_PASSENGERS_PER_BOOKING"]))
        except ValueError:
            passengers = 1
        max_price_raw = request.args.get("max_price", "").strip()
        max_price = None
        if max_price_raw:
            try:
                val = float(max_price_raw)
                if val > 0:
                    max_price = val
            except ValueError:
                pass
        if departure_date and return_date and return_date < departure_date:
            flash("Return date cannot be earlier than departure date.", "warning")
            return_date = ""

        results = []
        try:
            results = get_db().search_listings(
                travel_type=travel_type,
                origin=origin,
                destination=destination,
                departure_date=departure_date,
                passengers=passengers,
                max_price=max_price,
                sort_by=sort_by,
            )
        except DatabaseError as exc:
            flash(str(exc), "danger")

        return render_template(
            "search.html",
            results=results,
            travel_type=travel_type,
            origin=origin,
            destination=destination,
            departure_date=departure_date,
            return_date=return_date,
            passengers=passengers,
            max_price=max_price_raw,
            sort_by=sort_by,
            today_str=date.today().isoformat(),
        )

    def _render_category(travel_type: str):
        origin = request.args.get("origin", "").strip()
        destination = request.args.get("destination", "").strip()
        departure_date = request.args.get("departure_date", "").strip()
        sort_by = request.args.get("sort_by", "price_asc").strip()
        try:
            passengers = max(1, min(int(request.args.get("passengers", 1)), app.config["MAX_PASSENGERS_PER_BOOKING"]))
        except ValueError:
            passengers = 1
        results = []
        try:
            results = get_db().search_listings(
                travel_type=travel_type,
                origin=origin,
                destination=destination,
                departure_date=departure_date,
                passengers=passengers,
                sort_by=sort_by,
            )
        except DatabaseError as exc:
            flash(str(exc), "danger")
        return render_template(
            "category.html",
            travel_type=travel_type,
            meta=CATEGORY_META[travel_type],
            results=results,
            origin=origin,
            destination=destination,
            departure_date=departure_date,
            passengers=passengers,
            sort_by=sort_by,
            today_str=date.today().isoformat(),
        )

    @app.route("/buses")
    def buses():
        return _render_category("bus")

    @app.route("/trains")
    def trains():
        return _render_category("train")

    @app.route("/flights")
    def flights():
        return _render_category("flight")

    @app.route("/hotels")
    def hotels():
        return _render_category("hotel")

    # -----------------------------------------------------------------------
    # HTML Routes — Authentication & Profile
    # -----------------------------------------------------------------------
    @app.route("/register", methods=["GET", "POST"])
    def register():
        if session.get("user_email"):
            return redirect(url_for("index"))
        form_data = {"full_name": "", "email": "", "phone": ""}
        if request.method == "POST":
            full_name = request.form.get("full_name", "").strip()
            email = request.form.get("email", "").strip().lower()
            phone = request.form.get("phone", "").strip()
            password = request.form.get("password", "")
            confirm = request.form.get("confirm_password", "")
            form_data = {"full_name": full_name, "email": email, "phone": phone}

            errors = []
            if len(full_name) < 2:
                errors.append("Please enter your full name (at least 2 characters).")
            if not EMAIL_RE.match(email):
                errors.append("Please enter a valid email address.")
            if not PHONE_RE.match(phone):
                errors.append("Please enter a valid phone number.")
            ok_pw, pw_msg = validate_password(password)
            if not ok_pw:
                errors.append(pw_msg)
            if password != confirm:
                errors.append("Passwords do not match.")

            if errors:
                for msg in errors:
                    flash(msg, "danger")
                return render_template("auth/register.html", form_data=form_data), 400

            try:
                sub = get_sns().subscribe_email(email)
                get_db().create_user(
                    email=email,
                    full_name=full_name,
                    phone=phone,
                    password_hash=generate_password_hash(password),
                    role="user",
                    sns_status=sub.get("status", "not_configured"),
                    sns_subscription_arn=sub.get("subscription_arn", ""),
                )
                get_sns().send_registration_notification(email=email, full_name=full_name)
                session.clear()
                session.permanent = True
                session["user_email"] = email
                session["user_name"] = full_name
                session["user_role"] = "user"
                if is_local_mode():
                    flash(
                        "Account created! Simulated SNS welcome notification recorded (check the bell icon).",
                        "success",
                    )
                else:
                    flash(
                        "Account created successfully! Check your inbox to confirm your Amazon SNS email subscription.",
                        "success",
                    )
                return redirect(url_for("index"))
            except DuplicateRecordError as exc:
                flash(str(exc), "danger")
                return render_template("auth/register.html", form_data=form_data), 409
            except DatabaseError as exc:
                flash(str(exc), "danger")
                return render_template("auth/register.html", form_data=form_data), 500
        return render_template("auth/register.html", form_data=form_data)

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if session.get("user_email"):
            return redirect(url_for("index"))
        email = ""
        next_url = request.args.get("next", "")
        if request.method == "POST":
            email = request.form.get("email", "").strip().lower()
            password = request.form.get("password", "")
            next_url = request.form.get("next", "")
            try:
                user = get_db().get_user(email)
            except DatabaseError as exc:
                flash(str(exc), "danger")
                return render_template("auth/login.html", email=email, next_url=next_url), 500

            if not user or not check_password_hash(user.get("password_hash", ""), password):
                flash("Invalid email or password.", "danger")
                return render_template("auth/login.html", email=email, next_url=next_url), 401

            session.clear()
            session.permanent = True
            session["user_email"] = user["email"]
            session["user_name"] = user["full_name"]
            session["user_role"] = user.get("role", "user")
            flash(f"Welcome back, {user['full_name']}!", "success")
            if is_safe_redirect(next_url):
                return redirect(next_url)
            return redirect(url_for("admin_dashboard" if user.get("role") == "admin" else "index"))
        return render_template("auth/login.html", email=email, next_url=next_url)

    @app.route("/logout", methods=["POST"])
    def logout():
        session.clear()
        flash("You have been logged out safely.", "info")
        return redirect(url_for("index"))

    @app.route("/profile", methods=["GET", "POST"])
    @login_required
    def profile():
        email = session["user_email"]
        try:
            user = get_db().get_user(email)
        except DatabaseError as exc:
            flash(str(exc), "danger")
            return redirect(url_for("index"))
        if not user:
            session.clear()
            return redirect(url_for("login"))

        if request.method == "POST":
            action = request.form.get("action", "update_profile")
            if action == "update_profile":
                full_name = request.form.get("full_name", "").strip()
                phone = request.form.get("phone", "").strip()
                if len(full_name) < 2 or not PHONE_RE.match(phone):
                    flash("Please provide a valid full name and phone number.", "danger")
                else:
                    try:
                        user = get_db().update_user_profile(email, full_name=full_name, phone=phone)
                        session["user_name"] = user["full_name"]
                        flash("Profile updated successfully.", "success")
                    except TravelGoError as exc:
                        flash(str(exc), "danger")
            elif action == "change_password":
                current_pw = request.form.get("current_password", "")
                new_pw = request.form.get("new_password", "")
                confirm_pw = request.form.get("confirm_new_password", "")
                ok_pw, pw_msg = validate_password(new_pw)
                if not check_password_hash(user.get("password_hash", ""), current_pw):
                    flash("Current password is incorrect.", "danger")
                elif not ok_pw:
                    flash(pw_msg, "danger")
                elif new_pw != confirm_pw:
                    flash("New passwords do not match.", "danger")
                else:
                    try:
                        get_db().update_user_password(email, generate_password_hash(new_pw))
                        flash("Password updated successfully.", "success")
                    except DatabaseError as exc:
                        flash(str(exc), "danger")
            elif action == "resend_sns":
                sub = get_sns().subscribe_email(email)
                get_db().update_user_sns(
                    email,
                    status=sub.get("status", "failed"),
                    subscription_arn=sub.get("subscription_arn", ""),
                )
                if is_local_mode():
                    flash("Simulated SNS subscription refreshed (logged locally).", "info")
                elif sub.get("status") in ("pending", "confirmed"):
                    flash("SNS confirmation email sent. Please check your inbox.", "success")
                else:
                    flash("Could not send SNS confirmation email. Check SNS_TOPIC_ARN configuration.", "warning")
            return redirect(url_for("profile"))

        sns_status = get_sns().get_subscription_status(email)
        return render_template("auth/profile.html", user=sanitize_user(user), sns_status=sns_status)

    # -----------------------------------------------------------------------
    # HTML Routes — Bookings Workflow
    # -----------------------------------------------------------------------
    @app.route("/book/<listing_id>", methods=["GET", "POST"])
    @login_required
    def book(listing_id: str):
        try:
            listing = get_db().get_listing(listing_id)
            user = get_db().get_user(session["user_email"])
        except DatabaseError as exc:
            flash(str(exc), "danger")
            return redirect(url_for("search"))
        if not listing:
            flash("The selected travel option could not be found.", "warning")
            return redirect(url_for("search"))

        max_pax = min(app.config["MAX_PASSENGERS_PER_BOOKING"], max(1, int(listing.get("available_seats", 1))))
        today_str = date.today().isoformat()
        try:
            passengers = max(1, min(int(request.values.get("passengers", 1)), max_pax))
        except ValueError:
            passengers = 1
        travel_date = request.values.get("travel_date") or request.args.get("departure_date") or listing.get("departure_date", today_str)
        return_date = request.values.get("return_date", "").strip()
        fare = calculate_fare(float(listing["price"]), passengers, app.config["SERVICE_FEE_PERCENT"])

        if request.method == "POST":
            passenger_name = request.form.get("passenger_name", "").strip()
            passenger_email = request.form.get("passenger_email", "").strip().lower()
            passenger_phone = request.form.get("passenger_phone", "").strip()
            special_requests = request.form.get("special_requests", "").strip()
            accept_terms = request.form.get("accept_terms")

            errors = []
            if len(passenger_name) < 2:
                errors.append("Passenger / guest name is required.")
            if not EMAIL_RE.match(passenger_email):
                errors.append("A valid contact email is required.")
            if not PHONE_RE.match(passenger_phone):
                errors.append("A valid phone number is required.")
            if not travel_date or travel_date < today_str:
                errors.append("Please select a valid upcoming travel date.")
            if return_date and return_date < travel_date:
                errors.append("Return / check-out date cannot be before travel date.")
            if not accept_terms:
                errors.append("Please accept the booking confirmation checkbox.")

            if errors:
                for msg in errors:
                    flash(msg, "danger")
                return render_template(
                    "booking_confirm.html",
                    listing=listing,
                    user=sanitize_user(user),
                    passengers=passengers,
                    max_passengers=max_pax,
                    travel_date=travel_date,
                    return_date=return_date,
                    fare=fare,
                    service_fee_percent=app.config["SERVICE_FEE_PERCENT"],
                    today_str=today_str,
                ), 400

            try:
                booking = get_db().create_booking_atomic(
                    user_email=session["user_email"],
                    listing_id=listing_id,
                    passenger_name=passenger_name,
                    passenger_email=passenger_email,
                    passenger_phone=passenger_phone,
                    travel_date=travel_date,
                    return_date=return_date,
                    passengers=passengers,
                    special_requests=special_requests,
                    service_fee_percent=app.config["SERVICE_FEE_PERCENT"],
                )
            except (InsufficientAvailabilityError, InvalidStateError, NotFoundError) as exc:
                flash(str(exc), "warning")
                return redirect(url_for("search", type=listing.get("travel_type", "all")))
            except DatabaseError as exc:
                flash(str(exc), "danger")
                return redirect(url_for("book", listing_id=listing_id))

            sns_result = get_sns().send_booking_confirmation(booking)
            sns_status = sns_result.get("status", "failed")
            get_db().update_booking_sns_status(booking["booking_id"], sns_status)
            booking["sns_notification_status"] = sns_status

            flash(f"Booking confirmed! Your Booking ID is {booking['booking_id']}.", "success")
            return redirect(url_for("confirmation", booking_id=booking["booking_id"]))

        return render_template(
            "booking_confirm.html",
            listing=listing,
            user=sanitize_user(user),
            passengers=passengers,
            max_passengers=max_pax,
            travel_date=travel_date,
            return_date=return_date,
            fare=fare,
            service_fee_percent=app.config["SERVICE_FEE_PERCENT"],
            today_str=today_str,
        )

    @app.route("/bookings/<booking_id>/confirmation")
    @login_required
    def confirmation(booking_id: str):
        try:
            booking = get_db().get_booking(booking_id)
        except DatabaseError as exc:
            flash(str(exc), "danger")
            return redirect(url_for("my_bookings"))
        if not booking:
            flash("Booking not found.", "warning")
            return redirect(url_for("my_bookings"))
        if booking.get("user_email") != session["user_email"] and session.get("user_role") != "admin":
            flash("You are not authorized to view that booking.", "danger")
            return redirect(url_for("my_bookings"))
        return render_template("booking_success.html", booking=booking)

    @app.route("/my-bookings")
    @login_required
    def my_bookings():
        status_filter = request.args.get("status", "ALL").upper()
        try:
            bookings = get_db().list_bookings_by_user(session["user_email"])
        except DatabaseError as exc:
            flash(str(exc), "danger")
            bookings = []
        counts = {
            "ALL": len(bookings),
            "CONFIRMED": sum(1 for b in bookings if b.get("status") == "CONFIRMED"),
            "CANCELLED": sum(1 for b in bookings if b.get("status") == "CANCELLED"),
        }
        if status_filter in ("CONFIRMED", "CANCELLED"):
            bookings = [b for b in bookings if b.get("status") == status_filter]
        return render_template(
            "my_bookings.html",
            bookings=bookings,
            status_filter=status_filter,
            counts=counts,
        )

    @app.route("/bookings/<booking_id>/cancel", methods=["POST"])
    @login_required
    def cancel_booking(booking_id: str):
        try:
            existing = get_db().get_booking(booking_id)
            if not existing:
                flash("Booking not found.", "warning")
                return redirect(url_for("my_bookings"))
            if existing.get("user_email") != session["user_email"] and session.get("user_role") != "admin":
                flash("You are not authorized to cancel that booking.", "danger")
                return redirect(url_for("my_bookings"))
            cancelled = get_db().cancel_booking_atomic(booking_id)
            sns_res = get_sns().send_booking_cancellation(cancelled)
            get_db().update_booking_sns_status(booking_id, sns_res.get("status", "failed"))
            if is_local_mode():
                flash(
                    f"Booking {booking_id} cancelled, availability restored, and SNS notification simulated.",
                    "info",
                )
            else:
                flash(
                    f"Booking {booking_id} has been cancelled and your seat/room availability restored.",
                    "info",
                )
        except InvalidStateError as exc:
            flash(str(exc), "warning")
        except TravelGoError as exc:
            flash(str(exc), "danger")
        return redirect(url_for("my_bookings"))

    # -----------------------------------------------------------------------
    # HTML Routes — Administrator Panel
    # -----------------------------------------------------------------------
    @app.route("/admin/login", methods=["GET", "POST"])
    def admin_login():
        if session.get("user_role") == "admin":
            return redirect(url_for("admin_dashboard"))
        email = ""
        if request.method == "POST":
            email = request.form.get("email", "").strip().lower()
            password = request.form.get("password", "")
            try:
                user = get_db().get_user(email)
            except DatabaseError as exc:
                flash(str(exc), "danger")
                return render_template("admin/login.html", email=email), 500
            if not user or user.get("role") != "admin" or not check_password_hash(user.get("password_hash", ""), password):
                flash("Invalid administrator credentials.", "danger")
                return render_template("admin/login.html", email=email), 401
            session.clear()
            session.permanent = True
            session["user_email"] = user["email"]
            session["user_name"] = user["full_name"]
            session["user_role"] = "admin"
            flash("Welcome to the TravelGo Admin Console.", "success")
            return redirect(url_for("admin_dashboard"))
        return render_template("admin/login.html", email=email)

    @app.route("/admin")
    @admin_required
    def admin_dashboard():
        try:
            stats = get_db().get_dashboard_stats()
            recent_bookings = get_db().list_all_bookings()[:8]
            recent_notifications = get_db().list_notifications(limit=6)
        except DatabaseError as exc:
            flash(str(exc), "danger")
            stats = _compute_stats([], [], [])
            recent_bookings = []
            recent_notifications = []
        return render_template(
            "admin/dashboard.html",
            stats=stats,
            recent_bookings=recent_bookings,
            recent_notifications=recent_notifications,
        )

    @app.route("/admin/users")
    @admin_required
    def admin_users():
        try:
            users = [sanitize_user(u) for u in get_db().list_users()]
            all_bookings = get_db().list_all_bookings()
            counts: dict[str, int] = {}
            for b in all_bookings:
                em = b.get("user_email", "")
                counts[em] = counts.get(em, 0) + 1
            for u in users:
                if u:
                    u["booking_count"] = counts.get(u["email"], 0)
        except DatabaseError as exc:
            flash(str(exc), "danger")
            users = []
        return render_template("admin/users.html", users=users)

    @app.route("/admin/bookings")
    @admin_required
    def admin_bookings():
        status_filter = request.args.get("status", "ALL").upper()
        type_filter = request.args.get("type", "all").lower()
        try:
            bookings = get_db().list_all_bookings()
        except DatabaseError as exc:
            flash(str(exc), "danger")
            bookings = []
        total_count = len(bookings)
        if status_filter in ("CONFIRMED", "CANCELLED"):
            bookings = [b for b in bookings if b.get("status") == status_filter]
        if type_filter in VALID_TRAVEL_TYPES:
            bookings = [b for b in bookings if b.get("travel_type") == type_filter]
        return render_template(
            "admin/bookings.html",
            bookings=bookings,
            status_filter=status_filter,
            type_filter=type_filter,
            total_count=total_count,
        )

    @app.route("/admin/bookings/<booking_id>/cancel", methods=["POST"])
    @admin_required
    def admin_cancel_booking(booking_id: str):
        try:
            cancelled = get_db().cancel_booking_atomic(booking_id)
            sns_res = get_sns().send_booking_cancellation(cancelled)
            get_db().update_booking_sns_status(booking_id, sns_res.get("status", "failed"))
            flash(f"Booking {booking_id} cancelled by administrator.", "info")
        except TravelGoError as exc:
            flash(str(exc), "danger")
        return redirect(url_for("admin_bookings"))

    @app.route("/admin/listings", methods=["GET", "POST"])
    @admin_required
    def admin_listings():
        if request.method == "POST":
            try:
                payload = _parse_listing_payload(request.form)
                saved = get_db().upsert_listing(payload)
                flash(f"Listing {saved['listing_id']} saved successfully.", "success")
            except (ValueError, TravelGoError) as exc:
                flash(str(exc), "danger")
            return redirect(url_for("admin_listings"))

        type_filter = request.args.get("type", "all").lower()
        try:
            listings = get_db().list_listings(
                travel_type=None if type_filter == "all" else type_filter,
                include_inactive=True,
            )
        except DatabaseError as exc:
            flash(str(exc), "danger")
            listings = []
        return render_template(
            "admin/listings.html",
            listings=listings,
            type_filter=type_filter,
            today_str=date.today().isoformat(),
        )

    @app.route("/admin/listings/<listing_id>/toggle", methods=["POST"])
    @admin_required
    def admin_toggle_listing(listing_id: str):
        try:
            updated = get_db().toggle_listing_status(listing_id)
            flash(f"Listing {listing_id} is now {updated['status'].upper()}.", "success")
        except TravelGoError as exc:
            flash(str(exc), "danger")
        return redirect(url_for("admin_listings"))

    @app.route("/admin/listings/<listing_id>/delete", methods=["POST"])
    @admin_required
    def admin_delete_listing(listing_id: str):
        try:
            get_db().delete_listing(listing_id)
            flash(f"Listing {listing_id} deleted.", "info")
        except TravelGoError as exc:
            flash(str(exc), "danger")
        return redirect(url_for("admin_listings"))

    # -----------------------------------------------------------------------
    # REST API Endpoints (JSON)
    # -----------------------------------------------------------------------
    @app.route("/api/health", methods=["GET"])
    def api_health():
        stats = {}
        ok = True
        try:
            stats = get_db().get_dashboard_stats()
        except Exception:
            ok = False
        return jsonify(
            {
                "ok": ok,
                "service": app.config["APP_NAME"],
                "mode": app.extensions["mode"],
                "mode_reason": app.extensions["mode_reason"],
                "aws_region": app.config["AWS_REGION"],
                "sns_configured": bool(app.config["SNS_TOPIC_ARN"]),
                "tables": {
                    "users": app.config["DYNAMODB_USERS_TABLE"],
                    "listings": app.config["DYNAMODB_LISTINGS_TABLE"],
                    "bookings": app.config["DYNAMODB_BOOKINGS_TABLE"],
                },
                "stats": stats,
                "timestamp": utc_now_iso(),
            }
        ), (200 if ok else 503)

    @app.route("/api/listings", methods=["GET"])
    def api_get_listings():
        travel_type = request.args.get("type", "all").strip().lower()
        origin = request.args.get("origin", "").strip()
        destination = request.args.get("destination", "").strip()
        departure_date = request.args.get("departure_date", "").strip()
        sort_by = request.args.get("sort_by", "price_asc").strip()
        include_inactive = request.args.get("include_inactive", "false").lower() == "true" and session.get("user_role") == "admin"
        try:
            passengers = max(1, int(request.args.get("passengers", 1)))
        except ValueError:
            return jsonify({"ok": False, "error": "Invalid passengers count."}), 400
        max_price = None
        if request.args.get("max_price"):
            try:
                max_price = float(request.args["max_price"])
            except ValueError:
                return jsonify({"ok": False, "error": "Invalid max_price value."}), 400
        try:
            if include_inactive:
                items = get_db().list_listings(
                    travel_type=None if travel_type == "all" else travel_type,
                    include_inactive=True,
                )
            else:
                items = get_db().search_listings(
                    travel_type=travel_type,
                    origin=origin,
                    destination=destination,
                    departure_date=departure_date,
                    passengers=passengers,
                    max_price=max_price,
                    sort_by=sort_by,
                )
            return jsonify({"ok": True, "count": len(items), "listings": items})
        except DatabaseError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 500

    @app.route("/api/listings/<listing_id>", methods=["GET"])
    def api_get_listing(listing_id: str):
        try:
            item = get_db().get_listing(listing_id)
            if not item:
                return jsonify({"ok": False, "error": "Listing not found."}), 404
            return jsonify({"ok": True, "listing": item})
        except DatabaseError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 500

    @app.route("/api/listings", methods=["POST"])
    @admin_required
    def api_create_listing():
        data = request.get_json(silent=True) or request.form.to_dict()
        try:
            payload = _parse_listing_payload(data)
            saved = get_db().upsert_listing(payload)
            return jsonify({"ok": True, "listing": saved}), 201
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        except DatabaseError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 500

    @app.route("/api/listings/<listing_id>", methods=["PUT", "PATCH"])
    @admin_required
    def api_update_listing(listing_id: str):
        existing = get_db().get_listing(listing_id)
        if not existing:
            return jsonify({"ok": False, "error": "Listing not found."}), 404
        incoming = request.get_json(silent=True) or request.form.to_dict()
        merged = dict(existing)
        merged.update({k: v for k, v in incoming.items() if v is not None})
        try:
            payload = _parse_listing_payload(merged, is_update=True, existing_id=existing["listing_id"])
            saved = get_db().upsert_listing(payload)
            return jsonify({"ok": True, "listing": saved})
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        except DatabaseError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 500

    @app.route("/api/listings/<listing_id>", methods=["DELETE"])
    @admin_required
    def api_delete_listing(listing_id: str):
        try:
            get_db().delete_listing(listing_id)
            return jsonify({"ok": True, "deleted": listing_id.upper()})
        except NotFoundError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 404
        except DatabaseError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 500

    @app.route("/api/bookings", methods=["GET"])
    @login_required
    def api_list_bookings():
        try:
            if session.get("user_role") == "admin" and request.args.get("scope") == "all":
                items = get_db().list_all_bookings()
            else:
                items = get_db().list_bookings_by_user(session["user_email"])
            status_filter = request.args.get("status", "").upper()
            if status_filter in ("CONFIRMED", "CANCELLED"):
                items = [b for b in items if b.get("status") == status_filter]
            return jsonify({"ok": True, "count": len(items), "bookings": items})
        except DatabaseError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 500

    @app.route("/api/bookings/<booking_id>", methods=["GET"])
    @login_required
    def api_get_booking(booking_id: str):
        try:
            booking = get_db().get_booking(booking_id)
            if not booking:
                return jsonify({"ok": False, "error": "Booking not found."}), 404
            if booking.get("user_email") != session["user_email"] and session.get("user_role") != "admin":
                return jsonify({"ok": False, "error": "Forbidden."}), 403
            return jsonify({"ok": True, "booking": booking})
        except DatabaseError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 500

    @app.route("/api/bookings", methods=["POST"])
    @login_required
    def api_create_booking():
        data = request.get_json(silent=True) or {}
        listing_id = str(data.get("listing_id", "")).strip()
        passenger_name = str(data.get("passenger_name", session.get("user_name", ""))).strip()
        passenger_email = str(data.get("passenger_email", session.get("user_email", ""))).strip().lower()
        passenger_phone = str(data.get("passenger_phone", "")).strip()
        travel_date = str(data.get("travel_date", "")).strip()
        return_date = str(data.get("return_date", "")).strip()
        special_requests = str(data.get("special_requests", "")).strip()
        try:
            passengers = int(data.get("passengers", 1))
        except (ValueError, TypeError):
            return jsonify({"ok": False, "error": "Invalid passengers count."}), 400

        if not listing_id or len(passenger_name) < 2 or not EMAIL_RE.match(passenger_email) or not PHONE_RE.match(passenger_phone):
            return jsonify({"ok": False, "error": "Listing ID, valid name, email, and phone are required."}), 400
        if passengers < 1 or passengers > app.config["MAX_PASSENGERS_PER_BOOKING"]:
            return jsonify({"ok": False, "error": f"Passengers must be between 1 and {app.config['MAX_PASSENGERS_PER_BOOKING']}."}), 400
        if not travel_date:
            return jsonify({"ok": False, "error": "travel_date is required (YYYY-MM-DD)."}), 400

        try:
            booking = get_db().create_booking_atomic(
                user_email=session["user_email"],
                listing_id=listing_id,
                passenger_name=passenger_name,
                passenger_email=passenger_email,
                passenger_phone=passenger_phone,
                travel_date=travel_date,
                return_date=return_date,
                passengers=passengers,
                special_requests=special_requests,
                service_fee_percent=app.config["SERVICE_FEE_PERCENT"],
            )
            sns_res = get_sns().send_booking_confirmation(booking)
            booking["sns_notification_status"] = sns_res.get("status", "failed")
            get_db().update_booking_sns_status(booking["booking_id"], booking["sns_notification_status"])
            return jsonify({"ok": True, "booking": booking, "notification": sns_res}), 201
        except NotFoundError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 404
        except (InsufficientAvailabilityError, InvalidStateError) as exc:
            return jsonify({"ok": False, "error": str(exc)}), 409
        except DatabaseError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 500

    @app.route("/api/bookings/<booking_id>/cancel", methods=["PUT", "POST"])
    @login_required
    def api_cancel_booking(booking_id: str):
        try:
            existing = get_db().get_booking(booking_id)
            if not existing:
                return jsonify({"ok": False, "error": "Booking not found."}), 404
            if existing.get("user_email") != session["user_email"] and session.get("user_role") != "admin":
                return jsonify({"ok": False, "error": "Forbidden."}), 403
            cancelled = get_db().cancel_booking_atomic(booking_id)
            sns_res = get_sns().send_booking_cancellation(cancelled)
            cancelled["sns_notification_status"] = sns_res.get("status", "failed")
            get_db().update_booking_sns_status(booking_id, cancelled["sns_notification_status"])
            return jsonify({"ok": True, "booking": cancelled, "notification": sns_res})
        except InvalidStateError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 409
        except DatabaseError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 500

    @app.route("/api/bookings/<booking_id>", methods=["DELETE"])
    @admin_required
    def api_delete_booking(booking_id: str):
        try:
            get_db().delete_booking(booking_id)
            return jsonify({"ok": True, "deleted": booking_id.upper()})
        except NotFoundError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 404
        except DatabaseError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 500

    @app.route("/api/notifications", methods=["GET"])
    @login_required
    def api_notifications():
        if session.get("user_role") == "admin":
            items = get_db().list_notifications(limit=50)
        else:
            items = get_db().list_notifications(recipient_email=session["user_email"], limit=50)
        return jsonify({"ok": True, "mode": app.extensions["mode"], "count": len(items), "notifications": items})

    @app.route("/api/stats", methods=["GET"])
    @admin_required
    def api_stats():
        try:
            return jsonify({"ok": True, "mode": app.extensions["mode"], "stats": get_db().get_dashboard_stats()})
        except DatabaseError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 500

    # -----------------------------------------------------------------------
    # Error Handlers
    # -----------------------------------------------------------------------
    @app.errorhandler(400)
    def bad_request(error):
        msg = getattr(error, "description", "The request could not be processed.")
        if request.path.startswith("/api/"):
            return jsonify({"ok": False, "error": msg}), 400
        return render_template("errors/404.html", code=400, title="Bad Request", message=msg), 400

    @app.errorhandler(404)
    def not_found(_error):
        if request.path.startswith("/api/"):
            return jsonify({"ok": False, "error": "API endpoint not found."}), 404
        return (
            render_template(
                "errors/404.html",
                code=404,
                title="Page Not Found",
                message="The page you're looking for doesn't exist or has been moved.",
            ),
            404,
        )

    @app.errorhandler(500)
    def server_error(_error):
        if request.path.startswith("/api/"):
            return jsonify({"ok": False, "error": "Internal server error."}), 500
        return render_template("errors/500.html"), 500

    return app


# Module-level Flask app for Gunicorn (`gunicorn app:app`)
app = create_app()


def _main() -> None:
    parser = argparse.ArgumentParser(description="TravelGo Flask Application")
    parser.add_argument("--init-aws", action="store_true", help="Create DynamoDB tables and GSIs in AWS")
    parser.add_argument("--seed-aws", action="store_true", help="Seed sample listings into AWS DynamoDB")
    parser.add_argument("--reset-demo", action="store_true", help="Reset instance/demo_data.json to default sample data")
    parser.add_argument("--host", default="127.0.0.1", help="Host interface to bind (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", Config.PORT)), help="Port to bind")
    args = parser.parse_args()

    if args.init_aws:
        init_aws_tables()
        return
    if args.seed_aws:
        seed_aws_data()
        return
    if args.reset_demo:
        LocalDemoDBService(Config.DEMO_DATA_FILE).ensure_initialized(force_reset=True)
        print(f"Reset local demo data at {Config.DEMO_DATA_FILE}")
        return

    logger.info("Starting TravelGo in %s mode on http://%s:%d", app.extensions["mode"].upper(), args.host, args.port)
    app.run(host=args.host, port=args.port, debug=Config.DEBUG)


if __name__ == "__main__":
    _main()
