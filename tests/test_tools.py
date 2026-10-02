import json

import httpx
import pytest

from scripts.mock_woocommerce import FAULT
from server.errors import NOT_FOUND_MESSAGE, ConnectorError, ErrorCode
from server.tools import orders, products
from tests.conftest import make_config, make_deps

LEAK_MARKERS = (
    "priya.sharma",
    "Sharma",
    "MG Road",
    "Fake Co",
    "203.0.113",
    "Mozilla",
    "gate code",
    "pay_FAKE",
    "razorpay",
    "_internal_risk_score",
    "secret_internal",
    "_supplier_cost",
)


async def code_of(coro):
    with pytest.raises(ConnectorError) as exc:
        await coro
    return exc.value.code


# ================================================================ list_orders


async def test_list_orders_first_page_has_more(mock_deps):
    out = await orders.list_orders(mock_deps)
    assert len(out["orders"]) == 10 and out["page"] == 1 and out["has_more"] is True
    dates = [o["date_created"] for o in out["orders"]]
    assert dates == sorted(dates, reverse=True)


async def test_list_orders_last_page_has_more_false(mock_deps):
    assert (await orders.list_orders(mock_deps, page=4))["has_more"] is False


async def test_has_more_is_false_when_last_page_is_exactly_full(mock_deps):
    out = await orders.list_orders(mock_deps, page=2, per_page=20)  # 40 orders = 2 full pages
    assert len(out["orders"]) == 20 and out["has_more"] is False


async def test_per_page_is_capped_at_50(mock_deps):
    out = await orders.list_orders(mock_deps, per_page=500)
    assert out["per_page"] == 50 and len(out["orders"]) == 40


async def test_status_filter_and_date_filter(mock_deps):
    out = await orders.list_orders(mock_deps, status="completed", per_page=50)
    assert out["orders"] and {o["status"] for o in out["orders"]} == {"completed"}
    recent = await orders.list_orders(mock_deps, after="2026-09-25", per_page=50)
    assert 0 < len(recent["orders"]) < 40


async def test_list_orders_validation(mock_deps):
    assert (
        await code_of(orders.list_orders(mock_deps, status="shipped")) is ErrorCode.VALIDATION_ERROR
    )
    assert (
        await code_of(orders.list_orders(mock_deps, after="tomorrow")) is ErrorCode.VALIDATION_ERROR
    )


async def test_orders_never_leak_pii_or_internal_fields(mock_deps):
    out = await orders.list_orders(mock_deps, per_page=50)
    dump = json.dumps(out)
    for marker in LEAK_MARKERS:
        assert marker not in dump, marker
    first = out["orders"][0]["billing"]
    assert first["email"].startswith(first["email"][0] + "***@")


async def test_reveal_pii_flag_unmasks_contact_only(clock):
    from scripts import mock_woocommerce as mock

    config = make_config(
        wc_base_url="http://localhost",
        wc_consumer_key=mock.MOCK_KEY,
        wc_consumer_secret=mock.MOCK_SECRET,
        reveal_pii=True,
    )
    deps = make_deps(config, clock, transport=httpx.ASGITransport(app=mock.app))
    dump = json.dumps(await orders.list_orders(deps, per_page=50))
    assert "priya.sharma@example.com" in dump
    for marker in ("gate code", "203.0.113", "Mozilla", "pay_FAKE", "Fake Co"):
        assert marker not in dump


async def test_tracking_surfaces_only_for_configured_keys(mock_deps):
    out = await orders.list_orders(mock_deps, status="completed", per_page=50)
    assert all(o["tracking"] for o in out["orders"])
    assert out["orders"][0]["tracking"][0]["value"][0]["tracking_provider"] == "Delhivery"


# ================================================================ get_order


async def test_get_order_ok(mock_deps):
    out = await orders.get_order(mock_deps, order_id=1001)
    assert out["order"]["id"] == 1001 and out["order"]["number"] == "1001"


async def test_get_order_with_correct_email_case_insensitive(mock_deps):
    out = await orders.get_order(mock_deps, order_id=1001, email="PRIYA.Sharma@Example.COM")
    assert out["order"]["id"] == 1001


