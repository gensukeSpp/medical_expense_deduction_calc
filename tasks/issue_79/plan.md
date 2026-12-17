# Issue #79: template_history 補正案の Web 承認 UI / API（実装計画）

## Goal（1 文）

Issue #75 で実装済みの共有サービス（`CorrectionProposalService`）を Web UI から利用し、
`template_history.coords_corrections` に基づく補正案（差分のある `name` / `amount` のみ）を
**トップページ（`/`）の「表示名」一覧（クリニック / 調剤薬局名一覧）の上部**に表示し、
明示的な「はい / いいえ」操作のときだけ共有サービスの承認・反映処理を呼び出す。
トリガーは「読み込む」: 画像を読み込み処理が完了すると一件ずつ補正案が現れる（非同期）。
拒否では templates / structured data を一切変更しない。FastAPI route は薄い境界とし、
補正計算・更新ロジックはサービス層に閉じ込める。

## 現状（コンテキスト）

- **#75 実装済み（CLOSED）**: `app/services/correction_proposal_service.py` の `CorrectionProposalService`
  - `build_proposal(ocr_entries, structured, db_path) -> proposal | None` … #64 の異常判定
    （`TemplateHistoryReferenceChecker.check`）→ クリニック名→ID（read-only）→ `coord_basis == "topmost"`
    ガード（`'date'` / NULL=不明は None）→ 差分計算。差分なし・履歴なし・非 topmost は None。
    戻り値は `{clinic, clinic_id, history, corrections, approved_coords}`。**`receipt_id` /
    `structured_data_path` は含まれない**（UI 層が設定して `approve` を呼ぶ契約）。
  - `approve(proposal, db_path) -> bool` … `proposal["receipt_id"]` と
    `proposal["structured_data_path"]` が設定されていることを前提に、①`templates.coords_corrections`
    （+ 履歴スナップショット）と②受信レシートの structured data（`receipts.normalized_json` +
    `corrections` 行）を単一トランザクション（`apply_approved_correction_with_receipt`）で反映し、
    続けて③`*-structured_data.json` ファイルを原子書換。ファイル反映失敗時は False（DB は commit 済み
    = 部分反映リスクを戻り値で区別）。`process_input_json` は再実行しない（二重登録禁止）。
  - **実データ probe 検証済み（2026-12-11）**: clinic + template(topmost) + template_history +
    receipt + raw/structured を用意すると `build_proposal` が `{name: 山田→山田太郎,
    amount: 3500→3800}` の proposal を返し、`approve` は True（template version+1、履歴スナップショット
    `template_history_approval` 挿入、receipts.normalized_json 更新、structured ファイル更新、
    receipt 行数は不変）。承認後は `build_proposal` が None（差分なし）になることも確認。
