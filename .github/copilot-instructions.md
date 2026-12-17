# Copilot instructions for medical_exp_deduction_calc

This repo implements an OCR-driven workflow for medical receipts used in tax deduction workflows. The core logic is not a generic Python app: it is a receipt-processing pipeline that combines PaddleOCR, structured extraction, normalization, SQLite persistence, and a human review loop.

## Build, test, and lint

Use Python 3.11+ and the project-managed `uv` environment. Dependencies are declared in
`pyproject.toml` and pinned in `uv.lock`.

```bash
uv sync
```

Run the app:

```bash
# Watch a folder for new images
uv run main.py --watch --use-watchdog --input-dir ~/Downloads/receipts --output-dir output_json

# Polling mode for the same workflow
uv run main.py --watch --input-dir ~/Downloads/receipts --output-dir output_json

# Process one image
uv run python main.py --input-dir ~/Downloads/receipts --image-name IMG_001.jpg

# Process one OCR JSON file into structured output
uv run main.py --input-json path/to/ocr_data.json --output-dir output_json

# Start the review UI
uv run main.py --serve --db-path data/db.sqlite3

# Initialize or migrate the SQLite schema
uv run python -m app.db_migrations init --db-path data/db.sqlite3
```

Run tests:

```bash
uv run pytest -q
uv run pytest tests/test_normalization.py -v
uv run pytest tests/test_normalization.py::test_parse_amount_numeric -v
uv run pytest tests/test_calc.py -q
uv run pytest tests/test_web.py -q
uv run pytest -k "test_parse" -v
uv run python tasks/issue_4/run_e2e.py
uv run pytest tests/test_migrations.py tests/test_db.py -q
uv run pytest tests/test_template_history_reference.py tests/test_coordinate_service.py -q
uv run pytest tests/test_correction_proposal_service.py tests/test_correction_approval_service.py tests/test_cli_approval.py -q
uv run pytest tests/test_watch_controller.py tests/test_watcher_integration.py -q
uv run pytest tests/test_receipt_processor.py tests/test_image_processing_service.py -q
```

Format and lint checks:

```bash
uv run black --check .
uv run black path/to/file.py
```

Project defaults from `pyproject.toml`: Black is configured with `line-length = 119`.
There is no separate configured Ruff/flake8 lint step; use Black as the repository formatting check.

## High-level architecture

The system is organized as a pipeline rather than a monolith:

- `main.py` is the entrypoint for CLI, directory watching, single-image processing, and the FastAPI review UI.
- `app/args.py` centralizes CLI config and defaults to `CUDA_VISIBLE_DEVICES=-1` so OCR runs CPU-first unless explicitly overridden.
- `app/image_resize.py` and `app/ocr_pipeline.py` handle image resizing/grayscale and PaddleOCR text/box extraction.
- `app/coord_normalizer.py` converts absolute OCR coordinates into relative coordinates to account for photography offsets and uses confidence gating (`low_confidence` when the top element is below 0.8).
- `app/llm_extractor.py` plus `app/structural_parser.py` convert OCR output into a structured receipt model and apply clinic/template corrections.
- `app/normalization.py` canonicalizes dates, amounts, and clinic names (including Japanese-era and kanji-based values).
- `app/services/` contains the orchestration layer for receipt processing, template matching, and DB-backed business logic.
- `app/db.py` and `docs/schema.sql` are the persistence boundary for receipts, clinic templates, coordinate corrections, and user feedback.
- `app/web/server.py` exposes the review UI where users verify/correct extraction results.
- `app/calc.py` contains pure monthly-list calculations; `app/services/receipt_list_service.py` loads the JSON-backed list and persists per-row compensation values.

The practical flow is:

```text
receipt image
  -> resize/grayscale
  -> PaddleOCR text + coordinates
  -> coordinate normalization + low_confidence gating
  -> LLM/mock structuring + template matching
  -> normalization (date/amount/clinic)
  -> JSON output + SQLite persistence
  -> review UI for human corrections
  -> template learning for future receipts
```

Two processing paths matter in practice:

1. Image -> structured JSON: `main.py -> processor.py -> ImageProcessingService` (or
   `ReceiptProcessor` for watcher processing) -> OCR -> extraction/normalization -> persistence/output.
