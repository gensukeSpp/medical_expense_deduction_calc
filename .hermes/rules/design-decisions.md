# 重要な設計判断 (Design Decisions)

> AGENTS.md から切り出した doc。更新頻度が高い設計判断・理由を集約する。
> 判定条件やパラメータが変わるたびに更新する。

## PaddleOCR は CPU デフォルト

`app/args.py` の `setup_args()` で `CUDA_VISIBLE_DEVICES=-1` を強制する。
GPU なし環境でも動作する前提のため。

- 変更時: GPU 利用を可能にするなら `args.py` の環境変数設定を外す/条件化し、本書も更新する。

## Low Confidence Flag と OCR 前処理

座標正規化で最上部文字の confidence が 0.8 未満の場合:

- 正規化をスキップし `low_confidence: True` フラグを structured JSON に付与する。
- このフラグがある場合、テンプレート学習をスキップする（`receipt_updater.py` 行 98-108）。
- 低 Confidence 時（または `--preprocess-force` 時）は、前処理 (CLAHE/適応的二値化) で OCR を 1 回再試行する。

詳細（適用条件・モード・パラメータ・出力ファイル・実装上注意）は以下を参照:
- [.hermes/rules/ocr-preprocessing.md](./ocr-preprocessing.md)

## 座標正規化の基準と date anchor

座標正規化は既定で **topmost/leftmost 基準**（全 box の最小 x/y を原点）。
clinic のテンプレートに `date` 座標が学習済みで、同一 clinic/layout の処理時に日付候補が
**信頼できれば**、選択した **date box の左上を基準に全 box を再正規化**する（date 基準）。

主な設計判断:

- date 基準への切替は画像OCR / watcher 経路のみ。`process_input_json`（`--input-json` 単体）は無変更（後方互換）。
- `templates` に座標基準を識別する `coord_basis` 列（`'topmost'` / `'date'`）。基準切替は一度だけ（二重変換防止）。
- anchor 後は構造化 parse を再実行しない。DB `receipts.ocr_json` を `update_receipt_ocr_json_by_source()` で
  date 基準へ更新する（再解析は receipt の二重登録を招くため行わない）。
- 前方テンプレート補正の coord_basis ガード（Issue #40）: `coord_basis=='date'` の template は
  座標ベースのフィールド上書きをスキップ（topmost raw × date template の基底不一致防止）。
- coord_basis 手動切替（Issue #42, [中-1] 対応）: Web 管理画面から topmost → date へ手動切替できる。
  `apply_date_anchor_normalization` は `template_coords` で日付候補 2 件を解決し、`output_dir` 指定時に
  date 基準へ再正規化した raw へ座標ベース抽出を適用して `*-structured_data.json` へ反映する。
- 強制 date 基準抽出（Issue #50 / PR #53 レビュー対応）: anchor 解決不能（date 候補 0 件等）でも
  `apply_date_basis_force()` で近傍抽出する。ただし **anchor 失敗理由が `ANCHOR_UNRESOLVED` のときのみ発火**
  （戻り値は `(True, offset)` / `(False, reason)` ペア。テンプレなし等では不発）、かつ
  **既存の非空 structured 値は上書きしない**（空欄を埋めるのみ。位置ずれ時の誤上書き防止）。
  戻り値は bool（更新有無）。詳細は `specs/2026-11-09-spec.md`。

詳細（判定条件・閾値・DB 移行・手動切替・前方補正ガード）は以下を参照:
- [.hermes/rules/coordinate-normalization.md](./coordinate-normalization.md)

## ファイル安定性チェック

`watcher.py` / `file_repository.py` の `is_file_stable()`:

- ファイルサイズを 0.5 秒間隔で 3 回チェックする。
- サイズが変動中なら処理をスキップする。
- 書き込み完了を確実に判定する（書き込み中のファイルを読まないため）。

## 読込不能画像の再処理停止 (Issue #60)

`process_image()` が空 `[]` を返し raw JSON 未生成（resize 失敗、`cv2.imread` が None）の場合は
`_sync_process` が失敗扱いで `move_to_failed` を呼び `False` を返す。`move_to_failed` は
`shutil.move` で input から failed/ へ移動する（copy ではない）。有効画像で OCR 結果 0 行の
場合は raw JSON が書かれるため失敗扱いされない。読込不能画像は `input_dir` から外れるため
mtime ガードに頼らず再処理が決定的に止まる。失敗画像は自動復旧せず、ユーザーが目視確認・
別名再投入する運用。

## pending 解除の基準（PR #59 レビュー [中]#1）

`WatchController` の pending（処理待ち）解除は、コピー時に記録した **mtime+size スナップショット**
を基準に「その画像」の成果物を確認する。

- `copy_image()` は `O_EXCL` 新規作成のため、コピー先の mtime はアップロードごとに一意。
- 成功判定: 出力ファイル名は元画像の mtime を埋め込む（`receipt_processor.py` の命名規則）ため、
  `{stem}_{コピー時 mtime}-raw_data.json` / `{stem}_{コピー時 mtime}-structured_data.json` の
  **完全一致**（stem glob 不使用）で判定する。過去の同名出力が残っていても解除されない。
- 失敗判定: `move_to_failed` は `shutil.move`（同一 FS では rename 相当で mtime 保存）＋同名時
  `{timestamp}_` プレフィクス付与のため、failed_dir を走査して mtime+size 一致で特定する。
- スナップショット未記録（旧状態）は解除しない（安全側）。

## Web UI の状態変更の原子性（PR #59 レビュー [中]#3）

`WatchController` の変更系操作（画像コピー / DB 差し替え / input_dir・preprocess_mode 更新）は
`_scan_lock` を非ブロッキング取得してから「状態確認＋変更」を一連化する。
スキャン中（ロック保持中）の変更は `WatchBusyError` で拒否し、サーバは 409 にマッピングする。

- 画像コピーのファイル作成は `O_EXCL` で原子的（存在確認と作成の TOCTOU 防止）。
- スキャンは `_run_scan` 内で設定（input_dir / preprocess_mode / db_path）をロック保持中に
  読み取るため、設定更新とのスナップショット競合が起きない。
- pending の解除もロック内で行い、コピーとの状態遷移を直列化する。
- [Issue #81] 補正承認・拒否（PR #80）に加え、Web 編集 `PUT /{file_stem}` と補填額保存
  `PUT /list/items/{stem}/compensation` も同一の `_scan_lock`（`exclusive_section`）で直列化する。
  busy → 409 の detail は編集・補填が `WATCH_EDIT_BUSY_MESSAGE`
  （「画像読み込み中でなければ、 watch を停止させてください」）、承認・拒否は `BUSY_MESSAGE` のまま。
  編集・補填の 409 は UI 側で `htmx:responseError`（`preventDefault` により htmx の swap
  破壊を防止）が `#busy-error` に表示し、フォーム入力値・一覧表を保持する。
