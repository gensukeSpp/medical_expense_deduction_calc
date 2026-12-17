# Issue #81 実装タスク（TDD）: Web 領収書編集・補填保存と補正承認の書込み競合を防止

baseline（2026-12-17 実測）: `tests/test_web.py` **83 passed** / full suite **616 passed**。
作業ブランチ: `fix/read-modify-write-risk/81`。

## 依存グラフ

```mermaid
graph LR
  T1[Task1 補填保存 route 排他 409] --> T3[Task3 ロック保持窓 409 検証]
  T2[Task2 Web編集 route 排他 409] --> T3
  T1 --> T4[Task4 UI: htmx:responseError + #busy-error]
  T2 --> T4
  T3 --> T5[Task5 統合検証・commit]
  T4 --> T5
```

## タスク一覧（期待テスト件数は tests/test_web.py 基準）

| # | 内容 | RED 時（前）→ 期待 GREEN 時 |
| --- | --- | --- |
| T1 | 補填保存 route を exclusive_section でラップ（定数追加含む） | 83+1=84 → **84 passed**（新テスト 1 件が red） |
| T2 | Web 編集 route を exclusive_section でラップ | 84+1=85 → **85 passed** |
| T3 | ロック保持窓（busy フラグ無し）で両 route 409 を検証 | green-by-nature → **86 passed** |
| T4 | detail.html / list.html に busy メッセージ表示（+UI テスト） | 86+1=87 → **87 passed** |
| T5 | full-suite 検証（616 → 620）＋ commit 提案 | — |

---

## Task 1: 補填保存 route を exclusive_section で直列化（メッセージ定数追加含む）

**変更 1-1: `app/services/watch_controller.py` に定数を追加**

`BUSY_MESSAGE` 定数（34 行目付近）の直後に追加。

```python
# [Issue81] 編集・補填保存を watch と直列化するときの busy 通知メッセージ
# （watch スキャン中 / pending 処理中の 409 で UI に表示）
WATCH_EDIT_BUSY_MESSAGE = "画像読み込み中でなければ、 watch を停止させてください"
```

**変更 1-2: `app/web/server.py` の import に定数を追加**

```python
from app.services.watch_controller import DEFAULT_INPUT_DIR, WatchBusyError, WatchController
```
を
```python
from app.services.watch_controller import (
    DEFAULT_INPUT_DIR,
    WATCH_EDIT_BUSY_MESSAGE,
    WatchBusyError,
    WatchController,
)
```
に置換（`WatchBusyError`, `WatchController` は既存 import。black 整形後の形）。

**変更 1-3: `app/web/server.py` の補填保存 route（172-186 行）をラップ**

```python
    @app.put("/list/items/{file_stem}/compensation", response_class=HTMLResponse)
    async def receipt_list_update_compensation(
        file_stem: str,
        request: Request,
        service: ReceiptListService = Depends(get_receipt_list_service),
    ):
        """補填額を保存し、その月の一覧断片を返す（htmx）。

        [Issue81] watch（scan/pending）と直列化するため exclusive_section でラップする。
        WatchBusyError → 409（detail = WATCH_EDIT_BUSY_MESSAGE）。
        """
        form = await request.form()
        value = form.get("compensation", "")
        try:
            with controller.exclusive_section():
                service.save_compensation(file_stem, value)
        except WatchBusyError as exc:
            raise HTTPException(status_code=409, detail=WATCH_EDIT_BUSY_MESSAGE) from exc
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail="File not found")
        context = await _list_context(request, service)
        return templates.TemplateResponse(request=request, name="list_table.html", context=context)
```

**テスト 1-1: `tests/test_web.py` に追加（RED）**

`test_list_detail_edit_keeps_compensation`（ターゲット行付近）の後ろに追加:

