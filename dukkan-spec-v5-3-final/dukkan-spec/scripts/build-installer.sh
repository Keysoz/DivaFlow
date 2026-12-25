#!/usr/bin/env bash
# Build the single-file Dukkan installer (PROD-05, DEC-109, DEC-161).
#
# Produces:
#   dist/installer/Dukkan-Setup-<version>.exe
#   dist/installer/Dukkan-Setup-<version>.exe.sha256
#
# The .exe is a 7-Zip self-extractor containing the Windows scripts, the
# Debian+Docker WSL2 rootfs and every container image. It needs no network.
#
# Usage:
#   bash scripts/build-installer.sh              # reuse existing images
#   bash scripts/build-installer.sh --rebuild    # rebuild both images first
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DIST="$ROOT/dist/installer"
PAYLOAD="$DIST/payload"
# Set DUKKAN_VERSION to name a release explicitly (for example 0.1.0); otherwise
# use the nearest tag plus the commit, so an installer is always traceable.
VERSION="${DUKKAN_VERSION:-$(git -C "$ROOT" describe --tags --always --dirty 2>/dev/null || echo 0.0.0)}"
# Release tags are sometimes namespaced (for example backup/…), and a slash
# would turn the artifact name into a path, so flatten the version string.
VERSION="${VERSION//\//-}"
REBUILD=0
[[ "${1:-}" == "--rebuild" ]] && REBUILD=1

for tool in docker 7z sha256sum; do
    command -v "$tool" >/dev/null || { echo "Missing tool: $tool" >&2; exit 1; }
done

# DEC-116 release gate: the development trust anchor must never ship. The dev
# pair is self-consistent only for the dukkan.local dev site; a customer build
# must carry the production public key (or a deliberate rotation with the real
# vendor key). The store image ships the key embedded in dukkan_guard; its
# agreement with the seller-side constant is enforced by a dedicated contract
# test, so this gate reads only the customer-owned file.
DEV_PUBLIC_KEY_HEX="a78557092d438f094a1dde6885dc36780eef78300b4a4ac4b7a38ae13bbfd787"
GUARD_KEY="$(sed -n 's/^PUBLIC_KEY_HEX = "\([0-9a-f]*\)"/\1/p' \
    "$ROOT/apps/dukkan_guard/dukkan_guard/licensing.py")"
[[ -n "$GUARD_KEY" ]] || {
    echo "Cannot read PUBLIC_KEY_HEX from apps/dukkan_guard/dukkan_guard/licensing.py." >&2
    exit 1
}
[[ "${#GUARD_KEY}" -eq 64 ]] || {
    echo "PUBLIC_KEY_HEX is not a 64-hex-char Ed25519 public key." >&2
    exit 1
}
[[ "$GUARD_KEY" != "$DEV_PUBLIC_KEY_HEX" ]] || {
    echo "REFUSING TO BUILD: the embedded public key is the DEC-116 development pair." >&2
    echo "Restore the production pair (or rotate deliberately with the real vendor key) in" >&2
    echo "apps/dukkan_guard/dukkan_guard/licensing.py, then rebuild dukkan:latest and" >&2
    echo "reissue customer keys if the rotation is kept." >&2
    exit 1
}

SFX="$ROOT/infra/sfx/7zSD.sfx"
[[ -f "$SFX" ]] || { echo "Missing SFX module: $SFX" >&2; exit 1; }

echo "==> Dukkan installer $VERSION"

if [[ "$REBUILD" == "1" ]] || ! docker image inspect dukkan:latest >/dev/null 2>&1; then
    echo "==> Building dukkan:latest"
    docker build -f "$ROOT/infra/images/store/Dockerfile" -t dukkan:latest "$ROOT"
fi

if [[ "$REBUILD" == "1" ]] || ! docker image inspect dukkan-wsl-rootfs:latest >/dev/null 2>&1; then
    echo "==> Building dukkan-wsl-rootfs:latest"
    docker build -f "$ROOT/infra/images/wsl/Dockerfile" -t dukkan-wsl-rootfs:latest "$ROOT"
