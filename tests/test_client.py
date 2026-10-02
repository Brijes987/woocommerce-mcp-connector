import httpx
import pytest

from server.circuit_breaker import CircuitState
from server.errors import ConnectorError, ErrorCode
from tests.conftest import KEY, SECRET, make_client, make_config


def ok(data=None, **headers):
    return httpx.Response(200, json=data if data is not None else [], headers=headers)


# ---------------------------------------------------------------- read-only + auth + URL rules


async def test_non_get_is_rejected_without_any_http_call(client, api):
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        with pytest.raises(ConnectorError) as exc:
            await client.request(method, "orders")
        assert exc.value.code is ErrorCode.VALIDATION_ERROR and "read-only" in exc.value.message
    assert api.calls.call_count == 0


async def test_https_uses_basic_auth_not_query_params(client, api):
    route = api.get("/orders").mock(return_value=ok())
    await client.get("orders", {"per_page": 1})
    req = route.calls.last.request
    assert req.headers["authorization"].startswith("Basic ")
    assert "consumer_key" not in str(req.url)


async def test_http_localhost_uses_query_params_and_no_basic_header(clock):
    import respx

    cfg = make_config(wc_base_url="http://localhost:8080")
    with respx.mock(base_url="http://localhost:8080/wp-json/wc/v3") as router:
        route = router.get("/orders").mock(return_value=ok())
        await make_client(cfg, clock).get("orders")
        req = route.calls.last.request
    assert req.url.params["consumer_key"] == KEY and req.url.params["consumer_secret"] == SECRET
    assert "authorization" not in req.headers


@pytest.mark.parametrize(
    "url",
    [
        "http://shop.example.com",
        "http://localhost.evil.com",
        "http://evil.com/?h=localhost",
    ],
)
def test_plain_http_to_non_localhost_is_refused(url, clock):
    with pytest.raises(ConnectorError) as exc:
        make_client(make_config(wc_base_url=url), clock)
    assert exc.value.code is ErrorCode.VALIDATION_ERROR


@pytest.mark.parametrize(
    "url", ["http://localhost:8080", "http://127.0.0.1:8080", "http://[::1]:8080"]
)
def test_plain_http_to_localhost_is_allowed(url, clock):
    make_client(make_config(wc_base_url=url), clock)


async def test_success_returns_data_and_pagination_headers(client, api):
    api.get("/orders").mock(
        return_value=ok([{"id": 1}], **{"X-WP-TotalPages": "3", "X-WP-Total": "25"})
    )
    res = await client.get("orders")
    assert res.data == [{"id": 1}] and res.total_pages == 3 and res.total == 25


# ---------------------------------------------------------------- status mapping


@pytest.mark.parametrize(
    "status,code",
    [
        (400, ErrorCode.VALIDATION_ERROR),
        (422, ErrorCode.VALIDATION_ERROR),
        (401, ErrorCode.AUTH_ERROR),
        (403, ErrorCode.AUTH_ERROR),
        (404, ErrorCode.NOT_FOUND),
        (301, ErrorCode.SERVER_ERROR),
    ],
)
async def test_status_mapping_no_retries(client, api, status, code):
    route = api.get("/orders/1").mock(return_value=httpx.Response(status, json={}))
    with pytest.raises(ConnectorError) as exc:
        await client.get("orders/1")
    assert exc.value.code is code and route.call_count == 1


async def test_malformed_json_is_server_error_not_retried(client, api):
    route = api.get("/orders").mock(return_value=httpx.Response(200, text="<html>oops"))
    with pytest.raises(ConnectorError) as exc:
        await client.get("orders")
    assert exc.value.code is ErrorCode.SERVER_ERROR and route.call_count == 1


# ---------------------------------------------------------------- retries


async def test_429_with_retry_after_is_honoured(client, api, clock):
    route = api.get("/orders").mock(
        side_effect=[httpx.Response(429, headers={"Retry-After": "2"}), ok([1])]
    )
    assert (await client.get("orders")).data == [1]
    assert clock.sleeps == [2.0] and route.call_count == 2


async def test_retry_after_longer_than_remaining_budget_fails_immediately(client, api, clock):
    route = api.get("/orders").mock(
        return_value=httpx.Response(429, headers={"Retry-After": "120"})
    )
    with pytest.raises(ConnectorError) as exc:
        await client.get("orders")
    assert exc.value.code is ErrorCode.RATE_LIMITED and not exc.value.retryable
    assert clock.sleeps == [] and route.call_count == 1


