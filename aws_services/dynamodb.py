"""Amazon DynamoDB integration using boto3."""

import logging
from decimal import Decimal
from typing import Optional

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError

from config.settings import Config

logger = logging.getLogger(__name__)


def _get_dynamodb_resource():
    return boto3.resource("dynamodb", region_name=Config.AWS_REGION)


def is_aws_dynamodb_enabled() -> bool:
    """Return True if DynamoDB should be used based on TRAVELGO_MODE."""
    if Config.TRAVELGO_MODE == "local":
        return False
    if Config.TRAVELGO_MODE == "aws":
        return True
    # auto mode: check if credentials & table are reachable
    try:
        client = boto3.client("dynamodb", region_name=Config.AWS_REGION)
        client.describe_table(TableName=Config.DYNAMODB_TABLE_USERS)
        return True
    except (BotoCoreError, ClientError, NoCredentialsError):
        return False


def ensure_tables_exist() -> dict:
    """Create Users and Bookings DynamoDB tables if they do not exist."""
    client = boto3.client("dynamodb", region_name=Config.AWS_REGION)
    created = []

    try:
        existing = client.list_tables().get("TableNames", [])

        if Config.DYNAMODB_TABLE_USERS not in existing:
            client.create_table(
                TableName=Config.DYNAMODB_TABLE_USERS,
                KeySchema=[{"AttributeName": "user_id", "KeyType": "HASH"}],
                AttributeDefinitions=[
                    {"AttributeName": "user_id", "AttributeType": "S"},
                    {"AttributeName": "email", "AttributeType": "S"},
                ],
                GlobalSecondaryIndexes=[
                    {
                        "IndexName": "email-index",
                        "KeySchema": [{"AttributeName": "email", "KeyType": "HASH"}],
                        "Projection": {"ProjectionType": "ALL"},
                    }
                ],
                BillingMode="PAY_PER_REQUEST",
            )
            created.append(Config.DYNAMODB_TABLE_USERS)

        if Config.DYNAMODB_TABLE_BOOKINGS not in existing:
            client.create_table(
                TableName=Config.DYNAMODB_TABLE_BOOKINGS,
                KeySchema=[{"AttributeName": "booking_id", "KeyType": "HASH"}],
                AttributeDefinitions=[
                    {"AttributeName": "booking_id", "AttributeType": "S"},
                    {"AttributeName": "user_id", "AttributeType": "S"},
                ],
                GlobalSecondaryIndexes=[
                    {
                        "IndexName": "user_id-index",
                        "KeySchema": [{"AttributeName": "user_id", "KeyType": "HASH"}],
                        "Projection": {"ProjectionType": "ALL"},
                    }
                ],
                BillingMode="PAY_PER_REQUEST",
            )
            created.append(Config.DYNAMODB_TABLE_BOOKINGS)

        return {"status": "ok", "created": created}
    except (BotoCoreError, ClientError) as exc:
        logger.error("DynamoDB table creation error: %s", exc)
        return {"status": "error", "error": str(exc)}


def put_user(user_item: dict) -> Optional[str]:
    """Insert a user into the Users table. Returns error string or None."""
    try:
        table = _get_dynamodb_resource().Table(Config.DYNAMODB_TABLE_USERS)
        table.put_item(Item=user_item)
        return None
    except (BotoCoreError, ClientError, NoCredentialsError) as exc:
        logger.error("DynamoDB put_user failed: %s", exc)
        return "Database error while creating user."


def get_user_by_email_db(email: str) -> Optional[dict]:
    """Query Users table by email using email-index GSI."""
    try:
        table = _get_dynamodb_resource().Table(Config.DYNAMODB_TABLE_USERS)
        resp = table.query(
            IndexName="email-index",
            KeyConditionExpression=Key("email").eq(email.strip().lower()),
            Limit=1,
        )
        items = resp.get("Items", [])
        return items[0] if items else None
    except (BotoCoreError, ClientError, NoCredentialsError) as exc:
        logger.error("DynamoDB get_user_by_email_db failed: %s", exc)
        return None


def put_booking(booking_item: dict) -> Optional[str]:
    """Insert a booking into the Bookings table. Returns error string or None."""
    try:
        item = dict(booking_item)
        item["total_price"] = Decimal(str(item["total_price"]))
        table = _get_dynamodb_resource().Table(Config.DYNAMODB_TABLE_BOOKINGS)
        table.put_item(Item=item)
        return None
    except (BotoCoreError, ClientError, NoCredentialsError) as exc:
        logger.error("DynamoDB put_booking failed: %s", exc)
        return "Database error while saving booking."


def get_bookings_by_user_id_db(user_id: str) -> list[dict]:
    """Retrieve bookings for a user_id using user_id-index GSI."""
    try:
        table = _get_dynamodb_resource().Table(Config.DYNAMODB_TABLE_BOOKINGS)
        resp = table.query(
            IndexName="user_id-index",
            KeyConditionExpression=Key("user_id").eq(user_id),
        )
        items = resp.get("Items", [])
        for item in items:
            if isinstance(item.get("total_price"), Decimal):
                item["total_price"] = float(item["total_price"])
        return items
    except (BotoCoreError, ClientError, NoCredentialsError) as exc:
        logger.error("DynamoDB get_bookings_by_user_id_db failed: %s", exc)
        return []


def update_booking_status_db(booking_id: str, new_status: str) -> Optional[str]:
    """Update booking_status in the Bookings table. Returns error string or None."""
    try:
        table = _get_dynamodb_resource().Table(Config.DYNAMODB_TABLE_BOOKINGS)
        table.update_item(
            Key={"booking_id": booking_id},
            UpdateExpression="SET booking_status = :s",
            ExpressionAttributeValues={":s": new_status},
            ConditionExpression="attribute_exists(booking_id)",
        )
        return None
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return "Booking not found."
        logger.error("DynamoDB update_booking_status_db failed: %s", exc)
        return "Database error while updating booking."
    except (BotoCoreError, NoCredentialsError) as exc:
        logger.error("DynamoDB update_booking_status_db failed: %s", exc)
        return "Database error while updating booking."
