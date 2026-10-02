import json

import pytest

from scripts.mock_woocommerce import ORDERS, PRODUCTS
from server.errors import ConnectorError, ErrorCode
from server.masking import (
    mask_email,
    mask_name,
    mask_phone,
    normalize_inventory,
    normalize_order,
    normalize_product,
    strip_html,
)
from server.validator import (
    validate_date,
    validate_email,
    validate_id,
    validate_order_number,
    validate_order_status,
    validate_pagination,
    validate_stock_status,
)

KEYS = frozenset({"_tracking_number", "_wc_shipment_tracking_items"})


def test_mask_email_phone_name():
    assert mask_email("priya@gmail.com") == "p***@gmail.com"
    assert mask_email("not-an-email") == "***" and mask_email("") == ""
    assert mask_phone("+1-555-123-4567") == "***4567" and mask_phone("12") == "***"
    assert mask_phone(None) == ""
    assert mask_name("Priya Sharma") == "Priya S."
    assert mask_name("Priya Kumari Sharma") == "Priya S." and mask_name("Madonna") == "Madonna"
    assert mask_name("") == ""


def test_strip_html_and_truncate():
    assert strip_html("<p>Hi <b>there</b> &amp; welcome</p>") == "Hi there & welcome"
    long = strip_html("x" * 900)
    assert len(long) == 500 and long.endswith("…")
    assert strip_html(None) == ""


def _order(i=0):
    return json.loads(json.dumps(ORDERS[i]))


def test_order_normalisation_masks_and_allowlists():
    raw = _order(0)  # Priya Sharma
    before = json.dumps(raw, sort_keys=True)
    out = normalize_order(raw, KEYS)
    assert json.dumps(raw, sort_keys=True) == before, "raw payload must not be mutated"
    assert out["billing"] == {
        "name": "Priya S.",
        "email": "p***@example.com",
        "phone": "***1000",
        "city": "Bengaluru",
        "postcode": "560001",
        "country": "IN",
    }
    assert out["shipping"] == {
        "name": "Priya S.",
        "city": "Bengaluru",
        "postcode": "560001",
        "country": "IN",
    }
    dump = json.dumps(out)
    for leaked in (
        "priya.sharma",
        "Sharma",
        "MG Road",
        "Flat 4B",
        "Fake Co",
        "203.0.113",
        "Mozilla",
        "gate code",
        "pay_FAKE",
        "razorpay",
        "_internal_risk_score",
    ):
        assert leaked not in dump, leaked
    assert set(out) == {
        "id",
        "number",
        "status",
        "date_created",
        "total",
        "currency",
        "line_items",
        "shipping_method",
        "tracking",
        "billing",
        "shipping",
    }
    assert out["shipping_method"] in {"Express", "Standard Shipping"}


def test_reveal_pii_shows_contact_and_address_but_never_notes_ip_company_payment():
    out = normalize_order(_order(0), KEYS, reveal_pii=True)
    assert out["billing"]["email"] == "priya.sharma@example.com"
    assert out["billing"]["address_1"] == "10 MG Road"
    dump = json.dumps(out)
    for still_hidden in ("gate code", "203.0.113", "Mozilla", "Fake Co", "pay_FAKE", "razorpay"):
        assert still_hidden not in dump


def test_tracking_only_from_allowlisted_keys_and_subfields():
    completed = next(o for o in ORDERS if o["status"] == "completed")
    out = normalize_order(json.loads(json.dumps(completed)), KEYS)
    assert out["tracking"][0]["key"] == "_wc_shipment_tracking_items"
    item = out["tracking"][0]["value"][0]
    assert item["tracking_number"].startswith("DL") and "secret_internal" not in item
    assert normalize_order(json.loads(json.dumps(completed)), frozenset())["tracking"] == []
    assert (
        normalize_order(json.loads(json.dumps(completed)), frozenset({"_tracking_number"}))[
            "tracking"
        ]
        == []
    )


def test_product_description_sanitised_and_internal_meta_dropped():
    raw = json.loads(json.dumps(PRODUCTS[-1]))
    out = normalize_product(raw, include_description=True)
    assert len(out["description"]) <= 500 and "<" not in out["description"]
    assert "meta_data" not in out and "_supplier_cost" not in json.dumps(out)
    assert "description" not in normalize_product(raw)


def test_inventory_shape():
    out = normalize_inventory(json.loads(json.dumps(PRODUCTS[0])))
    assert set(out) == {
        "product_id",
        "name",
        "sku",
        "stock_quantity",
        "stock_status",
        "manage_stock",
        "backorders",
    }


# ---------------------------------------------------------------- validation


def _code(fn, *a):
    with pytest.raises(ConnectorError) as exc:
        fn(*a)
    return exc.value.code


def test_enums():
    assert validate_order_status("on-hold") == "on-hold" and validate_order_status(None) is None
    assert _code(validate_order_status, "shipped") is ErrorCode.VALIDATION_ERROR
    assert validate_stock_status("instock") == "instock"
    assert _code(validate_stock_status, "in_stock") is ErrorCode.VALIDATION_ERROR


def test_dates():
    assert validate_date("2026-01-31") and validate_date("2026-01-31T10:30:00Z")
    assert _code(validate_date, "31/01/2026", "after") is ErrorCode.VALIDATION_ERROR
    assert _code(validate_date, "yesterday", "after") is ErrorCode.VALIDATION_ERROR


def test_ids():
    assert validate_id(5, "order_id") == 5
    for bad in (0, -1, None, True, "7", 1.5):
        assert _code(validate_id, bad, "order_id") is ErrorCode.VALIDATION_ERROR


def test_pagination_clamps():
    assert validate_pagination(0, 500) == (1, 50)
    assert validate_pagination(3, 0) == (3, 1)
    assert validate_pagination(2, 25) == (2, 25)


def test_email_and_order_number():
    assert validate_email(" a@b.co ") == "a@b.co"
    assert _code(validate_email, "nope") is ErrorCode.VALIDATION_ERROR
    assert _code(validate_email, "a b@c.com") is ErrorCode.VALIDATION_ERROR
    assert validate_order_number("#1042") == "1042" and validate_order_number("WC-7") == "WC-7"
    assert _code(validate_order_number, "1 2") is ErrorCode.VALIDATION_ERROR
    assert "ISO 8601" in _msg(validate_date, "x")


def _msg(fn, *a):
    with pytest.raises(ConnectorError) as exc:
        fn(*a)
    return exc.value.message
