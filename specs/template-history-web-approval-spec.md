---
created: 2026-12-15
updated: 2026-12-17
---

# template_history 補正案の Web 承認 UI / API 仕様（Issue #79）

## 背景

Issue #75 で共有サービス `CorrectionProposalService`（補正計算・承認判定・DB 反映）、
Issue #77 で CLI 承認 UI が実装済み。本 Issue はその共有サービスを Web UI から利用し、
`template_history.coords_corrections` に基づく補正案（差分のある `name` / `amount` のみ）を
**トップページ（`/`）の「表示名」一覧の上部**に表示し、明示的な「はい / いいえ」操作のときだけ
共有サービスの承認・反映処理を呼び出す。

トリガーは「読み込む」: 画像を読み込み処理が完了すると一件ずつ補正案が現れる（非同期）。
拒否では templates / structured data を一切変更しない。FastAPI route は薄い境界とし、
補正計算・更新ロジックはサービス層に閉じ込める。

## アーキテクチャ

```
GET /  （トップページ全文・index.html）
  └─ read_root
       ├─ ReceiptService.get_all_receipts()                 … 既存（表示名一覧の items）
       ├─ CorrectionApprovalService.list_pending_proposals() … 新規（read-only・全 receipt・month なし）
       │    └─ 各 receipt: raw+structured 読込 → receipt_id 解決 → 共有 build_proposal
       │         → proposal（file_stem / receipt_id / structured_data_path を付与）
       │         → 拒否記録（in-memory _REJECTED）除外・db None は空
       └─ index.html: 表示名一覧の直上に #correction-region（corrections.html）を描画

POST /corrections/{file_stem}/approve  （fetch・明示承認）
  ├─ [PR80-P2-3] with controller.exclusive_section():  # busy 事前チェック廃止。
  │     _scan_lock を non-blocking 取得 → スキャン中/設定変更中は WatchBusyError → 409。
  │     ロック内で busy/pending フラグを再確認（フラグ直接注入への防御）。
  │     承認中のスキャン周期は _run_scan が non-blocking 取得に失敗してスキップされる。
  ├─ [guard] file_stem 不正（..//\ 含む） → 400
  ├─ CorrectionApprovalService.approve(file_stem) を exclusive_section 保持中のみ実行
  │    ├─ db_path None → 503（CorrectionServiceUnavailable）
  │    ├─ build_for_receipt(file_stem) → 候補なし/不正参照 → 404（ProposalNotFoundError）
  │    └─ 共有 CorrectionProposalService.apply_approval(proposal, db_path) → outcome:
  │         applied → 200 / not_applied → 409（CorrectionConflictError）/
  │         db_applied_file_failed → 409（CorrectionPartialApplyError・部分反映を明示）
  └─ 再描画した corrections.html 断片を返す（JS が #correction-region を innerHTML 置換・ロック外）

POST /corrections/{file_stem}/reject   （fetch・明示拒否）
  ├─ [guard] file_stem 不正 → 400
  ├─ [PR80-P2-3] 状態変更のみでも承認と同じ exclusive_section 境界でラップ（busy → 409）
  └─ CorrectionApprovalService.reject(file_stem) … in-memory 拒否記録 → DB 不変 → 更新後断片

GET /corrections  （断片。fetch 再取得・DB 切替後の再取得 refreshCorrections・テスト用）
  └─ corrections.html 断片のみ（read-only・ロック対象外）
```

構成要素:

- `app/services/correction_approval_service.py`（新規）: `CorrectionApprovalService` —
  Web 層のオーケストレーター（SRP）。補正計算・topmost ガード・DB 反映は全て共有
  `CorrectionProposalService`（#75）に委譲し、自らは「ファイル読込・receipt_id 解決・
  proposal への receipt_id / structured_data_path / file_stem 付与・HTTP 向け結果・
  ドメイン例外の返却」のみ行う。CLI 側（#77）や共有サービスは再実装しない。
- `app/web/server.py`: route は薄い境界（ガード → サービス呼出 → 例外の HTTPException 化 →
  断片返却）。`_is_safe_file_stem` でパストラバーサルを弾く。
- `app/web/templates/corrections.html`（新規）: 補正案カード断片（承認/拒否 fetch の swap 対象）。
- `app/web/templates/index.html`: 表示名一覧の直上に `#correction-region` + fetch 基 JS
  （`decideCorrection` + イベント委譲）。[PR80-P2-2] `postDbPath` 成功後に `refreshCorrections()`
  （`fetch('/corrections')` → `#correction-region` の innerHTML 置換）を呼ぶ — DB 切替後の
  補正カード stale を解消（DB 未選択で開いたページでも DB 選択直後にカードが描画される）。
  トップページは htmx を読まない（`/list` の htmx は触らない）。

