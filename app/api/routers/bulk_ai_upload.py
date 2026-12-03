import io
import logging
import os
import tempfile
import uuid
import zipfile
from datetime import datetime
from pathlib import Path

import pypdf
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import select

from sqlalchemy.orm import Session

from app.api.deps import bulk_import_or_session_user
from app.core.db import get_db
from app.models import (
    BulkAIUpload,
    BulkAIUploadChildFile,
    BulkAIUploadFile,
    BulkAIUploadFileStatus,
    BulkAIUploadStatus,
    Deck,
    Job,
    JobStatus,
    User,
)
from app.models.deck import DeckAccessScope
from app.services.access import normalize_deck_name
from app.services.purge import (
    PurgeError,
    clear_deck_generated_content,
    deck_wipe_preview,
    purge_bulk_upload,
)
from app.services.storage import StorageError, get_storage, guess_content_type

logger = logging.getLogger(__name__)


router = APIRouter(prefix="/api/v1", tags=["bulk-ai-upload"])


IGNORED_ZIP_PREFIXES = ("__MACOSX/",)
IGNORED_ZIP_NAME_PREFIXES = ("._",)


# 1 MiB spool threshold — files smaller than this stay in RAM, larger spill
# to a temp file on disk so peak memory is bounded regardless of upload size.
_SPOOL_MAX_BYTES = 1024 * 1024


# Hard cap on a single upload payload. Default 500 MiB; configurable via
# ``MAX_BULK_UPLOAD_MB`` env var so operators can dial it per host.
_DEFAULT_MAX_BULK_UPLOAD_BYTES = 500 * 1024 * 1024


def _max_bulk_upload_bytes() -> int:
    raw = os.environ.get("MAX_BULK_UPLOAD_MB")
    if raw:
        try:
            return max(1, int(raw)) * 1024 * 1024
        except ValueError:
            pass
    return _DEFAULT_MAX_BULK_UPLOAD_BYTES


def _should_queue_archive_member(name: str) -> bool:
    normalized = name.replace("\\", "/")
    basename = Path(normalized).name
    if not basename:
        return False
    if any(normalized.startswith(prefix) for prefix in IGNORED_ZIP_PREFIXES):
        return False
    if any(basename.startswith(prefix) for prefix in IGNORED_ZIP_NAME_PREFIXES):
        return False
    return normalized.lower().endswith(".pdf")


def _spool_upload(source_file: UploadFile, *, max_bytes: int) -> tempfile.SpooledTemporaryFile:
    """Stream an ``UploadFile`` into a memory+disk spool, enforcing a size cap.

    Returns a :class:`tempfile.SpooledTemporaryFile` whose ``max_size`` keeps
    the in-RAM buffer bounded — anything larger spills to a temp file on
    disk. Raises ``HTTPException(413)`` when the upload exceeds ``max_bytes``.
    """
    spool = tempfile.SpooledTemporaryFile(max_size=_SPOOL_MAX_BYTES)
    total = 0
    chunk_size = 1024 * 1024  # 1 MiB
    while True:
        buf = source_file.file.read(chunk_size)
        if not buf:
            break
        total += len(buf)
        if total > max_bytes:
            spool.close()
            raise HTTPException(
                status_code=413,
                detail=(
                    f"Upload exceeds the {max_bytes // (1024 * 1024)} MiB limit."
                ),
            )
        spool.write(buf)
    if total == 0:
        spool.close()
        raise HTTPException(status_code=400, detail="Uploaded file is empty")
    spool.seek(0)
    return spool


def _extract_pdf_from_zip(
    archive: zipfile.ZipFile, member: zipfile.ZipInfo
) -> tempfile.SpooledTemporaryFile:
    """Extract one archive member into a memory+disk spool without buffering
    the full archive in memory."""
    spool = tempfile.SpooledTemporaryFile(max_size=_SPOOL_MAX_BYTES)
    with archive.open(member) as src:
        while True:
            buf = src.read(1024 * 1024)
            if not buf:
                break
            spool.write(buf)
    spool.seek(0)
    return spool


def enqueue_ai_upload_job(
    db: Session,
    *,
    user: User,
    source_file: UploadFile,
    folder_id: str | None = None,
    existing_deck_id: str | None = None,
) -> tuple[BulkAIUpload, Job]:
    """Queue AI upload work using the shared bulk upload job path.

    When existing_deck_id is provided, the worker reuses that deck instead of creating a new one.

    The upload body is streamed through a memory+disk spool so peak memory is
    bounded regardless of how large the ZIP or PDF is. Each member PDF is
    uploaded to storage directly from its own spool — we never hold the full
    extracted payload in RAM at once.
    """
    filename = source_file.filename or ""
    is_zip = filename.lower().endswith(".zip")

    if not is_zip and not filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Only ZIP or PDF files are accepted")

    try:
        target_folder_id = uuid.UUID(folder_id) if folder_id else None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid folder id") from exc

    # Fast-path reject oversized uploads before we read the body.
    declared_size = getattr(source_file, "size", None)
    max_bytes = _max_bulk_upload_bytes()
    if declared_size is not None and declared_size > max_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"Upload exceeds the {max_bytes // (1024 * 1024)} MiB limit.",
        )

    # Spool the upload body to a memory+disk buffer. Caps in-RAM at ~1 MiB
    # regardless of how large the upload is.
    spool = _spool_upload(source_file, max_bytes=max_bytes)

    # Collect (display_name, SpooledTemporaryFile, file_size) tuples so the
    # queueing loop can stream each PDF straight into storage without holding
    # the full ZIP in memory.
    queued_members: list[tuple[str, tempfile.SpooledTemporaryFile, int]] = []
    if is_zip:
        try:
            with zipfile.ZipFile(spool) as archive:
                for info in archive.infolist():
                    if info.is_dir():
                        continue
                    if not _should_queue_archive_member(info.filename):
                        continue
                    member_spool = _extract_pdf_from_zip(archive, info)
                    queued_members.append(
                        (Path(info.filename).name, member_spool, info.file_size)
                    )
        except zipfile.BadZipFile as exc:
            for _, member_spool, _ in queued_members:
                member_spool.close()
            spool.close()
            raise HTTPException(status_code=400, detail="Invalid ZIP file") from exc
        if not queued_members:
            spool.close()
            raise HTTPException(status_code=400, detail="ZIP file does not contain any PDFs")
        if existing_deck_id:
            for _, member_spool, _ in queued_members:
                member_spool.close()
            spool.close()
            raise HTTPException(status_code=400, detail="ZIP upload cannot target an existing deck")
        # We have already drained the body into queued_members. Drop the
        # archive spool — it is no longer needed.
        spool.close()
    else:
        # Single PDF: the spool IS the file we want to queue.
        size = spool.tell() if spool.seek(0, io.SEEK_END) else 0
        spool.seek(0)
        queued_members.append((filename, spool, size))

    bulk = BulkAIUpload(
        user_id=user.id,
        filename=filename,
        status=BulkAIUploadStatus.PENDING.value,
        total_files=len(queued_members),
        processed_files=0,
        flashcards_generated=0,
        mcqs_generated=0,
        failed_files=0,
        error_message=f"folder_id={target_folder_id}" if target_folder_id else None,
        is_auto_stop=False,
        deck_id=uuid.UUID(existing_deck_id) if existing_deck_id else None,
    )
    db.add(bulk)
    db.flush()

    storage = get_storage()
    for index, (queued_name, member_spool, file_size) in enumerate(queued_members):
        deck = _ensure_bulk_upload_deck(
            db,
            user,
            queued_name,
            target_folder_id,
            existing_deck_id=existing_deck_id if index == 0 else None,
        )
        storage_key = None
        try:
            object_key = f"bulk-ai-upload/{bulk.id}/{uuid.uuid4()}-{Path(queued_name).name}"
            # Stream straight into storage so we never buffer the full PDF in
            # Python memory at the upload step.
            stored = storage.save_stream(
                key=object_key,
                stream=member_spool,
                content_type=guess_content_type(queued_name),
            )
            storage_key = stored.key
        except StorageError as exc:
            # Close this spool and every still-open one queued behind it so a
            # mid-archive failure does not leak temp files.
            member_spool.close()
            for _, leftover_spool, _ in queued_members[index + 1:]:
                leftover_spool.close()
            raise HTTPException(
                status_code=503, detail=f"Failed to store upload file: {queued_name}"
            ) from exc
        member_spool.close()

        child_file = BulkAIUploadChildFile(
            bulk_upload_id=bulk.id,
            child_key=f"{index}:{queued_name}",
            original_filename=queued_name,
            display_title=Path(queued_name).stem,
            storage_key=storage_key,
            file_size=file_size,
        )
        db.add(child_file)
        db.flush()

        file_row = BulkAIUploadFile(
            bulk_upload_id=bulk.id,
            child_file_id=child_file.id,
            original_filename=queued_name,
            content_text=None,
            storage_key=storage_key,
            status=BulkAIUploadFileStatus.PENDING.value,
            created_deck_id=deck.id,
            file_size=file_size,
        )
        db.add(file_row)
        db.flush()
        child_file.latest_attempt_id = file_row.id

    job = Job(
        job_type="bulk_ai_upload",
        status=JobStatus.PENDING.value,
        reference_id=bulk.id,
        total_items=len(queued_members),
        processed_items=0,
        failed_items=0,
    )
    db.add(job)
    db.commit()
    db.refresh(bulk)
    db.refresh(job)
    return bulk, job


