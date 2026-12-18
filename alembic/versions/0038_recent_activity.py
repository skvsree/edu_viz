"""add user recent activity tracking

Revision ID: 0038_recent_activity
Revises: 0037_mock_tests
Create Date: 2026-12-19 00:00:00.000000
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0038_recent_activity"
down_revision = "0037_mock_tests"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "user_recent_items",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("item_type", sa.String(length=20), nullable=False),
        sa.Column("item_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("visited_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "user_id",
            "item_type",
            "item_id",
            name="uq_user_recent_items_user_type_item",
        ),
    )
    op.create_index(
        op.f("ix_user_recent_items_user_id"),
        "user_recent_items",
        ["user_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_user_recent_items_item_type"),
        "user_recent_items",
        ["item_type"],
        unique=False,
    )
    op.create_index(
        op.f("ix_user_recent_items_item_id"),
        "user_recent_items",
        ["item_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_user_recent_items_visited_at"),
        "user_recent_items",
        ["visited_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_user_recent_items_visited_at"), table_name="user_recent_items"
    )
    op.drop_index(
        op.f("ix_user_recent_items_item_id"), table_name="user_recent_items"
    )
    op.drop_index(
        op.f("ix_user_recent_items_item_type"), table_name="user_recent_items"
    )
    op.drop_index(
        op.f("ix_user_recent_items_user_id"), table_name="user_recent_items"
    )
    op.drop_table("user_recent_items")