```python
def test_compensation_409_when_controller_busy(correction_env, tmp_path):
    """[Issue81] スキャン中（busy）の補填額保存 PUT → 409 + メッセージ + structured 不変。"""
    from app.services.watch_controller import WATCH_EDIT_BUSY_MESSAGE, WatchController

    base = correction_env.db.parent
    ctl = WatchController(
        input_dir=str(base / "input"),
        output_dir=str(correction_env.out_dir),
        processed_dir=str(base / "processed"),
        failed_dir=str(base / "failed"),
        db_path=str(correction_env.db),
        data_dir=str(base / "data"),
        scan_fn=lambda *a, **k: None,
        ocr_factory=lambda: object(),
    )
    ctl._is_processing = True  # テスト専用注入: scan 処理中を再現
    app = create_app(output_dir=str(correction_env.out_dir), controller=ctl)
    with TestClient(app) as c:
        resp = c.put("/list/items/IMG_001_100/compensation", data={"compensation": "500"})
    assert resp.status_code == 409
    assert resp.json()["detail"] == WATCH_EDIT_BUSY_MESSAGE
    import json as _json

    data = _json.loads(correction_env.structured_path.read_text(encoding="utf-8"))
    assert "compensation" not in data  # 書き込まれていない
```

**検証（RED）:**
```bash
uv run pytest tests/test_web.py -q
```
期待: `83 passed, 1 failed`（新テストのみ失敗。`controller` 未参照のため今は 200 が返り 409 にならない）。

**検証（GREEN）:** 変更 1-1〜1-3 適用後、同一コマンド。
期待: `84 passed`。

---

## Task 2: Web 編集 route を exclusive_section で直列化

**変更 2-1: `app/web/server.py` の編集 route `update_item`（354-357 行）をラップ**

```python
        try:
            with controller.exclusive_section():
                result = service.update_receipt(file_stem, updates)
        except WatchBusyError as exc:
            raise HTTPException(status_code=409, detail=WATCH_EDIT_BUSY_MESSAGE) from exc
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail="File not found")
```

（`result` 以降の coord_errors 描画・JSON 返却は既存のまま変更しない。）

**テスト 2-1: `tests/test_web.py` に追加（RED）**

```python
def test_update_item_409_when_controller_busy(correction_env, tmp_path):
    """[Issue81] スキャン中（busy）の Web 編集 PUT /{stem} → 409 + メッセージ + structured 不変。"""
    from app.services.watch_controller import WATCH_EDIT_BUSY_MESSAGE, WatchController

    base = correction_env.db.parent
    ctl = WatchController(
        input_dir=str(base / "input"),
        output_dir=str(correction_env.out_dir),
        processed_dir=str(base / "processed"),
        failed_dir=str(base / "failed"),
        db_path=str(correction_env.db),
        data_dir=str(base / "data"),
        scan_fn=lambda *a, **k: None,
        ocr_factory=lambda: object(),
    )
    ctl._is_processing = True  # テスト専用注入: scan 処理中を再現
    app = create_app(output_dir=str(correction_env.out_dir), controller=ctl)
    with TestClient(app) as c:
        resp = c.put("/IMG_001_100", json={"name": "山田太郎"})
    assert resp.status_code == 409
    assert resp.json()["detail"] == WATCH_EDIT_BUSY_MESSAGE
    import json as _json

    data = _json.loads(correction_env.structured_path.read_text(encoding="utf-8"))
    assert data["name"] == "山田"  # 未反映
```

**検証（RED）:**
```bash
uv run pytest tests/test_web.py -q
```
期待: `84 passed, 1 failed`（新テストのみ失敗）。

**検証（GREEN）:** 変更 2-1 適用後、同一コマンド。期待: `85 passed`。

---

## Task 3: ロック保持窓（busy フラグ無し）でも両 route が 409 —— 検証のみ

`exclusive_section` はロック取得自体を busy 判定にするため、Task 1・2 の実装完了時点で
このテストは既に green（green-by-nature）。RED は生じない。

**テスト 3-1: `tests/test_web.py` に追加（即 GREEN）**

