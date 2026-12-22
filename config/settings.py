import os
from datetime import timedelta
from dotenv import load_dotenv

load_dotenv()


class Config:
    """Application configuration loaded from environment variables."""

    SECRET_KEY = os.getenv("SECRET_KEY", "travelgo-dev-secret-key")
    DEBUG = os.getenv("FLASK_DEBUG", "True").lower() in ("true", "1", "yes")
    APP_NAME = os.getenv("APP_NAME", "TravelGo")

    # Runtime Mode: 'local' (demo), 'aws' (DynamoDB), or 'auto'
    TRAVELGO_MODE = os.getenv("TRAVELGO_MODE", "local").lower()

    # Secure Session Configuration
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = os.getenv("SESSION_COOKIE_SECURE", "False").lower() in ("true", "1", "yes")
    PERMANENT_SESSION_LIFETIME = timedelta(hours=2)

    # AWS Configuration (never hardcode credentials; uses boto3 default chain)
    AWS_REGION = os.getenv("AWS_REGION", "us-east-1")
    DYNAMODB_TABLE_USERS = os.getenv("DYNAMODB_TABLE_USERS", "Users")
    DYNAMODB_TABLE_BOOKINGS = os.getenv("DYNAMODB_TABLE_BOOKINGS", "Bookings")
    SNS_TOPIC_ARN = os.getenv("SNS_TOPIC_ARN", "")
