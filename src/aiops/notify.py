"""SNS email notifications (topic ``SNS_TOPIC_ARN``)."""

from __future__ import annotations

from botocore.exceptions import BotoCoreError, ClientError

from aiops import aws, config
from aiops.log import get_logger, kv

log = get_logger(__name__)

_SUBJECT_LIMIT = 99
_MESSAGE_LIMIT = 200_000


def safe_subject(subject: str) -> str:
    """SNS subjects must be ASCII, single-line and under 100 characters."""
    ascii_only = subject.encode("ascii", errors="ignore").decode("ascii")
    flat = " ".join(ascii_only.split())
    return (flat or "aiops notification")[:_SUBJECT_LIMIT]


def publish(subject: str, message: str) -> str | None:
    """Publish to the alerts topic. Returns the message id, or ``None`` if not sent.

    Notification failures are logged, never raised: losing an email must not
    fail an incident or CI run that already did its real work.
    """
    topic = config.load().sns_topic_arn
    if not topic:
        log.info("notify.skipped", extra=kv(reason="SNS_TOPIC_ARN not set"))
        return None
    try:
        response = aws.client("sns").publish(
            TopicArn=topic, Subject=safe_subject(subject), Message=message[:_MESSAGE_LIMIT]
        )
    except (ClientError, BotoCoreError) as exc:
        log.warning("notify.failed", extra=kv(error=str(exc)))
        return None
    return response.get("MessageId")
