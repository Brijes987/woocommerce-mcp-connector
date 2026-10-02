"""Product and inventory tools (read-only). get_product / check_inventory are cached briefly."""

from __future__ import annotations

from typing import Any

from ..deps import Deps
from ..errors import ESCALATE, NOT_FOUND_MESSAGE, ConnectorError, ErrorCode
from ..masking import normalize_inventory, normalize_product
from ..validator import (
    validate_id,
    validate_pagination,
    validate_stock_status,
    validate_text,
)
from .orders import _has_more, _row, _rows


def _as_of(deps: Deps) -> str:
    return deps.now().isoformat(timespec="seconds")


async def list_products(
    deps: Deps,
    *,
    search: str | None = None,
    category: int | None = None,
    stock_status: str | None = None,
    page: int = 1,
    per_page: int = 10,
) -> dict[str, Any]:
    search = validate_text(search, "search") if search else None
    category_id = validate_id(category, "category") if category is not None else None
    stock_status = validate_stock_status(stock_status)
    page, per_page = validate_pagination(page, per_page)
    result = await deps.client.get(
        "products",
        {
            "page": page,
            "per_page": per_page,
            "search": search,
            "category": category_id,
            "stock_status": stock_status,
        },
    )
    rows = _rows(result.data)
    return {
        "products": [normalize_product(r) for r in rows],
        "page": page,
        "per_page": per_page,
        "has_more": _has_more(result, page, len(rows), per_page),
    }


async def get_product(deps: Deps, *, product_id: int) -> dict[str, Any]:
    pid = validate_id(product_id, "product_id")
    key = f"product:{pid}"
    cached = deps.product_cache.get(key)
    if cached is not None:
        return cached
    result = await deps.client.get(f"products/{pid}")
    out = {
        "product": normalize_product(_row(result.data), include_description=True),
        "as_of": _as_of(deps),
    }
    deps.product_cache.set(key, out, deps.config.product_cache_ttl_sec)
    return out


async def check_inventory(
    deps: Deps, *, sku: str | None = None, product_id: int | None = None
) -> dict[str, Any]:
    if (sku is None) == (product_id is None):
        raise ConnectorError(
            ErrorCode.VALIDATION_ERROR, "Provide exactly one of sku or product_id."
        )
    if product_id is not None:
        pid = validate_id(product_id, "product_id")
        key = f"inventory:id:{pid}"
    else:
        sku = validate_text(sku or "", "sku")
        key = f"inventory:sku:{sku.lower()}"

    cached = deps.inventory_cache.get(key)
    if cached is not None:
        return cached

    if product_id is not None:
        raw = _row((await deps.client.get(f"products/{pid}")).data)
    else:
        rows = _rows((await deps.client.get("products", {"sku": sku})).data)
        if not rows:  # also the case for variation SKUs: /products does not return variations
            raise ConnectorError(ErrorCode.NOT_FOUND, NOT_FOUND_MESSAGE)
        raw = next((r for r in rows if str(r.get("sku", "")).lower() == sku.lower()), rows[0])

    if raw.get("id") is None:
        raise ConnectorError(
            ErrorCode.SERVER_ERROR, "Unexpected response shape.", guidance=ESCALATE
        )
    out = {"inventory": normalize_inventory(raw), "as_of": _as_of(deps)}
    deps.inventory_cache.set(key, out, deps.config.inventory_cache_ttl_sec)
    return out
