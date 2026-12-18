# Edu-Viz prompt templates

Prompts are organized by **subject** and **output type** so each subject can have its own wording and each deliverable can evolve independently.

```
prompts/edu_viz/
  <subject>/
    <output-type>/
      <prompt-name>.md
```

Current prompts:

- `english/infographic/chapter.md` — Class VII English chapter/topic guide prompt
- `english/slides/slide-one.md` — Class VII English opening slide prompt
- `science/infographic/chapter.md` — Class VII Science chapter guide prompt
- `social-science/infographic/chapter.md` — Class VII Social Science chapter guide prompt

## Adding prompts

- Add a new subject directory when a subject needs its own prompt.
- Add an output-type directory such as `infographic/` or `slides/` under the subject.
- Keep prompt files focused on one output type; do not merge infographic and slide instructions into one file.
- Missing combinations (for example `science/slides/`) can be added when that output type is authored.

The generic HTML/JS templates that these prompts target live at:

- `app/templates/edu_viz/infographic.html`
- `app/templates/edu_viz/slides.html`

## Output layout

Keep each chapter's outputs together in a new folder named after the chapter, with self-contained `infographic/` and `slides/` subfolders:

```
<base-dir>/
  <chapter-name>/
    infographic/
      index.html
    slides/
      index.html
```

Use the renderer helper to create this layout from a context JSON file:

```bash
.venv/bin/python scripts/render_edu_viz.py \
  --base-dir /path/to/Edu-Viz \
  --chapter-name "01 - Chapter Title" \
  --context chapter-context.json
```

The context JSON may contain separate `infographic` and `slides` objects; if omitted, the same context is used for both templates.
