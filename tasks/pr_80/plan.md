# PR #80 レビュー対応: 補正承認の重複防止・スキャン競合・断片再取得（実装計画）

## Goal（1 文）

`.github/reports/pr-80-review.md` の指摘 3 件（[P2]#1〜#3）と改善提案に対応し、
Web 補正承認の「部分反映後の重複承認」「DB 切替後の補正カード stale」「busy ガードと
スキャン開始の TOCTOU」を、共有サービス・DB 層・WatchController・route・フロントエンドの
周辺経路込みで塞ぐ。

## 対応方針一覧

| 指摘 | 対応（採用） |
|------|--------------|
| [P2]#1 DB 反映後のファイル書き込み失敗を 409 のまま再試行可能にしている（重複承認リスク） | ① `apply_approved_correction_with_receipt` の**同一 Tx 内**に承認マーカー（receipt_id × change_reason='template_history_approval'）による重複防止ガードを入れる（二重承認は DB 再実行せずファイル修復のみ試行）。② 共有サービスに `apply_approval() -> outcome` を追加し「未反映」と「DB 反映済み・ファイル未反映」を区別（`approve() -> bool` は互換ラッパーとして維持）。③ Web 層は部分反映を新例外 `CorrectionPartialApplyError`（`CorrectionConflictError` のサブクラス → 従来どおり 409、detail が部分反映であることを明示）で表示。 |
| [P2]#2 DB 切替後に補正カードを再取得しない | **ユーザー指定どおり `GET /corrections` の再取得**。index.html の `postDbPath` 成功後に `refreshCorrections()`（`fetch('/corrections')` → `#correction-region` の innerHTML 置換）を追加。 |
| [P2]#3 Busy 判定と承認処理が watcher のスキャン開始に対して原子的でない | `WatchController` に `exclusive_section()` context manager を追加（`_scan_lock` を non-blocking 取得 → 失敗は `WatchBusyError`、ロック内で busy/pending フラグを再確認）。承認・拒否 route は busy 事前チェック（`_require_correction_not_busy`）を廃止し、サービス呼出全体を `exclusive_section()` でラップ。`WatchBusyError` → 409 マップを追加。 |
| 改善提案（テスト） | ファイル書き込み失敗の注入テスト（DB が一度だけ更新される／再試行で history・corrections が重複しない／UI が部分成功を誤再承認させない）を共有・Web サービス・Web route の各層で固定。DB 切替後の断片更新とスキャン競合のテストも追加。 |

## 現状（検証済みコンテキスト・2026-12-15 実測）

### 承認反映の現状（[P2]#1 の原因）

- 共有 `CorrectionProposalService.approve()`（`app/services/correction_proposal_service.py:186-253`）:
  ① `apply_approved_correction_with_receipt`（templates + receipts + corrections を単一 Tx、
  `app/db.py:771-858`）が commit された後、② `_apply_structured_file` で structured JSON を原子書換。
  ファイル失敗時は **False を返すだけ**（`:249-252`）。False は「ガード拒否で DB 未反映」と
  「DB 反映済み・ファイル未反映」の**両方**を意味する（区別不能）。
- Web 層 `CorrectionApprovalService.approve()`（`app/services/correction_approval_service.py:156-187`）:
  False を `CorrectionConflictError`（`:178-185`）→ route は 409。フロントエンド
  （`index.html:72-87` `decideCorrection`）はエラー表示のみでカードを更新・無効化しない。
- 再試行時の重複経路: structured ファイルが古いまま → `build_for_receipt` が proposal を再構築
  （差分は残る）→ `apply_approved_correction_with_receipt` は**重複検出なし**に template version+1・
  template_history 挿入・corrections 行挿入を再実行し得る。仕様（Q5=A「二重承認は候補なし→404」）は
  正常経路では成立するが、この部分失敗経路では成立しない。
- 重複防止の材料は既にある: `template_history` 行は `receipt_id` + `change_reason` を保持
  （`app/db.py:832-848`）。承認パスは `change_reason='template_history_approval'` + receipt_id で
  挿入される（`correction_proposal_service.py:240`）。一方、テンプレ学習・ユーザー修正の
  feedback 経路は `change_reason='user_correction'`（`app/template_feedback.py:131`）で、
  マーカー照会は誤検出しない（両 reason の分離を grep で検証済み）。
