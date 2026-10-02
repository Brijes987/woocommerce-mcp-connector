import io
import json
import logging

import httpx
import respx

from server.audit import AuditLogger, Redactor, configure_logging
from server.runner import run_tool
from server.tools import orders
from tests.conftest import KEY, SECRET, make_config, make_deps


def _entry(stream: io.StringIO) -> dict:
    return json.loads(stream.getvalue().strip().splitlines()[-1])


def test_audit_entry_has_required_fields_and_no_pii():
    stream = io.StringIO()
    audit = AuditLogger(configure_logging(make_config(), stream))
    audit.log_call(
        "search_orders",
        {
            "email": "jane@example.com",
            "query": "jane doe",
            "sku": "S-1",
            "order_number": "1042",
            "status": "completed",
            "page": 2,
        },
        "success",
        12.345,
    )
    e = _entry(stream)
    assert set(e) == {"timestamp", "tool", "params", "status", "latency_ms"}
    assert e["params"] == {
        "status": "completed",
        "page": 2,
        "email_provided": True,
        "query_provided": True,
        "sku_provided": True,
        "order_number_provided": True,
    }
    assert "jane" not in stream.getvalue() and "1042" not in stream.getvalue()
    assert e["latency_ms"] == 12.3


def test_error_code_logged_on_failure():
    stream = io.StringIO()
    AuditLogger(configure_logging(make_config(), stream)).log_call(
        "get_order", {"order_id": 5}, "error", 1, "NOT_FOUND"
    )
    assert _entry(stream)["error_code"] == "NOT_FOUND" and _entry(stream)["params"] == {
        "order_id": 5
    }


def test_redactor_removes_secret_values_and_patterns_not_just_names():
    r = Redactor([KEY, SECRET])
    text = (
        f"GET /orders?consumer_key={KEY}&consumer_secret={SECRET} key={KEY} "
        "ck_abcdef123456 cs_zzzzzzzz9999"
    )
    out = r.redact(text)
    assert (
        KEY not in out
        and SECRET not in out
        and "ck_abcdef123456" not in out
        and "cs_zzzzzzzz9999" not in out
    )
    assert "consumer_key=[REDACTED]" in out


def test_logging_setup_is_idempotent():
    cfg = make_config()
    configure_logging(cfg, io.StringIO())
    configure_logging(cfg, io.StringIO())
    assert (
        len(
            [
                h
                for h in logging.getLogger("woocommerce_mcp").handlers
                if getattr(h, "_wc_mcp", False)
            ]
        )
        == 1
    )


def test_startup_warning_when_reveal_pii_enabled():
    stream = io.StringIO()
    configure_logging(make_config(reveal_pii=True), stream)
    assert "REVEAL_PII=true" in stream.getvalue()
    quiet = io.StringIO()
    configure_logging(make_config(), quiet)
    assert quiet.getvalue() == ""


def test_audit_goes_to_stderr_not_stdout(capsys):
    cfg = make_config()
    AuditLogger(configure_logging(cfg)).log_call("list_orders", {}, "success", 1)
    captured = capsys.readouterr()
    assert captured.out == "" and "list_orders" in captured.err


async def test_credentials_never_appear_in_results_or_logs_even_in_localhost_mode(clock, caplog):
    """Localhost HTTP puts the secrets in the query string, the worst case for leaks."""
    caplog.set_level(logging.DEBUG)
    stream = io.StringIO()
    cfg = make_config(wc_base_url="http://localhost:8080", max_retries=1)
    deps = make_deps(cfg, clock, stream=stream)
    url = f"http://localhost:8080/wp-json/wc/v3/orders?consumer_key={KEY}&consumer_secret={SECRET}"
    with respx.mock(base_url="http://localhost:8080/wp-json/wc/v3") as router:
        router.get("/orders").mock(side_effect=httpx.ConnectError(f"connection refused {url}"))
        err = await run_tool(deps, "list_orders", {}, lambda: orders.list_orders(deps))
        router.get("/orders").mock(return_value=httpx.Response(401, text=f"bad key {KEY} {SECRET}"))
        auth = await run_tool(deps, "list_orders", {}, lambda: orders.list_orders(deps))
        router.get("/orders").mock(return_value=httpx.Response(200, text=f"<html>{SECRET}"))
        bad = await run_tool(deps, "list_orders", {}, lambda: orders.list_orders(deps))
    everything = json.dumps([err, auth, bad]) + stream.getvalue() + caplog.text
    assert (
        KEY not in everything and SECRET not in everything and "consumer_secret" not in everything
    )
    assert err["error"]["code"] == "SERVER_ERROR" and auth["error"]["code"] == "AUTH_ERROR"


async def test_unexpected_exceptions_are_hidden_from_the_agent(deps, api):
    async def boom():
        raise RuntimeError(f"secret detail {SECRET}")

    res = await run_tool(deps, "get_order", {"order_id": 1}, boom)
    assert res["error"]["code"] == "SERVER_ERROR" and SECRET not in json.dumps(res)
