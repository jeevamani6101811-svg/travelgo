from flask import Blueprint, render_template, request, session, redirect, url_for, flash
from backend.data.demo_data import POPULAR_DESTINATIONS, TRAVEL_OFFERS
from backend.services.booking_service import get_bookings

main_bp = Blueprint("main", __name__)


@main_bp.route("/")
def index():
    """Render the TravelGo home page with search, destinations, and offers."""
    category = request.args.get("category", "flight").lower()
    return render_template(
        "index.html",
        category=category,
        destinations=POPULAR_DESTINATIONS,
        offers=TRAVEL_OFFERS,
    )


@main_bp.route("/profile", methods=["GET", "POST"])
def profile():
    """Render user profile page with booking statistics."""
    if not session.get("user_email"):
        flash("Please sign in to view your profile.", "info")
        return redirect(url_for("auth.login"))

    if request.method == "POST":
        new_name = request.form.get("full_name", "").strip()
        if len(new_name) >= 2:
            session["user_name"] = new_name
            flash("Profile updated successfully.", "success")
        else:
            flash("Name must be at least 2 characters.", "danger")

    bookings = get_bookings(session.get("user_email"), session.get("user_id"))
    stats = {
        "total": len(bookings),
        "confirmed": sum(1 for b in bookings if b.get("status") == "Confirmed"),
        "cancelled": sum(1 for b in bookings if b.get("status") == "Cancelled"),
    }
    return render_template("profile.html", stats=stats)
