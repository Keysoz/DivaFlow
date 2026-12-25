"""Tests for the shared Ed25519 signer and the vendor CLI (VEN-01).

Both the CLI and the console must produce byte-identical keys for the same
payload, otherwise a key can work from one tool and fail from the other.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from licensing_signer import (
    SignerError,
    generate_private_key,
    private_key_pem,
    public_key_hex,
    sign_payload,
    verify_key,
)
from rules_engine import licensing as rules

ROOT = Path(__file__).resolve().parents[2]
CLI = ROOT / "scripts" / "dukkan-license.py"


def _payload() -> dict[str, object]:
    return {
        "license_id": "DUKKAN-EG-2027-0001",
        "customer": "شركة النور للتجارة",
        "edition": "pro",
        "installation_id": "2fcc169a2641ce11dadd13d1ac674a7f",
        "issued": "2026-12-04",
        "subscription_until": "2027-12-04",
        "grace_days": 14,
        "limits": rules.edition_limits("pro"),
        "features": ["pos", "ops", "labels", "statements"],
    }


def test_sign_and_verify_round_trip() -> None:
    private_key = generate_private_key()
    key_text = sign_payload(private_key, _payload())
    clean = verify_key(
        key_text,
        public_key_hex(private_key),
        required_installation_id="2fcc169a2641ce11dadd13d1ac674a7f",
    )
    assert clean["license_id"] == "DUKKAN-EG-2027-0001"
    assert clean["edition"] == "pro"
    assert clean["subscription_until"] == "2027-12-04"


def test_verify_rejects_a_different_installation() -> None:
    private_key = generate_private_key()
    key_text = sign_payload(private_key, _payload())
    with pytest.raises(ValueError):
        verify_key(
            key_text,
            public_key_hex(private_key),
            required_installation_id="aaaaaaaaaaaaaaaa",
        )


def test_verify_rejects_a_tampered_payload() -> None:
    private_key = generate_private_key()
    key_text = sign_payload(private_key, _payload())
    payload, signature = key_text.split(".", 1)
    tampered = payload[:-2] + ("AA" if payload[-2:] != "AA" else "BB") + "." + signature
    with pytest.raises((SignerError, ValueError)):
        verify_key(tampered, public_key_hex(private_key))


def test_cli_issue_matches_the_console_signer(tmp_path: Path) -> None:
    private_key = generate_private_key()
    key_path = tmp_path / "private.pem"
    key_path.write_bytes(private_key_pem(private_key))
    out_path = tmp_path / "issued.key"

    result = subprocess.run(
        [
            sys.executable,
            str(CLI),
            "issue",
            "--private-key",
            str(key_path),
            "--customer",
            "شركة النور للتجارة",
            "--installation-id",
            "2fcc169a2641ce11dadd13d1ac674a7f",
            "--edition",
            "pro",
            "--until",
            "2027-12-04",
            "--issued",
            "2026-12-04",
            "--license-id",
            "DUKKAN-EG-2027-0001",
            "--out",
            str(out_path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert result.returncode == 0, result.stderr
    expected = sign_payload(private_key, _payload())
    assert out_path.read_text(encoding="utf-8").strip() == expected


def test_private_key_refuses_to_be_written_inside_the_repo(tmp_path: Path) -> None:
    target = ROOT / "should-not-exist.pem"
    result = subprocess.run(
        [
            sys.executable,
            str(CLI),
            "generate-keypair",
            "--private-key",
            str(target),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert result.returncode != 0
    assert "outside the repo" in result.stderr
    assert not target.exists()


def test_cli_issue_lifetime_has_no_end_date(tmp_path: Path) -> None:
    private_key = generate_private_key()
    key_path = tmp_path / "private.pem"
    key_path.write_bytes(private_key_pem(private_key))
    out_path = tmp_path / "lifetime.key"

    result = subprocess.run(
        [
            sys.executable,
            str(CLI),
            "issue",
            "--private-key",
            str(key_path),
            "--customer",
            "شركة النور للتجارة",
            "--installation-id",
            "2fcc169a2641ce11dadd13d1ac674a7f",
            "--edition",
            "enterprise",
            "--lifetime",
            "--issued",
            "2026-12-04",
            "--license-id",
            "DUKKAN-EG-2026-0002",
            "--out",
            str(out_path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert result.returncode == 0, result.stderr
    payload = verify_key(out_path.read_text(encoding="utf-8").strip(), public_key_hex(private_key))
    assert payload["lifetime"] is True
    assert payload["subscription_until"] is None


def test_cli_issue_requires_until_or_lifetime(tmp_path: Path) -> None:
    private_key = generate_private_key()
    key_path = tmp_path / "private.pem"
    key_path.write_bytes(private_key_pem(private_key))
    result = subprocess.run(
        [
            sys.executable,
            str(CLI),
            "issue",
            "--private-key",
            str(key_path),
            "--customer",
            "Test",
            "--installation-id",
            "2fcc169a2641ce11dadd13d1ac674a7f",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert result.returncode != 0
    assert "lifetime" in result.stderr
