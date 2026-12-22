from pathlib import Path
from flask import Flask, jsonify, request
from config.settings import Config


def create_app() -> Flask:
    """Application factory for the TravelGo Flask app."""
    base_dir = Path(__file__).resolve().parent.parent
    template_dir = base_dir / "frontend" / "templates"
    static_dir = base_dir / "frontend" / "static"

    app = Flask(
        __name__,
        template_folder=str(template_dir),
        static_folder=str(static_dir),
    )
    app.config.from_object(Config)

    from backend.routes.main import main_bp
    from backend.routes.auth import auth_bp
    from backend.routes.booking import booking_bp
    from backend.routes.api import api_bp

    app.register_blueprint(main_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(booking_bp, url_prefix="/bookings")
    app.register_blueprint(api_bp, url_prefix="/api")

    @app.errorhandler(404)
    def not_found(_err):
        if request.path.startswith("/api/"):
            return jsonify({"error": "Endpoint not found"}), 404
        return "Page not found", 404

    return app
