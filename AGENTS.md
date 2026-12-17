# medical-exp-deduction-calc

医療費控除用領収書 OCR アプリ。確定申告のためのデータ入力簡略化が目的。
Phase 1（読み込み、抽出、修正、キャッシュ）のみを実装。計算（Phase 2）は未着手。

---

## ディレクトリ構成

```
.
├── main.py                    # CLI エントリポイント (argparse)
├── pyproject.toml             # uv + 依存定義 (black)
├── uv.lock
│
├── app/                       # 本体コード
│   ├── args.py                # CLI 引数定義・ディレクトリ初期化
│   ├── calc.py                # 一覧表示の純粋計算 (contribution/total/filter/sort) [Issue #54]
│   ├── cli_approval.py           # CLI 承認 UI (template_history 補正の対話承認) [Issue #77]
│   ├── db.py                  # SQLite ヘルパー (全テーブル CRUD)
│   ├── db_migrations.py       # スキーママイグレーション
│   ├── schema.sql             # 最終的な SQL スキーマ (source of truth)
│   ├── coord_normalizer.py    # 座標正規化 (offset 除去) + topmost Confidence 判定
│   ├── date_anchor.py         # date anchor 照合・解決・適用 [Issue #39]
│   ├── coord_search.py        # 座標ベースのフィールド検索
│   ├── image_preprocessing.py # OCR 前処理 (CLAHE / 適応的二値化) [Issue #36]
│   ├── image_resize.py        # OCR 向け画像リサイズ
│   ├── input.py               # JSON 読み込みヘルパー
│   ├── llm_extractor.py       # LLM クライアント抽象 + Mock 実装
│   ├── normalization.py       # 金額/日付の正規化
│   ├── ocr_pipeline.py        # PaddleOCR エンジン (resize -> preprocess -> predict -> normalize)
│   ├── output.py              # Atomic JSON 書き出し
│   ├── processor.py           # 単一画像処理 (CLI layer)
│   ├── prompts.py             # LLM プロンプト定義
│   ├── structural_parser.py   # 構造化パーサー (ExtractionService, ReceiptProcessingService)
│   ├── template_feedback.py   # クリニックテンプレート学習 (フィードバックループ)
│   ├── watcher.py             # フォルダ監視 (polling / watchdog)
│   ├── error_logging.py       # エラーログ出力
│   │
│   ├── services/              # 分離されたサービス層 (SRP)
│   │   ├── image_processing_service.py  # 画像処理オーケストレーター
│   │   ├── receipt_processor.py          # ビジネスロジック (OCR -> 解析)
│   │   ├── file_repository.py            # ファイルシステム操作
│   │   │
│   │   ├── receipt_service.py            # Web UI 用receipt操作用オーケストレーター
│   │   ├── receipt_file_repository.py    # receipt ファイル I/O
│   │   ├── receipt_database_repository.py # receipt DB操作
│   │   ├── receipt_normalizer.py         # receipt データ正規化
│   │   ├── ocr_coordinate_service.py     # 座標検索・フィードバック
│   │   ├── receipt_updater.py            # receipt 更新オーケストレーター
│   │   ├── template_admin_service.py     # テンプレート管理・coord_basis 手動切替 [Issue #42]
│   │   ├── receipt_list_service.py       # 月別一覧の文脈構築・補填額保存 [Issue #54]
│   │   ├── watch_controller.py           # Web UI からの watch 操作 (Issue #56)
│   │   ├── template_history_reference.py # template_history 参照判定・表示 [Issue #64]
│   │   ├── correction_proposal_service.py # template_history 補正計算・承認・DB反映 [Issue #75]
│   │   ├── correction_approval_service.py # template_history 補正の Web 承認オーケストレーター [Issue #79]
│   │
│   └── web/                   # Web UI (FastAPI + Jinja2)
│       ├── server.py          # FastAPI アプリ作成
│       └── templates/         # HTML テンプレート (list.html / list_table.html = 月別一覧 [Issue #54] /
│                              #   corrections.html = 補正案カード断片 [Issue #79])
│
├── docs/
│   ├── DEVELOPMENT.md         # 開発環境セットアップ
│   ├── schema.sql             # DB スキーマ
│   └── architecture/          #  dated architecture snapshots
│
├── tests/                     # pytest テスト
│   ├── conftest.py
│   ├── test_*.py
│
├── output_json/               # 処理済み JSON 出力先 (gitignore)
├── processed/                 # 処理済み画像 (gitignore)
├── failed/                    # 失敗画像 (gitignore)
├── data/                      # SQLite データベース (gitignore)
└── logs/                      # ログ (gitignore)
```