def extract_text_from_pdf(file_bytes: bytes) -> str:
    """Extract text content from PDF bytes."""
    try:
        pdf_file = io.BytesIO(file_bytes)
        reader = pypdf.PdfReader(pdf_file)
        text_parts = []
        for page in reader.pages:
            text = page.extract_text()
            if text:
                text_parts.append(text)
        return "\n".join(text_parts)
    except Exception:
        return ""


def extract_title_from_text(text: str, filename: str) -> tuple[str, str | None]:
    """Extract title and description from text content."""
    lines = text.strip().split("\n") if text else []
    title = None
    description = None

    for line in lines[:20]:
        line = line.strip()
        if line and len(line) > 3 and not line.isdigit():
            title = line[:250]
            break

    if not title:
        title = Path(filename).stem[:250]

    if title:
        title_idx = text.find(title)
        if title_idx != -1:
            remaining = text[title_idx + len(title):].strip()
            if remaining:
                sentences = remaining.split(".")[:3]
                description = ".".join(sentences).strip()
                if description and not description.endswith("."):
                    description += "."

    return title, description


def _make_unique_deck_name(db: Session, user: User, base_title: str) -> str:
    base_name = (base_title or "Untitled").strip()[:255] or "Untitled"
    candidate = base_name
    suffix = 2
    while True:
        normalized = normalize_deck_name(candidate)
        exists = db.execute(
            select(Deck.id)
            .where(Deck.user_id == user.id)
            .where(Deck.normalized_name == normalized)
            .where(Deck.is_deleted.is_(False))
            .limit(1)
        ).scalar_one_or_none()
        if not exists:
            return candidate
        trimmed = base_name[: max(1, 255 - len(f"-{suffix}"))].rstrip()
        candidate = f"{trimmed}-{suffix}"
        suffix += 1


def _clear_deck_generated_content(db: Session, deck_id):
    # Shared with the purge path: a subquery instead of a materialised card id
    # list, so a very large deck cannot exceed Postgres' bind parameter ceiling.
    clear_deck_generated_content(db, deck_id)


def _latest_bulk_attempt_rows(db: Session, bulk_upload_id) -> list[BulkAIUploadFile]:
    rows = db.execute(
        select(BulkAIUploadFile)
        .where(BulkAIUploadFile.bulk_upload_id == bulk_upload_id)
        .order_by(BulkAIUploadFile.created_at.asc())
    ).scalars().all()
    if not rows:
        return []

    child_ids = [row.child_file_id for row in rows if row.child_file_id]
    child_map: dict[uuid.UUID, BulkAIUploadChildFile] = {}
    if child_ids:
        child_rows = db.execute(
            select(BulkAIUploadChildFile).where(BulkAIUploadChildFile.id.in_(child_ids))
        ).scalars().all()
        child_map = {child.id: child for child in child_rows}

    latest_rows: list[BulkAIUploadFile] = []
    seen_legacy_keys: set[tuple[str, str | None]] = set()
    for row in rows:
        if not row.child_file_id:
            # Legacy row (no child file). If multiple legacy rows exist for
            # the same (original_filename, storage_key) - which happens when
            # force-retry was called on a legacy bulk before child-file
            # back-fill existed - keep only the most recent one. Otherwise
            # the bulk status / counter math double-counts.
            key = (row.original_filename, row.storage_key)
            if key in seen_legacy_keys:
                continue
            seen_legacy_keys.add(key)
            latest_rows.append(row)
            continue
        child_row = child_map.get(row.child_file_id)
        if child_row and child_row.latest_attempt_id == row.id:
            latest_rows.append(row)
    return latest_rows


def _recompute_child_latest_attempt(
    db: Session,
    child_file: BulkAIUploadChildFile | None,
) -> BulkAIUploadFile | None:
    if child_file is None:
        return None

    latest_attempt = db.execute(
        select(BulkAIUploadFile)
        .where(BulkAIUploadFile.child_file_id == child_file.id)
        .order_by(BulkAIUploadFile.created_at.desc())
        .limit(1)
    ).scalars().first()
    child_file.latest_attempt_id = latest_attempt.id if latest_attempt else None
    return latest_attempt


