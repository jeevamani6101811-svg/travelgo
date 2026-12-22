import uuid
from datetime import datetime, timezone
from typing import Optional, Tuple

from backend.data.demo_data import DEMO_LISTINGS, DEMO_BOOKINGS
from backend.models.booking import Booking
from aws_services.dynamodb import (
    is_aws_dynamodb_enabled,
    put_booking,
    get_bookings_by_user_id_db,
    update_booking_status_db,
)
from aws_services.sns import send_booking_confirmation, send_booking_cancellation

_OCCUPIED_SEATS = {"1B", "2C", "3A"}


def search_listings(category: str, origin: str = "", destination: str = "") -> list[dict]:
    """Search demo travel listings by category, origin, and destination."""
    cat = (category or "flight").lower()
    if cat not in DEMO_LISTINGS:
        cat = "flight"

    results = DEMO_LISTINGS[cat]
    if origin:
        filtered = [i for i in results if origin.lower() in i["origin"].lower()]
        if filtered:
            results = filtered
    if destination:
        filtered = [i for i in results if destination.lower() in i["destination"].lower()]
        if filtered:
            results = filtered
    return results


def find_listing(category: str, item_id: str) -> Optional[dict]:
    """Find a single listing by category and ID."""
    return next(
        (item for item in DEMO_LISTINGS.get((category or "").lower(), []) if item["id"] == item_id),
        None,
    )


def get_seat_map(category: str, item_id: str) -> Optional[dict]:
    """Return seat availability for a listing."""
    item = find_listing(category, item_id)
    if not item:
        return None
    seats = []
    for row in ("1", "2", "3", "4", "5"):
        for col in ("A", "B", "C", "D"):
            sid = f"{row}{col}"
            seats.append({"seat_id": sid, "available": sid not in _OCCUPIED_SEATS})
    return {"item_id": item_id, "category": category, "seats": seats}


def create_booking(
    user_email: str,
    category: str,
    item_id: str,
    travel_date: str,
    seats: str,
    passenger_name: str,
    passenger_email: str,
    passenger_phone: str,
    user_id: str = "GUEST",
) -> Tuple[Optional[dict], Optional[str]]:
    """Validate and create a new booking (DynamoDB or local demo mode)."""
    item = find_listing(category, item_id)
    if not item:
        return None, "Selected travel option was not found."

    passenger_name = (passenger_name or "").strip()
    if len(passenger_name) < 2:
        return None, "Passenger name is required."

    booking_id = f"TG-{uuid.uuid4().hex[:6].upper()}"

    if is_aws_dynamodb_enabled():
        db_item = {
            "booking_id": booking_id,
            "user_id": user_id or "GUEST",
            "travel_type": category.title(),
            "source": item["origin"],
            "destination": item["destination"],
            "travel_date": travel_date or "2026-12-28",
            "passenger_details": {
                "name": passenger_name,
                "email": (passenger_email or "").strip(),
                "phone": (passenger_phone or "").strip(),
            },
            "selected_seats": seats or "1A",
            "total_price": item["price"],
            "booking_status": "Confirmed",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "operator": item["operator"],
        }
        err = put_booking(db_item)
        if err:
            return None, err
        result = {
            "booking_ref": booking_id,
            "category": db_item["travel_type"],
            "operator": item["operator"],
            "origin": item["origin"],
            "destination": item["destination"],
            "travel_date": db_item["travel_date"],
            "seats": db_item["selected_seats"],
            "passenger_name": passenger_name,
            "price": item["price"],
            "status": "Confirmed",
        }
        send_booking_confirmation(result)
        return result, None

    booking = Booking(
        booking_ref=f"TG-{1001 + len(DEMO_BOOKINGS)}",
        user_email=user_email or "guest@travelgo.com",
        category=category.title(),
        item_id=item["id"],
        operator=item["operator"],
        origin=item["origin"],
        destination=item["destination"],
        travel_date=travel_date or "2026-12-28",
        seats=seats or "1A",
        passenger_name=passenger_name,
        passenger_email=(passenger_email or "").strip(),
        passenger_phone=(passenger_phone or "").strip(),
        price=item["price"],
    )
    booking_dict = booking.to_dict()
    DEMO_BOOKINGS.insert(0, booking_dict)
    send_booking_confirmation(booking_dict)
    return booking_dict, None


def get_bookings(user_email: Optional[str] = None, user_id: Optional[str] = None) -> list[dict]:
    """Return bookings (DynamoDB by user_id or local demo mode)."""
    if is_aws_dynamodb_enabled():
        items = get_bookings_by_user_id_db(user_id or "GUEST")
        return [
            {
                "booking_ref": i["booking_id"],
                "category": i.get("travel_type", ""),
                "operator": i.get("operator", "TravelGo"),
                "origin": i.get("source", ""),
                "destination": i.get("destination", ""),
                "travel_date": i.get("travel_date", ""),
                "seats": i.get("selected_seats", ""),
                "passenger_name": i.get("passenger_details", {}).get("name", ""),
                "price": i.get("total_price", 0),
                "status": i.get("booking_status", "Confirmed"),
            }
            for i in items
        ]

    if not user_email:
        return DEMO_BOOKINGS
    return [b for b in DEMO_BOOKINGS if b.get("user_email", "demo@travelgo.com") == user_email or b.get("user_email") is None]


def cancel_booking(booking_ref: str) -> Tuple[Optional[dict], Optional[str]]:
    """Cancel a booking by reference (DynamoDB or local demo mode)."""
    if is_aws_dynamodb_enabled():
        err = update_booking_status_db(booking_ref, "Cancelled")
        if err:
            return None, err
        result = {"booking_ref": booking_ref, "status": "Cancelled"}
        send_booking_cancellation(result)
        return result, None

    for b in DEMO_BOOKINGS:
        if b["booking_ref"] == booking_ref:
            if b["status"] == "Cancelled":
                return None, "Booking is already cancelled."
            b["status"] = "Cancelled"
            send_booking_cancellation(b)
            return b, None
    return None, "Booking not found."
