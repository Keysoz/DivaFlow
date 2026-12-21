"""Cloud API settings (TASK-PUB-01). Secrets come from the environment/secret manager."""

from __future__ import annotations

import re
from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

WEBHOOK_SECRET_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,256}")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    environment: str = "dev"
    database_url: str = "sqlite+pysqlite:///./dukkan.db"
    jwt_secret: SecretStr = SecretStr("dev-only-change-me-please-32-bytes-minimum")
    mfa_encryption_key: SecretStr = SecretStr("dev-mfa-key-change-me-32-bytes-minimum")
    jwt_algorithm: str = "HS256"
    access_token_minutes: int = 30
    refresh_token_days: int = 14
    mfa_issuer: str = "Dukkan"
    bootstrap_token: SecretStr = SecretStr("dev-bootstrap-token")
    cors_origins: list[str] = []
    trusted_proxies: list[str] = []
    audit_retention_days: int = 365
    store_gateway_url: str = ""
    store_gateway_token: SecretStr = SecretStr("")
    store_gateway_timeout_seconds: float = 10.0
    link_watchdog_enabled: bool = False
    link_check_interval_seconds: int = 15
    catalog_full_reconcile_hours: int = 24
    stock_alerts_enabled: bool = False
    stock_alert_interval_minutes: int = 15
    large_document_alerts_enabled: bool = False
    large_document_alert_interval_minutes: int = 5
    license_alerts_enabled: bool = False
    license_alert_interval_hours: int = 24
    daily_summary_enabled: bool = False
    daily_summary_hour: int = 21
    daily_summary_interval_minutes: int = 5
    telegram_bot_token: SecretStr = SecretStr("")
    telegram_webhook_secret: SecretStr = SecretStr("")
    telegram_webhook_url: str = ""
    telegram_owner_chat_id: str = ""
    telegram_api_base_url: str = "https://api.telegram.org"
    telegram_timeout_seconds: float = 10.0
    # Dev only: receive updates with getUpdates instead of a public webhook.
    telegram_polling_enabled: bool = False
    telegram_poll_timeout_seconds: int = 20
    # PUB-01 hardening: per-IP rate limiting on auth/admin surfaces.
    rate_limit_enabled: bool = True
    rate_limit_auth_per_minute: int = 60
    # Email verification (staff invites); the owner is exempt (trusted root).
    require_email_verified: bool = False
    email_verification_hours: int = 48
    # Observability: empty DSN disables Sentry entirely.
    sentry_dsn: SecretStr = SecretStr("")
    # Object storage (media arrives with PUB-06; settings land now so the
    # deployment shape is fixed). Empty bucket = not configured.
    s3_endpoint_url: str = ""
    s3_bucket: str = ""
    s3_region: str = "auto"
    s3_access_key_id: SecretStr = SecretStr("")
    s3_secret_access_key: SecretStr = SecretStr("")
    storage_public_base_url: str = ""

    @property
    def storage_configured(self) -> bool:
        return bool(self.s3_bucket and self.s3_access_key_id.get_secret_value())

    def validate_for_runtime(self) -> None:
        if self.environment not in {"dev", "staging", "production"}:
            raise RuntimeError("ENVIRONMENT must be dev, staging or production")
        if self.environment != "dev":
            if self.jwt_secret.get_secret_value() == "dev-only-change-me-please-32-bytes-minimum":
                raise RuntimeError("JWT_SECRET must be set outside dev")
            if (
                self.mfa_encryption_key.get_secret_value()
                == "dev-mfa-key-change-me-32-bytes-minimum"
            ):
                raise RuntimeError("MFA_ENCRYPTION_KEY must be set outside dev")
            if self.bootstrap_token.get_secret_value() == "dev-bootstrap-token":
                raise RuntimeError("BOOTSTRAP_TOKEN must be set outside dev")
            if self.store_gateway_url and not self.store_gateway_token.get_secret_value():
                raise RuntimeError("STORE_GATEWAY_TOKEN must be set when STORE_GATEWAY_URL is set")
        if self.rate_limit_auth_per_minute < 1:
            raise RuntimeError("RATE_LIMIT_AUTH_PER_MINUTE must be positive")
        if self.email_verification_hours < 1:
            raise RuntimeError("EMAIL_VERIFICATION_HOURS must be positive")
        if len(self.jwt_secret.get_secret_value()) < 32:
            raise RuntimeError("JWT_SECRET must be at least 32 bytes")
        if len(self.mfa_encryption_key.get_secret_value()) < 32:
            raise RuntimeError("MFA_ENCRYPTION_KEY must be at least 32 bytes")
        if self.link_check_interval_seconds < 1:
            raise RuntimeError("LINK_CHECK_INTERVAL_SECONDS must be positive")
        if self.catalog_full_reconcile_hours < 1:
            raise RuntimeError("CATALOG_FULL_RECONCILE_HOURS must be positive")
        if self.link_watchdog_enabled and not self.store_gateway_url:
            raise RuntimeError("STORE_GATEWAY_URL must be set when LINK_WATCHDOG_ENABLED is true")
        if self.stock_alert_interval_minutes < 1:
            raise RuntimeError("STOCK_ALERT_INTERVAL_MINUTES must be positive")
        if self.stock_alerts_enabled and not self.store_gateway_url:
            raise RuntimeError("STORE_GATEWAY_URL must be set when STOCK_ALERTS_ENABLED is true")
        if self.large_document_alert_interval_minutes < 1:
            raise RuntimeError("LARGE_DOCUMENT_ALERT_INTERVAL_MINUTES must be positive")
        if self.large_document_alerts_enabled and not self.store_gateway_url:
            raise RuntimeError(
                "STORE_GATEWAY_URL must be set when LARGE_DOCUMENT_ALERTS_ENABLED is true"
            )
        if self.license_alert_interval_hours < 1:
            raise RuntimeError("LICENSE_ALERT_INTERVAL_HOURS must be positive")
        if self.license_alerts_enabled and not self.store_gateway_url:
            raise RuntimeError("STORE_GATEWAY_URL must be set when LICENSE_ALERTS_ENABLED is true")
        if self.telegram_timeout_seconds <= 0:
            raise RuntimeError("TELEGRAM_TIMEOUT_SECONDS must be positive")
        if self.telegram_polling_enabled:
            if self.environment != "dev":
                raise RuntimeError(
                    "TELEGRAM_POLLING_ENABLED is a development mode; production uses the webhook"
                )
            if not self.telegram_bot_token.get_secret_value():
                raise RuntimeError("TELEGRAM_BOT_TOKEN must be set when polling is enabled")
            if self.telegram_poll_timeout_seconds < 0:
                raise RuntimeError("TELEGRAM_POLL_TIMEOUT_SECONDS must be zero or positive")
        secret = self.telegram_webhook_secret.get_secret_value()
        if secret and not WEBHOOK_SECRET_PATTERN.fullmatch(secret):
            raise RuntimeError(
                "TELEGRAM_WEBHOOK_SECRET must be 1-256 characters of A-Z, a-z, 0-9, _ or -"
            )
        if self.environment != "dev":
            if self.telegram_bot_token.get_secret_value() and not secret:
                raise RuntimeError(
                    "TELEGRAM_WEBHOOK_SECRET must be set when TELEGRAM_BOT_TOKEN is set"
                )
            if self.telegram_webhook_url and not self.telegram_bot_token.get_secret_value():
                raise RuntimeError(
                    "TELEGRAM_BOT_TOKEN must be set when TELEGRAM_WEBHOOK_URL is set"
                )


@lru_cache
def get_settings() -> Settings:
    return Settings()