- **#77 実装済み（CLOSED）**: `app/cli_approval.py` の CLI 承認 UI。`_resolve_receipt_id(db_path,
  canonical_raw_path)` は正規名 `{stem}_{mtime}-raw_data.json` → preprocessed 名
  `-raw_data.preprocessed.json` の順で `get_receipt_by_source_path` を再試行する（#72 昇格の
  source ズレ対応）。Web 側でも同等の receipt 解決が必要。「同じ画像に同じ判断を二度要求しない」
  （`_DECIDED`）は CLI 相当の発火モデルの参照。
- **#64 実装済み**: `app/services/template_history_reference.py` の `finalize_after_structured()` が
  CLI / Watcher 両経路の structured 確定後に参照判定（display-only）を行う。Web の `WatchController` は
  `scan_and_process` を `on_processed` なしで呼ぶため、CLI 承認 UI（#77）は Web で発火しない
  （= 本 Issue の Web 承認が新経路）。
- **Web トップページ（`/`, `index.html`）**: `server.py` の `read_root`（`@app.get("/")`）が
  `index.html` を `items`（`ReceiptService.get_all_receipts()`: `display_name =
  "{clinic}-{date} [{file_stem}]"`・无ければ `file_stem`）+ `ctl`（`controller.get_status()`）で描画。
  「表示名」一覧は index.html の `{% if items %}<table>…<th>表示名</th>…` 表（表示名一覧）。
  **補正カードはがこの表の直上（操作パネル・状態バーの下）に置く**（ユーザー指示: 表示位置は
  「表示名」一覧の上部）。
- **「読み込む」ボタンと非同期処理**: index.html の `#image-submit`（`読み込む`）は `POST /images`。
  `/images`（`upload_image`）は **コピーのみ**（`controller.copy_image` → input_dir）＋（watch 未 ON なら
  `start_watch` 自動開始）＋ `RedirectResponse("/", 303)`。実際の OCR 処理は **watch のポーリングで非同期**
  （画面も「コピーしました。watch が処理します（完了すると一覧にリンクが追加されます）」と表示）。
  処理完了で `structured_count` が増加し、index.html のポーリング（`applyStatus`・2 秒間隔）が
  `structured_count > prevStructuredCount` を検知 → `location.reload()` → トップページ再描画。
  **したがって補正案は「読み込む」直後ではなく、処理完了＋リロード後に現れる**（raw + structured + DB
  が揃ってからでしか計算できないため）。index.html:233 に「1枚ずつお読み込みください」※ → 「一件ずつ」
  と整合（1 読み込み = 1 画像）。
- **index.html の JS は fetch 基（htmx ではない）**: `postForm`（fetch）ヘルパ + 2 秒ポーリング
  `pollStatus` / `applyStatus`。htmx は `/list` 側（`list.html` / `list_table.html`）のみ。ゆえに
  トップページの承認/拒否も **fetch + DOM 更新（断片 swap）** で実装する（htmx 不採用）。
- **Web の DB / パス**: `create_app()` は `controller`（`WatchController`）を持ち、`get_db_path()` は
  `controller.db_path` を読む（実行時の DB 差し替えを反映）。`output_dir` は `get_output_dir()`。
  DB 未選択（`db_path is None`）の場合もある → 補正案は作れない（`list_pending_proposals` は空・
  `approve` は 503）。
- **既存のエラー→HTTP マップ**（`server.py`）: `WatchBusyError`→409、`FileNotFoundError`/clinic 不在→404、
  `RuntimeError("DB が設定されていません")`→503（`/admin/templates`）。`TemplateAdminService` は
  `ClinicNotFoundError`/`TemplateBasisConflictError`/`InvalidBasisError` を raise し route が HTTPException 化。
  本 Issue もこの規約に沿う。
- **loopback / パス制限**: `main.py` が `--serve` 起動時に `is_loopback_host(args.host)` で非 loopback を
  拒否（認証なしのため）。`validate_input_dir` / `select_db_path` はホームディレクトリ配下の絶対パスのみ許可。
  既存テスト `tests/test_args.py::test_is_loopback_host_*`、`tests/test_web.py::test_config_rejects_path_outside_home`。
  本 Issue の補正エンドポイントは `file_stem`（output_dir 内）と `controller.db_path`（既に制限付き）のみを使い、
  新たな任意パス入力を持たせない → 既存制限を維持する。`file_stem` のパストラバーサル（`..`/`/` 含む）は
  `_is_safe_file_stem` で弾く。
- **ADR 001**: 座標基準は topmost/leftmost が正。date anchor / `coord_basis` の変更・date↔topmost 変換は
  行わない。`coord_basis != "topmost"`（date / 不明）は #75 の build/approve が既に拒否するため、
  Web 層は追加ガード不要（共有サービスに委譲）。
- **依存**: `questionary` は #77 で導入済み（CLI 専用。Web では使わない — fetch/HTTP のため）。
- **テスト baseline（2026-12-11 実測）**: フル suite **576 passed / 0 failed**（`uv run pytest -q`、約 78 秒）。
  `tests/test_web.py` は **67 passed**。`.python-version`=3.11 のため `uv run pytest ...` で実行。

## 設計方針 / アーキテクチャ