ドメイン例外（route が HTTP へマップ）:

| 例外 | HTTP | 意味 |
|------|------|------|
| `CorrectionServiceUnavailable` | 503 | DB 未選択 / サービス利用不可 |
| `ProposalNotFoundError` | 404 | 補正候補なし / 不正なクリニック・履歴参照 / receipt 解決不可 |
| `CorrectionConflictError` | 409 | 共有 apply_approval が not_applied（テンプレ未学習・非 topmost 等のガード拒否。DB 不変） |
| `CorrectionPartialApplyError` | 409 | [PR80-P2-1] DB は承認済みだが structured ファイル書込失敗（`CorrectionConflictError` のサブクラス → route の 409 マップを継承）。detail に部分反映を明示。再試行はファイル修復のみ（DB 重複なし・Tx 内マーカーガード） |
|（ガード）controller busy | 409 | [PR80-P2-3] `exclusive_section` の `_scan_lock` non-blocking 取得失敗 or ロック内 busy/pending 再確認失敗（`watch_controller.BUSY_MESSAGE`） |
|（ガード）file_stem 不正 | 400 | 空・`/`・`\`・`..` を含む |

## 表示ルール

- **表示位置**: トップページの「表示名」一覧の直上 `#correction-region`（操作パネル・状態バーの
  下、表示名 table の前）。`/list` には置かない。
- **探索スコープ（Q1c=A）**: 描画時に保留中の全補正案を計算・表示（month スコープなし・
  トップページは月次でない）。状態なし・restart 安全。
- **表示対象**: 差分のある `name` / `amount` のみ（`proposal["corrections"]` をそのまま表示）。
  clinic 名をカード見出しに表示。other フィールドは出さない。
- **候補なし・差分なし・履歴なし・非 topmost**: 共有 `build_proposal` が None → カードを表示しない
  （「補正候補はありません」メッセージ）。ADR 001 に従い date↔topmost 変換は行わない。
- **receipt 特定**: `file_stem` → 正規名 raw パス `{file_stem}-raw_data.json` →
  `_resolve_receipt_id` 相当（正規名→preprocessed 名フォールバック、#72 昇格の source ズレ対応・
  #77 と同論理）。structured パスは `{file_stem}-structured_data.json`。
- **トリガー（Q1b=A）**: 「読み込む」（POST /images）連動・一件ずつ。ただし /images はコピーのみで
  処理は watch のポーリングで非同期 → 補正案は処理完了＋ポーリング reload 後に現れる
  （structured_count 増加検知で `location.reload()`）。1 読み込み = 1 画像。
- **拒否記録（Q3=A）**: in-memory `_REJECTED`（キー=file_stem=`{image_stem}_{mtime}`）。
  プロセス内では「同じ画像に同じ判断を二度要求しない」（CLI #77 `_DECIDED` の直接対応物）。
  承認は DB 反映で `build_proposal` が None になるため二度と現れない（restart でも不変）。
  拒否記録は restart で消える（CLI #77 と同一の挙動・MVP では許容・永続化は対象外）。
- **fetch 基**: 承認/拒否は `data-file-stem` + イベント委譲で `fetch POST /corrections/{file_stem}/{approve|reject}`、
  応答断片を `#correction-region` の innerHTML に置換。承認は明示 POST であり、表示/再描画だけでは
  承認にならない（受け入れ条件）。

## 承認の反映

- **サーバー側で rebuild（安全）**: クライアントは `file_stem` のみ送る。proposal 本体
  （approved_coords 等）はクライアントから受け取らない（改ざん防止）。承認時は `file_stem` から
  現在の DB 状態で proposal を再構築してから `approve` する。
- **反映対象**: `templates.coords_corrections`（+ 履歴スナップショット `template_history_approval`）と
  受信レシートの structured data（`receipts.normalized_json` + `corrections` 行）を単一トランザクション
  で反映し、続けて `*-structured_data.json` を原子書換（#75 に一任）。
- `process_input_json` は再実行しない（receipt 二重登録禁止・#75 契約）。
- **拒否（Q3）**: 共有 `approve` を呼ばない（= templates / structured data 不変）。
  カードを消す in-memory 記録のみ。
