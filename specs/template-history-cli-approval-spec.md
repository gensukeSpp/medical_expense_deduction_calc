---
created: 2026-12-10
updated: 2026-12-11（PR #78 レビュー M3: 評価済みキャッシュ "already_evaluated" 追加 / L3: polling 同期ブロックを設計上の許容として明記）
---

# template_history 補正の CLI 承認 UI 仕様（Issue #77）

## 背景

Issue #75 で `CorrectionProposalService`（補正計算・承認判定・DB 反映の共有サービス）を
実装済み。Issue #64 は `template_history` 参照判定を「表示のみ」で行っている。本 Issue は
その判定結果に**承認ステップ**を足し、CLI の処理経路（単一画像 / Watcher）から対話 UI で
補正候補（差分のある `name` / `amount` のみ）を表示・明示承認できるようにする。

- 拒否 / キャンセル / 非対話環境では自動承認・DB 更新をせず、通常の処理を継続する。
- CLI 側は DB を直接更新せず、判定・反映は全て #75 の共有サービスへ委譲する（SRP）。
- 座標基準は ADR 001 に従い topmost/leftmost を正とし、date 基準や date/topmost 変換は扱わない
  （`coord_basis != "topmost"` は #75 の build / db 両層で拒否済み）。

## 全体像

```
CLI 単一画像 (processor.py) ─┐
                             ├─> app/cli_approval.py ─> CorrectionProposalService (#75)
CLI Watcher (watcher.py) ────┘    (承認 UI 本体)         build_proposal → display → ask → approve
                                                          │
                                                          └─> db.apply_approved_correction_with_receipt
```

## 処理フロー（承認 1 回分）

```
画像 → 既存パイプライン（OCR → 正規化 → structured → 昇格 → #64 表示のみ判定）
   └─ success かつ db_path あり
        └─ run_cli_approval_for_image
             ├─ パス導出（{stem}_{mtime}-raw_data.json / -structured_data.json）
             ├─ 判断済みチェック（raw パスが _DECIDED にあれば "already_decided"）
             ├─ 評価済みチェック（raw パスが _EVALUATED にあれば "already_evaluated"。PR #78 レビュー M3）
             ├─ receipt_id 解決（正規名 → preprocessed フォールバック）
             ├─ build_proposal → None なら何も表示せず終了（"no_proposal"）
             ├─ 差分表示（name / amount: before -> after）
             ├─ 非対話ならスキップ（"skipped_non_interactive"）
             ├─ 承認確認（既定「いいえ」）→ 拒否 / キャンセル / 承認
             └─ 承認時のみ approve → "approved" / "approve_failed"

例外（build_proposal / approve / receipt 特定等）は run_cli_approval_for_image の
入口で吸収し "error" を返す（PR #78 レビュー M2。下記「例外吸収」節）。
```

## ステータス一覧（run_cli_approval の戻り値）

| status | 意味 | DB 変更 |
|--------|------|---------|
| `no_proposal` | db_path なし / structured・receipt_id なし / build_proposal が None / corrections 空 | なし |
| `skipped_non_interactive` | stdin が TTY でない（表示・プロンプトも出さない） | なし |
| `rejected` | ユーザーが「いいえ」 | なし |
| `cancelled` | asker が None（Ctrl-C / EOF / abort） | なし |
| `approved` | service.approve が True（templates + receipts + structured ファイル反映済み） | あり |
| `approve_failed` | service.approve が False。DB は更新済みだが structured ファイル反映失敗の可能性あり（警告ログで示す） | 可能性あり |
| `already_decided` | この画像（mtime バージョン）の判断済み（2026-12-10 フィードバック: 再要求しない） | なし |
| `already_evaluated` | この画像（mtime バージョン）の評価済み（`no_proposal` / `skipped_non_interactive` を `_EVALUATED` に記録済み。PR #78 レビュー M3）。再評価（`build_proposal` 再実行）をしない | なし |
| `error` | 承認フロー内で例外（build_proposal / approve / receipt 特定等）。例外は吸収されログ（exception）に出る。呼出側の処理結果には影響しない | なし（approve 途中の例外は部分反映の可能性あり。警告ログで示す） |

## hook 点

