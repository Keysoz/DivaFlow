"""Large-document polling, dedupe and admin endpoints (DEC-123)."""

from __future__ import annotations

from collections.abc import Generator
from dataclasses import dataclass, field
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from cloud_api.config import get_settings
from cloud_api.documents import build_alert_text, check_documents, list_documents
from cloud_api.gateway import GatewayClient, GatewayError, get_gateway_client
from cloud_api.models import AlertCursor, AuditLog, DocumentAlert, User
from cloud_api.schemas import GatewayLargeDocument, GatewayLargeDocumentsPage
from cloud_api.security import create_access_token

NOW = datetime(2026, 12, 9, 9, 0, tzinfo=UTC)


def _doc(
    name: str = "ACC-SINV-2026-00002",
    *,
    doctype: str = "Sales Invoice",
    total: str = "75000.00",
    party: str = "CUST-1",
    party_name: str = "Big Buyer",
    modified: str = "2026-12-09 08:55:00.000000",
    posting_date: str = "2026-12-09",
    currency: str = "EGP",
) -> GatewayLargeDocument:
    return GatewayLargeDocument(
        doctype=doctype,
        name=name,
        party=party,
        party_name=party_name,
        total=total,
        currency=currency,
        posting_date=posting_date,
        posting_time="08:55:00",
        modified=modified,
    )


def _page(
    *documents: GatewayLargeDocument,
    doctype: str = "Sales Invoice",
    cursor: str | None = None,
    enabled: tuple[str, ...] | None = None,
) -> GatewayLargeDocumentsPage:
    return GatewayLargeDocumentsPage(
        checked_at=NOW.isoformat(),
        since=None,
        cursor=cursor,
        thresholds={name: "50000" for name in (enabled or (doctype,))},
        documents=list(documents),
    )


def _disabled() -> GatewayLargeDocumentsPage:
    return GatewayLargeDocumentsPage(checked_at=NOW.isoformat(), thresholds={}, documents=[])


@dataclass
class FakeGateway:
    # One queue of pages per doctype; a doctype with no queue is switched off.
    pages: dict[str, list[GatewayLargeDocumentsPage]] = field(default_factory=dict)
    calls: list[tuple[str | None, str | None]] = field(default_factory=list)
    fail: bool = False

    def large_documents(
        self, *, doctype: str | None = None, since: str | None = None, limit: int = 200
    ) -> GatewayLargeDocumentsPage:
        self.calls.append((doctype, since))
        if self.fail:
            raise GatewayError("store is down")
        queue = self.pages.get(doctype or "")
        return queue.pop(0) if queue else _disabled()


@dataclass
class Recorder:
    messages: list[str] = field(default_factory=list)
    result: bool = True

    def __call__(self, text: str) -> bool:
        self.messages.append(text)
        return self.result


