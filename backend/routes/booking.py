from flask import Blueprint, render_template, request, redirect, url_for, flash, session
from backend.services.booking_service import (
    search_listings,
    find_listing,
    create_booking,
    get_bookings,
    cancel_booking as cancel_booking_service,
)

booking_bp = Blueprint("booking", __name__)


@booking_bp.route("/")
def list_bookings():
    """Display the My Bookings dashboard."""
    bookings = get_bookings(session.get("user_email"))
    return render_template("bookings.html", bookings=bookings)


@booking_bp.route("/search")
def search():
    """Display search results for the selected category and route."""
    category = request.args.get("category", "flight").lower()
    origin = request.args.get("origin", "").strip()
    destination = request.args.get("destination", "").strip()
    travel_date = request.args.get("travel_date", "2026-12-28")
    listings = search_listings(category, origin, destination)

    return render_template(
        "search_results.html",
        category=category,
        origin=origin,
        destination=destination,
        travel_date=travel_date,
        listings=listings,
    )


@booking_bp.route("/seats/<category>/<item_id>")
def select_seats(category: str, item_id: str):
    """Display interactive seat/room selection page."""
    item = find_listing(category, item_id)
    if not item:
        flash("Selected travel option was not found.", "danger")
        return redirect(url_for("main.index"))
    travel_date = request.args.get("travel_date", "2026-12-28")
    return render_template("seat_selection.html", category=category, item=item, travel_date=travel_date)


@booking_bp.route("/passenger", methods=["GET", "POST"])
def passenger_details():
    """Display passenger details form."""
    category = request.values.get("category", "flight")
    item_id = request.values.get("item_id", "")
    seats = request.values.get("seats", "1A")
    travel_date = request.values.get("travel_date", "2026-12-28")
    item = find_listing(category, item_id)
    if not item:
        flash("Selected travel option was not found.", "danger")
        return redirect(url_for("main.index"))
    return render_template(
        "passenger_details.html",
        category=category,
        item=item,
        seats=seats,
        travel_date=travel_date,
    )


@booking_bp.route("/confirm", methods=["POST"])
def confirm_booking():
    """Create a demo booking and show the confirmation page."""
    booking, error = create_booking(
        user_email=session.get("user_email", request.form.get("passenger_email", "guest@travelgo.com")),
        category=request.form.get("category", "flight"),
        item_id=request.form.get("item_id", ""),
        travel_date=request.form.get("travel_date", "2026-12-28"),
        seats=request.form.get("seats", "1A"),
        passenger_name=request.form.get("passenger_name", ""),
        passenger_email=request.form.get("passenger_email", ""),
        passenger_phone=request.form.get("passenger_phone", ""),
    )
    if error:
        flash(error, "danger")
        return redirect(url_for("main.index"))
    return render_template("booking_confirmation.html", booking=booking)


@booking_bp.route("/cancel/<booking_ref>", methods=["POST"])
def cancel_booking(booking_ref: str):
    """Cancel a demo booking."""
    _, error = cancel_booking_service(booking_ref)
    if error:
        flash(error, "danger")
    else:
        flash(f"Booking {booking_ref} has been cancelled.", "warning")
    return redirect(url_for("booking.list_bookings"))
