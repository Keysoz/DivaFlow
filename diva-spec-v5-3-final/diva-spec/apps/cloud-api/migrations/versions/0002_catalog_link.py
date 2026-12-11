"""Catalog cache and store link state (TASK-PUB-02)."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_catalog_link"
down_revision: str | None = "0001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "catalog_items",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("item_code", sa.String(length=140), nullable=False),
        sa.Column("item_name", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("item_group", sa.String(length=140), nullable=False, server_default=""),
        sa.Column("stock_uom", sa.String(length=32), nullable=False, server_default="Nos"),
        sa.Column("is_stock_item", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("has_batch_no", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("has_serial_no", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("image", sa.String(length=500), nullable=True),
        sa.Column("modified", sa.String(length=64), nullable=True),
        sa.Column(
            "synced_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index("ix_catalog_items_item_code", "catalog_items", ["item_code"], unique=True)
    op.create_table(
        "catalog_state",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("cursor", sa.String(length=64), nullable=True),
        sa.Column("item_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_delta_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_full_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_table(
        "link_state",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("state", sa.String(length=32), nullable=False, server_default="unknown"),
        sa.Column("consecutive_failures", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("consecutive_successes", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_check_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_failure_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )


def downgrade() -> None:
    op.drop_table("link_state")
    op.drop_table("catalog_state")
    op.drop_index("ix_catalog_items_item_code", table_name="catalog_items")
    op.drop_table("catalog_items")