class TestCheckDocuments:
    def test_the_first_run_seeds_silently(self, db_session: Session) -> None:
        gateway = FakeGateway(
            pages={"Sales Invoice": [_page(_doc(), cursor="2026-12-09 08:55:00.000000")]}
        )
        send = Recorder()

        result = check_documents(db_session, gateway, now=NOW, send=send)  # type: ignore[arg-type]

        assert result.seeded is True
        assert result.alerted == 0
        assert send.messages == []
        assert db_session.scalars(select(DocumentAlert)).all() == []
        state = db_session.scalar(
            select(AlertCursor).where(AlertCursor.kind == "large_documents:Sales Invoice")
        )
        assert state is not None
        assert state.cursor == "2026-12-09 08:55:00.000000"

    def test_a_new_document_alerts_the_owner(self, db_session: Session) -> None:
        gateway = FakeGateway(
            pages={
                "Sales Invoice": [
                    _page(cursor="2026-12-09 08:50:00.000000"),
                    _page(_doc(), cursor="2026-12-09 08:55:00.000000"),
                ]
            }
        )
        send = Recorder()

        check_documents(db_session, gateway, now=NOW, send=send)  # type: ignore[arg-type]
        second = check_documents(db_session, gateway, now=NOW, send=send)  # type: ignore[arg-type]

        assert second.alerted == 1
        assert second.seeded is False
        assert len(send.messages) == 1
        assert "ACC-SINV-2026-00002" in send.messages[0]
        assert "75000.00" in send.messages[0]
        assert "Big Buyer" in send.messages[0]
        assert gateway.calls == [
            ("Sales Invoice", None),
            ("Purchase Receipt", None),
            ("Sales Invoice", "2026-12-09 08:50:00.000000"),
            ("Purchase Receipt", None),
        ]

    def test_the_same_document_is_never_alerted_twice(self, db_session: Session) -> None:
        gateway = FakeGateway(
            pages={
                "Sales Invoice": [
                    _page(cursor="2026-12-09 08:50:00.000000"),
                    _page(_doc(), cursor="2026-12-09 08:55:00.000000"),
                    _page(_doc(), cursor="2026-12-09 08:55:00.000000"),
                ]
            }
        )
        send = Recorder()

        check_documents(db_session, gateway, now=NOW, send=send)  # type: ignore[arg-type]
        check_documents(db_session, gateway, now=NOW, send=send)  # type: ignore[arg-type]
        third = check_documents(db_session, gateway, now=NOW, send=send)  # type: ignore[arg-type]

        assert third.alerted == 0
        assert len(send.messages) == 1
        assert len(db_session.scalars(select(DocumentAlert)).all()) == 1

    def test_a_failed_send_is_retried_and_the_cursor_holds(self, db_session: Session) -> None:
        gateway = FakeGateway(
            pages={
                "Sales Invoice": [
                    _page(cursor="2026-12-09 08:50:00.000000"),
                    _page(_doc(), cursor="2026-12-09 08:55:00.000000"),
                    _page(_doc(), cursor="2026-12-09 08:55:00.000000"),
                ]
            }
        )

        check_documents(db_session, gateway, now=NOW, send=Recorder())  # type: ignore[arg-type]
        failing = Recorder(result=False)
        first = check_documents(db_session, gateway, now=NOW, send=failing)  # type: ignore[arg-type]
        state = db_session.scalar(
            select(AlertCursor).where(AlertCursor.kind == "large_documents:Sales Invoice")
        )
        assert first.alerted == 0
        assert db_session.scalars(select(DocumentAlert)).all() == []
        assert state is not None and state.cursor == "2026-12-09 08:50:00.000000"

        working = Recorder(result=True)
        retried = check_documents(db_session, gateway, now=NOW, send=working)  # type: ignore[arg-type]

        assert retried.alerted == 1
        assert len(working.messages) == 1
        assert state.cursor == "2026-12-09 08:55:00.000000"

    def test_no_telegram_keeps_the_document_for_later(self, db_session: Session) -> None:
        gateway = FakeGateway(
            pages={
                "Sales Invoice": [
                    _page(cursor="2026-12-09 08:50:00.000000"),
                    _page(_doc(), cursor="2026-12-09 08:55:00.000000"),
                ]
            }
        )

        check_documents(db_session, gateway, now=NOW)  # type: ignore[arg-type]
        result = check_documents(db_session, gateway, now=NOW)  # type: ignore[arg-type]

        assert result.alerted == 0
        assert db_session.scalars(select(DocumentAlert)).all() == []
        state = db_session.scalar(
            select(AlertCursor).where(AlertCursor.kind == "large_documents:Sales Invoice")
        )
        assert state is not None and state.cursor == "2026-12-09 08:50:00.000000"

    def test_an_empty_page_still_moves_the_cursor(self, db_session: Session) -> None:
        gateway = FakeGateway(
            pages={
                "Sales Invoice": [
                    _page(cursor="2026-12-09 08:50:00.000000"),
                    _page(cursor="2026-12-09 09:00:00.000000"),
                ]
            }
        )

        check_documents(db_session, gateway, now=NOW, send=Recorder())  # type: ignore[arg-type]
        result = check_documents(db_session, gateway, now=NOW, send=Recorder())  # type: ignore[arg-type]

        assert result.alerted == 0
        state = db_session.scalar(
            select(AlertCursor).where(AlertCursor.kind == "large_documents:Sales Invoice")
        )
        assert state is not None and state.cursor == "2026-12-09 09:00:00.000000"

    def test_a_disabled_purchase_feed_is_never_seeded(self, db_session: Session) -> None:
        gateway = FakeGateway(pages={"Sales Invoice": [_page(cursor="2026-12-09 08:50:00.000000")]})

        check_documents(db_session, gateway, now=NOW, send=Recorder())  # type: ignore[arg-type]

        kinds = {row.kind for row in db_session.scalars(select(AlertCursor))}
        assert kinds == {"large_documents:Sales Invoice"}

    def test_two_feeds_keep_separate_cursors(self, db_session: Session) -> None:
        gateway = FakeGateway(
            pages={
                "Sales Invoice": [_page(cursor="2026-12-09 08:50:00.000000")],
                "Purchase Receipt": [
                    _page(
                        doctype="Purchase Receipt",
                        cursor="2026-12-09 08:40:00.000000",
                    )
                ],
            }
        )

        check_documents(db_session, gateway, now=NOW, send=Recorder())  # type: ignore[arg-type]

        cursors = {row.kind: row.cursor for row in db_session.scalars(select(AlertCursor))}
        assert cursors == {
            "large_documents:Sales Invoice": "2026-12-09 08:50:00.000000",
            "large_documents:Purchase Receipt": "2026-12-09 08:40:00.000000",
        }

    def test_a_newly_enabled_feed_seeds_silently(self, db_session: Session) -> None:
        # First poll: only the sales feed exists at the store.
        gateway = FakeGateway(
            pages={
                "Sales Invoice": [
                    _page(cursor="2026-12-09 08:50:00.000000"),
                    _page(cursor="2026-12-09 09:00:00.000000"),
                ]
            }
        )
        send = Recorder()
        check_documents(db_session, gateway, now=NOW, send=send)  # type: ignore[arg-type]
        assert (
            db_session.scalar(
                select(AlertCursor).where(AlertCursor.kind == "large_documents:Purchase Receipt")
            )
            is None
        )

        # The owner enables Purchase Receipt: the next poll seeds it silently.
        gateway.pages["Purchase Receipt"] = [
            _page(
                _doc(
                    doctype="Purchase Receipt",
                    name="MAT-PRE-2026-00001",
                    total="60000.00",
                    modified="2026-12-09 09:05:00.000000",
                ),
                doctype="Purchase Receipt",
                cursor="2026-12-09 09:05:00.000000",
            )
        ]
        result = check_documents(db_session, gateway, now=NOW, send=send)  # type: ignore[arg-type]

        assert result.seeded is True
        assert result.alerted == 0
        assert send.messages == []
        state = db_session.scalar(
            select(AlertCursor).where(AlertCursor.kind == "large_documents:Purchase Receipt")
        )
        assert state is not None and state.cursor == "2026-12-09 09:05:00.000000"

    def test_a_gateway_failure_propagates(self, db_session: Session) -> None:
        gateway = FakeGateway(fail=True)

        with pytest.raises(GatewayError):
            check_documents(db_session, gateway, now=NOW)  # type: ignore[arg-type]


