#!/usr/bin/env python3
"""Build one transferable EduViz deck bundle from a source PDF via DeepSeek.

This is the portable-deck generator: it reads a PDF, generates flashcards and
MCQs with DeepSeek using the *same* prompting and pass loop as the bulk-ai-upload
pipeline (``build_iterative_study_pack_prompt`` + the modes x rounds x pass_items
plan), and writes a self-contained SQLite ``.db`` bundle.

The ``.db`` is the transferable artifact: it carries only metadata, cards and
optional revision notes — no folder_id, owner, org or other environment-specific
IDs. Any edu_viz instance can import it with

    curl -X POST -H "X-Api-Key: $BULK_IMPORT_API_KEY" \
        -F "file=@deck.db" -F "folder_id=<destination-folder-uuid>" \
        https://<instance>/api/v1/import/sqlite-deck

where the destination folder (the "path to import to") is supplied by the
importer, per environment.

Run from the repo root (the script chdirs there itself) so the app config and
``.env`` (AI_PROVIDER/AI_API_KEY) resolve. Example:

    python3 scripts/generate_deck_deepseek.py \
        --pdf https://ncert.nic.in/textbook/pdf/jesc104.pdf \
        --grade-no 10 --chapter-no 4 --subject Science \
        --chapter-title "Carbon and its Compounds" \
        --output /tmp/jesc104.deck.db
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import tempfile
import urllib.request
import uuid
from pathlib import Path

# --------------------------------------------------------------------------- #
# Resolve the app before importing any app.* module: settings loads .env from
# the process CWD, so we must be in the repo root.
# --------------------------------------------------------------------------- #
PROJECT_ROOT = Path(__file__).resolve().parents[1]
os.chdir(PROJECT_ROOT)
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.core.config import settings  # noqa: E402
from app.services.ai_generation import (  # noqa: E402
    AICredential,
    AIGenerationError,
    build_iterative_study_pack_prompt,
    build_title_generation_prompt,
    get_study_pack_provider,
    merge_study_packs,
    opencode_session_id,
    parse_title_generation_json,
)

SOURCE_LABEL = "bulk-ai-upload"  # matches the bulk-ai-upload path so cross-env dedup works


# --------------------------------------------------------------------------- #
# PDF text extraction (mirrors job_worker.extract_text_from_pdf, kept local so
# this script does not import the heavy job_worker/app.models module tree).
# --------------------------------------------------------------------------- #
def extract_text_from_pdf(path: Path) -> str:
    # Prefer PyMuPDF: it is substantially faster and uses less CPU than pypdf
    # for the large NCERT PDFs. Fall back to pypdf only if PyMuPDF fails.
    try:
        import pymupdf
        doc = pymupdf.open(str(path))
        parts = []
        for page in doc:
            text = page.get_text()
            if text:
                parts.append(text)
        if parts:
            return "\n".join(parts)
    except Exception as exc:  # noqa: BLE001 - surface a clean message below
        print(f"! pymupdf failed for {path}: {exc}", file=sys.stderr)
    try:
        import pypdf
        reader = pypdf.PdfReader(str(path))
        parts = []
        for page in reader.pages:
            text = page.extract_text()
            if text:
                parts.append(text)
        if parts:
            return "\n".join(parts)
    except Exception as exc:
        print(f"! pypdf failed for {path}: {exc}", file=sys.stderr)
    return ""


def split_text_for_ai_upload(text: str, *, max_chars: int, overlap_chars: int) -> list[str]:
    """Paragraph-aware chunking (mirrors job_worker._split_text_for_ai_upload)."""
    source = (text or "").strip()
    if not source:
        return []
    paragraphs = [p.strip() for p in source.split("\n\n") if p.strip()]
    if not paragraphs:
        paragraphs = [source]

    chunks: list[str] = []
    current = ""
    for paragraph in paragraphs:
        candidate = f"{current}\n\n{paragraph}".strip() if current else paragraph
        if len(candidate) <= max_chars:
            current = candidate
            continue
        if current:
            chunks.append(current)
        if len(paragraph) <= max_chars:
            current = paragraph
            continue
        start = 0
        while start < len(paragraph):
            end = min(len(paragraph), start + max_chars)
            piece = paragraph[start:end].strip()
            if piece:
                chunks.append(piece)
            if end >= len(paragraph):
                break
            start = max(0, end - overlap_chars)
        current = ""
    if current:
        chunks.append(current)
    return chunks


# --------------------------------------------------------------------------- #
# Generation (DeepSeek + bulk-ai-upload prompting + passes).
# --------------------------------------------------------------------------- #
def generate_study_pack(
    chunks: list[str],
    *,
    provider,
    credential,
    modes: tuple[str, ...],
    rounds: int,
    pass_items: int,
    log=print,
):
    aggregate = merge_study_packs()
    for chunk_index, chunk in enumerate(chunks, start=1):
        before = (len(aggregate.flashcards), len(aggregate.mcqs))
        for round_index in range(1, rounds + 1):
            round_pack = merge_study_packs()
            for mode in modes:
                prompt = build_iterative_study_pack_prompt(
                    chunk,
                    mode=mode,
                    existing_flashcards=[f.front for f in aggregate.flashcards[-15:]],
                    existing_mcqs=[m.question for m in aggregate.mcqs[-15:]],
                    max_flashcards=pass_items,
                    max_mcqs=pass_items,
                )
                try:
                    pack = provider.generate_from_prompt(prompt, credential)
                except AIGenerationError as exc:
                    log(f"  chunk {chunk_index}/{len(chunks)} round={round_index} "
                        f"mode={mode}: FAILED {str(exc)[:160]}")
                    continue
                round_pack = merge_study_packs(round_pack, pack)
            aggregate = merge_study_packs(aggregate, round_pack)
        after = (len(aggregate.flashcards), len(aggregate.mcqs))
        log(f"  chunk {chunk_index}/{len(chunks)}: "
            f"+{after[0] - before[0]} FC +{after[1] - before[1]} MCQ "
            f"(total {after[0]}/{after[1]})")
    return aggregate


def generate_title(text: str, filename: str, *, provider, credential, log=print):
    try:
        prompt = build_title_generation_prompt(text[:12000], filename)
        raw = provider.generate_text(prompt, credential)
        title, description = parse_title_generation_json(raw)
        if title:
            return title, (description or "")
    except AIGenerationError as exc:
        log(f"  title generation failed, using filename fallback: {str(exc)[:120]}")
    return Path(filename).stem[:250], ""


# --------------------------------------------------------------------------- #
# Portable bundle writer (same schema the sqlite-deck importer reads).
# --------------------------------------------------------------------------- #
def write_deck_db(
    output: Path,
    *,
    title: str,
    grade_no: int,
    chapter_no: int | None,
    chapter_title: str | None,
    subject: str | None,
    description: str,
    flashcards: list,
    mcqs: list,
    revision_notes: str | None,
) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    tmp = output.with_name(output.name + ".tmp")
    tmp.unlink(missing_ok=True)
    conn = sqlite3.connect(tmp)
    try:
        conn.executescript(
            """
            CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE flashcards (front TEXT NOT NULL, back TEXT NOT NULL, source_label TEXT);
            CREATE TABLE mcqs (question TEXT NOT NULL, explanation TEXT NOT NULL,
                options TEXT NOT NULL, answer_index INTEGER NOT NULL, source_label TEXT);
            CREATE TABLE revision_notes (content TEXT NOT NULL);
            """
        )
        metadata = {
            "title": title[:255],
            "grade_no": str(grade_no),
            "chapter_no": str(chapter_no) if chapter_no else "",
            "chapter_title": (chapter_title or "")[:255],
            "subject": subject or "",
            "description": (description or "")[:500],
        }
        conn.executemany("INSERT INTO metadata VALUES (?, ?)", metadata.items())
        conn.executemany(
            "INSERT INTO flashcards VALUES (?, ?, ?)",
            [(f.front, f.back, SOURCE_LABEL) for f in flashcards],
        )
        conn.executemany(
            "INSERT INTO mcqs VALUES (?, ?, ?, ?, ?)",
            [
                (m.question, m.explanation, json.dumps(m.options), m.answer_index, SOURCE_LABEL)
                for m in mcqs
            ],
        )
        if revision_notes is not None:
            conn.execute("INSERT INTO revision_notes VALUES (?)", (revision_notes,))
        conn.commit()
    finally:
        conn.close()
    os.replace(tmp, output)


def resolve_pdf(arg: str) -> Path:
    """Return a local Path for a PDF given as a path or an http(s) URL."""
    if arg.startswith(("http://", "https://")):
        suffix = Path(arg.split("?", 1)[0]).suffix or ".pdf"
        handle = tempfile.NamedTemporaryFile(suffix=suffix, delete=False, prefix="eduviz-src-")
        try:
            print(f"downloading {arg}", flush=True)
            with urllib.request.urlopen(arg, timeout=120) as resp, open(handle.name, "wb") as out:
                out.write(resp.read())
        except Exception:
            handle.close()
            Path(handle.name).unlink(missing_ok=True)
            raise
        finally:
            handle.close()
        return Path(handle.name)
    return Path(arg)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--pdf", required=True, help="source PDF path or http(s) URL")
    ap.add_argument("--output", required=True, help="output .db bundle path")
    ap.add_argument("--grade-no", required=True, type=int, help="grade number (required by importer)")
    ap.add_argument("--chapter-no", type=int, default=None)
    ap.add_argument("--chapter-title", default=None)
    ap.add_argument("--subject", default=None)
    ap.add_argument("--title", default=None, help="override auto-generated deck title")
    ap.add_argument("--description", default=None, help="override auto-generated description")
    ap.add_argument("--revision-notes", default=None, help="optional plain-text notes file")
    ap.add_argument("--pass-items", type=int, default=None)
    ap.add_argument("--pass-rounds", type=int, default=None)
    ap.add_argument("--max-chars", type=int, default=None)
    ap.add_argument("--overlap-chars", type=int, default=None)
    ap.add_argument("--limit-chunks", type=int, default=0, help="smoke test: stop after N chunks")
    ap.add_argument("--fast", action="store_true", help="optimized generation: merged mode, 1 round, larger chunks")
    args = ap.parse_args()

    provider_name = (settings.ai_provider or "deepseek").strip().lower()
    if not settings.ai_api_key:
        print("error: AI_API_KEY is not set in .env", file=sys.stderr)
        return 2

    # Bulk-ai-upload pass plan (env overrides the app defaults in .env).
    if args.fast:
        # One merged pass per chunk instead of 3 modes x 3 rounds = 9 calls.
        modes = ("merged",)
        pass_items = args.pass_items or 8
        pass_rounds = args.pass_rounds or 1
        max_chars = args.max_chars or 10000
        overlap_chars = args.overlap_chars or 500
    else:
        modes = ("merged",) if getattr(settings, "ai_merge_modes", False) else ("core", "mechanisms", "traps")
        pass_items = args.pass_items or max(1, int(getattr(settings, "ai_pass_items", 6) or 1))
        pass_rounds = args.pass_rounds or max(1, int(getattr(settings, "ai_pass_rounds", 3) or 1))
        max_chars = args.max_chars or max(1000, int(getattr(settings, "ai_chunk_chars", 6000) or 6000))
        overlap_chars = args.overlap_chars or max(0, int(getattr(settings, "ai_chunk_overlap_chars", 800) or 800))

    pdf_path = resolve_pdf(args.pdf)
    text = extract_text_from_pdf(pdf_path)
    if pdf_path.name.startswith("eduviz-src-"):
        pdf_path.unlink(missing_ok=True)  # temp download, clean it up
    if not text.strip():
        print("error: no text extracted from PDF", file=sys.stderr)
        return 1

    chunks = split_text_for_ai_upload(text, max_chars=max_chars, overlap_chars=overlap_chars)
    if args.limit_chunks:
        chunks = chunks[: args.limit_chunks]
    if not chunks:
        print("error: no usable text chunks", file=sys.stderr)
        return 1

    print(f"provider={provider_name} model={getattr(settings, 'ai_model', '') or 'default'} "
          f"chunks={len(chunks)} modes={','.join(modes)} rounds={pass_rounds} items={pass_items}",
          flush=True)

    credential = AICredential(
        provider=provider_name,
        auth_type="api_key",
        secret=settings.ai_api_key,
    )
    provider = get_study_pack_provider(
        provider_name,
        session_id=opencode_session_id(f"gen-deck-{uuid.uuid4().hex[:12]}"),
    )

    pack = generate_study_pack(
        chunks,
        provider=provider,
        credential=credential,
        modes=modes,
        rounds=pass_rounds,
        pass_items=pass_items,
    )
    if not pack.flashcards and not pack.mcqs:
        print("error: generation produced no cards", file=sys.stderr)
        return 1

    title = args.title
    description = args.description or ""
    if not title:
        title, generated_description = generate_title(
            text, Path(args.pdf).name, provider=provider, credential=credential
        )
        description = description or generated_description

    revision_notes = None
    if args.revision_notes:
        revision_notes = Path(args.revision_notes).read_text(encoding="utf-8")

    write_deck_db(
        Path(args.output),
        title=title,
        grade_no=args.grade_no,
        chapter_no=args.chapter_no,
        chapter_title=args.chapter_title,
        subject=args.subject,
        description=description,
        flashcards=pack.flashcards,
        mcqs=pack.mcqs,
        revision_notes=revision_notes,
    )

    print(f"\nwrote {args.output}")
    print(f"  deck: {title} (grade {args.grade_no}"
          f"{f', chapter {args.chapter_no}' if args.chapter_no else ''})")
    print(f"  flashcards={len(pack.flashcards)} mcqs={len(pack.mcqs)}")
    print("  import with: POST /api/v1/import/sqlite-deck  (folder_id = destination)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
