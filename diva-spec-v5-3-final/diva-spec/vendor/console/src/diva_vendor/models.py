"""SQLAlchemy models for the vendor ledger (VEN-01).

The ledger is intentionally append-only for licenses: a renewal or a reissue
creates a new row and marks the previous one ``superseded_by``, so the console
never loses the key that a customer may still be using.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    """UTC now without tzinfo, which SQLite stores predictably."""
    return datetime.now(UTC).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class Customer(Base):
    __tablename__ = "customers"

    id: Mapped[int] = mapped_column(primary_key=True)
    name_ar: Mapped[str] = mapped_column(String(200), default="")
    name_en: Mapped[str] = mapped_column(String(200), default="")
    phone: Mapped[str] = mapped_column(String(50), default="")
    email: Mapped[str] = mapped_column(String(200), default="")
    tax_id: Mapped[str] = mapped_column(String(50), default="")
    address: Mapped[str] = mapped_column(Text, default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    installations: Mapped[list[Installation]] = relationship(
        back_populates="customer", cascade="all, delete-orphan", order_by="Installation.id"
    )
    payments: Mapped[list[Payment]] = relationship(
        back_populates="customer", cascade="all, delete-orphan", order_by="Payment.id"
    )

    @property
    def display_name(self) -> str:
        return self.name_ar.strip() or self.name_en.strip() or f"#{self.id}"


class Installation(Base):
    __tablename__ = "installations"

    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    installation_id: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    label: Mapped[str] = mapped_column(String(200), default="")
    site_url: Mapped[str] = mapped_column(String(300), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    customer: Mapped[Customer] = relationship(back_populates="installations")
    licenses: Mapped[list[License]] = relationship(
        back_populates="installation", cascade="all, delete-orphan"
    )

    @property
    def display_name(self) -> str:
        return self.label.strip() or self.installation_id


class License(Base):
    __tablename__ = "licenses"

    id: Mapped[int] = mapped_column(primary_key=True)
    installation_pk: Mapped[int] = mapped_column(ForeignKey("installations.id"), index=True)
    installation_id: Mapped[str] = mapped_column(String(128), index=True)
    license_id: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    customer_name: Mapped[str] = mapped_column(String(200), default="")
    edition: Mapped[str] = mapped_column(String(20))
    issued: Mapped[date] = mapped_column(Date)
    until: Mapped[date] = mapped_column(Date, index=True)
    lifetime: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    grace_days: Mapped[int] = mapped_column(Integer, default=14)
    users: Mapped[int] = mapped_column(Integer, default=0)
    branches: Mapped[int] = mapped_column(Integer, default=0)
    terminals: Mapped[int] = mapped_column(Integer, default=0)
    features: Mapped[str] = mapped_column(String(300), default="")
    key_text: Mapped[str] = mapped_column(Text)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    superseded_by: Mapped[int | None] = mapped_column(
        ForeignKey("licenses.id"), nullable=True, default=None
    )

    installation: Mapped[Installation] = relationship(back_populates="licenses")

    @property
    def feature_list(self) -> list[str]:
        return [item for item in self.features.split(",") if item]

    @property
    def is_current(self) -> bool:
        return self.superseded_by is None

    def state(self, today: date) -> str:
        if self.superseded_by is not None:
            return "superseded"
        if self.lifetime:
            return "active"
        if today <= self.until:
            return "active"
        if today <= self.until + timedelta(days=self.grace_days):
            return "grace"
        return "expired"


class Payment(Base):
    __tablename__ = "payments"

    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    license_pk: Mapped[int | None] = mapped_column(
        ForeignKey("licenses.id"), nullable=True, default=None
    )
    amount_minor: Mapped[int] = mapped_column(Integer)
    method: Mapped[str] = mapped_column(String(30))
    reference: Mapped[str] = mapped_column(String(100), default="")
    paid_on: Mapped[date] = mapped_column(Date)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    customer: Mapped[Customer] = relationship(back_populates="payments")
    license: Mapped[License | None] = relationship()


class Event(Base):
    __tablename__ = "events"

    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    action: Mapped[str] = mapped_column(String(40))
    subject: Mapped[str] = mapped_column(String(200), default="")
    detail: Mapped[str] = mapped_column(Text, default="")