class TestAlertText:
    def test_arabic_is_the_default_and_names_the_document(self) -> None:
        text = build_alert_text([_doc()], total=1)

        assert text.startswith("⚠️ مستند كبير")
        assert "فاتورة بيع" in text
        assert "ACC-SINV-2026-00002" in text
        assert "75000.00" in text
        assert "Big Buyer" in text

    def test_english_is_used_when_asked(self) -> None:
        text = build_alert_text([_doc()], total=1, language="en")

        assert text.startswith("⚠️ Large document")
        assert "Sales Invoice" in text
        assert "EGP" in text

    def test_the_party_falls_back_to_its_code(self) -> None:
        text = build_alert_text([_doc(party_name="")], total=1, language="en")

        assert "CUST-1" in text

    def test_a_purchase_receipt_has_its_own_label(self) -> None:
        text = build_alert_text(
            [_doc(doctype="Purchase Receipt", name="MAT-PRE-2026-00001")],
            total=1,
            language="ar",
        )

        assert "إيصال شراء" in text

    def test_a_long_list_is_summarised(self) -> None:
        documents = [_doc(name=f"ACC-SINV-2026-{i:05d}") for i in range(15)]

        text = build_alert_text(documents, total=len(documents))

        assert text.count("•") == 10
        assert "5" in text

    def test_an_amount_without_decimals_is_shown_as_money(self) -> None:
        text = build_alert_text([_doc(total="75000")], total=1, language="en")

        assert "75000.00" in text


