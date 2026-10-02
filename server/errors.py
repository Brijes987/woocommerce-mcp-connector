"""Structured, agent-friendly errors. Tools never leak raw exceptions to the agent."""

from __future__ import annotations

from enum import StrEnum
from typing import Any


class ErrorCode(StrEnum):
    VALIDATION_ERROR = "VALIDATION_ERROR"
    NOT_FOUND = "NOT_FOUND"
    AUTH_ERROR = "AUTH_ERROR"
    RATE_LIMITED = "RATE_LIMITED"
    TIMEOUT = "TIMEOUT"
    SERVER_ERROR = "SERVER_ERROR"
    UPSTREAM_UNAVAILABLE = "UPSTREAM_UNAVAILABLE"


# Identical text for "does not exist" and "email did not match", so the agent
# (and anyone talking to it) cannot use get_order to probe which orders exist.
NOT_FOUND_MESSAGE = "The requested resource was not found."

ESCALATE = "Do not retry. Tell the customer you are checking on it and hand over to a human agent."

_DEFAULT_GUIDANCE: dict[ErrorCode, str] = {
    ErrorCode.VALIDATION_ERROR: "Fix the input described in the message and call the tool again.",
    ErrorCode.NOT_FOUND: "Check the ID or details with the customer. Do not guess other IDs.",
    ErrorCode.AUTH_ERROR: "The connector credentials are wrong or revoked. "
    "Escalate to the merchant.",
    ErrorCode.RATE_LIMITED: "Wait a few seconds before calling again.",
    ErrorCode.TIMEOUT: "You may retry once. If it fails again, escalate to a human agent.",
    ErrorCode.SERVER_ERROR: ESCALATE,
    ErrorCode.UPSTREAM_UNAVAILABLE: ESCALATE,
}


class ConnectorError(Exception):
    """An error that is safe to show to the agent (never contains secrets or URLs)."""

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        retryable: bool = False,
        guidance: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.guidance = guidance or _DEFAULT_GUIDANCE[code]

    def to_dict(self) -> dict[str, Any]:
        return {
            "error": {
                "code": self.code.value,
                "message": self.message,
                "retryable": self.retryable,
                "guidance": self.guidance,
            }
        }
