"""Allowlist normalisers + PII masking.

Every function builds a NEW dict from allowed fields; the raw WooCommerce payload is never
mutated or passed through. Anything not named here (payment details, notes, IP address,
user agent, company, internal meta, ...) cannot reach the agent.
"""

from __future__ import annotations

import html
import re
from typing import Any

DESCRIPTION_MAX_CHARS = 500
_TAG = re.compile(r"<[^>]*>")
_SPACE = re.compile(r"\s+")
# Sub-fields we keep from structured tracking meta (e.g. the Shipment Tracking plugin).
_TRACKING_SUBFIELDS = (
    "tracking_provider",
    "custom_tracking_provider",
    "tracking_number",
    "custom_tracking_link",
    "date_shipped",
)


def mask_email(email: str | None) -> str:
    if not email:
        return ""
    if "@" not in email:
        return "***"
    local, domain = email.rsplit("@", 1)
    return f"{local[:1]}***@{domain}"


def mask_phone(phone: str | None) -> str:
    digits = re.sub(r"\D", "", phone or "")
    if not digits:
        return ""
    return f"***{digits[-4:]}" if len(digits) > 4 else "***"


def mask_name(name: str | None) -> str:
    parts = (name or "").split()
    if not parts:
        return ""
    if len(parts) == 1:
        return parts[0]
    return f"{parts[0]} {parts[-1][0]}."


def strip_html(text: str | None, max_chars: int = DESCRIPTION_MAX_CHARS) -> str:
    cleaned = _SPACE.sub(" ", html.unescape(_TAG.sub(" ", text or ""))).strip()
    if len(cleaned) > max_chars:
        cleaned = cleaned[: max_chars - 1].rstrip() + "…"
    return cleaned


def _party(raw: dict[str, Any], reveal: bool, with_contact: bool) -> dict[str, Any]:
    name = f"{raw.get('first_name') or ''} {raw.get('last_name') or ''}".strip()
    out: dict[str, Any] = {"name": name if reveal else mask_name(name)}
    if with_contact:
        email, phone = raw.get("email") or "", raw.get("phone") or ""
        out["email"] = email if reveal else mask_email(email)
        out["phone"] = phone if reveal else mask_phone(phone)
    out["city"] = raw.get("city") or ""
    out["postcode"] = raw.get("postcode") or ""
    out["country"] = raw.get("country") or ""
    if reveal:
        out["state"] = raw.get("state") or ""
        out["address_1"] = raw.get("address_1") or ""
        out["address_2"] = raw.get("address_2") or ""
    return out


def _tracking_value(value: Any) -> Any:
    if isinstance(value, str):
        return strip_html(value, 200)
    if isinstance(value, dict):
        return {k: strip_html(str(value[k]), 200) for k in _TRACKING_SUBFIELDS if k in value}
    if isinstance(value, list):
        return [_tracking_value(v) for v in value[:10]]
    return None


def _tracking(meta: Any, allowed_keys: frozenset[str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in meta if isinstance(meta, list) else []:
        if isinstance(item, dict) and item.get("key") in allowed_keys:
            out.append({"key": item["key"], "value": _tracking_value(item.get("value"))})
    return out


def normalize_order(
    raw: dict[str, Any], tracking_keys: frozenset[str], reveal_pii: bool = False
) -> dict[str, Any]:
    shipping_lines = raw.get("shipping_lines") or []
    method = shipping_lines[0].get("method_title") if shipping_lines else None
    items = [
        {"name": li.get("name"), "sku": li.get("sku") or None, "quantity": li.get("quantity")}
        for li in (raw.get("line_items") or [])[:50]
        if isinstance(li, dict)
    ]
    return {
        "id": raw.get("id"),
        "number": str(raw.get("number") if raw.get("number") is not None else raw.get("id")),
        "status": raw.get("status"),
        "date_created": raw.get("date_created"),
        "total": raw.get("total"),
        "currency": raw.get("currency"),
        "line_items": items,
        "shipping_method": method,
        "tracking": _tracking(raw.get("meta_data"), tracking_keys),
        "billing": _party(raw.get("billing") or {}, reveal_pii, with_contact=True),
        "shipping": _party(raw.get("shipping") or {}, reveal_pii, with_contact=False),
    }


def normalize_product(raw: dict[str, Any], include_description: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": raw.get("id"),
        "name": strip_html(raw.get("name"), 200),
        "sku": raw.get("sku") or None,
        "price": raw.get("price"),
        "stock_status": raw.get("stock_status"),
        "stock_quantity": raw.get("stock_quantity"),
    }
    if include_description:
        out["description"] = strip_html(raw.get("description"))
    return out


def normalize_inventory(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        "product_id": raw.get("id"),
        "name": strip_html(raw.get("name"), 200),
        "sku": raw.get("sku") or None,
        "stock_quantity": raw.get("stock_quantity"),
        "stock_status": raw.get("stock_status"),
        "manage_stock": bool(raw.get("manage_stock")),
        "backorders": raw.get("backorders"),
    }
