"""DEC-176 (M3/N4): durable idempotency guard contracts.

The guard must:
- take a Redis lock and a durable Dukkan Idempotency Record claim per
  (user, action, token), keyed by a SHA-256 token hash;
- replay a stored success result instead of re-running the operation;
- leave the token reusable when the operation fails (never burn it);
- release the lock on both paths.
"""

from __future__ import annotations

import importlib.util
import sys
import types
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
IDEMPOTENCY = ROOT / "apps/dukkan_guard/dukkan_guard/idempotency.py"
DOCTYPE_JSON = (
    ROOT
    / "apps/dukkan_guard/dukkan_guard/dukkan_guard"
    / "doctype/dukkan_idempotency_record/dukkan_idempotency_record.json"
)
OPS_API = ROOT / "apps/dukkan_guard/dukkan_guard/ops_api.py"
DESK_API = ROOT / "apps/dukkan_guard/dukkan_guard/desk_api.py"


def _source() -> str:
    return IDEMPOTENCY.read_text(encoding="utf-8")


def test_guard_exists_and_imports_cleanly() -> None:
    src = _source()
    assert "class IdempotencyGuard" in src
    assert "def commit" in src and "def rollback" in src and "def release" in src
    assert "from __future__ import annotations" in src
    # Constructor validates the token and takes the Redis lock up front.
    assert "frappe.cache.lock(" in src
    assert "blocking=False" in src


def test_durable_record_doctype_is_unique_and_internal() -> None:
    import json

    data = json.loads(DOCTYPE_JSON.read_text(encoding="utf-8"))
    assert data["name"] == "Dukkan Idempotency Record"
    fields = {field["fieldname"]: field for field in data["fields"]}
    assert fields["token_hash"]["unique"] == 1 and fields["token_hash"]["reqd"] == 1
    # Internal record: only System Manager can touch it; result never surfaces
    # through a UI.
    assert {perm["role"] for perm in data["permissions"]} == {"System Manager"}
    assert fields["status"]["options"].splitlines() == ["processing", "success", "failed"]


def test_token_hash_is_keyed_by_user_action_and_token() -> None:
    src = _source()
    assert 'raw = f"{user}|{action}|{token}"' in src
    assert "hashlib.sha256(raw).hexdigest()" in src


def test_all_ops_writes_and_party_pay_use_the_durable_guard() -> None:
    for path, needle in (
        (OPS_API, "with IdempotencyGuard("),
        (DESK_API, 'IdempotencyGuard("pay_party", request_token)'),
    ):
        src = path.read_text(encoding="utf-8")
        assert needle in src, path


def test_rollback_never_burns_a_failed_token() -> None:
    src = _source()
    # On failure the claim is deleted (status processing) so a retry can run.
    assert "frappe.db.delete" in src
    assert '"status": "processing"' in src
    assert "self._committed = True" in src
    # commit() flips the row to success and stores the JSON result for replay.
    assert '"status": "success"' in src
    assert "json.dumps(result, ensure_ascii=False)" in src


def test_lock_is_released_on_every_exit() -> None:
    src = _source()
    assert "def __exit__" in src
    assert "self.rollback()" in src
    assert "self.release()" in src
    assert "def release" in src
    # The lock has a TTL so a crashed holder cannot wedge a token forever.
    assert "ttl" in src


def test_review_hardening_contracts() -> None:
    src = _source()
    # Unique-field violations raise UniqueValidationError in Frappe; catch both.
    assert "frappe.UniqueValidationError" in src
    # Stale processing rows are reclaimed once the lock TTL has passed.
    assert "def _is_stale" in src
    assert "frappe.db.delete" in src
    # Releases are deferred to after_commit/after_rollback inside requests.
    assert "frappe.db.after_commit.add(self.release)" in src
    assert "frappe.db.after_rollback.add(self.release)" in src
    assert "def purge_expired" in src
    hooks = (ROOT / "apps/dukkan_guard/dukkan_guard/hooks.py").read_text(encoding="utf-8")
    assert "dukkan_guard.idempotency.purge_expired" in hooks
    # pay_party validates the amount/balance only after a replay check.
    desk = DESK_API.read_text(encoding="utf-8")
    func = desk[desk.index("def pay_party(") : desk.index("def _contact_links(")]
    assert func.index("if guard.replay:") < func.index("gross_total = _scoped_total(scoped)")


# --- Behavioural tests against an in-memory frappe stub --------------------


