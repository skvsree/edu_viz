# TODO: Portable SQLite Deck Import

This is a handoff checklist for completing the per-PDF/per-deck SQLite import
work. The intended flow is: a generator creates one SQLite database per input
PDF/deck; an API call uploads that database and optionally supplies a destination
folder; EduViz creates or imports the deck with title/chapter metadata, cards,
MCQs, and usable revision notes.

## Current implementation

- [x] `scripts/create_deck_sqlite.py` creates a single SQLite file with
  `metadata`, `flashcards`, `mcqs`, and `revision_notes` tables.
- [x] Metadata supported by the builder: title, grade number, chapter number,
  chapter title, subject, and description.
- [x] Builder accepts JSON arrays for flashcards and MCQs and plain text for
  revision notes.
- [x] `POST /api/v1/import/sqlite-deck` requires the configured bulk import
  API key and imports one `.db` with metadata/cards/MCQs.
- [x] Optional folder association is supported; imported deck scope follows the
  folder (user scope for a user folder, org scope for an org folder). Current
  folder validation still requires a folder owned by the system-admin importer.
- [x] `revision_notes` text is validated, rendered as a PDF, stored using the
  configured backend, linked to the deck, and served through the existing
  access-checked Revision Notes download route.
- [x] SQLite schema/content validation and focused tests have been added; README
  now documents the contract and generator/API usage.
- [x] User confirmed one SQLite database per deck and expected workflow to
  validate/import decks that do not already exist.

## Pending implementation actions

### 1. Make the SQLite contract explicit and validate uploads

- [x] Document the exact schema in the README. Current
  expected columns are:
  - `metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL)` with `title` and
    `grade_no` required; `chapter_no`, `chapter_title`, `subject`, and
    `description` optional.
  - `flashcards(front TEXT NOT NULL, back TEXT NOT NULL, source_label TEXT)`.
  - `mcqs(question TEXT NOT NULL, explanation TEXT NOT NULL, options TEXT NOT
    NULL, answer_index INTEGER NOT NULL, source_label TEXT)` where `options` is
    a JSON array of exactly four non-empty strings and `answer_index` is 0–3.
  - `revision_notes(content TEXT NOT NULL)` with at most one row, when present.
- [x] Validate table and column names before querying them. Return a stable 400
  response for missing tables/columns, malformed SQLite files, invalid JSON,
  bad numeric metadata, invalid MCQs, or empty required text. Avoid exposing raw
  SQLite exception strings to clients.
- [x] Bound upload size and bound revision-note text size independently. Current
  endpoint caps upload at 64 MiB; choose/document an appropriate note limit.
- [x] Use SQLite read-only/query-only behavior and make sure temporary DB
  files are closed/cleaned for every error path.
- [x] Validate title/chapter-title length and positive grade/chapter numbers
  before creating records. Upper bounds for grade/chapter numbers remain open.

### 2. Persist revision notes in a user-visible way

- [x] Inspect how notes are exposed in `app/api/routers/bulk_ai_upload.py`,
  `app/services/revision_notes.py`, and the revision-note templates/routes.
- [x] Choose a compatible representation. Existing generated notes use a PDF
  object in configured storage and a `BulkAIUploadRevisionNote` row linked to a
  `BulkAIUpload`, child file, and deck. A text blob alone in SQLite is not
  currently visible to those flows.
- [x] Render uploaded note text as a PDF and save it through
  `app.services.storage.get_storage()` if the existing notes UI/download path
  requires a PDF. If the bulk upload linkage cannot be represented cleanly for
  this import, add a deck-level notes model/field and expose it through a
  deliberate UI/API path instead of creating fake upload records.
- [x] Preserve the notes content and associate it with the correct imported
  deck. Handle missing notes as a valid import.
- [x] Ensure failures during storage or DB writes do not leave a half-created
  deck or orphaned note object; define transaction/cleanup behavior.

### 3. Define deck identity, folder, and import semantics

- [x] Review `_import_chapter_deck` and `BulkImportDeckPayload` in
  `app/api/routers/bulk_import.py`. The SQLite endpoint currently delegates to
  the existing bulk importer, whose identity/default behavior is global-deck
  oriented and whose custom name is normalized.
- [x] User clarified imports are append-only and the expected command path is
  usually for non-existent decks. Re-imports append new unique cards, skip
  duplicates, and preserve an existing revision-notes PDF; this behavior is
  documented in the README.
- [ ] Verify folder ownership/access semantics. Current folder validation
  expects the folder to belong to the system-admin import owner; decide whether
  this matches automation usage and return a clear error for invalid IDs.
- [x] Confirm whether deck should be global or owned/private for this automation
  path. Keep permissions consistent with `Deck.access_level`, owner, and folder
  visibility rules.
- [ ] Consider using `chapter_title` in the final deck name/description or tags;
  it is currently passed into the payload but not used by `_import_chapter_deck`.
- [x] Return useful response fields, including deck ID/name, created/updated
  status, counts for flashcards/MCQs, and whether revision notes were saved.

### 4. Add coverage

- [x] Add focused tests in `tests/test_bulk_import.py` and
  `tests/test_revision_notes_download.py` for validation, storage, folder scope,
  and download behavior.
- [x] Add an endpoint-level successful SQLite import test with metadata,
  flashcards, MCQs, folder association, and revision-note PDF storage.
- [ ] Add coverage for builder output and remaining endpoint error cases.
- [ ] Cover API key missing/invalid, non-`.db` upload, over-size upload,
  corrupt DB, missing schema, missing required metadata, malformed MCQ options,
  out-of-range answer index, empty content, and invalid folder ID.
- [ ] Cover repeat-import behavior and ensure duplicate handling matches the
  chosen contract.
- [ ] Cover revision note persistence, association with the correct deck, and
  existing UI/download visibility.
- [ ] Keep test fixtures self-contained by creating SQLite databases under
  `tmp_path`; do not depend on production credentials or external storage.

### 5. Document generation and API usage

- [x] Add README documentation for the SQLite tables and metadata keys.
- [x] Include a concrete generator CLI example for one PDF/deck, including
  JSON inputs for cards/MCQs and optional revision notes.
- [x] Document upload via `POST /api/v1/import/sqlite-deck` with multipart
  `file`, optional `folder_id` query parameter, and the `X-Api-Key` header.
- [x] Clarify that the current endpoint accepts one SQLite deck per request;
  batch upload can be added later if needed.
- [x] State title/chapter metadata conventions and how the API maps them to
  EduViz deck fields.

## Verification remaining

- [x] Run the focused SQLite/import, revision-download, and migration tests
  (49 passing at last verification).
- [x] Run `./scripts/lint_pep8.sh` for the Python files changed.
- [x] Review `git diff` for endpoint validation, transaction safety, and any
  accidental changes to existing JSON import behavior.
- [ ] Full suite: 328 passed; unrelated `test_jobs_page_tab_counts_reflect_bulks_not_jobs`
  fails (expected 2 unique bulks, got 4). No jobs-page logic was changed here.
- [x] QA deployment: image rebuilt and app restarted; migration `0036_deck_revision_notes_pdf`
  applied. Container is running; `/` returned 200 and `/login` returned 302.
