# PR #73 レビュー記録

対象: fix #261204: Issue #72 前処理 raw の活用と、template_history 参照タイミングの変更
PR head: c447e8e81a0df9b21d06c097c35cabf66d50e41f（ローカル HEAD と一致）
base: main（比較先 origin/main。ローカル main は未確認）
状態: DRAFT

## 0. 参照資料の確認

確認できた資料:
- PR 本文: gh pr view 73
- Issue #72（背景・対応案・受け入れ条件）: gh issue view 72
- 差分: git diff origin/main...HEAD（ファイル数 18、+1431 / -76 は gh pr view の files と一致）
- 仕様: specs/template-history-reference-spec.md（PR で更新）
- ルール: .hermes/rules/ocr-preprocessing.md（PR で更新）
- ADR: docs/adr/001_date-anchor-abandoned-topmost-maintained.md（PR で更新）
- タスク計画: tasks/issue_72/plan.md, tasks.md, date_anchor_survey.md（いずれも PR に含まれる）
- Issue #64 の仕様は PR 本文・spec 経由で参照（Issue #64 本体は未取得）

存在しない／対象外の資料:
- docs/architecture/*: レビュー対象外（AGENTS.md 指定）
- AGENTS.md, .hermes/ 配下の変更: レビュー対象外（エージェント運用ファイル）

## 1. 総評

Issue #72 の 2 本立て（(A) 前処理済み raw の正規名昇格、(B) date anchor 使用箇所の調査と ADR 更新）のうち、
(A) は structured 生成成功後にのみ昇格し、原本を previous に退避し、失敗時は rollback する設計になっている。
同時に template_history 参照判定を「raw 昇格後」に移したことで、#64 の懸念（最初の raw を対象にしていた）を解消している。
すべてのテストは PR head で 501 passed（PR 本文の最終値と一致）。black --check もクリーン。

ただし、(A) の昇格ロジックには「CLI での同一画像の再実行」で設計意図が崩れる不具合があり、ここが今回の主要な指摘である。

## 2. 良い点

- 昇格の位置が structured 生成成功の後（image_processing_service.py:105-113、receipt_processor.py:261-269）で、Issue #72 の「抽出後にのみ切り替え」を満たす。
- promote_preprocessed_raw は存在チェックで no-op になり、前処理なし経路（active_raw_path == output_json_path）は触らない。
- 旧 `*-raw_data.previous.json` は既存 glob（`{stem}*-raw_data.json`、ocr_coordinate_service.py:51 / receipt_file_repository.py:75）に一致しない。命名衝突は無い（確認済み）。
- reference_checker の注入点と Protocol を撤去し、呼び出し元（ReceiptProcessingService 生成箇所 structural_parser.py:338）に残存参照が無いことを grep で確認。
- 3 経路（CLI / Watcher / JSON 入力）すべてに template_history 呼び出しを付与。二重実行は無い（process_input_json からは外れている）。
- 仕様・ルール・ADR を実装と同じ PR で更新している。

## 3. 指摘事項

### 高

H1. 同一画像の再実行で昇格結果が崩れる（再現済み）
- 箇所: app/raw_switch.py:37-42（previous 既存時 return None）と、app/services/image_processing_service.py:150-165（_run_ocr が output_json_path を毎回上書き）。
- 契機: CLI で同じ画像を 2 回処理する（Watcher の _sync_process は plain raw 存在で skip するため、主に CLI 経路）。
- 再現: 一時ディレクトリ（scratch）で promote を 2 回呼んだ結果。
  - 1 回目後: plain={"run":"pre1"}, previous={"run":"orig1"}
  - 2 回目（_run_ocr で plain が orig2 に上書き、_preprocess_and_retry で preprocessed が pre2 に更新）後: promote は None を返し、plain={"run":"orig2"}（前処理なし）、preprocessed=pre2 が残置。
- 影響: structured は pre2（前処理済み）から生成されるが、Web フィードバックのテンプレート学習が参照する正規名 raw は前処理なしの orig2 になる。#72 の目的（前処理 box を補正に使う）が再実行時に無効化される。さらに 1 回目で昇格した前処理結果は上書きで失われる。テストは再実行ケースを含まない（test_raw_switch.py の test_noop_when_already_promoted は「previous が有る＝何もしない」しか見ていない）。
- 修正方向: 「previous が既にある」は『previous を上書きしない』の意味に限定し、昇格そのものは行う。具体的には previous 既存時は previous の rename をスキップし、preprocessed を plain へ os.replace する（原本 previous は初回の原本を保持）。あわせて「再実行で昇格される」「previous が初回原本のまま」を assert するテストを追加する。どの原本を previous に残すかは仕様判断なので、必要なら user に確認。

### 中

M1. --preprocess-force 時の無条件昇格（品質比較なし）
- 箇所: image_processing_service.py:105（receipt_processor.py:261 も同様）。
- 内容: low_confidence でなくても preprocess_force で前処理版が作られ、structured 成功で必ず正規名に昇格する。前処理版の方が認識が悪い場合でも、Web 補正が参照する raw は劣化版になる。
- 修正方向: 昇格条件に「前処理版の topmost confidence が原本以上」等の判定を入れるか、force 時は昇格しない、と仕様で明示する（現状の spec/ADR にはこの扱いの記載が無い）。

M2. 昇格・template 参照ブロックの重複（保守性）
- 箇所: image_processing_service.py:105-129 と receipt_processor.py:261-285 がほぼ同一の処理（昇格 + run_template_history_reference）。ログ出力のパスも不一致（CLI は output_json_path、Watcher は active_raw_path を出力）。
- 修正方向: app/raw_switch.py か template_history_reference.py に「structured 確定後の後処理」ヘルパーを 1 つ置き、両経路から呼ぶ。ログの対象パスも統一する。

M3. rollback コメントの説明が不正確
- 箇所: app/raw_switch.py:57-60。
- 内容: 「os.replace を使うのは I/O 障害の影響を受けず確実に復元できるため」とあるが、POSIX では os.rename と os.replace は同じ rename(2) で、障害耐性に差は無い。実際の理由は PR 本文にあるとおりテストで os.rename を monkeypatch しているため（テスト都合）。コメントを事実に合わせて直す。
- 補足: rollback 自体も失敗した場合は canonical が存在しない状態で ERROR ログのみになる。処理は継続するため、後続の raw 読込（receipt_file_repository.load_raw_data）は previous を拾わず「raw 無し」になる。この状態を運用者が見つけられるよう、ログ文言か flag を検討。

M4. Issue #72 受け入れ条件の一部が未検証
- 「前処理後 raw がテンプレート補正に使われる条件」「low confidence 時に学習をスキップする動作（前処理後も low の場合）」について、昇格後の状態を対象にしたテストが無い。既存の test_web.py:354（test_correction_low_confidence_skips_template）は昇格前提ではない。
- test_image_processing_service.py:403 の既存テストは raw ファイルを作らないため promote が no-op になり、昇格挙動を検証していない（test 名 "keeps_both_raw" は現仕様と乖離）。
- 修正方向: (a) 昇格後に ocr_coordinate_service が前処理 box を返すエンドツーエンドテスト、(b) 前処理後も low のとき学習がスキップされるテスト、(c) 上記 test 名の更新。

M5. ReceiptProcessingService から template 参照が消えた（仕様上の変更点の明記）
- 箇所: structural_parser.py:295-296 付近で step 3.5 を削除。今後 process_input_json を直接呼ぶ経路は参照表示を行わない。
- 現時点の呼び出し元（main.py:101、image_processing_service.py:252、receipt_processor.py:217）は個別に対応済みで、残りは tasks/issue_4/run_e2e.py のみ（開発用スクリプト）。実害は無い。
- 修正方向: spec（specs/template-history-reference-spec.md）に「process_input_json は参照表示を行わない。呼び出し元の責務」と明記する。

### 低

L1. PR 本文・タイトルの整合
- タイトル "fix #261204" は Issue #72 と番号が一致しない（AGENTS.md のコミット規約は fix #<issue>）。
- PR 本文の検証結果に「495 passed」と「501 passed」が混在。最終値 501 が正（今回の再実行でも 501 passed）。

L2. Issue #72 Feature B の「安全に削除できる分岐を取り除く」
- 今回は削除 0 件（tasks/issue_72/date_anchor_survey.md の分類結果）。survey の判定基準は妥当だが、受け入れ条件の文言との差は PR 本文で明示されているので、Issue 側の扱い（残課題として ADR に記録するか）を確認する。

L3. 影響範囲（グラフ）の扱い
- query impact（changed_files=template_history_reference.py, structural_parser.py, max_depth=1）の結果は 38 件直接変更、79 件影響、16 ファイル。ただし影響ファイルには date_anchor.py / db.py / output.py など PR で触っていないものが含まれる。グラフの鮮度は未確認（graph stats 未実施）のため、スコープ推定としてのみ扱った。
- 直接の参照切れは無い（reference_checker の残存参照なし、テストも全通過）。

## 4. 改善提案（優先順）

1. H1 を修正し、再実行ケースのテストを追加する（previous は初回原本を保持、preprocessed は毎回 plain へ昇格）。
2. M1 の force 時の扱いを spec に明記するか、昇格条件を追加する。
3. M4 のテストを追加（昇格後の補正参照、前処理後 low の学習スキップ、test 名の修正）。
4. M2 の重複をヘルパーに集約し、ログ対象パスを統一する。
5. M3 のコメントを修正し、rollback 失敗時の運用ログを改善する。
6. M5 を spec に明記する。
7. L1 の PR タイトル・本文の数値を直す。

## 5. 検証

実行したこと:
- PR head と HEAD の一致確認（headRefOid = c447e8e）
- 関連 5 ファイル: pytest 83 passed（raw_switch, image_processing_service, receipt_processor, template_history_reference, watcher_integration）
- フルスイート: pytest 501 passed（PR 本文の最終値と一致）
- black --check: 対象 11 ファイル変更なし
- 再実行の再現: 一時ディレクトリで promote_preprocessed_raw を 2 回呼び出し（H1 の根拠）。リポジトリ内のファイルは変更していない。
- query impact: 上記 3 のとおり。

実行していないこと:
- 実画像（PaddleOCR）を使った E2E の再実行（OCR 環境の依存が重いため未実施）
- Web UI の補正フローの実地確認（ユーザー側で必要なら別途）
- graph stats による鮮度確認（未実施）

ワーキングツリーの未追跡ファイル（000-format.md, requirements.txt, test_logic.py, test_logic_2.py）は PR に含まれず、レビュー対象外として扱った。
