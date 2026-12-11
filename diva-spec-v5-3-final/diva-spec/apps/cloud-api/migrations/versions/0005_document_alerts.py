"""Large-document alerts: reported-document dedupe and the feed cursor (DEC-123).

Revision ID: 0005_document_alerts
Revises: 0004_stock_alerts
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_document_alerts"
down_revision: str | None = "0004_stock_alerts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "document_alerts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("doctype", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=140), nullable=False),
        sa.Column("party", sa.String(length=140), nullable=False, server_default=""),
        sa.Column("party_name", sa.String(length=140), nullable=False, server_default=""),
        sa.Column("total", sa.String(length=32), nullable=False, server_default="0"),
        sa.Column("currency", sa.String(length=8), nullable=False, server_default="EGP"),
        sa.Column("posting_date", sa.String(length=16), nullable=False, server_default=""),
        sa.Column("posting_time", sa.String(length=16), nullable=False, server_default=""),
        sa.Column("modified", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("alerted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("doctype", "name", name="uq_document_alert_doc"),
    )
    op.create_index("ix_document_alerts_doctype", "document_alerts", ["doctype"])
    op.create_index("ix_document_alerts_name", "document_alerts", ["name"])

    op.create_table(
        "alert_cursors",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("kind", sa.String(length=64), nullable=False),
        sa.Column("cursor", sa.String(length=64), nullable=True),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("kind", name="uq_alert_cursor_kind"),
    )
    op.create_index("ix_alert_cursors_kind", "alert_cursors", ["kind"])


def downgrade() -> None:
    op.drop_index("ix_alert_cursors_kind", table_name="alert_cursors")
    op.drop_table("alert_cursors")
    op.drop_index("ix_document_alerts_name", table_name="document_alerts")
    op.drop_index("ix_document_alerts_doctype", table_name="document_alerts")
    op.drop_table("document_alerts")