class TestAdminEndpoints:
    @pytest.fixture
    def gateway_override(
        self, monkeypatch: pytest.MonkeyPatch, db_session: Session
    ) -> Generator[FakeGateway, None, None]:
        fake = FakeGateway(
            pages={
                "Sales Invoice": [
                    _page(cursor="2026-12-09 08:50:00.000000"),
                    _page(_doc(), cursor="2026-12-09 08:55:00.000000"),
                ]
            }
        )
        monkeypatch.setenv("TELEGRAM_OWNER_CHAT_ID", "555")
        monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
        get_settings.cache_clear()

        from cloud_api.main import app
        from cloud_api.routers import documents as documents_router

        app.dependency_overrides[get_gateway_client] = lambda: fake
        monkeypatch.setattr(
            documents_router, "build_telegram_client", lambda settings: FakeTelegram()
        )
        try:
            yield fake
        finally:
            app.dependency_overrides.pop(get_gateway_client, None)
            get_settings.cache_clear()

    def test_staff_cannot_read_or_run_the_check(
        self, client: TestClient, db_session: Session, gateway_override: FakeGateway
    ) -> None:
        staff = _add_user(db_session, "staff@dukkan.example.com", "staff")

        assert client.get("/admin/documents", headers=_headers(staff)).status_code == 403
        assert client.post("/admin/documents/check", headers=_headers(staff)).status_code == 403

    def test_the_admin_sees_the_documents_after_a_check(
        self, client: TestClient, db_session: Session, gateway_override: FakeGateway
    ) -> None:
        admin = _add_user(db_session, "admin@dukkan.example.com", "admin")

        seed = client.post("/admin/documents/check", headers=_headers(admin))
        assert seed.status_code == 200, seed.text
        assert seed.json()["seeded"] is True

        checked = client.post("/admin/documents/check", headers=_headers(admin))
        assert checked.status_code == 200, checked.text
        assert checked.json()["alerted"] == 1

        listed = client.get("/admin/documents", headers=_headers(admin))
        assert listed.status_code == 200
        row = listed.json()[0]
        assert row["name"] == "ACC-SINV-2026-00002"
        assert row["total"] == "75000.00"
        assert row["party_name"] == "Big Buyer"
        assert row["alerted_at"] is not None

    def test_a_gateway_failure_is_reported_as_bad_gateway(
        self, client: TestClient, db_session: Session, gateway_override: FakeGateway
    ) -> None:
        admin = _add_user(db_session, "admin@dukkan.example.com", "admin")
        gateway_override.fail = True

        response = client.post("/admin/documents/check", headers=_headers(admin))

        assert response.status_code == 502

    def test_the_check_is_audited_when_it_speaks(
        self, client: TestClient, db_session: Session, gateway_override: FakeGateway
    ) -> None:
        admin = _add_user(db_session, "admin@dukkan.example.com", "admin")

        client.post("/admin/documents/check", headers=_headers(admin))
        client.post("/admin/documents/check", headers=_headers(admin))

        actions = [row.action for row in db_session.scalars(select(AuditLog))]
        assert "telegram.alert_sent" in actions


class FakeTelegram:
    def __init__(self) -> None:
        self.messages: list[tuple[int | str, str]] = []

    def send_message(
        self,
        chat_id: int | str,
        text: str,
        *,
        reply_markup: dict[str, object] | None = None,
        disable_preview: bool = True,
    ) -> int:
        self.messages.append((chat_id, text))
        return len(self.messages)

    def close(self) -> None:
        return None


def _add_user(db: Session, email: str, role: str = "staff") -> User:
    user = User(email=email, password_hash="x", role=role, mfa_enabled=role == "owner")
    db.add(user)
    db.commit()
    return user


def _headers(user: User) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(user.id, user.email, user.role)}"}


def test_the_reported_list_is_newest_first(db_session: Session) -> None:
    db_session.add_all(
        [
            DocumentAlert(
                doctype="Sales Invoice",
                name="ACC-SINV-2026-00001",
                total="60000.00",
                alerted_at=NOW,
            ),
            DocumentAlert(
                doctype="Sales Invoice",
                name="ACC-SINV-2026-00002",
                total="70000.00",
                alerted_at=NOW,
            ),
        ]
    )
    db_session.commit()

    assert [row.name for row in list_documents(db_session)] == [
        "ACC-SINV-2026-00002",
        "ACC-SINV-2026-00001",
    ]


def test_the_gateway_client_parses_the_store_answer() -> None:
    import httpx

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "checked_at": NOW.isoformat(),
                "since": "2026-12-09 08:50:00.000000",
                "cursor": "2026-12-09 08:55:00.000000",
                "thresholds": {"Sales Invoice": "50000"},
                "documents": [
                    {
                        "doctype": "Sales Invoice",
                        "name": "ACC-SINV-2026-00002",
                        "party": "CUST-1",
                        "party_name": "Big Buyer",
                        "total": "75000.00",
                        "currency": "EGP",
                        "posting_date": "2026-12-09",
                        "posting_time": "08:55:00",
                        "modified": "2026-12-09 08:55:00.000000",
                    }
                ],
            },
        )

    with GatewayClient(
        "http://store.test", "token", transport=httpx.MockTransport(handler)
    ) as client:
        page = client.large_documents(doctype="Sales Invoice", since="2026-12-09 08:50:00.000000")

    assert page.documents[0].name == "ACC-SINV-2026-00002"
    assert page.documents[0].total == "75000.00"
    assert page.cursor == "2026-12-09 08:55:00.000000"
    assert seen[0].url.path == "/gateway/large-documents"
    assert seen[0].url.params["doctype"] == "Sales Invoice"
    assert seen[0].url.params["since"] == "2026-12-09 08:50:00.000000"
    assert seen[0].headers["authorization"] == "Bearer token"
