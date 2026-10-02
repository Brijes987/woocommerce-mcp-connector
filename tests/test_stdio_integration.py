"""Spawns the real server as a subprocess against the fake store."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import mock_woocommerce as mock
from scripts.live_smoke_test import run_smoke

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def store():
    server, port = mock.start_in_thread()
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True


async def test_full_smoke_over_real_mcp_stdio(store):
    results = await run_smoke(store, mock.MOCK_KEY, mock.MOCK_SECRET)
    failures = [r for r in results if not r[1]]
    assert not failures, failures
    assert len(results) == 7


def _env(base, key=mock.MOCK_KEY):
    env = {
        **os.environ,
        "WC_BASE_URL": base,
        "WC_CONSUMER_KEY": key,
        "WC_CONSUMER_SECRET": mock.MOCK_SECRET,
        "LOG_LEVEL": "DEBUG",
    }
    env.pop("PYTHONPATH", None)
    return env


def test_stdout_contains_only_mcp_protocol_and_logs_go_to_stderr(store):
    msgs = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "t", "version": "0"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "get_order", "arguments": {"order_id": 1001}},
        },
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "list_orders", "arguments": {"status": "bogus"}},
        },
    ]
    proc = subprocess.Popen(
        [sys.executable, "-m", "server.main"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=ROOT,
        env=_env(store),
    )
    proc.stdin.write("\n".join(json.dumps(m) for m in msgs) + "\n")
    proc.stdin.flush()
    lines: list[str] = []
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline and len({json.loads(x).get("id") for x in lines}) < 3:
        lines.append(proc.stdout.readline())  # blocks until the server answers
        assert lines[-1], "server closed stdout early"
    rest_out, stderr = proc.communicate(timeout=20)
    lines += [ln for ln in rest_out.splitlines()]
    lines = [ln for ln in lines if ln.strip()]
    parsed = [json.loads(ln) for ln in lines]  # every stdout line must be JSON
    assert all(p.get("jsonrpc") == "2.0" for p in parsed)
    assert {p["id"] for p in parsed if "id" in p} >= {1, 2, 3}

    proc = SimpleNamespace(stdout="\n".join(lines), stderr=stderr)
    assert '"tool": "get_order"' in proc.stderr and '"tool": "list_orders"' in proc.stderr
    # secrets never reach either stream
    assert mock.MOCK_SECRET not in proc.stdout + proc.stderr


def test_startup_fails_fast_with_clear_error_on_bad_credentials(store):
    proc = subprocess.run(
        [sys.executable, "-m", "server.main"],
        input="",
        capture_output=True,
        text=True,
        cwd=ROOT,
        env=_env(store, key="ck_wrong0000000000"),
        timeout=30,
    )
    assert proc.returncode == 1 and "AUTH_ERROR" in proc.stderr and proc.stdout == ""
    assert "ck_wrong0000000000" not in proc.stderr


def test_startup_fails_on_missing_config_without_echoing_values():
    env = {k: v for k, v in os.environ.items() if not k.startswith("WC_")}
    proc = subprocess.run(
        [sys.executable, "-m", "server.main"],
        input="",
        capture_output=True,
        text=True,
        cwd=ROOT,
        env=env,
        timeout=30,
    )
    assert proc.returncode == 2 and "WC_BASE_URL" in proc.stderr.upper() and proc.stdout == ""


def test_startup_refuses_plain_http_to_non_localhost():
    env = _env("http://shop.example.com")
    proc = subprocess.run(
        [sys.executable, "-m", "server.main"],
        input="",
        capture_output=True,
        text=True,
        cwd=ROOT,
        env=env,
        timeout=30,
    )
    assert proc.returncode == 1 and "localhost" in proc.stderr