def _get_or_create_child_file(
    db: Session,
    *,
    bulk: BulkAIUpload,
    original_filename: str,
    storage_key: str | None,
    file_size: int | None = None,
    index_hint: int | None = None,
) -> BulkAIUploadChildFile:
    """Return an existing BulkAIUploadChildFile for (bulk, original_filename,
    storage_key) or create a new one.

    Legacy BulkAIUploadFile rows pre-date the child_file relationship and
    have child_file_id=None. When we retry those, we must promote them to a
    real child file so future retries dedupe by child_file_id rather than
    by original_filename (which collides when the user uploads multiple
    files with the same name in different zips).
    """
    existing = db.execute(
        select(BulkAIUploadChildFile)
        .where(BulkAIUploadChildFile.bulk_upload_id == bulk.id)
        .where(BulkAIUploadChildFile.original_filename == original_filename)
        .where(
            BulkAIUploadChildFile.storage_key.is_(None)
            if storage_key is None
            else BulkAIUploadChildFile.storage_key == storage_key
        )
        .order_by(BulkAIUploadChildFile.created_at.asc())
        .limit(1)
    ).scalars().first()
    if existing is not None:
        return existing

    # Pick a child_key that doesn't collide. The UniqueConstraint is on
    # (bulk_upload_id, child_key), so use index when provided, otherwise
    # count existing children and append.
    if index_hint is not None:
        child_key = f"{index_hint}:{original_filename}"
    else:
        existing_count = db.execute(
            select(BulkAIUploadChildFile.id)
            .where(BulkAIUploadChildFile.bulk_upload_id == bulk.id)
        ).scalars().all()
        child_key = f"{len(existing_count)}:{original_filename}"

    child_file = BulkAIUploadChildFile(
        bulk_upload_id=bulk.id,
        child_key=child_key,
        original_filename=original_filename,
        display_title=Path(original_filename).stem[:255] if original_filename else None,
        storage_key=storage_key,
        file_size=file_size,
    )
    db.add(child_file)
    db.flush()
    return child_file


def _prepare_fresh_retry_attempt(
    db: Session,
    *,
    bulk: BulkAIUpload,
    user: User,
    source_file: BulkAIUploadFile,
    child_file: BulkAIUploadChildFile | None = None,
) -> BulkAIUploadFile:
    # Always work with a child_file. If the caller didn't pass one and the
    # source row is legacy (child_file_id IS NULL), promote it now so
    # future retries dedupe by child_file_id instead of original_filename.
    if child_file is None:
        if source_file.child_file_id:
            child_file = db.get(BulkAIUploadChildFile, source_file.child_file_id)
            if child_file is None:
                # The child_file row was deleted (or this is a test mock
                # without it); back-fill so we still produce a usable
                # child_file_id on the retry row.
                child_file = _get_or_create_child_file(
                    db,
                    bulk=bulk,
                    original_filename=source_file.original_filename,
                    storage_key=source_file.storage_key,
                    file_size=source_file.file_size,
                )
        else:
            child_file = _get_or_create_child_file(
                db,
                bulk=bulk,
                original_filename=source_file.original_filename,
                storage_key=source_file.storage_key,
                file_size=source_file.file_size,
            )

    old_deck_id = source_file.created_deck_id
    # Preserve the deck's folder across a retry. A per-deck force retry used to
    # pass folder_id=None here, and _ensure_bulk_upload_deck assigns the value
    # whenever it differs — so every retry silently moved the deck back to the
    # root (verified on prod 2026-09-26: four Class I NCERT decks lost their
    # India > ncert > Class_I > <Subject> placement). The worker cannot repair
    # it either: this path clears bulk.error_message (which is where the
    # "folder_id=…" hint lives) before the worker runs.
    old_folder_id: uuid.UUID | None = None
    if old_deck_id:
        old_deck = db.get(Deck, old_deck_id)
        if old_deck is not None and getattr(old_deck, "folder_id", None) is not None:
            old_folder_id = old_deck.folder_id

    if old_deck_id:
        _clear_deck_generated_content(db, old_deck_id)
        replacement_deck = _ensure_bulk_upload_deck(
            db,
            user,
            source_file.original_filename or bulk.filename,
            old_folder_id,
            existing_deck_id=old_deck_id,
        )
    else:
        replacement_deck = _ensure_bulk_upload_deck(
            db,
            user,
            source_file.original_filename or bulk.filename,
            old_folder_id,
        )

    retry_row = BulkAIUploadFile(
        bulk_upload_id=bulk.id,
        child_file_id=child_file.id,
        original_filename=source_file.original_filename,
        extracted_title=source_file.extracted_title,
        extracted_description=source_file.extracted_description,
        content_text=None,
        storage_key=source_file.storage_key,
        status=BulkAIUploadFileStatus.PENDING.value,
        flashcards_generated=0,
        mcqs_generated=0,
        duplicate_count=0,
        error_message=None,
        file_size=source_file.file_size,
        started_at=None,
        completed_at=None,
        created_deck_id=replacement_deck.id,
    )
    db.add(retry_row)
    db.flush()
    # Update the child file's pointer to the new attempt. Use raw assignment
    # to avoid triggering SQLAlchemy post_update cycles.
    child_file.latest_attempt_id = retry_row.id
    if source_file.extracted_title:
        child_file.display_title = source_file.extracted_title[:255]
    return retry_row


def _ensure_bulk_upload_deck(
    db: Session,
    user: User,
    filename: str,
    folder_id: str | uuid.UUID | None,
    existing_deck_id=None,
) -> Deck:
    if existing_deck_id:
        existing = db.get(Deck, existing_deck_id)
        if existing and existing.user_id == user.id and not existing.is_deleted:
            if existing.folder_id != folder_id:
                existing.folder_id = folder_id
                db.flush()
            return existing

    deck_name = _make_unique_deck_name(db, user, Path(filename or "upload").stem)
    deck = Deck(
        user_id=user.id,
        organization_id=user.organization_id,
        folder_id=folder_id,
        name=deck_name,
        normalized_name=normalize_deck_name(deck_name),
        description=None,
        access_level=DeckAccessScope.USER,
        is_global=False,
    )
    db.add(deck)
    db.flush()
    return deck


@router.post("/bulk-ai-upload/start")
def start_bulk_ai_upload(
    source_file: UploadFile = File(...),
    folder_id: str | None = Form(default=None),
    user: User = Depends(bulk_import_or_session_user),
    db: Session = Depends(get_db),
):
    """Accept upload, create all file rows and decks up front, then queue worker processing."""
    print(
        (
            f"[bulk-ai-upload/start] user={user.id} "
            f"folder_id={folder_id!r} "
            f"filename={getattr(source_file, 'filename', None)!r}"
        ),
        flush=True,
    )
    bulk, job = enqueue_ai_upload_job(
        db,
        user=user,
        source_file=source_file,
        folder_id=folder_id,
    )

    file_rows = db.execute(
        select(BulkAIUploadFile)
        .where(BulkAIUploadFile.bulk_upload_id == bulk.id)
        .order_by(BulkAIUploadFile.created_at)
    ).scalars().all()
    created_deck_ids = [str(row.created_deck_id) for row in file_rows if row.created_deck_id]

    return {
        "id": str(bulk.id),
        "job_id": str(job.id),
        "status": bulk.status,
        "deck_id": (created_deck_ids[0] if created_deck_ids else None),
        "deck_ids": created_deck_ids,
        "total_files": bulk.total_files,
        "created_decks": len(created_deck_ids),
        "message": "Submitted. Redirecting to Jobs.",
    }


