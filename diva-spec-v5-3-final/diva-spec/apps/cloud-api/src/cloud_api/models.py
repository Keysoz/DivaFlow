"""Cloud API data model (TASK-PUB-01): users, MFA, refresh tokens, audit log."""

from datetime import UTC, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from cloud_api.db import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        Index(
            "uq_users_single_owner",
            "role",
            unique=True,
            postgresql_where=text("role = 'owner'"),
            sqlite_where=text("role = 'owner'"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(32), default="staff", index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    mfa_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    totp_secret_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    recovery_codes_hashed: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    email_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    @property
    def email_verified(self) -> bool:
        return self.email_verified_at is not None

    refresh_tokens: Mapped[list["RefreshToken"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )



class EmailVerificationToken(Base):
    """Single-use, expiring email-verification tokens (hashed at rest)."""

    __tablename__ = "email_verification_tokens"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

class RefreshToken(Base):
    __tablename__ = "refresh_tokens"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    user: Mapped[User] = relationship(back_populates="refresh_tokens")


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    actor: Mapped[str | None] = mapped_column(String(320), index=True, nullable=True)
    action: Mapped[str] = mapped_column(String(64), index=True)
    target: Mapped[str | None] = mapped_column(String(320), nullable=True)
    result: Mapped[str] = mapped_column(String(32), default="ok")
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CatalogItem(Base):
    """Read-only cloud copy of one active ERPNext item (TASK-PUB-02).

    Every price, stock and order check that matters is still revalidated
    through the gateway; this cache only serves browsing, search and AI answers.
    """

    __tablename__ = "catalog_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    item_code: Mapped[str] = mapped_column(String(140), unique=True, index=True)
    item_name: Mapped[str] = mapped_column(String(255), default="")
    item_group: Mapped[str] = mapped_column(String(140), default="")
    stock_uom: Mapped[str] = mapped_column(String(32), default="Nos")
    is_stock_item: Mapped[bool] = mapped_column(Boolean, default=True)
    has_batch_no: Mapped[bool] = mapped_column(Boolean, default=False)
    has_serial_no: Mapped[bool] = mapped_column(Boolean, default=False)
    description: Mapped[str] = mapped_column(Text, default="")
    image: Mapped[str | None] = mapped_column(String(500), nullable=True)
    modified: Mapped[str | None] = mapped_column(String(64), nullable=True)
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CatalogState(Base):
    """Singleton cursor for the catalog feed (TASK-PUB-02)."""

    __tablename__ = "catalog_state"

    id: Mapped[int] = mapped_column(primary_key=True, default=1)
    cursor: Mapped[str | None] = mapped_column(String(64), nullable=True)
    item_count: Mapped[int] = mapped_column(Integer, default=0)
    last_delta_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_full_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class LinkState(Base):
    """Singleton health of the WireGuard link to the store (TASK-PUB-02, DEC-06)."""

    __tablename__ = "link_state"

    id: Mapped[int] = mapped_column(primary_key=True, default=1)
    state: Mapped[str] = mapped_column(String(32), default="unknown")
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0)
    consecutive_successes: Mapped[int] = mapped_column(Integer, default=0)
    last_check_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_failure_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class StockAlert(Base):
    """Current low-stock state per item×warehouse, for alert cadence (ENH-I-02).

    The row is the last known state, not a log: the state machine in
    ``rules_engine.low_stock`` decides whether a new Telegram alert is due, and
    ``last_alerted_at`` records when one actually left.
    """

    __tablename__ = "stock_alerts"
    __table_args__ = (UniqueConstraint("item_code", "warehouse", name="uq_stock_alert_item_wh"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    item_code: Mapped[str] = mapped_column(String(140), index=True)
    item_name: Mapped[str] = mapped_column(String(140), default="")
    warehouse: Mapped[str] = mapped_column(String(140), index=True)
    stock_uom: Mapped[str] = mapped_column(String(32), default="Nos")
    state: Mapped[str] = mapped_column(String(16), default="low")
    qty: Mapped[str] = mapped_column(String(32), default="0")
    threshold: Mapped[str] = mapped_column(String(32), default="0")
    last_alerted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class DocumentAlert(Base):
    """One large document already reported to the owner (DEC-123).

    The row is a dedupe key, not a log of every submitted invoice: only
    documents above the store's threshold are stored, and ``(doctype, name)`` is
    unique so a re-poll can never alert twice. ``alerted_at`` records when the
    message actually left.
    """

    __tablename__ = "document_alerts"
    __table_args__ = (UniqueConstraint("doctype", "name", name="uq_document_alert_doc"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    doctype: Mapped[str] = mapped_column(String(64), index=True)
    name: Mapped[str] = mapped_column(String(140), index=True)
    party: Mapped[str] = mapped_column(String(140), default="")
    party_name: Mapped[str] = mapped_column(String(140), default="")
    total: Mapped[str] = mapped_column(String(32), default="0")
    currency: Mapped[str] = mapped_column(String(8), default="EGP")
    posting_date: Mapped[str] = mapped_column(String(16), default="")
    posting_time: Mapped[str] = mapped_column(String(16), default="")
    modified: Mapped[str] = mapped_column(String(64), default="")
    alerted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AlertCursor(Base):
    """Named feed cursor, e.g. the last large-document ``modified`` stamp (DEC-123)."""

    __tablename__ = "alert_cursors"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    cursor: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class LicenseAlertState(Base):
    """Last licence snapshot and warning time (DEC-124), a singleton.

    The row is state, not a log: it lets the cloud warn inside the 30-day window
    at most once a week, and reset the clock when the expiry date changes
    because the owner renewed.
    """

    __tablename__ = "license_alert_state"

    id: Mapped[int] = mapped_column(primary_key=True, default=1)
    available: Mapped[bool] = mapped_column(Boolean, default=True)
    state: Mapped[str] = mapped_column(String(32), default="")
    days_left: Mapped[int | None] = mapped_column(Integer, nullable=True)
    expires_on: Mapped[str | None] = mapped_column(String(16), nullable=True)
    customer: Mapped[str] = mapped_column(String(140), default="")
    edition: Mapped[str] = mapped_column(String(32), default="")
    last_alerted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class DailySummaryState(Base):
    """The last daily summary that left, a singleton (DEC-126).

    ``business_date`` is the Cairo trading date, so a restart after 21:00 does
    not send the same day twice and a failed send can be retried.
    """

    __tablename__ = "daily_summary_state"

    id: Mapped[int] = mapped_column(primary_key=True, default=1)
    business_date: Mapped[str] = mapped_column(String(16), default="")
    currency: Mapped[str] = mapped_column(String(8), default="")
    sales_total: Mapped[str] = mapped_column(String(32), default="0")
    invoice_count: Mapped[int] = mapped_column(Integer, default=0)
    return_count: Mapped[int] = mapped_column(Integer, default=0)
    cash_collected: Mapped[str] = mapped_column(String(32), default="0")
    low_stock_count: Mapped[int] = mapped_column(Integer, default=0)
    out_of_stock_count: Mapped[int] = mapped_column(Integer, default=0)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class TelegramUser(Base):
    """A Telegram account linked to one cloud user (TASK-PUB-03).

    Telegram users are never auto-provisioned: the owner links an id to an
    existing user, and that user's role decides which commands run.
    """

    __tablename__ = "telegram_users"

    id: Mapped[int] = mapped_column(primary_key=True)
    telegram_user_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True)
    username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    language: Mapped[str] = mapped_column(String(8), default="ar")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    user: Mapped[User] = relationship()


class TelegramUpdateLog(Base):
    """One processed update id, so Telegram retries never run a command twice."""

    __tablename__ = "telegram_updates"

    id: Mapped[int] = mapped_column(primary_key=True)
    update_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True)
    status: Mapped[str] = mapped_column(String(32), default="handled")
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
