from flask import Blueprint, render_template, request
from backend.data.demo_data import POPULAR_DESTINATIONS, TRAVEL_OFFERS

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
