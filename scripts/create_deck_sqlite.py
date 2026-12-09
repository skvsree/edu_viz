#!/usr/bin/env python3
"""Create a portable SQLite database for importing one EduViz deck.

Tables: metadata(key, value), flashcards(front, back, source_label),
mcqs(question, explanation, options, answer_index, source_label),
revision_notes(content).
"""

import argparse
import json
import sqlite3
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--title", required=True)
    parser.add_argument("--grade-no", required=True, type=int)
    parser.add_argument("--chapter-no", type=int)
    parser.add_argument("--chapter-title")
    parser.add_argument("--subject")
    parser.add_argument("--description", default="")
    parser.add_argument("--flashcards", type=Path, help="JSON array with front/back fields")
    parser.add_argument("--mcqs", type=Path, help="JSON array with question/options/answer_index fields")
    parser.add_argument("--revision-notes", type=Path, help="Plain text notes file")
    args = parser.parse_args()

    args.output.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(args.output) as conn:
        conn.executescript("""
            CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE flashcards (front TEXT NOT NULL, back TEXT NOT NULL, source_label TEXT);
            CREATE TABLE mcqs (question TEXT NOT NULL, explanation TEXT NOT NULL,
                options TEXT NOT NULL, answer_index INTEGER NOT NULL, source_label TEXT);
            CREATE TABLE revision_notes (content TEXT NOT NULL);
        """)
        metadata = {
            "title": args.title,
            "grade_no": str(args.grade_no),
            "chapter_no": str(args.chapter_no) if args.chapter_no else "",
            "chapter_title": args.chapter_title or "",
            "subject": args.subject or "",
            "description": args.description,
        }
        conn.executemany("INSERT INTO metadata VALUES (?, ?)", metadata.items())
        if args.flashcards:
            cards = json.loads(args.flashcards.read_text(encoding="utf-8"))
            conn.executemany("INSERT INTO flashcards VALUES (?, ?, ?)", [
                (item["front"], item["back"], item.get("source_label")) for item in cards
            ])
        if args.mcqs:
            items = json.loads(args.mcqs.read_text(encoding="utf-8"))
            conn.executemany("INSERT INTO mcqs VALUES (?, ?, ?, ?, ?)", [
                (item["question"], item.get("explanation", ""), json.dumps(item["options"]),
                 item["answer_index"], item.get("source_label")) for item in items
            ])
        if args.revision_notes:
            conn.execute("INSERT INTO revision_notes VALUES (?)", (
                args.revision_notes.read_text(encoding="utf-8"),
            ))


if __name__ == "__main__":
    main()
