"""Amazon SNS notification service using boto3."""

import logging
from typing import Optional

import boto3
from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError

from config.settings import Config

logger = logging.getLogger(__name__)


def _get_sns_client():
    return boto3.client("sns", region_name=Config.AWS_REGION)


def publish_notification(subject: str, message: str) -> Optional[str]:
    """Publish a notification to the configured SNS topic. Returns error string or None."""
    topic_arn = Config.SNS_TOPIC_ARN
    if not topic_arn:
        logger.info("SNS_TOPIC_ARN not configured; skipping SNS publish (demo mode).")
        return None

    try:
        client = _get_sns_client()
        client.publish(
            TopicArn=topic_arn,
            Subject=subject[:100],
            Message=message,
        )
        return None
    except (BotoCoreError, ClientError, NoCredentialsError) as exc:
        logger.error("SNS publish failed: %s", exc)
        return "Notification service unavailable."


def send_booking_confirmation(booking: dict) -> Optional[str]:
    """Send booking confirmation email via SNS."""
    subject = f"TravelGo Booking Confirmed: {booking.get('booking_ref', '')}"
    message = (
        f"Your TravelGo booking is confirmed!\n\n"
        f"Booking ID: {booking.get('booking_ref', '')}\n"
        f"Travel Type: {booking.get('category', '')}\n"
        f"Source: {booking.get('origin', '')}\n"
        f"Destination: {booking.get('destination', '')}\n"
        f"Booking Status: {booking.get('status', 'Confirmed')}\n"
    )
    return publish_notification(subject, message)


def send_booking_cancellation(booking: dict) -> Optional[str]:
    """Send booking cancellation email via SNS."""
    subject = f"TravelGo Booking Cancelled: {booking.get('booking_ref', '')}"
    message = (
        f"Your TravelGo booking has been cancelled.\n\n"
        f"Booking ID: {booking.get('booking_ref', '')}\n"
        f"Travel Type: {booking.get('category', '')}\n"
        f"Source: {booking.get('origin', '')}\n"
        f"Destination: {booking.get('destination', '')}\n"
        f"Booking Status: {booking.get('status', 'Cancelled')}\n"
    )
    return publish_notification(subject, message)