| 経路 | hook | 備考 |
|------|------|------|
| 単一画像 | `processor.py::process_single_image` の try/except の後（成功時のみ）に `if db_path:` で `run_cli_approval_for_image` | 失敗時は既に sys.exit(1) |
| Watcher (CLI) | `watcher.py` の `process_one` / `scan_and_process` / `run_loop` / `run_watchdog` に任意引数 `on_processed`。`run_loop` は未指定時に既定コールバック（`run_cli_approval_for_image` の遅延 import 版）を組込む。`run_watchdog` は未指定時に承認を専用ワーカー 1 本（queue.Queue + daemon スレッド）へ直列化する既定コールバックを組込む（PR #78 レビュー M1） | success 時のみ呼出。main.py の変更は不要 |
| Web | `WatchController` は `scan_and_process` を `on_processed` なしで呼ぶ → callback は None のまま | **絶対にプロンプトしない**（Web 承認は親 #74 の別 sub-issue） |
| `--input-json` | フックしない | #74 改訂（2026-12-07）により対象外。#64 の display-only 参照判定はそのまま維持 |

## DI インターフェース（app/cli_approval.py）

`run_cli_approval(ocr_entries, structured, db_path, structured_data_path, receipt_id, *, asker, display, can_prompt, service)`

- `asker: Callable[[str], Optional[bool]]` … 「承認するか」を bool|None で返す。既定は
  `questionary.confirm(question, default=False)`（**安全側で「いいえ」が既定**。KeyboardInterrupt /
  EOFError は None 扱い = cancelled）。
- `display: Callable[[str], None]` … 差分表示。既定は print。
- `can_prompt: Callable[[], bool]` … 対話可否判定。既定は `sys.stdin.isatty()`。
- `service` … `CorrectionProposalService` 相当（build_proposal / approve）。既定は新規生成。

`run_cli_approval_for_image(image_path, output_dir, db_path, *, asker, display, can_prompt, service)`
は CLI 層の入口。処理経路と同じ決定的規則（`{stem}_{mtime}`）で raw / structured パスを導出し、
ファイル存在確認 → `_resolve_receipt_id` → raw / structured 読み込み
（`ExtractionService.get_ocr_entries` で entries 化）→ `run_cli_approval` へ委譲する。
条件不一致や読込失敗はすべて `"no_proposal"` として安全側に抜ける。

### receipt 特定（#72 昇格の source ズレ対応）

前処理あり経路では `process_input_json` が `-raw_data.preprocessed.json` を source として
INSERT するため、昇格後も receipt 行の `source_path` は preprocessed 名のまま残る。
`_resolve_receipt_id` は canonical 名 → preprocessed 名の順に `get_receipt_by_source_path`
で検索する（read-only。INSERT しない）。

## フロー表（非対話・キャンセル・拒否・承認）

| 状況 | display | asker | approve | 戻り値 |
|------|---------|-------|---------|--------|
| 補正案なし（build None / 差分なし / receipt 特定不可） | なし | なし | なし | `no_proposal` |
| 非対話（stdin 非 TTY） | なし | なし | なし | `skipped_non_interactive` |
| 対話・「いいえ」 | あり | 呼出 | なし | `rejected` |
| 対話・Ctrl-C / abort | あり | None を返す | なし | `cancelled` |
| 対話・「はい」・反映成功 | あり | 呼出 | True | `approved` |
| 対話・「はい」・ファイル反映失敗 | あり | 呼出 | False | `approve_failed`（警告ログ） |
| 承認フロー内で例外（build / approve / receipt 特定等） | 場合による | 場合による | 場合による | `error`（exception ログ。伝播しない） |

## 同じ画像に同じ判断を二度要求しない（2026-12-10 ユーザーフィードバック）

### 背景（発生していた現象）

`_sync_process` は output 既存時に skip して `True` を返すため、polling watcher は
毎サイクル `on_processed` → 承認プロンプトを再発火させていた。ユーザーが Ctrl+C するまで
同じ画像の y/N 判断を求められ続ける状態になっていた。

### 仕様

- `app/cli_approval.py` のプロセス内メモリ `_DECIDED`（set）に判断を記録する。
  キーは canonical raw パス（`{stem}_{mtime}-raw_data.json`）= 画像の mtime バージョン。
- ユーザーの判断を表すステータスのみ `_DECIDED` に記録する: `approved` / `rejected` /
  `cancelled` / `approve_failed`。
- **評価済みキャッシュ（PR #78 レビュー M3）**: `no_proposal`（補正案なし）と
  `skipped_non_interactive`（非対話）は判断ではないため `_DECIDED` には記録しないが、
  別キャッシュ `_EVALUATED` に記録する。同一 mtime バージョンの再呼出は
  `already_evaluated` で抜け、`build_proposal` の再実行（DB 参照・ファイル読込・ログ出力）
  を防ぐ。画像の差し替え（mtime 変化）で新キーになり再評価される。
  テスト分離用の `reset_evaluation_cache()` を公開する。
