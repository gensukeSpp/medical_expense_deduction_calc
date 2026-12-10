# Issue #77: template_history 補正の CLI 承認 UI（実装計画）

## Goal（1 文）

Issue #75 で実装済みの共有サービス（`CorrectionProposalService`）を CLI の処理経路から利用し、
`template_history` に基づく補正候補（差分のある `name` / `amount` のみ）を対話 UI で表示・明示承認できるようにする。
拒否 / キャンセル / 非対話環境では自動承認・DB 更新をせず、通常の処理を継続する。
CLI 側は DB を直接更新せず、判定・反映は全て #75 の共有サービスへ委譲する。

## 現状（コンテキスト）

- **#75 実装済み（CLOSED）**: `app/services/correction_proposal_service.py` の `CorrectionProposalService`
  - `build_proposal(ocr_entries, structured, db_path) -> proposal | None` … #64 の異常判定
    （`TemplateHistoryReferenceChecker.check`）→ clinic 名→ID（read-only）→ `coord_basis == "topmost"`
    ガード（`'date'` / NULL=不明は None）→ 差分計算。差分なし等は None。
  - `approve(proposal, db_path) -> bool` … **`proposal["receipt_id"]` と `proposal["structured_data_path"]` が
    設定されていることを前提**に、①`templates.coords_corrections`（+ 履歴スナップショット）と
    ②受信レシートの structured data（`receipts.normalized_json` + `corrections` 行）を
    単一トランザクション（`apply_approved_correction_with_receipt`）で反映し、続けて
    ③`*-structured_data.json` ファイルを後値へ原子書換する。ファイル反映失敗時は False を返す
    （DB 側は commit 済み = 部分反映リスクを戻り値で区別）。
  - UI 層（= 本 Issue）は proposal に `receipt_id` / `structured_data_path` を設定して `approve` を呼ぶ。
- **hook 点（#64 実装済み）**: `app/services/template_history_reference.py::finalize_after_structured()`
  が CLI（`ImageProcessingService.process`）と Watcher（`ReceiptProcessor._sync_process`）の両経路の
  **structured 確定後の末尾**で呼ばれ、display-only の参照判定（ログ表示）をしている。これを後方互換で残す。
- **CLI の処理経路**:
  - 単一画像: `main.py --image-name` → `app/processor.py::process_single_image` →
    `ImageProcessingService.process`（success 後は何も返さない）。
  - Watcher: `main.py --watch` → `app/watcher.py::run_loop` / `run_watchdog` →
    `scan_and_process` → `process_one` → `ReceiptProcessor._sync_process`。
    ※ **Web も `watch_controller.py` が `watcher.scan_and_process` を `scan_fn` として使う**（重要）。
  - JSON 入力: `main.py --input-json` → `process_input_json`（#74 改訂で CLI 承認の対象外に確定）。
- **receipt 特定**: 各処理経路は `process_input_json` が receipt 行を INSERT し、
  `receipts.source_path = str(process_input_json に渡した raw パス)` を保存する。
  structured ファイル名は `{image_stem}_{mtime}-structured_data.json`（`OutputWriter`）。
- **前処理昇格（#72）との関係**: 前処理あり経路では `process_input_json` は
  `-raw_data.preprocessed.json` を source として INSERT → 直後に `promote_preprocessed_raw` が
  同ファイルを正規名 `-raw_data.json` へ移動する。**このため receipt 行の source_path は
  preprocessed 名のまま残り、正規名での `get_receipt_by_source_path` が落ちる**（CLI 側特有の対応が必要）。
- **依存**: `questionary` は未導入（`pyproject.toml` になし）。親 Issue #74 は「候補例: questionary」。
- テスト baseline: 本日実測 **532 passed / 0 failed**（`tests/test_watcher_integration.py` は 7 passed）。
  `.python-version`=3.11 のため `uv run pytest ...` で実行。

## 設計方針 / アーキテクチャ

### 全体像

```
CLI 単一画像 (processor.py) ─┐
                             ├─> app/cli_approval.py ─> CorrectionProposalService (#75)
CLI Watcher (watcher.py) ────┘    (承認 UI 本体)         build_proposal → display → ask → approve
                                                          │
                                                          └─> db.apply_approved_correction_with_receipt
```

- 新規モジュール `app/cli_approval.py`（CLI 用の承認オーケストレーション）を置き、
  **対話（asker）・表示（display）・判定（service）・対話可否（can_prompt）を全て DI** する。
  テストは questionary / DB / OCR を起動せずに済む。