- **二重承認（Q5=A）**: 承認済み receipt は `build_proposal` が None（差分なし）ため、再度 approve すると
  404（候補なし）。「404 = 既に反映/候補なし」として扱う。
  [PR80-P2-1] 補足（部分反映経路): DB 反映済み・structured ファイル書込失敗の場合のみ
  「差分が残って再承認可能」な状態になる。この経路でも DB 層の重複防止ガード
  （`apply_approved_correction_with_receipt` の Tx 内マーカー照会: 同一
  (receipt_id, 'template_history_approval') の `template_history` 行があれば DB 更新を
  再実行せず True）により、再承認は **ファイル修復のみ** を試行し DB の行数（version /
  template_history / corrections）を増やさない。
- **承認結果の outcome（PR80-P2-1）**: 共有サービスは `apply_approval() -> str` で
  「未反映（not_applied）」と「DB 反映済み・ファイル未反映（db_applied_file_failed）」を区別する
  （`approve() -> bool` は互換ラッパーとして維持・CLI #77 は無変更）。Web 層は
  db_applied_file_failed を `CorrectionPartialApplyError`（409・detail に部分反映明示）として表示。
- **部分反映後のカード方針（PR80-P2-1）**: カードは残す（= 修復経路）。`_REJECTED` に入れない・
  承認ボタンを無効化しない。Tx 内マーカーガードにより再承認しても DB 重複なし（ファイル修復のみ）
  ことが構造保証されるため。

## 決定事項（plan.md 相談事項）

| Q | 内容 | 決定 |
|---|------|------|
| Q1 | 表示位置 + トリガー | トップページ（`/`）の「表示名」一覧の上部、「読み込む」連動・一件ずつ（ユーザー修正確定） |
| Q1b | トリガーのタイミング | A: 処理完了＋reload 後に現れる（非同期 watch 構造上） |
| Q1c | 探索スコープ | A: 描画時の全保留案（状態なし・restart 安全。month スコープ廃止） |
| Q2 | 「ロック中」→409 | A: `controller.is_processing or pending_process` → 409。[PR80-P2-3] 事前チェックを廃止し `exclusive_section()`（busy 確認〜反映完了を `_scan_lock` で直列化・TOCTOU 解消）へ更新 |
| Q3 | 拒否後のカード挙動 | A: in-memory 拒否記録→非表示（restart で喪失はリスク記載） |
| Q4 | 承認後の一覧 table 更新 | 実質解消（表示名一覧は name/amount を出さないため可視 stale 無し・カード消滅は断片 swap） |
| Q5 | 二重承認の扱い | A: 候補なし→404 |

## 受け入れ条件との対応

| 受け入れ条件 | 実装 | テスト |
|--------------|------|--------|
| 補正案がある場合、一覧の上部で差分フィールドと補正前後を確認できる | `read_root` の `list_pending_proposals` + `#correction-region` + `corrections.html` | `test_index_page_shows_correction_card` |
| 承認操作を行った場合のみ共有サービスによる承認・反映が実行され、拒否では DB / structured data が不変 | `approve` は共有 `approve` 経由・`reject` は未呼出 | `test_approve_updates_templates_and_structured` / `test_reject_leaves_db_unchanged` |
| fetch 更新でも表示・選択だけで承認済みにならず、明示的な承認操作が必要 | 承認は POST のみ | `test_render_does_not_approve` |
| 候補なし、差分なし、履歴不在の場合は承認カードが表示されない | `build_proposal` None → カードなし | `test_index_no_card_when_no_proposal` ほかサービス層テスト |
| 409 / 404 / 503 の各失敗経路、承認、拒否、断片更新を Web テストで検証 | route のガード + 例外マップ | `test_approve_404_when_no_proposal` / `test_approve_503_when_db_not_selected` / `test_correction_endpoints_409_when_controller_busy` / `test_correction_fragment` 系 |
| loopback-host ガードとパス制限が維持されている | 既存ガード維持 + `_is_safe_file_stem`（400） | `test_is_loopback_host_*` / `test_config_rejects_path_outside_home` / `test_correction_file_stem_guard` |

## リスク・トレードオフ

- **描画ごとの全保留案計算のコスト（Q1c=A）**: `read_root` は every render で `build_proposal` を走査する
  （各 receipt で raw JSON 読込 + DB 参照）ため receipt 数に比例して高コスト。個人利用規模
  （数十〜数百件）では許容。遅くなる場合は in-process キャッシュ（file_stem + structured mtime キー）を
  将来検討。
- **approve の部分反映（PR80-P2-1 で構造対策済み）**: 共有 `apply_approval` が
  `db_applied_file_failed` の場合「DB は更新済みだが structured ファイル反映失敗」。Web 層では
  `CorrectionPartialApplyError`（409・detail に部分反映明示）として扱い、カードは残置（修復経路）。
  再承認は Tx 内マーカーガードによりファイル修復のみ（DB 重複なし）。CLI #77 は bool 互換
  `approve()` を使うため「possible partial」warn のまま（outcome ベースへの改善は follow-up 候補）。
