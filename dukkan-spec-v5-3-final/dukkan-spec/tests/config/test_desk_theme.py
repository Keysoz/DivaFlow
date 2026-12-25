"""The Desk theme ships as CSS variables from dukkan_desk (DEC-131).

The theme amends DEC-93: instead of a third-party theme app or core edits,
`dukkan_desk` (the governed client-only app) loads one stylesheet through
`app_include_css`. It may only remap Frappe variables and style stable Desk
classes, must keep the bundled Cairo font, must work in RTL and LTR, and
must not hard-code colours outside the Dukkan Navy and Gold tokens.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CSS = ROOT / "apps" / "dukkan_desk" / "dukkan_desk" / "public" / "css" / "dukkan_desk.css"
HOOKS = ROOT / "apps" / "dukkan_desk" / "dukkan_desk" / "hooks.py"
DESK_JS = ROOT / "apps" / "dukkan_desk" / "dukkan_desk" / "public" / "js" / "dukkan_desk.js"
TOKENS = ROOT / "packages" / "ui" / "tokens.json"


def _css() -> str:
    return CSS.read_text(encoding="utf-8")


def test_theme_is_loaded_from_the_client_only_app() -> None:
    hooks = HOOKS.read_text(encoding="utf-8")
    # DEC-146: the CSS URL carries a content-hash ?v= so browsers can never
    # keep serving a stale stylesheet after a deploy.
    assert '_asset_url("/assets/dukkan_desk/css/dukkan_desk.css")' in hooks
    assert CSS.exists()


def test_theme_uses_the_bundled_cairo_font() -> None:
    css = _css()
    assert "@font-face" in css and '"Dukkan Cairo"' in css
    assert "/assets/custom_reports/fonts/cairo-arabic.woff2" in css
    assert "/assets/custom_reports/fonts/cairo-latin.woff2" in css
    assert "fonts.googleapis.com" not in css
    assert "--font-stack:" in css


def test_theme_tokens_match_packages_ui() -> None:
    """Every token colour in the stylesheet comes from tokens.json."""
    tokens = json.loads(TOKENS.read_text(encoding="utf-8"))
    allowed = {value.lower() for theme in ("light", "dark") for value in tokens[theme].values()}
    # Desk-only derivations documented in DEC-131 (input/control surface and
    # the readable dark-mode button navy).
    allowed |= {
        "#eef1f5",
        "#12233a",
        "#2c4a73",
        "#ffffff",
        "#fef3e2",
        "#f5d9ae",
        "#7a4a12",
        "#2a2118",
        "#5a4632",
    }
    css = _css()
    declared = set(re.findall(r"--dukkan-[a-z-]+:\s*(#[0-9a-fA-F]{3,8})", css))
    assert declared, "no --dukkan-* colour tokens declared"
    assert {value.lower() for value in declared} <= allowed
    for token, variable in (
        ("primary", "--dukkan-primary"),
        ("text", "--dukkan-text"),
        ("page", "--dukkan-page"),
        ("border", "--dukkan-border"),
        ("gold", "--dukkan-gold"),
    ):
        assert re.search(rf"{variable}:\s*{re.escape(tokens['light'][token])}", css, re.I), token


def test_theme_maps_frappe_variables_instead_of_forking_components() -> None:
    css = _css()
    for variable in (
        "--primary-color:",
        "--btn-primary:",
        "--text-color:",
        "--text-muted:",
        "--border-color:",
        "--bg-color:",
        "--control-bg:",
    ):
        assert variable in css, variable
    # Gold is decorative on light backgrounds: never a text colour there.
    light = css.split('[data-theme="dark"]')[0]
    assert not re.search(r"(^|\n)\s*color:\s*var\(--dukkan-gold\)", light)


def test_theme_is_direction_agnostic() -> None:
    css = _css()
    assert "border-inline-start" in css
    assert "border-inline-end: 1px solid var(--dukkan-border)" in css
    # Physical left/right layout properties would mirror wrongly in RTL.
    for prop in (
        "margin-left",
        "margin-right",
        "padding-left",
        "padding-right",
        "float:",
        "text-align: left",
        "text-align: right",
    ):
        assert prop not in css, prop
    assert "@media (max-width: 991px)" in css


def test_workspace_cards_hide_by_role() -> None:
    """DEC-131: the combined workspace shows role-appropriate cards."""
    source = DESK_JS.read_text(encoding="utf-8")
    assert "function hide_workspace_cards_by_role()" in source
    assert 'this.getAttribute("card_name")' in source
    for card in (
        "Sales",
        "Purchasing",
        "Inventory",
        "Accounts",
        "Reports",
        "Guard",
        "Configuration",
        "System",
    ):
        assert f"{card}:" in source or f'"{card}":' in source, card
    for role in ("POSNext Cashier", "Sales User", "Purchase User", "Accounts User", "Stock User"):
        assert role in source, role
    # Manager-only escape hatch and fail-open default stay explicit.
    assert 'roles.includes("System Manager")' in source
    assert "if (!allowed) return;" in source


def test_pos_next_theme_patch_is_tracked_and_small() -> None:
    """BRAND-04/DEC-134: POS theming is one tracked CSS-variable patch."""
    patch_dir = ROOT / "infra" / "posnext-patches" / "v2.0.0"
    patches = sorted(patch_dir.glob("*.patch"))
    theme = [p for p in patches if p.name.startswith("0020-")]
    assert len(theme) == 1, [p.name for p in patches]
    patch = theme[0].read_text(encoding="utf-8")
    # Exactly the two theme source files, no vendored binaries or built assets.
    files = re.findall(r"^diff --git a/(\S+)", patch, re.M)
    assert files == ["POS/src/index.css", "POS/tailwind.config.js"], files
    assert "a/POS/src/index.css" in patch
    assert '"#1F3A5F"' in patch or "#1F3A5F" in patch
    assert "/assets/custom_reports/fonts/cairo-arabic.woff2" in patch
    assert "--blue-600: var(--dukkan-primary)" in patch
    assert "--dukkan-primary: #1f3a5f" in patch
    assert "SaudiRiyalSymbol" in patch and '"Dukkan Cairo"' in patch
    assert "fonts.googleapis.com" not in patch
    readme = (ROOT / "infra" / "posnext-patches" / "README.md").read_text(encoding="utf-8")
    assert "BRAND-04" in readme and "0020" not in readme  # table row is keyed by subject
    assert "feat(theme): Dukkan navy + Cairo via CSS variables" in readme
