from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import json
import sqlite3
import tempfile
from urllib.parse import quote

from fastapi import File, UploadFile
from pydantic import ValidationError

from app.api.deps import bulk_import_system_admin, require_bulk_import_api_key
from app.core.db import get_db
from app.models import Card, CardState, Deck, Folder, Tag, User
from app.models.deck import DeckAccessScope
from app.services.access import normalize_deck_name
from app.services.anki_import import AnkiImportError, AnkiImportService
from app.services.storage import StorageError, get_storage

router = APIRouter(prefix="/api/v1/import", tags=["bulk-import"])


class BulkImportFlashcardItem(BaseModel):
    front: str = Field(min_length=1)
    back: str = Field(min_length=1)
    source_label: str | None = None


class BulkImportMcqItem(BaseModel):
    question: str = Field(min_length=1)
    explanation: str = ""
    options: list[str] = Field(min_length=4, max_length=4)
    answer_index: int = Field(ge=0, le=3)
    source_label: str | None = None


class BulkImportDeckPayload(BaseModel):
    grade_no: int = Field(ge=1)
    chapter_no: int | None = Field(default=None, ge=1)
    subject: str | None = None
    name: str | None = None  # Optional custom deck name (e.g., "neet_biology")
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    flashcards: list[BulkImportFlashcardItem] = Field(default_factory=list)
    mcqs: list[BulkImportMcqItem] = Field(default_factory=list)
    chapter_title: str | None = None
    folder_id: str | None = None


class BulkImportDeckResponse(BaseModel):
    deck_id: str
    deck_name: str
    created: bool
    flashcards_imported: int
    mcqs_imported: int
    total_cards_imported: int
    revision_notes_saved: bool = False


class BulkImportBatchPayload(BaseModel):
    decks: list[BulkImportDeckPayload] = Field(min_length=1)


class BulkImportBatchResponse(BaseModel):
    imported_decks: list[BulkImportDeckResponse]
    deck_count: int
    total_flashcards_imported: int
    total_mcqs_imported: int
    total_cards_imported: int


def _clean_deck_title(value: str) -> str:
    """Return a human-readable deck title: trimmed and whitespace-collapsed.

    Keeps the original spacing and casing (e.g. "Chapter 10 - Thermal
    Properties of Matter") so the display name is not slugified.
    """
    return " ".join(value.split())[:255]


def _deck_name(
    grade_no: int,
    chapter_no: int | None,
    subject: str | None = None,
    custom_name: str | None = None,
) -> str:
    if custom_name:
        return _clean_deck_title(custom_name)
    if chapter_no is None:
        if subject:
            return f"grade_{grade_no}_{normalize_deck_name(subject)}_full"
        return f"grade_{grade_no}_science_full"
    return f"grade_{grade_no}_science_chapter_{chapter_no}"


def _clean_tag_names(
    grade_no: int,
    chapter_no: int | None,
    extra_tags: list[str],
    subject: str | None = None,
) -> list[str]:
    raw_names = [f"grade_{grade_no}", subject or "science"]
    if chapter_no is not None:
        raw_names.append(f"chapter_{chapter_no}")
    raw_names.extend(extra_tags)

    cleaned: list[str] = []
    seen: set[str] = set()
    for raw_name in raw_names:
        name = raw_name.strip()
        if not name:
            continue
        normalized = normalize_deck_name(name)
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        cleaned.append(name)
    return cleaned


def _assign_deck_tags(db: Session, deck: Deck, owner: User, tag_names: list[str]) -> None:
    if owner.organization_id is None:
        return
    existing_tags = {
        tag.normalized_name: tag
        for tag in db.execute(select(Tag).where(Tag.organization_id == owner.organization_id)).scalars().all()
    }
    updated_tags: list[Tag] = []
    for name in tag_names:
        normalized = normalize_deck_name(name)
        tag = existing_tags.get(normalized)
        if tag is None:
            tag = Tag(
                organization_id=owner.organization_id,
                name=name,
                normalized_name=normalized,
            )
            db.add(tag)
            db.flush()
            existing_tags[normalized] = tag
        updated_tags.append(tag)
    deck.tags = updated_tags


def _system_admin_user(db: Session) -> User:
    return bulk_import_system_admin(db)


