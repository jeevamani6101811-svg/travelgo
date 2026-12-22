# TravelGo

A lightweight, modular full-stack travel booking web application built with **Python Flask** and **Bootstrap 5**, supporting **Bus**, **Train**, **Flight**, and **Hotel** bookings using demo data (with AWS service placeholders for DynamoDB, SNS, IAM, and EC2).

## Project Structure

```text
travelgo/
├── aws_services/          # AWS service placeholders (DynamoDB, SNS)
│   ├── __init__.py
│   ├── dynamodb.py
│   └── sns.py
├── backend/               # Modular Flask backend
│   ├── __init__.py        # Application factory
│   ├── data/
│   │   └── demo_data.py   # Demo travel listings & bookings
│   └── routes/
│       ├── main.py        # Home & category routes
│       └── booking.py     # Booking creation & listing routes
├── config/                # Environment-based configuration
│   └── settings.py
├── frontend/              # Reusable Bootstrap 5 UI
│   ├── static/
│   │   ├── css/style.css
│   │   └── js/app.js
│   └── templates/
│       ├── base.html
│       ├── index.html
│       ├── bookings.html
│       └── components/
│           ├── navbar.html
│           ├── footer.html
│           └── booking_card.html
├── .env.example
├── README.md
├── requirements.txt
└── run.py                 # Application entry point
```

## Quick Start

1. Create and activate a virtual environment:
   ```bash
   python -m venv .venv
   # Windows:
   .venv\Scripts\activate
   # macOS/Linux:
   source .venv/bin/activate
   ```
2. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
3. Copy `.env.example` to `.env` and adjust values if needed.
4. Run the application:
   ```bash
   python run.py
   ```
5. Open `http://localhost:5000` in your browser.

## AWS EC2 Deployment
See [deploy/EC2_DEPLOYMENT.md](deploy/EC2_DEPLOYMENT.md) and [deploy/deployment.sh](deploy/deployment.sh) for Ubuntu Linux, Gunicorn, Nginx, and IAM instance role setup.

## Architecture Overview
- **Frontend (`frontend/`)**: Bootstrap 5 responsive UI with reusable components (`navbar.html`, `footer.html`, `booking_card.html`), interactive seat selection, and flash alerts.
- **Backend (`backend/`)**: Modular Flask application factory (`backend/__init__.py`) with Blueprints for pages (`main.py`, `booking.py`), session-based authentication (`auth.py`), and JSON REST APIs (`api.py`), backed by `services/` and `models/`.
- **AWS Services (`aws_services/`)**: `dynamodb.py` (`Users` & `Bookings` tables with GSIs) and `sns.py` (booking & cancellation email notifications) using `boto3` default credential provider chain (EC2 IAM Role).
- **Configuration (`config/`)**: Environment-based settings (`settings.py`) and secret/config scanner (`security_check.py`).