@router.post("/decks/{deck_id}/ai-import/start")
def start_single_deck_ai_upload(
    deck_id: str,
    request: Request,
    source_file: UploadFile = File(...),
    user: User = Depends(bulk_import_or_session_user),
    db: Session = Depends(get_db),
):
    deck = db.get(Deck, deck_id)
    if not deck or deck.is_deleted:
        raise HTTPException(status_code=404)

    from app.services.access import can_manage_deck, can_use_ai_generation

    if not can_use_ai_generation(user) or not can_manage_deck(user, deck):
        raise HTTPException(status_code=404)

    existing_pending_job = db.execute(
        select(Job)
        .join(BulkAIUpload, BulkAIUpload.id == Job.reference_id)
        .where(Job.job_type == "bulk_ai_upload")
        .where(Job.status.in_([JobStatus.PENDING.value, JobStatus.RUNNING.value]))
        .where(BulkAIUpload.deck_id == deck.id)
        .order_by(Job.created_at.desc())
        .limit(1)
    ).scalars().first()
    wants_json = (
        "application/json" in (request.headers.get("accept") or "")
        or request.headers.get("x-requested-with") == "fetch"
    )

    if existing_pending_job:
        payload = {
            "job_id": str(existing_pending_job.id),
            "status": existing_pending_job.status,
            "already_running": True,
        }
        if wants_json:
            return JSONResponse(payload)
        return RedirectResponse(
            url=(
                f"/settings/jobs?submitted=bulk-ai-upload&job={existing_pending_job.id}"
                "&notice=Bulk+upload+already+running"
            ),
            status_code=303,
        )

    bulk, job = enqueue_ai_upload_job(
        db,
        user=user,
        source_file=source_file,
        existing_deck_id=deck_id,
    )
    payload = {
        "job_id": str(job.id),
        "bulk_upload_id": str(bulk.id),
        "status": bulk.status,
        "total_files": bulk.total_files,
        "already_running": False,
        "message": "Submitted. Redirecting to Jobs.",
    }
    if wants_json:
        return JSONResponse(payload)
    return RedirectResponse(
        url=f"/settings/jobs?submitted=bulk-ai-upload&job={job.id}&notice=Bulk+upload+submitted",
        status_code=303,
    )


@router.get("/bulk-ai-upload/{bulk_id}")
def get_bulk_ai_upload(
    bulk_id: str,
    user: User = Depends(bulk_import_or_session_user),
    db: Session = Depends(get_db),
):
    """Get status of a bulk AI upload."""
    bulk = db.get(BulkAIUpload, bulk_id)
    if not bulk:
        raise HTTPException(status_code=404, detail="Bulk upload not found")

    # Get associated job
    job = db.execute(
        select(Job)
        .where(Job.reference_id == bulk.id)
        .where(Job.job_type == "bulk_ai_upload")
        .order_by(Job.created_at.desc())
        .limit(1)
    ).scalar_one_or_none()

    files = _latest_bulk_attempt_rows(db, bulk.id)

    return {
        "id": str(bulk.id),
        "job_id": str(job.id) if job else None,
        "job_status": job.status if job else None,
        "status": bulk.status,
        "deck_id": str(files[0].created_deck_id) if files and files[0].created_deck_id else None,
        "total_files": bulk.total_files,
        "processed_files": bulk.processed_files,
        "flashcards_generated": bulk.flashcards_generated,
        "mcqs_generated": bulk.mcqs_generated,
        "input_tokens": bulk.input_tokens,
        "output_tokens": bulk.output_tokens,
        "cache_hit_tokens": bulk.cache_hit_tokens,
        "skipped_files": bulk.skipped_files,
        "failed_files": bulk.failed_files,
        "error_message": bulk.error_message,
        "started_at": bulk.started_at.isoformat() if bulk.started_at else None,
        "completed_at": bulk.completed_at.isoformat() if bulk.completed_at else None,
        "created_at": bulk.created_at.isoformat(),
        "files": [
            {
                "id": str(f.id),
                "original_filename": f.original_filename,
                "created_deck_id": str(f.created_deck_id) if f.created_deck_id else None,
                "extracted_title": f.extracted_title,
                "extracted_description": f.extracted_description,
                "status": f.status,
                "flashcards_generated": f.flashcards_generated,
                "mcqs_generated": f.mcqs_generated,
                "input_tokens": f.input_tokens,
                "output_tokens": f.output_tokens,
                "cache_hit_tokens": f.cache_hit_tokens,
                "duplicate_count": f.duplicate_count,
                "error_message": f.error_message,
            }
            for f in files
        ],
    }


@router.post("/bulk-ai-upload/{bulk_id}/stop")
def stop_bulk_ai_upload(
    bulk_id: str,
    user: User = Depends(bulk_import_or_session_user),
    db: Session = Depends(get_db),
):
    """Stop a running bulk AI upload."""
    bulk = db.get(BulkAIUpload, bulk_id)
    if not bulk:
        raise HTTPException(status_code=404, detail="Bulk upload not found")

    if bulk.status not in {BulkAIUploadStatus.PENDING.value, BulkAIUploadStatus.PROCESSING.value}:
        raise HTTPException(status_code=400, detail="Bulk upload is not running")

    bulk.is_auto_stop = True
    bulk.status = BulkAIUploadStatus.STOPPED.value
    db.commit()

    # Also stop the job
    job = db.execute(
        select(Job)
        .where(Job.reference_id == bulk.id)
        .where(Job.job_type == "bulk_ai_upload")
        .where(Job.status == JobStatus.RUNNING.value)
        .limit(1)
    ).scalar_one_or_none()

    if job:
        job.status = JobStatus.FAILED.value
        job.error_message = "Stopped by user"
        job.completed_at = datetime.utcnow()
        db.commit()

    return {"id": str(bulk.id), "status": bulk.status}