- `run_cli_approval(...)`（中核・純 DI）:
  1. `db_path is None` または structured なし / receipt_id なし → `"no_proposal"`（何もしない）。
  2. `service.build_proposal(ocr_entries, structured, db_path)` → None なら `"no_proposal"`。
  3. proposal に `receipt_id` / `structured_data_path` を設定。
  4. 差分（`corrections` の name / amount、before -> after）だけを `display` で表示。
  5. `can_prompt()` が False（非対話）→ **表示もプロンプトもせず** `"skipped_non_interactive"`
     （ログに status のみ。DB 不変）。
  6. `asker("上記の補正を反映しますか？")` → None（Ctrl-C / abort）= `"cancelled"`、
     False = `"rejected"`（いずれも DB 不変）。
  7. True の場合のみ `service.approve(proposal, db_path)` → True なら `"approved"`、
     False なら `"approve_failed"`（ファイル反映失敗など、DB commit 済みの可能性を stderr で警告）。
- `run_cli_approval_for_image(image_path, output_dir, db_path, ...)`（CLI 層の入口）:
  mtime・正規名・structured パスを処理経路と同じ規則で導出 → ファイル存在確認 →
  `_resolve_receipt_id`（**正規名 → preprocessed 名フォールバック**）→ raw JSON / structured JSON を
  読み `ExtractionService.get_ocr_entries` で entries 化 → `run_cli_approval` へ委譲。
- 既定の asker は `questionary.confirm(..., default=False)`（**安全側で「いいえ」が既定**。誤 Enter で
  承認されない）。既定の can_prompt は `sys.stdin.isatty()`。

### フックの置き場所と「Web へプロンプトが漏れない」保証

- **単一画像**: `processor.py::process_single_image` の `service.process` 成功後に、
  `if db_path:` で `run_cli_approval_for_image(image_path, output_dir, db_path)` を呼ぶ。
- **Watcher**: `app/watcher.py` の `process_one` / `scan_and_process` / `run_loop` / `run_watchdog` に
  末尾の任意引数 `on_processed: Callable[[Path], None] | None = None` を追加。
  `process_one` は **success 時のみ** `on_processed(image_path)` を呼ぶ。
  `run_loop` / `run_watchdog`（CLI 専用）は on_processed 未指定時に既定コールバック
  （`run_cli_approval_for_image` の遅延 import 版）を組み込む。**main.py の変更は不要**。
- **Web はプロンプトしない**: `WatchController` は `scan_and_process` を `on_processed` なしで呼ぶため、
  callback は None のまま → CLI 承認 UI は一切発火しない（#77 対象外の Web 承認は親 Issue #74 の別 sub-issue）。
- **`--input-json` 経路にはフックしない**: #74 改訂（2026-12-07）で「既存 OCR JSON 保持経路」は
  「適切でないため変更」→「`db.add_correction` 相当に特定」されたため。既存の display-only 参照判定
  （#64）はそのまま維持する（対象外の明文化）。

### 決めたポイント

| 観点 | 決定 |
|------|------|
| 承認 UI の実体 | `app/cli_approval.py` に集約。CLI 層（processor / watcher）は「呼ぶだけ」。サービスのビジネスロジックには触れない（SRP） |
| 判定・反映 | `CorrectionProposalService.build_proposal` / `approve` のみ。**CLI 側で DB を直接更新しない**（#77 スコープ・#75 委譲） |
| receipt の特定 | `get_receipt_by_source_path(canonical)` → 無ければ preprocessed 名で再試行（#72 昇格の source ズレ対応） |
| structured の入力 | ファイル（`*-structured_data.json`）から読み直す（Watcher 等はメモリ上の structured が手元に無いため）。raw 同様の決定的命名で導出 |
| 差分表示 | `corrections` の name / amount のみ、`before -> after` を表示。other フィールドは出さない（#75 の計算結果をそのまま表示） |
| 非対話 | `sys.stdin.isatty()` が False → 表示・プロンプト・DB 変更すべてスキップ。ログ（info）に「補正案あり・非対話のためスキップ」を残す |
| 承認の既定値 | **「いいえ」が既定**（`questionary.confirm(default=False)`）。明示的な y 入力のみ approve |
| キャンセル | Ctrl-C / abort（asker が None を返す）→ `"cancelled"`、DB 不変 |
| 対話の安全 | questionary を使う場合も KeyboardInterrupt / EOFError を catch して None 扱い |
| 依存 | `questionary` を追加（**相談事項 Q1**。親 #74 の「候補例」に準拠。DI 化で差替容易） |
| low_confidence | 承認フローは特段ゲートしない（#64 display-only と同じ条件で動作。structured はテキスト由来で座標基準非依存） |
| Web 干渉 | on_processed 注入方式により Web（WatchController → scan_and_process）は絶対にプロンプトしない |

### 処理フロー（承認 1 回分）

