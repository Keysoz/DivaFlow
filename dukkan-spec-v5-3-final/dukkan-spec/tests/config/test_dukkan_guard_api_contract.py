"""Static contract for the dukkan_guard API (TASK-E-14a, PROD-19, PROD-23).

The module runs inside Frappe, which is not installed in this test environment,
so these checks read the source. They exist because an earlier rewrite of this
file silently dropped the discount approval and QR endpoints and added an
undeclared Pillow dependency; both would only surface in production.
"""

from __future__ import annotations

import ast
from pathlib import Path

API = Path(__file__).resolve().parents[2] / "apps" / "dukkan_guard" / "dukkan_guard" / "api.py"

WHITELISTED = {
    "approve_discount",
    "qr_svg",
    "verify_manager_pin",
    "set_manager_pin",
    "get_onboarding_status",
    "add_cashier",
    "get_company_profile",
    "update_company_profile",
    "get_setup_token",
    "verify_setup_token",
    "complete_setup",
    "get_setup_status",
    "retry_setup_configuration",
    "repair_layout",
}


def source() -> str:
    return API.read_text(encoding="utf-8")


def tree() -> ast.Module:
    return ast.parse(source())


def defined_functions() -> set[str]:
    return {node.name for node in tree().body if isinstance(node, ast.FunctionDef)}


def test_shipped_pin_endpoints_are_still_present() -> None:
    """E-14a: the discount approval and the QR renderer must not disappear."""
    functions = defined_functions()
    assert {"approve_discount", "qr_svg", "hash_pin", "_verify_pin"} <= functions


def test_wizard_endpoints_exist() -> None:
    assert defined_functions() >= WHITELISTED


def test_no_undeclared_image_library() -> None:
    """Logo validation uses magic bytes; PIL is not a dependency of dukkan_guard."""
    forbidden = ("from PIL", "import PIL", "Pillow")
    assert not [name for name in forbidden if name in source()]


def test_setup_flag_lives_on_system_settings() -> None:
    """`setup_complete` is a System Settings field; Site Settings has no such field."""
    text = source()
    assert 'get_single_value("System Settings", "setup_complete")' in text
    assert 'set_single_value("System Settings", "setup_complete", 1)' in text
    site_settings = "Site Settings"
    assert site_settings not in text


def test_complete_setup_marks_installed_application_before_commit() -> None:
    """DEC-168: Frappe v16 reads Installed Application.is_setup_complete."""
    text = source()
    body = text[text.index("def complete_setup(") :]
    body = body[: body.index("@frappe.whitelist", 10)]
    assert "mark_setup_complete()" in body
    assert body.index("mark_setup_complete()") < body.index("frappe.db.commit()")

    setup = (API.parent / "setup.py").read_text(encoding="utf-8")
    helper = setup[setup.index("def mark_setup_complete(") :]
    assert '"Installed Application"' in helper
    assert '"is_setup_complete"' in helper
    for app in ("frappe", "erpnext"):
        assert (
            f'"{app}"'
            in setup[setup.index("SETUP_COMPLETE_APPS") : setup.index("def mark_setup_complete(")]
        )


def test_setup_token_is_hashed_and_single_use() -> None:
    text = source()
    assert "_token_digest(token)" in text
    assert "hmac.compare_digest" in text
    assert "delete_value(SETUP_TOKEN_CACHE_KEY)" in text


def test_profile_writes_are_system_manager_only() -> None:
    text = source()
    assert 'SETUP_ROLES = frozenset({"System Manager"})' in text
    assert "_require_system_manager()" in text


def test_name_and_abbr_freeze_after_a_transaction() -> None:
    text = source()
    assert "The company name cannot change after the first transaction." in text
    assert "The company abbreviation cannot change after the first transaction." in text
    assert "def _has_transactions(" in text


def test_abbr_freeze_accounts_for_warehouses() -> None:
    """Warehouse names embed the abbreviation, so it locks once one exists."""
    text = source()
    assert "def _abbr_locked(" in text
    assert 'frappe.db.exists("Warehouse", {"company": company})' in text