- 判断済みの画像が再スキャンされた場合、`run_cli_approval_for_image` は表示・プロンプトを
  行わず `already_decided` を返す。
- 画像の差し替え（mtime 変化）はキーが変わり、新しい判断対象になる。
- テスト分離用の `reset_approval_decisions()` を公開する。
- `error` も `_DECIDED` に記録する（PR #78 レビュー M2）: 例外は判断ではないが、
  記録しないと polling watcher が毎サイクル同じ例外を再試行しエラーログが増幅する。
  画像の差し替え（mtime 変化）で新キーになるため恒久スキップにはならない。

## 例外吸収（PR #78 レビュー M2）

- `run_cli_approval_for_image` は本体（receipt 特定 / ファイル読込 / `run_cli_approval` 委譲）を
  try/except で囲み、例外を `LOG.exception` に出したうえで `"error"` を返す。
  例外を呼出側へ伝播させない。
- 単一画像経路（`processor.py`）: フックは処理成功後（try/except の外）に呼ばれるため、
  フックの例外がそのまま伝播すると traceback + 非 0 exit で異常終了する。これを防ぐため
  `processor.py` 側でも try/except で吸収する（import 失敗等への二重防御。処理結果は保持）。
- Watcher 経路: `run_cli_approval_for_image` が吸収するため例外は `scan_and_process` の
  except へ伝播しない。watchdog の既定 callback（直列化ワーカー）も既に try/except で
  ワーカーを死なせない構造（M1 対応）。
- 中核 `run_cli_approval` 自体は例外を握らない（DI 利用者の直接呼出では伝播する）。
  吸収は入口（`run_cli_approval_for_image`）の責務。
- テスト: `tests/test_cli_approval.py`（build_proposal / approve が例外を投げるケース、
  error の記録による再試行防止、中核での伝播）+ `tests/test_processor.py`
  （フック例外で異常終了しないこと）。
- 競合 note（PR #78 レビュー M1 対応で解消）: watchdog 経路の承認は `watcher.py` の
  `_start_serialized_approval_worker`（queue.Queue + 専用スレッド 1 本）へ直列化されるため、
  複数の `_delayed` スレッドが同時に `on_processed` を呼んでもプロンプトは常に 1 つだけ出る。
  承認呼出が 1 スレッドに集約されるため、`_DECIDED` の check-then-add 競合も同一プロセス内では
  発生しない。

### 上限計算（「画像枚数 (name/amount) × 2」要件との関係）

ユーザー要件は「最大ループ回数 = 画像枚数 (name/amount) × 2」。本実装は判断を画像単位で
記録するため実上限は**画像枚数 × 1**（×2 を下回る、より厳密）。

フィールド単位（name / amount 別々）のプロンプトにしなかった理由: #75 の `approve` は
proposal 一式（`approved_coords` + `corrections`）を原子的に反映する設計のため、部分承認
（例: name のみ）すると template coords と structured 更新が乖離する。フィールド単位の
承認には #75 サービスのセマンティクス変更が必要となり #77 のスコープ（サービスに触れない）
外。一式一括の質問 1 回 + 判断済みスキップで要件（二度要求しない・×2 上限内）を満たす。

### 関連する #64 の出力廃止

あわせて、Issue #64 の `TemplateHistoryReferenceChecker.check()` ログから
`coords={coords_corrections}`（生 box 座標）の表示を廃止した（2026-12-10 ユーザー
フィードバック「coords_corrections の出力は必要ない」）。参照判定結果
（clinic / clinic_id / anomalies / version）の表示は維持する。補正前後の値の表示は
本 Issue の承認 UI（before -> after）が担う。#64 のテストは coords 内容を実証しておらず
変更不要（`tests/test_template_history_reference.py` 33 件は維持）。

## 決めたポイント（plan.md 転記）

