import io
import logging

import httpx
import pytest
import respx

from scripts import mock_woocommerce as mock
from server.audit import AuditLogger, configure_logging
from server.cache import BoundedLRUCache
from server.client import WooCommerceClient
from server.config import Config
from server.deps import Deps

BASE = "https://shop.example.com"
API = BASE + "/wp-json/wc/v3"
KEY = "ck_testkey123456"
SECRET = "cs_testsecret654321"


class FakeClock:
    """Injectable clock + sleep: tests never really wait."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def make_config(**overrides) -> Config:
    values = {"wc_base_url": BASE, "wc_consumer_key": KEY, "wc_consumer_secret": SECRET}
    values.update(overrides)
    return Config(_env_file=None, **values)


def make_client(config: Config, clock: FakeClock, **kw) -> WooCommerceClient:
    return WooCommerceClient(config, clock=clock, sleep=clock.sleep, rand=lambda a, b: 0.0, **kw)


def make_deps(config: Config, clock: FakeClock, transport=None, stream=None) -> Deps:
    logger = configure_logging(config, stream or io.StringIO())
    return Deps(
        config=config,
        client=make_client(config, clock, transport=transport),
        audit=AuditLogger(logger),
        product_cache=BoundedLRUCache(config.cache_max_entries, clock=clock),
        inventory_cache=BoundedLRUCache(config.cache_max_entries, clock=clock),
    )


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def config() -> Config:
    return make_config()


@pytest.fixture
def api():
    """respx router for https://shop.example.com/wp-json/wc/v3 (no real network)."""
    with respx.mock(base_url=API, assert_all_called=False) as router:
        yield router


@pytest.fixture
def client(config, clock):
    return make_client(config, clock)


@pytest.fixture
def deps(config, clock):
    return make_deps(config, clock)


@pytest.fixture
def mock_deps(clock):
    """Deps wired to the in-process FAKE WooCommerce app (real headers, pagination, filters)."""
    mock.FAULT.update(mode="none", remaining=0)
    config = make_config(
        wc_base_url="http://localhost",
        wc_consumer_key=mock.MOCK_KEY,
        wc_consumer_secret=mock.MOCK_SECRET,
    )
    return make_deps(config, clock, transport=httpx.ASGITransport(app=mock.app))


@pytest.fixture(autouse=True)
def _quiet_logs():
    logging.getLogger("woocommerce_mcp").handlers.clear()
    yield
