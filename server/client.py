"""WooCommerce REST client. Every outbound call goes through WooCommerceClient.request()."""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import httpx

from .circuit_breaker import CircuitBreaker
from .config import Config, is_local_host
from .errors import ESCALATE, NOT_FOUND_MESSAGE, ConnectorError, ErrorCode
from .ratelimit import TokenBucket

log = logging.getLogger("woocommerce_mcp")

# Outcome classification for the circuit breaker (applied after retries are exhausted).
_UPSTREAM_DOWN = {ErrorCode.SERVER_ERROR, ErrorCode.TIMEOUT}
_UPSTREAM_ALIVE = {
    ErrorCode.NOT_FOUND,
    ErrorCode.AUTH_ERROR,
    ErrorCode.VALIDATION_ERROR,
    ErrorCode.RATE_LIMITED,
}


@dataclass(frozen=True)
class ApiResult:
    data: Any
    total_pages: int | None = None
    total: int | None = None


class Budget:
    """Wall-clock budget shared by every wait and request inside ONE tool call."""

    def __init__(self, seconds: float, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._deadline = clock() + seconds

    def remaining(self) -> float:
        return self._deadline - self._clock()


def _int_header(value: str | None) -> int | None:
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


def _parse_retry_after(value: str | None) -> float | None:
    """Retry-After as integer seconds. HTTP-date form is ignored (we fall back to backoff)."""
    if value is None:
        return None
    try:
        seconds = int(value.strip())
    except ValueError:
        return None
    return float(seconds) if seconds >= 0 else None


class WooCommerceClient:
    def __init__(
        self,
        config: Config,
        *,
        limiter: TokenBucket | None = None,
        breaker: CircuitBreaker | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rand: Callable[[float, float], float] = random.uniform,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        base = config.wc_base_url
        scheme = urlparse(base).scheme
        if scheme == "http" and not is_local_host(base):
            raise ConnectorError(
                ErrorCode.VALIDATION_ERROR,
                "Plain HTTP is only allowed for localhost. Use an https:// store URL.",
            )
        if scheme not in ("http", "https"):
            raise ConnectorError(ErrorCode.VALIDATION_ERROR, "WC_BASE_URL must be http(s).")

        self._config = config
        self._clock = clock
        self._sleep = sleep
        self._rand = rand
        self._max_retries = config.max_retries
        self._timeout = config.request_timeout_sec
        # WooCommerce only accepts Basic auth over HTTPS; over local HTTP it needs query params.
        self._query_auth = scheme == "http"
        self.limiter = limiter or TokenBucket(config.rate_limit_per_sec, clock=clock, sleep=sleep)
        self.breaker = breaker or CircuitBreaker(5, 30.0, clock=clock)
        self._http = httpx.AsyncClient(
            base_url=f"{base}/wp-json/wc/v3",
            auth=None if self._query_auth else httpx.BasicAuth(*config.secrets),
            verify=True,  # TLS verification is never disabled
            timeout=self._timeout,
            follow_redirects=False,  # a redirect could carry credentials elsewhere
            transport=transport,
            headers={"Accept": "application/json", "User-Agent": "woocommerce-mcp-connector/0.1"},
        )

    # ------------------------------------------------------------------ public API

    def new_budget(self) -> Budget:
        return Budget(self._config.total_time_budget_sec, self._clock)

    async def get(
        self, endpoint: str, params: dict[str, Any] | None = None, budget: Budget | None = None
    ) -> ApiResult:
        return await self.request("GET", endpoint, params, budget)

    async def request(
        self,
        method: str,
        endpoint: str,
        params: dict[str, Any] | None = None,
        budget: Budget | None = None,
    ) -> ApiResult:
        """The single choke point: GET-only, breaker, rate limit, retries and time budget."""
        if method.upper() != "GET":
            raise ConnectorError(
                ErrorCode.VALIDATION_ERROR,
                "Only GET requests are permitted; this connector is read-only.",
            )
        budget = budget or self.new_budget()
        if not self.breaker.allow():
            raise ConnectorError(
                ErrorCode.UPSTREAM_UNAVAILABLE,
                "WooCommerce looks unavailable, so requests are paused for a short while.",
            )
        try:
            result = await self._send_with_retries(endpoint, params or {}, budget)
        except ConnectorError as exc:
            if exc.code in _UPSTREAM_DOWN:
                self.breaker.record_failure()
            elif exc.code in _UPSTREAM_ALIVE:
                self.breaker.record_success()  # any 4xx proves the upstream is answering
            else:
                self.breaker.release()
            raise
        except BaseException:
            self.breaker.release()
            raise
        self.breaker.record_success()
        return result

    async def health_check(self) -> None:
        """Cheap authenticated read. Raises ConnectorError (AUTH_ERROR, SERVER_ERROR, ...)."""
        await self.get("products", {"per_page": 1})
        log.info(
            "Health check OK. The WooCommerce API does not reveal an API key's permission level, "
            "so it cannot be verified here; use a Read-only key. This connector only sends GETs."
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    # ------------------------------------------------------------------ internals

    def _backoff(self, attempt: int) -> float:
        base = min(10.0, 2.0**attempt)
        return min(10.0, base + self._rand(0.0, base))

    def _budget_error(self) -> ConnectorError:
        return ConnectorError(
            ErrorCode.TIMEOUT,
            f"The {self._config.total_time_budget_sec:g}s time budget for this call ran out.",
            retryable=False,
            guidance=ESCALATE,
        )

    def _exhausted(self, kind: str) -> ConnectorError:
        n = self._max_retries
        table = {
            "429": (
                ErrorCode.RATE_LIMITED,
                f"WooCommerce kept rate-limiting us after {n} retries.",
            ),
            "5xx": (
                ErrorCode.SERVER_ERROR,
                f"WooCommerce kept returning errors after {n} retries.",
            ),
            "timeout": (
                ErrorCode.TIMEOUT,
                f"WooCommerce did not answer in time after {n} retries.",
            ),
            "network": (ErrorCode.SERVER_ERROR, f"Could not reach WooCommerce after {n} retries."),
        }
        code, message = table[kind]
        return ConnectorError(code, message, retryable=False, guidance=ESCALATE)

    @staticmethod
    def _map_status(status: int) -> ConnectorError:
        if status in (400, 422):
            return ConnectorError(
                ErrorCode.VALIDATION_ERROR, f"WooCommerce rejected the request (HTTP {status})."
            )
        if status in (401, 403):
            return ConnectorError(
                ErrorCode.AUTH_ERROR,
                "WooCommerce rejected the connector's credentials "
                "(wrong, revoked, or no read access).",
            )
        if status == 404:
            return ConnectorError(ErrorCode.NOT_FOUND, NOT_FOUND_MESSAGE)
        if 400 <= status < 500:
            return ConnectorError(
                ErrorCode.VALIDATION_ERROR, f"WooCommerce rejected the request (HTTP {status})."
            )
        return ConnectorError(
            ErrorCode.SERVER_ERROR, f"Unexpected response from WooCommerce (HTTP {status})."
        )

    async def _send_with_retries(
        self, endpoint: str, params: dict[str, Any], budget: Budget
    ) -> ApiResult:
        query = {k: v for k, v in params.items() if v is not None}
        if self._query_auth:
            query["consumer_key"], query["consumer_secret"] = self._config.secrets

        kind = "network"
        for attempt in range(self._max_retries + 1):
            if budget.remaining() <= 0:
                raise self._budget_error()
            await self.limiter.acquire(max_wait=budget.remaining())  # every attempt is limited
            remaining = budget.remaining()
            if remaining <= 0:
                raise self._budget_error()

            retry_after: float | None = None
            try:
                response = await self._http.get(
                    endpoint.lstrip("/"), params=query, timeout=min(self._timeout, remaining)
                )
            except httpx.TimeoutException:
                kind = "timeout"
            except httpx.TransportError:
                kind = "network"  # never include str(exc): it can contain the URL (and creds)
            else:
                status = response.status_code
                if status == 200:
                    return self._parse(response)
                if status == 429 or status >= 500:
                    kind = "429" if status == 429 else "5xx"
                    retry_after = _parse_retry_after(response.headers.get("Retry-After"))
                else:
                    raise self._map_status(status)

            if attempt == self._max_retries:
                break
            delay = retry_after if retry_after is not None else self._backoff(attempt)
            if delay > budget.remaining():
                if retry_after is not None:
                    code = ErrorCode.RATE_LIMITED if kind == "429" else ErrorCode.SERVER_ERROR
                    raise ConnectorError(
                        code,
                        f"WooCommerce asked us to wait {delay:g}s, longer than the time left.",
                        retryable=False,
                        guidance=ESCALATE,
                    )
                raise self._budget_error()
            await self._sleep(delay)
        raise self._exhausted(kind)

    @staticmethod
    def _parse(response: httpx.Response) -> ApiResult:
        try:
            data = response.json()
        except ValueError:
            raise ConnectorError(
                ErrorCode.SERVER_ERROR,
                "WooCommerce returned a malformed (non-JSON) response.",
                retryable=False,
                guidance=ESCALATE,
            ) from None
        return ApiResult(
            data=data,
            total_pages=_int_header(response.headers.get("X-WP-TotalPages")),
            total=_int_header(response.headers.get("X-WP-Total")),
        )