fi

for image in mariadb:11.8 redis:6.2-alpine; do
    docker image inspect "$image" >/dev/null 2>&1 || {
        echo "Missing base image $image. Pull it before building the installer." >&2
        exit 1
    }
done

rm -rf "$DIST"
mkdir -p "$PAYLOAD"

echo "==> Exporting the WSL2 rootfs"
docker rm -f dukkan-rootfs-export >/dev/null 2>&1 || true
docker create --name dukkan-rootfs-export dukkan-wsl-rootfs:latest /bin/true >/dev/null
docker export dukkan-rootfs-export -o "$PAYLOAD/rootfs.tar"
docker rm dukkan-rootfs-export >/dev/null

echo "==> Saving container images"
docker save -o "$PAYLOAD/images.tar" \
    dukkan:latest \
    mariadb:11.8 \
    redis:6.2-alpine

echo "==> Assembling the payload"
printf '%s\n' "$VERSION" > "$PAYLOAD/VERSION"
cp "$ROOT/scripts/install.ps1" "$PAYLOAD/install.ps1"
cp "$ROOT/scripts/setup.cmd" "$PAYLOAD/setup.cmd"
cp "$ROOT/scripts/README-installer.txt" "$PAYLOAD/README.txt"
cp "$ROOT/infra/compose/store.prod.yml" "$PAYLOAD/store.prod.yml"
cp "$ROOT/infra/compose/.env.prod.example" "$PAYLOAD/env.prod.example"
# One-shot asset build: the bundled image can carry an empty assets.json, which
# makes Frappe emit root-relative bundle URLs that 404. The installer builds the
# assets once and commits them into the image.
cp "$ROOT/scripts/build-assets.sh" "$PAYLOAD/build-assets.sh"
# The setup wizard template is patched at install time so an open page requests
# a fresh setup token instead of failing after the one-hour token TTL.
cp "$ROOT/apps/dukkan_guard/dukkan_guard/www/dukkan-setup.html" "$PAYLOAD/dukkan-setup.html"
# Debian/Windows 10 systemd-free start path, copied into an existing distro on
# upgrade because WSL import does not replace an already-imported distro.
cp "$ROOT/scripts/wsl/start.sh" "$PAYLOAD/start.sh"
# TASK-E-17: encrypted-backup scripts are copied into an existing distro on
# upgrade (no re-import), and the standalone age binary extracted from the
# rootfs image lets older distros encrypt without apt access.
cp "$ROOT/scripts/wsl/backup-lib.sh" "$PAYLOAD/backup-lib.sh"
cp "$ROOT/scripts/wsl/backup.sh" "$PAYLOAD/backup.sh"
cp "$ROOT/scripts/wsl/backup-job.sh" "$PAYLOAD/backup-job.sh"
cp "$ROOT/scripts/wsl/restore-test.sh" "$PAYLOAD/restore-test.sh"
cp "$ROOT/scripts/backup-sync.ps1" "$PAYLOAD/backup-sync.ps1"
cp "$ROOT/scripts/wsl/cloud-sync.sh" "$PAYLOAD/cloud-sync.sh"
cp "$ROOT/scripts/wsl/backup-agent.sh" "$PAYLOAD/backup-agent.sh"
cp "$ROOT/scripts/wsl/dukkan-backup-agent.service" "$PAYLOAD/dukkan-backup-agent.service"
cp "$ROOT/scripts/wsl/restore-production.sh" "$PAYLOAD/restore-production.sh"
cp "$ROOT/scripts/wsl/restore.sh" "$PAYLOAD/restore.sh"
cp "$ROOT/scripts/wsl/dukkan-backup.service" "$PAYLOAD/dukkan-backup.service"
cp "$ROOT/scripts/wsl/dukkan-backup.timer" "$PAYLOAD/dukkan-backup.timer"
cp "$ROOT/scripts/wsl/dukkan-cloud-sync.service" "$PAYLOAD/dukkan-cloud-sync.service"
cp "$ROOT/scripts/wsl/dukkan-cloud-sync.timer" "$PAYLOAD/dukkan-cloud-sync.timer"
cp "$ROOT/scripts/wsl/install-linux-backup.sh" "$PAYLOAD/install-linux-backup.sh"
docker run --rm --entrypoint cat dukkan-wsl-rootfs:latest /usr/bin/age > "$PAYLOAD/age"
docker run --rm --entrypoint cat dukkan-wsl-rootfs:latest /usr/bin/rclone > "$PAYLOAD/rclone"
chmod 755 "$PAYLOAD/rclone"
chmod 755 "$PAYLOAD/age"
grep -oE 'age1[0-9a-z]{58}' "$ROOT/infra/images/wsl/Dockerfile" | head -1 > "$PAYLOAD/age-recipient"

