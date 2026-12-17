# Copilot instructions for medical_exp_deduction_calc

This repository is an OCR-first medical receipt pipeline for Japanese tax-deduction data entry. It combines
PaddleOCR, receipt/clinic structuring, coordinate-aware template matching, SQLite persistence, and a local
FastAPI/Jinja2 human-review loop.

## Authoritative project sources

Use these in precedence order for change-sensitive work:

1. `.hermes/rules/*.md` for canonical operational behavior:
   - `cli.md`
   - `ocr-preprocessing.md`
   - `coordinate-normalization.md`
   - `monthly-list-calculation.md`
   - `template-history-reference.md`
   - `design-decisions.md`
2. `specs/*-spec.md` and `tasks/<issue>/` for issue-specific compatibility requirements.
3. `README.md`, `AGENTS.md`, `要件定義書.md`, and `docs/architecture/` for broader context.

Do not infer change-sensitive behavior from only one implementation file when matching rules or specs exist.

## Environment and commands

Python 3.11+ is required. The project uses `uv` and the versions pinned by `uv.lock`.

```bash
uv sync
uv run python main.py --input-dir ~/Downloads/receipts --image-name IMG_001.jpg
uv run main.py --input-json output_json/IMG-raw_data.json --db-path data/db.sqlite3
uv run python -m app.db_migrations init --db-path data/db.sqlite3
```

Watcher modes:

```bash
uv run main.py --watch --input-dir ~/Downloads/receipts --output-dir output_json
uv run main.py --watch --use-watchdog --input-dir ~/Downloads/receipts --output-dir output_json
```

Web UI; start it only on loopback because the application is intentionally unauthenticated:

```bash
uv run main.py --serve --host 127.0.0.1 --port 8000 --db-path data/db.sqlite3
```

Tests:

```bash
uv run pytest -q
uv run pytest tests/test_normalization.py -v
uv run pytest tests/test_normalization.py::test_parse_amount_numeric -v
uv run pytest tests/test_web.py -q
uv run pytest tests/test_calc.py tests/test_migrations.py tests/test_db.py -q
uv run pytest tests/test_coord_normalizer.py tests/test_date_anchor.py tests/test_date_anchor_branches.py -q
uv run pytest tests/test_watch_controller.py tests/test_watcher_integration.py -q
uv run pytest tests/test_receipt_processor.py tests/test_image_processing_service.py -q
uv run pytest tests/test_template_history_reference.py tests/test_coordinate_service.py -q
uv run pytest tests/test_correction_proposal_service.py tests/test_correction_approval_service.py tests/test_cli_approval.py -q
uv run pytest -k "test_parse" -v
uv run python tasks/issue_4/run_e2e.py
```

Formatting is the configured lint check:

```bash
uv run black --check .
uv run black path/to/file.py
```

Black uses `line-length = 119`; there is no separate Ruff or flake8 configuration.

## High-level architecture

`main.py` is the CLI/Web entrypoint. `app/args.py` owns argparse definitions and defaults.
`app/args.py` sets `CUDA_VISIBLE_DEVICES=-1` before PaddleOCR startup; OCR is CPU-first.

There are two processing paths:

1. Image to structured JSON:
   `main.py`/watcher -> `ReceiptProcessor` or `ImageProcessingService` -> resize/preprocess ->
   PaddleOCR -> coordinate normalization/date anchor -> `structural_parser` -> normalization ->
   SQLite/JSON persistence.
2. Existing OCR JSON to structured JSON:
   `main.py --input-json` -> `structural_parser.process_input_json()` -> extraction/normalization ->
   SQLite/JSON persistence.

Keep responsibilities separated:

- `app/ocr_pipeline.py`, `app/image_resize.py`, `app/image_preprocessing.py`: OCR/image stages.
- `app/coord_normalizer.py`, `app/date_anchor.py`, `app/coord_search.py`: coordinate bases and extraction.
- `app/llm_extractor.py`, `app/structural_parser.py`, `app/normalization.py`: structuring and canonicalization.
- `app/services/`: orchestration and the receipt/template/approval/watch business boundary.
- `app/db.py`: SQLite CRUD.
- `app/db_migrations.py` and `docs/schema.sql`: schema initialization and migration.
- `app/web/server.py`: thin FastAPI/Jinja2 route and dependency-injection boundary.
- `app/calc.py` and `app/services/receipt_list_service.py`: pure and JSON-backed monthly-list calculations.

The human-review loop is also a learning loop: Web/CLI corrections update correction history and may update
clinic templates. Coordinate feedback must therefore preserve the template's coordinate basis and low-confidence
gating.

