"""mock tests across multiple decks

Revision ID: 0037_mock_tests
Revises: 0036_deck_revision_notes_pdf
Create Date: 2026-12-18 00:00:00.000000
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0037_mock_tests"
down_revision = "0036_deck_revision_notes_pdf"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("tests", "deck_id", existing_type=postgresql.UUID(as_uuid=True), nullable=True)
    op.create_table(
        "test_decks",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("test_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("deck_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.ForeignKeyConstraint(["test_id"], ["tests.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["deck_id"], ["decks.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("test_id", "deck_id", name="uq_test_decks_test_deck"),
    )
    op.create_index(op.f("ix_test_decks_test_id"), "test_decks", ["test_id"], unique=False)
    op.create_index(op.f("ix_test_decks_deck_id"), "test_decks", ["deck_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_test_decks_deck_id"), table_name="test_decks")
    op.drop_index(op.f("ix_test_decks_test_id"), table_name="test_decks")
    op.drop_table("test_decks")
    op.alter_column("tests", "deck_id", existing_type=postgresql.UUID(as_uuid=True), nullable=False)