def _import_chapter_deck(
    payload: BulkImportDeckPayload,
    db: Session,
    *,
    revision_notes_pdf: bytes | None = None,
) -> BulkImportDeckResponse:
    if not payload.flashcards and not payload.mcqs:
        raise HTTPException(status_code=400, detail="At least one flashcard or MCQ is required")

    deck_name = _deck_name(payload.grade_no, payload.chapter_no, payload.subject, payload.name)
    normalized_name = normalize_deck_name(deck_name)
    owner = _system_admin_user(db)
    target_folder = None
    if payload.folder_id:
        try:
            target_folder = db.get(Folder, payload.folder_id)
        except (ValueError, TypeError):
            target_folder = None
        if target_folder is None or target_folder.user_id != owner.id:
            raise HTTPException(status_code=404, detail="Folder not found")
    if target_folder is None:
        deck_scope = DeckAccessScope.GLOBAL
        deck_organization_id = None
    elif target_folder.organization_id is not None:
        deck_scope = DeckAccessScope.ORG
        deck_organization_id = target_folder.organization_id
    else:
        deck_scope = DeckAccessScope.USER
        deck_organization_id = None

    tag_names = _clean_tag_names(
        payload.grade_no,
        payload.chapter_no,
        payload.tags,
        payload.subject,
    )

    query = select(Deck).where(
        Deck.normalized_name == normalized_name,
        Deck.is_deleted.is_(False),
        Deck.access_level == deck_scope,
    )
    if deck_scope == DeckAccessScope.ORG:
        query = query.where(Deck.organization_id == deck_organization_id)
    elif deck_scope == DeckAccessScope.USER:
        query = query.where(Deck.user_id == owner.id)

    deck = db.execute(query).scalars().first()
    created = False
    if deck is None:
        deck = Deck(
            user_id=owner.id,
            organization_id=deck_organization_id,
            name=deck_name,
            normalized_name=normalized_name,
            description=(payload.description or "").strip() or None,
            access_level=deck_scope,
            is_global=deck_scope == DeckAccessScope.GLOBAL,
            folder_id=target_folder.id if target_folder else None,
        )
        db.add(deck)
        try:
            db.flush()
        except IntegrityError as exc:
            db.rollback()
            raise HTTPException(status_code=409, detail="Deck with this name already exists") from exc
        created = True
    elif (payload.description or "").strip():
        deck.description = payload.description.strip()
    if target_folder is not None:
        deck.folder_id = target_folder.id

    existing_cards = db.execute(select(Card).where(Card.deck_id == deck.id)).scalars().all()
    existing_basic_keys = {
        (card.front.strip(), card.back.strip(), card.card_type, card.source_label or "")
        for card in existing_cards
        if card.card_type == "basic"
    }
    existing_mcq_keys = {
        (
            card.front.strip(),
            card.back.strip(),
            tuple(card.mcq_options or []),
            card.mcq_answer_index,
            card.card_type,
            card.source_label or "",
        )
        for card in existing_cards
        if card.card_type == "mcq"
    }

    new_cards: list[Card] = []
    flashcards_imported = 0
    mcqs_imported = 0

    for item in payload.flashcards:
        front = item.front.strip()
        back = item.back.strip()
        source_label = (item.source_label or "anki-bulk-import").strip() or "anki-bulk-import"
        key = (front, back, "basic", source_label)
        if key in existing_basic_keys:
            continue
        existing_basic_keys.add(key)
        new_cards.append(
            Card(
                deck_id=deck.id,
                front=front,
                back=back,
                card_type="basic",
                source_label=source_label,
            )
        )
        flashcards_imported += 1
    for item in payload.mcqs:
        question = item.question.strip()
        explanation = item.explanation.strip()
        options = [option.strip() for option in item.options]
        if any(not option for option in options):
            raise HTTPException(status_code=400, detail="MCQ options cannot be empty")
        source_label = (
            (item.source_label or "mcq-bulk-import").strip()
            or "mcq-bulk-import"
        )
        key = (question, explanation, tuple(options), item.answer_index, "mcq", source_label)
        if key in existing_mcq_keys:
            continue
        existing_mcq_keys.add(key)
        new_cards.append(
            Card(
                deck_id=deck.id,
                front=question,
                back=explanation,
                card_type="mcq",
                mcq_options=options,
                mcq_answer_index=item.answer_index,
                source_label=source_label,
            )
        )
        mcqs_imported += 1

    _assign_deck_tags(db, deck, owner, tag_names)
    db.add_all(new_cards)
    db.flush()
    db.add_all([CardState(card_id=card.id) for card in new_cards])
    notes_key = getattr(deck, "revision_notes_storage_key", None)
    if revision_notes_pdf is not None and not notes_key:
        notes_key = f"sqlite-deck-import/{deck.id}/revision-notes.pdf"
        storage = get_storage()
        try:
            storage.save_bytes(
                key=notes_key,
                data=revision_notes_pdf,
                content_type="application/pdf",
            )
            deck.revision_notes_storage_key = notes_key
            db.commit()
        except StorageError as exc:
            db.rollback()
            try:
                storage.delete_prefix(prefix=notes_key)
            except Exception:
                pass
            raise HTTPException(
                status_code=503, detail="Could not store revision notes PDF"
            ) from exc
        except Exception:
            db.rollback()
            try:
                storage.delete_prefix(prefix=notes_key)
            except Exception:
                pass
            raise
    else:
        db.commit()

    return BulkImportDeckResponse(
        deck_id=str(deck.id),
        deck_name=deck.name,
        created=created,
        flashcards_imported=flashcards_imported,
        mcqs_imported=mcqs_imported,
        total_cards_imported=len(new_cards),
        revision_notes_saved=notes_key is not None,
    )