EXPECTED_PAYLOAD=(
    VERSION install.ps1 setup.cmd README.txt store.prod.yml env.prod.example
    build-assets.sh dukkan-setup.html start.sh rootfs.tar images.tar
    backup-lib.sh backup.sh backup-job.sh restore-test.sh cloud-sync.sh age rclone age-recipient backup-sync.ps1 backup-agent.sh dukkan-backup-agent.service restore-production.sh restore.sh dukkan-backup.service dukkan-backup.timer dukkan-cloud-sync.service dukkan-cloud-sync.timer install-linux-backup.sh
)

echo "==> Checking the payload before compressing"
for name in "${EXPECTED_PAYLOAD[@]}"; do
    if [[ ! -s "$PAYLOAD/$name" ]]; then
        echo "Payload file missing or empty: $name" >&2
        exit 1
    fi
done
tar -tf "$PAYLOAD/rootfs.tar" opt/dukkan/start.sh >/dev/null 2>&1 || {
    echo "rootfs.tar does not contain opt/dukkan/start.sh" >&2
    exit 1
}
for f in opt/dukkan/backup.sh opt/dukkan/backup-job.sh opt/dukkan/cloud-sync.sh opt/dukkan/restore-test.sh opt/dukkan/backup-agent.sh opt/dukkan/restore-production.sh; do
    tar -tf "$PAYLOAD/rootfs.tar" "$f" >/dev/null 2>&1 || {
        echo "rootfs.tar does not contain $f" >&2
        exit 1
    }
done

(
    cd "$PAYLOAD"
    sha256sum install.ps1 setup.cmd README.txt store.prod.yml env.prod.example \
        build-assets.sh dukkan-setup.html start.sh rootfs.tar images.tar \
        backup-lib.sh backup.sh backup-job.sh restore-test.sh cloud-sync.sh age rclone age-recipient backup-sync.ps1 backup-agent.sh dukkan-backup-agent.service restore-production.sh restore.sh dukkan-backup.service dukkan-backup.timer dukkan-cloud-sync.service dukkan-cloud-sync.timer install-linux-backup.sh VERSION > SHA256SUMS
    sha256sum -c SHA256SUMS >/dev/null
)

echo "==> Compressing the payload (this is the long step)"
rm -f "$DIST/payload.7z"
(cd "$PAYLOAD" && 7z a -t7z -mx=5 -ms=on -bd "$DIST/payload.7z" ./* >/dev/null)

EXE="$DIST/Dukkan-Setup-$VERSION.exe"
cat "$SFX" "$ROOT/infra/sfx/config.txt" "$DIST/payload.7z" > "$EXE"
rm -f "$DIST/payload.7z"

(
    cd "$DIST"
    sha256sum "$(basename "$EXE")" > "$(basename "$EXE").sha256"
)

echo
echo "==> Done"
ls -lh "$EXE" "$EXE.sha256"
cat "$EXE.sha256"
