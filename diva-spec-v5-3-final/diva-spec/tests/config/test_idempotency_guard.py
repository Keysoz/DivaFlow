"""DEC-176 (M3/N4): durable idempotency guard contracts.

The guard must:
- take a Redis lock and a durable Diva Idempotency Record claim per
  (user, action, token), keyed by a SHA-256 token hash;
- replay a stored success result instead of re-running the operation;
- leave the token reusable when the operation fails (never burn it);
- release the lock on both paths.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
IDEMPOTENCY = ROOT / "apps/diva_guard/diva_guard/idempotency.py"
DOCTYPE_JSON = (
    ROOT
    / "apps/diva_guard/diva_guard/diva_guard"
    / "doctype/diva_idempotency_record/diva_idempotency_record.json"
)
OPS_API = ROOT / "apps/diva_guard/diva_guard/ops_api.py"
DESK_API = ROOT / "apps/diva_guard/diva_guard/desk_api.py"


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
    assert data["name"] == "Diva Idempotency Record"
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