async def test_get_order_email_mismatch_is_indistinguishable_from_missing(mock_deps):
    with pytest.raises(ConnectorError) as mismatch:
        await orders.get_order(mock_deps, order_id=1001, email="someone@else.com")
    with pytest.raises(ConnectorError) as missing:
        await orders.get_order(mock_deps, order_id=999999, email="someone@else.com")
    assert mismatch.value.to_dict() == missing.value.to_dict()
    assert (
        mismatch.value.code is ErrorCode.NOT_FOUND and mismatch.value.message == NOT_FOUND_MESSAGE
    )


async def test_get_order_not_found_and_invalid_id(mock_deps):
    assert await code_of(orders.get_order(mock_deps, order_id=424242)) is ErrorCode.NOT_FOUND
    assert await code_of(orders.get_order(mock_deps, order_id=0)) is ErrorCode.VALIDATION_ERROR


async def test_require_email_setting(clock):
    from scripts import mock_woocommerce as mock

    config = make_config(
        wc_base_url="http://localhost",
        wc_consumer_key=mock.MOCK_KEY,
        wc_consumer_secret=mock.MOCK_SECRET,
        require_email_for_order_lookup=True,
    )
    deps = make_deps(config, clock, transport=httpx.ASGITransport(app=mock.app))
    assert await code_of(orders.get_order(deps, order_id=1001)) is ErrorCode.VALIDATION_ERROR
    assert (await orders.get_order(deps, order_id=1001, email="priya.sharma@example.com"))["order"]


# ================================================================ search_orders


async def test_search_by_email_exact_case_insensitive_and_masked(mock_deps):
    out = await orders.search_orders(mock_deps, email="PRIYA.SHARMA@example.com")
    assert out["count"] == 4 and out["truncated"] is False and out["has_more"] is False
    assert {o["billing"]["email"] for o in out["orders"]} == {"p***@example.com"}
    assert "priya.sharma" not in json.dumps(out)


async def test_search_email_requires_exact_match_not_substring(mock_deps):
    # the store's `search` would match this as a substring; the client-side check must drop it
    out = await orders.search_orders(mock_deps, email="priya.sharma@example.co")
    assert out["orders"] == [] and out["count"] == 0


async def test_search_no_results_returns_empty_array(mock_deps):
    out = await orders.search_orders(mock_deps, email="nobody@example.com")
    assert out["orders"] == [] and out["truncated"] is False


async def test_search_by_order_number_matches_id_exactly(mock_deps):
    # the mock's search also hits phone numbers containing "1005"; only id/number may match
    for value in ("1005", "#1005"):
        out = await orders.search_orders(mock_deps, order_number=value)
        assert [o["id"] for o in out["orders"]] == [1005]


async def test_search_order_number_plus_email_both_must_match(mock_deps):
    ok = await orders.search_orders(
        mock_deps, order_number="1001", email="priya.sharma@example.com"
    )
    assert ok["count"] == 1
    bad = await orders.search_orders(
        mock_deps, order_number="1001", email="rahul.verma@example.com"
    )
    assert bad["count"] == 0


async def test_search_by_status_and_query(mock_deps):
    assert (await orders.search_orders(mock_deps, status="refunded"))["orders"]
    q = await orders.search_orders(mock_deps, query="rahul")
    assert q["count"] >= 1


async def test_search_validation(mock_deps):
    assert await code_of(orders.search_orders(mock_deps)) is ErrorCode.VALIDATION_ERROR
    assert (
        await code_of(orders.search_orders(mock_deps, email="a@b.co", query="x"))
        is ErrorCode.VALIDATION_ERROR
    )
    assert (
        await code_of(orders.search_orders(mock_deps, email="nope")) is ErrorCode.VALIDATION_ERROR
    )
    assert (
        await code_of(orders.search_orders(mock_deps, status="bad")) is ErrorCode.VALIDATION_ERROR
    )


def _fake_order(i, email="a@example.com", number=None):
    return {
        "id": i,
        "number": number or str(i),
        "status": "completed",
        "billing": {"email": email, "first_name": "A", "last_name": "B"},
        "line_items": [],
    }


