"""Low-stock alert state (ENH-I-02, TASK-PUB-04 prep).

Revision ID: 0004_stock_alerts
Revises: 0003_telegram
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_stock_alerts"
down_revision: str | None = "0003_telegram"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "stock_alerts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("item_code", sa.String(length=140), nullable=False),
        sa.Column("item_name", sa.String(length=140), nullable=False, server_default=""),
        sa.Column("warehouse", sa.String(length=140), nullable=False),
        sa.Column("stock_uom", sa.String(length=32), nullable=False, server_default="Nos"),
        sa.Column("state", sa.String(length=16), nullable=False, server_default="low"),
        sa.Column("qty", sa.String(length=32), nullable=False, server_default="0"),
        sa.Column("threshold", sa.String(length=32), nullable=False, server_default="0"),
        sa.Column("last_alerted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("item_code", "warehouse", name="uq_stock_alert_item_wh"),
    )
    op.create_index("ix_stock_alerts_item_code", "stock_alerts", ["item_code"])
    op.create_index("ix_stock_alerts_warehouse", "stock_alerts", ["warehouse"])


def downgrade() -> None:
    op.drop_index("ix_stock_alerts_warehouse", table_name="stock_alerts")
    op.drop_index("ix_stock_alerts_item_code", table_name="stock_alerts")
    op.drop_table("stock_alerts")