@router.post("/deck", response_model=BulkImportDeckResponse, dependencies=[Depends(require_bulk_import_api_key)])
def import_chapter_deck(payload: BulkImportDeckPayload, db: Session = Depends(get_db)):
    return _import_chapter_deck(payload, db)


@router.post("/decks", response_model=BulkImportBatchResponse, dependencies=[Depends(require_bulk_import_api_key)])
def import_chapter_decks(payload: BulkImportBatchPayload, db: Session = Depends(get_db)):
    imported = [_import_chapter_deck(item, db) for item in payload.decks]
    return BulkImportBatchResponse(
        imported_decks=imported,
        deck_count=len(imported),
        total_flashcards_imported=sum(item.flashcards_imported for item in imported),
        total_mcqs_imported=sum(item.mcqs_imported for item in imported),
        total_cards_imported=sum(item.total_cards_imported for item in imported),
    )


_SQLITE_DECK_MAX_BYTES = 64 * 1024 * 1024
_SQLITE_REVISION_NOTES_MAX_CHARS = 1_000_000
_SQLITE_DECK_SCHEMA = {
    "metadata": {"key", "value"},
    "flashcards": {"front", "back", "source_label"},
    "mcqs": {"question", "explanation", "options", "answer_index", "source_label"},
    "revision_notes": {"content"},
}


def _read_sqlite_deck(path: str) -> tuple[dict[str, str], list[dict], list[dict], str | None]:
    """Read a validated, read-only EduViz SQLite bundle."""
    conn = None
    try:
        conn = sqlite3.connect(f"file:{quote(path)}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON")
        conn.execute("PRAGMA trusted_schema = OFF")
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        for table, required_columns in _SQLITE_DECK_SCHEMA.items():
            if table not in tables:
                raise ValueError
            columns = {
                row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')
            }
            if not required_columns.issubset(columns):
                raise ValueError

        metadata_rows = conn.execute("SELECT key, value FROM metadata").fetchall()
        if any(
            not isinstance(row["key"], str) or not isinstance(row["value"], str)
            for row in metadata_rows
        ):
            raise ValueError
        metadata = dict(metadata_rows)
        title = metadata.get("title", "")
        if not title.strip() or len(title) > 255 or not metadata.get("grade_no", "").strip():
            raise ValueError
        if metadata.get("chapter_title") and len(metadata["chapter_title"]) > 255:
            raise ValueError

        flashcards = [dict(row) for row in conn.execute(
            "SELECT front, back, source_label FROM flashcards"
        )]
        mcqs = [dict(row) for row in conn.execute(
            "SELECT question, explanation, options, answer_index, source_label FROM mcqs"
        )]
        note_rows = conn.execute("SELECT content FROM revision_notes").fetchall()
        if len(note_rows) > 1:
            raise ValueError
        revision_notes = note_rows[0]["content"] if note_rows else None
        if revision_notes is not None and (
            not isinstance(revision_notes, str)
            or len(revision_notes) > _SQLITE_REVISION_NOTES_MAX_CHARS
        ):
            raise ValueError
        for item in flashcards:
            if any(
                not isinstance(item[field], str) or not item[field].strip()
                for field in ("front", "back")
            ):
                raise ValueError
        for item in mcqs:
            if (
                not isinstance(item["question"], str)
                or not item["question"].strip()
                or not isinstance(item["answer_index"], int)
                or not 0 <= item["answer_index"] <= 3
            ):
                raise ValueError
            options = json.loads(item["options"])
            if (
                not isinstance(options, list)
                or len(options) != 4
                or any(not isinstance(option, str) or not option.strip() for option in options)
            ):
                raise ValueError
            item["options"] = options
        return metadata, flashcards, mcqs, revision_notes
    except (sqlite3.Error, ValueError, TypeError, json.JSONDecodeError) as exc:
        raise HTTPException(
            status_code=400,
            detail="Invalid EduViz deck database: schema or content is invalid",
        ) from exc
    finally:
        if conn is not None:
            conn.close()


