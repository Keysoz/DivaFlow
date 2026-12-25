"""Ed25519 signing for Dukkan offline license keys (TASK-LIC-01, VEN-01).

The wire format and the trial/subscription rules stay in
:mod:`rules_engine.licensing`; this package owns only the cryptography that the
vendor tools need. Both ``scripts/dukkan-license.py`` and the vendor console call
these helpers, so a key issued by either one is byte-for-byte identical for the
same inputs.

The private key is never part of this package or the repository: callers pass a
path to a PEM file outside the repo (for example
``C:\\Dukkan\\license-private-key.pem``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from rules_engine import licensing as rules


class SignerError(Exception):
    """A key could not be loaded, signed or verified.

    The message is safe to show in a terminal or an admin page: it never
    contains private key material.
    """


def load_private_key(path: Path) -> Ed25519PrivateKey:
    """Load an unencrypted PKCS8 Ed25519 private key from ``path``."""
    if not path.is_file():
        raise SignerError(f"Private key not found: {path}")
    try:
        key = serialization.load_pem_private_key(path.read_bytes(), password=None)
    except (ValueError, TypeError) as exc:
        raise SignerError(f"Cannot read the private key: {exc}") from exc
    if not isinstance(key, Ed25519PrivateKey):
        raise SignerError("The key is not an Ed25519 private key.")
    return key


def generate_private_key() -> Ed25519PrivateKey:
    """Create a new Ed25519 private key in memory."""
    return Ed25519PrivateKey.generate()


def private_key_pem(private_key: Ed25519PrivateKey) -> bytes:
    """Serialise a private key as an unencrypted PKCS8 PEM."""
    return private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )


def public_key_hex(private_key: Ed25519PrivateKey) -> str:
    """The hex-encoded raw public key that the store embeds."""
    raw = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return raw.hex()


def public_key_hex_from_file(path: Path) -> str:
    """Derive the public key hex from a private key file."""
    return public_key_hex(load_private_key(path))


def sign_payload(private_key: Ed25519PrivateKey, payload: dict[str, Any]) -> str:
    """Validate, sign and encode a license payload.

    Validation runs first so a malformed payload is refused before it is signed.
    The returned string is the one-line key the customer pastes into
    ``/dukkan-license``.
    """
    clean = rules.validate_payload(payload)
    signature = private_key.sign(rules.canonical_payload(clean))
    return rules.encode_key(clean, signature)


def verify_key(
    key_text: str,
    expected_public_key_hex: str,
    required_installation_id: str | None = None,
) -> dict[str, Any]:
    """Verify a key and return its normalized payload.

    Raises :class:`SignerError` for a bad signature and ``ValueError`` for a
    malformed payload, mirroring the site's behaviour.
    """
    payload, signature = rules.decode_key(key_text)
    try:
        public_key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(expected_public_key_hex))
    except ValueError as exc:
        raise SignerError("The configured public key is not valid hex.") from exc
    try:
        public_key.verify(signature, rules.canonical_payload(payload))
    except InvalidSignature as exc:
        raise SignerError(
            "INVALID: the signature does not match the payload and public key."
        ) from exc
    return rules.validate_payload(payload, required_installation_id=required_installation_id)
