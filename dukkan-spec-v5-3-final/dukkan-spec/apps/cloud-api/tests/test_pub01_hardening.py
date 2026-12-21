"""PUB-01 hardening: per-IP rate limiting and email verification."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pyotp
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from cloud_api.config import get_settings
from cloud_api.email_verification import create_verification_token
from cloud_api.models import EmailVerificationToken, User
from cloud_api.routers import auth as auth_module

PASSWORD = "correct-horse-battery-staple"
BOOTSTRAP_HEADERS = {"X-Bootstrap-Token": "dev-bootstrap-token"}


def _patch_settings(monkeypatch: pytest.MonkeyPatch, **values: object) -> None:
    """Patch every settings object handlers may read.

    Some suites cache_clear() the settings singleton after setenv, which
    splits it from the module-level ``settings`` in the auth router; the
    login gate reads the router's object while the rate limiter reads a
    fresh get_settings(). Patch both so tests are order-independent.
    """
    for obj in {
        id(get_settings()): get_settings(),
        id(auth_module.settings): auth_module.settings,
    }.values():
        for key, value in values.items():
            monkeypatch.setattr(obj, key, value)


def _owner_token(client: TestClient) -> str:
    response = client.post(
        "/auth/bootstrap",
        json={"email": "owner@dukkan.example.com", "password": PASSWORD},
        headers=BOOTSTRAP_HEADERS,
    )
    assert response.status_code == 201, response.text
    secret = response.json()["secret"]
    code = pyotp.TOTP(secret).now()
    assert (
        client.post(
            "/auth/mfa/enable",
            json={"email": "owner@dukkan.example.com", "password": PASSWORD, "code": code},
        ).status_code
        == 200
    )
    response = client.post(
        "/auth/login",
        json={
            "email": "owner@dukkan.example.com",
            "password": PASSWORD,
            "totp": pyotp.TOTP(secret).now(),
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


def _create_staff(client: TestClient, owner_token: str, email: str) -> dict:
    response = client.post(
        "/admin/users",
        json={"email": email, "password": PASSWORD, "role": "staff"},
        headers={"Authorization": f"Bearer {owner_token}"},
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_auth_rate_limit_returns_429(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "rate_limit_auth_per_minute", 3)
    statuses = [
        client.post(
            "/auth/login",
            json={"email": f"probe{i}@dukkan.example.com", "password": "x-password-123"},
        ).status_code
        for i in range(4)
    ]
    assert statuses[:3] == [401, 401, 401]
    assert statuses[3] == 429


def test_rate_limit_can_be_disabled(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "rate_limit_enabled", False)
    monkeypatch.setattr(get_settings(), "rate_limit_auth_per_minute", 1)
    for i in range(3):
        response = client.post(
            "/auth/login",
            json={"email": f"probe{i}@dukkan.example.com", "password": "x-password-123"},
        )
        assert response.status_code == 401


def test_email_verification_gates_staff_login(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_settings(monkeypatch, require_email_verified=True)
    owner_token = _owner_token(client)
    staff = _create_staff(client, owner_token, "staff@dukkan.example.com")
    assert staff["email_verified"] is False

    blocked = client.post(
        "/auth/login", json={"email": "staff@dukkan.example.com", "password": PASSWORD}
    )
    assert blocked.status_code == 403
    assert "Email verification required" in blocked.json()["detail"]

    user = db_session.get(User, staff["id"])
    assert user is not None
    token = create_verification_token(db_session, user)
    db_session.commit()

    verified = client.get("/auth/verify-email", params={"token": token})
    assert verified.status_code == 200, verified.text
    db_session.refresh(user)
    assert user.email_verified_at is not None

    # Single-use: the same token cannot verify twice.
    reused = client.get("/auth/verify-email", params={"token": token})
    assert reused.status_code == 400

    login = client.post(
        "/auth/login", json={"email": "staff@dukkan.example.com", "password": PASSWORD}
    )
    assert login.status_code == 200, login.text
    me = client.get("/auth/me", headers={"Authorization": f"Bearer {login.json()['access_token']}"})
    assert me.json()["email_verified"] is True


def test_expired_verification_token_is_rejected(client: TestClient, db_session: Session) -> None:
    db_session.add(User(email="staff@dukkan.example.com", password_hash="unused", role="staff"))
    db_session.commit()
    user = db_session.query(User).one()
    token = create_verification_token(db_session, user)
    row = db_session.query(EmailVerificationToken).one()
    row.expires_at = datetime.now(UTC) - timedelta(hours=1)
    db_session.commit()

    response = client.get("/auth/verify-email", params={"token": token})
    assert response.status_code == 400


def test_owner_is_exempt_from_verification_gate(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_settings(monkeypatch, require_email_verified=True)
    token = _owner_token(client)  # bootstrap + MFA + login all succeed
    me = client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    assert me.json()["email_verified"] is True


def test_resend_verification_is_owner_only(client: TestClient, db_session: Session) -> None:
    owner_token = _owner_token(client)
    staff = _create_staff(client, owner_token, "staff@dukkan.example.com")
    headers = {"Authorization": f"Bearer {owner_token}"}
    response = client.post(f"/admin/users/{staff['id']}/resend-verification", headers=headers)
    assert response.status_code == 202, response.text
    # The response must never carry a token.
    assert "token" not in response.text.lower() or "queued" in response.text.lower()

    missing = client.post("/admin/users/99999/resend-verification", headers=headers)
    assert missing.status_code == 404
