"""Linux defaults for the vendor console (VEN-01, DEC-114).

The console runs on the vendor's Linux machine; the Windows paths stay only as
a development fallback. These checks pin the XDG layout and the private
permissions so a refactor cannot quietly move the private key into the repo or
world-readable storage.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

from dukkan_vendor import config


def test_data_and_config_follow_xdg(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))

    assert config._data_home() == tmp_path / "data" / "dukkan-vendor"
    assert config._config_home() == tmp_path / "config" / "dukkan-vendor"


def test_data_and_config_fall_back_to_home(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))

    assert config._data_home() == tmp_path / ".local" / "share" / "dukkan-vendor"
    assert config._config_home() == tmp_path / ".config" / "dukkan-vendor"


def test_ensure_private_dir_is_0700(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "dukkan-vendor"
    config.ensure_private_dir(path)
    assert path.is_dir()
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o700


def test_private_key_env_prefers_the_explicit_name(monkeypatch, tmp_path: Path) -> None:
    home = tmp_path / "home"
    settings = config.new_settings(home=home, export_dir=tmp_path / "issued").with_password(
        "correct horse battery"
    )
    config.write_config(settings)
    monkeypatch.setenv("DUKKAN_VENDOR_HOME", str(home))
    monkeypatch.setenv("DUKKAN_VENDOR_PRIVATE_KEY", "/keys/explicit.pem")
    monkeypatch.setenv("DUKKAN_VENDOR_KEY", "/keys/legacy.pem")

    loaded = config.load_settings()

    assert loaded.private_key_path == Path("/keys/explicit.pem")


def test_host_and_port_round_trip_from_config(tmp_path: Path) -> None:
    """A vendor on a VM exposes the console to the host via config.json."""
    from dataclasses import replace

    home = tmp_path / "home"
    settings = config.new_settings(home=home).with_password("correct horse battery")
    settings = replace(settings, host="0.0.0.0", port=8091)
    config.write_config(settings)

    loaded = config.load_settings(home=home)

    assert loaded.host == "0.0.0.0"
    assert loaded.port == 8091


def test_invalid_port_is_rejected(tmp_path: Path) -> None:
    import json

    import pytest

    home = tmp_path / "home"
    settings = config.new_settings(home=home).with_password("correct horse battery")
    config.write_config(settings)
    path = home / "config.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["port"] = "not-a-port"
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(config.ConfigError, match="Invalid port"):
        config.load_settings(home=home)


def test_ledger_and_wal_files_are_private(tmp_path: Path) -> None:
    from dukkan_vendor.db import Database

    path = tmp_path / "home" / "ledger.db"
    database = Database(path)
    database.dispose()

    assert path.is_file()
    if os.name != "nt":
        for suffix in ("", "-wal", "-shm"):
            candidate = path.with_name(path.name + suffix)
            if candidate.exists():
                assert stat.S_IMODE(candidate.stat().st_mode) == 0o600, candidate