| 観点 | 決定 |
|------|------|
| 承認 UI の実体 | `app/cli_approval.py` に集約。CLI 層（processor / watcher）は「呼ぶだけ」。サービスのビジネスロジックには触れない（SRP） |
| 判定・反映 | `CorrectionProposalService.build_proposal` / `approve` のみ。**CLI 側で DB を直接更新しない**（#77 スコープ・#75 委譲） |
| receipt の特定 | `get_receipt_by_source_path(canonical)` → 無ければ preprocessed 名で再試行（#72 昇格の source ズレ対応） |
| structured の入力 | ファイル（`*-structured_data.json`）から読み直す（Watcher 等はメモリ上の structured が手元に無いため）。raw と同じ決定的命名で導出 |
| 差分表示 | `corrections` の name / amount のみ、`before -> after` を表示。other フィールドは出さない（#75 の計算結果をそのまま表示） |
| 非対話 | `sys.stdin.isatty()` が False → 表示・プロンプト・DB 変更すべてスキップ。ログ（info）に「補正案あり・非対話のためスキップ」を残す |
| 承認の既定値 | **「いいえ」が既定**（`questionary.confirm(default=False)`）。明示的な y 入力のみ approve |
| キャンセル | Ctrl-C / abort（asker が None を返す）→ `"cancelled"`、DB 不変 |
| 対話の安全 | questionary を使う場合も KeyboardInterrupt / EOFError を catch して None 扱い |
| 依存 | `questionary` を追加（親 #74 の「候補例」に準拠。DI 化で差替容易） |
| low_confidence | 承認フローは特段ゲートしない（#64 display-only と同じ条件で動作。structured はテキスト由来で座標基準非依存） |
| Web 干渉 | on_processed 注入方式により Web（WatchController → scan_and_process）は絶対にプロンプトしない |

## 関連 Issue との整合（#64 / #74 / #75 / #77）

- **`db.add_correction` 相当の解釈（Q2 決定: 案A）**: 反映セマンティクス要件
  （`receipts.normalized_json` + `corrections` 行で structured を更新する）と解釈。
  これは #75 の `approve` が既に実装しており、CLI は新規フックを増やさず approve へ委譲する。
  `--input-json` にはフックしない（#74 改訂の趣旨）。
- **#64 との重複**: #64 の `finalize_after_structured` / `check` は変更しない。既存のログ表示は
  維持し、承認 UI は別モジュールで後段に追加。
- **approve の前提条件**: `approve` は `receipt_id` / `structured_data_path` が proposal に無いと
  no-op（False）。CLI runner は build_proposal 結果に両方を設定してから approve を呼ぶ。
  受信レシートが特定できない場合は prompt 前に `"no_proposal"`（無駄な確認を出さない）。

## 相談事項の決定（2026-12-10: 全 Q 決定済み）

| Q | 内容 | 決定 |
|---|------|------|
| Q1 | 承認プロンプトの依存 | **案A 採用: `questionary` を追加**（`uv add questionary`。既定「いいえ」対応）。案B（`input()` ゼロ依存）は不採用 |
| Q2 | 「`db.add_correction` 相当の CLI 経路」の解釈 | **案A 採用: 反映セマンティクス要件**（新規フックなし。反映は #75 の `approve` に委譲）。`--input-json` にはフックしない |
| Q3 | watchdog モードでの対話 | **案A 採用: そのまま許可**（TTY なら動作）。当初は稀な同時プロンプト重なりを許容していたが、PR #78 レビュー M1 を受け既定 callback を専用ワーカー 1 本へ直列化し解消（2026-12-10） |

## リスク・トレードオフ

- **補正後値の「正しさ」は保証されない**（#75 の決定事項と同じ）: UI 承認が最終判断。
  既定「いいえ」で誤承認を防ぐ。
- **polling ループの同期ブロックは設計上の許容（PR #78 レビュー L3）**: 承認プロンプト
  （questionary）は `scan_and_process` 内で同期実行されるため、承認待ちの間は polling
  ループがブロックされ、新規画像の処理が止まる。**新規画像の遅延を許容する**（CLI 対話
  運用では承認を最優先し、新規画像は次サイクルで処理される）。承認の同時発火防止は
  M1 の専用ワーカー直列化が担い、polling ループ自体の非同期化（ワーカースレッド化等）
  は行わない。`run_loop` の docstring にも同旨を記載。
- **watchdog スレッドからの対話**: `run_watchdog` の `_delayed` はバックグラウンドスレッドで
  処理する。TTY では stdin から questionary が読めるため動作する。複数イベントの同時発火による
  プロンプトの重なりは、既定 callback を専用ワーカー 1 本（queue.Queue + daemon スレッド）へ
  直列化することで解消済み（PR #78 レビュー M1。`on_processed` を明示注入した場合は注入側の責任）。
