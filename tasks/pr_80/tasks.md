# PR #80 レビュー対応: 実装タスク一覧

plan.md と companion。設計判断・競合・周辺経路分析は `tasks/pr_80/plan.md`、
レビュー元は `.github/reports/pr-80-review.md` を参照。

## 優先順位・依存関係

```mermaid
graph LR
    T0[T0: tasks/pr_80 文書保存 + baseline 実測] --> T1[T1: DB 層 承認重複防止ガード + テスト]
    T1 --> T2[T2: 共有サービス apply_approval outcome + テスト]
    T2 --> T3[T3: Web サービス 部分反映例外 + テスト]
    T0 --> T4[T4: WatchController exclusive_section + テスト]
    T3 --> T5[T5: route 統合（busy 境界）+ Web テスト]
    T4 --> T5
    T0 --> T6[T6: DB 切替後の断片再取得（index.html）+ テスト]
    T5 --> T7[T7: 統合検証 + spec 反映]
    T6 --> T7
```

**実装順序（推奨）**: T0 → T1 → T2 → T3 → T5（T4 は T3 と並行可）→ T6 → T7。
コミットは各 Task 末尾の提案（ユーザー確認後・auto-commit 禁止）。

## 実装の進め方（ハンドオーバー向け）

- **TDD サイクル**: 各 Task は Step1（失敗テスト作成）→ Step2（RED 確認）→ Step3（最小実装）→
  Step4（GREEN 確認）→ Step5（コミット提案・要確認）。実装前に必ず RED を確認する。
- **ブランチ**: `feature/web-approval-api/79`（既存・current・PR #80）。直接 `main` へ push しない。
- **テスト実行**: `.python-version`=3.11 のため plain `python` 不可。必ず `uv run pytest ...`。
- **baseline（2026-12-15 実測）**: フル suite **601 passed / 0 failed**（`uv run pytest -q`、約 84 秒）。
  最終 expect = 601 + 新規テスト数（実装後に実測・再集計。baseline は漂うため実測値を正とする）。
- **コミットはユーザー確認後**: 分组は plan.md Q4 の提案（code 3 + docs 1）または下記
  「コミット分组提案」をユーザー確認すること。
- **未追跡ファイルに注意**: `git status` に `test_logic.py` / `test_logic_2.py` / `000-format.md` /
  `requirements.txt` / `.github/reports/pr-80-review.md`（未追跡）と `.github/copilot-instructions.md` /
  `.mcp.json`（変更済み）がある。これらは本対応の対象外。`git add` は Task で明示したファイルのみ行い、
  `git add -A` / `git commit -a` を使わない。
- **U+FFFD / 文字化け検証**: 日本語 .md を write/patch した後は必ず
  `uv run python -c "print(open('<path>',encoding='utf-8').read().count(chr(0xFFFD)))"` を実行し、
  0 になるまで修復する。簡体字・外国語断片の混入も line スキャンで確認する
  （2026-12-15 の plan.md 作成時に「显示/成功后/查询」等の混入が実際発生し修復済み。再発に注意）。
- **整形**: 実装後 `uv run black app/db.py app/services/correction_proposal_service.py app/services/correction_approval_service.py app/services/watch_controller.py app/web/server.py tests/test_correction_proposal_service.py tests/test_correction_approval_service.py tests/test_watch_controller.py tests/test_web.py`（line-length=119）。
- **既存テストの維持**: 以下は変更せず pass が期待される（互換性の錨）:
  - `tests/test_correction_proposal_service.py::test_approve_returns_false_when_structured_file_write_fails`
    （`approve()` の bool 互換）
  - `tests/test_web.py::test_correction_endpoints_409_when_controller_busy`（busy 注入 409）
  - CLI #77 のテスト群（`tests/` 内 cli_approval 関連）

---

## T0: tasks/pr_80 文書を保存する

本内容（plan.md / tasks.md）を保存済み。確認のみ行う。

### Step 1–4

- `tasks/pr_80/plan.md` と `tasks/pr_80/tasks.md`（本書）が存在することを確認。
- U+FFFD 検証:
  ```bash
  uv run python -c "print(open('tasks/pr_80/plan.md',encoding='utf-8').read().count(chr(0xFFFD)))"
  uv run python -c "print(open('tasks/pr_80/tasks.md',encoding='utf-8').read().count(chr(0xFFFD)))"
  ```
  期待出力: `0`（両方）。