- **部分反映の恒久失敗**（権限・ディスク等）: カードは残り続けるが、再試行はファイル修復のみ
  （DB 重複なし）。恒久的に修復できない場合はユーザーが手動で structured を修正するまで
  エラーを繰り返す（detail が都度部分反映を明示）。
- **Web 修正経路（template_feedback）の busy ガード欠如（Issue #81 で対応済み）**: Web 修正
  `PUT /{file_stem}`（templates read-modify-write・version+1）と補填額保存 `PUT /list/items/...`
  （structured 全ファイル書換）は busy ガードを持たず、承認と同じ「クリニック最新テンプレの
  read-modify-write」を行うため並行実行で lost-update リスクがあった（PR #80 の指摘範囲外）。
  Issue #81 で修正候補①（exclusive_section への両 route 追加）を採用: 両 route を
  `controller.exclusive_section()`（承認・拒否と同じ `_scan_lock` 排他境界）でラップし、
  `WatchBusyError` → 409（detail = `watch_controller.WATCH_EDIT_BUSY_MESSAGE`）。
  詳細は `.hermes/rules/design-decisions.md`「Web UI の状態変更の原子性」および
  `tasks/issue_81/plan.md` 参照。
- **CLI とのプロセス間競合**: CLI 承認と Web 承認が同一 receipt に並行して到達しても、Tx 内
  マーカーガードは DB 重複を防ぐ。ただし両者が同時に実行された場合のファイル書換の
  last-write-wins は SQLite / ファイルロックの範囲（本対応のスコープ外・ユーザー決定:
  CLI と Web の同時扱いは想定しないため許容）。
- **拒否記録の restart 喪失**: `_REJECTED` はプロセス内のみ。restart すると拒否済みの補正案が再表示される
  （CLI #77 の `_DECIDED` がプロセス終了で消えるのと同一の挙動）。
- **補正後値の「正しさ」は保証されない**（#75/#77 と同じ）: 履歴 coords での近傍読取値が誤っていても
  承認時に反映される。UI 承認が最終判断。
- **認証 / 公開ホスト**: 追加しない（対象外）。loopback 個人利用前提を維持（`main.py --serve` の
  `is_loopback_host` ガード）。新たな任意パス入力を持たせない（file_stem は output_dir 内・
  db_path は controller 由来 = 既存制限付き）。

## 検証結果

### Issue #79（2026-12-15 実測）

- `tests/test_correction_approval_service.py`: 15 passed（読取系 8・reject 2・approve 5）
- `tests/test_web.py`: 77 passed（既存 67 + 新規 10: ハッピーパス 6 + 失敗経路 4）
- フル suite: **601 passed / 0 failed**（baseline 576 + 新規 25）
- loopback / パス制限 3 テスト: 3 passed（既存ガード維持）
- `black --check`: 変更ファイル all clean（line-length=119）

### PR #80 レビュー対応（2026-12-17 実測）

- `tests/test_correction_proposal_service.py`: 19 passed（既存 17 + 新規 2:
  重複防止ガード / apply_approval outcome・ファイル修復再試行）
- `tests/test_correction_approval_service.py`: 18 passed（既存 15 + fake seam 更新 1 +
  新規 3: 部分反映例外 / not_applied 衝突 / 再承認の DB 重複なし）
- `tests/test_watch_controller.py`: 52 passed（既存 48 + 新規 4: exclusive_section）
- `tests/test_web.py`: 83 passed（既存 77 + 新規 6: busy 境界 3・部分反映 route 1・
  DB 切替断片 2）
- `tests/test_cli_approval.py`: 26 passed（bool 互換 `approve()` のanchor・無変更）
- フル suite: **616 passed / 0 failed**（baseline 601 + 新規 15）
- `black --check`: 変更ファイル all clean（line-length=119）

## 関連

- 共有サービス仕様: `specs/template-history-correction-approval-spec.md`（#75）
- CLI 承認仕様: `specs/template-history-cli-approval-spec.md`（#77）
- 参照判定仕様: `specs/template-history-reference-spec.md`（#64）
- 実装計画・タスク: `tasks/issue_79/plan.md` / `tasks/issue_79/tasks.md`
- PR #80 レビュー対応: `.github/reports/pr-80-review.md`（指摘元）/
  `tasks/pr_80/plan.md` / `tasks/pr_80/tasks.md`（重複防止・exclusive_section・断片再取得の計画）