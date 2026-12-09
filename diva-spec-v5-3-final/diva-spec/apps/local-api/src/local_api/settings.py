"""Environment settings for the local API (credentials from env, never hard-coded)."""

import os
from dataclasses import dataclass
from functools import lru_cache


@dataclass(frozen=True)
class Settings:
    erpnext_url: str
    api_key: str | None
    api_secret: str | None
    username: str | None
    password: str | None
    api_token: str | None
    low_stock_warehouses: tuple[str, ...] = ("Main Inventory", "Shop")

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
        )


def _warehouse_list(raw: str) -> tuple[str, ...]:
    """Split a comma-separated warehouse setting, dropping blanks."""
    return tuple(part.strip() for part in raw.split(",") if part.strip())


@lru_cache
def get_settings() -> Settings:
    return Settings.from_env()
