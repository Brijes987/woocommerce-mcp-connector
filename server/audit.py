"""Audit logging to STDERR (stdout is the MCP protocol channel) with secret redaction."""

from __future__ import annotations

import io
import json
import logging
import re
import sys
from datetime import UTC, datetime
from typing import Any

from .config import Config

LOGGER_NAME = "woocommerce_mcp"

# Parameters that are safe to log verbatim. Everything else (email, query, sku, order_number)
# is reduced to "<name>_provided": true.
SAFE_PARAMS = (
    "order_id",
    "product_id",
    "status",
    "stock_status",
    "page",
    "per_page",
    "after",
    "before",
    "category",
)
SENSITIVE_PARAMS = ("email", "query", "search", "sku", "order_number")

_PATTERNS = [
    re.compile(r"\b(?:ck|cs)_[A-Za-z0-9]{6,}\b"),
    re.compile(r"(consumer_(?:key|secret)=)[^&\s\"']+", re.IGNORECASE),
]


class Redactor:
    """Replaces the actual secret VALUES (not just their names) in any text."""

    def __init__(self, secrets: list[str]) -> None:
        self._secrets = sorted({s for s in secrets if len(s) >= 4}, key=len, reverse=True)

    def redact(self, text: str) -> str:
        for secret in self._secrets:
            text = text.replace(secret, "[REDACTED]")
        text = _PATTERNS[0].sub("[REDACTED]", text)
        return _PATTERNS[1].sub(r"\1[REDACTED]", text)


class RedactingFormatter(logging.Formatter):
    def __init__(self, redactor: Redactor) -> None:
        super().__init__("%(message)s")
        self._redactor = redactor

    def format(self, record: logging.LogRecord) -> str:
        return self._redactor.redact(super().format(record))


def configure_logging(config: Config, stream: io.TextIOBase | None = None) -> logging.Logger:
    """Idempotent: replaces our handler instead of stacking a second one."""
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(getattr(logging, config.log_level))
    logger.propagate = False
    for handler in list(logger.handlers):
        if getattr(handler, "_wc_mcp", False):
            logger.removeHandler(handler)
    handler = logging.StreamHandler(stream or sys.stderr)
    handler._wc_mcp = True  # type: ignore[attr-defined]
    handler.setFormatter(RedactingFormatter(Redactor(config.secrets)))
    logger.addHandler(handler)
    # httpx logs full request URLs at INFO. In localhost mode those URLs contain the credentials.
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    if config.reveal_pii:
        logger.warning(
            json.dumps(
                {
                    "event": "startup_warning",
                    "message": "REVEAL_PII=true: customer PII "
                    "will be returned to the agent unmasked.",
                }
            )
        )
    return logger


class AuditLogger:
    def __init__(self, logger: logging.Logger) -> None:
        self._logger = logger

    def log_call(
        self,
        tool: str,
        params: dict[str, Any],
        status: str,
        latency_ms: float,
        error_code: str | None = None,
    ) -> None:
        safe: dict[str, Any] = {k: params[k] for k in SAFE_PARAMS if params.get(k) is not None}
        for key in SENSITIVE_PARAMS:
            if params.get(key):
                safe[f"{key}_provided"] = True
        entry: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(timespec="milliseconds"),
            "tool": tool,
            "params": safe,
            "status": status,
            "latency_ms": round(latency_ms, 1),
        }
        if error_code:
            entry["error_code"] = error_code
        self._logger.info(json.dumps(entry))