## Change-sensitive conventions

### Processing and file boundaries

- Raw OCR JSON is coordinate-bearing input. Structured JSON is normalized extracted output. Never substitute
  one for the other.
- Stable output names are:
  - `{stem}_{mtime}-raw_data.json`
  - `{stem}_{mtime}-raw_data.preprocessed.json`
  - `{stem}_{mtime}-raw_data.previous.json`
  - `{stem}_{mtime}-structured_data.json`
- A preprocessed retry is at most one retry per image. Promote only a successful preprocessed result through
  `app/raw_switch.py::promote_preprocessed_raw()` and retain the first original as `*-raw_data.previous.json`.
- Do not rerun `process_input_json()` after date-anchor normalization. It inserts a receipt and can create duplicates;
  synchronize persisted OCR coordinates with `update_receipt_ocr_json_by_source()` instead.
- The existing-JSON path intentionally keeps topmost-based coordinates; date-anchor normalization is
  an image/watcher follow-up.

### Coordinate/template invariants

- Templates are based on `topmost` or `date`; `templates.coord_basis` is persisted in SQLite.
- A `topmost` template may only receive topmost/raw coordinate overwrites. Skip coordinate overwrites for
  `date` templates while the raw basis is topmost.
- Date-basis corrections must convert corrected coordinates into date basis and keep `coord_basis='date'`.
  If a unique date basis cannot be identified, do not write corrected template coordinates or change the basis.
- Topmost-to-date changes require a learned date box. Use `TemplateAdminService` and the existing transactional
  `update_template_basis()` path; do not edit coordinates or basis directly.
- Low-confidence is `< 0.8` topmost OCR confidence. It skips normalization, template learning, and
  may trigger exactly one preprocessing retry.

### SQLite and migrations

- `docs/schema.sql` is the schema source of truth. When changing schema, update it and
  `app/db_migrations.py` together.
- Migration SQL must be idempotent and preserve existing databases. Enable and preserve
  `PRAGMA foreign_keys = ON`.
- Foreign-key relationships include clinics -> receipts/templates/history and receipts -> corrections/history.
- Use `tmp_path`/`tmp_path_factory` and existing fixtures for database tests.
- `tests/conftest.py` redirects `WatchController.DATA_DIR` to an isolated temporary directory and fails the suite
  if the repository's real `data/` directory is modified. Never use fixed paths under `data/` in tests.

### Web mutation boundaries

- `main.py` and `app/web/server.py` should stay thin. Route receipt updates through `ReceiptUpdater`,
  coordinate feedback through `OCRCoordinateService`, template basis changes through `TemplateAdminService`,
  and monthly JSON operations through `ReceiptListService`.
- Route watch state, folder, database, preprocessing, upload, and edit mutations through `WatchController`.
  Its non-blocking `_scan_lock` serializes scans and state mutations. HTTP handlers must not mutate watcher state directly.
- Web edits and compensation saves are serialized with watch work; busy conflicts are returned as `409`.
- The Web UI is loopback-only and unauthenticated. Preserve the loopback host guard and home-directory path guard.
  Reject path separators and `..` in file stems.

### Monthly compensation

- Monthly-list reads use `*-structured_data.json`, not the SQLite receipt table.
- Store compensation per receipt in the structured JSON `compensation` key.
- Calculate each row as `max(0, amount - compensation)` and sum row contributions. Never sum all amounts and
  subtract one monthly compensation total.

## Recommended focused tests

| Area | Tests |
| --- | --- |
| Names/dates/amounts | `tests/test_normalization.py` |
| Coordinates/date anchors | `tests/test_coord_normalizer.py tests/test_date_anchor.py tests/test_date_anchor_branches.py` |
| OCR/preprocessing | `tests/test_image_preprocessing.py tests/test_ocr_pipeline.py` |
| Web/watch state | `tests/test_web.py tests/test_watch_controller.py tests/test_watcher_integration.py` |
| Database/migrations | `tests/test_migrations.py tests/test_db.py` |
| Receipt processing | `tests/test_receipt_processor.py tests/test_image_processing_service.py` |
| Raw promotion/history/corrections | `tests/test_raw_switch.py tests/test_template_history_reference.py tests/test_coordinate_service.py` |
| Correction approval | `tests/test_correction_proposal_service.py tests/test_correction_approval_service.py tests/test_cli_approval.py` |
| Monthly calculations | `tests/test_calc.py` |

The repository already configures Playwright and better-code-review-graph in `.mcp.json`.