def test_logo_is_validated_by_signature_not_extension() -> None:
    text = source()
    assert "LOGO_SIGNATURES" in text
    assert "MAX_LOGO_BYTES" in text


def test_complete_setup_verifies_token_before_writing() -> None:
    """Saving the Company clears the cache; verifying after the write fails every time."""
    text = source()
    body = text[text.index("def complete_setup(") :]
    assert body.index("verify_setup_token(token)") < body.index("_apply_company_profile(")


def test_audit_uses_valid_activity_log_options() -> None:
    """Activity Log.operation only allows Login/Logout/Impersonate, so it stays unset."""
    text = source()
    assert '"operation": "Dukkan Setup"' not in text
    assert '"status": "Success"' in text


def test_fresh_site_returns_an_empty_profile_not_an_error() -> None:
    """The wizard opens before a Company exists, so the read must not call _default_company."""
    text = source()
    assert "def _empty_profile()" in text
    body = text[text.index("def get_company_profile(") :]
    body = body[: body.index("@frappe.whitelist", 10)]
    assert "_empty_profile()" in body
    assert "_default_company()" not in body


def test_wizard_creates_the_company_on_a_fresh_site() -> None:
    """ERPNext derives accounts and warehouse names from the abbr at creation time."""
    text = source()
    assert "def _company_to_edit(" in text
    assert '"chart_of_accounts": "Standard"' in text
    assert "ensure_erpnext_fixtures()" in text
    assert "ensure_site_defaults()" in text


def test_company_is_created_in_english_while_the_ui_stays_arabic() -> None:
    """Fresh Windows install regression: ensure_site_defaults() sets the site
    language to Arabic before the Company exists, and ERPNext translates the
    Standard chart / default warehouse names through _() on insert, so the
    declarative config then fails (417) looking for English parents. The
    insert must run under print_language("en"); the site language itself
    must not be changed."""
    text = source()
    body = text[text.index("def _company_to_edit(") :]
    body = body[: body.index("def _apply_company_profile(")]
    assert "from frappe.translate import print_language" in body
    assert 'with print_language("en"):' in body
    assert body.index("ensure_site_defaults()") < body.index('with print_language("en"):')
    assert body.index('with print_language("en"):') < body.index("company.insert()")
    assert 'set_single_value("System Settings", "language"' not in body


def test_complete_setup_queues_configuration_after_the_commit() -> None:
    """The worker must not read a Company that is not committed yet."""
    text = source()
    body = text[text.index("def complete_setup(") :]
    body = body[: body.index("@frappe.whitelist", 10)]
    assert "frappe.enqueue(" in body
    assert body.index("frappe.db.commit()") < body.index("frappe.enqueue(")
    assert '_set_status("queued"' in body


def test_get_setup_status_re_queues_a_stuck_job() -> None:
    """DEC-164: a job that never reached a worker must heal on the poll."""
    text = source()
    body = text[text.index("def get_setup_status(") :]
    body = body[: body.index("@frappe.whitelist", 10)]
    assert "_require_system_manager()" in body
    assert "recover_stuck_configuration(state)" in body


def test_repair_layout_requires_a_system_manager() -> None:
    text = source()
    body = text[text.index("def repair_layout(") :]
    body = body[: body.index("@frappe.whitelist", 10)]
    assert "_require_system_manager()" in body
    assert "repair_desk_layout_if_configured()" in body


def test_manager_pin_setter_hashes_and_requires_system_manager() -> None:
    """The checklist PIN setter stores salt+PBKDF2 only, never the PIN itself."""
    text = source()
    body = text[text.index("def set_manager_pin(") - len("@frappe.whitelist()\n") :]
    body = body[: body.index("# --- Company profile")]
    assert "@frappe.whitelist()" in body
    assert "_require_system_manager()" in body
    assert "len(str(pin)) < 6" in body
    assert "secrets.token_hex(16)" in body
    assert "hash_pin(str(pin), salt_hex, PIN_ITERATIONS)" in body
    assert "manager_pin_hash" in body and "manager_pin_salt" in body
    assert 'return {"status": "ok"}' in body


