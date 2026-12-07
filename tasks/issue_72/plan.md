# Issue #72: 前処理 raw の正規名昇格と date anchor 段階整理・ADR 001 Skill 化（実装計画）

## 目的（Goal）

2 つの変更と 1 つのプロセス改善を行う。

1. **(Feature A) 前処理済み raw の正規名昇格**: structured data 抽出の成功後に、
   前処理済み OCR 結果（`{stem}_{mtime}-raw_data.preprocessed.json`）を正規名
   `{stem}_{mtime}-raw_data.json` へ昇格し、原本は `{stem}_{mtime}-raw_data.previous.json`
   に退避する。これにより、正規名で raw box を参照する「後続のテンプレート補正・学習
   （Web フィードバック）」が前処理の成果を反映できるようにする。
2. **(Feature B) ADR 001 に沿った date anchor の段階整理**: 使用箇所を網羅調査し、
   安全に削除できる分岐を整理し、残す箇所は理由と次策を ADR 001 に反映する。既存テストは green 維持。
3. **(Process C) ADR 001 の Skill 化**: 今後の Issue の合意形成として、ADR 001
   （date anchor 断念・topmost 基準維持）を issue 計画用 Skill に組み込み、将来の
   date anchor 再提案をデフォルトで行わない仕組みを作る。

## 現状（コンテキスト）・前提

- 実測（2026-12-04）: フルスイート **487 passed / 0 failed**。
  ファイル別ベースライン: `tests/test_image_processing_service.py` = 27、
  `tests/test_receipt_processor.py` = 11。
- 処理は 2 経路（CLI `ImageProcessingService.process()` / Watcher `ReceiptProcessor._sync_process()`）。
  両経路で「原本 `-raw_data.json` 温存 + 前処理済み `-raw_data.preprocessed.json` 別名保存」が
  実装済み（Issue #36）。structured data は `active_raw_path`（= 前処理済みならそのファイル）
  から生成される（`_parse_structured` / `process_input_json`）。
- **盲点の確認（本 Issue の核心）**: Web フィードバックの box 解決
  `OCRCoordinateRepositoryAdapter.get_ocr_entries()`（`app/services/ocr_coordinate_service.py:49-55`）
  は `candidates = [output_dir / f"{file_stem}-raw_data.json"]` を**先頭**に並べ、
  file_stem = `{stem}_{mtime}` の glob 結果を後に続ける。実ファイルが両方ある場合繰り返しの
  最初の存在マッチ（**正規名 `-raw_data.json`**）を返すため、前処理済み box は解決されず
  **テンプレート学習は未前処理の OCR box を使う**。structured data が前処理済みから作られた
  ことと、学習が未前処理 box を使うことの不整合が「#64 の懸念が現状では発生しない」原因。
  DB 経由（`get_receipt_by_id` → `ocr_json`）は process 時に前処理済みを保存するため整合するが、
  ファイル fallback 経路が裸。正規名昇格でファイル fallback 経路も前処理済み box を使うようにする。
- 出力命名規則（`.hermes/rules/ocr-preprocessing.md`）: raw=`{stem}_{mtime}-raw_data.json`、
  前処理済み=`{stem}_{mtime}-raw_data.preprocessed.json`。Feature A で `previous.json` の命名を追加する
  （命名規則の変更を明示して doc 更新する。structured_data 命名は不変）。
- `OutputWriter.write()`（`app/structural_parser.py:252-262`）は `-raw_data.preprocessed` と `-raw_data`
  の両 suffix を剥いて base 名（`{stem}_{mtime}`）を出すため、structured_data.json 名は昇格後も不変。
- `ReceiptFileRepository.load_raw_data()`（`receipt_file_repository.py:75`）は `{file_stem}*-raw_data.json`
  を glob し sorted()[-1] を返す。昇格後は正規名と `.previous.json` の 2 つに増えるが、
  正規名が最初の存在マッチ／glob 末尾でも前処理済みを選ぶので整合。
- date anchor 実装は `app/date_anchor.py`（find/ resolve/ normalize/ force）、
  `app/coord_normalizer.py`（normalize_coordinates_by_anchor / shift_template_coords）、
  `app/db.py`（coord_basis 列, update_template_basis, upsert_template coord_basis 引数）、
  呼び出しは `image_processing_service.py:90-100` / `receipt_processor.py:230-244`（CLI & Watcher）、
  `app/template_feedback.py:78-108,170`（date 基準修正）、`app/structural_parser.py:164,184`
  （coord_basis ガード）、`app/verify_date_anchor.py`（#47 検証 CLI）。
- **調査の重要見立て（Feature B の前提）**: 現状 date 基準動作は既存テスト
  （`test_*_anchor_called_*` / `test_process_calls_force_*` / `TestDateBasisForceIntegration` /
  `test_feedback_*`）が green を要求しているため、**単純に削除できる構造的分岐は無い**可能性が高い。
  ADR 001 自体が「急なリファクタはしない・段階的整理」を宣言済み。Feature B の成果は
  「調査→分類→削除可能箇所は最小限整理＋残す理由の記録」とし、無理にリファクタしない。

