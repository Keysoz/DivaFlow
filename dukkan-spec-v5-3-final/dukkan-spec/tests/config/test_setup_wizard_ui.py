"""Static contract for the first-run setup wizard page (PROD-24).

`tests/config/test_i18n_coverage.py` scans Python and `dukkan_desk.js` only, so a
template could ship hard-coded English or Arabic without failing CI. These
checks close that gap: every `_()` string in the page must have an Arabic
translation, and no Arabic may appear as a literal outside `_()`.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
GUARD = ROOT / "apps" / "dukkan_guard" / "dukkan_guard"
PAGE = GUARD / "www" / "dukkan-setup.html"
CONTROLLER = GUARD / "www" / "dukkan_setup.py"
CONFIG = ROOT / "infra" / "erpnext-config" / "config.yaml"

DOUBLE = re.compile(r'_\("([^"]+)"\)')
SINGLE = re.compile(r"_\(\'([^\']+)\'\)")
ARABIC = re.compile(r"[\u0600-\u06FF]")


def page_text() -> str:
    return PAGE.read_text(encoding="utf-8")


def page_strings() -> set[str]:
    text = page_text()
    return set(DOUBLE.findall(text)) | set(SINGLE.findall(text))


def covered_strings() -> set[str]:
    config: dict[str, Any] = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    records = {
        record["match"]["source_text"]
        for record in config.get("records", [])
        if record.get("doctype") == "Translation"
        and record.get("match", {}).get("language") == "ar"
    }
    allowlist = {
        line.strip()
        for line in (ROOT / "tests" / "config" / "ar_po_allowlist.txt")
        .read_text(encoding="utf-8")
        .splitlines()
        if line.strip()
    }
    return records | allowlist


def test_wizard_page_exists() -> None:
    assert PAGE.is_file(), PAGE
    assert CONTROLLER.is_file(), CONTROLLER


def test_every_page_string_has_arabic() -> None:
    missing = sorted(page_strings() - covered_strings())
    assert not missing, f"missing Arabic for dukkan-setup.html: {missing}"


def test_no_hardcoded_arabic_outside_translation_call() -> None:
    stripped = DOUBLE.sub("", SINGLE.sub("", page_text()))
    assert not ARABIC.search(stripped), "Arabic literal outside _() in dukkan-setup.html"


def test_page_sends_the_keys_the_api_expects() -> None:
    """The wizard saves and completes in one call; `update_company_profile` reads `abbr`."""
    text = page_text()
    assert "profile_data" in text
    assert "token: TOKEN" in text
    assert "abbr:" in text
    assert "company_abbr" not in text
    assert "complete_setup" in text


def test_page_posts_with_csrf_token() -> None:
    assert "X-Frappe-CSRF-Token" in page_text()


def test_page_can_be_prefilled_and_respects_frozen_fields() -> None:
    text = page_text()
    assert "get_company_profile" in text
    assert "can_change_name" in text
    assert "can_change_abbr" in text


def test_page_polls_configuration_and_offers_retry() -> None:
    """Saving the company only queues the work; the page must follow it to the end."""
    text = page_text()
    assert "get_setup_status" in text
    assert "retry_setup_configuration" in text
    assert "setInterval(pollStatus" in text
    assert "Configuration is complete." in text
    assert "Retry configuration" in text


def test_page_resumes_progress_after_a_reload() -> None:
    text = page_text()
    controller = CONTROLLER.read_text(encoding="utf-8")
    assert "setup_pending_config" in controller
    assert "setup_pending_config" in text
    assert "startPolling();" in text


def test_controller_redirects_guests_to_login() -> None:
    text = CONTROLLER.read_text(encoding="utf-8")
    assert "/login?redirect-to=/dukkan-setup" in text
    assert "frappe.Redirect" in text


BOOTSTRAP_PAGE = GUARD / "www" / "dukkan-bootstrap.html"
BOOTSTRAP_CONTROLLER = GUARD / "www" / "dukkan_bootstrap.py"


def test_wizard_suggests_the_abbreviation_from_the_name() -> None:
    text = page_text()
    assert "suggestAbbr" in text
    assert "abbrTouched" in text
    assert 'addEventListener("input"' in text
    assert "Suggested from the company name." in text


def test_wizard_transliterates_arabic_names_for_the_abbreviation() -> None:
    """DEC-164: an Arabic company name used to suggest an empty abbreviation."""
    text = page_text()
    assert "ARABIC_LATIN" in text
    assert "function transliterate(" in text
    # Escaped code points keep the page free of Arabic literals (i18n lint).
    assert '"\\u0627": "A"' in text
    assert "/^[A-Z0-9]{1,8}$/" in text


def test_wizard_offers_layout_repair_and_names_the_failed_step() -> None:
    text = page_text()
    assert "repair_layout" in text
    assert "Repair layout" in text
    assert "function stepLabel(" in text
    assert 'config.status === "partial"' in text
    assert 'config.status === "stuck"' in text


def test_wizard_collapses_optional_details_and_prefills_egypt() -> None:
    text = page_text()
    assert '<details class="more" id="more-details">' in text
    assert "More details (optional)" in text
    # DEC-185: city and country are governed select lists, default Cairo/Egypt.
    assert 'id="city"' in text and "<select" in text
    assert 'id="country"' in text
    assert '{% if city == "Cairo" %} selected{% endif %}' in text
    assert '{% if country == "Egypt" %} selected{% endif %}' in text
    # Phone stays visible: it feeds the counter customer contact.
    assert text.index('id="phone"') < text.index('id="more-details"')


def test_wizard_shows_first_steps_checklist_after_configuration() -> None:
    text = page_text()
    for needle in (
        "First steps",
        "loadOnboarding",
        "get_onboarding_status",
        "set_manager_pin",
        "add_cashier",
        "manager-pin-confirm",
        "/app/dukkan-item-import",
        "/pos/",
        "/dukkan-license",
    ):
        assert needle in text, needle


def test_bootstrap_login_page_burns_token_and_redirects() -> None:
    assert BOOTSTRAP_PAGE.is_file(), BOOTSTRAP_PAGE
    assert BOOTSTRAP_CONTROLLER.is_file(), BOOTSTRAP_CONTROLLER
    controller = BOOTSTRAP_CONTROLLER.read_text(encoding="utf-8")
    assert "_consume_bootstrap_token" in controller
    assert 'login_as("Administrator")' in controller
    assert 'redirect_location = "/dukkan-setup"' in controller
    assert "context.no_cache = 1" in controller
    page = BOOTSTRAP_PAGE.read_text(encoding="utf-8")
    strings = set(DOUBLE.findall(page)) | set(SINGLE.findall(page))
    missing = sorted(strings - covered_strings())
    assert not missing, f"missing Arabic for dukkan-bootstrap.html: {missing}"


def test_controller_is_uncached_and_token_gated() -> None:
    text = CONTROLLER.read_text(encoding="utf-8")
    assert "context.no_cache = 1" in text
    assert "get_setup_token" in text
    assert "System Manager" in text
