"""Environment-driven configuration."""

from __future__ import annotations

from urllib.parse import urlparse

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def is_local_host(url: str) -> bool:
    """True only if the URL's hostname is exactly localhost, 127.0.0.1 or ::1.

    Parses the URL (no substring matching), so http://localhost.evil.com is NOT local.
    """
    try:
        host = urlparse(url).hostname
    except ValueError:
        return False
    return host in LOCAL_HOSTS


class Config(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", case_sensitive=False
    )

    wc_base_url: str
    wc_consumer_key: SecretStr
    wc_consumer_secret: SecretStr

    reveal_pii: bool = False
    require_email_for_order_lookup: bool = False

    rate_limit_per_sec: float = Field(default=5.0, gt=0)
    request_timeout_sec: float = Field(default=10.0, gt=0)
    total_time_budget_sec: float = Field(default=30.0, gt=0)
    max_retries: int = Field(default=3, ge=0, le=5)

    product_cache_ttl_sec: float = Field(default=60.0, ge=0)
    inventory_cache_ttl_sec: float = Field(default=30.0, ge=0)
    cache_max_entries: int = Field(default=500, ge=1)

    # Kept as a plain string: pydantic-settings would try to JSON-decode a list[str].
    wc_tracking_meta_keys: str = "_tracking_number,_wc_shipment_tracking_items"
    log_level: str = "INFO"

    @field_validator("wc_base_url")
    @classmethod
    def _normalise_url(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        parsed = urlparse(value)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError("WC_BASE_URL must be an absolute http(s) URL")
        return value

    @field_validator("wc_consumer_key", "wc_consumer_secret")
    @classmethod
    def _not_blank(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError("must not be blank")
        return value

    @field_validator("log_level")
    @classmethod
    def _check_level(cls, value: str) -> str:
        value = value.upper()
        if value not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError("LOG_LEVEL must be DEBUG, INFO, WARNING, ERROR or CRITICAL")
        return value

    @property
    def tracking_keys(self) -> frozenset[str]:
        return frozenset(k.strip() for k in self.wc_tracking_meta_keys.split(",") if k.strip())

    @property
    def secrets(self) -> list[str]:
        return [self.wc_consumer_key.get_secret_value(), self.wc_consumer_secret.get_secret_value()]