- 続行前に `uv run pytest -q` でフル suite baseline を実測（本書の 601 は 2026-12-15 実測値）。

### Step 5

コミット（要確認）: `docs #79: tasks/pr_80 PR #80 レビュー対応計画・実装タスク`
（`git add tasks/pr_80/` のみ。未追跡の無関係ファイルを含めない）

---

## T1: DB 層 — 承認重複防止ガード（同一 Tx 内マーカー照会）

**優先度: 高** — [P2]#1 の中核。`apply_approved_correction_with_receipt` の `with conn` 冒頭に、
receipt_id 指定時の承認マーカー照会（`template_history` の `receipt_id` × `change_reason`）を
追加する。マーカー存在時は DB 更新を再実行せず True を返す（呼び出し側はそのまま
structured ファイル修復のみ試行する）。

**Files:**
- Modify: `app/db.py:771-858`（`apply_approved_correction_with_receipt`）
- Test: `tests/test_correction_proposal_service.py`（実 DB を使う既存ファイル）

**Step 1: 失敗テストを作成**

`tests/test_correction_proposal_service.py` に追加（既存の `_box` / fixture 規約に従う）:

```python
def test_duplicate_approval_does_not_duplicate_db_rows(temp_db, tmp_path):
    """同一 receipt への 2 回目の承認反映は DB を重複させない（PR #80 review [P2]#1）。

    1 回目: templates version 1→2 + template_history 1 行 + corrections 1 行。
    2 回目: 変更なし（version 据え置き・履歴/corrections 行の増加なし）で True。
    """
    # upsert_clinic/upsert_template(topmost)/insert_receipt で準備
    # apply_approved_correction_with_receipt(db, "c1", coords, receipt_id="R1",
    #     structured_updates={"name": {"before": "", "after": "山田太郎"}}) → True
    # 2 回目の同一呼び出し → True だが:
    #   - templates version は 2 のまま（+1 しない）
    #   - template_history の行数は 1 回目と同じ（増えない）
    #   - corrections の行数は 1 回目と同じ（増えない）
    #   - receipts.normalized_json は 1 回目と同じ
```

既存 helper（`upsert_clinic` / `upsert_template` / `insert_receipt` / `get_db_connection`）を
`test_approve_updates_templates_and_structured` 等から流用する。

**Step 2: RED 確認**

`uv run pytest tests/test_correction_proposal_service.py::test_duplicate_approval_does_not_duplicate_db_rows -v`
Expected: FAIL — 2 回目で version が 3 になり、行数も増える。

**Step 3: 最小実装**

`app/db.py` の `apply_approved_correction_with_receipt` 内、`with conn:` 冒頭（テンプレ
SELECT より前）に追加:

```python
if receipt_id:
    # [PR80-P2-1] 承認重複防止ガード: 同一 receipt × 同一理由の承認マーカーが存在する場合、
    # DB 更新を再実行しない（部分反映後の再試行 = ファイル修復のみの経路。Tx 内照会により
    # CLI/Web 並行承認の TOCTOU も塞ぐ）。True = 「DB は承認済み状態」を意味する。
    already = conn.execute(
        "SELECT 1 FROM template_history WHERE receipt_id = ? AND change_reason = ? LIMIT 1",
        (str(receipt_id), history_reason),
    ).fetchone()
    if already:
        return True
```

docstring に「receipt_id 指定時、同一 (receipt_id, history_reason) の承認マーカーがあれば
再実行せず True（DB 承認済み状態）」を追記。`apply_approved_correction`（receipt 無しラッパー）
は `receipt_id=None` のため対象外（挙動不変）である旨も明記。

**Step 4: GREEN 確認**

`uv run pytest tests/test_correction_proposal_service.py -v`
Expected: 既存 17 + 新規 1 = 18 passed（既存テスト全 pass）。
特に `test_approve_returns_false_when_structured_file_write_fails`（ファイル失敗 → False・
version 2）が破れていないことを確認。

**Step 5: コミット提案（要確認）**

