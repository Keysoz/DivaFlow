"""Desk Back/Forward navigation buttons (DEC-160).

Static contract: the client-only `dukkan_desk` app loads the script on every
Desk page, the buttons live in the standard page head and use Frappe's router
(popstate) through `window.history`, and the Arabic strings are configured.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
HOOKS = ROOT / "apps" / "dukkan_desk" / "dukkan_desk" / "hooks.py"
NAV_JS = ROOT / "apps" / "dukkan_desk" / "dukkan_desk" / "public" / "js" / "dukkan_nav.js"
CSS = ROOT / "apps" / "dukkan_desk" / "dukkan_desk" / "public" / "css" / "dukkan_desk.css"
CONFIG = ROOT / "infra" / "erpnext-config" / "config.yaml"


def _nav() -> str:
    return NAV_JS.read_text(encoding="utf-8")


def test_nav_script_is_loaded_with_cache_busting() -> None:
    hooks = HOOKS.read_text(encoding="utf-8")
    assert '_asset_url("/assets/dukkan_desk/js/dukkan_nav.js")' in hooks
    assert NAV_JS.is_file()


def test_buttons_sit_in_the_page_head_and_drive_history() -> None:
    source = _nav()
    assert '".page-head .title-area"' in source
    assert "dukkan-nav-back" in source and "dukkan-nav-forward" in source
    assert "window.history.back()" in source
    assert "window.history.forward()" in source
    # Frappe's router already listens to popstate; we only track state.
    assert 'addEventListener(\n\t\t"popstate"' in source or 'addEventListener("popstate"' in source
    assert 'frappe.router.on("change", sync_route)' in source
    # Re-inject when a view swaps the page head.
    assert "MutationObserver" in source
    assert '"page-change"' in source


def test_buttons_are_accessible_and_bilingual() -> None:
    source = _nav()
    assert '__("Previous page")' in source
    assert '__("Next page")' in source
    assert '__("Page navigation")' in source
    assert "aria-label" in source
    assert "button.disabled" in source
    # Disabled state follows the tracked index; replaceState preserves state.
    assert "current_index <= 0" in source
    assert "current_index >= max_index" in source
    assert "window.history.replaceState" in source

    config: dict[str, Any] = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    arabic = {
        record["match"]["source_text"]: record["set"]["translated_text"]
        for record in config.get("records", [])
        # DEC-183 delete:true records carry no "set" payload.
        if record.get("doctype") == "Translation"
        and "set" in record
        and record.get("match", {}).get("language") == "ar"
    }
    for source_text in ("Page navigation", "Previous page", "Next page"):
        assert source_text in arabic, source_text
        assert arabic[source_text]


def test_nav_buttons_use_logical_css_and_hide_when_printing() -> None:
    css = CSS.read_text(encoding="utf-8")
    start = css.index("/* DEC-160:")
    block = css[start : css.index("/* Smaller screens", start)]
    assert ".dukkan-nav {" in block
    assert "margin-inline-end" in block
    assert '[dir="rtl"] .dukkan-nav-back .icon' in block
    assert "transform: scaleX(-1)" in block
    assert "@media print" in block
    assert "display: none !important" in block
    # Theme contract already forbids physical direction properties; stay safe.
    for prop in ("margin-left", "margin-right", "padding-left", "padding-right"):
        assert prop not in block, prop
