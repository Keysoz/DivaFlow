"""Static contracts for the offline Windows installer (PROD-05, DEC-109).

The installer cannot be executed in CI (it needs Windows and WSL2), so these
checks lock the parts that broke during development: the image must contain the
config script, the one-shot jobs must be real scripts instead of folded YAML,
and the SFX must bundle every image the compose file references.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = ROOT / "infra" / "compose" / "store.prod.yml"
STORE_DOCKERFILE = ROOT / "infra" / "images" / "store" / "Dockerfile"
WSL_DOCKERFILE = ROOT / "infra" / "images" / "wsl" / "Dockerfile"
BUILD = ROOT / "scripts" / "build-installer.sh"
INSTALL_PS1 = ROOT / "scripts" / "install.ps1"
SETUP_CMD = ROOT / "scripts" / "setup.cmd"
SFX = ROOT / "infra" / "sfx" / "7zSD.sfx"
SFX_CONFIG = ROOT / "infra" / "sfx" / "config.txt"


def compose() -> dict:
    return yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))


def test_production_compose_targets_one_site() -> None:
    services = compose()["services"]
    assert "create-site" in services
    assert "configurator" in services
    frontend = services["frontend"]
    assert frontend["environment"]["FRAPPE_SITE_NAME_HEADER"] == "dukkan.local"


def test_one_shot_jobs_are_scripts_not_folded_yaml() -> None:
    """A folded scalar keeps newlines and broke `bench new-site` options."""
    services = compose()["services"]
    for name in ("configurator", "create-site"):
        command = services[name]["command"]
        script = (
            "/opt/dukkan/configure.sh" if name == "configurator" else "/opt/dukkan/create-site.sh"
        )
        assert command == [script], name


def test_store_image_contains_the_config_and_one_shot_scripts() -> None:
    text = STORE_DOCKERFILE.read_text(encoding="utf-8")
    assert "COPY --chown=frappe:frappe infra/erpnext-config infra/erpnext-config" in text
    assert "scripts/docker/configure.sh /opt/dukkan/configure.sh" in text
    assert "scripts/docker/create-site.sh /opt/dukkan/create-site.sh" in text


def test_apps_install_into_the_bench_virtualenv() -> None:
    """`pip` on PATH is the system interpreter; bench uses frappe-bench/env.

    Installing with the wrong pip makes `python -c "import dukkan_guard"` pass
    while `bench install-app dukkan_guard` fails with "No module named" because
    the venv has no editable path for the app.
    """
    text = STORE_DOCKERFILE.read_text(encoding="utf-8")
    assert "env/bin/python -m pip install" in text
    assert "\nRUN pip install" not in text


def test_store_image_builds_all_assets_and_keeps_them() -> None:
    """`src/socket.js` imports socketio_port; the entrypoint replaces sites/assets.

    Without seeding common_site_config.json the Vite build fails; without moving
    the build to frappe-bench/assets the runtime symlink hides it. The build must
    cover every app in sites/apps.txt, not only frappe/erpnext/pos_next: the
    per-app form leaves assets.json empty and emits no assets-rtl.json, so the
    login and desk pages request root-relative RTL bundles that 404.
    """
    text = STORE_DOCKERFILE.read_text(encoding="utf-8")
    assert '{"socketio_port": 9000}' in text
    assert "bench build --production --force" in text
    assert "rm -rf assets" in text
    assert "mv sites/assets assets" in text


def test_create_site_restores_apps_txt_before_installing_apps() -> None:
    """`bench new-site` rewrites apps.txt; bench resolves imports from it."""
    text = (ROOT / "scripts" / "docker" / "create-site.sh").read_text(encoding="utf-8")
    new_site = text.index("bench new-site")
    rewrite = text.index("write_apps_txt > sites/apps.txt")
    install = text.index('install-app "$app"')
    assert new_site < rewrite < install
    assert 'echo "frappe"' in text
    assert "hooks.py" in text
    # `set -e` would abort when the last directory is not a bench app (the
    # rules-engine library), so the helper must end successfully.
    start = text.index("write_apps_txt() {")
    helper = text[start : text.index("\n}\n", start)]
    assert "if [" in helper
    assert "return 0" in helper
    assert "&& echo" not in helper


def test_create_site_is_resumable() -> None:
    text = (ROOT / "scripts" / "docker" / "create-site.sh").read_text(encoding="utf-8")
    assert 'if [ ! -d "sites/$SITE" ]' in text
    assert "list-apps | grep -qx" in text
    assert "ensure_api_credentials" in text
    assert "prepare_first_run" in text


def test_create_site_migrates_so_new_doctypes_exist() -> None:
    """`install-app` does not sync doctypes; `migrate` creates Dukkan License (LIC-01)."""
    text = (ROOT / "scripts" / "docker" / "create-site.sh").read_text(encoding="utf-8")
    install = text.index('install-app "$app"')
    migrate = text.index('bench --site "$SITE" migrate')
    credentials = text.index("ensure_api_credentials")
    assert install < migrate < credentials


def test_wsl_rootfs_runs_docker_engine_with_systemd() -> None:
    text = WSL_DOCKERFILE.read_text(encoding="utf-8")
    assert "docker-ce" in text
    assert "docker-compose-plugin" in text
    assert "systemd=true" in text
    assert "dukkan.service" in text


def test_prod_env_example_is_tracked_and_referenced() -> None:
    """The rootfs Dockerfile and installer both bake `env.prod.example`; it must exist."""
    path = ROOT / "infra" / "compose" / ".env.prod.example"
    assert path.is_file(), "infra/compose/.env.prod.example is missing"
    text = path.read_text(encoding="utf-8")
    for key in (
        "DB_ROOT_PASSWORD",
        "REDIS_CACHE_PASSWORD",
        "REDIS_QUEUE_PASSWORD",
        "ADMIN_PASSWORD",
    ):
        assert f"{key}=" in text, key
    # No real secrets in the tracked example.
    assert "replace-with" in text
    dockerfile = WSL_DOCKERFILE.read_text(encoding="utf-8")
    assert "infra/compose/.env.prod.example" in dockerfile
    build = BUILD.read_text(encoding="utf-8")
    assert "infra/compose/.env.prod.example" in build
    gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert "!.env.prod.example" in gitignore


def test_installer_repairs_the_desk_layout_on_an_existing_site() -> None:
    """Upgrades keep setup_complete=1, so the wizard never re-applies the desk."""
    text = INSTALL_PS1.read_text(encoding="utf-8")
    assert "function Repair-DeskLayout" in text
    assert "repair_desk_layout_if_configured" in text
    body = text[text.index("function Install-Dukkan {") : text.index("function Start-Dukkan {")]
    assert body.index("Wait-ForSite") < body.index("Repair-DeskLayout")
    assert body.index("Repair-DeskLayout") < body.index("Show-Credentials")


def test_build_version_never_contains_a_path_separator() -> None:
    """A namespaced tag (``backup/…``) would make the .exe name a directory."""
    text = BUILD.read_text(encoding="utf-8")
    assert 'VERSION="${VERSION//\\//-}"' in text


def test_sfx_payload_contains_every_compose_image() -> None:
    text = BUILD.read_text(encoding="utf-8")
    assert "dukkan:latest" in text
    assert "mariadb:11.8" in text
    assert "redis:6.2-alpine" in text
    assert 'cat "$SFX"' in text
    assert "Dukkan-Setup-$VERSION.exe" in text
    assert SFX.is_file()


def test_windows_installer_is_resumable_and_offline() -> None:
    text = INSTALL_PS1.read_text(encoding="utf-8")
    assert '"--import"' in text and "wsl.exe" in text
    assert "docker load -i" in text
    assert "docker compose --env-file .env -f store.prod.yml up -d" in text
    assert "if (Test-Path $script:EnvFile)" in text
    assert "ADMIN_PASSWORD.txt" in text
    assert "https://" not in text.replace("https://localhost", "")
    # wsl --import needs its target directory, and the systemd unit documents
    # /opt/dukkan/README.txt.
    assert '(Join-Path $InstallDir "wsl")' in text
    assert "/opt/dukkan/README.txt" in text
    # The generated secrets must not be readable by other local accounts.
    assert "icacls.exe" in text
    assert "S-1-5-32-544" in text
    assert "S-1-5-18" in text


def test_windows_startup_is_a_restarting_scheduled_task() -> None:
    text = INSTALL_PS1.read_text(encoding="utf-8")
    assert "New-ScheduledTaskTrigger -AtLogOn" in text
    assert "New-ScheduledTaskSettingsSet" in text
    assert "-RestartCount 999" in text
    assert "-RestartInterval (New-TimeSpan -Minutes 1)" in text
    assert "Register-ScheduledTask -TaskName $taskName" in text
    assert 'Unregister-ScheduledTask -TaskName "Dukkan"' in text
    # Re-assert the in-distro unit after an import.
    assert "systemctl enable dukkan.service" in text
    # The old Startup shortcut must not come back.
    assert "New-Object -ComObject WScript.Shell" not in text


def test_setup_cmd_runs_the_powershell_installer() -> None:
    text = SETUP_CMD.read_text(encoding="utf-8")
    assert "install.ps1" in text
    assert "ExecutionPolicy Bypass" in text
    # WSL2 needs Administrator; the elevated copy must finish before the SFX
    # deletes the temporary payload directory, and its exit code must reach the
    # parent so a failed install is not reported as success.
    assert "net session" in text
    assert "-Verb RunAs -PassThru -Wait" in text
    assert "exit $p.ExitCode" in text
    # %~dp0 ends with a backslash. Passing it as "...\%~dp0" makes cmd.exe turn
    # the closing \" into an escaped quote, so the script receives a value with
    # a literal quote and GetFullPath throws "Illegal characters in path".
    assert '-PayloadDir "%~dp0"' not in text
    assert '-PayloadDir "%~dp0."' in text


def test_installer_normalizes_the_payload_directory() -> None:
    text = INSTALL_PS1.read_text(encoding="utf-8")
    # Defence in depth for the same bug: strip stray quotes and whitespace, and
    # fall back to the script's own folder if the value is empty.
    assert '$PayloadDir = "$PayloadDir".Trim().Trim(\'"\').Trim()' in text
    assert "if (-not $PayloadDir) {" in text
    assert "$PayloadDir = $PSScriptRoot" in text


def test_copy_payload_covers_every_checksummed_file() -> None:
    """Verify-Payload rejects a checksummed file that Copy-Payload skipped.

    The first Windows run failed here: SHA256SUMS lists install.ps1 and
    setup.cmd, but the copy list omitted them.
    """
    build = BUILD.read_text(encoding="utf-8")
    match = re.search(r"sha256sum\s+([\s\S]*?)>\s*SHA256SUMS", build)
    assert match, "sha256sum block not found in build-installer.sh"
    names = [token for token in match.group(1).replace("\\", " ").split() if "." in token]
    assert names, "no files parsed from the sha256sum block"

    copy_line = next(
        (
            line
            for line in INSTALL_PS1.read_text(encoding="utf-8").splitlines()
            if "$files = @(" in line
        ),
        None,
    )
    assert copy_line, "$files list not found in install.ps1"
    for name in names:
        assert f'"{name}"' in copy_line, f"{name} is checksummed but never copied"


def test_windows_scripts_and_sfx_config_use_crlf() -> None:
    """cmd.exe and the 7-Zip SFX stub expect CRLF; LF can break `if (` blocks."""
    for path in (SETUP_CMD, SFX_CONFIG):
        raw = path.read_bytes()
        assert b"\r\n" in raw, path
        assert b"\n" not in raw.replace(b"\r\n", b""), path
    assert 'RunProgram="setup.cmd"' in SFX_CONFIG.read_text(encoding="utf-8")


def test_installer_readme_explains_trial_and_activation() -> None:
    """The customer must know how to activate offline before the trial ends."""
    text = (ROOT / "scripts" / "README-installer.txt").read_text(encoding="utf-8")
    assert "30-day trial" in text
    assert "14-day grace" in text
    assert "/dukkan-license" in text
    assert "installation ID" in text
    assert "No internet" in text or "needs no internet" in text


START_SH = ROOT / "scripts" / "wsl" / "start.sh"
README = ROOT / "scripts" / "README-installer.txt"


def test_host_preflight_supports_windows_10_22h2_and_11() -> None:
    text = INSTALL_PS1.read_text(encoding="utf-8")
    assert "function Assert-HostRequirements" in text
    assert "Is64BitOperatingSystem" in text
    assert "19041" in text and "19045" in text and "22000" in text
    assert "VirtualizationFirmwareEnabled" in text
    assert "BIOS/UEFI" in text
    assert "requires Windows 11" not in text
    install_body = text[
        text.index("function Install-Dukkan {") : text.index("function Start-Dukkan {")
    ]
    assert install_body.index("Assert-HostRequirements") < install_body.index("Import-Distro")


def test_installer_checks_wsl2_and_explains_windows_10_one_time_setup() -> None:
    text = INSTALL_PS1.read_text(encoding="utf-8")
    assert "function Test-Wsl2Ready" in text
    assert '@("--version")' in text
    assert '@("--status")' in text
    assert "System32\\lxss\\tools\\kernel" in text
    assert "wsl --update" in text
    assert "Microsoft Store" in text
    assert "Only this one-time step needs internet" in text
    ensure = text[text.index("function Ensure-Wsl {") : text.index("function Import-Distro {")]
    assert "Build -ge 22000" in ensure
    assert "wsl --install --no-distribution" in ensure
    assert "--set-default-version" in ensure
    imp = text[text.index("function Import-Distro {") : text.index("function Start-Distro {")]
    assert '"--import", $script:Distro, $target, $rootfs, "--version", "2"' in imp
    assert '"--import", $script:Distro, $target, $rootfs)' in imp
    assert "kernel is not installed" in imp
    assert "hardware virtualization is unavailable" in imp


def test_rootfs_and_payload_include_systemd_free_start_script() -> None:
    dockerfile = WSL_DOCKERFILE.read_text(encoding="utf-8")
    assert "scripts/wsl/start.sh /opt/dukkan/start.sh" in dockerfile
    start = START_SH.read_text(encoding="utf-8")
    assert start.startswith("#!/bin/bash")
    assert "--daemon-only" in start
    assert "/run/systemd/system" in start
    assert "systemctl start docker.service" in start
    assert "nohup dockerd" in start
    assert "nohup containerd" in start
    assert "compose --env-file .env -f store.prod.yml up -d" in start
    assert "if [ ! -f .env ]" in start
    assert "flock" in start
    assert "9>&-" in start
    assert "\r" not in start

    build = BUILD.read_text(encoding="utf-8")
    assert 'cp "$ROOT/scripts/wsl/start.sh" "$PAYLOAD/start.sh"' in build
    assert "start.sh" in build[build.index("sha256sum install.ps1") : build.index("> SHA256SUMS")]


def test_scheduled_task_starts_without_systemd_and_actions_ensure_docker() -> None:
    text = INSTALL_PS1.read_text(encoding="utf-8")
    assert '-Argument "-d $script:Distro -u root -- /opt/dukkan/start.sh"' in text
    assert 'Invoke-Wsl "test -d /run/systemd/system" -Quiet' in text
    assert "cp '$wslStart' /opt/dukkan/start.sh" in text
    assert "function Ensure-DistroDocker" in text
    start = text[text.index("function Start-Dukkan {") : text.index("function Uninstall-Dukkan {")]
    for fn in (
        "function Start-Dukkan {",
        "function Stop-Dukkan {",
        "function Backup-Dukkan {",
        "function Restore-Dukkan {",
    ):
        seg_start = start.index(fn)
        nxt = start.find("\nfunction ", seg_start + 1)
        seg = start[seg_start : nxt if nxt != -1 else None]
        assert "start.sh" in seg or "Ensure-DistroDocker" in seg, fn
    status = text[text.index("function Show-Status {") :]
    assert "/opt/dukkan/start.sh --daemon-only" in status
    stack = text[text.index("function Start-Stack {") : text.index("function Wait-ForSite {")]
    assert 'Invoke-WslChecked "/opt/dukkan/start.sh"' in stack


def test_build_self_check_catches_missing_payload_files() -> None:
    build = BUILD.read_text(encoding="utf-8")
    assert "EXPECTED_PAYLOAD=(" in build
    assert '[[ ! -s "$PAYLOAD/$name" ]]' in build
    assert 'tar -tf "$PAYLOAD/rootfs.tar" opt/dukkan/start.sh' in build
    assert "sha256sum -c SHA256SUMS >/dev/null" in build
    block = build[build.index("EXPECTED_PAYLOAD=(") : build.index('echo "==> Checking the payload')]
    for name in ("rootfs.tar", "images.tar", "install.ps1", "start.sh", "store.prod.yml"):
        assert name in block, name


def test_installer_opens_bootstrap_login_and_creates_desktop_shortcuts() -> None:
    """First-run friction: the wizard opens signed-in via a one-time token
    minted in the backend container, and the counter is one Desktop click."""
    text = INSTALL_PS1.read_text(encoding="utf-8")
    assert "dukkan_guard.api.create_bootstrap_login_token" in text
    assert "/dukkan-bootstrap?token=" in text
    assert "login?redirect-to=/dukkan-setup" in text  # fallback kept
    shortcuts = text[text.index("function Create-DesktopShortcuts {") :]
    shortcuts = shortcuts[: shortcuts.index("function Open-Browser {")]
    assert "Dukkan POS.url" in shortcuts and "/pos/" in shortcuts
    assert "Dukkan.url" in shortcuts
    assert "[InternetShortcut]" in shortcuts
    # DEC-164: synchronous, HTTP-timeout-free repair the owner can run alone.
    assert "Dukkan Repair.cmd" in shortcuts
    assert "dukkan_guard.setup.repair" in shortcuts
    install = text[text.index("function Install-Dukkan {") :]
    install = install[: install.index("function Start-Dukkan {")]
    assert install.index("Create-DesktopShortcuts") < install.index("Open-Browser")
    readme = README.read_text(encoding="utf-8")
    assert "Dukkan POS" in readme and "Download template" in readme


def test_installer_readme_covers_windows_10_eol_and_preprovisioning() -> None:
    readme = README.read_text(encoding="utf-8")
    assert "Windows 10 22H2" in readme
    assert "build 19045" in readme
    assert "end of support" in readme
    assert "wsl --update" in readme
    assert "Microsoft Store" in readme
    assert "/opt/dukkan/start.sh" in readme
    assert "/var/log/dukkan-dockerd.log" in readme
    assert "systemd" in readme
