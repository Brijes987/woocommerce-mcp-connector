"""Input validation. Every failure is a VALIDATION_ERROR the agent can act on."""

from __future__ import annotations

import re
from datetime import datetime

from .errors import ConnectorError, ErrorCode

MAX_PER_PAGE = 50
ORDER_STATUSES = frozenset(
    {"pending", "processing", "on-hold", "completed", "cancelled", "refunded", "failed"}
)
STOCK_STATUSES = frozenset({"instock", "outofstock", "onbackorder"})
_ORDER_NUMBER = re.compile(r"^[A-Za-z0-9._-]{1,32}$")


def _bad(message: str) -> ConnectorError:
    return ConnectorError(ErrorCode.VALIDATION_ERROR, message)


def validate_order_status(status: str | None) -> str | None:
    if status is None:
        return None
    if status not in ORDER_STATUSES:
        raise _bad(
            f"Invalid order status {status!r}. Use one of: {', '.join(sorted(ORDER_STATUSES))}."
        )
    return status


def validate_stock_status(status: str | None) -> str | None:
    if status is None:
        return None
    if status not in STOCK_STATUSES:
        raise _bad(
            f"Invalid stock_status {status!r}. Use one of: {', '.join(sorted(STOCK_STATUSES))}."
        )
    return status


def validate_date(value: str | None, name: str = "date") -> str | None:
    if value is None:
        return None
    try:
        datetime.fromisoformat(value)
    except (ValueError, TypeError):
        raise _bad(f"{name} must be ISO 8601, e.g. 2026-01-31 or 2026-01-31T10:30:00Z.") from None
    return value


def validate_id(value: int | None, name: str) -> int:
    if value is None or isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise _bad(f"{name} must be a positive integer.")
    return value


def validate_pagination(page: int, per_page: int) -> tuple[int, int]:
    """page < 1 becomes 1; per_page is clamped to 1..50."""
    return max(1, int(page)), min(max(1, int(per_page)), MAX_PER_PAGE)


def validate_email(value: str) -> str:
    value = value.strip()
    if len(value) > 254 or "@" not in value or any(c.isspace() for c in value):
        raise _bad("email must be a full email address, e.g. name@example.com.")
    return value


def validate_order_number(value: str) -> str:
    value = value.strip().lstrip("#")
    if not _ORDER_NUMBER.match(value):
        raise _bad("order_number must be 1-32 letters, digits, dots, dashes or underscores.")
    return value


def validate_text(value: str, name: str, max_len: int = 100) -> str:
    value = value.strip()
    if not value or len(value) > max_len:
        raise _bad(f"{name} must be 1-{max_len} characters.")
    return value