## 設計方針（対策の取捨選択）

### Feature A: raw 昇格

| 観点 | 決定 | 理由 |
|------|------|------|
| 昇格タイミング | structured data 生成**成功後**（両経路で `_parse_structured`/`process_input_json` の戻り値が非 None かつ `active_raw_path != output_json_path` のときのみ） | 抽出失敗時に原本 raw を失わない（受理条件）。前処理が行われていない画像（`active_raw_path == output_json_path`）は何もしない |
| 実装場所（DRY） | 純関数 `app/raw_switch.py::promote_preprocessed_raw(plain_path, preprocessed_path)` を新設し両経路から呼ぶ | 2 経路に同じロジックを重複しない（Skill の「共有ロジックは下層に置き両経路へ」） |
| 退避命名 | 原本 `-raw_data.json` → `-raw_data.previous.json`、前処理済み → `-raw_data.json` | Issue 本文の提案 `*-raw_data.previous.json` に従う。`previous.json` が既にある場合は再昇格しない（冪等） |
| 失敗安全 | `os.rename`（atomic）2 段階。1 段目 success → 2 段目 raise 時に 1 段目を巻き戻して原本を復元。昇格失敗は raise（両呼び出し側は try/except で log のみ） | 「切り替え失敗時に既存 raw を失わない」受理条件 |
| low confidence 制御 | 既存の low-confidence 挙動（structured の `low_confidence` flag 付与・日付 anchor スキップ・Web 修正へ留める学習スキップ）は**一切変更しない**。昇格は flag 付与と独立。前処理済みが low confidence でも flag 付与は従来どおり走る | Issue 受理条件「low confidence 時は学習をスキップする動作がテストで確認される」 |
| structured 名 | 不変 `{stem}_{mtime}-structured_data.json` | `OutputWriter` が suffix 剥離で対応済み |

### Feature B: date anchor 段階整理

| 観点 | 決定 | 理由 |
|------|------|------|
| 調査方法 | `search_files` で `date_anchor / coord_basis / apply_date_anchor_normalization / apply_date_basis_force / ANCHOR_UNRESOLVED / _shift_correction_to_date_basis` を全 import・call・条件分岐を洗い出す | 削除判定を網羅的・根拠付きで行う |
| 分類基準 | 「削除しても既存テストが green」「他機能（#50/#51/#66/coord_basis）が依存しない」の 2 条件で安全削除を判定 | ADR の「急なリファクタしない」と受理条件「関連テスト pass」の両立 |
| 想定結論（仮説） | 構造的な安全削除は限定的。`verify_date_anchor.py` は deprecated 注記で温存、各分岐は「残す理由＋次策」を ADR に記録 | date-basis 動作を assert するテストが green 要求である限り削除は安全でない |
| ADR 更新 | `docs/adr/001_*.md` の status/Consequences を更新: #64（topmost 強化案ii）実装済み、#72 の raw 昇格、date anchor 削除進捗と残した箇所・理由 | 受理条件「ADR 001 に実施した変更と未解決で残した箇所・理由を反映」 |

### Process C: ADR 001 の Skill 化

| 観点 | 決定 | 理由 |
|------|------|------|
| 場所 | 案A（推奨）: 既存 `medical-exp-receipt-issue-planning` に「ADR 001 合意事項」節と `references/adr-001-consensus.md` を追加。案B: 専用 Skill 新設（`adr-001-consensus`） | Skill は issue 計画時に自動ロードされるため、今後 date anchor 再提案をデフォルトでしない仕組みに直結。DRY（既存 Skill を再利用）。案B は Skill 数が増え管理面で劣る |
| 内容 | 「date anchor は断念済み。topmost 基準が正。新規機能で date anchor を前提する提案は ADR 001 参照＋ユーザー明示承認なしでは不可」を pitfall + 節で固定 | ユーザー要望「今後の Issues の合意形成として Skill 化」 |

## 対象ファイル変更表

| ファイル | 変更 |
|----------|------|
| `app/raw_switch.py` | **新規**。`promote_preprocessed_raw()` 純関数 |
| `app/services/image_processing_service.py` | `process()` 末尾（low_confidence flag ブロック後）に昇格呼び出し |
| `app/services/receipt_processor.py` | `_sync_process()` の low_confidence flag ブロック後に昇格呼び出し |
| `tests/test_raw_switch.py` | **新規**（gitignore 対象、`git add -f` 必須）。昇格/冪等/欠落 no-op/巻き戻しの 4 テスト |
| `tests/test_image_processing_service.py` | `TestProcessPreprocessRetry` に 2 テスト追加（呼び出し有り/失敗時なし） |
| `tests/test_receipt_processor.py` | 前処理昇格の 2 テスト追加 |
| `.hermes/rules/ocr-preprocessing.md` | `previous.json` 命名規則・昇格仕様を追記 |
| `AGENTS.md` | 出力命名の要点に previous.json を追記（該当 attr 参照を維持） |
| `docs/adr/001_date-anchor-abandoned-topmost-maintained.md` | status/Consequences 更新 |
| Skill `medical-exp-receipt-issue-planning` | ADR 001 合意事項節 + reference 追加（skill_manage、git 外） |

