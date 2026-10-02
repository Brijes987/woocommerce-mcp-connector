"""Generate docs/mcp-tools.json from the REGISTERED tools (so docs cannot drift from code).

    python -m scripts.generate_mcp_spec

Example responses are produced by really running each tool against the in-process FAKE store.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx

from scripts import mock_woocommerce as mock
from server.app import build_server
from server.config import Config
from server.deps import build_deps
from server.errors import ConnectorError, ErrorCode
from server.tools import TOOL_FUNCS

OUT = Path(__file__).resolve().parent.parent / "docs" / "mcp-tools.json"
_COMMON = [
    "VALIDATION_ERROR",
    "AUTH_ERROR",
    "RATE_LIMITED",
    "TIMEOUT",
    "SERVER_ERROR",
    "UPSTREAM_UNAVAILABLE",
]
_PAGED = {"page": "int", "per_page": "int (max 50)", "has_more": "bool"}

OUTPUT_SHAPES = {
    "list_orders": {"orders": "[Order]", **_PAGED},
    "get_order": {"order": "Order"},
    "search_orders": {
        "orders": "[Order]",
        "count": "int",
        "has_more": "bool",
        "truncated": "bool",
        "pages_searched": "int (max 2)",
        "note": "str, only when truncated",
    },
    "list_products": {"products": "[Product]", **_PAGED},
    "get_product": {
        "product": "Product + description (plain text, <=500 chars)",
        "as_of": "ISO time fetched",
    },
    "check_inventory": {
        "inventory": "{product_id, name, sku, stock_quantity|null, stock_status, "
        "manage_stock, backorders}",
        "as_of": "ISO time fetched",
    },
}
SHARED_TYPES = {
    "Order": {
        "id": "int",
        "number": "str",
        "status": "str",
        "date_created": "str",
        "total": "str",
        "currency": "str",
        "line_items": "[{name, sku, quantity}]",
        "shipping_method": "str|null",
        "tracking": "[{key, value}] (only keys in WC_TRACKING_META_KEYS; usually empty)",
        "billing": "{name, email, phone, city, postcode, country} (name/email/phone masked)",
        "shipping": "{name, city, postcode, country} (name masked)",
    },
    "Product": {
        "id": "int",
        "name": "str",
        "sku": "str|null",
        "price": "str",
        "stock_status": "instock|outofstock|onbackorder",
        "stock_quantity": "int|null",
    },
}
ERRORS = {
    "list_orders": _COMMON,
    "list_products": _COMMON,
    "get_order": _COMMON + ["NOT_FOUND"],
    "get_product": _COMMON + ["NOT_FOUND"],
    "search_orders": _COMMON,
    "check_inventory": _COMMON + ["NOT_FOUND"],
}
ENV_VARS = [
    (
        "WC_BASE_URL",
        "required",
        "Store URL. https only (http allowed for localhost/127.0.0.1/::1).",
    ),
    ("WC_CONSUMER_KEY", "required", "WooCommerce REST API consumer key (use a Read-only key)."),
    ("WC_CONSUMER_SECRET", "required", "WooCommerce REST API consumer secret."),
    ("REVEAL_PII", "false", "true disables name/email/phone/address masking."),
    ("REQUIRE_EMAIL_FOR_ORDER_LOOKUP", "false", "true makes get_order require the billing email."),
    ("RATE_LIMIT_PER_SEC", "5", "Client-side token-bucket rate."),
    ("REQUEST_TIMEOUT_SEC", "10", "Per-request timeout."),
    (
        "TOTAL_TIME_BUDGET_SEC",
        "30",
        "Total time budget per tool call (waits + retries + requests).",
    ),
    ("MAX_RETRIES", "3", "Retries for 429/5xx/timeout/network errors."),
    ("PRODUCT_CACHE_TTL_SEC", "60", "get_product cache TTL."),
    ("INVENTORY_CACHE_TTL_SEC", "30", "check_inventory cache TTL."),
    ("CACHE_MAX_ENTRIES", "500", "Max entries per cache."),
    (
        "WC_TRACKING_META_KEYS",
        "_tracking_number,_wc_shipment_tracking_items",
        "Comma-separated exact order meta keys exposed as tracking.",
    ),
    ("LOG_LEVEL", "INFO", "DEBUG, INFO, WARNING, ERROR, CRITICAL. Logs go to stderr."),
]
CLIENT_CONFIG = {
    "mcpServers": {
        "woocommerce": {
            "command": "python",
            "args": ["-m", "server.main"],
            "cwd": "/path/to/woocommerce-mcp-connector",
            "env": {
                "WC_BASE_URL": "https://your-store.example.com",
                "WC_CONSUMER_KEY": "ck_replace_me",
                "WC_CONSUMER_SECRET": "cs_replace_me",
            },
        }
    }
}


def _example_requests() -> dict[str, dict]:
    email = mock.ORDERS[0]["billing"]["email"]
    return {
        "list_orders": {"status": "completed", "per_page": 2},
        "get_order": {"order_id": 1001, "email": email},
        "search_orders": {"email": email},
        "list_products": {"search": "mug", "per_page": 2},
        "get_product": {"product_id": 101},
        "check_inventory": {"sku": "SKU-0102"},
    }


async def _examples() -> dict[str, dict]:
    config = Config(
        _env_file=None,
        wc_base_url="http://localhost",
        wc_consumer_key=mock.MOCK_KEY,
        wc_consumer_secret=mock.MOCK_SECRET,
        log_level="CRITICAL",
    )
    deps = build_deps(config, transport=httpx.ASGITransport(app=mock.app))
    out = {}
    for name, args in _example_requests().items():
        res = await TOOL_FUNCS[name](deps, **args)
        for key in ("orders", "products"):
            if len(res.get(key, [])) > 2:
                res = {**res, key: res[key][:2], "_docs_note": f"{key} shortened to 2 items here"}
        if "as_of" in res:
            res["as_of"] = "2026-01-01T00:00:00+00:00"
        out[name] = res
    await deps.client.aclose()
    return out


async def build_spec() -> dict:
    tools = await build_server().list_tools()
    examples = await _examples()
    requests = _example_requests()
    try:
        raise ConnectorError(ErrorCode.NOT_FOUND, "The requested resource was not found.")
    except ConnectorError as exc:
        error_example = exc.to_dict()
    return {
        "server": "woocommerce-connector",
        "transport": "stdio",
        "note": "Read-only. Generated by scripts/generate_mcp_spec.py; "
        "checked by tests/test_contract.py.",
        "tools": [
            {
                "name": t.name,
                "description": t.description,
                "input_schema": t.inputSchema,
                "output_shape": OUTPUT_SHAPES[t.name],
                "error_codes": ERRORS[t.name],
                "example_request": requests[t.name],
                "example_response": examples[t.name],
            }
            for t in tools
        ],
        "shared_types": SHARED_TYPES,
        "error_format": error_example,
        "environment_variables": [
            {"name": n, "default": d, "description": x} for n, d, x in ENV_VARS
        ],
        "client_config_example": CLIENT_CONFIG,
    }


def main() -> None:
    spec = asyncio.run(build_spec())
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(spec, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {OUT} ({len(spec['tools'])} tools)")


if __name__ == "__main__":
    main()