- CLI（#77, `app/cli_approval.py:215-220`）も同じ共有 `approve` を使うため、**Tx 内ガードは
  CLI 経路にも自動的に効く**。CLI は False を「possible partial」として warn するだけ
  （`_DECIDED` で再プロンプトはしない）。

### busy ガードの現状（[P2]#3 の原因）

- `app/web/server.py:115-118` `_require_correction_not_busy()`: `controller.is_processing or
  pending_process` を**確認してから**サービスを呼ぶ。確認〜呼出の間に `_run_scan()` が
  `_scan_lock` を取得してスキャン開始し得る（TOCTOU）。
- `WatchController._run_scan()`（`app/services/watch_controller.py:237-263`）は `_scan_lock`
  （`:85`）を保持したまま `_is_processing = True` を立て、finally で下ろす。つまり
  **ロックを保持している間 `_is_processing` は必ず False**（ロック取得自体が排他保証）。
  一方 `_pending_process` はロック外でも True になり得る（`copy_image` がコピー時に設定）。
- 既存の排他網羅: `set_input_dir` / `set_preprocess_mode` / `select_db_path` / `create_db_path` /
  `copy_image` はすべて `_scan_lock` を non-blocking 取得し、失敗時 `WatchBusyError`（→ 409）。
  承認・拒否だけこの網から漏れている。
- 既存テスト `tests/test_web.py:1484-1506` は `_is_processing = True` を直接注入して 409 を検証
  している。ロック内にもフラグ確認を残すことでこの挙動も維持する（ defense-in-depth）。

### DB 切替後の断片 stale（[P2]#2 の原因）

- `index.html:138-151` `postDbPath`: `POST /config` 成功後に `/config` の応答を捨て
  `fetchStatus()` → `applyStatus()` するだけで `#correction-region` を更新しない。
  DB 未選択で開いたページでは、DB を選択しても補正カードは空のまま（リロードまで復旧しない）。
- `GET /corrections`（`server.py:193-201`）は断片のみ返す端点が**既に存在**し、
  `get_correction_approval_service` は実行時に `controller.db_path` を読むため、
  DB 切替後の再取得で新 DB のカードが描画される。サーバ側の裏付けは不要（JS の追加のみ）。

### 競合・周辺経路の整理（「周辺経路も含めて確認」の結果）

| 経路 | 書き込み対象 | 現状の直列化 | 本対応後 |
|------|--------------|--------------|----------|
| watcher スキャン `_run_scan` | receipts 行 INSERT・新規 raw/structured ファイル | `_scan_lock` 保持 | 承認・拒否が `exclusive_section` で直列化（スキャンはロック中はスキップ） |
| 承認・拒否（Web） | templates / template_history / receipts.normalized_json / corrections・既存 structured 書換 | **なし**（事前チェックのみ） | `_scan_lock` 保持中のみ実行 |
| 設定変更（input_dir / preprocess / DB 選択・作成 / 画像コピー） | 状態・DB ファイル | non-blocking `_scan_lock` | 承認中是对に 409（既存挙動維持） |
| CLI 承認（#77・別プロセス） | 共有 approve と同じ DB 更新 | プロセス内 `_DECIDED` のみ | Tx 内マーカーガードを継承（重複防止）。プロセス間の直列化は SQLite Tx に委譲（残存リスクは後述） |
| Web 修正 `PUT /{file_stem}` → template_feedback | templates / template_history('user_correction') / structured 書換 | **なし** | スコープ外（follow-up 候補） |
| 補填額保存 `PUT /list/items/...` | structured ファイル（compensation キー） | **なし** | スコープ外（follow-up 候補） |
| `read_root` / `GET /corrections` | read-only（build_proposal は DB 書き換えない） | なし（不要） | ロック不要のまま |

- テンプレ書き込み元は approve 経路（'template_history_approval'）と feedback 経路
  （'user_correction'・Web 修正由来）の 2 系統。スキャン経路自体は templates を書かない
  （receipts と出力ファイルのみ。`upsert_template` の呼び出しは `template_feedback.py` のみ）。
- Web 修正経路（template_feedback）は busy ガードを持たず、approve と同じ「最新テンプレの
  read-modify-write」を行うため、テンプレ更新の lost-update リスクがある。ただし PR #80 の
  指摘範囲外（follow-up 候補として記録）。

### テスト baseline

