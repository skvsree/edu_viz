#!/usr/bin/env python3
"""Generate prod-style revision notes TEXT for one PDF.

Mirrors the prod revision-notes flow in app/services/revision_notes.py:
  1. AI synthesis first (DeepSeek reads full source -> topics + bullets)
  2. heuristic fallback (heading/paragraph bucketing + verbatim AI selector)

Output is a plain-text notes document (Markdown-ish), suitable for embedding
into a deck .db via the revision_notes table. Run from /opt/edu_viz so the
app config and .env (AI_PROVIDER/AI_API_KEY) resolve.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import uuid
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path("/opt/edu_viz")
os.chdir(PROJECT_ROOT)
sys.path.insert(0, str(PROJECT_ROOT))

import pypdf  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.services.ai_generation import AICredential, opencode_session_id  # noqa: E402
from app.services import revision_notes as RN  # noqa: E402
from app.services.text_cleaner import clean_ncert_text  # noqa: E402

_SENT_SPLIT = re.compile(r"(?<=[.!?])\s+")


def extract_text(pdf_path: Path) -> str:
    reader = pypdf.PdfReader(str(pdf_path))
    parts = [p.extract_text() for p in reader.pages]
    return "\n".join(t for t in parts if t)


def _fallback_bullets(topic: "RN.RevisionTopic", max_bullets: int = 5) -> list[str]:
    """Heuristic bullets when the verbatim AI selector produced nothing.

    Take the first couple of sentences from each source paragraph.
    """
    out: list[str] = []
    for para in topic.source_paragraphs or []:
        for sent in _SENT_SPLIT.split(para.strip()):
            sent = sent.strip()
            if sent:
                out.append(sent)
        if len(out) >= max_bullets:
            break
    return out[:max_bullets]


def format_notes(
    topics: list["RN.RevisionTopic"],
    final_sentence: str,
    chapter_label: str,
) -> str:
    lines = [f"# {chapter_label}", ""]
    for t in topics:
        lines.append(f"## {t.title}")
        bullets = (t.ai_bullets or []) or _fallback_bullets(t)
        for b in bullets:
            lines.append(f"- {b}")
        lines.append("")
    if final_sentence:
        lines.append(final_sentence)
    return "\n".join(lines).strip()


def generate_notes_text(
    pdf_path: Path,
    chapter_label: str,
    *,
    provider_name: str,
    credential: AICredential,
) -> tuple[str, bool]:
    """Return (notes_text, used_ai). Raises RuntimeError when unusable."""
    text = extract_text(pdf_path)
    text = clean_ncert_text(text)
    if not text or len(text.strip()) < 200:
        raise RuntimeError(f"source text too short ({len(text)} chars)")

    session_id = opencode_session_id(f"rev-{uuid.uuid4().hex[:12]}")

    topics, final_sentence, ai_generated = RN.generate_ai_topics(
        None,
        source_text=text,
        chapter_label=chapter_label,
        credential_provider_name=provider_name,
        credential=credential,
        session_id=session_id,
    )

    if not ai_generated:
        raw = RN.heuristic_topics(text, max_topics=9)
        topics = [t for t in raw if t.sections]
        topics = RN._attach_payloads(text, topics)
        for t in topics:
            bullets, used = RN.select_topic_recall_bullets(
                None,
                topic_title=t.title,
                source_paragraphs=t.source_paragraphs,
                credential_provider_name=provider_name,
                credential=credential,
                session_id=session_id,
            )
            t.ai_bullets = bullets if (used and bullets) else []
            t.ai_used = used
        final_sentence = (
            f"Generated on {datetime.utcnow().strftime('%Y-%m-%d')} from your uploaded deck."
        )

    if not topics:
        raise RuntimeError("no topics produced")

    return format_notes(topics, final_sentence, chapter_label), ai_generated


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--pdf", required=True, help="source PDF path")
    ap.add_argument("--chapter-label", default=None,
                    help="chapter/title label (default: PDF stem)")
    ap.add_argument("--output", required=True, help="output notes .txt path")
    args = ap.parse_args()

    provider_name = (settings.ai_provider or "deepseek").strip().lower()
    if not settings.ai_api_key:
        print("error: AI_API_KEY is not set in .env", file=sys.stderr)
        return 2
    credential = AICredential(
        provider=provider_name, auth_type="api_key", secret=settings.ai_api_key
    )

    pdf = Path(args.pdf)
    label = args.chapter_label or pdf.stem
    try:
        notes, used_ai = generate_notes_text(
            pdf, label, provider_name=provider_name, credential=credential
        )
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(notes, encoding="utf-8")
    print(f"wrote {out}  ({len(notes)} chars, {'AI' if used_ai else 'heuristic'})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
