"""Wraps every tool call: audit log + turn ConnectorError into a structured error result."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from typing import Any

from .deps import Deps
from .errors import ESCALATE, ConnectorError, ErrorCode


async def run_tool(
    deps: Deps, name: str, params: dict[str, Any], call: Callable[[], Awaitable[dict[str, Any]]]
) -> dict[str, Any]:
    start = time.monotonic()
    error_code: str | None = None
    try:
        result = await call()
        status = "success"
    except ConnectorError as exc:
        result, status, error_code = exc.to_dict(), "error", exc.code.value
    except Exception:  # noqa: BLE001 - never leak internals (or secrets) to the agent
        result = ConnectorError(
            ErrorCode.SERVER_ERROR, "Unexpected internal error in the connector.", guidance=ESCALATE
        ).to_dict()
        status, error_code = "error", "INTERNAL"
    deps.audit.log_call(name, params, status, (time.monotonic() - start) * 1000, error_code)
    return result