## 技術スタック

- **言語**: Python >= 3.11
- **管理**: uv (`uv run python main.py ...`)
- **OCR**: PaddleOCR (`paddleocr[doc-parser]`, lang=japan)
- **LLM**: 構造化 LLM (JSON 整形) + 命名抽出 LLM (クリニック名特定)
  - 現在は `--model=mock` でヒューリスティック実装のみ
- **Web**: FastAPI + uvicorn + Jinja2
- **DB**: SQLite (FK 有効化必須: `PRAGMA foreign_keys = ON`)
- **監視**: watchdog (inotify) / polling fallback
- **テスト**: pytest
- **整形**: black (line-length=119)

## DB スキーマ

source of truth: `docs/schema.sql`

| テーブル          | 役割                           |
| ----------------- | ------------------------------ |
| `users`           | ユーザー                       |
| `clinics`         | クリニックマスタ (name UNIQUE) |
| `receipts`        | 領収書レコード                 |
| `templates`       | クリニック別座標テンプレート   |
| `template_history`| テンプレート変更履歴           |
| `corrections`     | ユーザー修正履歴               |

マイグレーション:
```bash
python -m app.db_migrations init --db-path data/db.sqlite3
```

## 主要アーキテクチャパターン

### 1. 「座標逆引き」モデル (requirements 5 参照)

領収書解析の根幹となるロジック:

```
画像投入 -> OCR(テキスト+座標) -> クリニック名特定 ->
DBから過去テンプレート取得 -> 座標補正値適用 ->
ラベル・値リスト化 -> UI提示 -> ユーザー修正 ->
修正値をDBに学習(座標オフセット更新)
```

### 2. Hybrid Template Key Matching (3-stage fallback)

`app/structural_parser.py` の `ExtractionService._apply_template_corrections()`:

1. **Exact Name Match** - クリニック名で完全一致
2. **Text Similarity** - `difflib` (閾値 0.6)
3. **Layout-based Matching** - 50px 近接 + 60% フィールド一致

### 3. 2 つの processing パス

**パス A: 画像 -> 構造データ (CLI / Watcher)**
```
main.py -> processor.py -> ImageProcessingService
  -> ocr_pipeline.process_image()   # resize -> (前処理) -> predict
  -> coord_normalizer.normalize_coordinates()
  -> structural_parser.process_input_json()
    -> ExtractionService.extract()
    -> DataNormalizationService.normalize()
    -> ReceiptRepository.save()
    -> OutputWriter.write()
```

- 前処理の詳細（適用条件・モード・出力ファイル）は `.hermes/rules/ocr-preprocessing.md` を参照。

**パス B: JSON -> 構造データ (既存 OCR JSON 処理)**
```
main.py -> structural_parser.process_input_json()
  -> 同上 ExtractionService / Normalizer / Repository / Writer
```

### 4. Service Layer (SRP)

`app/services/` は Single Responsibility Principle に基づく分離:

- `ReceiptService` - Web UI 操作用オーケストレーター
- `ReceiptUpdater` - 更新フローの調整役
- `ReceiptFileRepository` / `ReceiptDatabaseRepository` - 分離されたリポジトリ
- `ReceiptNormalizer` - データ正規化
- `OCRCoordinateService` - 座標検索・フィードバック

## CLI 使い方

使い方と引数一覧は変更頻度が高いため、`.hermes/rules/cli.md` に分離している。詳細は以下を参照:

- [.hermes/rules/cli.md](./.hermes/rules/cli.md) — コマンド例・引数一覧・デフォルト値
- Web UI 運用は `.hermes/rules/cli.md` の「Web UI 運用」節を参照

主なコマンド例:

```bash
# 単一画像処理
uv run python main.py --input-dir ~/Downloads/receipts --image-name IMG_001.jpg

# 既存 OCR JSON から構造データ生成
uv run python main.py --input-json output_json/IMG-raw_data.json --db-path data/db.sqlite3

# フォルダ監視 (polling / watchdog)
uv run python main.py --watch --input-dir ~/Downloads/receipts --poll-interval 10
uv run python main.py --watch --use-watchdog --input-dir ~/Downloads/receipts

# 単一画像処理 + 前処理(低Confidence時に自動適用)
uv run python main.py --input-dir ~/Downloads/receipts --image-name IMG_001.jpg \
    --preprocess-mode clahe+adaptive

# Web UI 起動
uv run python main.py --serve --port 8000 --db-path data/db.sqlite3
```

※ Issue #36 の前処理オプション `--preprocess-mode` / `--preprocess-force` / `--target-short-side` の詳細は `.hermes/rules/ocr-preprocessing.md` と `.hermes/rules/cli.md` を参照。

## 開発規約

### コーディング規約

- `black` で整形: `black .` (pyproject.toml 設定に従う)
- 型注釈を付ける (Python 3.11 型ヒント: `X | Y` 構法)
- docstring は Google style (クラス/メソッド毎)
- 各モジュールに SRP を明示する docstring を付ける
- `from __future__ import annotations` をモジュール冒頭に付ける

### モジュール設計ルール

1. **CLI layer (`processor.py`, `args.py`)** - 引数検証、sys.exit、エラー表示のみ。ビジネスロジックを含まない
2. **Service layer (`services/`)** - 各クラスが単一責任を持つ。オーケストレーターはコンポーネントを調整するのみ
3. **Repository pattern** - データアクセスはリポジトリに閉じ込める
4. **Dependency Injection** - サービス間の結合はプロトコル/インターフェース経由

### テスト

```bash
# 全テスト
pytest

# 単一ファイル
pytest tests/test_db.py -v

# フィクスチャ利用 (conftest.py 参照)
pytest tests/test_feedback.py -v
```

テストファイルは `test_*.py` として `tests/` 配下に配置。
`pytest` 実行時は `PYTHONPATH=.` を有効化 (pyproject.toml で自動設定される場合あり)。

### ブランチ命名規則

```
feature/<issue-number>-<short-description>
fix/<issue-number>-<short-description>
docs/<issue-number>-<short-description>
refactor/<issue-number>-<short-description>
```

例: `feature/34-hybrid-template`, `fix/260716-layout-matching`

コミットメッセージ:
```
feat #<issue>: <description>
fix #<issue>: <description>
docs #<issue>: <description>
refactor #<issue>: <description>
```

### git workflow

- `main` が安定ブランチ
- 開発は `hermes-setting` など feature ブランチから PR 経由で merge
- 直接 main への push は避ける

## 重要な設計判断

更新頻度が高い設計判断（PaddleOCR CPU デフォルト / Low Confidence Flag と前処理 /
座標正規化の基準と date anchor / ファイル安定性チェック）は `.hermes/rules/design-decisions.md` に分離している。

要点:
- **PaddleOCR は CPU デフォルト**: `args.py` が `CUDA_VISIBLE_DEVICES=-1` を強制（GPU なし前提）。
- **Low Confidence Flag**: topmost 文字 confidence < 0.8 で正規化スキップ + `low_confidence: True`。
  フラグ時はテンプレート学習スキップ、前処理 (CLAHE/二値化) で OCR 再試行。
- **座標正規化の基準**: 既定 topmost/leftmost。date 学習済み clinic では date box 基準へ再正規化できる
  （`coord_basis` 列・二重変換ガード・前方補正の #40 ガード・手動切替 #42 を含む）。
- **Web 修正時の coord_basis**: 既存 basis が `date` のテンプレを Web フォーム修正する際、修正座標を
  date 基準へ変換し `coord_basis` は `date` のまま維持する（#51 案ii。topmost へは戻さない。anchor 未解決時は
  座標を書かず基底も不変）。`upsert_template` の `coord_basis` 引数対応含む。詳細は `coordinate-normalization.md`。
- **強制 date 基準補正**: anchor 解決不能（date 候補 0 件等）でも、`coord_basis==date` 且つクリニック名抽出成功
  且つ date 学習済みなら template coords で近傍抽出を強制する（`apply_date_basis_force()`、両経路統合、
  `--force` 検証ツール対応。Issue #50）。詳細は `coordinate-normalization.md`。
