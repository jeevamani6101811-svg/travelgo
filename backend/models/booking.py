from dataclasses import dataclass, field
from datetime import datetime, timezone


@dataclass
class Booking:
    """Booking model representing a Bus, Train, Flight, or Hotel reservation."""

    booking_ref: str
    user_email: str
    category: str
    item_id: str
    operator: str
    origin: str
    destination: str
    travel_date: str
    seats: str
    passenger_name: str
    passenger_email: str
    passenger_phone: str
    price: float
    status: str = "Confirmed"
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self) -> dict:
        return {
            "booking_ref": self.booking_ref,
            "user_email": self.user_email,
            "category": self.category,
            "item_id": self.item_id,
            "operator": self.operator,
            "origin": self.origin,
            "destination": self.destination,
            "travel_date": self.travel_date,
            "seats": self.seats,
            "passenger_name": self.passenger_name,
            "passenger_email": self.passenger_email,
            "passenger_phone": self.passenger_phone,
            "price": self.price,
            "status": self.status,
            "created_at": self.created_at,
        }