```python
def test_edit_and_compensation_409_when_scan_lock_held_without_flag(correction_env, tmp_path):
    """[Issue81] ロック保持中（busy フラグ未設定の窓）でも編集・補填が 409
    （exclusive_section はロック取得自体を busy 判定にする）。"""
    from app.services.watch_controller import WatchController

    base = correction_env.db.parent
    ctl = WatchController(
        input_dir=str(base / "input"),
        output_dir=str(correction_env.out_dir),
        processed_dir=str(base / "processed"),
        failed_dir=str(base / "failed"),
        db_path=str(correction_env.db),
        data_dir=str(base / "data"),
        scan_fn=lambda *a, **k: None,
        ocr_factory=lambda: object(),
    )
    assert ctl._scan_lock.acquire(blocking=False)  # フラグを立てずにロックだけ保持
    try:
        app = create_app(output_dir=str(correction_env.out_dir), controller=ctl)
        with TestClient(app) as c:
            edit = c.put("/IMG_001_100", json={"name": "テスト"})
            comp = c.put("/list/items/IMG_001_100/compensation", data={"compensation": "999"})
        assert edit.status_code == 409
        assert comp.status_code == 409
    finally:
        ctl._scan_lock.release()
```

**検証:**
```bash
uv run pytest tests/test_web.py -q
```
期待: `86 passed`（Task 1・2 の実装があれば即 green。無ければ Task 1・2 の未適用を見直す）。

---

## Task 4: UI に busy メッセージを表示（htmx:responseError + #busy-error）

**変更 4-1: `app/web/templates/detail.html`**

`</head>` の直前の `</script>` 終端まわり（169-170 行付近、既存 style 閉じ後）へ追加:

```html
    <script>
      // [Issue81] watch 処理中の 409 でフォームを壊さず busy メッセージを表示する
      document.addEventListener('htmx:responseError', function (evt) {
        if (evt.detail.xhr.status !== 409) return;
        evt.preventDefault();
        var text = evt.detail.xhr.responseText || '';
        var msg = text;
        try {
          var j = JSON.parse(text);
          if (j && j.detail) msg = j.detail;
        } catch (e) {}
        var el = document.getElementById('busy-error');
        if (el) { el.textContent = 'エラー: ' + msg; el.style.color = '#c00'; }
      });
    </script>
```

フォーム（`<form hx-put="{{ file_stem }}" ...>` 178 行）の直上に表示要素を追加:

```html
        <div id="busy-error"></div>
```

**変更 4-2: `app/web/templates/list.html`**

`</body>`（末尾）の直前に上記と同一の `<script>` を追加し、`#list-table-region`
（17 行目の div）の直上に表示要素を追加:

```html
    <div id="busy-error"></div>
```

**テスト 4-1: `tests/test_web.py` に追加（RED）**

```python
def test_edit_and_list_have_busy_error_ui(correction_env):
    """[Issue81] 詳細ページ・一覧ページに htmx:responseError ハンドラと #busy-error が埋め込まれる。"""
    app = create_app(output_dir=str(correction_env.out_dir), db_path=str(correction_env.db))
    with TestClient(app) as c:
        edit = c.get("/IMG_001_100")
        lst = c.get("/list")
    for page in (edit.text, lst.text):
        assert "htmx:responseError" in page
        assert 'id="busy-error"' in page
```

**検証（RED）:**
```bash
uv run pytest tests/test_web.py -q
```
期待: `86 passed, 1 failed`（新テストのみ。テンプレ未変更のため応答にハンドラが無い）。

**検証（GREEN）:** 変更 4-1・4-2 適用後、同一コマンド。期待: `87 passed`。

---

## Task 5: 統合検証と commit 提案

**検証:**
```bash
uv run pytest tests/test_web.py -q      # 期待: 87 passed
uv run pytest -q                        # 期待: 616 → 620 passed
black app/web/server.py app/services/watch_controller.py
```

**commit 提案（ユーザー確認後に実行。確認までは commit しない）:**

1. `fix #81: watch スキャンと直列化（補填保存・Web 編集の exclusive_section 適用 + 定数追加）`
   - `app/services/watch_controller.py`
   - `app/web/server.py`
2. `fix #81: 編集・補填 409 の busy メッセージを UI に表示（htmx:responseError）`
   - `app/web/templates/detail.html`
   - `app/web/templates/list.html`
3. `fix #81: 編集・補填保存の排他 409 と UI 表示のテスト追加`
   - `tests/test_web.py`

新規テストファイルではなく `tests/test_web.py` に追記するため `git add -f` は不要
（追跡済みファイルへの追記。必要なら `git status --short tests/test_web.py` で状態確認）。