def test_add_cashier_attaches_roles_and_pos_profile_row() -> None:
    """A cashier added after config must still land on Dukkan Counter: config only
    resolves children_from_roles at apply time, so the endpoint appends the
    POS Profile User row itself."""
    text = source()
    body = text[text.index("def add_cashier(") :]
    body = body[: body.index("# --- Offline licensing")]
    assert "_require_system_manager()" in body
    assert 'frappe.db.exists("POS Profile", COUNTER_POS_PROFILE)' in body
    assert body.index('frappe.db.exists("POS Profile", COUNTER_POS_PROFILE)') < body.index(
        'frappe.new_doc("User")'
    )
    roles = text[text.index("CASHIER_ROLES =") : text.index(")", text.index("CASHIER_ROLES ="))]
    assert "POSNext Cashier" in roles and "Nexus POS Manager" in roles
    assert "add_roles(*CASHIER_ROLES)" in body
    assert '"applicable_for_users"' in body
    assert "profile.append(" in body


def test_onboarding_status_reports_each_checklist_step() -> None:
    text = source()
    body = text[text.index("def get_onboarding_status(") :]
    body = body[: body.index("def add_cashier(")]
    assert "_require_system_manager()" in body
    for key in (
        '"manager_pin_set"',
        '"cashier_count"',
        '"has_items"',
        '"pos_ready"',
        '"license_active"',
    ):
        assert key in body


def test_bootstrap_login_token_is_hashed_single_use_and_not_whitelisted() -> None:
    """The installer mints the token via bench execute; only the www page burns it."""
    text = source()
    mint = text[text.index("def create_bootstrap_login_token(") :]
    mint = mint[: mint.index("def _consume_bootstrap_token(")]
    assert "@frappe.whitelist" not in mint
    assert "BOOTSTRAP_TOKEN_CACHE_KEY" in mint
    assert "_token_digest(token)" in mint
    consume = text[text.index("def _consume_bootstrap_token(") :]
    consume = consume[
        : consume.index("@frappe.whitelist()", consume.index("def get_onboarding_status"))
    ]
    assert "hmac.compare_digest" in consume
    assert "delete_value(BOOTSTRAP_TOKEN_CACHE_KEY)" in consume


def test_config_job_runs_the_shared_apply_script() -> None:
    """Rules and settings stay in infra/erpnext-config; the job only invokes it."""
    setup_module = API.parent / "setup.py"
    text = setup_module.read_text(encoding="utf-8")
    assert '"--apply"' in text
    assert '"--strict"' in text
    assert '"--company"' in text
    assert '"--abbr"' in text
    assert "ERPNEXT_API_KEY" in text
    assert "DUKKAN_APPLY_URL" in text


def test_config_scripts_run_only_after_a_commit() -> None:
    """DEC-167: the child uses its own DB connection.

    A Windows install failed with MariaDB 1205 because the worker held the
    Warehouse/Company rows and the ``company`` default uncommitted while
    ``apply.py`` posted to the REST API. ``_run_script`` is the single process
    boundary, so the commit must happen there, before ``subprocess.run``.
    """
    setup_module = API.parent / "setup.py"
    text = setup_module.read_text(encoding="utf-8")

    body = text[text.index("def _run_script(") :]
    body = body[: body.index("def _apply_env(")]
    assert body.index("frappe.db.commit()") < body.index("subprocess.run(")

    warehouse = text[text.index("def _ensure_sample_warehouse(") :]
    warehouse = warehouse[: warehouse.index("def _failure_tail(")]
    assert "frappe.db.commit()" in warehouse
    assert warehouse.index("frappe.db.set_value(") < warehouse.index("frappe.db.commit()")