- **ファイル安定性チェック**: `is_file_stable()` が 0.5 秒間隔 × 3 回のサイズ比較で書込み完了を判定。
- **読込不能画像は 1 サイクルで failed/ へ移動し再処理を止める**（`_sync_process` の raw 未生成ガード）。
  詳細は `design-decisions.md`。
- **Web 書込み経路の直列化 (Issue #81)**: Web 編集 `PUT /{file_stem}` と補填額保存
  `PUT /list/items/{file_stem}/compensation` を、補正承認・拒否と同じ `_scan_lock`
  （`exclusive_section`）で直列化。busy → 409（`WATCH_EDIT_BUSY_MESSAGE`）。UI は
  `htmx:responseError` + `#busy-error` で入力値・一覧を保持したまま表示。詳細は `design-decisions.md`。

詳細は以下を参照:
- [.hermes/rules/design-decisions.md](./.hermes/rules/design-decisions.md) — 設計判断の要約と相互リンク
- [.hermes/rules/ocr-preprocessing.md](./.hermes/rules/ocr-preprocessing.md) — 前処理の適用条件・モード・出力ファイル
- [.hermes/rules/coordinate-normalization.md](./.hermes/rules/coordinate-normalization.md) — 座標正規化・date anchor・coord_basis
- [.hermes/rules/monthly-list-calculation.md](./.hermes/rules/monthly-list-calculation.md) — 月別一覧・合計計算・補填額の行単位控除

## 出力ファイル命名

変更頻度が高く、Issue #36 で前処理済みファイルが追加されたため、
命名規則は `.hermes/rules/ocr-preprocessing.md` に分離している。

要点:
- raw JSON: `{image_stem}_{mtime}-raw_data.json`
- 前処理済み raw JSON: `{image_stem}_{mtime}-raw_data.preprocessed.json`
- 前処理後: 前処理済みを `{image_stem}_{mtime}-raw_data.json` へ昇格し原本を
  `{image_stem}_{mtime}-raw_data.previous.json` に退避（Issue #72）。
  詳細は `.hermes/rules/ocr-preprocessing.md`
- structured JSON: `{image_stem}_{mtime}-structured_data.json`
- 前処理済み画像: `processed/preprocessed_{画像名}`

## 関連ファイル

- 要件定義書: `要件定義書.md`
- 開発環境: `docs/DEVELOPMENT.md`
- スキーマ: `docs/schema.sql`
- アーキテクチャスナップショット: `docs/architecture/` 配下
- date anchor 実データ検証ツール: `app/verify_date_anchor.py`（[tasks/issue_47/](tasks/issue_47/overview.md)）
- spec ファイル: `specs/{機能}-spec.md`（機能起点命名。Issue #54 以降）
- 変更頻度の高いルール (`rules`):
  - CLI 使い方・引数一覧: `.hermes/rules/cli.md`
  - OCR 前処理・出力ファイル命名: `.hermes/rules/ocr-preprocessing.md`
  - 座標正規化・date anchor・DB coord_basis: `.hermes/rules/coordinate-normalization.md`
  - 月別一覧・合計計算（行単位の補填控除）: `.hermes/rules/monthly-list-calculation.md`
  - template_history 参照判定・相当数: `.hermes/rules/template-history-reference.md`
  - template_history 参照判定仕様: `specs/template-history-reference-spec.md`
  - template_history 補正計算・承認・DB反映仕様: `specs/template-history-correction-approval-spec.md`
  - template_history 補正の CLI 承認: `specs/template-history-cli-approval-spec.md`
  - template_history 補正の Web 承認: `specs/template-history-web-approval-spec.md`
  - proximity 閾値の目的別定数・epsilon・Web 書き込みスコープ: `specs/proximity-threshold-spec.md`
  - 重要な設計判断: `.hermes/rules/design-decisions.md`

<!-- code-review-graph MCP tools -->
## MCP Tools: code-review-graph

**This project has a knowledge graph. Start with the code-review-graph
MCP tools to narrow scope, then read the source.** The graph is cheaper than scanning files and
gives you structural context (callers, dependents, test coverage) that file search cannot.

### When to use graph tools FIRST

- **Exploring code**: `semantic_search_nodes_tool` or `query_graph_tool` instead of Grep
- **Understanding impact**: `get_impact_radius_tool` instead of manually tracing imports
- **Code review**: `detect_changes_tool` + `get_review_context_tool` instead of reading entire files
- **Finding relationships**: `query_graph_tool` with callers_of/callees_of/imports_of/tests_for
- **Architecture questions**: `get_architecture_overview_tool` + `list_communities_tool`

### Verify in the source

- Narrow scope with the graph, then read the source. Do not change code from graph output alone.
- For any non-trivial change, read the implementation and the relevant tests before concluding.
- Verify the exact source when touching behavior, database logic, migrations, retries, fallbacks,
  recovery, or compatibility code.
- When the graph and the source disagree, the source wins. The graph may be stale or may not
  model that relationship.
- An empty graph result can mean "not indexed" or "not statically visible", not "does not exist".

### Key Tools

| Tool | Use when |
| ------ | ---------- |
| `detect_changes_tool` | Reviewing code changes — gives risk-scored analysis |
| `get_review_context_tool` | Need source snippets for review — token-efficient |
| `get_impact_radius_tool` | Understanding blast radius of a change |
| `get_affected_flows_tool` | Finding which execution paths are impacted |
| `query_graph_tool` | Tracing callers, callees, imports, tests, dependencies |
| `semantic_search_nodes_tool` | Finding functions/classes by name or keyword |
| `get_architecture_overview_tool` | Understanding high-level codebase structure |
| `refactor_tool` | Planning renames, finding dead code |

### Workflow

1. Rebuild the graph after source changes: `graph build` (full) once to initialize,
   then `graph build`/`update` (incremental) after each change. (No git hooks are
   installed in this repo; builds are manual.)
2. Use `detect_changes_tool` for code review.
3. Use `get_affected_flows_tool` to understand impact.
4. Use `query_graph_tool` pattern="tests_for" to check coverage.
<!-- /code-review-graph MCP tools -->

<!-- better-code-review-graph MCP tools -->
## MCP Tools: better-code-review-graph

**This is the successor MCP server for the same knowledge graph.** ただし実 DB は
旧 `code-review-graph` と**共有ではなく別々** (実測 2026-10-26: better-CRG の CLI
`graph build` / `graph stats` が読み書きするのは `<repo>/.crg/graph.db` で、
旧ツールの `.code-review-graph/graph.db` は別物、`.better-code-review-graph/graph.db`
は better-CRG が参照しない残骸)。
集約 API (`config` / `graph` / `query` / `review` / `security`) を後継とする。
新規の操作では **better 版を優先**し、旧 `*_tool` 名はレガシーとして扱う。
※ セキュリティスキャンは `security` ツールで実施可能 (OWASP 系 sink 検出。
  現時点では未実施、作業候補として扱う)。

### When to use better-code-review-graph FIRST

- **Code review**: `review(action="context")` で変更 diff の影響範囲・ソース断片・
  レビュー指針を一度に生成 (旧 `detect_changes_tool` + `get_review_context_tool` に相当)
- **Refactor audit**: `review(action="delta", show_line_shifts=true)` で関数の行移動を
  検出し、純粋リファクタコミットの呼び出し箇所を洗い出す
- **Code relationship**: `query(pattern=callers_of / callees_of / imports_of / tests_for)`
- **Semantic / keyword search**: `query(action="search")` (embedding はローカル Qwen3 運用)
- **Blast radius**: `query(action="impact")` で変更ファイルの依存 BFS を実行
- **Decomposition audit**: `query(action="large_functions")` で長大関数・ファイルを検出
- **Security scanning** (作業候補): `security(action="scan")` で SQL 注入 / シェル注入 /
  パストラバーサル / eval 注入 / ハードコードシークレットを検出。結果は
  `nodes.security_tags` に永続化され、`report(format="sarif")` で GitHub 連携も可

### Key Tools

| Tool | Action | Use when |
| ------ | ---------- | ------ |
| `review` | `context` | 変更の影響範囲 + ソース断片 + レビュー指針を一度に得る |
| `review` | `delta` | 2 コミット間の add/remove/modify と関数行移動 (`show_line_shifts=true`) を監査 |
| `query` | `query` | callers_of / callees_of / imports_of / tests_for 等で関係を追跡 |
| `query` | `search` | 名前・キーワード・セマンティック検索 |
| `query` | `impact` | 変更ファイルの blast radius 分析 |
| `graph` | `build` / `update` / `embed` / `stats` | グラフ構築・更新・embedding・状態確認 |
| `security` | `scan` / `report` | セキュリティスキャン (現時点は未実施・作業候補) |

### Workflow

1. Code review は `review(action="context", repo_root="<repo絶対パス>", base="origin/main")` でスコープを絞る
   (include_source=false でトークン節約可)。`repo_root` は必ず明示（後述）。
2. 影響範囲を `query(action="impact")` で確認する。
3. テスト網羅は `query(pattern="tests_for", target=<func>)` で確認する。
4. 純粋リファクタ (ロジック不変) の監査は `review(action="delta", show_line_shifts=true)`
   を利用する。

### 出力サイズの抑え方（review / query の呼び出し規約）

**影響範囲（blast radius）の把握は `query(action="impact", base="origin/main", max_depth=1, max_payload_bytes=100000)` を第一選択にする**。
`changed_files` は**省略してよい**: `git diff --name-only <base>` から自動検出されるため、変更ファイル全件の明示は冗長（実測 PR #76、2026-12-08: 約 87KB で `impacted_files` 一覧は欠落せず、edges/nodes のみ切り詰められ `results_truncated` が付く）。base の既定は `HEAD~1` なので、PR レビューでは `base="origin/main"` を必ず明示する。

`review(action="context")` は**既定のまま呼ばない**。既定呼び出しは **約 1.4MB** を返し、読み切れない（実測 2026-10-22、PR #45）。また `changed_files` 明示 + `max_depth=1` + `include_source=false` でも、hub ファイル（`app/db.py` 等、全モジュールから import される）を含む PR では **約 830KB** になる（実測 2026-12-08、PR #76）。応答の約 9 割は `context.graph.edges`（1,946 本 = 約 672KB）で、**これを削るパラメータは存在しない**。review guidance がどうしても必要な場合のみ使い、以下を付ける:

- **`include_ownership=false` + `max_tokens=2000`**: それぞれ約 16KB / 約 24KB 減（edges は減らない。微々たる改善）。
- **深さは 1 から始める**: `max_depth` の既定値 2 は影響ファイルを一気に広げる。必要な場合だけ 2 にする。
- **ソース断片は必要な関数だけ読む**: `include_source=true` は `max_lines_per_file` を小さく（例 50）し、詳細は `read_file` で該当行を読む。
- **大きな結果は再取得しない**: 出力は `~/.hermes/.../cache/spillover/*.txt` に保存される。`read_file` の offset/limit でページングするか、`execute_code` で JSON を分解して必要な項目だけ抽出する。同じ呼び出しを繰り返さない。
- **ツール呼び出しはファイル単位で分ける**: 変更が多い PR は `changed_files` をディレクトリ単位（例: `src/components/organisms/` → `src/lib/`）に分割して呼ぶ。※ hub ファイルが seed に含まれる限り効果は限定的（コードファイルのみでも 823KB とほぼ不変、実測）。

**グラフ操作はスコープ把握の補助であり、変更ファイル全体のレビュー（`git diff` + 各変更ファイルの読解）を置き換えない**。影響範囲・guidance の有無に関わらず、全変更ファイルを読む。

### repo_root の明示（必須）

better-CRG の MCP ツール（`review` / `query` / `graph`）**すべてに `repo_root="<このリポジトリへの絶対パス>"` を必ず明示する**。
MCP stdio サーバは DB の場所を「サーバ自身の起動時 cwd」から決め（`find_repo_root(cwd)` → 無ければ `Path.cwd()`）、
Hermes はそのサーバをプロファイルホームを cwd に起動するため、repo_root を省略するとサーバは
`~/.crg/graph.db`（ホームの空 DB）を参照してしまう。リポジトリの `.crg/graph.db` には到達せず、ランの鮮度は無関係。

- 省略時に起こるエラー（2026-11-12 実測）:
  `Error calling tool 'review': 005_temporal_columns requires git in repo containing the graph DB ... No .git found walking up from ~/.crg/graph.db`
  → 空 DB を開くとマイグレーション 005 が走り、これが git HEAD で backfill する必要があるため失敗する。
- このリポジトリの実 DB は `<repo>/.crg/graph.db`（alembic head 006 / 既に `valid_from_sha` あり）なので、
  `repo_root` を明示すればマイグレーションは走らず正常に読める（実測確認済み）。
- 逆に「CLI で `graph build/stats --repo-root .` して鮮度を保った」だけでは、MCP が読む DB が別なので解決しない。
  鮮度の確保に加えて **呼び出し側で repo_root を明示する**こと。

有効な呼び出し例:
```
# 影響範囲（第一選択。changed_files は省略可: git diff から自動検出）
query(action="impact", repo_root="/home/nabu_dvl/workspace/OCR_app/medical_exp_deduction_calc",
       base="origin/main", max_depth=1, max_payload_bytes=100000)
# review guidance がどうしても必要な場合のみ
review(action="context", repo_root="/home/nabu_dvl/workspace/OCR_app/medical_exp_deduction_calc",
       base="origin/main", changed_files=[<PR の変更ファイル>], max_depth=1,
       include_source=false, include_ownership=false, max_tokens=2000)
```

### グラフの鮮度

- グラフは手動ビルド。ソース変更後は `graph(action="update", base="origin/main")` で差分更新する。初期化やスキーマ変更時のみ `graph(action="build", full_rebuild=true)`。
- `graph(action="stats")` の `Last updated` が作業時点より古い場合は更新してから使う。
- レビュー対象が未コミットの作業ツリーなら、base を指定して差分を明示する。
- **better-CRG の実 DB は `<repo>/.crg/graph.db`**（自前の `.gitignore` が `*` を無視するため git 追跡対象外。`graph.build`/`graph stats` が読み書きするのはこのファイルで、`.code-review-graph/` や `.better-code-review-graph/` は参照しない）。CLI での更新・確認:
  ```bash
  # 差分更新（ソース変更後に実行。no git hooks のため手動）
  uvx --python 3.13 better-code-review-graph graph build --repo-root .
  # 全再構築（初回・大規模リファクタ・不整合時のみ）
  uvx --python 3.13 better-code-review-graph graph build --full-rebuild --repo-root .
  # 鮮度確認（Last updated を確認）
  uvx --python 3.13 better-code-review-graph graph stats --repo-root .
  ```
  stats の `Last updated` が作業時点より古い場合、または DB mtime と整合しない場合は更新してから使う。

### 役割の使い分け（レビュー時の順序）

1. 変更範囲の把握: `query(action="impact")`（`repo_root` 明示 + `base="origin/main"` + `max_depth=1` + `max_payload_bytes=100000`。`changed_files` は省略可）
2. 逆依存の確定: `search_files` で import を grep（TSX は graph が弱い）
3. 単一シンボルの定義・参照: Serena（`find_referencing_symbols`）
4. 結論はソース（`git diff origin/main...HEAD -- <path>` と該当ファイルの読解）で検証する

### Serena との使い分け

**Serena** (`serena` LSP) と知識グラフは**競合せず、役割で使い分ける**。

| 目的 | 使用ツール |
| --- | --- |
| **シンボルの定義元・呼び出し先・型定義を正確に特定** | **Serena** (`serena` LSP)。`find_declaration` / `find_referencing_symbols` / `find_implementations` / `find_symbol` などを使用。LSP が実ファイルから動的解決するため、インデックス不要で常に最新ソースに追従する |
| **影響範囲 (blast radius)・依存構造・テスト網羅の俯瞰** | **better-code-review-graph**。`query(action="impact")` / `query(pattern=callers_of|callees_of|imports_of|tests_for)` などを使用。ただしビルド済みグラフを参照するため、ソース変更後は `graph build` (差分) で最新化が必要 |
| 関数の実装・編集 (リネーム等) | **Serena** (`rename_symbol` / `replace_symbol_body` / `insert_before_symbol` など) |

使い分けの原則:
- **単一シンボルの正確な定義・呼び出し・型の解決は Serena を優先**する。LSP による解決はグラフ未ビルド時や変更直後でも正確。
- **プロジェクト全体の構造・影響範囲・テスト網羅は知識グラフ (`query(action="impact")` etc.) を使う**。
- グラフはビルド時点のスナップショットであり、ソースと食い違う場合がある。**ソースが正**。
<!-- /better-code-review-graph MCP tools -->