"""Dependency container. Tools receive this explicitly (no module-level globals)."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

import httpx

from .audit import AuditLogger, configure_logging
from .cache import BoundedLRUCache
from .client import WooCommerceClient
from .config import Config


def _utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass
class Deps:
    config: Config
    client: WooCommerceClient
    audit: AuditLogger
    product_cache: BoundedLRUCache
    inventory_cache: BoundedLRUCache
    now: Callable[[], datetime] = field(default=_utcnow)


def build_deps(
    config: Config,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    clock: Callable[[], float] = time.monotonic,
    log_stream=None,
) -> Deps:
    logger = configure_logging(config, log_stream)
    return Deps(
        config=config,
        client=WooCommerceClient(config, clock=clock, transport=transport),
        audit=AuditLogger(logger),
        product_cache=BoundedLRUCache(config.cache_max_entries, clock=clock),
        inventory_cache=BoundedLRUCache(config.cache_max_entries, clock=clock),
    )
