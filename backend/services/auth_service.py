import re
import uuid
from typing import Optional, Tuple
from werkzeug.security import check_password_hash
from backend.models.user import User
from aws_services.dynamodb import is_aws_dynamodb_enabled, put_user, get_user_by_email_db

# In-memory demo user store (pre-seeded with a demo traveler)
_DEMO_USERS: dict[str, User] = {
    "demo@travelgo.com": User.create("USR-1001", "Alex Morgan", "demo@travelgo.com", "TravelGo123")
}

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def register_user(full_name: str, email: str, password: str) -> Tuple[Optional[User], Optional[str]]:
    """Validate and register a new user (DynamoDB or local demo mode)."""
    full_name = (full_name or "").strip()
    email = (email or "").strip().lower()
    password = password or ""

    if len(full_name) < 2:
        return None, "Full name must be at least 2 characters."
    if not _EMAIL_RE.match(email):
        return None, "Please provide a valid email address."
    if len(password) < 6:
        return None, "Password must be at least 6 characters."

    if is_aws_dynamodb_enabled():
        if get_user_by_email_db(email):
            return None, "An account with this email already exists."
        user = User.create(f"USR-{uuid.uuid4().hex[:8].upper()}", full_name, email, password)
        err = put_user({
            "user_id": user.id,
            "name": user.full_name,
            "email": user.email,
            "password_hash": user.password_hash,
            "created_at": user.created_at,
        })
        if err:
            return None, err
        return user, None

    if email in _DEMO_USERS:
        return None, "An account with this email already exists."

    user = User.create(f"USR-{uuid.uuid4().hex[:6].upper()}", full_name, email, password)
    _DEMO_USERS[email] = user
    return user, None


def authenticate_user(email: str, password: str) -> Tuple[Optional[User], Optional[str]]:
    """Verify user credentials (DynamoDB or local demo mode)."""
    email = (email or "").strip().lower()
    password = password or ""

    if not email or not password:
        return None, "Email and password are required."

    if is_aws_dynamodb_enabled():
        item = get_user_by_email_db(email)
        if not item or not check_password_hash(item["password_hash"], password):
            return None, "Invalid email or password."
        return User(
            id=item["user_id"],
            full_name=item["name"],
            email=item["email"],
            password_hash=item["password_hash"],
            created_at=item.get("created_at", ""),
        ), None

    user = _DEMO_USERS.get(email)
    if not user or not user.verify_password(password):
        return None, "Invalid email or password."

    return user, None


def get_user_by_email(email: str) -> Optional[User]:
    return _DEMO_USERS.get((email or "").strip().lower())