## 実装ステップ概要（詳細は tasks.md）

1. Task 1: `app/raw_switch.py` 純関数 + `tests/test_raw_switch.py`（RED→GREEN）。期待: ファイル 4 passed。
2. Task 2: CLI `ImageProcessingService.process()` 昇格 + `test_image_processing_service.py` 2 テスト。期待: 27→29。
3. Task 3: Watcher `ReceiptProcessor._sync_process()` 昇格 + `test_receipt_processor.py` 2 テスト。期待: 11→13。
4. Task 4: low-confidence/失敗時挙動の確認（既存テストが担保）＋命名 doc 更新（ocr-preprocessing.md / AGENTS.md）。
5. Task 5: date anchor 使用箇所網羅調査→分類表作成→ADR 001 更新。
6. Task 6: Skill `medical-exp-receipt-issue-planning` に ADR 001 合意事項を追加（skill_manage）。
7. 最終: フルスイートで **495 passed / 0 failed**（487 + 4 + 2 + 2）を確認。コミットグループ分けを提案（後述）。

## 検証（TDD）

- 各コード Task は RED（新テストが fail）→ 実装 → GREEN の順。
- 期待カウント（計画時実測ベース、`uv run pytest <file> -q` で都度確認）:
  - `tests/test_raw_switch.py`: 0 → **4 passed**
  - `tests/test_image_processing_service.py`: 27 → **29 passed**
  - `tests/test_receipt_processor.py`: 11 → **13 passed**
  - フルスイート: 487 → **495 passed / 0 failed**（487 + new 4 + 2 + 2 = 495）
- 既存テストへの影響: 昇格は `active_raw_path != output_json_path` ガード付きで、既存の
  preprocess テスト（`_preprocess_and_retry` を mock し実ファイル無し）では paths が存在せず
  promote が no-op になるため、既存テストは不変で green。`_parse_structured` が MagicMock
  （非 None）を返す既存 test でも `structured is not None` は True だが promote は no-op なので安全。
- 実データ検証（任意・リスク低減）: 実レシート 1 枚で `--preprocess-force` 実行後、
  `output_json/` の raw が preprocessed 内容になり `previous.json` に原本が残ることを目視確認。

## 相談事項（未確定事項）

1. **Feature B の削除スコープ**: ADR 001 の「date anchor 断念・段階整理」を現状テスト green 要求の中で
   実行すると、安全削除できる構造分岐は限定的（むしろ「残す理由の明文化」が主成果になりうる）。
   この認識で進める（推奨）。確認: date-basis 動作を assert するテストを削除して日付 anchor 分岐を
   消すことは、本 Issue では行わない（次期 topmost 強化のときに再評価）。
2. **Skill 化の場所**: 案A（既存 planning Skill に統合・推奨）/ 案B（専用 Skill 新設）。
   **未回答なら案Aで進める**。変更希望があれば要相談。
3. **previous.json 元ファイルの扱い**: 昇格後 `-raw_data.preprocessed.json` は消える
   （`-raw_data.json` へ rename）。前処理済み raw を別名で常時残すかは、命名規則の整理として
   「原本=previous、正規=preprocessed の昇格結果」を新規則とする（推奨）。
4. **実データ検証の実施**: 前処理あり/なしの clinic 抽出・confidence 比較（受理条件の確認）は
   実レシートが必要。本 Issue では自動テストで担保し、実データ確認は実施可能なら別途行う。

## リスク・トレードオフ

- **昇格の blast radius**: `-raw_data.json` を参照する既存箇所（`load_raw_data` glob、
  adapter の正規名 first、watch_controller の exists 判定、`OutputWriter` の stem 剥離）の挙動が
  前処理済み内容に変わる。`previous.json` が glob `{file_stem}*-raw_data.json` に混入しないこと
  （末一致で選ばれるが正規名が first-match）をテストで固定する。
- **再処理の冪等性**: 昇格済み画像を再投入した場合 `-raw_data.json` が既に在るため watcher は
  skip。`previous.json` が在るため再昇格は no-op（冪等）。
- **date anchor 削除の是非**: 既存テスト green 制約のため、本 Issue での構造削除は最小。
  「削除できなかった理由」を ADR に記録し、将来の topmost 強化時に再評価する方針。
- **Skill 化の保守**: planning Skill への統合は Skill 肥大につながる。ADR 001 は reference ファイル
  に分離し SKILL.md 本体は最小の要約＋pitfall に留める。

## コミットグループ分け（提案・実行前に確認）

- `feat #72: raw_switch.py 昇格ヘルパー + unit test`（raw_switch.py, test_raw_switch.py — `git add -f`）
- `feat #72: CLI / Watcher 経路へ前処理 raw 昇格を統合`（image_processing_service.py, receipt_processor.py, 両テスト）
- `docs #72: previous.json 命名規則と ADR 001 更新`（ocr-preprocessing.md, AGENTS.md, docs/adr/001_*.md）
- Skill 化（`medical-exp-receipt-issue-planning`）は git 外（skill_manage による profile 書き込み）