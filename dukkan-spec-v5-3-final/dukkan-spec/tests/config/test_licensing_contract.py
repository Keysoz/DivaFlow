"""Static contracts for the offline licensing wiring (TASK-LIC-01).

The Frappe app cannot run in CI here, so these checks lock the parts that must
not regress: the single doctype, the verification entry points, the hook wiring,
the activation page, the vendor-only CLI and the Arabic strings. The pure rules
have their own tests in ``packages/rules-engine/tests/test_licensing.py``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
DUKKAN_GUARD = ROOT / "apps" / "dukkan_guard" / "dukkan_guard"
DOCTYPE = DUKKAN_GUARD / "dukkan_guard" / "doctype" / "dukkan_license" / "dukkan_license.json"
LICENSING = DUKKAN_GUARD / "licensing.py"
HOOKS = DUKKAN_GUARD / "hooks.py"
API = DUKKAN_GUARD / "api.py"
PAGE_PY = DUKKAN_GUARD / "www" / "dukkan_license.py"
PAGE_HTML = DUKKAN_GUARD / "www" / "dukkan-license.html"
BANNER = DUKKAN_GUARD / "public" / "js" / "license_banner.js"
CLI = ROOT / "scripts" / "dukkan-license.py"
CONFIG = ROOT / "infra" / "erpnext-config" / "config.yaml"
GITIGNORE = ROOT / ".gitignore"

LICENSE_STRINGS = (
    "Dukkan License",
    "Activate license",
    "Installation ID",
    "The license signature is not valid.",
    "The trial has ended. Activate a license key to continue.",
    "Your Dukkan subscription has ended. Open /dukkan-license to activate a new key.",
    "License term",
    "Perpetual",
    "Licensed to {0} (perpetual)",
)

PRODUCTION_PUBLIC_KEY_HEX = "e3e04cbcf97b40290d5940d3726b6f39977e96550f00e699564e71f810b650b9"
DEV_PUBLIC_KEY_HEX = "a78557092d438f094a1dde6885dc36780eef78300b4a4ac4b7a38ae13bbfd787"


def test_embedded_key_is_the_production_trust_anchor() -> None:
    """DEC-162: the release trust anchor is the vendor's production public key.

    The throwaway DEC-116 dev pair must not reappear in the shipped store or
    the vendor console; the installer build gate still refuses it explicitly.
    """
    licensing = LICENSING.read_text(encoding="utf-8")
    assert f'PUBLIC_KEY_HEX = "{PRODUCTION_PUBLIC_KEY_HEX}"' in licensing
    assert DEV_PUBLIC_KEY_HEX not in licensing
    keys = (ROOT / "vendor" / "console" / "src" / "dukkan_vendor" / "keys.py").read_text(
        encoding="utf-8"
    )
    assert f'PUBLIC_KEY_HEX = "{PRODUCTION_PUBLIC_KEY_HEX}"' in keys
    assert DEV_PUBLIC_KEY_HEX not in keys
    build = (ROOT / "scripts" / "build-installer.sh").read_text(encoding="utf-8")
    assert f'DEV_PUBLIC_KEY_HEX="{DEV_PUBLIC_KEY_HEX}"' in build
    assert "REFUSING TO BUILD" in build


def test_license_single_doctype_is_read_only_and_manager_only() -> None:
    data = json.loads(DOCTYPE.read_text(encoding="utf-8"))
    assert data["name"] == "Dukkan License"
    assert data["issingle"] == 1
    assert data["module"] == "Dukkan Guard"

    fields = {field["fieldname"]: field for field in data["fields"]}
    for name in (
        "license_key",
        "installation_id",
        "subscription_until",
        "lifetime",
        "trial_started_on",
        "last_seen",
    ):
        assert name in fields, name
    assert fields["license_key"]["fieldtype"] == "Long Text"
    assert fields["license_key"].get("read_only") == 1

    roles = {permission["role"] for permission in data["permissions"]}
    assert roles == {"System Manager"}


def test_verification_module_uses_the_embedded_public_key_and_rules_engine() -> None:
    text = LICENSING.read_text(encoding="utf-8")
    match = re.search(r'PUBLIC_KEY_HEX = "([0-9a-f]+)"', text)
    assert match, "PUBLIC_KEY_HEX is missing"
    key = match.group(1)
    assert len(key) == 64 and int(key, 16) != 0
    assert "from rules_engine import licensing as rules" in text
    assert "-----BEGIN" not in text
    assert "PRIVATE KEY-----" not in text
    for function in (
        "def installation_id",
        "def activate(",
        "def get_status(",
        "def require_active(",
    ):
        assert function in text, function
    # The license page and ERPNext/Frappe calls must survive an expired license.
    assert '"/dukkan-license"' in text
    assert '"/api/method/frappe."' in text
    assert '"/login"' in text


def test_hooks_gate_requests_and_record_a_daily_heartbeat() -> None:
    text = HOOKS.read_text(encoding="utf-8")
    assert 'before_request = ["dukkan_guard.licensing.enforce_before_request"]' in text
    assert '"dukkan_guard.licensing.daily"' in text
    assert '"daily": [' in text
    assert '"/assets/dukkan_guard/js/license_banner.js"' in text


def test_license_api_is_whitelisted() -> None:
    text = API.read_text(encoding="utf-8")
    for name in ("get_license_status", "get_installation_id", "activate_license"):
        pattern = rf"@frappe\.whitelist\(\)\ndef {name}\("
        assert re.search(pattern, text), name


def test_activation_page_and_banner_exist() -> None:
    page = PAGE_HTML.read_text(encoding="utf-8")
    assert "dukkan_guard.api.activate_license" in page
    assert 'id="installation-id"' in page
    assert "{{ _(" in page
    assert PAGE_PY.is_file()

    banner = BANNER.read_text(encoding="utf-8")
    assert "dukkan_guard.api.get_license_status" in banner
    assert "show_banner" in banner


def test_vendor_cli_commands_and_private_key_guard() -> None:
    text = CLI.read_text(encoding="utf-8")
    for command in ("generate-keypair", "issue", "verify"):
        assert command in text, command
    assert "_ensure_outside_repo" in text
    assert "Refusing to write a private key inside the repository" in text
    # The CLI must never carry a key: the operator passes the path.
    assert "PRIVATE KEY-----" not in text


def test_arabic_strings_are_present_and_unique() -> None:
    config = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    translations = [
        record for record in config["records"] if record.get("doctype") == "Translation"
    ]
    sources = [record["match"]["source_text"] for record in translations]
    assert len(sources) == len(set(sources)), "duplicate Translation source_text"
    for source in LICENSE_STRINGS:
        assert source in sources, source


def test_private_key_is_git_ignored() -> None:
    text = GITIGNORE.read_text(encoding="utf-8")
    assert "license-private-key.pem" in text