@router.post("/bulk-ai-upload/{bulk_id}/resume")
def resume_bulk_ai_upload(
    bulk_id: str,
    file_id: str | None = None,
    deck_id: str | None = None,
    force: bool = False,
    user: User = Depends(bulk_import_or_session_user),
    db: Session = Depends(get_db),
):
    """Resume a stopped or failed bulk AI upload, optionally for one file or one deck."""
    bulk = db.get(BulkAIUpload, bulk_id)
    if not bulk:
        raise HTTPException(status_code=404, detail="Bulk upload not found")
    if file_id and deck_id:
        raise HTTPException(status_code=400, detail="Use either file_id or deck_id, not both")

    resumable_statuses = {
        BulkAIUploadStatus.STOPPED.value,
        BulkAIUploadStatus.FAILED.value,
        BulkAIUploadStatus.COMPLETED.value,
    }
    if file_id or deck_id:
        resumable_statuses.add(BulkAIUploadStatus.PENDING.value)
        resumable_statuses.add(BulkAIUploadStatus.PROCESSING.value)
    if bulk.status not in resumable_statuses:
        raise HTTPException(status_code=400, detail="Bulk upload cannot be resumed")

    child_files = db.execute(
        select(BulkAIUploadChildFile)
        .where(BulkAIUploadChildFile.bulk_upload_id == bulk.id)
        .order_by(BulkAIUploadChildFile.created_at.asc())
    ).scalars().all()
    file_records = db.execute(
        select(BulkAIUploadFile)
        .where(BulkAIUploadFile.bulk_upload_id == bulk.id)
        .order_by(BulkAIUploadFile.created_at.asc())
    ).scalars().all()
    if not file_records:
        raise HTTPException(status_code=404, detail="Bulk upload files not found")

    deck_to_file_ids: dict[str, set[str]] = {}
    for file_record in file_records:
        deck_key = str(getattr(file_record, "created_deck_id", None) or "")
        if not deck_key:
            continue
        # Identity is the child_file_id (or the row id for legacy rows).
        # We deliberately do NOT fall back to original_filename, because
        # legacy bulk uploads can have multiple rows with the same filename
        # after a force retry, which would falsely flag them as "shared deck".
        file_identity = str(
            getattr(file_record, "child_file_id", None)
            or getattr(file_record, "id", None)
            or ""
        )
        if not file_identity:
            # Truly legacy row with neither child_file_id nor id; treat as
            # its own identity. This branch should be unreachable in
            # practice because every BulkAIUploadFile has an id.
            continue
        deck_to_file_ids.setdefault(deck_key, set()).add(file_identity)
    shared_deck_ids = [deck for deck, ids in deck_to_file_ids.items() if len(ids) > 1]
    if shared_deck_ids and not force:
        raise HTTPException(
            status_code=409,
            detail=(
                "This bulk upload has corrupted shared-deck history from an older retry flow. "
                "Use force retry to create a fresh attempt, or start a new upload."
            ),
        )

    child_files_by_id = {
        str(getattr(child, "id", "")): child
        for child in child_files
        if getattr(child, "id", None)
    }
    target_file_records = file_records
    target_child_files: list[BulkAIUploadChildFile] = []
    if deck_id:
        deck_matches = [
            f for f in file_records if str(getattr(f, "created_deck_id", None) or "") == deck_id
        ]
        if not deck_matches:
            raise HTTPException(status_code=404, detail="Bulk upload deck not found")
        latest_match = max(
            deck_matches,
            key=lambda item: (
                item.created_at or datetime.min,
                item.started_at or datetime.min,
                item.completed_at or datetime.min,
            ),
        )
        target_file_records = [latest_match]
        target_child_files = [
            child for child in child_files
            if str(getattr(child, "id", None) or "") == str(getattr(latest_match, "child_file_id", None) or "")
        ]
        retryable_statuses = {
            BulkAIUploadFileStatus.FAILED.value,
            BulkAIUploadFileStatus.PROCESSING.value,
            BulkAIUploadFileStatus.STOPPED.value,
        }
        if force:
            retryable_statuses.add(BulkAIUploadFileStatus.PENDING.value)
            retryable_statuses.add(BulkAIUploadFileStatus.COMPLETED.value)
        invalid_records = [
            f for f in target_file_records if (f.status or "").lower() not in retryable_statuses
        ]
        if invalid_records:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Only failed or stuck deck files can be retried individually "
                    "unless force retry is enabled"
                ),
            )
        if not getattr(latest_match, "child_file_id", None) and not force:
            raise HTTPException(
                status_code=409,
                detail=(
                    "This deck belongs to a legacy bulk row with no child file record. "
                    "Use whole-bulk retry, or force retry if you intentionally want to retry this legacy deck."
                ),
            )
    elif file_id:
        target_child_files = [child for child in child_files if str(child.id) == file_id]
        legacy_attempt_id_used = False
        if target_child_files:
            target_file_records = [target_child_files[0].latest_attempt] if target_child_files[0].latest_attempt else []
        else:
            target_file_records = [
                f for f in file_records if str(getattr(f, "id", "")) == file_id
            ]
            if target_file_records:
                legacy_attempt_id_used = True
                child_match = child_files_by_id.get(
                    str(getattr(target_file_records[0], "child_file_id", None) or "")
                )
                target_child_files = [child_match] if child_match else []
        if not target_file_records:
            legacy_group = [
                f for f in file_records
                if not getattr(f, "child_file_id", None)
                and str(
                    getattr(f, "created_deck_id", None)
                    or getattr(f, "id", None)
                    or ""
                ) == file_id
            ]
            if legacy_group:
                legacy_attempt_id_used = True
                target_file_records = [
                    max(
                        legacy_group,
                        key=lambda item: (
                            item.created_at or datetime.min,
                            item.started_at or datetime.min,
                            item.completed_at or datetime.min,
                        ),
                    )
                ]
        if not target_file_records:
            raise HTTPException(status_code=404, detail="Bulk upload file not found")
        target_file = target_file_records[0]
        if legacy_attempt_id_used and getattr(target_file, "child_file_id", None):
            raise HTTPException(
                status_code=409,
                detail="This retry target now requires child_file_id. Refresh the Jobs page and retry again.",
            )
        retryable_statuses = {
            BulkAIUploadFileStatus.FAILED.value,
            BulkAIUploadFileStatus.PROCESSING.value,
            BulkAIUploadFileStatus.STOPPED.value,
        }
        if force:
            retryable_statuses.add(BulkAIUploadFileStatus.PENDING.value)
            retryable_statuses.add(BulkAIUploadFileStatus.COMPLETED.value)
        if getattr(target_file, "status", None) not in retryable_statuses:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Only failed or stuck files can be retried individually "
                    "unless force retry is enabled"
                ),
            )
        if legacy_attempt_id_used and not getattr(target_file, "child_file_id", None) and not force:
            raise HTTPException(
                status_code=409,
                detail=(
                    "This legacy upload row has no child file record. "
                    "Use whole-bulk retry, or force retry if you intentionally want to retry this legacy row."
                ),
            )

    missing_storage_keys = []
    storage = get_storage()
    for file_record in target_file_records:
        if not getattr(file_record, "storage_key", None):
            missing_storage_keys.append(getattr(file_record, "original_filename", "Unknown file"))
            continue
        try:
            storage.open_bytes(key=file_record.storage_key)
        except Exception:
            missing_storage_keys.append(file_record.original_filename)

    if missing_storage_keys:
        raise HTTPException(
            status_code=409,
            detail=(
                "Cannot retry because original upload files are missing from storage: "
                + ", ".join(missing_storage_keys[:5])
                + ("..." if len(missing_storage_keys) > 5 else "")
            ),
        )

    def _mark_previous_attempt_superseded(target_file: BulkAIUploadFile) -> None:
        previous_status = (target_file.status or "").lower()
        if previous_status == BulkAIUploadFileStatus.FAILED.value:
            bulk.failed_files = max((bulk.failed_files or 0) - 1, 0)
        elif previous_status == BulkAIUploadFileStatus.COMPLETED.value:
            bulk.processed_files = max((bulk.processed_files or 0) - 1, 0)
        target_file.status = BulkAIUploadFileStatus.STOPPED.value
        target_file.error_message = "Superseded by retry"
        if not target_file.completed_at:
            target_file.completed_at = datetime.utcnow()

    if file_id or deck_id:
        if not target_child_files and target_file_records:
            for target_file in target_file_records:
                child_match = child_files_by_id.get(str(target_file.child_file_id or ""))
                if child_match:
                    target_child_files.append(child_match)
        for index, target_file in enumerate(target_file_records):
            _mark_previous_attempt_superseded(target_file)
            child_file = target_child_files[index] if index < len(target_child_files) else None
            retry_row = _prepare_fresh_retry_attempt(
                db,
                bulk=bulk,
                user=user,
                source_file=target_file,
                child_file=child_file,
            )
            file_records.append(retry_row)
        all_statuses = [(f.status or '').lower() for f in file_records]
        if any(status == BulkAIUploadFileStatus.PROCESSING.value for status in all_statuses):
            bulk.status = BulkAIUploadStatus.PROCESSING.value
        elif any(status == BulkAIUploadFileStatus.PENDING.value for status in all_statuses):
            bulk.status = BulkAIUploadStatus.PENDING.value
        elif any(status == BulkAIUploadFileStatus.FAILED.value for status in all_statuses):
            bulk.status = BulkAIUploadStatus.FAILED.value
        elif any(status == BulkAIUploadFileStatus.STOPPED.value for status in all_statuses):
            bulk.status = BulkAIUploadStatus.STOPPED.value
        else:
            bulk.status = BulkAIUploadStatus.COMPLETED.value
        # For single-file / single-deck retries, is_auto_stop must be
        # FALSE so the worker doesn't bail out at the top of
        # process_bulk_ai_upload (see job_worker.py:546). The user just
        # asked to retry, not to stop. is_auto_stop is a user-intent
        # flag — it should only be True when the user hit the Stop or
        # Cancel button. Recomputing it from all_statuses was the
        # original bug: superseded retry rows are status=stopped and
        # the active target row may even be status=processing (a
        # stuck prior run), both of which falsely set the flag and
        # caused the worker to short-circuit before processing the
        # new attempt.
        bulk.is_auto_stop = False
        if bulk.status != BulkAIUploadStatus.FAILED.value:
            bulk.error_message = None
        if bulk.status != BulkAIUploadStatus.COMPLETED.value:
            bulk.completed_at = None
        total_items = len(target_file_records)
    else:
        retried_count = 0
        if child_files:
            for child_file in child_files:
                latest_attempt = child_file.latest_attempt
                if latest_attempt is None:
                    continue
                _mark_previous_attempt_superseded(latest_attempt)
                retry_row = _prepare_fresh_retry_attempt(
                    db,
                    bulk=bulk,
                    user=user,
                    source_file=latest_attempt,
                    child_file=child_file,
                )
                file_records.append(retry_row)
                retried_count += 1
        else:
            latest_legacy_attempts: dict[str, BulkAIUploadFile] = {}
            for file_record in file_records:
                legacy_key = str(file_record.created_deck_id or file_record.id)
                previous = latest_legacy_attempts.get(legacy_key)
                if previous is None:
                    latest_legacy_attempts[legacy_key] = file_record
                    continue
                previous_rank = (
                    previous.created_at or datetime.min,
                    previous.started_at or datetime.min,
                    previous.completed_at or datetime.min,
                )
                current_rank = (
                    file_record.created_at or datetime.min,
                    file_record.started_at or datetime.min,
                    file_record.completed_at or datetime.min,
                )
                if current_rank > previous_rank:
                    latest_legacy_attempts[legacy_key] = file_record
            for latest_attempt in latest_legacy_attempts.values():
                _mark_previous_attempt_superseded(latest_attempt)
                retry_row = _prepare_fresh_retry_attempt(
                    db,
                    bulk=bulk,
                    user=user,
                    source_file=latest_attempt,
                    child_file=None,
                )
                file_records.append(retry_row)
                retried_count += 1
        bulk.status = BulkAIUploadStatus.PENDING.value
        bulk.is_auto_stop = False
        bulk.error_message = None
        bulk.processed_files = 0
        bulk.failed_files = 0
        bulk.skipped_files = 0
        bulk.flashcards_generated = 0
        bulk.mcqs_generated = 0
        bulk.input_tokens = 0
        bulk.output_tokens = 0
        bulk.cache_hit_tokens = 0
        bulk.completed_at = None
        total_items = retried_count
    db.commit()

    # Single-file / single-deck retries should NOT spawn a new Job row.
    # Otherwise the /settings/jobs page shows a new "card for the full
    # zip" on every file-level retry, even though only one file is
    # actually being re-processed. Reuse the bulk's most recent
    # existing Job (active or otherwise) and just reset its status.
    if file_id or deck_id:
        existing_job = db.execute(
            select(Job)
            .where(Job.reference_id == bulk.id)
            .where(Job.job_type == "bulk_ai_upload")
            .order_by(Job.created_at.desc())
            .limit(1)
        ).scalars().first()
        if existing_job is not None:
            existing_job.status = JobStatus.PENDING.value
            existing_job.error_message = None
            existing_job.started_at = None
            existing_job.completed_at = None
            existing_job.processed_items = 0
            existing_job.failed_items = 0
            existing_job.total_items = total_items
            db.commit()
            return {
                "id": str(bulk.id),
                "job_id": str(existing_job.id),
                "status": bulk.status,
                "retried_file_id": file_id,
                "retried_deck_id": deck_id,
            }
        # No existing job — fall through and create one (legitimate
        # state: a bulk that lost its job row but still has files).

    job = Job(
        job_type="bulk_ai_upload",
        reference_id=bulk.id,
        status=JobStatus.PENDING.value,
        total_items=total_items,
    )
    db.add(job)
    db.commit()

    return {
        "id": str(bulk.id),
        "job_id": str(job.id),
        "status": bulk.status,
        "retried_file_id": file_id,
        "retried_deck_id": deck_id,
    }