### 全体像

```
GET /  （トップページ全文・index.html）
  └─ read_root
       ├─ service.get_all_receipts()                    … 既存（表示名一覧の items）
       ├─ CorrectionApprovalService.list_pending_proposals()   … 新（read-only・全 receipt・month なし）
       │    └─ 各 receipt: raw+structured 読込 → receipt_id 解決 → 共有 build_proposal
       │         → proposal（file_stem / receipt_id / structured_data_path を付与）
       │         → 拒否記録（in-memory _REJECTED）除外・db None は空
       └─ index.html: 表示名一覧の直上に #correction-region（corrections.html）を描画

「読み込む」(POST /images) → copy → watch 非同期処理 → structured_count 増加 → ポーリング reload
  └─ トップページ再描画 → 表示名一覧の上部に新しい補正案カードが 1 件現れる（一件ずつ）

POST /corrections/{file_stem}/approve   （fetch・明示承認）
  ├─ [guard] controller が処理中/pending → 409（「ロック中」）
  ├─ [guard] file_stem 不正（..//\） → 400
  ├─ CorrectionApprovalService.approve(file_stem)
  │    ├─ db_path None → 503（サービス利用不可）
  │    ├─ build_for_receipt(file_stem) → 候補なし/不正参照 → 404
  │    └─ 共有 CorrectionProposalService.approve(proposal, db_path) → bool
  └─ 再描画した corrections.html 断片を返す（JS が #correction-region を innerHTML 置換）

POST /corrections/{file_stem}/reject    （fetch・明示拒否）
  └─ CorrectionApprovalService.reject(file_stem) … in-memory 拒否記録 → DB 不変 → 更新後断片

GET /corrections   （fetch・断片。テスト/再取得用・任意）
  └─ corrections.html 断片のみ
```

- **新規サービス** `app/services/correction_approval_service.py` の `CorrectionApprovalService` を置く。
  Web 層のオーケストレーター（SRP）で、**補正計算・DB 反映は全て共有 `CorrectionProposalService` に委譲**し、
  自らは「ファイル読込・receipt_id 解決・proposal への receipt_id/structured_data_path 付与・
  HTTP 向け結果/例外の返却」のみ行う。CLI 側（`app/cli_approval.py`）や共有サービスは再実装しない。
  `list_pending_proposals(month=None)` は month=None で全件（T1 実装済み・変更不要）。
- **route は薄い境界**: `server.py` の補正エンドポイントは「controller の Busy ガード + file_stem ガード →
  サービス呼び出し → 例外を HTTPException 化 → 断片返却」のみ。補正計算・更新ロジックを埋め込まない。
- **承認はサーバー側で rebuild（安全）**: クライアントは `file_stem` のみ送る。proposal 本体
  （approved_coords 等）はクライアントから受け取らない（改ざん防止）。承認時は `file_stem` から現在の
  DB 状態で proposal を再構築してから `approve` する。
- **拒否は DB 不変**: `reject` は shared `approve` を呼ばない（= templates / structured data 不変）。
  カードを消す in-memory 記録（`_REJECTED`・Q3）はプロセス内のみ（restart で消える = リスクに記載）。
- **fetch 基（htmx ではない）**: トップページ（index.html）は htmx を読み込まない（fetch + DOM 更新）。
  承認/拒否ボタンは `data-file-stem` + イベント委譲で `fetch POST /corrections/{file_stem}/{approve|reject}`、
  応答の断片（corrections.html）を `#correction-region` の innerHTML に置換。**承認は明示 POST であり、
  表示/再描画だけでは承認にならない**（受け入れ条件）。`/list` の htmx は触らない（別画面）。

### 決めたポイント