```
画像 → 既存パイプライン（OCR → 正規化 → structured → 昇格 → #64 表示のみ判定）
   └─ success かつ db_path あり
        └─ run_cli_approval_for_image
             ├─ パス導出（{stem}_{mtime}-raw_data.json / -structured_data.json）
             ├─ receipt_id 解決（正規名 → preprocessed フォールバック）
             ├─ build_proposal → None なら何も表示せず終了（"no_proposal"）
             ├─ 差分表示（name / amount: before -> after）
             ├─ 非対話ならスキップ（"skipped_non_interactive"）
             ├─ 承認確認（既定「いいえ」）→ 拒否 / キャンセル / 承認
             └─ 承認時のみ approve → "approved" / "approve_failed"
```

## ファイル変更一覧

| ファイル | 変更 |
|----------|------|
| `app/cli_approval.py` | **新規**: 承認 UI 本体（`run_cli_approval` / `run_cli_approval_for_image` / `_resolve_receipt_id` / `_default_asker` / `_default_can_prompt` / status 定数） |
| `app/processor.py` | `process_single_image` 成功後に `if db_path:` で承認フロー呼出（1 箇所） |
| `app/watcher.py` | `process_one` / `scan_and_process` / `run_loop` / `run_watchdog` に `on_processed` 追加。success 時のみ呼出。CLI 側は既定コールバックを組込み |
| `pyproject.toml` / `uv.lock` | `questionary` 追加（T2 の Step1 で `uv add questionary`） |
| `tests/test_cli_approval.py` | **新規**: 承認 UI の単体 9 + 追加 4（非対話・questionary・E2E） |
| `tests/test_processor.py` | **新規**: 単一画像フック 2 |
| `tests/test_watcher_integration.py` | 追記: watcher フック 3（7 -> 10） |
| `.hermes/rules/cli.md` | 承認 UI の使い方・注意（非対話スキップ・既定「いいえ」・questionary）を追記 |
| `AGENTS.md` | ディレクトリ構成に `app/cli_approval.py`、関連ファイルに spec リンクを 1 行ずつ追記 |
| `specs/template-history-cli-approval-spec.md` | **新規**: 実装後の仕様書（T5・任意） |
| `main.py` | **変更なし**（run_loop / run_watchdog が既定コールバックを組むため） |

## 受け入れ条件 → テスト対応

| #77 受け入れ条件 | 実装 / テスト |
|------------------|--------------|
| CLI で差分のあるフィールドと補正前後の値が確認でき、明示的な承認・拒否を選べる | `run_cli_approval` の差分表示 + asker（True/False）→ `test_run_displays_diff_and_approves` / `test_run_rejects_without_approving` |
| 候補なし / 差分なしでは確認を求めない | `build_proposal` None → `"no_proposal"`・asker 未呼出（`test_run_skips_when_build_returns_none` / `test_run_returns_no_proposal_without_db`） |
| 拒否 / キャンセル / 非対話では変更が発生しない | `"rejected"` / `"cancelled"` / `"skipped_non_interactive"` で approve 未呼出 + E2E で DB 不変（unit で `assert_not_called`、E2E で version 不変） |
| 承認時は #75 の共有サービスを通じて反映され、二重登録や CLI / Web の判定差を生じない | 反映は `service.approve` 経由のみ（CLI 側 DB 直接書込なし）。同一 `CorrectionProposalService` を使用 |
| 単一画像処理、Watcher、非対話環境、承認・拒否の各経路をテストで検証する | 単一画像: `test_processor.py` / Watcher: `test_watcher_integration.py`（on_processed）/ 非対話・承認・拒否: `test_cli_approval.py` |

## リスク・トレードオフ・未確定事項

- **補正後値の「正しさ」は保証されない**（#75 の決定事項と同じ）: UI 承認が最終判断。
  既定「いいえ」で誤承認を防ぐ。
- **watchdog スレッドからの対話**: `run_watchdog` の `_delayed` はバックグラウンドスレッドで
  処理する。TTY では stdin から questionary が読めるため動作するが、複数イベントが同時発火すると
  プロンプトが重なり得る（稀）。実運用は polling / `--run-once` を推奨（相談事項 Q3）。
- **同一画像の再スキャン**: output 既存スキップ後も on_processed は success 扱いで呼ばれ、
  既存 structured に対して再提案される。再承認すると template version がもう一段上がるが、
  coords は同一のため実害なし（#74「同一処理を繰り返しても重複登録を起こさない」は receipt 行で保証。
  template version の増加は履歴として妥当）。
- **`approve_failed` の部分反映**: approve が False のとき「DB は更新済みだがファイル反映失敗」の
  可能性があるため、CLI は stderr に警告を出す（ログのみで握りつぶさない）。
- **テストコピペの前提**: tasks.md 内のコピペテストは fixture 実態に合わせて赤→緑で修正する。
  期待 pass 数は `uv run pytest -q` の実測 baseline（532）起点で再集計する。

