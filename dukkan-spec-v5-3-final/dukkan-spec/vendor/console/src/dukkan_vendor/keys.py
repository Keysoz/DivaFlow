"""Shared vendor constants for the Dukkan vendor console (VEN-01)."""

from __future__ import annotations

# This must match PUBLIC_KEY_HEX in apps/dukkan_guard/dukkan_guard/licensing.py.
# A contract test compares the two files so a rotated pair cannot be missed.
PUBLIC_KEY_HEX = "e3e04cbcf97b40290d5940d3726b6f39977e96550f00e699564e71f810b650b9"

DEFAULT_FEATURES = ("pos", "ops", "labels", "statements")
DEFAULT_EDITION = "pro"
LICENSE_PREFIX = "DUKKAN-EG"
DEFAULT_GRACE_DAYS = 14
DEFAULT_PORT = 8090
# The console holds the signing key and the customer ledger, so it listens on
# loopback by default. A vendor who runs it on a VM and opens it from the host
# browser sets "host": "0.0.0.0" in config.json (or passes --host), on trusted
# networks only; the packaged systemd unit stays on 127.0.0.1.
DEFAULT_HOST = "127.0.0.1"

PAYMENT_METHODS = ("instapay", "vodafone_cash", "fawry", "bank", "cash")