| 観点 | 決定 |
|------|------|
| 補正案の算出 | 共有 `CorrectionProposalService.build_proposal` のみ。Web 側では再実装しない。判定・topmost ガード・差分は #75 に委譲（ADR 001 整合も共有サービス側で担保）。 |
| 表示対象 | 差分のある `name` / `amount` のみ（`proposal["corrections"]` をそのまま表示）。clinic 名をカード見出しに表示。other フィールドは出さない。 |
| 表示位置 | **トップページ（`/`）の「表示名」一覧の直上 `#correction-region`**（index.html・操作パネル/状態バーの下、表示名 table の前）。`/list` には置かない（ユーザー指示）。 |
| トリガー | **「読み込む」（POST /images）連動・一件ずつ**。ただし `/images` はコピーのみで処理は watch 非同期 → 補正案は処理完了＋ポーリング reload 後に現れる（「読み込む」押下直後ではない）。1 読み込み = 1 画像（index.html:233）。 |
| 探索スコープ | **案A: 描画時に保留中の全補正案を計算・表示**（month スコープなし・トップページは月次でない）。状態なし・restart 安全。性能コストはリスク節（キャッシュで軽減可）。「一件ずつ」は 1 読み込み 1 補正案の workflow で充足（未承認が溜まれば複数カード可・厳密 1 件が欲しい場合は案B = 要相談）。 |
| 候補なし・差分なし・履歴なし | `build_proposal` が None → カードを表示しない（受け入れ条件）。 |
| receipt 特定 | `file_stem` → 正規名 raw パス `{file_stem}-raw_data.json` → `_resolve_receipt_id` 相当（正規名→preprocessed フォールバック、#77 と同論理）。structured パスは `{file_stem}-structured_data.json`。 |
| 承認の反映 | `proposal["receipt_id"]` / `proposal["structured_data_path"]` を設定してから共有 `approve`。反映対象（templates + structured + 履歴スナップショット）は #75 に一任。`process_input_json` 再実行しない。 |
| 拒否 | shared `approve` を呼ばない（DB 不変）。カード非表示の in-memory 記録は Q3（`_REJECTED`）。 |
| エラーマップ | db_path None→**503** / 候補なし・不正クリニック/履歴参照・receipt 不在→**404** / ロック中（controller busy）→**409** / file_stem 不正→**400**。既存 `server.py` の規約に準拠。 |
| 「ロック中」の解釈 | `controller.is_processing or controller.pending_process`（scan 処理中）を 409 とする（既存 `WatchBusyError`→409 踏襲）。Q2 で確認済み（変化なし）。 |
| route の薄さ | ビジネスロジックは `CorrectionApprovalService` に閉じ込め、route はガード+委譲+HTTPException 化のみ。 |
| loopback / パス制限 | 新たな任意パス入力を持たせない（file_stem は output_dir 内・db_path は controller 由来=既存制限付き）。既存ガードテストが green のことを確認。`file_stem` のパストラバーサル（`..`/`/` 含む）は `_is_safe_file_stem`（400）で弾く。 |
| 承認後の表示名一覧 | 一覧は `{clinic}-{date} [{file_stem}]` のみ（name/amount を出さない）ため、承認（name/amount 変化）による可視 stale は起きない（Q4 実質解消）。カード消滅は断片 swap で対応。詳細ページは再訪時に新値を読む。 |
| 認証 / 公開ホスト | 追加しない（対象外）。loopback 個人利用前提を維持。 |

### 処理フロー（読み込み → 承認 1 件）

```
「読み込む」→ POST /images（copy のみ）→ watch 非同期処理 → structured_count 増加 → ポーリング reload
  └─ GET /（トップページ再描画）
       └─ #correction-region に補正案カード（clinic・name/amount の before→after・はい/いいえ）が 1 件現れる
            ├─ 「はい」click → fetch POST /corrections/{file_stem}/approve
            │    ├─ controller busy → 409（「処理中です」） / file_stem 不正 → 400
            │    ├─ db_path None → 503
            │    ├─ proposal 再構築 → None（候補なし/ already 承認済み）→ 404
            │    ├─ 共有 approve → True/False
            │    └─ JS が更新後断片を #correction-region に置換（カード消滅・他カードは残る）
            └─ 「いいえ」click → fetch POST /corrections/{file_stem}/reject
                 └─ DB 不変 → in-memory 拒否記録 → JS が断片置換（カード非表示）
```

