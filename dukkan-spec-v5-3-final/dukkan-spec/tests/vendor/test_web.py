"""End-to-end tests for the local vendor web UI (VEN-01)."""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from dukkan_vendor import config, ledger
from dukkan_vendor.models import License
from dukkan_vendor.security import hash_password
from dukkan_vendor.web import create_app
from licensing_signer import generate_private_key, private_key_pem, public_key_hex

PASSWORD = "correct horse battery staple"
CSRF = re.compile(r'name="csrf_token" value="([^"]+)"')


@pytest.fixture()
def client(tmp_path: Path) -> Iterator[TestClient]:
    private_key = generate_private_key()
    key_path = tmp_path / "private.pem"
    key_path.write_bytes(private_key_pem(private_key))
    settings = config.Settings(
        home=tmp_path,
        password_hash=hash_password(PASSWORD),
        session_secret="test-session-secret-0123456789abcdef",
        private_key_path=key_path,
        export_dir=tmp_path / "issued",
        expected_public_key_hex=public_key_hex(private_key),
    )
    app = create_app(settings)
    with TestClient(app) as test_client:
        yield test_client
    app.state.db.dispose()


def _token(client: TestClient, path: str = "/") -> str:
    response = client.get(path)
    assert response.status_code == 200, response.text
    match = CSRF.search(response.text)
    assert match, f"no CSRF token on {path}"
    return match.group(1)


def _login(client: TestClient) -> None:
    token = _token(client, "/login")
    response = client.post(
        "/login",
        data={"password": PASSWORD, "csrf_token": token},
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "login" not in str(response.url)


def _create_installation(client: TestClient) -> int:
    token = _token(client, "/customers/new")
    response = client.post(
        "/customers/new",
        data={
            "name_ar": "شركة النور للتجارة",
            "name_en": "Al Noor Trading",
            "phone": "01000000000",
            "csrf_token": token,
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "شركة النور للتجارة" in response.text
    customer_id = int(str(response.url).rstrip("/").rsplit("/", 1)[-1])

    token = _token(client, f"/customers/{customer_id}")
    response = client.post(
        f"/customers/{customer_id}/installations",
        data={
            "installation_id": "2fcc169a2641ce11dadd13d1ac674a7f",
            "label": "Main branch",
            "site_url": "http://localhost:8080",
            "csrf_token": token,
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    return int(str(response.url).rstrip("/").rsplit("/", 1)[-1])


def _issue(client: TestClient, installation_pk: int) -> int:
    token = _token(client, f"/installations/{installation_pk}")
    response = client.post(
        f"/installations/{installation_pk}/issue",
        data={
            "edition": "pro",
            "until": "2027-12-04",
            "grace_days": "14",
            "users": "",
            "branches": "",
            "terminals": "",
            "features": "pos,ops",
            "license_id": "",
            "notes": "first sale",
            "csrf_token": token,
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    return int(str(response.url).rstrip("/").rsplit("/", 1)[-1])


def test_unauthenticated_requests_are_redirected_to_login(client: TestClient) -> None:
    response = client.get("/", follow_redirects=True)
    assert response.status_code == 200
    assert "login" in str(response.url)


def test_wrong_password_is_rejected(client: TestClient) -> None:
    token = _token(client, "/login")
    response = client.post(
        "/login",
        data={"password": "wrong", "csrf_token": token},
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "login" in str(response.url)


def test_login_requires_a_valid_csrf_token(client: TestClient) -> None:
    response = client.post(
        "/login",
        data={"password": PASSWORD, "csrf_token": "not-the-token"},
        follow_redirects=False,
    )
    assert response.status_code == 400


def test_issue_reveal_download_and_verify(client: TestClient) -> None:
    _login(client)
    installation_pk = _create_installation(client)
    license_pk = _issue(client, installation_pk)

    detail = client.get(f"/licenses/{license_pk}")
    assert detail.status_code == 200
    assert f"DUKKAN-EG-{date.today().year}-0001" in detail.text

    with client.app.state.db.session() as session:  # type: ignore[attr-defined]
        row = session.scalars(select(License).where(License.id == license_pk)).one()
        key_text = row.key_text
        assert len(key_text.split(".")) == 2

    # The detail page shows a masked key, never the full key.
    assert key_text not in detail.text
    assert "…" in detail.text

    # Reveal is a POST with CSRF, then the key page and download expose it.
    token = _token(client, f"/licenses/{license_pk}")
    reveal = client.post(
        f"/licenses/{license_pk}/reveal",
        data={"csrf_token": token},
        follow_redirects=True,
    )
    assert reveal.status_code == 200
    assert "…" not in reveal.text
    assert key_text in reveal.text

    download = client.get(f"/licenses/{license_pk}/download")
    assert download.status_code == 200
    assert download.text == key_text + "\n"
    assert "attachment" in download.headers["content-disposition"]

    with client.app.state.db.session() as session:  # type: ignore[attr-defined]
        row = session.scalars(select(License).where(License.id == license_pk)).one()
        verified, error = ledger.verify_license(
            row,
            client.app.state.settings.expected_public_key_hex,  # type: ignore[attr-defined]
        )
        assert verified, error


def test_reissue_creates_a_new_current_key(client: TestClient) -> None:
    _login(client)
    installation_pk = _create_installation(client)
    first_pk = _issue(client, installation_pk)

    token = _token(client, f"/licenses/{first_pk}")
    response = client.post(
        f"/licenses/{first_pk}/reissue",
        data={"csrf_token": token},
        follow_redirects=True,
    )
    assert response.status_code == 200
    second_pk = int(str(response.url).rstrip("/").rsplit("/", 1)[-1])
    assert second_pk != first_pk
    assert f"DUKKAN-EG-{date.today().year}-0002" in response.text

    first = client.get(f"/licenses/{first_pk}")
    assert "lapsed" in first.text or "superseded" in first.text or "مستبدل" in first.text


def test_payment_is_recorded_and_shown(client: TestClient) -> None:
    _login(client)
    installation_pk = _create_installation(client)
    license_pk = _issue(client, installation_pk)

    # Find the customer id from the installation page link.
    page = client.get(f"/installations/{installation_pk}")
    assert page.status_code == 200
    token = _token(client, "/payments")
    response = client.post(
        "/payments",
        data={
            "customer_id": "1",
            "license_pk": str(license_pk),
            "amount": "1,250.50",
            "method": "instapay",
            "reference": "INV-1",
            "paid_on": "2027-01-05",
            "notes": "",
            "csrf_token": token,
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "1,250.50" in response.text
    assert "INV-1" in response.text


def test_settings_show_the_key_match(client: TestClient) -> None:
    _login(client)
    client.get("/lang/en?next=/settings", follow_redirects=True)
    page = client.get("/settings")
    assert page.status_code == 200
    assert "The private key matches the store build." in page.text

    settings = client.app.state.settings  # type: ignore[attr-defined]
    token = _token(client, "/settings")
    saved = client.post(
        "/settings",
        data={
            "private_key_path": str(settings.private_key_path),
            "export_dir": "C:/DukkanStore/issued",
            "default_edition": "enterprise",
            "license_prefix": "DUKKAN-EG",
            "grace_days": "14",
            "csrf_token": token,
        },
        follow_redirects=True,
    )
    assert saved.status_code == 200
    assert "Enterprise" in saved.text


def test_language_switch_renders_english(client: TestClient) -> None:
    _login(client)
    client.get("/lang/en?next=/", follow_redirects=True)
    page = client.get("/")
    assert page.status_code == 200
    assert "Dashboard" in page.text
