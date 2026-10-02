import pytest
from pydantic import ValidationError

from server.cache import BoundedLRUCache
from server.circuit_breaker import CircuitBreaker, CircuitState
from server.config import Config, is_local_host
from server.errors import ConnectorError, ErrorCode
from server.ratelimit import TokenBucket
from tests.conftest import BASE, KEY, SECRET, FakeClock, make_config

# ---------------------------------------------------------------- errors


@pytest.mark.parametrize("code", list(ErrorCode))
def test_error_to_dict_shape(code):
    d = ConnectorError(code, "msg").to_dict()["error"]
    assert d["code"] == code.value and d["message"] == "msg"
    assert d["retryable"] is False and d["guidance"]


def test_error_enum_is_exactly_the_agreed_set():
    assert {c.value for c in ErrorCode} == {
        "VALIDATION_ERROR",
        "NOT_FOUND",
        "AUTH_ERROR",
        "RATE_LIMITED",
        "TIMEOUT",
        "SERVER_ERROR",
        "UPSTREAM_UNAVAILABLE",
    }


# ---------------------------------------------------------------- config


def test_config_defaults():
    c = make_config()
    assert c.reveal_pii is False
    assert (c.rate_limit_per_sec, c.request_timeout_sec, c.total_time_budget_sec) == (
        5.0,
        10.0,
        30.0,
    )
    assert c.max_retries == 3 and c.cache_max_entries == 500
    assert (c.product_cache_ttl_sec, c.inventory_cache_ttl_sec) == (60.0, 30.0)
    assert c.tracking_keys == {"_tracking_number", "_wc_shipment_tracking_items"}


def test_tracking_keys_comma_separated_env(monkeypatch):
    monkeypatch.setenv("WC_TRACKING_META_KEYS", "_a, _b ,_c")
    c = Config(_env_file=None, wc_base_url=BASE, wc_consumer_key=KEY, wc_consumer_secret=SECRET)
    assert c.tracking_keys == {"_a", "_b", "_c"}


def test_config_missing_required_fields(monkeypatch):
    for var in ("WC_BASE_URL", "WC_CONSUMER_KEY", "WC_CONSUMER_SECRET"):
        monkeypatch.delenv(var, raising=False)
    with pytest.raises(Exception) as exc:
        Config(_env_file=None)
    assert "wc_base_url" in str(exc.value)


def test_secrets_not_in_repr():
    assert KEY not in repr(make_config()) and SECRET not in repr(make_config())


def test_blank_secret_rejected():
    with pytest.raises(ValidationError):
        make_config(wc_consumer_key="  ")


@pytest.mark.parametrize(
    "url,expected",
    [
        ("http://localhost:8080", True),
        ("http://127.0.0.1", True),
        ("http://[::1]:8000", True),
        ("http://LOCALHOST", True),
        ("http://localhost.evil.com", False),
        ("http://evil.com/?x=localhost", False),
        ("http://127.0.0.1.evil.com", False),
        ("https://shop.example.com", False),
    ],
)
def test_is_local_host_is_exact_not_substring(url, expected):
    assert is_local_host(url) is expected


# ---------------------------------------------------------------- rate limiter


async def test_bucket_allows_burst_then_waits():
    clock = FakeClock()
    bucket = TokenBucket(5, clock=clock, sleep=clock.sleep)
    for _ in range(5):
        await bucket.acquire()
    assert clock.sleeps == []
    await bucket.acquire()
    assert clock.sleeps == [pytest.approx(0.2)]


async def test_bucket_does_not_double_credit_sleep():
    clock = FakeClock()
    bucket = TokenBucket(5, clock=clock, sleep=clock.sleep)
    for _ in range(5 + 10):
        await bucket.acquire()
    # 10 extra tokens at 5/sec must take about 2 seconds in total, never less
    assert clock.now - 1000.0 == pytest.approx(2.0, abs=0.01)


async def test_bucket_refills_with_time_and_caps_at_capacity():
    clock = FakeClock()
    bucket = TokenBucket(5, clock=clock, sleep=clock.sleep)
    for _ in range(5):
        await bucket.acquire()
    clock.now += 100
    for _ in range(5):
        await bucket.acquire()
    assert clock.sleeps == []  # capacity capped at 5
    await bucket.acquire()
    assert clock.sleeps  # 6th waits


async def test_bucket_with_rate_below_one_still_works():
    clock = FakeClock()
    bucket = TokenBucket(0.5, clock=clock, sleep=clock.sleep)
    await bucket.acquire()
    await bucket.acquire()
    assert clock.sleeps == [pytest.approx(2.0)]


async def test_bucket_max_wait_raises_timeout():
    clock = FakeClock()
    bucket = TokenBucket(1, clock=clock, sleep=clock.sleep)
    await bucket.acquire()
    with pytest.raises(ConnectorError) as exc:
        await bucket.acquire(max_wait=0.1)
    assert exc.value.code is ErrorCode.TIMEOUT


# ---------------------------------------------------------------- circuit breaker


def test_breaker_full_cycle():
    clock = FakeClock()
    cb = CircuitBreaker(5, 30.0, clock=clock)
    for _ in range(4):
        assert cb.allow()
        cb.record_failure()
    assert cb.state is CircuitState.CLOSED
    cb.record_failure()
    assert cb.state is CircuitState.OPEN and not cb.allow()
    clock.now += 29
    assert not cb.allow()
    clock.now += 1
    assert cb.allow() and cb.state is CircuitState.HALF_OPEN
    assert not cb.allow()  # exactly ONE probe at a time
    cb.record_success()
    assert cb.state is CircuitState.CLOSED and cb.allow()


def test_breaker_failed_probe_reopens_for_another_window():
    clock = FakeClock()
    cb = CircuitBreaker(2, 30.0, clock=clock)
    cb.record_failure()
    cb.record_failure()
    clock.now += 30
    assert cb.allow()
    cb.record_failure()
    assert cb.state is CircuitState.OPEN and not cb.allow()
    clock.now += 30
    assert cb.allow()


def test_breaker_success_resets_consecutive_count():
    cb = CircuitBreaker(3, 30.0, clock=FakeClock())
    cb.record_failure()
    cb.record_failure()
    cb.record_success()
    cb.record_failure()
    assert cb.state is CircuitState.CLOSED


def test_breaker_release_frees_probe_slot():
    clock = FakeClock()
    cb = CircuitBreaker(1, 30.0, clock=clock)
    cb.record_failure()
    clock.now += 30
    assert cb.allow() and not cb.allow()
    cb.release()
    assert cb.allow()


# ---------------------------------------------------------------- cache


def test_cache_ttl_and_lru_eviction():
    clock = FakeClock()
    cache = BoundedLRUCache(2, clock=clock)
    cache.set("a", {"v": 1}, 10)
    cache.set("b", {"v": 2}, 10)
    assert cache.get("a") == {"v": 1}  # touch a -> b is now least recently used
    cache.set("c", {"v": 3}, 10)
    assert cache.get("b") is None and cache.get("a") and cache.get("c")
    assert len(cache) == 2
    clock.now += 10
    assert cache.get("a") is None


def test_cache_never_stores_errors_or_zero_ttl():
    cache = BoundedLRUCache(10, clock=FakeClock())
    cache.set("e", {"error": {"code": "SERVER_ERROR"}}, 10)
    cache.set("z", {"v": 1}, 0)
    assert len(cache) == 0


def test_cache_returns_copies():
    cache = BoundedLRUCache(10, clock=FakeClock())
    cache.set("k", {"v": [1]}, 10)
    cache.get("k")["v"].append(2)
    assert cache.get("k") == {"v": [1]}