@router.post("/bulk-ai-upload/{bulk_id}/retitle")
def retitle_bulk_ai_upload(
    bulk_id: uuid.UUID,
    folder_id: uuid.UUID | None = None,
    user: User = Depends(bulk_import_or_session_user),
    db: Session = Depends(get_db),
):
    """Re-derive deck names from each chapter's own navigation block.

    Metadata only: reads the stored PDF, recomputes the name, writes the deck
    name (and, when ``folder_id`` is given, the deck's folder). Cards, card
    states and review progress are never touched — this is the counterpart to a
    force retry, which regenerates and therefore replaces cards, for the case
    where only the title or the placement is wrong.

    Names come from ``app.services.textbook_nav``: ``Unit 2 · Ch 1 · Picture
    Time``, with the unit carried forward for chapters whose PDF prints only
    ``Chapter N``. Files whose document declares no navigation block keep their
    current name (reported under ``skipped``).
    """
    from app.services.job_worker import extract_text_from_pdf, materialise_upload_file
    from app.services.textbook_nav import compose_deck_title, extract_nav_block

    bulk = db.get(BulkAIUpload, bulk_id)
    if not bulk:
        raise HTTPException(status_code=404, detail="Bulk upload not found")

    storage = get_storage()

    # Latest attempt per file, in upload order (which is the book order and is
    # stable across retries, because the child file is reused).
    child_files = db.execute(
        select(BulkAIUploadChildFile)
        .where(BulkAIUploadChildFile.bulk_upload_id == bulk.id)
        .order_by(BulkAIUploadChildFile.created_at.asc())
    ).scalars().all()
    target_rows: list[BulkAIUploadFile] = []
    for child in child_files:
        attempt = child.latest_attempt
        if attempt is not None:
            target_rows.append(attempt)
    if not target_rows:
        target_rows = list(
            db.execute(
                select(BulkAIUploadFile)
                .where(BulkAIUploadFile.bulk_upload_id == bulk.id)
                .order_by(BulkAIUploadFile.created_at.asc())
            ).scalars().all()
        )

    # Names already taken by this user's other decks, so a derived name can be
    # made unique without disturbing them.
    taken: dict[str, str] = {
        row.normalized_name: str(row.id)
        for row in db.execute(
            select(Deck)
            .where(Deck.user_id == user.id)
            .where(Deck.is_deleted.is_(False))
        ).scalars().all()
        if row.normalized_name
    }

    updated: list[dict] = []
    skipped: list[dict] = []
    carried_unit: int | None = None

    for file_record in target_rows:
        deck = db.get(Deck, file_record.created_deck_id) if file_record.created_deck_id else None
        if deck is None:
            skipped.append({"file": file_record.original_filename, "reason": "no deck"})
            continue

        text = None
        if file_record.storage_key:
            try:
                # Stream to disk and parse from there, so a whole-book retitle
                # does not hold every chapter's PDF in memory at once.
                pdf_path = materialise_upload_file(storage, file_record.storage_key)
            except (FileNotFoundError, StorageError, OSError) as exc:
                skipped.append(
                    {"file": file_record.original_filename, "reason": f"source unreadable: {exc}"}
                )
                continue
            try:
                text = extract_text_from_pdf(pdf_path)
            finally:
                pdf_path.unlink(missing_ok=True)

        block = extract_nav_block(text)
        if block is not None and block.unit_no is not None:
            carried_unit = block.unit_no
        # A chapter that prints no chapter line of its own keeps its current name
        # and gains the unit — "Chapter 03 - Between Home and School" becomes
        # "Unit 3 · Between Home and School" rather than staying wrong.
        nav_title = compose_deck_title(
            block,
            carried_unit=carried_unit,
            derived_title=deck.name,
        )
        if not nav_title:
            skipped.append(
                {"file": file_record.original_filename, "reason": "no navigation block in source"}
            )
            if folder_id is not None and deck.folder_id != folder_id:
                deck.folder_id = folder_id
            continue

        old_name = deck.name
        final_name = nav_title
        if normalize_deck_name(final_name) != deck.normalized_name:
            suffix = 2
            while str(taken.get(normalize_deck_name(final_name), "")) not in ("", str(deck.id)):
                trimmed = nav_title[: max(1, 255 - len(f" ({suffix})"))].rstrip()
                final_name = f"{trimmed} ({suffix})"
                suffix += 1

        if deck.normalized_name:
            taken.pop(deck.normalized_name, None)
        deck.name = final_name[:255]
        deck.normalized_name = normalize_deck_name(deck.name)
        taken[deck.normalized_name] = str(deck.id)
        if folder_id is not None:
            deck.folder_id = folder_id
        file_record.extracted_title = final_name[:255]
        if file_record.child_file_id:
            child_row = db.get(BulkAIUploadChildFile, file_record.child_file_id)
            if child_row is not None:
                child_row.display_title = final_name[:255]
        if deck.description is None and file_record.extracted_description:
            deck.description = (file_record.extracted_description or "")[:5000] or None

        updated.append(
            {
                "deck_id": str(deck.id),
                "file": file_record.original_filename,
                "old_name": old_name,
                "new_name": deck.name,
            }
        )

    db.commit()
    return {
        "bulk_id": str(bulk.id),
        "updated_count": len(updated),
        "skipped_count": len(skipped),
        "folder_id": str(folder_id) if folder_id else None,
        "updated": updated,
        "skipped": skipped,
    }


