"""End-to-end smoke test: drives the REAL server over MCP stdio, exactly like an agent would.

    python -m scripts.live_smoke_test --mock          # starts the fake store itself
    python -m scripts.live_smoke_test                 # uses WC_BASE_URL / keys from env or .env

Exit code 0 only if every check passes. Prints a pass/fail table.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

import httpx
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

ROOT = Path(__file__).resolve().parent.parent
FORBIDDEN_KEYS = (
    "customer_note",
    "customer_ip_address",
    "customer_user_agent",
    "payment_method",
    "transaction_id",
    "meta_data",
    "company",
)
EXPECTED_TOOLS = {
    "list_orders",
    "get_order",
    "search_orders",
    "list_products",
    "get_product",
    "check_inventory",
}


def parse(result: Any) -> dict[str, Any]:
    if getattr(result, "structuredContent", None):
        return result.structuredContent
    return json.loads(result.content[0].text)


def assert_masked(order: dict[str, Any]) -> None:
    b = order["billing"]
    assert re.fullmatch(r".\*\*\*@.+", b["email"]), f"email not masked: {b['email']!r}"
    assert b["phone"].startswith("***"), f"phone not masked: {b['phone']!r}"
    if " " in b["name"]:
        assert b["name"].endswith("."), f"name not masked: {b['name']!r}"
    assert "address_1" not in b and "address_1" not in order["shipping"]


async def run_smoke(
    base_url: str, key: str, secret: str, *, reveal_pii: bool = False
) -> list[tuple[str, bool, float, str]]:
    # A trusted script with credentials: read one real email directly so we can test email search.
    async with httpx.AsyncClient(timeout=15) as http:
        auth = (
            {"auth": (key, secret)}
            if base_url.startswith("https")
            else {"params": {"consumer_key": key, "consumer_secret": secret, "per_page": 1}}
        )
        r = await http.get(
            f"{base_url}/wp-json/wc/v3/orders",
            **({"params": {"per_page": 1}, **auth} if "auth" in auth else auth),
        )
        r.raise_for_status()
        real_email = r.json()[0]["billing"]["email"]

    env = {
        "WC_BASE_URL": base_url,
        "WC_CONSUMER_KEY": key,
        "WC_CONSUMER_SECRET": secret,
        "REVEAL_PII": str(reveal_pii).lower(),
        "LOG_LEVEL": "WARNING",
    }
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "server.main"], env=env, cwd=str(ROOT)
    )
    results: list[tuple[str, bool, float, str]] = []

    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()

        async def call(name: str, **args: Any) -> dict[str, Any]:
            return parse(await session.call_tool(name, args))

        async def check(label: str, fn) -> None:
            start = time.monotonic()
            try:
                await fn()
                results.append((label, True, (time.monotonic() - start) * 1000, ""))
            except Exception as exc:  # noqa: BLE001
                results.append(
                    (
                        label,
                        False,
                        (time.monotonic() - start) * 1000,
                        f"{type(exc).__name__}: {exc}",
                    )
                )

        state: dict[str, Any] = {}

        async def t_list():
            out = await call("list_orders", per_page=5)
            assert "error" not in out and len(out["orders"]) == 5
            state["order"] = out["orders"][0]
            if not reveal_pii:
                for o in out["orders"]:
                    assert_masked(o)
            text = json.dumps(out)
            for k in FORBIDDEN_KEYS:
                assert k not in text, f"forbidden field leaked: {k}"

        async def t_get():
            o = state["order"]
            out = await call("get_order", order_id=o["id"])
            assert out["order"]["id"] == o["id"]
            missing = await call("get_order", order_id=999999999)
            assert missing["error"]["code"] == "NOT_FOUND"
            wrong = await call("get_order", order_id=o["id"], email="wrong@nowhere.invalid")
            assert wrong == missing, "email mismatch must look identical to not-found"
            right = await call("get_order", order_id=o["id"], email=real_email.upper())
            assert right["order"]["id"] == o["id"]

        async def t_search():
            out = await call("search_orders", email=real_email)
            assert out["count"] >= 1 and "truncated" in out
            if not reveal_pii:
                for o in out["orders"]:
                    assert_masked(o)
                assert real_email not in json.dumps(out)
            assert (await call("search_orders"))["error"]["code"] == "VALIDATION_ERROR"

        async def t_products():
            out = await call("list_products", per_page=5)
            assert "error" not in out and out["products"]
            state["product"] = next(p for p in out["products"] if p.get("sku"))

        async def t_get_product():
            out = await call("get_product", product_id=state["product"]["id"])
            assert "<" not in out["product"]["description"] and out["as_of"]

        async def t_inventory():
            p = state["product"]
            by_sku = await call("check_inventory", sku=p["sku"])
            by_id = await call("check_inventory", product_id=p["id"])
            assert by_sku["inventory"]["product_id"] == by_id["inventory"]["product_id"] == p["id"]
            assert (await call("check_inventory"))["error"]["code"] == "VALIDATION_ERROR"

        async def t_tools():
            assert {t.name for t in (await session.list_tools()).tools} == EXPECTED_TOOLS

        for label, fn in [
            ("tools/list", t_tools),
            ("list_orders", t_list),
            ("get_order", t_get),
            ("search_orders", t_search),
            ("list_products", t_products),
            ("get_product", t_get_product),
            ("check_inventory", t_inventory),
        ]:
            await check(label, fn)
    return results


def print_table(results) -> bool:
    print(f"\n{'check':<18}{'result':<8}{'ms':>8}  detail")
    print("-" * 70)
    for label, ok, ms, detail in results:
        print(f"{label:<18}{'PASS' if ok else 'FAIL':<8}{ms:>8.0f}  {detail}")
    passed = all(ok for _, ok, _, _ in results)
    print("\nALL PASSED" if passed else "\nFAILURES PRESENT")
    return passed


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mock", action="store_true", help="start the fake store in-process")
    args = ap.parse_args()
    if args.mock:
        from scripts import mock_woocommerce as mock

        _, port = mock.start_in_thread()
        base, key, secret = f"http://127.0.0.1:{port}", mock.MOCK_KEY, mock.MOCK_SECRET
    else:
        from server.config import Config

        cfg = Config()  # type: ignore[call-arg]
        base, (key, secret) = cfg.wc_base_url, cfg.secrets
        os.environ.setdefault("WC_BASE_URL", base)
    ok = print_table(asyncio.run(run_smoke(base, key, secret)))
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