async def test_unparsable_retry_after_falls_back_to_backoff(client, api, clock):
    api.get("/orders").mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}),
            ok(),
        ]
    )
    await client.get("orders")
    assert clock.sleeps == [1.0]


async def test_500_then_success(client, api, clock):
    route = api.get("/orders").mock(side_effect=[httpx.Response(500), ok([1])])
    assert (await client.get("orders")).data == [1]
    assert route.call_count == 2 and clock.sleeps == [1.0]


async def test_timeout_is_retried_then_succeeds(client, api):
    route = api.get("/orders").mock(side_effect=[httpx.ReadTimeout("t"), ok([1])])
    assert (await client.get("orders")).data == [1] and route.call_count == 2


async def test_exhausted_5xx_not_retryable_and_escalates(client, api, clock):
    route = api.get("/orders").mock(return_value=httpx.Response(503))
    with pytest.raises(ConnectorError) as exc:
        await client.get("orders")
    e = exc.value
    assert e.code is ErrorCode.SERVER_ERROR and e.retryable is False and "human" in e.guidance
    assert route.call_count == 4  # 1 try + 3 retries
    assert clock.sleeps == [1.0, 2.0, 4.0]  # exponential (jitter pinned to 0 in tests)


@pytest.mark.parametrize(
    "effect,code",
    [
        (httpx.Response(429), ErrorCode.RATE_LIMITED),
        (httpx.ReadTimeout("t"), ErrorCode.TIMEOUT),
        (httpx.ConnectError("c"), ErrorCode.SERVER_ERROR),
    ],
)
async def test_exhaustion_codes(client, api, effect, code):
    api.get("/orders").mock(side_effect=[effect] * 4)
    with pytest.raises(ConnectorError) as exc:
        await client.get("orders")
    assert exc.value.code is code and exc.value.retryable is False


async def test_jitter_is_added_and_backoff_capped(config, clock, api):
    client = make_client(config, clock)
    client._rand = lambda a, b: b  # maximum jitter
    assert client._backoff(0) == 2.0 and client._backoff(1) == 4.0 and client._backoff(5) == 10.0


async def test_limiter_token_taken_on_every_attempt(config, clock, api):
    client = make_client(config, clock)
    taken = []
    original = client.limiter.acquire

    async def spy(max_wait=None):
        taken.append(max_wait)
        await original(max_wait)

    client.limiter.acquire = spy
    api.get("/orders").mock(side_effect=[httpx.Response(500), httpx.Response(500), ok()])
    await client.get("orders")
    assert len(taken) == 3


# ---------------------------------------------------------------- time budget


async def test_budget_exhaustion_returns_timeout(clock, api):
    client = make_client(make_config(total_time_budget_sec=2.5), clock)
    api.get("/orders").mock(return_value=httpx.Response(500))
    with pytest.raises(ConnectorError) as exc:
        await client.get("orders")
    assert exc.value.code is ErrorCode.TIMEOUT and clock.sleeps == [1.0]


async def test_per_request_timeout_is_min_of_config_and_remaining(clock, api):
    client = make_client(make_config(total_time_budget_sec=4), clock)
    route = api.get("/orders").mock(return_value=ok())
    await client.get("orders")
    assert route.calls.last.request.extensions["timeout"]["read"] == 4.0
    client2 = make_client(make_config(), clock)
    await client2.get("orders")
    assert route.calls.last.request.extensions["timeout"]["read"] == 10.0


async def test_limiter_wait_counts_against_budget(clock, api):
    client = make_client(make_config(rate_limit_per_sec=0.1, total_time_budget_sec=3), clock)
    api.get("/orders").mock(return_value=ok())
    await client.get("orders")
    with pytest.raises(ConnectorError) as exc:
        await client.get("orders")  # would need to wait 10s for a token
    assert exc.value.code is ErrorCode.TIMEOUT


async def test_one_budget_is_shared_across_requests_in_a_tool_call(clock, api):
    client = make_client(make_config(total_time_budget_sec=5), clock)
    api.get("/orders").mock(return_value=ok())
    budget = client.new_budget()
    clock.now += 6
    with pytest.raises(ConnectorError) as exc:
        await client.get("orders", budget=budget)
    assert exc.value.code is ErrorCode.TIMEOUT


