"""Durable, atomic idempotency for write endpoints (M3/N4, DEC-176).

Two layers work together so a retry can never post twice and a failed
attempt never burns the token:

- a Redis lock serialises concurrent requests with the same token
  (``frappe.cache.lock``, same pattern as ``events._consume_override``),
- a durable ``Dukkan Idempotency Record`` row survives request timeouts and
  server restarts, so a retry after a crash replays the stored success
  instead of posting again.

Lifecycle for one write:

1. ``IdempotencyGuard(action, token)`` validates the token and takes the Redis
   lock. A lock already held means the same token is in flight -> raise.
2. The durable row is inserted with ``status="processing"`` and a unique
   ``token_hash``. A second insert with the same hash hits the unique index
   and is treated as a duplicate: if the existing row is ``success`` the
   stored result is replayed; if it is still ``processing`` the earlier
   request is in flight (or its server died after a mid-request commit), in
   which case the claim is reclaimed once it is older than the lock TTL.
3. The caller performs the operation inside ``with IdempotencyGuard(...)``.
4. ``guard.commit(result)`` marks the row ``success`` and stores the result
   JSON. Because the write is inside the same request transaction as the
   operation (Ops/party-pay post documents via ``insert``/``submit`` without
   an intermediate ``frappe.db.commit``), a failed operation rolls the claim
   back with it: the token is never consumed by a failure. ``guard.rollback``
   deletes the claim explicitly for defensive non-request context.
5. ``guard.release()`` releases the Redis lock. Inside an HTTP request the
   release is deferred to ``frappe.db.after_commit`` / ``after_rollback`` so
   the lock is held until the transaction actually ends; outside a request
   it releases immediately.

The durable row is written only after a successful operation, so a server
restart between claim and commit leaves no ``success`` row -> the retry
re-runs. A crash mid-transaction leaves no row at all (rolled back).

Tokens are validated (non-empty) and keyed by user + action + token, so two
users never collide and the same token for a different action is a distinct
record. Old records are purged by the daily scheduler job ``purge_expired``.
"""

from __future__ import annotations

import hashlib
import json
from datetime import timedelta
from typing import Any

import frappe
from frappe import _

IDEMPOTENCY_DOCTYPE = "Dukkan Idempotency Record"
# The Redis lock lifetime: long enough for any single request to finish.
LOCK_TTL_SECONDS = 120
# Records older than this are no longer useful for a client retry.
PURGE_AFTER_DAYS = 30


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
		["name", "status", "result", "creation"],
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
			f"dukkan_guard:idem:{action}:{self.token_hash}", timeout=ttl, blocking=False
		)
		self.replay: dict[str, Any] | None = None
		self._committed = False
		self._released = False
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
			if self._is_stale(existing):
				# A row left in "processing" after a mid-request commit (the
				# process died before finishing) is reclaimed once the lock TTL
				# has passed, so the token is never wedged forever.
				frappe.db.delete(IDEMPOTENCY_DOCTYPE, {"name": existing["name"], "status": "processing"})
			else:
				# status == "processing": another request owns this token.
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
		except (frappe.DuplicateEntryError, frappe.UniqueValidationError):
			# A concurrent request won the insert race. Frappe raises
			# UniqueValidationError for a unique field and DuplicateEntryError
			# for a primary-key collision; both mean "already claimed".
			frappe.throw(
				_("This operation is already in progress. Wait a moment and try again."),
				IdempotencyInProgress,
			)

	def _is_stale(self, row: dict[str, Any]) -> bool:
		created = row.get("creation")
		if not created:
			return False
		try:
			created_dt = frappe.utils.get_datetime(created)
			now = frappe.utils.now_datetime()
			if created_dt.tzinfo is not None and now.tzinfo is None:
				created_dt = created_dt.replace(tzinfo=None)
			elif created_dt.tzinfo is None and now.tzinfo is not None:
				now = now.replace(tzinfo=None)
			age = (now - created_dt).total_seconds()
		except (TypeError, ValueError):
			return False
		return age > max(self.ttl, 1)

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
		if self._released:
			return
		self._released = True
		try:
			self._lock.release()
		except Exception:
			# The lock may already have expired (TTL) or belong to no holder.
			pass

	def __exit__(self, exc_type, exc_value, traceback) -> None:
		if exc_type is not None and not self._committed:
			self.rollback()
			self.release()
			return
		if not self._committed and self.replay is None:
			# The caller returned without committing a result; leave the token
			# reusable rather than leaving a processing row behind.
			self.rollback()
		if getattr(getattr(frappe, "local", None), "request", None) is not None:
			# The request transaction has not committed yet: hold the lock
			# until after_commit / after_rollback so a retry cannot race it.
			frappe.db.after_commit.add(self.release)
			frappe.db.after_rollback.add(self.release)
		else:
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


def purge_expired(days: int = PURGE_AFTER_DAYS) -> int:
	"""Delete old idempotency records so the table stays bounded (daily job)."""
	cutoff = frappe.utils.now_datetime() - timedelta(days=max(int(days), 1))
	names = frappe.get_all(
		IDEMPOTENCY_DOCTYPE,
		filters={"creation": ["<", cutoff]},
		pluck="name",
		limit_page_length=5000,
	)
	if not names:
		return 0
	frappe.db.delete(IDEMPOTENCY_DOCTYPE, {"name": ["in", names]})
	return len(names)