`fix #79: PR #80 レビュー対応 — 承認反映の重複防止ガード（Tx 内マーカー照会）`
`git add app/db.py tests/test_correction_proposal_service.py`

---

## T2: 共有サービス — `apply_approval` outcome 追加 + `approve` 互換維持

**優先度: 高** — [P2]#1 の「未反映」と「DB 反映済み・ファイル未反映」の区別。
`approve()` の bool 契約（CLI #77・既存テスト）は壊さない。

**Files:**
- Modify: `app/services/correction_proposal_service.py:186-253`（`approve` 本体を
  `apply_approval` へ移動し、`approve` はラッパー化）
- Test: `tests/test_correction_proposal_service.py`

**Step 1: 失敗テストを作成**

```python
def test_apply_approval_outcomes_and_file_repair_retry(temp_db, tmp_path, monkeypatch):
    """apply_approval の outcome 3 状態 + 部分反映後の再試行はファイル修復のみ（PR #80 review [P2]#1）。

    - ハッピーパス: "applied"（DB version+1・ファイル反映済み）
    - ガード拒否（非 topmost 等）: "not_applied"（DB 不変）
    - ファイル書込失敗（monkeypatch _apply_structured_file → False）:
        "db_applied_file_failed"・DB は更新済み（version+1・履歴/corrections 各 1 行）
      失敗注入を解除して再試行:
        "applied"・ファイルが修復される・version/履歴/corrections は増えない
    """
```

既存 `test_approve_returns_false_when_structured_file_write_fails`（203 行目〜）の注入手法
（`monkeypatch.setattr(svc_mod, "_apply_structured_file", lambda *a, **k: False)`）を流用する。
再試行時は monkeypatch を解除（or 別 function で 1 回目だけ False を返す stateful fake）。

**Step 2: RED 確認**

`uv run pytest tests/test_correction_proposal_service.py::test_apply_approval_outcomes_and_file_repair_retry -v`
Expected: FAIL — `apply_approval` 未定義（AttributeError）。

**Step 3: 最小実装**

`correction_proposal_service.py` に定数と `apply_approval` を追加:

```python
APPROVAL_APPLIED = "applied"
APPROVAL_NOT_APPLIED = "not_applied"
APPROVAL_DB_APPLIED_FILE_FAILED = "db_applied_file_failed"
```

- `apply_approval(proposal, db_path) -> str`: 現行 `approve()` 本体をそのまま移動。
  戻り値のマッピング: 事前検証失敗 / Tx False → `APPROVAL_NOT_APPLIED`、
  Tx True → `_apply_structured_file` 成功で `APPROVAL_APPLIED` / 失敗で
  `APPROVAL_DB_APPLIED_FILE_FAILED`。Tx 内 ValueError は伝播（従来どおり）。
  Tx True には T1 ガードによる「既に承認済み」ケースを含む（Doc に明記）。
- `approve(proposal, db_path) -> bool` は
  `return self.apply_approval(proposal, db_path) == APPROVAL_APPLIED` のラッパー。
  docstring に「bool 互換。詳細は apply_approval の outcome 参照」と追記。

**Step 4: GREEN 確認**

`uv run pytest tests/test_correction_proposal_service.py tests/test_cli_approval*.py -v`
（CLI 側テストのファイル名は `ls tests/ | grep cli_approval` で確認して実行）
Expected: 全 pass。既存の False 返却テスト・CLI #77 テスト群が無変更で通ること。

**Step 5: コミット提案（要確認）**

`fix #79: PR #80 レビュー対応 — 承認結果の outcome 区別（apply_approval 追加）`
`git add app/services/correction_proposal_service.py tests/test_correction_proposal_service.py`

---

## T3: Web サービス — 部分反映例外 `CorrectionPartialApplyError`

**優先度: 高** — [P2]#1 の Web 層表示。route の 409 マップはサブクラスで継承（変更不要）。

**Files:**
- Modify: `app/services/correction_approval_service.py:45-46`（例外追加）・`:156-187`（approve 実装）
- Test: `tests/test_correction_approval_service.py`

**Step 1: 失敗テストを作成**

