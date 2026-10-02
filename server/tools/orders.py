"""Order tools: list_orders, get_order, search_orders (all read-only)."""

from __future__ import annotations

from typing import Any

from ..client import ApiResult
from ..deps import Deps
from ..errors import ESCALATE, NOT_FOUND_MESSAGE, ConnectorError, ErrorCode
from ..masking import normalize_order
from ..validator import (
    validate_date,
    validate_email,
    validate_id,
    validate_order_number,
    validate_order_status,
    validate_pagination,
    validate_text,
)

PAGE_SIZE = 50
MAX_SEARCH_PAGES = 2
MAX_SEARCH_RESULTS = 100


def _rows(data: Any) -> list[dict[str, Any]]:
    if not isinstance(data, list):
        raise ConnectorError(
            ErrorCode.SERVER_ERROR, "Unexpected response shape.", guidance=ESCALATE
        )
    return [r for r in data if isinstance(r, dict)]


def _row(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ConnectorError(
            ErrorCode.SERVER_ERROR, "Unexpected response shape.", guidance=ESCALATE
        )
    return data


def _norm(deps: Deps, raw: dict[str, Any]) -> dict[str, Any]:
    return normalize_order(raw, deps.config.tracking_keys, deps.config.reveal_pii)


def _raw_email(raw: dict[str, Any]) -> str:
    return str((raw.get("billing") or {}).get("email") or "").strip().lower()


def _has_more(result: ApiResult, page: int, count: int, per_page: int) -> bool:
    if result.total_pages is not None:
        return page < result.total_pages
    return count >= per_page  # header missing: best effort


async def list_orders(
    deps: Deps,
    *,
    status: str | None = None,
    after: str | None = None,
    before: str | None = None,
    page: int = 1,
    per_page: int = 10,
) -> dict[str, Any]:
    status = validate_order_status(status)
    after, before = validate_date(after, "after"), validate_date(before, "before")
    page, per_page = validate_pagination(page, per_page)
    result = await deps.client.get(
        "orders",
        {
            "page": page,
            "per_page": per_page,
            "orderby": "date",
            "order": "desc",
            "status": status,
            "after": after,
            "before": before,
        },
    )
    rows = _rows(result.data)
    return {
        "orders": [_norm(deps, r) for r in rows],
        "page": page,
        "per_page": per_page,
        "has_more": _has_more(result, page, len(rows), per_page),
    }


async def get_order(deps: Deps, *, order_id: int, email: str | None = None) -> dict[str, Any]:
    oid = validate_id(order_id, "order_id")
    verify = validate_email(email) if email else None
    if deps.config.require_email_for_order_lookup and not verify:
        raise ConnectorError(
            ErrorCode.VALIDATION_ERROR,
            "This store requires the customer's billing email to look up an order. Ask for it.",
        )
    result = await deps.client.get(f"orders/{oid}")
    raw = _row(result.data)
    # Compare against the RAW email before masking. Same error as a missing order, so the
    # tool cannot be used to discover which order IDs exist.
    if verify and _raw_email(raw) != verify.lower():
        raise ConnectorError(ErrorCode.NOT_FOUND, NOT_FOUND_MESSAGE)
    return {"order": _norm(deps, raw)}


def _matches(raw: dict[str, Any], email: str | None, number: str | None) -> bool:
    if email and _raw_email(raw) != email.lower():
        return False
    # order "number" equals the ID unless a sequential-order-number plugin is installed.
    return not (number and number not in {str(raw.get("id")), str(raw.get("number"))})


async def search_orders(
    deps: Deps,
    *,
    email: str | None = None,
    order_number: str | None = None,
    status: str | None = None,
    after: str | None = None,
    before: str | None = None,
    query: str | None = None,
) -> dict[str, Any]:
    email = validate_email(email) if email else None
    number = validate_order_number(order_number) if order_number else None
    query = validate_text(query, "query") if query else None
    if query and (email or number):
        raise ConnectorError(
            ErrorCode.VALIDATION_ERROR, "query cannot be combined with email or order_number."
        )
    status = validate_order_status(status)
    after, before = validate_date(after, "after"), validate_date(before, "before")
    if not any([email, number, query, status, after, before]):
        raise ConnectorError(
            ErrorCode.VALIDATION_ERROR,
            "Provide at least one of: email, order_number, query, status, after, before.",
        )

    budget = deps.client.new_budget()  # ONE time budget for every request in this call
    base = {
        "per_page": PAGE_SIZE,
        "orderby": "date",
        "order": "desc",
        "status": status,
        "after": after,
        "before": before,
        "search": email or number or query,
    }
    matches: list[dict[str, Any]] = []
    pages_read, total_pages, last_len = 0, None, 0
    for page in range(1, MAX_SEARCH_PAGES + 1):
        result = await deps.client.get("orders", {**base, "page": page}, budget=budget)
        rows = _rows(result.data)
        pages_read, total_pages, last_len = page, result.total_pages, len(rows)
        matches.extend(r for r in rows if _matches(r, email, number))
        if (total_pages is not None and page >= total_pages) or (
            total_pages is None and len(rows) < PAGE_SIZE
        ):
            break

    if number and number.isdigit() and not matches:
        try:  # the number may be a plain order ID that WooCommerce `search` did not surface
            direct = _row((await deps.client.get(f"orders/{number}", budget=budget)).data)
            if _matches(direct, email, number):
                matches.append(direct)
        except ConnectorError as exc:
            if exc.code is not ErrorCode.NOT_FOUND:
                raise

    unread = (total_pages is not None and total_pages > pages_read) or (
        total_pages is None and last_len >= PAGE_SIZE
    )
    truncated = unread or len(matches) > MAX_SEARCH_RESULTS
    out: dict[str, Any] = {
        "orders": [_norm(deps, r) for r in matches[:MAX_SEARCH_RESULTS]],
        "count": min(len(matches), MAX_SEARCH_RESULTS),
        "has_more": truncated,
        "truncated": truncated,
        "pages_searched": pages_read,
    }
    if truncated:
        out["note"] = (
            "Results may be incomplete: only the most recent 100 orders matching the store "
            "search were examined. Do not tell the customer there are no other orders."
        )
    return out