@router.post("/bulk-ai-upload/{bulk_id}/cancel")
def cancel_bulk_ai_upload(
    bulk_id: uuid.UUID,
    file_id: uuid.UUID | None = None,
    user: User = Depends(bulk_import_or_session_user),
    db: Session = Depends(get_db),
):
    bulk = db.get(BulkAIUpload, bulk_id)
    if not bulk or bulk.user_id != user.id:
        raise HTTPException(status_code=404, detail="Bulk upload not found")

    if file_id:
        child_file = db.get(BulkAIUploadChildFile, file_id)
        file_record = None
        if child_file and child_file.bulk_upload_id == bulk.id:
            candidate_rows = db.execute(
                select(BulkAIUploadFile)
                .where(BulkAIUploadFile.child_file_id == child_file.id)
                .where(
                    BulkAIUploadFile.status.in_(
                        [
                            BulkAIUploadFileStatus.PENDING.value,
                            BulkAIUploadFileStatus.PROCESSING.value,
                        ]
                    )
                )
                .order_by(BulkAIUploadFile.created_at.desc())
            ).scalars().all()
            file_record = candidate_rows[0] if candidate_rows else child_file.latest_attempt
        else:
            file_record = db.get(BulkAIUploadFile, file_id)
            if file_record and file_record.bulk_upload_id == bulk.id:
                child_file = (
                    db.get(BulkAIUploadChildFile, file_record.child_file_id)
                    if file_record.child_file_id
                    else None
                )
        if not file_record or file_record.bulk_upload_id != bulk.id:
            raise HTTPException(status_code=404, detail="Bulk upload file not found")
        if file_record.status not in {
            BulkAIUploadFileStatus.PENDING.value,
            BulkAIUploadFileStatus.PROCESSING.value,
        }:
            raise HTTPException(status_code=400, detail="Only pending or running files can be canceled")
        file_record.status = BulkAIUploadFileStatus.STOPPED.value
        file_record.error_message = "File canceled by user"
        file_record.completed_at = datetime.utcnow()
        latest_active_statuses = {
            BulkAIUploadFileStatus.PENDING.value,
            BulkAIUploadFileStatus.PROCESSING.value,
            BulkAIUploadFileStatus.STOPPED.value,
        }
        sibling_rows = _latest_bulk_attempt_rows(db, bulk.id)
        sibling_statuses = [(row.status or "").lower() for row in sibling_rows]
        if any(status == BulkAIUploadFileStatus.PROCESSING.value for status in sibling_statuses):
            bulk.status = BulkAIUploadStatus.PROCESSING.value
        elif any(status == BulkAIUploadFileStatus.PENDING.value for status in sibling_statuses):
            bulk.status = BulkAIUploadStatus.PENDING.value
        elif any(status == BulkAIUploadFileStatus.FAILED.value for status in sibling_statuses):
            bulk.status = BulkAIUploadStatus.FAILED.value
        elif any(status == BulkAIUploadFileStatus.STOPPED.value for status in sibling_statuses):
            bulk.status = BulkAIUploadStatus.STOPPED.value
        else:
            bulk.status = BulkAIUploadStatus.COMPLETED.value
        bulk.is_auto_stop = any(status in latest_active_statuses for status in sibling_statuses)
        if bulk.status != BulkAIUploadStatus.FAILED.value:
            bulk.error_message = None
        if bulk.status != BulkAIUploadStatus.COMPLETED.value:
            bulk.completed_at = None
        latest_child_attempt = _recompute_child_latest_attempt(db, child_file)
        db.commit()
        return {
            "id": str(bulk.id),
            "status": bulk.status,
            "canceled_file_id": str(child_file.id if child_file else file_id),
            "latest_attempt_id": str(latest_child_attempt.id) if latest_child_attempt else None,
        }

    bulk.is_auto_stop = True
    bulk.error_message = "Job stop requested by user"
    active_files = [
        file_record
        for file_record in _latest_bulk_attempt_rows(db, bulk.id)
        if file_record.status in {
            BulkAIUploadFileStatus.PENDING.value,
            BulkAIUploadFileStatus.PROCESSING.value,
        }
    ]
    stopped_at = datetime.utcnow()
    for file_record in active_files:
        file_record.status = BulkAIUploadFileStatus.STOPPED.value
        file_record.error_message = "Job canceled by user"
        file_record.completed_at = stopped_at
    all_rows = _latest_bulk_attempt_rows(db, bulk.id)
    all_statuses = [(row.status or "").lower() for row in all_rows]
    if any(status == BulkAIUploadFileStatus.PROCESSING.value for status in all_statuses):
        bulk.status = BulkAIUploadStatus.PROCESSING.value
    elif any(status == BulkAIUploadFileStatus.PENDING.value for status in all_statuses):
        bulk.status = BulkAIUploadStatus.PENDING.value
    elif any(status == BulkAIUploadFileStatus.FAILED.value for status in all_statuses):
        bulk.status = BulkAIUploadStatus.FAILED.value
    elif any(status == BulkAIUploadFileStatus.STOPPED.value for status in all_statuses):
        bulk.status = BulkAIUploadStatus.STOPPED.value
    else:
        bulk.status = BulkAIUploadStatus.COMPLETED.value
    bulk.is_auto_stop = any(
        status in {
            BulkAIUploadFileStatus.PENDING.value,
            BulkAIUploadFileStatus.PROCESSING.value,
            BulkAIUploadFileStatus.STOPPED.value,
        }
        for status in all_statuses
    )
    if bulk.status != BulkAIUploadStatus.COMPLETED.value:
        bulk.completed_at = None
    db.commit()
    return {
        "id": str(bulk.id),
        "status": bulk.status,
        "cancel_requested": True,
        "canceled_files": len(active_files),
    }


