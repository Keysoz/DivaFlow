#!/bin/bash
# Start Docker Engine and the Diva Store compose stack (DEC-161).
#
# Used by the Windows scheduled task and the installer actions so Diva Store
# works on Windows 10 22H2 (inbox WSL2 without systemd) as well as Windows 11
# and Store WSL. When systemd is PID 1 it starts docker.service; otherwise it
# launches containerd and dockerd in the background inside the distro.
#
# Usage:
#   /opt/diva/start.sh                # ensure Docker, then compose up -d
#   /opt/diva/start.sh --daemon-only  # ensure Docker only
#
# Idempotent and safe before the Windows installer has written /opt/diva/.env.

set -euo pipefail

DAEMON_ONLY=0
if [ "${1:-}" = "--daemon-only" ]; then
    DAEMON_ONLY=1
fi

mkdir -p /var/lock /var/log /run /var/run
if command -v flock >/dev/null 2>&1; then
    exec 9>/var/lock/diva-start.lock
    flock 9
fi

DOCKER=/usr/bin/docker
if [ ! -x "$DOCKER" ]; then
    DOCKER="$(command -v docker || true)"
fi
if [ -z "$DOCKER" ]; then
    echo "diva-store: docker CLI is not installed" >&2
    exit 1
fi

systemd_running() {
    [ -d /run/systemd/system ] && [ "$(cat /proc/1/comm 2>/dev/null || true)" = "systemd" ]
}

wait_for_docker() {
    local deadline=$((SECONDS + 180))
    until "$DOCKER" info >/dev/null 2>&1; do
        if [ "$SECONDS" -ge "$deadline" ]; then
            return 1
        fi
        sleep 2
    done
}

if ! "$DOCKER" info >/dev/null 2>&1; then
    if systemd_running; then
        systemctl start docker.service || true
        if ! wait_for_docker; then
            echo "diva-store: Docker Engine did not start via systemd; see journalctl -u docker" >&2
            exit 1
        fi
    else
        # Windows 10 inbox WSL2 has no systemd. Detach the daemons from this
        # session (stdin/stdout/stderr and the flock fd) so wsl.exe returns and
        # the daemons keep running while the distro is alive.
        if command -v containerd >/dev/null 2>&1 && ! pgrep -x containerd >/dev/null 2>&1; then
            nohup containerd </dev/null >>/var/log/diva-containerd.log 2>&1 9>&- &
            sleep 1
        fi
        if command -v dockerd >/dev/null 2>&1 && ! pgrep -x dockerd >/dev/null 2>&1; then
            nohup dockerd </dev/null >>/var/log/diva-dockerd.log 2>&1 9>&- &
        fi
        if ! wait_for_docker; then
            echo "diva-store: Docker Engine did not start; see /var/log/diva-dockerd.log" >&2
            exit 1
        fi
    fi
fi

if [ "$DAEMON_ONLY" = "1" ]; then
    exit 0
fi

cd /opt/diva

if [ ! -f .env ]; then
    echo "diva-store: /opt/diva/.env is missing; skipping compose start"
    exit 0
fi

if [ ! -f store.prod.yml ]; then
    echo "diva-store: /opt/diva/store.prod.yml is missing; skipping compose start" >&2
    exit 1
fi

"$DOCKER" compose --env-file .env -f store.prod.yml up -d
