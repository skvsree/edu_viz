#!/usr/bin/env python3
"""Render generic Edu-Viz infographic and slides templates into a chapter folder.

Output convention:
    <base-dir>/<chapter-name>/infographic/index.html
    <base-dir>/<chapter-name>/slides/index.html

The context JSON may contain separate ``infographic`` and ``slides`` objects.
If those keys are absent, the same context is used for both templates.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

PROJECT_ROOT = Path(__file__).resolve().parents[1]
TEMPLATES_DIR = PROJECT_ROOT / "app" / "templates"


def _chapter_dir(base_dir: Path, chapter_name: str) -> Path:
    name = chapter_name.strip()
    if not name:
        raise SystemExit("chapter-name must not be empty")
    rel = Path(name)
    if rel.is_absolute() or ".." in rel.parts:
        raise SystemExit("chapter-name must be a relative folder name without '..'")
    return base_dir / rel


def _render(env: Environment, template_name: str, context: dict, output: Path) -> None:
    html = env.get_template(template_name).render(**context)
    if not html.strip():
        raise SystemExit(f"rendered empty output for {template_name}")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(html, encoding="utf-8")
    print(f"wrote {output} ({len(html.encode('utf-8'))} bytes)")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--base-dir", required=True, help="parent directory for the chapter folder")
    ap.add_argument("--chapter-name", required=True, help="new chapter folder name")
    ap.add_argument("--context", required=True, help="JSON file with template context")
    args = ap.parse_args()

    context_path = Path(args.context)
    try:
        raw_context = json.loads(context_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"could not read context JSON: {exc}") from exc
    if not isinstance(raw_context, dict):
        raise SystemExit("context JSON must be an object")

    infographic_context = raw_context.get("infographic", raw_context)
    slides_context = raw_context.get("slides", raw_context)
    if not isinstance(infographic_context, dict) or not isinstance(slides_context, dict):
        raise SystemExit("infographic/slides context values must be objects")

    chapter_dir = _chapter_dir(Path(args.base_dir), args.chapter_name)
    env = Environment(loader=FileSystemLoader(str(TEMPLATES_DIR)), autoescape=False)

    _render(
        env,
        "edu_viz/infographic.html",
        infographic_context,
        chapter_dir / "infographic" / "index.html",
    )
    _render(
        env,
        "edu_viz/slides.html",
        slides_context,
        chapter_dir / "slides" / "index.html",
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