- フル suite: **601 passed / 0 failed**（2026-12-15 実測、`uv run pytest -q`、約 84 秒）。
- `tests/test_correction_proposal_service.py:203-237` に既存の「ファイル書き込み失敗 → False・
  DB は更新済み」テストあり（monkeypatch `_apply_structured_file` → False）。本対応後も
  `approve()` の bool 互換として通る必要がある。
- `tests/test_correction_approval_service.py:282-303` は fake `approve` 注入で 409 経路を検証。
  `apply_approval` へ切り替えるためこの fake の注入先も更新する。

## 設計方針 / アーキテクチャ

### D1: 承認重複防止ガードは DB 層・同一 Tx 内（`app/db.py`）

`apply_approved_correction_with_receipt` の `with conn` 冒頭に、receipt_id 指定時へ
承認マーカー照会を追加する:

```sql
SELECT 1 FROM template_history
WHERE receipt_id = ? AND change_reason = ?
LIMIT 1
```

（引数は `receipt_id` と `history_reason`。既定 'template_history_approval'）。

- マーカーが存在する場合: **DB 更新を再実行せず True を返す**（= DB は既に承認済み状態）。
  呼び出し側はそのまま③ structured ファイル修復を試行する → 「DB 更新を再実行せずファイルを
  修復する」（レビュー対応案）を Tx 境界まで含めて実現する。
- ガードを Tx 内（同一接続）に置く理由: マーカー照会と Tx の TOCTOU を塞ぐため。サービス層で
  照会してから Tx を呼ぶと、CLI と Web の並行承認（別プロセス）で窓が残る。SQLite の書き込み
  ロックにより同一 Tx 内の照会＋更新は直列化される。
- マーカーキーを `(receipt_id, change_reason)` にする理由: 承認は receipt 単位で 1 回
  （承認後は差分なし → 新規 proposal が作れない）ため receipt スコープで足りる。
  'user_correction'（feedback 経路）と reason が異なるため誤検出しない。
  制約: 同一 receipt への 2 度目の正当承認が必要になる将来機能が出た場合はキーを
  （changed_fields 等）まで細分化する（YAGNI・今回は導入しない）。
- `apply_approved_correction`（receipt 無しの薄いラッパー）は `receipt_id=None` のため
  ガード対象外（挙動不変）。

### D2: 承認結果の区別は共有サービスに outcome を追加（`correction_proposal_service.py`）

```python
APPROVAL_APPLIED = "applied"                      # DB + ファイルとも反映済み
APPROVAL_NOT_APPLIED = "not_applied"              # ガード拒否・ proposal 無効（DB 不変）
APPROVAL_DB_APPLIED_FILE_FAILED = "db_applied_file_failed"  # DB 承認済み・ファイル書込失敗
```

- 新規 `apply_approval(proposal, db_path) -> str`: 現行 `approve()` 本体を移動。
  事前検証失敗 / Tx False → `not_applied`、Tx True（※ D1 ガードによる「既に承認済み」を含む）
  → ファイル書込成功 `applied` / 失敗 `db_applied_file_failed`。Tx 内 ValueError は従来どおり
  伝播（全体ロールバック済み）。
- 既存 `approve(proposal, db_path) -> bool` は `apply_approval(...) == APPROVAL_APPLIED` の
  互換ラッパー。CLI（#77）と既存テスト（`test_approve_returns_false_when_structured_file_write_fails`
  ほか）の挙動は不変。
- D1 ガードとの関係: 部分反映後の再試行は「マーカー検出 → DB 再実行なし → ファイル修復のみ」。
  修復成功で `applied`、失敗なら `db_applied_file_failed`。**どの経路でも DB 行数は増えない**。

### D3: Web 層は部分反映を独立例外で表示（`correction_approval_service.py` / `server.py`）

- 新例外 `CorrectionPartialApplyError(CorrectionConflictError)`（サブクラス → route の既存
  409 マップがそのまま効く。detail に「DB 更新済み・structured ファイル書込失敗（再試行は
  ファイル修復のみ・DB 重複なし）」を含む明示メッセージ）。
- `CorrectionApprovalService.approve()` は `apply_approval` を呼ぶ:
  - `applied` → True
  - `db_applied_file_failed` → `CorrectionPartialApplyError`（409・部分反映を明示）
  - `not_applied` → 従来どおり `CorrectionConflictError`（409）
  - ValueError は従来どおり `CorrectionConflictError` へ変換。
- route（`server.py:203-226`）は構造的に変更不要（サブクラスのため）。テストで
  detail の部分反映メッセージと「再試行しても DB が重複しない」ことを固定する。