## 関連 Issue との矛盾・重複チェック（#64 / #74 / #75 / #77）

親 #74 の改訂履歴（2026-12-07 / 12-08）や #75（CLOSED）の実装内容と突き合わせた結果:

| # | 観点 | 判明した論点 | 対応（本計画の解釈） |
|---|------|--------------|----------------------|
| 1 | #74 CLI 要件の第 3 経路 | 「既存 OCR JSON 凌持経路」→（12-07 改訂）「`db.add_correction` 相当に特定」。**CLI に該当する独立した第 3 フックは存在しない**（`add_correction` は Web の receipt 更新で使用） | **案A（推奨）**: 「`db.add_correction` 相当」= 承認反映の**セマンティクス要件**（`receipts.normalized_json` + `corrections` 行で structured を更新する）と解釈。これは #75 の `approve` が既に実装しており、CLI は新規フックを増やさず approve へ委譲する。`--input-json` にはフックしない（#74 改訂の趣旨） |
| 2 | キャンセル / 拒否 / 非対話 | #74「キャンセル時は DB 更新しない」= #77 スコープ「拒否、キャンセル、非対話環境では自動承認・DB 更新をせず継続」 | 一致。`"rejected"` / `"cancelled"` / `"skipped_non_interactive"` で approve 未呼出をテスト固定 |
| 3 | approve の前提条件 | #75 `approve` は `receipt_id` / `structured_data_path` が proposal に無いと no-op（False） | CLI runner が build_proposal 結果に両方を設定してから approve。受信レシートが特定できない場合は prompt 前に `"no_proposal"`（無駄な確認を出さない） |
| 4 | #64 との重複 | #64 は表示のみ（display-only）で OPEN。#77 はその判定結果に承認ステップを足す | #64 の `finalize_after_structured` / `check` は**変更しない**。既存のログ表示は維持し、承認 UI は別モジュールで後段に追加 |
| 5 | Web との重複 | #77 対象外に「Web の承認カード / API」と明記 | CLI フックは on_processed 注入により Web 経路（`WatchController` → `scan_and_process`）には絶対に発火しない。Web 承認は親 #74 の別 sub-issue |
| 6 | **【新規認識】Web から watcher が使われる** | `watch_controller.py:64` が `scan_fn=watcher.scan_and_process`。万一 `_sync_process` 直結でプロンプトを入れると、**TTY で起動した Web サーバのスキャンスレッドが stdin をブロック**する | `on_processed` callback を **scan_and_process の任意引数**として注入し、既定 None（= 発火しない）にした。CLI の run_loop / run_watchdog だけが既定コールバックを組む |
| 7 | **【新規認識】#72 昇格と receipt source_path のズレ** | 前処理あり経路は receipt 行の `source_path` が `-raw_data.preprocessed.json` のままで、昇格後は正規名ファイルが存在（DB は旧名参照） | `_resolve_receipt_id` で正規名 → preprocessed 名の順にフォールバック検索する（CLI 経路のみの対応。Web はファイルベース解決のため無関係） |

## 相談事項（2026-12-10: 全 Q 決定済み）

2026-12-10 のユーザー確認で、Q1〜Q3 すべて**推奨案（案A）で確定**した。以下は決定の記録。

| Q | 内容 | 決定 |
|---|------|------|
| Q1 | 承認プロンプトの依存 | **案A 採用: `questionary` を追加**（`uv add questionary`。親 #74 の「候補例」に準拠。既定「いいえ」対応）。案B（`input()` ゼロ依存）は不採用 |
| Q2 | 「`db.add_correction` 相当の CLI 経路」の解釈 | **案A 採用: 反映セマンティクス要件**（新規フックなし。反映は #75 の `approve` に委譲）。案B（`--input-json` にもフック）は不採用。根拠: 本文言は #75 計画時の「`update_receipt_ocr_json_by_source` は ocr_json（raw box）用で structured 更新には不適切」という指摘、および「既存 OCR JSON 経路」の取り消し線に基づく**反映セマンティクスの修正**であり、第 3 の CLI フックを意味しない。受け入れ条件 4 も「単一画像処理 / Watcher / 非対話 / 承認・拒否」のみで第 3 経路に対応する受入条件が無い。将来 CLI に受信レシートの structured 更新コマンドを作る場合は同じ承認規則を満たすこと（本 Issue のスコープ外） |
| Q3 | watchdog モードでの対話 | **案A 採用: そのまま許可**（TTY なら動作。稀な同時プロンプト重なりは許容）。案B（watchdog ではスキップ）は不採用。実運用は polling / `--run-once` を推奨（`.hermes/rules/cli.md` の手順 T5 に明記） |