async def test_search_reads_at_most_two_pages_and_flags_truncation(deps, api):
    page = [_fake_order(i) for i in range(50)]
    route = api.get("/orders").mock(
        return_value=httpx.Response(200, json=page, headers={"X-WP-TotalPages": "3"})
    )
    out = await orders.search_orders(deps, status="completed")
    assert route.call_count == 2 and out["pages_searched"] == 2
    assert out["count"] == 100 and out["truncated"] is True and out["has_more"] is True
    assert "incomplete" in out["note"]


async def test_truncated_when_unread_pages_remain_even_with_few_email_matches(deps, api):
    rows = [_fake_order(1, "me@example.com")] + [
        _fake_order(i, "x@example.com") for i in range(2, 50)
    ]
    api.get("/orders").mock(
        return_value=httpx.Response(200, json=rows, headers={"X-WP-TotalPages": "5"})
    )
    out = await orders.search_orders(deps, email="me@example.com")
    assert out["count"] == 2 and out["truncated"] is True  # 5 pages exist, only 2 were read


async def test_not_truncated_when_all_pages_were_read(deps, api):
    api.get("/orders").mock(
        return_value=httpx.Response(200, json=[_fake_order(1)], headers={"X-WP-TotalPages": "1"})
    )
    out = await orders.search_orders(deps, email="a@example.com")
    assert out["truncated"] is False and "note" not in out


async def test_order_number_matches_sequential_number_plugin_numbers(deps, api):
    api.get("/orders").mock(
        return_value=httpx.Response(
            200,
            json=[_fake_order(77, number="WC-1042"), _fake_order(78, number="WC-1043")],
            headers={"X-WP-TotalPages": "1"},
        )
    )
    out = await orders.search_orders(deps, order_number="WC-1042")
    assert [o["id"] for o in out["orders"]] == [77] and out["orders"][0]["number"] == "WC-1042"


async def test_order_number_falls_back_to_direct_id_lookup(deps, api):
    api.get("/orders").mock(
        return_value=httpx.Response(200, json=[], headers={"X-WP-TotalPages": "1"})
    )
    direct = api.get("/orders/55").mock(return_value=httpx.Response(200, json=_fake_order(55)))
    out = await orders.search_orders(deps, order_number="55")
    assert direct.call_count == 1 and [o["id"] for o in out["orders"]] == [55]


async def test_upstream_error_is_returned_not_raised_by_runner(deps, api):
    from server.runner import run_tool

    api.get("/orders").mock(return_value=httpx.Response(401))
    res = await run_tool(deps, "list_orders", {}, lambda: orders.list_orders(deps))
    assert res["error"]["code"] == "AUTH_ERROR"


# ================================================================ products


async def test_list_products_filters_and_pagination(mock_deps):
    out = await products.list_products(mock_deps)
    assert len(out["products"]) == 10 and out["has_more"] is True
    assert "description" not in out["products"][0]
    last = await products.list_products(mock_deps, page=3)
    assert len(last["products"]) == 5 and last["has_more"] is False
    mugs = await products.list_products(mock_deps, search="mug")
    assert [p["name"] for p in mugs["products"]] == ["Ceramic Mug"]
    oos = await products.list_products(mock_deps, stock_status="outofstock", per_page=50)
    assert oos["products"] and {p["stock_status"] for p in oos["products"]} == {"outofstock"}
    assert (
        await code_of(products.list_products(mock_deps, stock_status="nope"))
        is ErrorCode.VALIDATION_ERROR
    )


async def test_get_product_sanitises_description_and_drops_internal_meta(mock_deps):
    out = await products.get_product(mock_deps, product_id=125)  # contains injection-style text
    desc = out["product"]["description"]
    assert len(desc) <= 500 and "<" not in desc and out["as_of"]
    assert "_supplier_cost" not in json.dumps(out)


async def test_get_product_errors(mock_deps):
    assert await code_of(products.get_product(mock_deps, product_id=1)) is ErrorCode.NOT_FOUND
    assert (
        await code_of(products.get_product(mock_deps, product_id=-3)) is ErrorCode.VALIDATION_ERROR
    )