2. Existing OCR JSON -> structured data: `main.py -> structural_parser.process_input_json()` -> the
   same extraction/normalization/persistence/output stages.

Before implementation, route changes through the existing responsibility boundary:

- Read the matching `.hermes/rules/*.md` file before changing CLI/watcher behavior, OCR preprocessing,
  coordinate/date anchors, monthly compensation, or template-history behavior.
- Read the matching `specs/*-spec.md` and `tasks/<issue>/` material for issue-specific compatibility rules.
- Put CLI argument and environment defaults in `app/args.py`; put image orchestration in
  `app/services/image_processing_service.py` or `ReceiptProcessor`; put SQLite CRUD in `app/db.py`.
- Keep `main.py` and `app/web/server.py` thin. Web receipt mutations belong in `ReceiptUpdater`/
  `OCRCoordinateService`, template basis changes in `TemplateAdminService`, and monthly JSON operations
  in `ReceiptListService`.
- Treat `docs/schema.sql` as the schema source of truth and make every schema change idempotent in
  `app/db_migrations.py`; update both files together.

Preserve that layering when changing code: OCR, normalization, persistence, and review UI each have distinct responsibilities.
`main.py` and `app/args.py` are the CLI boundary; put processing orchestration in `app/services/` and SQLite
CRUD in `app/db.py` rather than in routes or parser functions.
Date-anchor normalization is an image/watcher-only follow-up; the existing-JSON path intentionally retains
topmost-based coordinates for compatibility. Do not re-run `process_input_json()` after applying an anchor:
that path inserts a receipt, so reprocessing can create a duplicate. Persist coordinate synchronization through
the existing database update path instead.

## Key conventions

- For change-sensitive behavior, use the repository documentation in this precedence:
  `.hermes/rules/<topic>.md` for canonical operational rules, `specs/<feature>-spec.md` or
  `tasks/<issue>/` for issue-specific compatibility, then `README.md`/`AGENTS.md` for the broad overview.
  Do not infer behavior only from a single implementation file when a matching rule or spec exists.

- Prefer the service/repository boundary already in `app/services/` and `app/db.py` instead of embedding DB logic in the web UI or parser layer.
- Keep CLI behavior centralized in `app/args.py`; when adding options, follow the existing `--watch`, `--input-json`, `--serve`, and `--db-path` patterns.
- Route Web-only mutations through `WatchController`; its non-blocking `_scan_lock` serializes scan state with folder, database,
  preprocessing, and image-upload changes. Do not mutate watch state directly from FastAPI handlers.
- `app/web/server.py` should remain a thin route/DI boundary. Put receipt updates in `ReceiptUpdater`,
  coordinate feedback in `OCRCoordinateService`, template basis changes in `TemplateAdminService`, and monthly JSON
  operations in `ReceiptListService`.
- `docs/schema.sql` is the source of truth for SQLite structure; implement schema evolution through the idempotent migrations in `app/db_migrations.py`.
- When changing schema, update `docs/schema.sql` and `app/db_migrations.py` together. Keep SQLite foreign-key enforcement enabled,
  make migrations idempotent, and preserve the existing database file in tests and Web uploads.
- Keep output naming stable: `{stem}_{mtime}-raw_data.json`,
  `{stem}_{mtime}-raw_data.preprocessed.json`, and
  `{stem}_{mtime}-structured_data.json`. Raw JSON and structured JSON have different
  roles and must not be reused as substitutes for one another.
- Preserve raw promotion semantics: only a successful preprocessed OCR result should be promoted through
  `app/raw_switch.py::promote_preprocessed_raw()`, retaining the first original as
  `*-raw_data.previous.json`. Do not bypass promotion in `process_input_json()`.
- Tests must not write to the repository's real `data/` directory. `tests/conftest.py` redirects `WatchController.DATA_DIR` and fails if `data/` changes; use temporary paths and the existing fixtures.
- Use `tmp_path`/`tmp_path_factory` and the existing database fixtures for SQLite tests. The shared
  autouse fixture is designed to catch accidental writes to the repository's real `data/` directory.
