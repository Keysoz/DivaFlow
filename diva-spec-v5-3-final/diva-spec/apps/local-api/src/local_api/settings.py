"""Environment settings for the local API (credentials from env, never hard-coded)."""

import os
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache

from rules_engine.large_documents import (
    DEFAULT_LARGE_PURCHASE_THRESHOLD,
    DEFAULT_LARGE_SALE_THRESHOLD,
    parse_threshold,
)


@dataclass(frozen=True)
class Settings:
    erpnext_url: str
    api_key: str | None
    api_secret: str | None
    username: str | None
    password: str | None
    api_token: str | None
    low_stock_warehouses: tuple[str, ...] = ("Main Inventory", "Shop")
    # DEC-123: a submitted Sales Invoice above this alerts the owner; blank/zero
    # disables it. Purchase Receipt stays off until the owner asks for it.
    large_sale_threshold: Decimal | None = DEFAULT_LARGE_SALE_THRESHOLD
    large_purchase_threshold: Decimal | None = DEFAULT_LARGE_PURCHASE_THRESHOLD

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            erpnext_url=os.environ.get("ERPNEXT_URL", "http://localhost:8080"),
            api_key=os.environ.get("ERPNEXT_API_KEY"),
            api_secret=os.environ.get("ERPNEXT_API_SECRET"),
            username=os.environ.get("ERPNEXT_USER"),
            password=os.environ.get("ERPNEXT_PASSWORD"),
            api_token=os.environ.get("LOCAL_API_TOKEN"),
            low_stock_warehouses=_warehouse_list(
                os.environ.get("LOW_STOCK_WAREHOUSES", "Main Inventory,Shop")
            ),
            large_sale_threshold=parse_threshold(
                os.environ.get("LARGE_SALE_THRESHOLD", str(DEFAULT_LARGE_SALE_THRESHOLD))
            ),
            large_purchase_threshold=parse_threshold(
                os.environ.get("LARGE_PURCHASE_THRESHOLD", "")
            ),
        )


def _warehouse_list(raw: str) -> tuple[str, ...]:
    """Split a comma-separated warehouse setting, dropping blanks."""
    return tuple(part.strip() for part in raw.split(",") if part.strip())


@lru_cache
def get_settings() -> Settings:
    return Settings.from_env()
