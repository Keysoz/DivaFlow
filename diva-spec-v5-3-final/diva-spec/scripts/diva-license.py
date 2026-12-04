#!/usr/bin/env python3
"""Vendor-only license generator for Diva Store (TASK-LIC-01).

This file is **not** shipped to customers. It runs on the vendor's machine with
the Ed25519 private key, which must stay outside this repository (for example
``C:\\DivaStore\\license-private-key.pem``). The site only carries the public key.

Examples
--------
Create the keypair once::

    python scripts/diva-license.py generate-keypair \
        --private-key C:\\DivaStore\\license-private-key.pem

Issue an annual Pro key bound to one installation::

    python scripts/diva-license.py issue \
        --private-key C:\\DivaStore\\license-private-key.pem \
        --customer "شركة النور للتجارة" \
        --installation-id 4f2c... \
        --edition pro --until 2027-12-04 --out DIVA-EG-2027-0001.key

Check a key before sending it::

    python scripts/diva-license.py verify \
        --key-file DIVA-EG-2027-0001.key --public-key <hex>
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import secrets
import sys
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages" / "rules-engine" / "src"))

from rules_engine import licensing as rules  # noqa: E402

if TYPE_CHECKING:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

DEFAULT_FEATURES = ("pos", "ops", "labels", "statements")
DEFAULT_EDITION = "pro"


def _load_private_key(path: Path) -> Ed25519PrivateKey:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    if not path.is_file():
        raise SystemExit(f"Private key not found: {path}")
    try:
        key = serialization.load_pem_private_key(path.read_bytes(), password=None)
    except (ValueError, TypeError) as exc:
        raise SystemExit(f"Cannot read the private key: {exc}") from exc
    if not isinstance(key, Ed25519PrivateKey):
        raise SystemExit("The key is not an Ed25519 private key.")
    return key


def _public_hex(private_key: Ed25519PrivateKey) -> str:
    from cryptography.hazmat.primitives import serialization

    raw = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return raw.hex()


def _force_utf8_output() -> None:
    """Windows consoles default to cp1252; Arabic customer names would crash."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            with contextlib.suppress(AttributeError, ValueError):
                reconfigure(encoding="utf-8", errors="replace")


def _ensure_outside_repo(path: Path) -> None:
    try:
        path.resolve().relative_to(ROOT.resolve())
    except ValueError:
        return
    raise SystemExit(
        "Refusing to write a private key inside the repository. "
        "Choose a path outside the repo, for example C:\\DivaStore\\license-private-key.pem."
    )


def command_generate_keypair(args: argparse.Namespace) -> int:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    target = Path(args.private_key).expanduser()
    _ensure_outside_repo(target)
    if target.exists() and not args.force:
        raise SystemExit(f"{target} already exists; use --force to overwrite.")
    target.parent.mkdir(parents=True, exist_ok=True)

    private_key = Ed25519PrivateKey.generate()
    target.write_bytes(
        private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    with contextlib.suppress(OSError):
        os.chmod(target, 0o600)
    print(f"Private key: {target} (keep it offline; never commit it)")
    print(f"Public key : {_public_hex(private_key)}")
    print("Embed the public key in apps/diva_guard/diva_guard/licensing.py.")
    return 0


def command_issue(args: argparse.Namespace) -> int:
    private_key = _load_private_key(Path(args.private_key).expanduser())

    edition = str(args.edition).strip().lower()
    if edition not in rules.EDITIONS:
        raise SystemExit(f"Edition must be one of: {', '.join(rules.EDITIONS)}")

    limits = rules.edition_limits(edition)
    for name in rules.LIMIT_KEYS:
        override = getattr(args, name, None)
        if override is not None:
            if override < 0:
                raise SystemExit(f"--{name} cannot be negative")
            limits[name] = override

    issued = args.issued or date.today().isoformat()
    license_id = args.license_id or f"DIVA-{issued[:4]}-{secrets.token_hex(3).upper()}"
    features = list(args.features) if args.features else list(DEFAULT_FEATURES)

    payload = {
        "license_id": license_id,
        "customer": args.customer,
        "edition": edition,
        "installation_id": args.installation_id,
        "issued": issued,
        "subscription_until": args.until,
        "grace_days": args.grace_days,
        "limits": limits,
        "features": features,
    }
    payload = rules.validate_payload(payload)

    signature = private_key.sign(rules.canonical_payload(payload))
    key_text = rules.encode_key(payload, signature)

    if args.out:
        out_path = Path(args.out).expanduser()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(key_text + "\n", encoding="utf-8")
        destination = str(out_path)
    else:
        print(key_text)
        destination = "stdout"

    if args.out:
        print(f"License key written to {destination}")
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def command_verify(args: argparse.Namespace) -> int:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    key_text = Path(args.key_file).expanduser().read_text(encoding="utf-8").strip()
    payload, signature = rules.decode_key(key_text)
    public_key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(args.public_key))
    try:
        public_key.verify(signature, rules.canonical_payload(payload))
    except InvalidSignature:
        print("INVALID: the signature does not match the payload and public key.")
        return 1
    clean = rules.validate_payload(payload)
    print("VALID")
    print(json.dumps(clean, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Diva Store offline license generator (vendor only)."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    generate = sub.add_parser("generate-keypair", help="create the Ed25519 private/public pair")
    generate.add_argument("--private-key", required=True, help="path outside the repository")
    generate.add_argument("--force", action="store_true", help="overwrite an existing private key")
    generate.set_defaults(func=command_generate_keypair)

    issue = sub.add_parser("issue", help="sign a license key for one installation")
    issue.add_argument("--private-key", required=True)
    issue.add_argument("--customer", required=True)
    issue.add_argument("--installation-id", required=True)
    issue.add_argument("--edition", default=DEFAULT_EDITION)
    issue.add_argument("--until", required=True, help="subscription end date (YYYY-MM-DD)")
    issue.add_argument("--issued", default=None, help="issue date (default: today)")
    issue.add_argument("--license-id", default=None)
    issue.add_argument("--grace-days", type=int, default=rules.GRACE_DAYS)
    issue.add_argument("--users", type=int, default=None)
    issue.add_argument("--branches", type=int, default=None)
    issue.add_argument("--terminals", type=int, default=None)
    issue.add_argument(
        "--features",
        type=lambda value: [item.strip() for item in value.split(",") if item.strip()],
        default=None,
        help="comma-separated feature names (default: pos,ops,labels,statements)",
    )
    issue.add_argument("--out", default=None, help="write the key to this file instead of stdout")
    issue.set_defaults(func=command_issue)

    verify = sub.add_parser("verify", help="verify a key with the public key")
    verify.add_argument("--key-file", required=True)
    verify.add_argument("--public-key", required=True, help="hex-encoded Ed25519 public key")
    verify.set_defaults(func=command_verify)
    return parser


def main(argv: list[str] | None = None) -> int:
    _force_utf8_output()
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
