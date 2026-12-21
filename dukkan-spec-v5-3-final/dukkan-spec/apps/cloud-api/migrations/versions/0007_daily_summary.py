"""Daily summary state (DEC-126).

Revision ID: 0007_daily_summary
Revises: 0006_license_alerts
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007_daily_summary"
down_revision: str | None = "0006_license_alerts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "daily_summary_state",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("business_date", sa.String(length=16), nullable=False, server_default=""),
        sa.Column("currency", sa.String(length=8), nullable=False, server_default=""),
        sa.Column("sales_total", sa.String(length=32), nullable=False, server_default="0"),
        sa.Column("invoice_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("return_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cash_collected", sa.String(length=32), nullable=False, server_default="0"),
        sa.Column("low_stock_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("out_of_stock_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )


def downgrade() -> None:
    op.drop_table("daily_summary_state")
