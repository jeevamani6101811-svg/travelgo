from unittest.mock import MagicMock, patch
import pytest

from backend import create_app
from aws_services import dynamodb, sns
from config.settings import Config


@pytest.fixture
def client():
    app = create_app()
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


def test_01_user_registration(client):
    resp = client.post(
        "/register",
        data={"full_name": "Test User", "email": "testuser1@travelgo.com", "password": "password123"},
        follow_redirects=False,
    )
    assert resp.status_code == 302


def test_02_user_login_and_logout(client):
    client.post("/register", data={"full_name": "Login User", "email": "login@travelgo.com", "password": "password123"})
    assert client.get("/logout", follow_redirects=False).status_code == 302
    resp = client.post("/login", data={"email": "login@travelgo.com", "password": "password123"}, follow_redirects=False)
    assert resp.status_code == 302


def test_03_search_buses(client):
    resp = client.get("/api/search?category=bus")
    assert resp.status_code == 200
    assert resp.get_json()["count"] >= 1


def test_04_search_trains(client):
    resp = client.get("/api/search?category=train")
    assert resp.status_code == 200
    assert resp.get_json()["count"] >= 1


def test_05_search_flights(client):
    resp = client.get("/api/search?category=flight")
    assert resp.status_code == 200
    assert resp.get_json()["count"] >= 1


def test_06_search_hotels(client):
    resp = client.get("/api/search?category=hotel")
    assert resp.status_code == 200
    assert resp.get_json()["count"] >= 1


def test_07_seat_selection(client):
    resp = client.get("/api/seats/flight/FLT-301")
    assert resp.status_code == 200
    assert len(resp.get_json()["seats"]) == 20


def test_08_passenger_details_submission(client):
    resp = client.post(
        "/bookings/passenger",
        data={"category": "flight", "item_id": "FLT-301", "seats": "2A", "travel_date": "2026-12-28"},
    )
    assert resp.status_code == 200
    assert b"Passenger Details" in resp.data


def test_09_booking_creation(client):
    resp = client.post(
        "/api/bookings",
        json={"category": "flight", "item_id": "FLT-301", "passenger_name": "Test User", "seats": "2A"},
    )
    assert resp.status_code == 201
    assert resp.get_json()["booking"]["status"] == "Confirmed"


def test_10_booking_storage_dynamodb_mocked():
    mock_table = MagicMock()
    with patch("aws_services.dynamodb._get_dynamodb_resource") as mock_res:
        mock_res.return_value.Table.return_value = mock_table
        err = dynamodb.put_booking({"booking_id": "TG-9001", "total_price": 150})
        assert err is None
        mock_table.put_item.assert_called_once()


def test_11_booking_confirmation_sns_mocked():
    Config.SNS_TOPIC_ARN = "arn:aws:sns:us-east-1:123456789012:travelgo-test"
    mock_client = MagicMock()
    with patch("aws_services.sns._get_sns_client", return_value=mock_client):
        err = sns.send_booking_confirmation({
            "booking_ref": "TG-9001",
            "category": "Flight",
            "origin": "NYC",
            "destination": "MIA",
            "status": "Confirmed",
        })
        assert err is None
        mock_client.publish.assert_called_once()
    Config.SNS_TOPIC_ARN = ""


def test_12_my_bookings_dashboard(client):
    resp = client.get("/bookings/")
    assert resp.status_code == 200
    assert b"My Bookings" in resp.data


def test_13_booking_cancellation(client):
    r = client.post("/api/bookings", json={"category": "bus", "item_id": "BUS-101", "passenger_name": "Cancel User"})
    ref = r.get_json()["booking"]["booking_ref"]
    resp = client.post(f"/api/bookings/cancel/{ref}")
    assert resp.status_code == 200
    assert resp.get_json()["booking"]["status"] == "Cancelled"


def test_14_cancellation_update_dynamodb_mocked():
    mock_table = MagicMock()
    with patch("aws_services.dynamodb._get_dynamodb_resource") as mock_res:
        mock_res.return_value.Table.return_value = mock_table
        err = dynamodb.update_booking_status_db("TG-9001", "Cancelled")
        assert err is None
        mock_table.update_item.assert_called_once()


def test_15_cancellation_sns_mocked():
    Config.SNS_TOPIC_ARN = "arn:aws:sns:us-east-1:123456789012:travelgo-test"
    mock_client = MagicMock()
    with patch("aws_services.sns._get_sns_client", return_value=mock_client):
        err = sns.send_booking_cancellation({
            "booking_ref": "TG-9001",
            "category": "Flight",
            "origin": "NYC",
            "destination": "MIA",
            "status": "Cancelled",
        })
        assert err is None
        mock_client.publish.assert_called_once()
    Config.SNS_TOPIC_ARN = ""


def test_16_unauthorized_login_protection(client):
    resp = client.post("/login", data={"email": "nobody@travelgo.com", "password": "wrong"})
    assert resp.status_code == 401


def test_17_invalid_input_handling(client):
    resp = client.post("/api/bookings", json={"category": "flight", "item_id": "INVALID", "passenger_name": ""})
    assert resp.status_code == 400


def test_18_mobile_responsiveness_viewport(client):
    resp = client.get("/")
    assert resp.status_code == 200
    assert b'name="viewport"' in resp.data
    assert b"navbar-toggler" in resp.data
