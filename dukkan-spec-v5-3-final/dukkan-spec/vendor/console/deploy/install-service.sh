#!/usr/bin/env bash
# Install the Dukkan vendor console as a systemd system service (VEN-01, DEC-115).
#
# The console runs as a dedicated `dukkan-vendor` system account, from a copy of
# the repository in /opt/dukkan-vendor, with the ledger and the private key in
# root-owned locations. It is bound to 127.0.0.1 and starts at boot.
#
# Usage (as root):
#   vendor/console/deploy/install-service.sh --private-key /secure/license-private-key.pem
#   vendor/console/deploy/install-service.sh --private-key ... --source /path/to/repo
#
# The first run is interactive: it asks for the console password (at least eight
# characters) and writes the configuration for the service account.
set -euo pipefail

SERVICE_USER="${SERVICE_USER:-dukkan-vendor}"
SERVICE_NAME="dukkan-vendor.service"
TARGET="/opt/dukkan-vendor"
DATA_DIR="/var/lib/dukkan-vendor"
CONFIG_DIR="/etc/dukkan-vendor"
KEY_DEST="$CONFIG_DIR/license-private-key.pem"
SOURCE="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../../.." && pwd)"
PRIVATE_KEY=""

usage() {
    cat <<'EOF'
Usage: install-service.sh --private-key <path> [--source <repo>]

  --private-key  Ed25519 private key outside the repository (required on the
                 first install; later runs may reuse the installed copy)
  --source       repository root (default: the checkout containing this script)
  --help         show this help

The script must run as root. It creates the dukkan-vendor system user, installs
the console into /opt/dukkan-vendor, copies the key to
/etc/dukkan-vendor/license-private-key.pem (0600), and enables the service.
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --private-key) PRIVATE_KEY="${2:-}"; shift 2 ;;
        --source) SOURCE="${2:-}"; shift 2 ;;
        --help|-h) usage; exit 0 ;;
        *) echo "Unknown argument: $1" >&2; usage >&2; exit 2 ;;
    esac
done

if [[ $EUID -ne 0 ]]; then
    echo "Run this script as root (sudo)." >&2
    exit 1
fi

if [[ ! -f "$SOURCE/vendor/console/pyproject.toml" ]]; then
    echo "Not a Dukkan repository: $SOURCE" >&2
    exit 1
fi

SOURCE_REAL="$(realpath -m "$SOURCE")"
TARGET_REAL="$(realpath -m "$TARGET")"
if [[ "$SOURCE_REAL" == "$TARGET_REAL" ]]; then
    echo "The source and the install target are the same directory." >&2
    exit 1
fi

if [[ -n "$PRIVATE_KEY" ]]; then
    if [[ ! -f "$PRIVATE_KEY" ]]; then
        echo "Private key not found: $PRIVATE_KEY" >&2
        exit 1
    fi
    KEY_SOURCE="$(realpath -m "$PRIVATE_KEY")"
    if [[ "$KEY_SOURCE" == "$SOURCE_REAL"/* ]]; then
        echo "Refusing a private key inside the repository: $KEY_SOURCE" >&2
        exit 1
    fi
elif [[ -f "$KEY_DEST" ]]; then
    KEY_SOURCE="$KEY_DEST"
else
    echo "Pass --private-key on the first install." >&2
    exit 1
fi

if ! command -v python3 >/dev/null; then
    echo "python3 is required." >&2
    exit 1
fi

echo "==> Creating the $SERVICE_USER system account"
if ! id "$SERVICE_USER" >/dev/null 2>&1; then
    useradd --system --home-dir "$DATA_DIR" --create-home \
        --shell /usr/sbin/nologin "$SERVICE_USER"
fi

echo "==> Copying the console source to $TARGET"
install -d -m 0755 "$TARGET"
if command -v rsync >/dev/null; then
    rsync -a --delete \
        --exclude .git --exclude .venv --exclude dist --exclude node_modules \
        --exclude __pycache__ --exclude '*.pyc' \
        "$SOURCE/" "$TARGET/"
else
    find "$TARGET" -mindepth 1 -maxdepth 1 -exec rm -rf {} +
    tar -C "$SOURCE" \
        --exclude=.git --exclude=.venv --exclude=dist --exclude=node_modules \
        --exclude=__pycache__ --exclude='*.pyc' -cf - . | tar -C "$TARGET" -xf -
fi

echo "==> Building the console virtual environment"
python3 -m venv "$TARGET/.venv"
"$TARGET/.venv/bin/python" -m pip install --quiet --upgrade pip
"$TARGET/.venv/bin/pip" install --quiet \
    -e "$TARGET/packages/rules-engine" \
    -e "$TARGET/packages/licensing-signer" \
    -e "$TARGET/vendor/console"

echo "==> Installing the private key and configuration"
install -d -m 0700 -o "$SERVICE_USER" -g "$SERVICE_USER" "$DATA_DIR" "$DATA_DIR/issued"
install -d -m 0700 -o root -g "$SERVICE_USER" "$CONFIG_DIR"
if [[ "$KEY_SOURCE" == "$KEY_DEST" ]]; then
    chown "$SERVICE_USER:$SERVICE_USER" "$KEY_DEST"
    chmod 0600 "$KEY_DEST"
else
    install -m 0600 -o "$SERVICE_USER" -g "$SERVICE_USER" "$KEY_SOURCE" "$KEY_DEST"
fi
cat > "$CONFIG_DIR/env" <<EOF
DUKKAN_VENDOR_HOME=$DATA_DIR
DUKKAN_VENDOR_PRIVATE_KEY=$KEY_DEST
DUKKAN_VENDOR_EXPORT_DIR=$DATA_DIR/issued
PYTHONDONTWRITEBYTECODE=1
EOF
chown root:"$SERVICE_USER" "$CONFIG_DIR/env"
chmod 0640 "$CONFIG_DIR/env"
chown -R "$SERVICE_USER:$SERVICE_USER" "$TARGET"

echo "==> Installing the systemd unit"
install -m 0644 "$SOURCE/vendor/console/deploy/dukkan-vendor.service" \
    "/etc/systemd/system/$SERVICE_NAME"
systemctl daemon-reload

if [[ ! -f "$DATA_DIR/config.json" ]]; then
    echo "==> First run: choose the console password (at least eight characters)"
    if [[ ! -t 0 ]]; then
        echo "Run this script from an interactive terminal so the console can set its password." >&2
        exit 1
    fi
    runuser -u "$SERVICE_USER" -- "$TARGET/.venv/bin/dukkan-vendor" init \
        --home "$DATA_DIR" \
        --private-key "$KEY_DEST" \
        --export-dir "$DATA_DIR/issued"
fi

echo "==> Starting $SERVICE_NAME"
systemctl enable --now "$SERVICE_NAME"
systemctl --no-pager --full status "$SERVICE_NAME" || true

cat <<EOF

Vendor console: http://127.0.0.1:8090
Home:           $DATA_DIR
Private key:    $KEY_DEST
Logs:           journalctl -u $SERVICE_NAME -f

The service starts at boot. If the key or the password changes, re-run this
script with --private-key; the ledger is preserved.
EOF