## ファイル変更一覧

| ファイル | 変更 |
|----------|------|
| `app/services/correction_approval_service.py` | **新規**: `CorrectionApprovalService`（`list_pending_proposals` / `build_for_receipt` / `approve` / `reject` + ドメイン例外 `CorrectionServiceUnavailable` / `ProposalNotFoundError` / `CorrectionConflictError` + `_REJECTED` / `reset_rejections`）。T1 で実装済み設計・変更不要。 |
| `app/web/server.py` | `get_correction_approval_service` 依存追加、`read_root`（`/`）に補正コンテキスト付与、`POST /corrections/{file_stem}/approve` / `.../reject`（+ 任意 `GET /corrections` 断片）、Busy ガード→409・file_stem ガード→400・db None→503・ProposalNotFound→404 のマッピング・`_is_safe_file_stem`。 |
| `app/web/templates/index.html` | 表示名一覧の直上に `<div id="correction-region">{% include "corrections.html" %}</div>` 追加 + 承認/拒否の fetch 基 JS（イベント委譲・断片 swap）。 |
| `app/web/templates/corrections.html` | **新規**: 補正案カード断片（clinic 見出し・name/amount 差分・はい/いいえボタン（`data-file-stem`・fetch 用）・候補なし時のメッセージ）。month フィールドなし。 |
| `tests/test_correction_approval_service.py` | **新規**: サービス層テスト（list_pending_proposals / build_for_receipt / approve / reject・例外）。T1/T2・Web 層とは独立。 |
| `tests/test_web.py` | 追記: 補正エンドポイントの Web テスト（**トップページ**カード表示・承認・拒否・断片・404/409/503・file_stem パストラバーサル・loopback/パス制限維持）。 |
| `specs/template-history-web-approval-spec.md` | 実装後の仕様書（T5・任意。feature 起点命名）。 |
| `.hermes/rules/` 該当 rule・`AGENTS.md` | 実装後の反映（T5・任意。Web 承認の運用・ディレクトリ構成追記）。 |

## 受け入れ条件 → テスト対応

| #79 受け入れ条件 | 実装 / テスト |
|------------------|--------------|
| 補正案がある場合、一覧の上部で差分フィールドと補正前後を確認できる | `read_root` の `list_pending_proposals` + index.html の表示名一覧直上 `#correction-region` + `corrections.html`。`test_index_shows_correction_card_with_before_after`（GET / に clinic・name/amount の before→after・はい/いいえ） |
| 承認操作を行った場合のみ共有サービスによる承認・反映が実行され、拒否では DB / structured data が不変である | `approve` は共有 `approve` 経由・`reject` は未呼出。`test_approve_updates_db_and_structured`（template version+1・履歴スナップショット・structured 更新）/ `test_reject_leaves_db_unchanged`（templates/structured/receipt 不変） |
| fetch 更新でも表示・選択だけで承認済みにならず、明示的な承認操作が必要である | 承認は POST のみ。`test_render_does_not_approve`（GET / 後は DB 不変）+ `test_approve_requires_post`（GET では反映されない） |
| 候補なし、差分なし、履歴不在の場合は承認カードが表示されない | `build_proposal` None → カードなし。`test_no_card_when_no_proposal`（異常なし/履歴なし/差分なしの各ケース） |
| 409 / 404 / 503 の各失敗経路、承認、拒否、断片更新を Web テストで検証する | `test_approve_404_when_no_proposal` / `test_approve_409_when_controller_busy` / `test_approve_503_when_db_not_selected` / `test_correction_fragment_not_full_html`（断片のみ・`<html` なし） |
| Web の loopback-host ガードとパス制限が維持されていることを既存テストまたは追加テストで確認する | 既存 `test_args.py::test_is_loopback_host_*`・`test_web.py::test_config_rejects_path_outside_home` が green。`test_correction_endpoint_rejects_path_traversal`（file_stem に `..`/`/`→400）追加 |