- For JSON name/date/amount behavior, start with `tests/test_normalization.py`; for coordinate/date-anchor
  behavior use `tests/test_coord_normalizer.py`, `tests/test_date_anchor.py`, and `tests/test_date_anchor_branches.py`.
- For Web behavior use `tests/test_web.py`; for watcher/Web watch state use `tests/test_watch_controller.py`
  and `tests/test_watcher_integration.py`.
- Template matching is proximity-first and coordinate-aware. The repo uses hybrid matching: exact clinic name match, then text similarity, then layout-based matching (50px proximity / 60% field match).
- Coordinate bases must stay consistent: templates are marked `topmost` or `date` with `coord_basis`. The admin flow only supports a guarded topmost-to-date transition when a date box is learned; use `TemplateAdminService` and the existing transactional DB operation rather than editing template coordinates or basis directly.
- When a date-basis template is corrected from the Web UI, convert the corrected coordinates into date basis and keep `coord_basis='date'`. If the receipt or date anchor cannot identify a unique date basis, do not write corrected template coordinates or change the basis.
- `low_confidence` receipts (topmost OCR confidence below 0.8) skip coordinate normalization and may trigger one preprocessing OCR retry when enabled. User corrections are still recorded, but template learning is skipped for these receipts.
- OCR and preprocessing are CPU-oriented: `app/args.py` sets `CUDA_VISIBLE_DEVICES=-1` by default. Preserve one-retry behavior for preprocessing and retain both raw JSON variants for comparison.
- Do not rerun `process_input_json()` after date-anchor normalization. It inserts a receipt and can create duplicates; synchronize persisted OCR coordinates with `update_receipt_ocr_json_by_source()` instead.
- Web serving is intentionally local and unauthenticated. Do not weaken the loopback-host guard or allow arbitrary host paths outside the home directory.
- Atomic JSON writes and stable-file checks are part of the pipeline; preserve the existing output naming and file-size stability behavior when changing watcher or writer code.
- Monthly-list compensation is per receipt, stored in the `compensation` key of structured JSON.
  Calculate row contribution as `max(0, amount - compensation)` and sum those row contributions;
  do not first sum amounts and subtract a monthly compensation total.
- Keep formatting consistent with existing imports and Black style: stdlib -> third-party -> local; line length is 119.
- Detailed changing rules live in `.hermes/rules/`:
  - `.hermes/rules/cli.md`: CLI and Web operational behavior
  - `.hermes/rules/coordinate-normalization.md`: coordinate bases, date anchors, and correction synchronization
  - `.hermes/rules/ocr-preprocessing.md`: retry conditions and output naming
  - `.hermes/rules/monthly-list-calculation.md`: monthly list filtering and compensation-based contribution calculations
  - `.hermes/rules/design-decisions.md`: cross-cutting compatibility decisions
- Prefer targeted validation (`uv run pytest tests/...` or `uv run pytest -k <pattern>`) before broader runs.
- `tests/conftest.py` redirects `WatchController.DATA_DIR` to an isolated temporary directory and
  fails the suite if the real `data/` directory changes. Use `tmp_path`/`tmp_path_factory` and the
  existing DB fixtures rather than writing fixed paths under `data/`.
- For correction proposals, test the shared proposal/service flow before UI wiring:
  `CorrectionProposalService` computes candidates, while `CorrectionApprovalService` owns Web approval
  orchestration and `approve()` is the only explicit DB/JSON mutation path.

## Where to start for focused changes

- CLI/watch/UI entry behavior: `main.py`, `app/args.py`, `app/watcher.py`, `app/web/server.py`
- OCR and preprocessing: `app/ocr_pipeline.py`, `app/image_preprocessing.py`, `app/image_resize.py`
- Coordinates and date anchors: `app/coord_normalizer.py`, `app/date_anchor.py`, `app/coord_search.py`
- Extraction and normalization: `app/structural_parser.py`, `app/llm_extractor.py`, `app/normalization.py`
- Persistence and migrations: `app/db.py`, `app/db_migrations.py`, `docs/schema.sql`
- Web receipt and template updates: `app/services/receipt_*`, `app/services/template_admin_service.py`,
  `app/services/ocr_coordinate_service.py`, `app/services/template_history_reference.py`