- fake 注入の DI seam（`proposal_service=` 引数）は `apply_approval` を期待する形に更新する
  （既存テスト `test_approve_raises_conflict_when_shared_approve_fails` 等）。後方互換の
  フォールバック分岐は入れない（YAGNI・消費側はテストのみで確認済み）。
- **部分反映時のカード方針**: カードは残す（= 修復経路）。`_REJECTED` に入れない・
  承認ボタンを無効化しない。理由: D1 ガードにより再承認は DB 重複なし（ファイル修復のみ）で、
  エラー detail が部分反映であることを明示するため。レビュー対応案の「再承認カードを残さない」
  に対する逸脱は、重複防止ガードで「再承認しても重複しない」ことを構造保証できるため
  趣旨（重複承認の防止）を満たす。相談事項 Q1 参照。

### D4: busy 境界の原子的化（`watch_controller.py` / `server.py`）

`WatchController` に追加:

```python
@contextmanager
def exclusive_section(self) -> Iterator[None]:
    """[PR80-P2-3] 承認・拒否とスキャンを直列化する。

    _scan_lock を non-blocking 取得（スキャン中・設定変更中は WatchBusyError）。
    ロック内で busy/pending フラグを再確認する（pending はロック外でも True になり得るため）。
    ロック保持中 `_is_processing` は必ず False（_run_scan はロック内で立てる）が、
    フラグ直接注入（テスト等）への防御としても確認する。
    """
```

- `server.py` の承認・拒否 route: `_require_correction_not_busy()` 呼出を削除し、
  サービス呼出を `with controller.exclusive_section():` でラップ。`WatchBusyError` → 409 の
  マップを route に追加（`_require_correction_not_busy` は削除）。
- 排他意味:
  - スキャン中に承認 → ロック取得失敗 → 409（busy 方針の競合時保証）。
  - 承認中にスキャン周期 → `_run_scan` の non-blocking 取得に失敗 → そのサイクルはスキップ（承認完了後に処理される。watch の遅延は承認 1 件の DB Tx + ファイル書込時間以下）。
  - 拒否も同じ境界でラップ（レビュー対応案「拒否は状態変更のみでも同じ境界で扱う」）。
  - 設定変更・画像コピーは既存どおり non-blocking → 承認中は 409。
- デッドロック分析: `exclusive_section` 保持中に呼ばれる `service.approve` は controller の
  メソッドを呼ばない（DB + ファイルのみ）。lock の入れ子なし。
- イベントループ: async route 内でロックと同期 I/O を保持するが、既存 route（post_config 等が
  non-blocking acquire する controller メソッドを同期呼出）と同じ挙動。loopback 個人利用前提で
  許容（sync def 化はスコープ外）。
- `read_root` / `GET /corrections`（read-only）はロック対象外。

### D5: DB 切替後の補正断片再取得（`index.html`）— ユーザー指定（`GET /corrections` 再取得）

```js
async function refreshCorrections() {
    const region = document.getElementById('correction-region');
    if (!region) return;
    try {
        const resp = await fetch('/corrections');
        if (resp.ok) { region.innerHTML = await resp.text(); }
    } catch (e) { /* 次ポーリング/リロードで復旧 */ }
}
```

- `postDbPath`（db_path / db_create_path 共通）の `applyStatus(await fetchStatus())` の後に
  `await refreshCorrections()` を追加。
- input_dir・前処理の適用は補正カードに影響しないため対象外。
- 承認/拒否成功時の断片 swap（`decideCorrection`）は既存動作のまま。409（部分反映含む）は
  エラー表示のみ（カード残置 = 修復経路、D3 参照）。

### D6: テスト戦略（改善提案の反映）

1. **書き込み失敗の注入**（共有サービス層）: monkeypatch `_apply_structured_file`（既存テストの
   注入先）または `app.output.write_json_atomic` の OSError Raise で失敗を再現し、
   - DB が一度だけ更新される（version+1・history 1 行・corrections 1 行）
   - 再試行で history / corrections / template version が**重複しない**（D1 ガード）
   - 修復成功時はファイルが修復され `applied` になる
   を固定。`approve()` の bool 互換（失敗時 False）も既存テストで維持を確認。
2. **outcome の区別**（共有サービス層）: `apply_approval` が `applied` / `not_applied` /
   `db_applied_file_failed` を正しく返す（False の二重意味の解体、改善提案 2 番目）。
