"""add uploaded revision notes PDF key to decks

Revision ID: 0036_deck_revision_notes_pdf
Revises: 0035_bulk_ai_upload_tokens
Create Date: 2026-12-04 00:00:00.000000
"""

from alembic import op
import sqlalchemy as sa


revision = "0036_deck_revision_notes_pdf"
down_revision = "0035_bulk_ai_upload_tokens"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "decks",
        sa.Column("revision_notes_storage_key", sa.String(length=512), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("decks", "revision_notes_storage_key")