```python
def test_approve_raises_partial_error_when_file_write_fails(proposal_env, monkeypatch):
    """DB 反映済み・ファイル書込失敗 → CorrectionPartialApplyError（route は 409・detail に部分反映明示）。"""
    # monkeypatch: app.output.write_json_atomic が OSError（または
    #   svc_mod._apply_structured_file → False）
    # svc = CorrectionApprovalService(out_dir, db)
    # pytest.raises(CorrectionPartialApplyError): svc.approve(file_stem)
    # DB は更新済み（template version == 2）

def test_approve_conflict_when_not_applied(proposal_env):
    """not_applied（ガード拒否）→ 従来どおり CorrectionConflictError。"""
    # fake proposal_service: apply_approval → APPROVAL_NOT_APPLIED
    # pytest.raises(CorrectionConflictError)

def test_reapproval_after_partial_does_not_duplicate_db(proposal_env, monkeypatch):
    """部分反映後の再承認は DB 重複なし（T1 ガード）+ 修復成功時は True。"""
    # 1 回目: 失敗注入 → CorrectionPartialApplyError・version 2
    # 2 回目: 注入解除 → svc.approve(...) is True・version 2 のまま・
    #   template_history / corrections 行数は不変・structured ファイルは修復済み
```

既存 `test_approve_raises_conflict_when_shared_approve_fails`（282 行〜）は
`fake.approve.return_value = False` を injecting しているため、
`fake.apply_approval.return_value = APPROVAL_NOT_APPLIED` への更新が必要
（fake 注入 seam の契約変更。plan.md D3 参照・フォールバック分岐は入れない）。

**Step 2: RED 確認**

`uv run pytest tests/test_correction_approval_service.py -v`
Expected: 新規 3 件 FAIL（`CorrectionPartialApplyError` 未定義等）+ 既存 fake 注入テストは
更新後 contract に合わせて FAIL が妥当（更新は Step 3 と同時に）。

**Step 3: 最小実装**

`correction_approval_service.py`:

```python
class CorrectionPartialApplyError(CorrectionConflictError):
    """DB は承認済みだが structured ファイル書込失敗（→ HTTP 409・detail で部分反映を明示）。

    再承認しても DB を重複させない（Tx 内マーカーガード、PR #80 review [P2]#1）。
    再試行は structured ファイル修復のみを試行する。
    """
```

`approve()` 本体は共有 `apply_approval` を呼ぶ形に更新:

```python
from app.services.correction_proposal_service import (
    APPROVAL_APPLIED, APPROVAL_DB_APPLIED_FILE_FAILED,  # 遅延 import は既存 pattern に従う
)
outcome = self._proposal().apply_approval(proposal, self.db_path)  # ValueError は従来どおり伝播
if outcome == APPROVAL_APPLIED:
    return True
if outcome == APPROVAL_DB_APPLIED_FILE_FAILED:
    raise CorrectionPartialApplyError(
        "DB は更新済みですが structured ファイルの書き込みに失敗しました"
        "（再試行はファイル修復のみを行います。DB の重複反映はありません）"
    )
raise CorrectionConflictError("補正の反映に失敗しました（テンプレ未学習 / 非 topmost 等）")
```

（ValueError の `except` → `CorrectionConflictError` 変換は現行 `:180-182` を維持。
docstring の Raises 節に `CorrectionPartialApplyError` を追加。）

**Step 4: GREEN 確認**

`uv run pytest tests/test_correction_approval_service.py -v`
Expected: 既存 15（fake 注入 1 件更新済み）+ 新規 3 = 18 passed 前後（実測で確認）。

**Step 5: コミット提案（要確認）**

T2 とまとめて 1 コミットでも可（分组はユーザー確認）:
`fix #79: PR #80 レビュー対応 — 部分反映を CorrectionPartialApplyError で明示`
`git add app/services/correction_approval_service.py tests/test_correction_approval_service.py`

---

## T4: WatchController — `exclusive_section()`（スキャンとの直列化境界）

**優先度: 高** — [P2]#3。T3 と並行実装可（依存なし）。

**Files:**
- Modify: `app/services/watch_controller.py:85` 近辺（`_scan_lock`）〜 新メソッド追加
- Test: `tests/test_watch_controller.py`

