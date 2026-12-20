"""E-15 saved-filter report shortcuts (DEC-150).

The Dukkan Reports workspace carries the standard reports; these pins
guard the saved-filter URL presets (warehouse filter verified against
the report JS fieldnames) and their Arabic labels.
"""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
DESK_YAML = ROOT / "infra" / "erpnext-config" / "desk.yaml"
CONFIG = ROOT / "infra" / "erpnext-config" / "config.yaml"


def _reports_workspace() -> dict:
    data = yaml.safe_load(DESK_YAML.read_text(encoding="utf-8"))
    for workspace in data["workspaces"]:
        if workspace.get("name") == "Dukkan Reports":
            return workspace
    raise AssertionError("Dukkan Reports workspace missing")


def test_saved_filter_shortcuts_preset_the_warehouse() -> None:
    workspace = _reports_workspace()
    shortcuts = {s["label"]: s for s in workspace["shortcuts"]}
    stock = shortcuts["Stock Balance — Stores"]
    assert stock["type"] == "URL"
    encoded = "%D8%A7%D9%84%D9%85%D8%AE%D8%B2%D9%86%20-%20DSC"
    assert stock["url"] == f"/desk/query-report/Stock%20Balance?warehouse={encoded}"
    low = shortcuts["Low Stock — Stores"]
    assert low["url"] == f"/desk/query-report/Dukkan%20Low%20Stock?warehouse={encoded}"
    content_names = {
        block.get("shortcut_name")
        for block in workspace["content"]
        if block.get("type") == "shortcut"
    }
    assert {"Stock Balance — Stores", "Low Stock — Stores"} <= content_names


def test_saved_filter_labels_have_arabic() -> None:
    config = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    translated = {
        record["match"]["source_text"]
        for record in config["records"]
        if record.get("doctype") == "Translation"
    }
    assert "Stock Balance — Stores" in translated
    assert "Low Stock — Stores" in translated