- **同一画像の再スキャン**: output 既存スキップ後も on_processed は success 扱いで呼ばれるが、
  判断済みメモリ（`_DECIDED`）により `already_decided` として再表示しない（2026-12-10
  フィードバック対応。上記「同じ画像に同じ判断を二度要求しない」節）。補正案なし・非対話の
  画像も評価済みメモリ（`_EVALUATED`）により `already_evaluated` として再評価しない
  （PR #78 レビュー M3）。プロセスをまたぐ
  別プロセスでの再実行ではメモリがリセットされるため再提案されうるが、
  これはユーザーが明示的に再実行した場合なので再判断は妥当。承認により template version が上がるのは、
  実際に対応した補正が反映された場合のみ。
- **`approve_failed` の部分反映**: approve が False のとき「DB は更新済みだがファイル反映失敗」の
  可能性があるため、CLI は警告ログを出す（握りつぶさない）。

## 受け入れ条件との対応

| #77 受け入れ条件 | 実装 / テスト |
|------------------|--------------|
| CLI で差分のあるフィールドと補正前後の値が確認でき、明示的な承認・拒否を選べる | `run_cli_approval` の差分表示 + asker（True/False）→ `test_run_displays_diff_and_approves` / `test_run_rejects_without_approving` |
| 候補なし / 差分なしでは確認を求めない | `build_proposal` None → `"no_proposal"`・asker 未呼出（`test_run_skips_when_build_returns_none` / `test_run_returns_no_proposal_without_db`） |
| 拒否 / キャンセル / 非対話では変更が発生しない | `"rejected"` / `"cancelled"` / `"skipped_non_interactive"` で approve 未呼出 + E2E で DB 反映は承認時のみ |
| 承認時は #75 の共有サービスを通じて反映され、二重登録や CLI / Web の判定差を生じない | 反映は `service.approve` 経由のみ（CLI 側 DB 直接書込なし）。同一 `CorrectionProposalService` を使用 |
| 単一画像処理、Watcher、非対話環境、承認・拒否の各経路をテストで検証する | 単一画像: `tests/test_processor.py` / Watcher: `tests/test_watcher_integration.py`（on_processed）/ 非対話・承認・拒否: `tests/test_cli_approval.py` |

## 検証結果

- `uv run pytest tests/test_cli_approval.py -q` → 26 passed（初期 13 + dedup 4 + M2 例外吸収 4 + M3 評価済みキャッシュ 5）
- `uv run pytest tests/test_processor.py -q` → 3 passed（既存 2 + M2 フック例外吸収 1）
- `uv run pytest tests/test_watcher_integration.py -q` → 12 passed（既存 10 + M1 直列化 2）
- `uv run pytest tests/test_template_history_reference.py -q` → 33 passed（coords 出力廃止でも維持）
- `uv run pytest -q`（フルスイート）→ **561 passed**（初期実装 550 + dedup 4 + M1 直列化 2 + M2 例外吸収 5）
- dedup テスト（tests/test_cli_approval.py 末尾 4 件）: 承認 / 拒否 / キャンセル後の再スキャンが
  `already_decided` になること、`skipped_non_interactive` が判断として記録されないことを固定。
  autouse fixture でテスト間の `_DECIDED` 分離を保証。
- M3 評価済みキャッシュテスト（2026-12-11 追加 5 件）: `no_proposal` / `skipped_non_interactive`
  が `_EVALUATED` に記録され再呼出が `already_evaluated` になること、mtime 変化で再評価されること、
  `reset_evaluation_cache()` の動作、`_EVALUATED` と `_DECIDED` の排他性を固定。
  autouse fixture で `_EVALUATED` もテスト間分離。
- M1 直列化テスト（tests/test_watcher_integration.py 末尾 2 件）: 承認ワーカー
  （`_start_serialized_approval_worker`）が同時に 1 件しか実行しないこと、`run_watchdog` の
  既定 callback が直列化ワーカーを起動し、複数の `_delayed` スレッドから同時に
  `on_processed` が呼ばれても承認（プロンプト）が重ならないことを固定。
- 実装時のテスト側調整: 対話分岐を検証するテスト（承認 / 拒否 / キャンセル / approve_failed /
  E2E）は pytest 下で既定 `can_prompt`（`sys.stdin.isatty()`）が False となるため、
  `can_prompt=lambda: True` を注入して対話経路を通している（実装の非対話スキップは
  `test_run_skips_when_non_interactive` / `test_default_can_prompt_false_when_stdin_not_tty`
  で別途固定）。