async def test_check_inventory_by_sku_and_id(mock_deps):
    by_sku = await products.check_inventory(mock_deps, sku="SKU-0101")
    by_id = await products.check_inventory(mock_deps, product_id=101)
    assert by_sku["inventory"] == by_id["inventory"] or by_sku["inventory"]["product_id"] == 101
    assert set(by_sku["inventory"]) >= {
        "stock_quantity",
        "stock_status",
        "manage_stock",
        "backorders",
    }


async def test_check_inventory_unmanaged_stock_has_null_quantity(mock_deps):
    out = await products.check_inventory(mock_deps, product_id=103)
    assert out["inventory"]["manage_stock"] is False and out["inventory"]["stock_quantity"] is None


async def test_check_inventory_validation_and_not_found(mock_deps):
    assert await code_of(products.check_inventory(mock_deps)) is ErrorCode.VALIDATION_ERROR
    assert (
        await code_of(products.check_inventory(mock_deps, sku="A", product_id=1))
        is ErrorCode.VALIDATION_ERROR
    )
    assert await code_of(products.check_inventory(mock_deps, sku="NOPE-1")) is ErrorCode.NOT_FOUND
    assert await code_of(products.check_inventory(mock_deps, product_id=1)) is ErrorCode.NOT_FOUND


# ---------------------------------------------------------------- caching


def _product(i=5, qty=3):
    return {
        "id": i,
        "name": "Mug",
        "sku": "S1",
        "price": "10",
        "stock_status": "instock",
        "stock_quantity": qty,
        "manage_stock": True,
        "backorders": "no",
        "description": "d",
    }


async def test_get_product_cached_60s(deps, api, clock):
    route = api.get("/products/5").mock(return_value=httpx.Response(200, json=_product()))
    await products.get_product(deps, product_id=5)
    await products.get_product(deps, product_id=5)
    assert route.call_count == 1
    clock.now += 61
    await products.get_product(deps, product_id=5)
    assert route.call_count == 2


async def test_inventory_cached_30s_and_shows_staleness_via_as_of(deps, api, clock):
    route = api.get("/products/5").mock(return_value=httpx.Response(200, json=_product()))
    first = await products.check_inventory(deps, product_id=5)
    clock.now += 29
    again = await products.check_inventory(deps, product_id=5)
    assert route.call_count == 1 and again["as_of"] == first["as_of"]
    clock.now += 2
    await products.check_inventory(deps, product_id=5)
    assert route.call_count == 2


async def test_errors_are_never_cached(clock, api):
    deps = make_deps(make_config(max_retries=0), clock)
    route = api.get("/products/5").mock(
        side_effect=[httpx.Response(500), httpx.Response(200, json=_product())]
    )
    with pytest.raises(ConnectorError):
        await products.get_product(deps, product_id=5)
    assert (await products.get_product(deps, product_id=5))["product"]["id"] == 5
    assert route.call_count == 2
    missing = api.get("/products/6").mock(return_value=httpx.Response(404))
    for _ in range(2):
        with pytest.raises(ConnectorError):
            await products.get_product(deps, product_id=6)
    assert missing.call_count == 2


async def test_cache_is_bounded(clock, api):
    deps = make_deps(make_config(cache_max_entries=3), clock)
    api.get(url__regex=r"/products/\d+").mock(return_value=httpx.Response(200, json=_product()))
    for pid in range(1, 8):
        await products.get_product(deps, product_id=pid)
    assert len(deps.product_cache) == 3


async def test_fault_injection_mock_endpoint_smoke(mock_deps):
    FAULT.update(mode="none", remaining=0)
    assert (await orders.list_orders(mock_deps, per_page=1))["orders"]


async def test_injected_429s_are_retried_transparently_honouring_retry_after(mock_deps, clock):
    FAULT.update(mode="429", remaining=2)
    out = await orders.list_orders(mock_deps, per_page=1)
    assert out["orders"] and clock.sleeps == [1.0, 1.0]  # mock sends Retry-After: 1


async def test_persistent_500s_end_in_escalate_error_not_a_hang(mock_deps, clock):
    FAULT.update(mode="500", remaining=100)
    try:
        assert await code_of(orders.list_orders(mock_deps)) is ErrorCode.SERVER_ERROR
    finally:
        FAULT.update(mode="none", remaining=0)
    assert sum(clock.sleeps) <= 30