**Step 1: 失敗テストを作成**

```python
def test_exclusive_section_busy_while_scanning(tmp_path):
    """スキャン実行中（_scan_lock 保持）→ exclusive_section は WatchBusyError。"""
    # scan_fn が threading.Event で block する controller を作成
    # thread で _run_scan() 開始 → scan_fn 到達をEventで確認
    # with pytest.raises(WatchBusyError): with ctl.exclusive_section(): pass
    # event 解除 → thread join

def test_exclusive_section_busy_when_pending(tmp_path):
    """pending_process=True（ロック外で成立する状態）→ WatchBusyError。"""

def test_scan_skipped_while_exclusive_held(tmp_path):
    """exclusive_section 保持中に _run_scan() を呼ぶと scan_fn は実行されない（skip）。"""
    # scan_fn = MagicMock()
    # with ctl.exclusive_section(): ctl._run_scan()
    # scan_fn.assert_not_called()

def test_exclusive_section_flag_injection_still_busy(tmp_path):
    """_is_processing / _pending_process フラグの直接注入でも WatchBusyError（既存 busy 意味論の維持）。"""
```

**Step 2: RED 確認**

`uv run pytest tests/test_watch_controller.py -k exclusive_section -v`
Expected: FAIL — `exclusive_section` 未定義。

**Step 3: 最小実装**

`watch_controller.py` に追加（`from contextlib import contextmanager` import が必要）:

```python
@contextmanager
def exclusive_section(self) -> Iterator[None]:
    """[PR80-P2-3] 補正承認・拒否とスキャンを直列化する排他境界。

    _scan_lock を non-blocking 取得する（スキャン中・設定変更中は WatchBusyError → route は 409）。
    ロック保持中 `_is_processing` は必ず False（_run_scan はロック内で立てる）だが、
    pending_process はロック外でも True になり得るため両フラグをロック内で再確認する
    （テスト等のフラグ直接注入への防御も兼ねる）。
    """
    if not self._scan_lock.acquire(blocking=False):
        raise WatchBusyError(BUSY_MESSAGE)
    try:
        if self._is_processing or self._pending_process:
            raise WatchBusyError(BUSY_MESSAGE)
        yield
    finally:
        self._scan_lock.release()
```

docstring にデッドロックfree（保持中に controller メソッドを呼ぶサービスは無いこと）と
「スキャンはロック保持中 non-blocking 取得に失敗してスキップする」旨を追記。

**Step 4: GREEN 確認**

`uv run pytest tests/test_watch_controller.py -v`
Expected: 既存 + 新規 4 全 pass。

**Step 5: コミット提案（要確認）**

`fix #79: PR #80 レビュー対応 — WatchController exclusive_section（スキャン競合の直列化）`
`git add app/services/watch_controller.py tests/test_watch_controller.py`

---

## T5: route 統合 — busy 事前チェック廃止・exclusive_section ラップ

**優先度: 高** — [P2]#3 の route 側。T3・T4 の完了が必要。

**Files:**
- Modify: `app/web/server.py:115-118`（`_require_correction_not_busy` 削除）・
  `:203-240`（approve / reject route）
- Test: `tests/test_web.py`

**Step 1: 失敗テストを作成**

```python
def test_approve_409_while_scan_running(correction_env):
    """スキャン実行中に承認要求 → 409（exclusive_section による競合時保証）+ DB 不変。"""
    # scan_fn が Event で block する WatchController（既存 busy テスト
    # test_correction_endpoints_409_when_controller_busy の controller 構築を流用）
    # thread で _run_scan 開始 → POST approve → 409 + detail == BUSY_MESSAGE
    # _template_version == 1 → event 解除

def test_approve_partial_file_failure_409_and_retry_no_duplicate(correction_env, monkeypatch):
    """部分反映 → 409（detail に部分反映明示）→ 修復成功条件で再 POST → DB 重複なし + ファイル修復。"""
    # monkeypatch svc_mod._apply_structured_file: 1 回目 False / 2 回目 従来動作
    # 1st POST → 409・detail に「DB は更新済み」・template version == 2
    # template_history 行数 == 2（h1 + 承認 1）、corrections 行数 == 2（name/amount 各 1）
    # 2nd POST → 200・断片にカードなし・version == 2 のまま・履歴/corrections 行数不変・
    #   structured ファイルが修復済み（name == 山田太郎）

def test_reject_uses_exclusive_boundary(correction_env):
    """拒否も exclusive_section 境界で実行される（pending 時 409）。"""
```