## リスク・トレードオフ・未確定事項

- **描画ごとの全保留案計算のコスト（案A）**: `read_root` は every render で `build_proposal` を走査する
  （各 receipt で raw JSON 読込 + DB 参照）ため receipt 数に比例して高コスト。トップページは初期ロード
  + 各処理完了（reload）都度描画される。個人利用規模（数十〜数百件）では許容だが、遅くなる場合は
  in-process キャッシュ（file_stem + structured mtime キー）を将来検討。永続化された「pending 補正案」
  フラグは本 Issue では対象外（#75 の承認時永続化に委譲済み・処理側 persistence は別機能）。
- **「読み込む」トリガーの非同期タイミング**: `/images` はコピーのみで、補正案は watch 処理完了＋
  ポーリング reload 後にしか現れない（押下直後ではない）。raw + structured + DB が揃ってからでしか
  計算できないため物理的に不可避。「一件ずつ」は 1 読み込み 1 画像（index.html:233）で充足。
- **複数保留案の表示（案A）**: 未承認のまま複数読み込むと複数カードが並ぶ。「一件ずつ」は per-load
  workflow（都度承認/拒否すれば実質 1 件）で充足する解釈。厳密に 1 件だけ出したい場合は案B
  （直近処理分のみ・保留状態の保持が必要・in-memory 版は restart で消える）— 必要なら要相談。
- **「同じ画像に同じ判断を二度要求しない」（CLI #77 原則）と拒否記録の restart 喪失（Q3）**:
  `_REJECTED`（in-memory・キー=file_stem=`{image_stem}_{mtime}`）は CLI #77 の `_DECIDED`
  （プロセス内・キー=`{stem}_{mtime}-raw_data.json`・`_JUDGMENT_STATUSES` を記録）の直接対応物。
  **プロセス内では原則が守られる**: 承認は DB 反映（templates + structured）で `build_proposal` が
  None（差分なし）になるため二度と現れず（restart でも不変・in-memory 記録不要）、拒否は `_REJECTED`
  で除外され二度と要求されない。キーが file_stem（mtime 込み）のため、画像差し替え（再処理で
  新 mtime）は新しい判断対象になる（CLI と同じ）。**ただし `_REJECTED` はプロセス内のみ** —
  restart すると拒否済みの補正案が再表示される（拒否は DB を変えないため `build_proposal` が
  引き続き候補を返す）。これは CLI #77 の `_DECIDED` がプロセス終了で消えるのと同一の挙動
  （MVP では許容・永続化は対象外）。拒否を restart 越えで保持したい場合は Q3=C（永続化・
  小さな永続ストア＝DB テーブル/sidecar が必要・要相談）。
- **承認後の表示名一覧（Q4）**: 一覧は `{clinic}-{date} [{file_stem}]` のみで name/amount を出さない
  ため、承認による可視 stale は起きない（実質解消）。カード消滅は承認応答の断片 swap（fetch）で対応。
  詳細ページ（`/{file_stem}`）は再訪時に structured を新値で読む。
- **二重承認（Q5）**: 承認済み receipt は `build_proposal` が None（差分なし）ため、再度 approve すると
  404（候補なし）。「404 = 既に反映/候補なし」として扱う（idempotent な 200 や「409 already decided」は
  MVP ではしない）。
- **補正後値の「正しさ」は保証されない**（#75/#77 と同じ）: 履歴 coords での近傍読取値が誤っていても
  承認時に反映される。UI 承認が最終判断。
- **approve の部分反映**: 共有 `approve` が False の場合「DB は更新済みだが structured ファイル反映失敗」の
  可能性。Web 層では False を 409（`CorrectionConflictError`）として扱い、stderr/ログに警告を残す
  （CLI #77 と同じ思想）。