class _FakeLockManager:
    def __init__(self) -> None:
        self.held: set[str] = set()

    def lock(self, key: str, timeout: int = 0, blocking: bool = False) -> Any:
        manager = self

        class _Lock:
            def acquire(self, blocking: bool = False) -> bool:
                if key in manager.held:
                    return False
                manager.held.add(key)
                return True

            def release(self) -> None:
                manager.held.discard(key)

        return _Lock()


class _Callbacks:
    def __init__(self) -> None:
        self.items: list[Any] = []

    def add(self, fn: Any) -> None:
        self.items.append(fn)

    def run(self) -> None:
        while self.items:
            self.items.pop(0)()

    def reset(self) -> None:
        self.items.clear()


class _FakeDB:
    def __init__(self, fake: Any) -> None:
        self.fake = fake
        self.rows: list[dict[str, Any]] = []
        self.after_commit = _Callbacks()
        self.after_rollback = _Callbacks()

    def _matches(self, row: dict[str, Any], filters: dict[str, Any] | None) -> bool:
        for key, expected in (filters or {}).items():
            value = row.get(key)
            if isinstance(expected, list) and len(expected) == 2 and expected[0] in ("<", "in"):
                op, operand = expected
                if op == "<" and not (value < operand):
                    return False
                if op == "in" and value not in operand:
                    return False
            elif value != expected:
                return False
        return True

    def get_value(
        self,
        doctype: str,
        filters: dict[str, Any],
        fields: Any = "name",
        as_dict: bool = False,
        **kwargs: Any,
    ) -> Any:
        row = next((r for r in self.rows if self._matches(r, filters)), None)
        if not row:
            return None
        if isinstance(fields, str):
            return row.get(fields)
        values = [row.get(f) for f in fields]
        if as_dict:
            return dict(zip(fields, values, strict=False))
        return tuple(values)

    def set_value(self, doctype: str, filters: Any, updates: dict[str, Any]) -> None:
        target = filters if isinstance(filters, dict) else {"name": filters}
        for row in self.rows:
            if self._matches(row, target):
                row.update(updates)

    def delete(self, doctype: str, filters: dict[str, Any]) -> None:
        self.rows = [r for r in self.rows if not self._matches(r, filters)]

    def exists(self, doctype: str, filters: dict[str, Any]) -> bool:
        return any(self._matches(r, filters) for r in self.rows)

    def count(self, doctype: str, filters: dict[str, Any] | None = None) -> int:
        return sum(1 for r in self.rows if self._matches(r, filters))

    def insert(self, payload: dict[str, Any]) -> str:
        if payload.get("doctype") == "Dukkan Idempotency Record":
            if self.fake.raise_unique_on_insert:
                raise self.fake.UniqueValidationError("token_hash must be unique")
            if any(r.get("token_hash") == payload["token_hash"] for r in self.rows):
                raise self.fake.UniqueValidationError("token_hash must be unique")
        row = dict(payload)
        row.setdefault("name", payload.get("token_hash") or payload.get("dedupe_key") or "row")
        row.setdefault("creation", self.fake.now)
        self.rows.append(row)
        return str(row["name"])


class _FakeDoc:
    def __init__(self, fake: Any, payload: dict[str, Any]) -> None:
        self.fake = fake
        self.payload = dict(payload)

    def insert(self, ignore_permissions: bool = False) -> _FakeDoc:
        self.fake.db.insert(self.payload)
        return self


class _FakeModule(types.ModuleType):
    pass


def _load_idempotency(monkeypatch: Any) -> Any:
    fake = _FakeModule("frappe")
    fake.ValidationError = type("ValidationError", (Exception,), {})
    fake.DuplicateEntryError = type("DuplicateEntryError", (Exception,), {})
    fake.UniqueValidationError = type("UniqueValidationError", (Exception,), {})
    fake.now = datetime(2026, 12, 21, 12, 0, 0)
    fake.raise_unique_on_insert = False
    fake.session = types.SimpleNamespace(user="cashier@example.com")
    fake.local = types.SimpleNamespace(request=None)
    fake.cache = _FakeLockManager()
    fake.db = _FakeDB(fake)

    def throw(message: str, exc: type[Exception] | None = None) -> None:
        raise (exc or fake.ValidationError)(message)

    fake.throw = throw
    fake.get_doc = lambda payload: _FakeDoc(fake, payload)

    def get_datetime(value: Any) -> datetime:
        if isinstance(value, datetime):
            return value
        text = str(value).strip()
        for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
            try:
                return datetime.strptime(text[:26], fmt)
            except ValueError:
                continue
        raise ValueError(value)

    utils = types.ModuleType("frappe.utils")
    utils.get_datetime = get_datetime
    utils.now_datetime = lambda: fake.now
    fake.utils = utils
    fake.get_all = lambda doctype, filters=None, pluck=None, **kwargs: [
        r[pluck] for r in fake.db.rows if fake.db._matches(r, filters)
    ]
    fake._ = lambda text, *args: text

    monkeypatch.setitem(sys.modules, "frappe", fake)
    monkeypatch.setitem(sys.modules, "frappe.utils", utils)
    name = "dukkan_guard_idempotency_under_test"
    spec = importlib.util.spec_from_file_location(name, IDEMPOTENCY)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)
    module.fake = fake  # type: ignore[attr-defined]
    return module


