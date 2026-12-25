"""Configuration for the local vendor console (VEN-01).

Everything lives outside the repository: the SQLite ledger, the session secret
and the path to the Ed25519 private key. The console is a single-user tool on
the vendor's own machine, so a JSON file plus environment overrides is enough.
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
from dataclasses import dataclass, field, replace
from pathlib import Path

from dukkan_vendor import keys
from dukkan_vendor.security import hash_password
from rules_engine import licensing as rules


class ConfigError(Exception):
    """The console is not initialised or the configuration is invalid."""


def _data_home() -> Path:
    """XDG data directory for the console on Linux and other POSIX systems."""
    base = os.environ.get("XDG_DATA_HOME")
    if base:
        return Path(base) / "dukkan-vendor"
    return Path.home() / ".local" / "share" / "dukkan-vendor"


def _config_home() -> Path:
    """XDG config directory for the console on Linux and other POSIX systems."""
    base = os.environ.get("XDG_CONFIG_HOME")
    if base:
        return Path(base) / "dukkan-vendor"
    return Path.home() / ".config" / "dukkan-vendor"


def default_home() -> Path:
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA")
        if base:
            return Path(base) / "DukkanVendor"
    return _data_home()


def default_private_key_path() -> Path:
    if os.name == "nt":
        return Path("C:/DukkanStore/license-private-key.pem")
    return _config_home() / "license-private-key.pem"


def default_export_dir() -> Path:
    if os.name == "nt":
        return Path("C:/DukkanStore/issued")
    return default_home() / "issued"


def ensure_private_dir(path: Path) -> Path:
    """Create a directory only the current user can enter (0700 on POSIX)."""
    path.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(path, 0o700)
    return path


@dataclass(frozen=True)
class Settings:
    """Runtime settings. Tests build this directly; the app loads it from disk."""

    home: Path
    password_hash: str
    session_secret: str
    private_key_path: Path = field(default_factory=default_private_key_path)
    export_dir: Path = field(default_factory=default_export_dir)
    expected_public_key_hex: str = keys.PUBLIC_KEY_HEX
    default_edition: str = keys.DEFAULT_EDITION
    default_features: tuple[str, ...] = keys.DEFAULT_FEATURES
    license_prefix: str = keys.LICENSE_PREFIX
    grace_days: int = rules.GRACE_DAYS
    host: str = keys.DEFAULT_HOST
    port: int = keys.DEFAULT_PORT

    @property
    def db_path(self) -> Path:
        return self.home / "ledger.db"

    @property
    def config_path(self) -> Path:
        return self.home / "config.json"

    @property
    def backup_dir(self) -> Path:
        return self.home / "backups"

    def with_password(self, password: str) -> Settings:
        return replace(self, password_hash=hash_password(password))


def new_settings(
    *,
    home: Path | None = None,
    private_key_path: Path | None = None,
    export_dir: Path | None = None,
) -> Settings:
    """Fresh settings with a random session secret, before a password is set."""
    return Settings(
        home=Path(home) if home else default_home(),
        password_hash="",
        session_secret=secrets.token_urlsafe(32),
        private_key_path=Path(private_key_path) if private_key_path else default_private_key_path(),
        export_dir=Path(export_dir) if export_dir else default_export_dir(),
    )


def write_config(settings: Settings) -> Path:
    """Persist the non-env settings. The file is private to the current user."""
    home = settings.home
    ensure_private_dir(home)
    payload = {
        "password_hash": settings.password_hash,
        "session_secret": settings.session_secret,
        "private_key_path": str(settings.private_key_path),
        "export_dir": str(settings.export_dir),
        "default_edition": settings.default_edition,
        "license_prefix": settings.license_prefix,
        "grace_days": settings.grace_days,
        "host": settings.host,
        "port": settings.port,
    }
    path = home / "config.json"
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    with contextlib.suppress(OSError):
        os.chmod(path, 0o600)
    return path


def _config_port(value: object) -> int:
    """Return a valid TCP port from the config, or the default when unset."""
    if value in (None, ""):
        return keys.DEFAULT_PORT
    try:
        port = int(str(value))
    except ValueError as exc:
        raise ConfigError(f"Invalid port in config.json: {value!r}") from exc
    if not 1 <= port <= 65535:
        raise ConfigError(f"Port out of range in config.json: {port}")
    return port


def load_settings(home: Path | None = None) -> Settings:
    """Load settings from ``config.json`` plus environment overrides."""
    env_home = os.environ.get("DUKKAN_VENDOR_HOME")
    resolved_home = Path(home or env_home or default_home())
    path = resolved_home / "config.json"
    if not path.is_file():
        raise ConfigError(f"No vendor configuration at {path}. Run `dukkan-vendor init` first.")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError(f"Cannot read {path}: {exc}") from exc

    private_key_env = os.environ.get("DUKKAN_VENDOR_PRIVATE_KEY") or os.environ.get(
        "DUKKAN_VENDOR_KEY"
    )
    export_env = os.environ.get("DUKKAN_VENDOR_EXPORT_DIR")
    settings = Settings(
        home=resolved_home,
        password_hash=str(raw.get("password_hash") or ""),
        session_secret=str(raw.get("session_secret") or ""),
        private_key_path=Path(
            private_key_env or raw.get("private_key_path") or default_private_key_path()
        ),
        export_dir=Path(export_env or raw.get("export_dir") or default_export_dir()),
        default_edition=str(raw.get("default_edition") or keys.DEFAULT_EDITION),
        license_prefix=str(raw.get("license_prefix") or keys.LICENSE_PREFIX),
        grace_days=int(raw.get("grace_days") or rules.GRACE_DAYS),
        host=str(raw.get("host") or keys.DEFAULT_HOST),
        port=_config_port(raw.get("port")),
    )
    if not settings.session_secret:
        raise ConfigError(f"{path} has no session secret. Run `dukkan-vendor init --force`.")
    if not settings.password_hash:
        raise ConfigError(f"{path} has no password. Run `dukkan-vendor init --force`.")
    return settings
