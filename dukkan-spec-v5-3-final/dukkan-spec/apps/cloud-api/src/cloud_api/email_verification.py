"""Email-verification tokens for staff invites (PUB-01 hardening).

Tokens are high-entropy, single-use and expiring; only their SHA-256
hash is stored. Minting invalidates the user's earlier unused tokens.
Delivery: no SMTP is wired yet — the caller logs that a verification
email is queued (never the token) and the plaintext return value exists
for the internal/service caller and tests. Wiring a mailer is a
deployment step (SMTP settings), not a change to this contract.
"""

from __future__ import annotations

import hashlib
import logging
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from cloud_api.config import get_settings
from cloud_api.models import EmailVerificationToken, User

log = logging.getLogger("cloud_api.email_verification")


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_verification_token(db: Session, user: User) -> str:
    """Mint a token for ``user``; previous unused tokens are invalidated."""
    settings = get_settings()
    plaintext = secrets.token_urlsafe(32)
    now = datetime.now(UTC)
    db.execute(
        update(EmailVerificationToken)
        .where(
            EmailVerificationToken.user_id == user.id,
            EmailVerificationToken.used_at.is_(None),
        )
        .values(used_at=now)
    )
    db.add(
        EmailVerificationToken(
            user_id=user.id,
            token_hash=_hash(plaintext),
            expires_at=now + timedelta(hours=settings.email_verification_hours),
        )
    )
    db.flush()
    log.info("email verification queued for user id=%s", user.id)
    return plaintext


def verify_email_token(db: Session, token: str) -> User | None:
    """Consume ``token``; returns the verified user or None when invalid."""
    cleaned = (token or "").strip()
    if not cleaned:
        return None
    row = db.scalar(
        select(EmailVerificationToken).where(EmailVerificationToken.token_hash == _hash(cleaned))
    )
    if row is None or row.used_at is not None:
        return None
    expires_at = row.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    now = datetime.now(UTC)
    if expires_at < now:
        return None
    user = db.get(User, row.user_id)
    if user is None:
        return None
    row.used_at = now
    user.email_verified_at = now
    db.flush()
    return user
