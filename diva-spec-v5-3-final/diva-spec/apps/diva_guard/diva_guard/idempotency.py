"""Durable, atomic idempotency for write endpoints (M3/N4, DEC-176).

Two layers work together so a retry can never post twice and a failed
attempt never burns the token:

- a Redis lock serialises concurrent requests with the same token
  (``frappe.cache.lock``, same pattern as ``events._consume_override``),
- a durable ``Diva Idempotency Record`` row survives request timeouts and
  server restarts, so a retry after a crash replays the stored success
  instead of posting again.

Lifecycle for one write:

1. ``acquire(action, token)`` validates the token and takes the Redis lock.
   A lock already held means the same token is in flight -> raise.
2. The durable row is inserted with ``status="processing"`` and a unique
   ``token_hash``. A second insert with the same hash hits the unique index
   and is treated as a duplicate: if the existing row is ``success`` the
   stored result is replayed; if it is still ``processing`` the earlier
   request is in flight (or its server died before the request committed, in
   which case the transaction rolled back and the claim disappears).
3. The caller performs the operation inside ``with IdempotencyGuard(...)``.
4. ``guard.commit(result)`` marks the row ``success`` and stores the result
   JSON. Because the write is inside the same request transaction as the
   operation (Ops/party-pay post documents via ``insert``/``submit`` without
   an intermediate ``frappe.db.commit``), a failed operation rolls the claim
   back with it: the token is never consumed by a failure. ``guard.rollback``
   deletes the claim explicitly for defensive non-request context.
5. ``guard.release()`` always releases the Redis lock.

The durable row is written only after a successful operation, so a server
restart between claim and commit leaves no ``success`` row -> the retry
re-runs. A crash mid-transaction leaves no row at all (rolled back).

Tokens are validated (non-empty) and keyed by user + action + token, so two
users never collide and the same token for a different action is a distinct
record.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

import frappe
from frappe import _

IDEMPOTENCY_DOCTYPE = "Diva Idempotency Record"
# The Redis lock lifetime: long enough for any single request to finish.
LOCK_TTL_SECONDS = 120


class IdempotencyError(frappe.ValidationError):
	pass


class IdempotencyInProgress(IdempotencyError):
	pass


def _token_hash(user: str, action: str, token: str) -> str:
	raw = f"{user}|{action}|{token}".encode()
	return hashlib.sha256(raw).hexdigest()


def _row_for(token_hash: str) -> dict[str, Any] | None:
	row = frappe.db.get_value(
		IDEMPOTENCY_DOCTYPE,
		{"token_hash": token_hash},
		["name", "status", "result"],
		as_dict=True,
	)
	return dict(row) if row else None


class IdempotencyGuard:
	"""Context manager that claims and commits one idempotent write.

	Example::

	    with IdempotencyGuard("receive", request_token) as guard:
	        if guard.replay:
	            return guard.replay
	        ... post the document ...
	        guard.commit({"purchase_invoice": invoice.name})
	"""

	def __init__(self, action: str, token: str | None = None, *, ttl: int = LOCK_TTL_SECONDS) -> None:
		token = (token or "").strip()
		if not token:
			frappe.throw(_("An operation token is required"), IdempotencyError)
		self.action = action
		self.token = token
		self.ttl = ttl
		self.user = str(frappe.session.user or "")
		self.token_hash = _token_hash(self.user, action, token)
		self._lock = frappe.cache.lock(
			f"diva_guard:idem:{action}:{self.token_hash}", timeout=ttl, blocking=False
		)
		self.replay: dict[str, Any] | None = None
		self._committed = False
		if not self._lock.acquire(blocking=False):
			frappe.throw(
				_("This operation is already in progress. Wait a moment and try again."),
				IdempotencyInProgress,
			)

	def __enter__(self) -> "IdempotencyGuard":
		try:
			self._claim()
		except Exception:
			self.release()
			raise
		return self

	def _claim(self) -> None:
		"""Claim the durable row, or replay the stored success."""
		existing = _row_for(self.token_hash)
		if existing:
			if existing["status"] == "success":
				self.replay = self._decode(existing["result"])
				return
			# status == "processing": another request (or an in-flight retry)
			# owns this token.
			frappe.throw(
				_("This operation is already in progress. Wait a moment and try again."),
				IdempotencyInProgress,
			)
		try:
			frappe.get_doc(
				{
					"doctype": IDEMPOTENCY_DOCTYPE,
					"token_hash": self.token_hash,
					"action": self.action,
					"user": self.user,
					"status": "processing",
				}
			).insert(ignore_permissions=True)
		except frappe.DuplicateEntryError:
			# A concurrent request won the insert race.
			frappe.throw(
				_("This operation is already in progress. Wait a moment and try again."),
				IdempotencyInProgress,
			)

	def commit(self, result: dict[str, Any]) -> None:
		"""Mark the operation successful and store its result for replay."""
		self._committed = True
		frappe.db.set_value(
			IDEMPOTENCY_DOCTYPE,
			{"token_hash": self.token_hash},
			{"status": "success", "result": json.dumps(result, ensure_ascii=False)},
		)

	def rollback(self) -> None:
		"""Delete the claim so the token stays reusable (never burn on failure)."""
		if not self._committed:
			frappe.db.delete(IDEMPOTENCY_DOCTYPE, {"token_hash": self.token_hash, "status": "processing"})

	def release(self) -> None:
		try:
			self._lock.release()
		except Exception:
			# The lock may already have expired (TTL) or belong to no holder.
			pass

	def __exit__(self, exc_type, exc_value, traceback) -> None:
		if exc_type is not None and not self._committed:
			self.rollback()
		self.release()

	@staticmethod
	def _decode(raw: str | None) -> dict[str, Any]:
		if not raw:
			return {}
		try:
			parsed = json.loads(raw)
		except (TypeError, ValueError):
			return {}
		return parsed if isinstance(parsed, dict) else {}