@router.get("/bulk-ai-upload/files/{file_id}/regeneration-preview")
def regeneration_preview(
    file_id: uuid.UUID,
    user: User = Depends(bulk_import_or_session_user),
    db: Session = Depends(get_db),
):
    """What a retry of this file would delete from its deck.

    Backs the confirmation popup: a retry clears every card, card state and
    review in the deck before regenerating, so the counts are shown first.
    """
    if user.role != "system_admin":
        raise HTTPException(
            status_code=403, detail="Only system admins can retry job records."
        )
    file_record = db.get(BulkAIUploadFile, file_id)
    if file_record is None:
        raise HTTPException(status_code=404, detail="Upload file not found")
    preview = deck_wipe_preview(db, file_record.created_deck_id)
    preview["file_id"] = str(file_id)
    return preview


@router.post("/bulk-ai-upload/{bulk_id}/purge")
def purge_bulk_ai_upload(
    bulk_id: uuid.UUID,
    user: User = Depends(bulk_import_or_session_user),
    db: Session = Depends(get_db),
):
    """Permanently delete a finished bulk upload and its bookkeeping rows.

    Decks the upload produced are kept — they are real study content; only the
    upload record, its child files, attempts, revision notes and jobs go away.
    Refuses while files or jobs are still running.
    """
    if user.role != "system_admin":
        raise HTTPException(
            status_code=403, detail="Only system admins can delete job records."
        )

    bulk = db.get(BulkAIUpload, bulk_id)
    if not bulk:
        raise HTTPException(status_code=404, detail="Bulk upload not found")

    try:
        counts = purge_bulk_upload(db, bulk)
    except PurgeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    logger.info("purge: bulk upload %s removed by %s", bulk_id, user.email)
    return {
        "id": str(bulk_id),
        "status": "purged",
        "records_removed": sum(
            value for key, value in counts.items() if key != "storage_objects"
        ),
        "counts": counts,
    }


@router.get("/jobs")
def list_jobs(
    user: User = Depends(bulk_import_or_session_user),
    limit: int = 20,
    db: Session = Depends(get_db),
):
    """List all jobs."""
    # Only system admin can list all jobs
    if user.role != "system_admin":
        raise HTTPException(status_code=403, detail="Admin only")

    jobs = db.execute(
        select(Job)
        .order_by(Job.created_at.desc())
        .limit(limit)
    ).scalars().all()

    return {
        "jobs": [
            {
                "id": str(j.id),
                "job_type": j.job_type,
                "status": j.status,
                "reference_id": str(j.reference_id) if j.reference_id else None,
                "total_items": j.total_items,
                "processed_items": j.processed_items,
                "failed_items": j.failed_items,
                "error_message": j.error_message,
                "started_at": j.started_at.isoformat() if j.started_at else None,
                "completed_at": j.completed_at.isoformat() if j.completed_at else None,
                "created_at": j.created_at.isoformat(),
            }
            for j in jobs
        ]
    }