- **テストコピペの前提**: tasks.md 内のコピペテストは fixture 実態に合わせて RED→GREEN で修正する
  （特に Web テストは `TestClient` の redirect 既定・既存 fixture との整合に注意）。期待 pass 数は
  `uv run pytest -q` の実測 baseline（576）起点で再集計する。テスト数 itself は Web 10 件（T3=6 + T4=4）
  で従来設計と不変（final expect 601）。

## 関連 Issue との整合（#64 / #74 / #75 / #77）

| # | 観点 | 確認結果（本計画の解釈） |
|---|------|--------------------------|
| 1 | #75 の `approve` 契約 | `receipt_id` / `structured_data_path` を UI 層が設定する契約。Web サービスが `build_for_receipt` で両方を設定してから `approve`。CLI（#77）と同じ委譲先。 |
| 2 | #74 の「CLI と Web は別 PR」 | 本 Issue は Web のみ。#75（共有）は CLOSED、#77（CLI）は CLOSED のため、Web 統合のみ新規実装。 |
| 3 | #74 の「承認時のみ templates 更新・structured data 更新」 | #75 の `approve` が templates + structured + 履歴スナップショットを単一 Tx で反映済み。Web 層は再実装しない（委譲）。 |
| 4 | #64 の display-only 参照判定 | `finalize_after_structured`（CLI/Watcher）は変更しない。Web の補正カードは別経路（`CorrectionApprovalService`）で後段に追加。 |
| 5 | #77 の「Web はプロンプトしない」保証 | CLI 承認 UI は `on_processed` 注入方式で Web（`WatchController`→`scan_and_process`）に発火しない。本 Issue の Web 承認は fetch/HTTP の新経路であり、CLI 承認 UI とは独立。「一件ずつ発火」は CLI の per-image モデルに倣うが、Web は「読み込む→非同期処理→reload」で実現する。 |
| 6 | #72 昇格と receipt source ズレ | 前処理あり経路は receipt 行の `source_path` が preprocessed 名のまま。`build_for_receipt` は `_resolve_receipt_id` 相当（正規名→preprocessed）で解決（#77 と同論理）。 |
| 7 | ADR 001 | date anchor / `coord_basis` 変更・date↔topmost 変換は行わない。非 topmost は #75 の build/approve が拒否（Web 層は追加ガード不要）。 |

## 相談事項（2026-12-11 ユーザー修正 + 既定記録・後から覆せる）

| Q | 内容 | 選択肢 | 決定 / 既定 |
|---|------|--------|----------|
| Q1 | 表示位置 + トリガー | `/list` 上部 → **トップページの「表示名」一覧の上部**、「読み込む」連動・一件ずつ | **確定（ユーザー修正）**: `/list` ではなく index.html の表示名一覧の直上。 |
| Q1b | トリガーのタイミング | A: 処理完了＋reload 後に現れる / B: 「読み込む」押下で即時同期処理 | **A**（非同期 watch 構造上、B は既存設計変更が必要。clarify 未回答のため推奨で進行） |
| Q1c | 探索スコープ | A: 描画時に全保留案（状態なし・restart 安全） / B: 直近処理分のみ（CLI 風・状態保持要・restart で消える） | **A（ユーザー確定 2026-12-11）** |
| Q2 | 「ロック中」→409 の解釈 | A: `controller.is_processing or pending_process`→409 | **A**（変化なし・確認済み） |
| Q3 | 拒否後のカード挙動 | A: in-memory 拒否記録→非表示 | **A**（変化なし。restart で喪失はリスク節に記録） |
| Q4 | 承認後の一覧 table 更新 | — | **実質解消**: 表示名一覧は name/amount を出さないため可視 stale 無し。カード消滅は断片 swap（fetch）で対応。 |
| Q5 | 二重承認の扱い | A: 候補なし→404 | **A**（変化なし） |

> Q1c はユーザー確定（A・2026-12-11）。Q1b は clarify タイムアウトのため推奨（A）で進行し、ここに記録する（後から覆せる）。
> Q1c を B に変更する場合、T3/T4 の Web テスト設計（保留案の表示範囲）が変わるため要相談。