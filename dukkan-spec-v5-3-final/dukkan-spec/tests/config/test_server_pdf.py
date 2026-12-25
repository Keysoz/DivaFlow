"""Server-side PDF generation works offline in the store image (DEC-135).

Root cause chain: Frappe scrubs print HTML asset URLs to the configured
site URL (configurator writes `host_name`), and wkhtmltopdf/Chrome fetch
them over HTTP. Inside the app containers that name must resolve to the
frontend published on the host. The Dukkan formats additionally need the
Chromium generator: wkhtmltopdf's Qt WebKit breaks the modern flex
layouts and ignores the bundled woff2 Cairo fonts.
"""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
DOCKERFILE = ROOT / "infra" / "images" / "store" / "Dockerfile"
COMPOSE = ROOT / "infra" / "compose" / "store.prod.yml"
CONFIGURE = ROOT / "scripts" / "docker" / "configure.sh"
CONFIG_YAML = ROOT / "infra" / "erpnext-config" / "config.yaml"
APPLY_PY = ROOT / "infra" / "erpnext-config" / "apply.py"
INSTALL_PY = ROOT / "apps" / "custom_reports" / "custom_reports" / "install.py"


def test_image_bakes_chromium_and_its_libraries() -> None:
    dockerfile = DOCKERFILE.read_text(encoding="utf-8")
    assert "libatk-bridge2.0-0" in dockerfile
    assert "libatspi2.0-0" in dockerfile
    assert "find_or_download_chromium_executable" in dockerfile


def test_site_url_resolves_inside_app_containers() -> None:
    compose = COMPOSE.read_text(encoding="utf-8")
    assert '"dukkan.local:host-gateway"' in compose
    assert "SITE_HOST_NAME: ${SITE_HOST_NAME:-http://dukkan.local:8080}" in compose
    configure = CONFIGURE.read_text(encoding="utf-8")
    assert 'host_name "${SITE_HOST_NAME:-http://localhost:8080}"' in configure


def test_dukkan_print_formats_use_the_chrome_generator() -> None:
    config = yaml.safe_load(CONFIG_YAML.read_text(encoding="utf-8"))
    entries = config["print_formats"]
    assert entries, "no print formats configured"
    for entry in entries:
        assert entry.get("pdf_generator") == "chrome", entry["name"]
    apply_py = APPLY_PY.read_text(encoding="utf-8")
    assert '"pdf_generator"' in apply_py
    assert 'entry.get("pdf_generator", "chrome")' in apply_py
    install_py = INSTALL_PY.read_text(encoding="utf-8")
    assert '"pdf_generator": "chrome"' in install_py