既存テストの維持確認（変更しない）:
- `test_correction_endpoints_409_when_controller_busy`（フラグ注入 → 409。T4 の
  フラグ再確認で維持される）
- `test_approve_503_when_db_not_selected` / `test_approve_404_when_no_proposal` /
  `test_correction_file_stem_guard`

**Step 2: RED 確認**

`uv run pytest tests/test_web.py -k "scan_running or partial_file_failure" -v`
Expected: FAIL — route がまだ exclusive_section を使わず、スキャン中の承認が 409 にならない
（または partial detail が存在しない）。

**Step 3: 最小実装**

`server.py`:

1. `_require_correction_not_busy()`（`:115-118`）を削除。
2. approve / reject route を次の形に更新:

```python
@app.post("/corrections/{file_stem}/approve", response_class=HTMLResponse)
async def approve_correction(file_stem: str, request: Request, service=Depends(...)):
    _require_safe_file_stem(file_stem)
    try:
        with controller.exclusive_section():  # [PR80-P2-3] busy 確認から反映完了までスキャンと直列化
            service.approve(file_stem)
    except WatchBusyError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except CorrectionServiceUnavailable as e:
        raise HTTPException(status_code=503, detail=str(e))
    except ProposalNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except CorrectionConflictError as e:  # CorrectionPartialApplyError はサブクラスでここに来る
        raise HTTPException(status_code=409, detail=str(e))
    return templates.TemplateResponse(...)  # 断片返却はロック外（既存 position 維持）
```

reject route も同様に `with controller.exclusive_section():` でラップ（`WatchBusyError` → 409 マップ追加）。
`CorrectionPartialApplyError` の import は不要（`CorrectionConflictError` のサブクラスのため）。
spec・module docstring のガード記述（busy 事前チェック → exclusive_section）を同期更新。

**Step 4: GREEN 確認**

`uv run pytest tests/test_web.py -v`
Expected: 既存 77 + 新規 3 = 80 passed 前後（実測で確認）。

**Step 5: コミット提案（要確認）**

T3・T4 とまとめてでも可（分组はユーザー確認）:
`fix #79: PR #80 レビュー対応 — 承認/拒否 route を exclusive_section で直列化`
`git add app/web/server.py tests/test_web.py`

---

## T6: DB 切替後の補正断片再取得（`GET /corrections` 再取得）

**優先度: 中** — [P2]#2。**ユーザー指定: `GET /corrections` の再取得**。T0 後いずれのタイミングでも可。

**Files:**
- Modify: `app/web/templates/index.html:138-151`（`postDbPath`）+ `refreshCorrections` 関数追加
- Test: `tests/test_web.py`

**Step 1: 失敗テストを作成**

```python
def test_corrections_fragment_after_db_switch(web_client 相当, correction_env):
    """DB 未選択で開いた状態 → POST /config db_path → GET /corrections にカードが出る。

    （postDbPath の JS fetch 相当のサーバ側検証。create_app(db_path=None) で開始し、
    POST /config で correction_env の DB を選択 → GET /corrections に
    "name: 山田 → 山田太郎" が含まれる）
    """

def test_index_post_db_path_refreshes_corrections():
    """index.html の regex 検証: refreshCorrections 定義 + postDbPath からの呼出 + fetch('/corrections')。"""
    # 既存の HTML/JS regex テスト規約（Jinja の改行で空白一致が壊れるため regex）に従う
```

**Step 2: RED 確認**

`uv run pytest tests/test_web.py -k "db_switch or refreshes_corrections" -v`
Expected: FAIL — `refreshCorrections` 未定義（regex テスト）。サーバ側テストは
端点が既存のため pass が妥当な場合がある（その場合は regex 側を RED の錨とする）。

**Step 3: 最小実装**

`index.html`:

```js
async function refreshCorrections() {
    const region = document.getElementById('correction-region');
    if (!region) { return; }
    try {
        const resp = await fetch('/corrections');
        if (resp.ok) { region.innerHTML = await resp.text(); }
    } catch (e) { /* 取得失敗は次回のリロード/ポーリングで復旧 */ }
}
```

`postDbPath` 内の `applyStatus(await fetchStatus());` の直後に `await refreshCorrections();` を
追加（db_path / db_create_path 両ボタン共通の関数のため 1 箇所以外に呼出は不要）。
input_dir・前処理の適用は補正カードに影響しないため対象外（plan.md D5）。

**Step 4: GREEN 確認**

`uv run pytest tests/test_web.py -v`
Expected: 全 pass（既存の `test_get_corrections_fragment` 等は無変更）。

**Step 5: コミット提案（要確認）**

`fix #79: PR #80 レビュー対応 — DB 切替後に GET /corrections を再取得`
`git add app/web/templates/index.html tests/test_web.py`

---

## T7: 統合検証 + spec 反映

**優先度: 中** — 全 Task 完了後。

**Files:**
- Modify: `specs/template-history-web-approval-spec.md`
- Check: 全テスト / black

**Step 1: フル suite + 整形**

```bash
uv run pytest -q          # 期待: 601 + 新規（実測値を正とする・0 failed）
uv run black --check app/db.py app/services/correction_proposal_service.py \
    app/services/correction_approval_service.py app/services/watch_controller.py \
    app/web/server.py tests/test_correction_proposal_service.py \
    tests/test_correction_approval_service.py tests/test_watch_controller.py tests/test_web.py
```

**Step 2: spec 更新**

`specs/template-history-web-approval-spec.md` に反映:

- ドメイン例外表: `CorrectionPartialApplyError` 行追加（409・DB 承認済み・ファイル未反映・
  再試行はファイル修復のみ）。
- アーキテクチャ図: 承認/拒否 route のガードを「exclusive_section（busy 確認〜反映完了を
  _scan_lock で直列化）」に更新（`_require_correction_not_busy` 廃止）。
- 「承認の反映」節: 重複防止ガード（Tx 内マーカー照会）と部分反映後の回復経路
  （再承認 = ファイル修復のみ・DB 重複なし）を追記。Q5（二重承認）に部分反映経路の補足を追加。
- 「リスク・トレードオフ」: 部分反映の恒久失敗・Web 修正経路（template_feedback）の
  busy ガード欠如を follow-up 候補として記載（plan.md のスコープ外節と同期）。
- 検証結果節: 実測テスト数を更新。

**Step 3: 文書検証**

- 更新した spec の U+FFFD 検証（本書「実装の進め方」の規約）。
- `git diff --stat` で変更ファイルが Task 範囲内であることを確認（無関係ファイルの混入なし）。

**Step 4: コミット提案（要確認）**

`docs #79: PR #80 レビュー対応の spec 反映（重複防止・exclusive_section・断片再取得）`
`git add specs/template-history-web-approval-spec.md`

---

## コミット分组提案（ユーザー確認事項）

| # | コミット | 対象 Task | 内容 |
|---|----------|-----------|------|
| 1 | `docs #79: tasks/pr_80 PR #80 レビュー対応計画・実装タスク` | T0 | 文書保存 |
| 2 | `fix #79: PR #80 レビュー対応 — 承認反映の重複防止ガード（Tx 内マーカー照会）` | T1 | db.py + 共有テスト |
| 3 | `fix #79: PR #80 レビュー対応 — 承認結果の outcome 区別 + 部分反映例外` | T2+T3 | 共有/Web サービス + テスト |
| 4 | `fix #79: PR #80 レビュー対応 — busy 境界の直列化（exclusive_section）` | T4+T5 | controller + route + テスト |
| 5 | `fix #79: PR #80 レビュー対応 — DB 切替後に GET /corrections を再取得` | T6 | index.html + テスト |
| 6 | `docs #79: PR #80 レビュー対応の spec 反映` | T7 | spec 更新 |

**すべてコミット前にユーザーへ分组・内容を確認すること（auto-commit 禁止・ユーザープロファイル規約）。**
`git add` は各コミットで上記対象ファイルのみを明示指定する（未追跡の無関係ファイルを含まない）。
