"""Static contracts that keep the vendor console out of the customer build (VEN-01).

The console signs keys with the private key. It must never reach the store image,
the Windows installer or a customer's machine, and it must agree with the public
key embedded in ``dukkan_guard``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONSOLE = ROOT / "vendor" / "console"
SIGNER = ROOT / "packages" / "licensing-signer"
KEYS = CONSOLE / "src" / "dukkan_vendor" / "keys.py"
GUARD_LICENSING = ROOT / "apps" / "dukkan_guard" / "dukkan_guard" / "licensing.py"
CLI = ROOT / "scripts" / "dukkan-license.py"
I18N = CONSOLE / "src" / "dukkan_vendor" / "i18n"
STORE_DOCKERFILE = ROOT / "infra" / "images" / "store" / "Dockerfile"
COMPOSE = ROOT / "infra" / "compose" / "store.prod.yml"
BUILD = ROOT / "scripts" / "build-installer.sh"
INSTALL = ROOT / "scripts" / "install.ps1"
DOCKERIGNORE = ROOT / ".dockerignore"


def test_console_and_signer_packages_exist() -> None:
    assert (CONSOLE / "pyproject.toml").is_file()
    assert (CONSOLE / "src" / "dukkan_vendor" / "web.py").is_file()


def test_console_keeps_loopback_by_default_and_documents_the_vm_override() -> None:
    keys_text = KEYS.read_text(encoding="utf-8")
    assert 'DEFAULT_HOST = "127.0.0.1"' in keys_text
    assert 'DEFAULT_HOST = "0.0.0.0"' not in keys_text

    config_text = (CONSOLE / "src" / "dukkan_vendor" / "config.py").read_text(encoding="utf-8")
    assert 'raw.get("host")' in config_text
    assert 'raw.get("port")' in config_text

    css = (CONSOLE / "src" / "dukkan_vendor" / "static" / "app.css").read_text(encoding="utf-8")
    assert '"Segoe UI"' in css
    assert '"DejaVu Sans"' in css
    assert '"sans-serif",' not in css
    assert (SIGNER / "pyproject.toml").is_file()
    assert (SIGNER / "src" / "licensing_signer" / "__init__.py").is_file()
    pyproject = (CONSOLE / "pyproject.toml").read_text(encoding="utf-8")
    assert "licensing-signer" in pyproject
    assert "rules-engine" in pyproject
    assert 'dukkan-vendor = "dukkan_vendor.cli:main"' in pyproject


def test_console_and_store_agree_on_the_public_key() -> None:
    console_match = re.search(
        r'PUBLIC_KEY_HEX = "([0-9a-f]{64})"', KEYS.read_text(encoding="utf-8")
    )
    guard_match = re.search(
        r'PUBLIC_KEY_HEX = "([0-9a-f]{64})"', GUARD_LICENSING.read_text(encoding="utf-8")
    )
    assert console_match, "console PUBLIC_KEY_HEX is missing"
    assert guard_match, "dukkan_guard PUBLIC_KEY_HEX is missing"
    assert console_match.group(1) == guard_match.group(1)


def test_cli_and_console_share_the_signer() -> None:
    cli = CLI.read_text(encoding="utf-8")
    assert "from licensing_signer import" in cli
    assert "packages" in cli and "licensing-signer" in cli
    ledger = (CONSOLE / "src" / "dukkan_vendor" / "ledger.py").read_text(encoding="utf-8")
    assert "from licensing_signer import" in ledger
    # Neither the CLI nor the console may embed a private key.
    signer = (SIGNER / "src" / "licensing_signer" / "__init__.py").read_text(encoding="utf-8")
    for text in (cli, ledger, signer):
        assert "BEGIN PRIVATE KEY" not in text


def test_i18n_files_have_identical_keys_and_no_empty_values() -> None:
    catalogs = {
        code: json.loads((I18N / f"{code}.json").read_text(encoding="utf-8"))
        for code in ("ar", "en")
    }
    assert set(catalogs["ar"]) == set(catalogs["en"])
    for code, catalog in catalogs.items():
        empty = [key for key, value in catalog.items() if not str(value).strip()]
        assert not empty, f"{code} has empty strings: {empty}"
    for edition in ("basic", "pro", "enterprise"):
        assert f"edition.{edition}" in catalogs["ar"]
        assert f"edition.{edition}" in catalogs["en"]


def test_customer_artifacts_never_reference_the_vendor_console() -> None:
    for path in (STORE_DOCKERFILE, COMPOSE, BUILD, INSTALL):
        text = path.read_text(encoding="utf-8")
        assert "vendor/console" not in text, path
        assert "dukkan_vendor" not in text, path
        assert "dukkan-vendor" not in text, path


def test_store_apps_do_not_import_the_vendor_packages() -> None:
    offenders: list[Path] = []
    for path in (ROOT / "apps").rglob("*.py"):
        text = path.read_text(encoding="utf-8", errors="ignore")
        if "dukkan_vendor" in text or "licensing_signer" in text:
            offenders.append(path)
    assert not offenders, offenders


def test_dockerignore_excludes_the_console() -> None:
    text = DOCKERIGNORE.read_text(encoding="utf-8")
    assert "vendor/" in text


def test_linux_defaults_and_the_user_unit_are_documented() -> None:
    """The vendor machine is Linux; the console must not default to C:\\."""
    config = (CONSOLE / "src" / "dukkan_vendor" / "config.py").read_text(encoding="utf-8")
    assert '"XDG_DATA_HOME"' in config
    assert '"XDG_CONFIG_HOME"' in config
    assert '".local" / "share" / "dukkan-vendor"' in config
    assert '".config" / "dukkan-vendor"' in config
    assert "DUKKAN_VENDOR_PRIVATE_KEY" in config

    unit = CONSOLE / "deploy" / "dukkan-vendor.service.example"
    assert unit.is_file()
    unit_text = unit.read_text(encoding="utf-8")
    assert "ExecStart=" in unit_text
    assert "dukkan-vendor serve" in unit_text
    assert "ConditionPathExists=" in unit_text
    assert "UMask=0077" in unit_text

    docs = (ROOT / "docs" / "31-vendor-console.md").read_text(encoding="utf-8")
    assert "systemctl --user enable --now dukkan-vendor.service" in docs
    assert "~/.config/dukkan-vendor/license-private-key.pem" in docs


def test_vendor_console_has_a_system_service_and_installer() -> None:
    unit = CONSOLE / "deploy" / "dukkan-vendor.service"
    assert unit.is_file()
    text = unit.read_text(encoding="utf-8")
    assert "User=dukkan-vendor" in text
    assert "Group=dukkan-vendor" in text
    assert "EnvironmentFile=/etc/dukkan-vendor/env" in text
    assert (
        "ExecStart=/opt/dukkan-vendor/.venv/bin/dukkan-vendor serve --host 127.0.0.1 --port 8090"
        in text
    )
    assert "Restart=on-failure" in text
    assert "ProtectSystem=strict" in text
    assert "ReadWritePaths=/var/lib/dukkan-vendor" in text

    script = CONSOLE / "deploy" / "install-service.sh"
    assert script.is_file()
    script_text = script.read_text(encoding="utf-8")
    assert "useradd --system" in script_text
    assert "install -m 0600" in script_text
    assert "runuser -u" in script_text
    assert 'systemctl enable --now "$SERVICE_NAME"' in script_text
    assert "--private-key" in script_text
    assert "Refusing a private key inside the repository" in script_text

    docs = (ROOT / "docs" / "31-vendor-console.md").read_text(encoding="utf-8")
    assert "install-service.sh" in docs
    assert "systemctl status dukkan-vendor" in docs
