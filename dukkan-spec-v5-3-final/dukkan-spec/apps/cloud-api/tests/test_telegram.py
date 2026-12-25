"""Telegram admin bot, alerts and the Bot API client (TASK-PUB-03)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Generator
from dataclasses import dataclass, field

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from cloud_api.alerts import ALERT_KINDS
from cloud_api.config import Settings, get_settings
from cloud_api.i18n import LANGUAGES, keys, language_for, t
from cloud_api.link import record_link_health
from cloud_api.models import (
    AuditLog,
    LinkState,
    StockAlert,
    TelegramUpdateLog,
    TelegramUser,
    User,
    utcnow,
)
from cloud_api.routers import telegram as telegram_router
from cloud_api.schemas import GatewayHealthResponse
from cloud_api.security import create_access_token
from cloud_api.telegram_client import TelegramClient, TelegramError
from cloud_api.telegram_polling import poll_once, run_telegram_polling
from rules_engine import COMMAND_ROLES

SECRET = "test-webhook-secret"
HEADERS = {"X-Telegram-Bot-Api-Secret-Token": SECRET}


@dataclass
class FakeTelegram:
    messages: list[dict[str, object]] = field(default_factory=list)
    answers: list[tuple[str, str | None]] = field(default_factory=list)
    webhooks: list[tuple[str, str]] = field(default_factory=list)
    deleted_webhooks: int = 0
    closed: int = 0
    pending: list[list[dict[str, object]]] = field(default_factory=list)
    offsets: list[int | None] = field(default_factory=list)

    def get_updates(
        self, *, offset: int | None = None, timeout: int = 25, limit: int = 50
    ) -> list[dict[str, object]]:
        self.offsets.append(offset)
        return self.pending.pop(0) if self.pending else []

    def send_message(
        self,
        chat_id: int | str,
        text: str,
        *,
        reply_markup: dict[str, object] | None = None,
        disable_preview: bool = True,
    ) -> int:
        self.messages.append({"chat_id": chat_id, "text": text, "reply_markup": reply_markup})
        return len(self.messages)

    def answer_callback_query(self, callback_query_id: str, text: str | None = None) -> None:
        self.answers.append((callback_query_id, text))

    def set_webhook(self, url: str, secret_token: str) -> None:
        self.webhooks.append((url, secret_token))

    def delete_webhook(self) -> None:
        self.deleted_webhooks += 1

    def close(self) -> None:
        self.closed += 1


@dataclass
class FakeGateway:
    healthy: bool = True
    calls: int = 0

    def health(self) -> GatewayHealthResponse:
        self.calls += 1
        if not self.healthy:
            raise RuntimeError("store is down")
        return GatewayHealthResponse()

    def close(self) -> None:
        return None


@pytest.fixture
def fake_telegram(monkeypatch: pytest.MonkeyPatch) -> Generator[FakeTelegram, None, None]:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("TELEGRAM_OWNER_CHAT_ID", "555")
    monkeypatch.delenv("TELEGRAM_WEBHOOK_URL", raising=False)
    get_settings.cache_clear()
    fake = FakeTelegram()
    monkeypatch.setattr(telegram_router, "build_telegram_client", lambda settings: fake)
    try:
        yield fake
    finally:
        get_settings.cache_clear()


def _add_user(db: Session, email: str, role: str = "staff") -> User:
    user = User(email=email, password_hash="x", role=role, mfa_enabled=role == "owner")
    db.add(user)
    db.commit()
    return user


def _headers(user: User) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(user.id, user.email, user.role)}"}


def _link(db: Session, user: User, telegram_id: int, language: str = "ar") -> TelegramUser:
    link = TelegramUser(
        telegram_user_id=telegram_id, user_id=user.id, username="sara", language=language
    )
    db.add(link)
    db.commit()
    return link


def _update(
    update_id: int,
    telegram_id: int,
    text: str | None = None,
    *,
    language_code: str = "ar",
    callback: str | None = None,
    chat_id: int | None = None,
) -> dict[str, object]:
    sender = {
        "id": telegram_id,
        "is_bot": False,
        "first_name": "Sara",
        "username": "sara",
        "language_code": language_code,
    }
    chat = {"id": chat_id or telegram_id, "type": "private"}
    if callback is not None:
        return {
            "update_id": update_id,
            "callback_query": {
                "id": f"cb-{update_id}",
                "from": sender,
                "data": callback,
                "message": {"message_id": 9, "chat": chat, "text": "link"},
            },
        }
    return {
        "update_id": update_id,
        "message": {"message_id": 1, "from": sender, "chat": chat, "text": text},
    }


def _audit_actions(db: Session) -> list[str]:
    return [row.action for row in db.scalars(select(AuditLog)).all()]


class TestWebhook:
    def test_the_secret_header_is_required(
        self, client: TestClient, db_session: Session, fake_telegram: FakeTelegram
    ) -> None:
        update = _update(1, 42, "/help")
        assert client.post("/telegram/webhook", json=update).status_code == 403
        assert (
            client.post(
                "/telegram/webhook",
                json=update,
                headers={"X-Telegram-Bot-Api-Secret-Token": "wrong"},
            ).status_code
            == 403
        )
        assert fake_telegram.messages == []

    def test_an_unlinked_account_gets_no_answer(
        self, client: TestClient, db_session: Session, fake_telegram: FakeTelegram
    ) -> None:
        response = client.post("/telegram/webhook", json=_update(2, 999, "/help"), headers=HEADERS)
        assert response.status_code == 200
        assert response.json() == {"ok": True, "duplicate": False}
        assert fake_telegram.messages == []
        row = db_session.scalar(select(TelegramUpdateLog).where(TelegramUpdateLog.update_id == 2))
        assert row is not None and row.status == "denied"
        assert "telegram.denied" in _audit_actions(db_session)

    def test_a_linked_staff_user_can_ask_whoami_in_arabic(
        self, client: TestClient, db_session: Session, fake_telegram: FakeTelegram
    ) -> None:
        staff = _add_user(db_session, "staff@dukkan.example.com", "staff")
        _link(db_session, staff, 42)

        response = client.post("/telegram/webhook", json=_update(3, 42, "/whoami"), headers=HEADERS)

        assert response.status_code == 200
        assert len(fake_telegram.messages) == 1
        text = str(fake_telegram.messages[0]["text"])
        assert "staff@dukkan.example.com" in text
        assert "موظف" in text
        assert fake_telegram.messages[0]["chat_id"] == 42

    def test_a_staff_user_cannot_read_the_link(
        self, client: TestClient, db_session: Session, fake_telegram: FakeTelegram
    ) -> None:
        staff = _add_user(db_session, "staff@dukkan.example.com", "staff")
        _link(db_session, staff, 42)

        client.post("/telegram/webhook", json=_update(4, 42, "/link"), headers=HEADERS)

        assert "صلاحية" in str(fake_telegram.messages[0]["text"])
        assert "telegram.command_denied" in _audit_actions(db_session)

    def test_an_admin_can_read_the_link_and_gets_a_refresh_button(
        self, client: TestClient, db_session: Session, fake_telegram: FakeTelegram
    ) -> None:
        admin = _add_user(db_session, "admin@dukkan.example.com", "admin")
        _link(db_session, admin, 43)

        client.post("/telegram/webhook", json=_update(5, 43, "/link"), headers=HEADERS)

        message = fake_telegram.messages[0]
        assert "غير معروف" in str(message["text"])
        markup = message["reply_markup"]
        assert isinstance(markup, dict)
        button = markup["inline_keyboard"][0][0]  # type: ignore[index]
        assert button["callback_data"] == "link:check"
        assert button["text"] == "تحديث الحالة"

    def test_an_unknown_command_is_refused(
        self, client: TestClient, db_session: Session, fake_telegram: FakeTelegram
    ) -> None:
        staff = _add_user(db_session, "staff@dukkan.example.com", "staff")
        _link(db_session, staff, 42)

        client.post("/telegram/webhook", json=_update(6, 42, "/orders"), headers=HEADERS)

        assert "أمر غير معروف" in str(fake_telegram.messages[0]["text"])

    def test_a_manager_reads_the_low_stock_list(
        self, client: TestClient, db_session: Session, fake_telegram: FakeTelegram
    ) -> None:
        admin = _add_user(db_session, "admin@dukkan.example.com", "admin")
        _link(db_session, admin, 43)
        db_session.add(
            StockAlert(
                item_code="RD-123",
                item_name="ASD",
                warehouse="Main Inventory - DD",
                stock_uom="Nos",
                state="low",
                qty="30",
                threshold="120",
                updated_at=utcnow(),
            )
        )
        db_session.commit()

        client.post("/telegram/webhook", json=_update(30, 43, "/stock"), headers=HEADERS)

        message = fake_telegram.messages[0]
        text = str(message["text"])
        assert "ASD" in text
        assert "Main Inventory - DD" in text
        assert "2.5 دستة" in text

    def test_an_empty_stock_list_says_so(
        self, client: TestClient, db_session: Session, fake_telegram: FakeTelegram
    ) -> None:
        admin = _add_user(db_session, "admin@dukkan.example.com", "admin")
        _link(db_session, admin, 43)

        client.post("/telegram/webhook", json=_update(31, 43, "/stock"), headers=HEADERS)

        assert str(fake_telegram.messages[0]["text"]) == t("bot.stock.empty")

    def test_a_staff_user_cannot_read_the_stock(
        self, client: TestClient, db_session: Session, fake_telegram: FakeTelegram
    ) -> None:
        staff = _add_user(db_session, "staff@dukkan.example.com", "staff")
        _link(db_session, staff, 42)

        client.post("/telegram/webhook", json=_update(32, 42, "/stock"), headers=HEADERS)

        assert str(fake_telegram.messages[0]["text"]) == t("bot.denied")

    def test_a_retried_update_runs_only_once(
        self, client: TestClient, db_session: Session, fake_telegram: FakeTelegram
    ) -> None:
        staff = _add_user(db_session, "staff@dukkan.example.com", "staff")
        _link(db_session, staff, 42)
        update = _update(7, 42, "/help")

        first = client.post("/telegram/webhook", json=update, headers=HEADERS)
        second = client.post("/telegram/webhook", json=update, headers=HEADERS)

        assert first.json()["duplicate"] is False
        assert second.json() == {"ok": True, "duplicate": True}
        assert len(fake_telegram.messages) == 1

    def test_a_callback_refreshes_the_link_for_an_admin(
        self,
        client: TestClient,
        db_session: Session,
        fake_telegram: FakeTelegram,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        admin = _add_user(db_session, "admin@dukkan.example.com", "admin")
        _link(db_session, admin, 43)
        gateway = FakeGateway(healthy=True)
        monkeypatch.setattr(telegram_router, "_gateway_or_none", lambda settings: gateway)

        for update_id in (8, 10, 11):
            client.post(
                "/telegram/webhook",
                json=_update(update_id, 43, callback="link:check"),
                headers=HEADERS,
            )

        assert gateway.calls == 3
        assert fake_telegram.answers[-1][1] == "تم فحص الاتصال."
        assert "متصل" in str(fake_telegram.messages[-1]["text"])
        assert "telegram.callback" in _audit_actions(db_session)

    def test_a_callback_is_refused_for_staff(
        self,
        client: TestClient,
        db_session: Session,
        fake_telegram: FakeTelegram,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        staff = _add_user(db_session, "staff@dukkan.example.com", "staff")
        _link(db_session, staff, 42)
        gateway = FakeGateway()
        monkeypatch.setattr(telegram_router, "_gateway_or_none", lambda settings: gateway)

        client.post(
            "/telegram/webhook", json=_update(9, 42, callback="link:check"), headers=HEADERS
        )

        assert gateway.calls == 0
        assert fake_telegram.answers[0][1] == "هذا الأمر يحتاج صلاحية أعلى. تواصل مع المالك."
        assert "telegram.callback_denied" in _audit_actions(db_session)


class TestAdmin:
    def test_staff_cannot_link_or_read_the_bot_state(
        self, client: TestClient, db_session: Session, fake_telegram: FakeTelegram
    ) -> None:
        staff = _add_user(db_session, "staff@dukkan.example.com", "staff")
        body = {"telegram_user_id": 77, "email": staff.email, "language": "ar"}
        assert (
            client.post("/admin/telegram/link", json=body, headers=_headers(staff)).status_code
            == 403
        )
        assert client.get("/admin/telegram", headers=_headers(staff)).status_code == 403

    def test_the_owner_links_lists_and_unlinks_an_account(
        self, client: TestClient, db_session: Session, fake_telegram: FakeTelegram
    ) -> None:
        owner = _add_user(db_session, "owner@dukkan.example.com", "owner")
        staff = _add_user(db_session, "staff@dukkan.example.com", "staff")
        body = {"telegram_user_id": 77, "email": staff.email, "language": "en"}

        created = client.post("/admin/telegram/link", json=body, headers=_headers(owner))
        assert created.status_code == 201
        assert created.json()["email"] == staff.email
        assert created.json()["role"] == "staff"
        assert created.json()["language"] == "en"

        listed = client.get("/admin/telegram/users", headers=_headers(owner))
        assert listed.status_code == 200
        assert [row["telegram_user_id"] for row in listed.json()] == [77]

        state = client.get("/admin/telegram", headers=_headers(owner))
        assert state.status_code == 200
        assert state.json()["linked_users"] == 1
        assert state.json()["bot_token_set"] is True
        assert state.json()["webhook_secret_set"] is True

        removed = client.delete("/admin/telegram/link/77", headers=_headers(owner))
        assert removed.status_code == 200
        assert removed.json()["is_active"] is False
        assert "telegram.user_unlinked" in _audit_actions(db_session)

    def test_linking_an_unknown_email_is_rejected(
        self, client: TestClient, db_session: Session, fake_telegram: FakeTelegram
    ) -> None:
        owner = _add_user(db_session, "owner@dukkan.example.com", "owner")
        body = {"telegram_user_id": 77, "email": "nobody@dukkan.example.com"}
        assert (
            client.post("/admin/telegram/link", json=body, headers=_headers(owner)).status_code
            == 404
        )

    def test_a_test_alert_reaches_the_owner_chat(
        self, client: TestClient, db_session: Session, fake_telegram: FakeTelegram
    ) -> None:
        owner = _add_user(db_session, "owner@dukkan.example.com", "owner")

        response = client.post("/admin/telegram/alert-test", headers=_headers(owner))

        assert response.status_code == 200
        assert response.json() == {"delivered": True}
        assert fake_telegram.messages[0]["chat_id"] == "555"
        assert fake_telegram.messages[0]["text"] == t("alert.test")
        assert "telegram.alert_sent" in _audit_actions(db_session)

    def test_a_test_alert_reports_a_missing_owner_chat(
        self,
        client: TestClient,
        db_session: Session,
        fake_telegram: FakeTelegram,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("TELEGRAM_OWNER_CHAT_ID")
        get_settings.cache_clear()
        owner = _add_user(db_session, "owner@dukkan.example.com", "owner")

        response = client.post("/admin/telegram/alert-test", headers=_headers(owner))

        assert response.json() == {"delivered": False}
        assert fake_telegram.messages == []
        assert "telegram.alert_failed" in _audit_actions(db_session)

    def test_webhook_registration_uses_the_configured_values(
        self,
        client: TestClient,
        db_session: Session,
        fake_telegram: FakeTelegram,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("TELEGRAM_WEBHOOK_URL", "https://cloud.example.com/telegram/webhook")
        get_settings.cache_clear()
        owner = _add_user(db_session, "owner@dukkan.example.com", "owner")

        registered = client.post("/admin/telegram/webhook", headers=_headers(owner))
        removed = client.delete("/admin/telegram/webhook", headers=_headers(owner))

        assert registered.status_code == 200
        assert fake_telegram.webhooks == [("https://cloud.example.com/telegram/webhook", SECRET)]
        assert removed.status_code == 200
        assert fake_telegram.deleted_webhooks == 1

    def test_webhook_registration_needs_a_url(
        self, client: TestClient, db_session: Session, fake_telegram: FakeTelegram
    ) -> None:
        owner = _add_user(db_session, "owner@dukkan.example.com", "owner")
        response = client.post("/admin/telegram/webhook", headers=_headers(owner))
        assert response.status_code == 400


class TestLinkAlerts:
    def test_the_notifier_runs_once_per_transition(self, db_session: Session) -> None:
        seen: list[str] = []

        for _ in range(3):
            record_link_health(db_session, healthy=False, notify=lambda row: seen.append(row.state))
        for _ in range(2):
            record_link_health(db_session, healthy=True, notify=lambda row: seen.append(row.state))
        record_link_health(db_session, healthy=True, notify=lambda row: seen.append(row.state))

        # 1 open: three failures, then the last of three successes closes it.
        assert seen == ["store_offline", "store_online"]

    def test_a_failed_notifier_does_not_undo_the_state(self, db_session: Session) -> None:
        def boom(row: object) -> None:
            raise RuntimeError("telegram down")

        with pytest.raises(RuntimeError):
            for _ in range(3):
                record_link_health(db_session, healthy=False, notify=boom)

        row = db_session.get(LinkState, 1)
        assert row is not None
        assert row.state == "store_offline"


class TestTelegramClient:
    def test_send_message_uses_the_token_path_and_payload(self) -> None:
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 7}})

        with TelegramClient("123:abc", transport=httpx.MockTransport(handler)) as client:
            message_id = client.send_message(42, "hello", reply_markup={"inline_keyboard": []})

        assert message_id == 7
        assert seen[0].url.path == "/bot123:abc/sendMessage"
        body = json.loads(seen[0].content)
        assert body["chat_id"] == 42
        assert body["text"] == "hello"
        assert body["reply_markup"] == {"inline_keyboard": []}

    def test_a_rejected_call_never_leaks_the_token(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(401, json={"ok": False, "description": "Unauthorized"})

        with (
            TelegramClient("123:abc", transport=httpx.MockTransport(handler)) as client,
            pytest.raises(TelegramError) as caught,
        ):
            client.send_message(42, "hello")

        assert "Unauthorized" in str(caught.value)
        assert "123:abc" not in str(caught.value)

    def test_a_missing_token_is_rejected(self) -> None:
        with pytest.raises(TelegramError, match="TELEGRAM_BOT_TOKEN"):
            TelegramClient("")


class TestTranslations:
    def test_arabic_and_english_have_the_same_keys(self) -> None:
        assert LANGUAGES == ("ar", "en")
        assert keys("ar") == keys("en")

    def test_every_key_used_by_the_bot_exists(self) -> None:
        referenced = {
            "bot.start",
            "bot.help",
            "bot.whoami",
            "bot.denied",
            "bot.unknown_command",
            "bot.link.online",
            "bot.link.offline",
            "bot.link.unknown",
            "bot.link.detail",
            "bot.link.refresh",
            "bot.link.checked",
            "bot.link.failed",
            "bot.stock.header",
            "bot.stock.empty",
            "alert.stock_low",
            "alert.stock_line",
            "alert.stock_other",
            "alert.stock_more",
        }
        referenced |= {f"role.{role}" for role in ("owner", "admin", "staff")}
        referenced |= {f"alert.{kind}" for kind in ALERT_KINDS}
        referenced.add("alert.link_detail")
        referenced |= {"unit.dozen", "unit.nos"}
        for language in LANGUAGES:
            present = keys(language)
            assert referenced <= present, referenced - present
        for command in COMMAND_ROLES:
            assert command.startswith("/")

    def test_arabic_is_the_default_and_english_is_opt_in(self) -> None:
        assert language_for(None) == "ar"
        assert language_for("ar-EG") == "ar"
        assert language_for("de") == "ar"
        assert language_for("en-US") == "en"

    def test_an_unknown_key_fails_loudly(self) -> None:
        with pytest.raises(KeyError):
            t("bot.does_not_exist")


class TestPolling:
    def test_poll_once_handles_a_batch_and_returns_the_next_offset(
        self, db_session: Session, fake_telegram: FakeTelegram
    ) -> None:
        staff = _add_user(db_session, "staff@dukkan.example.com", "staff")
        _link(db_session, staff, 42)
        fake_telegram.pending.append([_update(10, 42, "/help"), _update(11, 42, "/whoami")])

        next_offset = poll_once(db_session, fake_telegram, offset=None)  # type: ignore[arg-type]

        assert next_offset == 12
        assert len(fake_telegram.messages) == 2
        assert fake_telegram.offsets == [None]

    def test_poll_once_returns_none_when_nothing_arrived(
        self, db_session: Session, fake_telegram: FakeTelegram
    ) -> None:
        assert poll_once(db_session, fake_telegram, offset=5) is None  # type: ignore[arg-type]

    def test_poll_once_ignores_a_malformed_update_and_keeps_the_batch(
        self, db_session: Session, fake_telegram: FakeTelegram
    ) -> None:
        staff = _add_user(db_session, "staff@dukkan.example.com", "staff")
        _link(db_session, staff, 42)
        fake_telegram.pending.append(
            [
                {"update_id": 20, "message": {"chat": {"id": 42}, "text": "/help"}},  # no from
                _update(21, 42, "/help"),
            ]
        )

        next_offset = poll_once(db_session, fake_telegram, offset=None)  # type: ignore[arg-type]

        assert next_offset == 22
        assert len(fake_telegram.messages) == 1

    def test_polling_is_refused_outside_dev(self) -> None:
        settings = Settings(
            environment="production",
            jwt_secret="x" * 40,
            mfa_encryption_key="y" * 40,
            bootstrap_token="z" * 20,
            telegram_bot_token="123:abc",
            telegram_webhook_secret="good_secret-1",
            telegram_polling_enabled=True,
        )
        with pytest.raises(RuntimeError, match="development mode"):
            settings.validate_for_runtime()

    def test_polling_needs_a_token(self) -> None:
        settings = Settings(environment="dev", telegram_polling_enabled=True)
        with pytest.raises(RuntimeError, match="TELEGRAM_BOT_TOKEN"):
            settings.validate_for_runtime()

    def test_the_loop_deletes_the_webhook_before_polling(self) -> None:
        fake = FakeTelegram()

        async def scenario() -> None:
            stop = asyncio.Event()
            offsets: list[int | None] = []

            def tick(offset: int | None) -> int | None:
                offsets.append(offset)
                stop.set()
                return 99

            await run_telegram_polling(
                client=fake,  # type: ignore[arg-type]
                tick=tick,
                stop=stop,
                poll_timeout=0,
            )
            assert offsets == [None]

        asyncio.run(scenario())
        assert fake.deleted_webhooks == 1


class TestTelegramSettings:
    def test_httpx_request_logs_are_silenced_so_the_bot_token_never_leaks(self) -> None:
        import logging

        assert logging.getLogger("httpx").level >= logging.WARNING
        assert logging.getLogger("httpcore").level >= logging.WARNING

    def _base(self, **overrides: object) -> Settings:
        values: dict[str, object] = {
            "environment": "production",
            "jwt_secret": "x" * 40,
            "mfa_encryption_key": "y" * 40,
            "bootstrap_token": "z" * 20,
        }
        values.update(overrides)
        return Settings(**values)  # type: ignore[arg-type]

    def test_a_bot_outside_dev_needs_a_webhook_secret(self) -> None:
        settings = self._base(telegram_bot_token="123:abc")
        with pytest.raises(RuntimeError, match="TELEGRAM_WEBHOOK_SECRET"):
            settings.validate_for_runtime()

    def test_the_webhook_secret_uses_telegrams_charset(self) -> None:
        settings = self._base(telegram_webhook_secret="bad secret!")
        with pytest.raises(RuntimeError, match="TELEGRAM_WEBHOOK_SECRET"):
            settings.validate_for_runtime()

    def test_a_valid_configuration_passes(self) -> None:
        settings = self._base(telegram_bot_token="123:abc", telegram_webhook_secret="good_secret-1")
        settings.validate_for_runtime()
