from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import UserRecentItem

RECENT_ITEM_FOLDER = "folder"
RECENT_ITEM_DECK = "deck"


def record_recent_item(
    db: Session,
    *,
    user_id,
    item_type: str,
    item_id,
) -> None:
    """Upsert a recent folder/deck visit for a user."""
    if not user_id or not item_id:
        return
    now = datetime.now(timezone.utc)
    row = db.execute(
        select(UserRecentItem).where(
            UserRecentItem.user_id == user_id,
            UserRecentItem.item_type == item_type,
            UserRecentItem.item_id == item_id,
        )
    ).scalar_one_or_none()
    if row is None:
        db.add(
            UserRecentItem(
                user_id=user_id,
                item_type=item_type,
                item_id=item_id,
                visited_at=now,
            )
        )
    else:
        row.visited_at = now
    db.commit()


def list_recent_items(
    db: Session,
    *,
    user_id,
    item_type: str,
    limit: int = 8,
) -> list[UserRecentItem]:
    return (
        db.execute(
            select(UserRecentItem)
            .where(
                UserRecentItem.user_id == user_id,
                UserRecentItem.item_type == item_type,
            )
            .order_by(UserRecentItem.visited_at.desc())
            .limit(limit)
        )
        .scalars()
        .all()
    )
