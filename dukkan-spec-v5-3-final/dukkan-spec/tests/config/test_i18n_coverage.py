"""Arabic coverage for the Dukkan strings (DEC-102).

Every user-facing string in the two governed Dukkan layers must have an Arabic
translation: either a `Translation` record in `infra/erpnext-config/config.yaml`
or a line in `ar_po_allowlist.txt` for strings already translated by ERPNext's
bundled `ar.po`. CI fails on a missing key (AGENTS.md localization rule).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]


def _desk_strings() -> set[str]:
    """Every string shown by the Dukkan Desk layer, including the settings pages.

    DEC-139 added the Dukkan Overview renderer. It wraps Frappe's ``__`` in a
    tiny ``t`` helper for placeholders, so both call shapes count; otherwise a
    translated string could hide behind the wrapper and miss Arabic.
    """
    out: set[str] = set()
    for path in (ROOT / "apps" / "dukkan_desk" / "dukkan_desk").rglob("*.js"):
        if path.name.endswith(".min.js"):
            continue
        text = path.read_text(encoding="utf-8")
        out |= set(re.findall(r'__\(\s*"([^"]+)"', text))
        out |= set(re.findall(r"__\(\s*'([^']+)'", text))
        out |= set(re.findall(r'(?<![\w.$])t\(\s*"([^"]+)"', text))
        out |= set(re.findall(r"(?<![\w.$])t\(\s*'([^']+)'", text))
    return out


def _guard_strings() -> set[str]:
    out: set[str] = set()
    for path in (ROOT / "apps" / "dukkan_guard" / "dukkan_guard").rglob("*.py"):
        out |= set(re.findall(r'_\(\s*"([^"]+)"', path.read_text(encoding="utf-8")))
    return out


def _config_translations() -> set[str]:
    config: dict[str, Any] = yaml.safe_load(
        (ROOT / "infra" / "erpnext-config" / "config.yaml").read_text(encoding="utf-8")
    )
    return {
        record["match"]["source_text"]
        for record in config.get("records", [])
        if record.get("doctype") == "Translation"
        and record.get("match", {}).get("language") == "ar"
    }


def _allowlist() -> set[str]:
    path = Path(__file__).with_name("ar_po_allowlist.txt")
    return {line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()}


def test_desk_strings_have_arabic() -> None:
    covered = _config_translations() | _allowlist()
    missing = sorted(string for string in _desk_strings() if string not in covered)
    assert not missing, f"missing Arabic for dukkan_desk.js: {missing}"


def test_guard_strings_have_arabic() -> None:
    covered = _config_translations() | _allowlist()
    missing = sorted(string for string in _guard_strings() if string not in covered)
    assert not missing, f"missing Arabic for dukkan_guard: {missing}"


def test_a_translation_key_appears_once() -> None:
    """Two records for one source text apply twice; the last one silently wins."""
    config: dict[str, Any] = yaml.safe_load(
        (ROOT / "infra" / "erpnext-config" / "config.yaml").read_text(encoding="utf-8")
    )
    keys = [
        record["match"]["source_text"]
        for record in config.get("records", [])
        if record.get("doctype") == "Translation"
        and record.get("match", {}).get("language") == "ar"
    ]
    duplicates = sorted({key for key in keys if keys.count(key) > 1})
    assert not duplicates, f"duplicate Arabic translation keys: {duplicates}"


def test_trading_terms_are_corrected() -> None:
    """The ar.po mistranslations and the glossary terms we override (DEC-102)."""
    translations = _config_translations()
    # These were wrong or missing in ERPNext's ar.po.
    for source in (
        "Item",
        "Amount",
        "Due Date",
        "Draft",
        "Shift",
        "Nos",
        "Dozen",
        "Warehouse",
        "Item Group",
    ):
        assert source in translations, source