3. **Web サービス層**: `db_applied_file_failed` → `CorrectionPartialApplyError`、
   `not_applied` → `CorrectionConflictError`（fake 注入テストの更新）。
4. **Web route 層**: 失敗注入で 409 + detail に部分反映明示・template version 加算 1 回のみ・
   2 度目 POST（修復成功条件）で DB 重複なし + ファイル修復。スキャン実行中の 409
   （route レベル競合テスト）。既存 busy 注入テストはそのまま通ること。
5. **WatchController 層**: `exclusive_section` が（a）スキャン実行中に `WatchBusyError`、
   （b）pending 時に `WatchBusyError`、（c）保持中に `_run_scan` を呼ぶと scan_fn が
   実行されない（スキップ）、（d）ロック解放後に正常系、を固定。
6. **DB 切替後の断片更新**（改善提案 3 番目）: サーバ側 — DB 未選択 app で `POST /config`
   db_path 成功後 `GET /corrections` にカードが出る（JS の fetch 相当のサーバ検証）。
   JS 側 — index.html の regex テストで `refreshCorrections` 定義と `postDbPath` からの
   呼出を固定（既存の HTML/JS regex 規約に従う）。

## 相談事項（決定済み想定・変更要有）

| Q | 内容 | 推奨 |
|---|------|------|
| Q1 | 部分反映時に再承認カードを残すか | **A: 残す（修復経路・重複防止ガードで安全）**。B: 承認ボタン無効化は UI 増・修復経路を塞ぐため非推奨 |
| Q2 | outcome の表現 | **A: 文字列定数 + `apply_approval`**（bool 互換維持・最小変更）。B: dataclass/enum 導入は消費側が増えるまで不要 |
| Q3 | マーカーキー粒度 | **A: (receipt_id, change_reason)**。B: changed_fields 込みは Receipt 1 承認 1 回の現行モデルでは過剰 |
| Q4 | コミット分组 | 指摘 3 件 = code コミット 3 + docs 1 を提案（実装時のユーザー確認済みであること） |

## リスク・トレードオフ

- **D1 ガードの効く範囲**: 'template_history_approval' + receipt_id のマーカーは CLI / Web 両承認経路に
  共通する。同一 receipt への 2 度目の正当承認は将来機能が必要になるまで不可（Q3 参照）。
- **exclusive_section 中の watch 遅延**: 承認 1 件分（DB Tx + ファイル書換）スキャンサイクルがスキップされる。個人利用規模では無視できる。承認が長時間化する場合は別の排他境界を検討。
- **CLI とのプロセス間競合は残る**: CLI 承認と Web 承認が同一 receipt に並行して到達しても、
  D1 ガードは Tx 内照会で重複を防ぐ（DB 重複なし）。ただし両者が同時に実行された場合の
  ファイル書換の last-write-wins は SQLite / ファイルロックの範囲（本対応のスコープ外）。
- **Web 修正経路（template_feedback）の lost-update リスク**: busy ガードなし・テンプレ
  read-modify-write は approve と同一パターン。PR #80 指摘外のため follow-up 候補（別 Issue 化推奨）。
  補填額保存（structured 書換・busy ガードなし）も同様。
- **部分反映の恒久失敗**（権限・ディスク等）: カードは残り続けるが、再試行はファイル修復のみ
  （DB 重複なし）。恒久的に修復できない場合はユーザーが手動で structured を修正するまで
  エラーを繰り返す（detail が都度部分反映を明示）。

## 検証計画

```bash
# 変更単位のテスト
uv run pytest tests/test_correction_proposal_service.py tests/test_correction_approval_service.py \
    tests/test_watch_controller.py tests/test_web.py -v
# フル suite（baseline 601 + 新規。実測値を正とする）
uv run pytest -q
# 整形
uv run black app/db.py app/services/correction_proposal_service.py \
    app/services/correction_approval_service.py app/services/watch_controller.py \
    app/web/server.py tests/test_correction_proposal_service.py \
    tests/test_correction_approval_service.py tests/test_watch_controller.py tests/test_web.py
```

期待: 既存テスト全 pass（特に `test_approve_returns_false_when_structured_file_write_fails`・
`test_correction_endpoints_409_when_controller_busy`・CLI #77 のテスト群）+ 新規テスト pass。

## スコープ外（follow-up 候補・記録のみ）

