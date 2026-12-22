from flask import Blueprint, jsonify, request, session
from backend.services.booking_service import (
    search_listings,
    get_seat_map,
    create_booking,
    get_bookings,
    cancel_booking,
)

api_bp = Blueprint("api", __name__)


@api_bp.route("/search", methods=["GET"])
def api_search():
    """Travel search API for Bus, Train, Flight, and Hotel."""
    category = request.args.get("category", "flight")
    origin = request.args.get("origin", "")
    destination = request.args.get("destination", "")
    results = search_listings(category, origin, destination)
    return jsonify({"category": category, "count": len(results), "results": results}), 200


@api_bp.route("/seats/<category>/<item_id>", methods=["GET"])
def api_seats(category: str, item_id: str):
    """Seat selection API."""
    seat_map = get_seat_map(category, item_id)
    if not seat_map:
        return jsonify({"error": "Listing not found"}), 404
    return jsonify(seat_map), 200


@api_bp.route("/bookings", methods=["GET"])
def api_my_bookings():
    """My Bookings API."""
    user_email = session.get("user_email")
    bookings = get_bookings(user_email)
    return jsonify({"count": len(bookings), "bookings": bookings}), 200


@api_bp.route("/bookings", methods=["POST"])
def api_create_booking():
    """Booking creation API."""
    data = request.get_json(silent=True) or {}
    booking, error = create_booking(
        user_email=session.get("user_email", data.get("passenger_email", "guest@travelgo.com")),
        category=data.get("category", "flight"),
        item_id=data.get("item_id", ""),
        travel_date=data.get("travel_date", "2026-12-28"),
        seats=data.get("seats", "1A"),
        passenger_name=data.get("passenger_name", ""),
        passenger_email=data.get("passenger_email", ""),
        passenger_phone=data.get("passenger_phone", ""),
    )
    if error:
        return jsonify({"error": error}), 400
    return jsonify({"message": "Booking confirmed", "booking": booking}), 201


@api_bp.route("/bookings/cancel/<booking_ref>", methods=["POST"])
def api_cancel_booking(booking_ref: str):
    """Booking cancellation API."""
    booking, error = cancel_booking(booking_ref)
    if error:
        status_code = 404 if error == "Booking not found." else 400
        return jsonify({"error": error}), status_code
    return jsonify({"message": "Booking cancelled", "booking": booking}), 200