@router.post("/sqlite-deck", dependencies=[Depends(require_bulk_import_api_key)])
async def import_sqlite_deck(
    file: UploadFile = File(...),
    folder_id: str | None = None,
    db: Session = Depends(get_db),
):
    """Import one generated EduViz SQLite deck bundle."""
    if not file.filename or not file.filename.lower().endswith(".db"):
        raise HTTPException(status_code=400, detail="Upload a .db SQLite file")
    raw = await file.read(_SQLITE_DECK_MAX_BYTES + 1)
    if len(raw) > _SQLITE_DECK_MAX_BYTES:
        raise HTTPException(status_code=413, detail="SQLite file exceeds 64 MiB")
    with tempfile.NamedTemporaryFile(suffix=".db") as tmp:
        tmp.write(raw)
        tmp.flush()
        metadata, flashcards, mcqs, revision_notes = _read_sqlite_deck(tmp.name)

    try:
        payload = BulkImportDeckPayload(
            grade_no=int(metadata["grade_no"]),
            chapter_no=int(metadata["chapter_no"]) if metadata.get("chapter_no") else None,
            subject=metadata.get("subject") or None,
            name=metadata["title"],
            description=metadata.get("description", ""),
            chapter_title=metadata.get("chapter_title") or None,
            folder_id=folder_id,
            flashcards=flashcards,
            mcqs=mcqs,
        )
    except (ValueError, TypeError, ValidationError) as exc:
        raise HTTPException(
            status_code=400,
            detail="Invalid EduViz deck database: metadata or content is invalid",
        ) from exc
    notes_pdf = None
    if revision_notes is not None and revision_notes.strip():
        from app.services.revision_notes import render_uploaded_revision_notes_pdf

        try:
            notes_pdf = render_uploaded_revision_notes_pdf(
                revision_notes,
                deck_name=payload.name or _deck_name(
                    payload.grade_no, payload.chapter_no, payload.subject
                ),
                chapter_title=payload.chapter_title,
            )
        except Exception as exc:
            raise HTTPException(
                status_code=500, detail="Revision notes PDF generation failed"
            ) from exc
    return _import_chapter_deck(payload, db, revision_notes_pdf=notes_pdf)


# =============================================================================
# Anki Import
# =============================================================================

class AnkiImportResponse(BaseModel):
    success: bool
    cards_imported: int = 0
    media_files: int = 0
    duplicates_skipped: int = 0
    errors: list[str] = Field(default_factory=list)


@router.post(
    "/decks/{deck_id}/anki-import",
    response_model=AnkiImportResponse,
    dependencies=[Depends(require_bulk_import_api_key)],
)
def import_anki_deck(
    deck_id: str,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    """
    Import an Anki .apkg file into a deck.

    Supports:
    - Basic cards
    - Cloze deletion cards ({{c1::text}})
    - Images (extracted to the configured media storage backend)
    """
    # Get deck
    deck = db.get(Deck, deck_id)
    if not deck:
        raise HTTPException(status_code=404, detail="Deck not found")

    # Validate file
    if not file.filename or not file.filename.endswith('.apkg'):
        raise HTTPException(status_code=400, detail="File must be a .apkg file")

    # Import
    try:
        service = AnkiImportService(db, deck)
        result = service.import_apkg(file.file)
        return AnkiImportResponse(
            success=True,
            cards_imported=result.cards_imported,
            media_files=result.media_files,
            duplicates_skipped=result.duplicates_skipped,
            errors=result.errors,
        )
    except AnkiImportError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Import failed: {e}")