# ---------------------------------------------------------------- circuit breaker integration


def _fast_fail_client(clock):
    return make_client(make_config(max_retries=0), clock)


async def test_breaker_opens_after_5_failures_then_fails_fast_then_recovers(clock, api):
    client = _fast_fail_client(clock)
    route = api.get("/orders").mock(return_value=httpx.Response(500))
    for _ in range(5):
        with pytest.raises(ConnectorError):
            await client.get("orders")
    assert client.breaker.state is CircuitState.OPEN
    calls_before = route.call_count
    with pytest.raises(ConnectorError) as exc:
        await client.get("orders")
    assert exc.value.code is ErrorCode.UPSTREAM_UNAVAILABLE and route.call_count == calls_before

    clock.now += 30
    route.mock(return_value=ok())  # upstream recovered
    await client.get("orders")  # the single probe
    assert client.breaker.state is CircuitState.CLOSED


async def test_failed_probe_keeps_circuit_open(clock, api):
    client = _fast_fail_client(clock)
    api.get("/orders").mock(return_value=httpx.Response(500))
    for _ in range(5):
        with pytest.raises(ConnectorError):
            await client.get("orders")
    clock.now += 30
    with pytest.raises(ConnectorError) as exc:
        await client.get("orders")  # probe fails
    assert exc.value.code is ErrorCode.SERVER_ERROR
    with pytest.raises(ConnectorError) as exc:
        await client.get("orders")
    assert exc.value.code is ErrorCode.UPSTREAM_UNAVAILABLE


async def test_4xx_never_opens_breaker_and_counts_as_healthy(clock, api):
    client = _fast_fail_client(clock)
    api.get("/orders/9").mock(return_value=httpx.Response(404))
    for _ in range(20):
        with pytest.raises(ConnectorError):
            await client.get("orders/9")
    assert client.breaker.state is CircuitState.CLOSED


async def test_a_404_resets_the_consecutive_failure_count(clock, api):
    client = _fast_fail_client(clock)
    bad = api.get("/orders").mock(return_value=httpx.Response(500))
    api.get("/orders/9").mock(return_value=httpx.Response(404))
    for _ in range(4):
        with pytest.raises(ConnectorError):
            await client.get("orders")
    with pytest.raises(ConnectorError):
        await client.get("orders/9")
    for _ in range(4):
        with pytest.raises(ConnectorError):
            await client.get("orders")
    assert client.breaker.state is CircuitState.CLOSED and bad.call_count == 8


async def test_breaker_checked_before_limiter(clock, api):
    client = _fast_fail_client(clock)
    client.breaker.state = CircuitState.OPEN
    client.breaker._opened_at = clock.now
    called = []
    client.limiter.acquire = lambda max_wait=None: called.append(1)
    with pytest.raises(ConnectorError):
        await client.get("orders")
    assert called == []


async def test_retries_do_not_count_as_separate_breaker_failures(clock, api):
    client = make_client(make_config(max_retries=3), clock)
    api.get("/orders").mock(return_value=httpx.Response(500))
    with pytest.raises(ConnectorError):
        await client.get("orders")  # 4 HTTP attempts, but ONE tool-level failure
    assert client.breaker.state is CircuitState.CLOSED


# ---------------------------------------------------------------- health check


async def test_health_check_ok(client, api):
    route = api.get("/products").mock(return_value=ok([]))
    await client.health_check()
    assert route.calls.last.request.url.params["per_page"] == "1"


@pytest.mark.parametrize("status", [401, 403])
async def test_health_check_auth_failure(client, api, status):
    api.get("/products").mock(return_value=httpx.Response(status))
    with pytest.raises(ConnectorError) as exc:
        await client.health_check()
    assert exc.value.code is ErrorCode.AUTH_ERROR


async def test_health_check_network_failure(config, clock, api):
    client = make_client(make_config(max_retries=0), clock)
    api.get("/products").mock(side_effect=httpx.ConnectError("down"))
    with pytest.raises(ConnectorError) as exc:
        await client.health_check()
    assert exc.value.code is ErrorCode.SERVER_ERROR
