"""Catalog sync and link watchdog tests (TASK-PUB-02)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from cloud_api.catalog import reconcile_catalog, sync_catalog, sync_tick
from cloud_api.gateway import GatewayClient, GatewayError, get_gateway_client
from cloud_api.link import record_link_health
from cloud_api.models import AuditLog, CatalogItem, CatalogState, LinkState, User
from cloud_api.schemas import GatewayChangesPage, GatewayHealthResponse, GatewayItem
from cloud_api.security import create_access_token

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)


def _item(code: str, name: str = "", modified: str = "2026-12-06 10:00:00.000000") -> GatewayItem:
    return GatewayItem(
        item_code=code,
        item_name=name or code,
        item_group="Accessories",
        stock_uom="Nos",
        is_stock_item=True,
        description=f"{code} description",
        modified=modified,
    )


def _page(
    items: list[GatewayItem],
    *,
    cursor: str | None,
    full: bool,
    has_more: bool = False,
) -> GatewayChangesPage:
    return GatewayChangesPage(items=items, cursor=cursor, full=full, has_more=has_more)


class FakeGateway:
    def __init__(
        self,
        *,
        healthy: bool = True,
        delta: list[GatewayChangesPage] | None = None,
        full: list[GatewayChangesPage] | None = None,
    ) -> None:
        self.healthy = healthy
        self.delta = delta or []
        self.full = full or []
        self.delta_calls: list[tuple[str | None, int]] = []
        self.full_calls: list[tuple[int, int]] = []

    def health(self) -> GatewayHealthResponse:
        if not self.healthy:
            raise GatewayError("store gateway is unreachable")
        return GatewayHealthResponse()

    def changes(
        self,
        *,
        cursor: str | None = None,
        full: bool = False,
        offset: int = 0,
        limit: int = 200,
    ) -> GatewayChangesPage:
        if full:
            self.full_calls.append((offset, limit))
            return self.full[len(self.full_calls) - 1]
        self.delta_calls.append((cursor, limit))
        return self.delta[len(self.delta_calls) - 1]


def _seed_cache(db: Session, code: str, *, name: str = "", modified: str = "old") -> CatalogItem:
    row = CatalogItem(item_code=code, item_name=name or code, modified=modified)
    db.add(row)
    db.commit()
    return row


class TestLinkState:
    def test_opens_after_three_failures_and_closes_after_three_successes(
        self, db_session: Session
    ) -> None:
        states = [
            record_link_health(db_session, healthy=False, now=NOW).state,
            record_link_health(db_session, healthy=False, now=NOW).state,
            record_link_health(db_session, healthy=False, now=NOW).state,
        ]
        assert states == ["unknown", "unknown", "store_offline"]
        row = db_session.get(LinkState, 1)
        assert row is not None
        assert row.consecutive_failures == 3
        assert row.last_failure_at is not None

        states = [
            record_link_health(db_session, healthy=True, now=NOW).state,
            record_link_health(db_session, healthy=True, now=NOW).state,
            record_link_health(db_session, healthy=True, now=NOW).state,
        ]
        assert states == ["store_offline", "store_offline", "store_online"]
        assert row.consecutive_successes == 3
        assert row.last_success_at is not None

        actions = [entry.action for entry in db_session.scalars(select(AuditLog)).all()]
        assert actions.count("store.link_closed") == 1
        assert actions.count("store.link_opened") == 1

    def test_a_healthy_signal_resets_failures(self, db_session: Session) -> None:
        record_link_health(db_session, healthy=False, now=NOW)
        record_link_health(db_session, healthy=False, now=NOW)
        row = record_link_health(db_session, healthy=True, now=NOW)
        assert row.state == "unknown"
        assert row.consecutive_failures == 0
        assert row.consecutive_successes == 1


class TestDeltaSync:
    def test_upserts_changed_items_and_advances_the_cursor(self, db_session: Session) -> None:
        _seed_cache(db_session, "A")
        db_session.add(CatalogState(id=1, cursor="2026-12-06 09:00:00.000000"))
        db_session.commit()
        gateway = FakeGateway(
            delta=[
                _page(
                    [
                        _item("A", "A renamed", "2026-12-06 11:00:00.000000"),
                        _item("B", "New", "2026-12-06 12:00:00.000000"),
                    ],
                    cursor="2026-12-06 12:00:00.000000",
                    full=False,
                )
            ]
        )

        result = sync_catalog(db_session, gateway, now=NOW)

        assert (result.created, result.updated, result.pages) == (1, 1, 1)
        assert result.cursor == "2026-12-06 12:00:00.000000"
        state = db_session.get(CatalogState, 1)
        assert state is not None
        assert state.cursor == "2026-12-06 12:00:00.000000"
        assert state.item_count == 2
        item_a = db_session.scalar(select(CatalogItem).where(CatalogItem.item_code == "A"))
        assert item_a is not None
        assert item_a.item_name == "A renamed"
        assert gateway.delta_calls == [("2026-12-06 09:00:00.000000", 200)]

    def test_pages_until_the_store_has_no_more(self, db_session: Session) -> None:
        gateway = FakeGateway(
            delta=[
                _page(
                    [_item("A", modified="2026-12-06 10:00:00.000000")],
                    cursor="2026-12-06 10:00:00.000000",
                    full=False,
                    has_more=True,
                ),
                _page(
                    [_item("B", modified="2026-12-06 11:00:00.000000")],
                    cursor="2026-12-06 11:00:00.000000",
                    full=False,
                ),
            ]
        )

        result = sync_catalog(db_session, gateway, now=NOW)

        assert result.pages == 2
        assert result.created == 2
        assert result.cursor == "2026-12-06 11:00:00.000000"
        assert gateway.delta_calls == [
            (None, 200),
            ("2026-12-06 10:00:00.000000", 200),
        ]


class TestReconcile:
    def test_removes_items_the_store_no_longer_has(self, db_session: Session) -> None:
        _seed_cache(db_session, "A", name="stale")
        _seed_cache(db_session, "B", name="old name")
        gateway = FakeGateway(
            full=[
                _page(
                    [_item("B", "new name", "2026-12-06 11:00:00.000000")],
                    cursor="2026-12-06 11:00:00.000000",
                    full=True,
                    has_more=True,
                ),
                _page(
                    [_item("C", "added", "2026-12-06 12:00:00.000000")],
                    cursor="2026-12-06 12:00:00.000000",
                    full=True,
                ),
            ]
        )

        result = reconcile_catalog(db_session, gateway, now=NOW)

        assert (result.created, result.updated, result.deleted, result.pages) == (1, 1, 1, 2)
        codes = {row.item_code for row in db_session.scalars(select(CatalogItem)).all()}
        assert codes == {"B", "C"}
        item_b = db_session.scalar(select(CatalogItem).where(CatalogItem.item_code == "B"))
        assert item_b is not None
        assert item_b.item_name == "new name"
        state = db_session.get(CatalogState, 1)
        assert state is not None
        assert state.item_count == 2
        assert state.cursor == "2026-12-06 12:00:00.000000"
        assert state.last_full_at is not None
        assert gateway.full_calls == [(0, 200), (1, 200)]

    def test_an_empty_store_clears_the_cache(self, db_session: Session) -> None:
        _seed_cache(db_session, "A")
        gateway = FakeGateway(full=[_page([], cursor=None, full=True)])

        result = reconcile_catalog(db_session, gateway, now=NOW)

        assert result.deleted == 1
        assert db_session.scalars(select(CatalogItem)).all() == []


class TestSyncTick:
    def test_skips_catalog_while_the_link_is_down(self, db_session: Session) -> None:
        gateway = FakeGateway(healthy=False)

        for _ in range(3):
            link, delta, reconcile = sync_tick(db_session, gateway, now=NOW)

        assert link.state == "store_offline"
        assert delta is None and reconcile is None
        assert gateway.full_calls == [] and gateway.delta_calls == []

    def test_first_online_tick_reconciles_then_deltas(self, db_session: Session) -> None:
        gateway = FakeGateway(
            delta=[_page([], cursor="2026-12-06 12:00:00.000000", full=False)],
            full=[
                _page(
                    [_item("A", modified="2026-12-06 10:00:00.000000")],
                    cursor="2026-12-06 10:00:00.000000",
                    full=True,
                )
            ],
        )

        for _ in range(3):
            link, delta, reconcile = sync_tick(db_session, gateway, now=NOW)
        assert link.state == "store_online"
        assert reconcile is not None and reconcile.full is True
        assert delta is None

        link, delta, reconcile = sync_tick(db_session, gateway, now=NOW + timedelta(seconds=15))
        assert link.state == "store_online"
        assert reconcile is None
        assert delta is not None and delta.full is False

    def test_reconciles_again_after_the_configured_interval(self, db_session: Session) -> None:
        gateway = FakeGateway(
            delta=[_page([], cursor=None, full=False)],
            full=[
                _page([_item("A")], cursor="2026-12-06 10:00:00.000000", full=True),
                _page([_item("A")], cursor="2026-12-06 10:00:00.000000", full=True),
            ],
        )
        db_session.add(
            CatalogState(
                id=1,
                cursor="2026-12-06 10:00:00.000000",
                last_full_at=NOW - timedelta(hours=25),
            )
        )
        db_session.add(LinkState(id=1, state="store_online", consecutive_successes=3))
        db_session.commit()

        _, delta, reconcile = sync_tick(db_session, gateway, now=NOW)

        assert reconcile is not None
        assert delta is None


def _owner_headers(db: Session) -> dict[str, str]:
    user = User(
        email="owner@dukkan.example.com",
        password_hash="x",
        role="owner",
        mfa_enabled=True,
    )
    db.add(user)
    db.commit()
    token = create_access_token(user.id, user.email, user.role)
    return {"Authorization": f"Bearer {token}"}


class TestAdminEndpoints:
    def test_requires_authentication(self, client: TestClient) -> None:
        assert client.get("/admin/link").status_code == 401

    def test_staff_cannot_read_the_link(self, client: TestClient, db_session: Session) -> None:
        user = User(email="staff@dukkan.example.com", password_hash="x", role="staff")
        db_session.add(user)
        db_session.commit()
        headers = {"Authorization": f"Bearer {create_access_token(user.id, user.email, user.role)}"}
        assert client.get("/admin/link", headers=headers).status_code == 403

    def test_owner_can_check_the_link_and_browse_the_cache(
        self, client: TestClient, db_session: Session
    ) -> None:
        headers = _owner_headers(db_session)
        gateway = FakeGateway(
            full=[
                _page(
                    [_item("A"), _item("B", modified="2026-12-06 11:00:00.000000")],
                    cursor="2026-12-06 11:00:00.000000",
                    full=True,
                )
            ],
            delta=[_page([], cursor="2026-12-06 11:00:00.000000", full=False)],
        )
        client.app.dependency_overrides[get_gateway_client] = lambda: gateway

        try:
            link = client.get("/admin/link", headers=headers)
            assert link.status_code == 200
            assert link.json()["state"] == "unknown"

            for _ in range(3):
                checked = client.post("/admin/link/check", headers=headers)
            assert checked.status_code == 200
            assert checked.json()["state"] == "store_online"

            reconciled = client.post("/admin/catalog/reconcile", headers=headers)
            assert reconciled.status_code == 200
            assert reconciled.json()["created"] == 2

            items = client.get("/admin/catalog/items", headers=headers)
            assert items.status_code == 200
            assert [item["item_code"] for item in items.json()] == ["A", "B"]

            state = client.get("/admin/catalog/state", headers=headers)
            assert state.status_code == 200
            assert state.json()["item_count"] == 2

            synced = client.post("/admin/catalog/sync", headers=headers)
            assert synced.status_code == 200
            assert synced.json()["full"] is False
        finally:
            client.app.dependency_overrides.pop(get_gateway_client, None)


def test_watchdog_requires_a_gateway_url() -> None:
    from cloud_api.config import Settings

    with pytest.raises(RuntimeError, match="STORE_GATEWAY_URL"):
        Settings(link_watchdog_enabled=True).validate_for_runtime()


class TestGatewayClient:
    def test_health_and_changes_use_the_service_token(self) -> None:
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            if request.url.path == "/gateway/health":
                return httpx.Response(200, json={"status": "ok", "service": "dukkan-local-api"})
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "item_code": "A",
                            "item_name": "A",
                            "item_group": "",
                            "stock_uom": "Nos",
                            "is_stock_item": True,
                            "has_batch_no": False,
                            "has_serial_no": False,
                            "description": "",
                            "image": None,
                            "modified": "2026-12-06 10:00:00.000000",
                        }
                    ],
                    "cursor": "2026-12-06 10:00:00.000000",
                    "full": False,
                    "has_more": False,
                },
            )

        with GatewayClient(
            "http://store.local:8000",
            "service-token",
            transport=httpx.MockTransport(handler),
        ) as client:
            assert client.health().status == "ok"
            page = client.changes(cursor="2026-12-06 09:00:00.000000", limit=50)

        assert page.items[0].item_code == "A"
        assert seen[0].headers["Authorization"] == "Bearer service-token"
        assert seen[1].url.params["cursor"] == "2026-12-06 09:00:00.000000"
        assert seen[1].url.params["limit"] == "50"

    def test_a_failed_call_raises_gateway_error(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(503, json={"detail": "down"})

        with (
            GatewayClient(
                "http://store.local:8000", "token", transport=httpx.MockTransport(handler)
            ) as client,
            pytest.raises(GatewayError),
        ):
            client.health()

    def test_missing_base_url_is_rejected(self) -> None:
        with pytest.raises(GatewayError):
            GatewayClient("", "token")