def test_behaviour_commit_replays_and_releases(monkeypatch: Any) -> None:
    module = _load_idempotency(monkeypatch)
    fake = module.fake
    with module.IdempotencyGuard("pay", "tok-1") as guard:
        assert guard.replay is None
        guard.commit({"payment_entry": "PE-1"})
    assert not fake.cache.held  # no request context -> released immediately
    assert fake.db.rows[0]["status"] == "success"
    # Retry with the same token replays the stored result and adds no row.
    with module.IdempotencyGuard("pay", "tok-1") as guard:
        assert guard.replay == {"payment_entry": "PE-1"}
    assert len(fake.db.rows) == 1


def test_behaviour_failure_keeps_token_reusable(monkeypatch: Any) -> None:
    module = _load_idempotency(monkeypatch)
    fake = module.fake
    try:
        with module.IdempotencyGuard("pay", "tok-2"):
            raise RuntimeError("validation failed")
    except RuntimeError:
        pass
    assert fake.db.rows == []
    assert not fake.cache.held
    with module.IdempotencyGuard("pay", "tok-2") as guard:
        assert guard.replay is None
        guard.commit({"ok": True})
    assert len(fake.db.rows) == 1


def test_behaviour_stale_processing_claim_is_reclaimed(monkeypatch: Any) -> None:
    module = _load_idempotency(monkeypatch)
    fake = module.fake
    token_hash = module._token_hash(fake.session.user, "pay", "tok-3")
    fake.db.rows.append(
        {
            "name": "old",
            "token_hash": token_hash,
            "action": "pay",
            "user": fake.session.user,
            "status": "processing",
            "result": "",
            "creation": fake.now - timedelta(minutes=10),
        }
    )
    with module.IdempotencyGuard("pay", "tok-3") as guard:
        assert guard.replay is None
        guard.commit({"ok": 3})
    assert len(fake.db.rows) == 1 and fake.db.rows[0]["status"] == "success"


def test_behaviour_fresh_processing_claim_blocks_and_duplicate_is_in_progress(
    monkeypatch: Any,
) -> None:
    module = _load_idempotency(monkeypatch)
    fake = module.fake
    token_hash = module._token_hash(fake.session.user, "pay", "tok-4")
    fake.db.rows.append(
        {
            "name": "fresh",
            "token_hash": token_hash,
            "action": "pay",
            "user": fake.session.user,
            "status": "processing",
            "result": "",
            "creation": fake.now,
        }
    )
    try:
        with module.IdempotencyGuard("pay", "tok-4"):
            raise AssertionError("should not enter")
    except module.IdempotencyInProgress:
        pass
    assert not fake.cache.held  # __enter__ releases on failure

    # Simulate a concurrent insert race: no visible row, unique violation on insert.
    fake.raise_unique_on_insert = True
    try:
        with module.IdempotencyGuard("pay", "tok-5"):
            raise AssertionError("should not enter")
    except module.IdempotencyInProgress:
        pass
    fake.raise_unique_on_insert = False


def test_behaviour_request_lock_is_held_until_commit(monkeypatch: Any) -> None:
    module = _load_idempotency(monkeypatch)
    fake = module.fake
    fake.local.request = object()
    with module.IdempotencyGuard("pay", "tok-6") as guard:
        guard.commit({"ok": 6})
    assert fake.cache.held  # still held while the request transaction is open
    fake.db.after_commit.run()
    assert not fake.cache.held


def test_behaviour_purge_expired_keeps_recent_records(monkeypatch: Any) -> None:
    module = _load_idempotency(monkeypatch)
    fake = module.fake
    fake.db.rows = [
        {"name": "old", "creation": fake.now - timedelta(days=31)},
        {"name": "recent", "creation": fake.now - timedelta(days=2)},
    ]
    removed = module.purge_expired(days=30)
    assert removed == 1
    assert [r["name"] for r in fake.db.rows] == ["recent"]