- Monthly list: `app/calc.py`, `app/services/receipt_list_service.py`, `app/web/templates/list*.html`

Use these focused test selectors for the corresponding behavior:

```bash
uv run pytest tests/test_normalization.py -v
uv run pytest tests/test_coord_normalizer.py tests/test_date_anchor.py tests/test_date_anchor_branches.py -q
uv run pytest tests/test_image_preprocessing.py tests/test_ocr_pipeline.py -q
uv run pytest tests/test_web.py tests/test_watch_controller.py tests/test_watcher_integration.py -q
uv run pytest tests/test_calc.py tests/test_migrations.py tests/test_db.py -q
uv run pytest tests/test_args.py tests/test_receipt_processor.py tests/test_image_processing_service.py -q
uv run pytest tests/test_raw_switch.py tests/test_template_history_reference.py tests/test_coordinate_service.py -q
uv run pytest tests/test_normalization.py::test_parse_amount_numeric -v
uv run pytest -k "test_parse" -v
```

## Change-sensitive invariants

- Keep OCR and JSON stages separate: raw OCR JSON is coordinate-bearing input, while structured JSON is normalized
  extracted output. Do not substitute one for the other or promote a preprocessed raw file except through
  `app/raw_switch.py`.
- Preserve the existing coordinate bases. A `topmost` template may only be handled against topmost/raw coordinates;
  a `date` template must not receive topmost-based field overwrites, and date-basis corrections must remain date-basis.
- Preserve DB/JSON synchronization after date-anchor normalization. Call the existing
  `update_receipt_ocr_json_by_source()` path; do not call `process_input_json()` again for that receipt.
- Keep preprocessing to at most one retry per image. Preserve both raw variants during verification, then promote
  only a successful preprocessed result and retain the original as `-raw_data.previous.json`.
- Keep monthly compensation stored per receipt and calculate totals as a sum of
  `max(0, amount - compensation)` per row. Do not implement a monthly compensation total as a second subtraction.
- Keep Web mutations loopback-only and limited to paths under the user's home directory. Preserve the non-blocking
  watch-lock behavior; route HTTP changes through `WatchController` instead of mutating watcher state from handlers.
- Schema changes are coupled: update `docs/schema.sql` and `app/db_migrations.py` together, make migrations idempotent,
  enable foreign keys, and verify existing DBs as well as fresh installations.

## Project-specific notes

- `README.md`, `AGENTS.md`, `GEMINI.md`, and `QWEN.md` all describe the same core design: OCR-first receipt processing with SQLite-backed persistence and a human review loop.
- The app intentionally learns from user correction history to improve clinic-specific templates over time; changes around correction feedback, coordinate matching, and low-confidence handling should be treated as sensitive behavior.
- This repo already includes web/browser tooling in `.mcp.json` (`playwright` plus `code-review-graph` / `better-code-review-graph`), so browser validation and code-relationship tracing are available when working on the FastAPI review UI or template logic.
- Canonical repository-specific rules live in `.hermes/rules/`; consult them before changing CLI/watch behavior, OCR preprocessing, coordinate/date anchors, monthly-list calculations, or template-history display.
- For feature specs, prefer the repository's feature-name convention under `specs/{feature}-spec.md`; implementation plans are commonly kept under `tasks/{issue}/`.

## Browser validation

- Use the Playwright MCP server for FastAPI/Jinja2 UI changes, especially `/`, `/list`, `/list/table`, `/admin/templates`, and watch-control interactions.
- Start the app with `uv run main.py --serve --db-path data/db.sqlite3` and validate it at loopback only; the application rejects non-loopback hosts because it has no authentication.
- Prefer browser checks for htmx behavior, form submissions, table refreshes, sorting, compensation updates, and month/name filtering.

## Configured MCP servers

The repository's `.mcp.json` configures Playwright for browser validation and code-review-graph/better-code-review-graph for repository relationship analysis.
For FastAPI/Jinja2 UI work, prefer Playwright against `127.0.0.1`; for structural code review or impact analysis, prefer the better-code-review-graph tools with an explicit `repo_root`.
