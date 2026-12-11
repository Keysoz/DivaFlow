"""Static contract for the first-run provisioning module (PROD-25).

`diva_guard.setup` runs inside Frappe, which is not installed in the test
environment. These checks lock the two bugs found on a real fresh site: a bare
`bench new-site` has no ERPNext setup fixtures (so the first Company fails on
the missing `Transit` warehouse type) and no `System Settings.language` (so
address rendering raises `UnboundLocalError`).
"""

from __future__ import annotations

import ast
from pathlib import Path

SETUP = Path(__file__).resolve().parents[2] / "apps" / "diva_guard" / "diva_guard" / "setup.py"


def source() -> str:
    return SETUP.read_text(encoding="utf-8")


def defined_functions() -> set[str]:
    tree = ast.parse(source())
    return {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}


def test_first_run_functions_exist() -> None:
    assert {
        "prepare_first_run",
        "ensure_site_defaults",
        "ensure_erpnext_fixtures",
        "seed_translations",
        "ensure_api_credentials",
        "apply_configuration",
        "get_config_status",
    } <= defined_functions()


def test_prepare_first_run_sets_defaults_and_fixtures() -> None:
    text = source()
    body = text[text.index("def prepare_first_run(") :]
    body = body[: body.index("def ", body.index("return {"))]
    assert "ensure_site_defaults()" in body
    assert "ensure_erpnext_fixtures()" in body
    assert "seed_translations()" in body


def test_language_default_prevents_the_unbound_locale_error() -> None:
    text = source()
    body = text[text.index("def ensure_site_defaults(") :]
    body = body[: body.index("def ", 10)]
    assert '"System Settings", "language", "ar"' in body
    assert '"System Settings", "country", "Egypt"' in body
    assert '"default_currency", "EGP"' in body


def test_arabic_is_the_site_default_language() -> None:
    """docs/19: Arabic is primary; staff start RTL and may switch to English."""
    text = source()
    body = text[text.index("def ensure_site_defaults(") :]
    body = body[: body.index("def ", 10)]
    assert '"language", "ar"' in body
    assert '"language", "en"' not in body


def test_erpnext_fixtures_are_installed_when_transit_is_missing() -> None:
    text = source()
    body = text[text.index("def ensure_erpnext_fixtures(") :]
    body = body[: body.index("def ", 10)]
    assert 'frappe.db.exists("Warehouse Type", "Transit")' in body
    assert 'install_fixtures.install(country="Egypt")' in body


def test_configuration_uses_stored_api_credentials_not_the_admin_password() -> None:
    text = source()
    helper = text[text.index("def _apply_env(") : text.index("def apply_configuration(")]
    assert 'frappe.conf.get("diva_api_key")' in helper
    assert 'frappe.conf.get("diva_api_secret")' in helper
    assert "ERPNEXT_PASSWORD" not in text
    body = text[text.index("def apply_configuration(") :]
    assert "Administrator" not in body


def test_configuration_status_is_visible_to_the_wizard() -> None:
    text = source()
    assert "def get_config_status()" in text
    for state in ('"pending"', '"running"', '"ok"', '"failed"'):
        assert state in text


def test_desk_repair_skips_an_unconfigured_site_and_is_idempotent() -> None:
    """The installer runs it on every install; only upgrades need the work."""
    text = source()
    assert "def repair_desk_layout_if_configured()" in text
    body = text[text.index("def repair_desk_layout_if_configured(") :]
    assert 'get_single_value("System Settings", "setup_complete")' in body
    assert '"skipped"' in body
    assert "ensure_api_credentials()" in body
    assert "_run_script(\n\t\tdesk_apply_path" in body
    assert '"--config", str(desk_config_path), "--apply"' in body


def test_pages_use_a_cross_platform_font_stack() -> None:
    """Segoe UI on Windows, Noto/DejaVu on Linux; a generic first would win."""
    pages = SETUP.parent / "www"
    for name in ("diva-setup.html", "diva-license.html"):
        html = (pages / name).read_text(encoding="utf-8")
        assert '"Segoe UI"' in html, name
        assert '"Noto Sans Arabic"' in html, name
        assert '"DejaVu Sans"' in html, name
        assert '"sans-serif",' not in html, name


def test_configuration_applies_the_desk_layout_after_the_config() -> None:
    text = source()
    assert (
        'DEFAULT_DESK_CONFIG = "/home/frappe/frappe-bench/infra/erpnext-config/desk.yaml"' in text
    )
    assert (
        'DEFAULT_DESK_APPLY = "/home/frappe/frappe-bench/infra/erpnext-config/apply_desk.py"'
        in text
    )

    body = text[text.index("def apply_configuration(") :]
    assert "_desk_config_path()" in body
    assert "_desk_apply_path()" in body

    # The desk layout must run after the config: on a fresh install the Diva
    # Store / Diva Guard workspaces only exist once apply_desk.py has run.
    config_run = body.index("_run_script(\n\t\tapply_path")
    desk_run = body.index("_run_script(\n\t\tdesk_apply_path")
    assert config_run < desk_run
    assert '"--config", str(desk_config_path), "--apply"' in body
