from dataclasses import dataclass, field
from datetime import datetime, timezone
from werkzeug.security import generate_password_hash, check_password_hash


@dataclass
class User:
    """User model with Werkzeug password hashing."""

    id: str
    full_name: str
    email: str
    password_hash: str
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    @classmethod
    def create(cls, user_id: str, full_name: str, email: str, password: str) -> "User":
        return cls(
            id=user_id,
            full_name=full_name.strip(),
            email=email.strip().lower(),
            password_hash=generate_password_hash(password),
        )

    def verify_password(self, password: str) -> bool:
        return check_password_hash(self.password_hash, password)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "full_name": self.full_name,
            "email": self.email,
            "created_at": self.created_at,
        }