- Web 修正 `PUT /{file_stem}`（template_feedback）と補填額保存 `PUT /list/items/...` の
  busy ガード欠如（structured / templates 書換の直列化）。詳細は 2026-12-15 ソース検証済み:
  - 共通メカニズム: structured ファイルの書き込み元はすべて**全ファイルの read-modify-write**
    （読込 → 差分変更 → `write_json_atomic`）で、ロックを持たない。`write_json_atomic` は
    単発 write の原子性のみ保証し、read-modify-write の交互実行は防げない → 並行実行で
    双方向の lost update が起こり得る。
  - 補填額保存（`receipt_list_service.py:137-145`）: 補填保存の読込が承認の書換より先行すると、
    承認の書き戻しが古い基底で上書きし **compensation が消失**（月別一覧の合計にも影響）。
    逆に承認の読込が補填保存の書込より先行すると、補填保存の書き戻しが古い基底で上書きし
    **補正が消失** → DB（補正済み）とファイル（未補正）が乖離 → ファイルに差分が残るため
    補正案カードが再表示される（T1 マーカーガードにより再承認は DB 重複なし・ファイル修復のみ）。
  - Web 修正（`receipt_updater.py:64-111` の structured 全ファイル書換 +
    `template_feedback.py:111-133` の templates read-modify-write・version+1）: 承認と同じ
    「クリニック最新テンプレの read-modify-write」を行うため、並行実行でどちらかの
    coords / version 更新が失われる（SQLite Tx は書換破損は防ぐが read-modify-write 競合は防げない）。
  - 修正候補（方向 A/B および templates 競合への Coverage 比較）:
    - ① exclusive_section への両 route 追加: 単一の `_scan_lock` で承認・編集・補填保存を
      直列化 → 方向 A/B と templates 競合ともプロセス内で解消。副作用: watch 処理中
      （scan/pending）の編集・補填保存が 409 になる（現状は許容）。CLI（別プロセス）は対象外。
    - ② file_stem 単位ロックレジストリ: 同一 structured ファイルの書き込み元
      （承認・編集・補填保存の 3 箇所すべてへの適用が必要）のみ直列化 → 方向 A/B を解消。
      UX 変化なし（待機 or 409）。ただし templates 競合は DB 側の競合のため clinic 単位
      ロックの併用が必要（単独だと件 1 の templates 側が未解決）。CLI は対象外。
    - ③ 楽観ロック（version 検証）: 読込時 version を保持し、無変更の時のみ書き込み・
      競合時は再読込 retry または拒否 → 方向 A/B を「未然防止」ではなく「検出＋retry」で
      解消。一番の侵襲（version フィールド・retry ロジック）だが、CLI（別プロセス）まで
      カバーできる唯一の手段。templates 側は既存 `templates.version` の流用可。
    - 推奨: プロセス内（Web サーバ）のみで足りれば ②（+ clinic 単位ロック）、処理中の
      409 を許容するなら ① が最も単純。別 Issue で ①/② を選択して対応。
    - 残存リスク（①② で共通）: CLI 承認（別プロセス）と Web 編集の structured ファイル競合。
      DB 側の重複は T1 マーカーガードで防止済み（CLI/Web どちらが先にきても DB 行は重複しない）。
    - 決定（2026-12-15・ユーザー）: CLI と Web の同時扱いは想定しないため、上記残存リスクは
      許容する。③（CLI カバー唯一の手段）は候補から除外し、然るべきときに ①/② を選択して対処する。
- CLI 承認の `approve_failed` 表示を `apply_approval` の outcome ベースに改善
  （#77 の log 文言のみ。重複防止自体は D1 で継承済み）。
- 補正提案計算の in-process キャッシュ（spec の既存記載）。

## 実装タスク

`tasks/pr_80/tasks.md` 参照（T0 文書保存 → T1 DB ガード → T2 outcome 区別 → T3 Web 層 →
T4 exclusive_section → T5 route 統合 → T6 断片再取得 → T7 統合検証・spec 反映）。

## 関連

- レビュー: `.github/reports/pr-80-review.md`
- 仕様: `specs/template-history-web-approval-spec.md`（#79）/ `specs/template-history-correction-approval-spec.md`（#75）
- 元実装計画: `tasks/issue_79/plan.md` / `tasks/issue_79/tasks.md`
- CLI 承認: `app/cli_approval.py`（#77）/ `specs/template-history-cli-approval-spec.md`
