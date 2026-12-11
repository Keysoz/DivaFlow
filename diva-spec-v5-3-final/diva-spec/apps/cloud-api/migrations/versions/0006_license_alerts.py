"""Licence expiry warning state (DEC-124).

Revision ID: 0006_license_alerts
Revises: 0005_document_alerts
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006_license_alerts"
down_revision: str | None = "0005_document_alerts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "license_alert_state",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("available", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("state", sa.String(length=32), nullable=False, server_default=""),
        sa.Column("days_left", sa.Integer(), nullable=True),
        sa.Column("expires_on", sa.String(length=16), nullable=True),
        sa.Column("customer", sa.String(length=140), nullable=False, server_default=""),
        sa.Column("edition", sa.String(length=32), nullable=False, server_default=""),
        sa.Column("last_alerted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )


def downgrade() -> None:
    op.drop_table("license_alert_state")
