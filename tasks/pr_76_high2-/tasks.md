# PR #76 高優先指摘対応：実装タスク一覧

事前確認: コードは PR #76 で実装済み。本対応はレビュー指摘の修正のみ。

## 依存
```
T1(db NULL guard) --> T2(db with_receipt 単一Tx) --> T3(approve 利用) --> T4(マイナー) --> T5(回帰)
```
TDD サイクル（赤→緑）で実施。コミット毎に確認。全対象テストは `uv run pytest tests/test_db.py tests/test_correction_proposal_service.py -q`。

---

## T1 [高-2]: db の topmost ガード修正（NULL 拒否）+ テスト

### Step1 失敗テスト（tests/test_db.py 追加）
```python
def test_apply_approved_correction_rejects_null_basis(temp_db: Path) -> None:
    """coord_basis が NULL（基準不明）でも topmost 扱いせず反映しない（PR #76 [高-2]）。"""
    from app.db import apply_approved_correction, get_db_connection, upsert_clinic

    upsert_clinic(temp_db, "c1", "X")
    with get_db_connection(temp_db) as conn:  # NOT NULL DEFAULT を迂回して NULL 挿入
        conn.execute(
            "INSERT INTO templates (id, clinic_id, version, coords_corrections, coord_basis) VALUES (?, ?, ?, ?, NULL)",
            ("t1", "c1", 1, '{"name": "A"}'),
        )
    assert apply_approved_correction(temp_db, "c1", {"name": "B"}, changed_fields=["name"]) is False
    with get_db_connection(temp_db) as conn:
        t = conn.execute("SELECT coords_corrections, coord_basis FROM templates WHERE id='t1'").fetchone()
        assert t["coord_basis"] is None
        assert t["coords_corrections"] == '{"name": "A"}'
        assert conn.execute("SELECT COUNT(*) AS c FROM template_history").fetchone()["c"] == 0
```

### Step2 失敗確認（現行 `(coord_basis or "topmost")` だと NULL を topmost 扱い→このテストが失敗する）
```bash
uv run pytest tests/test_db.py::test_apply_approved_correction_rejects_null_basis -q
```
（赤）

### Step3 実装（db.py）
```python
            if row is None or row["coord_basis"] != "topmost":
                return False
```

### Step4 通過確認
```bash
uv run pytest tests/test_db.py -q
```

### Step5 コミット（要確認）: `fix #75: coord_basis NULL を topmost 扱いしない（PR #76 [高-2]）`

---

## T2 [高-3]: db に with_receipt（単一 Tx）を追加 + テスト

### Step1 失敗テスト（tests/test_db.py 追加：既存 apply_approved_correction の成功テストを with_receipt で再現 + receipts 反映 + 失敗時全部不変）

```python
def test_apply_approved_correction_with_receipt_atomic(temp_db: Path) -> None:
    """①templates と ②receipts(normalized_json+corrections) が単一 Tx で同時反映される。"""
    import json

    from app.db import (
        apply_approved_correction_with_receipt,
        get_db_connection,
        insert_receipt,
        upsert_clinic,
        upsert_template,
    )

    upsert_clinic(temp_db, "c1", "X")
    upsert_template(temp_db, "t1", "c1", version=1, coords_corrections={"name": "OLD"}, coord_basis="topmost")
    insert_receipt(temp_db, "R1", "/x/R1.jpg", None, {"name": ""})

    ok = apply_approved_correction_with_receipt(
        temp_db, "c1", {"name": [[0, 100, 10, 110]]},
        changed_fields=["name"], receipt_id="R1",
        structured_updates={"name": {"before": "", "after": "山田太郎"}},
    )
    assert ok is True
    with get_db_connection(temp_db) as conn:
        t = conn.execute("SELECT version, coords_corrections FROM templates WHERE id='t1'").fetchone()
        assert t["version"] == 2
        assert json.loads(t["coords_corrections"]) == {"name": [[0, 100, 10, 110]]}
        assert conn.execute("SELECT COUNT(*) AS c FROM template_history").fetchone()["c"] == 1
        r = conn.execute("SELECT normalized_json FROM receipts WHERE id='R1'").fetchone()
        assert json.loads(r[0])["name"] == "山田太郎"
        corr = conn.execute("SELECT field_name, new_value FROM corrections WHERE receipt_id='R1'").fetchall()
        assert len(corr) == 1
        # new_value は native after（この場合は str）を保持


def test_apply_approved_correction_with_receipt_rolls_back_on_failure(temp_db: Path) -> None:
    """receipt 存在（structured_updates 指定）で反映失敗時、templates も巻き戻る（単一 Tx）。"""
    from app.db import (
        apply_approved_correction_with_receipt,
        get_db_connection,
        insert_receipt,
        upsert_clinic,
        upsert_template,
    )

    upsert_clinic(temp_db, "c1", "X")
    upsert_template(temp_db, "t1", "c1", version=1, coords_corrections={"name": "OLD"}, coord_basis="topmost")
    insert_receipt(temp_db, "R1", "/x/R1.jpg", None, {"name": ""})
    # structured_updates で不整合（new_value 無し）→ 例外で全体ロールバック
    with pytest.raises(ValueError):
        apply_approved_correction_with_receipt(
            temp_db, "c1", {"name": [[0, 100, 10, 110]]},
            changed_fields=["name"], receipt_id="R1",
            structured_updates={"name": {}},  # after 欠如 → ValueError
        )
    with get_db_connection(temp_db) as conn:
        assert conn.execute("SELECT coords_corrections FROM templates WHERE id='t1'").fetchone()[0] == '{"name": "OLD"}'
        assert conn.execute("SELECT COUNT(*) AS c FROM template_history").fetchone()["c"] == 0
        assert conn.execute("SELECT COUNT(*) AS c FROM corrections").fetchone()["c"] == 0
```

（`pytest` は test_correction_proposal_service と同様 import 済み前提。test_db.py 冒頭に `import pytest` がなければ追加）

### Step2 失敗確認
```bash
uv run pytest tests/test_db.py::test_apply_approved_correction_with_receipt_atomic tests/test_db.py::test_apply_approved_correction_with_receipt_rolls_back_on_failure -q
```
（ImportError/AttributeError で赤）

### Step3 実装（db.py）
- 内部ヘルパ `_apply_corrections_to_receipt(conn, receipt_id, structured_updates)`: add_correction と同ロジックを同一接続で実行（receipt 存在検証、normalized_json 更新、corrections 行挿入）。after 欠如は ValueError。
- 新 `apply_approved_correction_with_receipt(...)`：with_receipt 内で参照→NULL ガード→history 挿入→templates UPDATE→（receipt_id & structured_updates なら）_apply_corrections_to_receipt を同一 `with conn` で実行。
- `apply_approved_correction(...)` は `structured_updates=None` で with_receipt を呼ぶ薄いラッパーに変更（docstring 更新）。

```python
def apply_approved_correction(
    db_path: str | Path, clinic_id: str, approved_coords: Dict[str, Any],
    changed_fields: list[str] | None = None, history_reason: str = "template_history_approval",
    receipt_id: str | None = None,
) -> bool:
    """テンプレート座標のみを原子的に反映（structured 更新無し）。with_receipt の薄いラッパー。"""
    return apply_approved_correction_with_receipt(
        db_path, clinic_id, approved_coords,
        changed_fields=changed_fields, history_reason=history_reason, receipt_id=receipt_id,
        structured_updates=None,
    )


def apply_approved_correction_with_receipt(
    db_path: str | Path, clinic_id: str, approved_coords: Dict[str, Any],
    changed_fields: list[str] | None = None, history_reason: str = "template_history_approval",
    receipt_id: str | None = None, structured_updates: Dict[str, Dict[str, Any]] | None = None,
) -> bool:
    """承認済み補正を①テンプレート座標（+履歴スナップショット）と②受信レシートの structured data へ単一トランザクションで反映する（Issue #75, PR #76 [高-3]）。

    同一 `with conn` 内で: ①最新テンプレ参照→coord_basis が topmost でない（date/NULL）なら中断（無変更）
    → 承認前 coords を template_history にスナップショット挿入 → templates を approved_coords と
    version+1 で UPDATE。receipt_id と structured_updates が指定されていれば、同じ接続で
    receipts.normalized_json の diff フィールド更新 + corrections 行挿入まで行う（部分反映を防ぐ）。
    元の template_history 行は変更・削除しない。ADR 001 に従い date/topmost 変換はしない。
    """
    conn = get_db_connection(db_path)
    try:
        with conn:
            row = conn.execute(
                "SELECT id, version, coords_corrections, coord_basis FROM templates "
                "WHERE clinic_id = ? ORDER BY version DESC LIMIT 1", (clinic_id,),
            ).fetchone()
            if row is None or row["coord_basis"] != "topmost":
                return False
            old_coords = json.loads(row["coords_corrections"]) if row["coords_corrections"] else {}
            changed = json.dumps(changed_fields if changed_fields is not None else list(approved_coords.keys()), ensure_ascii=False)
            import uuid
            conn.execute(
                "INSERT INTO template_history (id, template_id, clinic_id, version, coords_corrections, changed_fields, change_reason, receipt_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (str(uuid.uuid4()), row["id"], clinic_id, row["version"],
                 json.dumps(old_coords, ensure_ascii=False) if old_coords else None,
                 changed, history_reason, receipt_id),
            )
            conn.execute(
                "UPDATE templates SET coords_corrections = ?, version = ? WHERE id = ?",
                (json.dumps(approved_coords, ensure_ascii=False), row["version"] + 1, row["id"]),
            )
            if receipt_id and structured_updates:
                _apply_corrections_to_receipt(conn, receipt_id, structured_updates)
        return True
    finally:
        conn.close()
```

`_apply_corrections_to_receipt`（add_correction 相当・同一接続版）：
```python
def _apply_corrections_to_receipt(conn, receipt_id: str, structured_updates: Dict[str, Dict[str, Any]]) -> None:
    """承認済み補正を単一接続で receipts.normalized_json / corrections 行に反映する内部ヘルパ。"""
    import uuid
    norm_row = conn.execute("SELECT normalized_json FROM receipts WHERE id = ?", (receipt_id,)).fetchone()
    if not norm_row:
        raise ValueError(f"Receipt with ID {receipt_id} does not exist.")
    norm_data = json.loads(norm_row["normalized_json"]) if norm_row["normalized_json"] else {}
    for field, diff in structured_updates.items():
        before = diff.get("before")
        after = diff.get("after")
        if field not in norm_data or after is None:
            raise ValueError(f"Invalid structured update for field: {field}")
        old = norm_data.get(field)
        old_str = None if old is None else str(old)
        conn.execute(
            "INSERT INTO corrections (id, receipt_id, field_name, old_value, new_value) VALUES (?, ?, ?, ?, ?)",
            (str(uuid.uuid4()), receipt_id, field, old_str, str(after)),
        )
        norm_data[field] = after
    conn.execute(
        "UPDATE receipts SET normalized_json = ? WHERE id = ?",
        (json.dumps(norm_data, ensure_ascii=False), receipt_id),
    )
```

### Step4 通過確認
```bash
uv run pytest tests/test_db.py -q
```

### Step5 コミット（要確認）: `feat #75: approve の ①templates ②receipts を単一 Tx 化（PR #76 [高-3]）`

---

## T3 [高-3]: approve() を with_receipt 使用へ + ファイル失敗戻り値

### Step1 失敗テスト（tests/test_correction_proposal_service.py 追加）

```python
def test_approve_returns_false_when_structured_file_write_fails(temp_db, tmp_path, monkeypatch):
    """file 反映失敗時は False（DB は更新済み）。

    monkeypatch で _apply_structured_file を False 化し、approve の戻り値が False になることを確認。
    """
    import app.services.correction_proposal_service as svc_mod
    from app.db import get_db_connection, insert_receipt, upsert_clinic, upsert_template
    from app.services.correction_proposal_service import CorrectionProposalService

    upsert_clinic(temp_db, "c1", "X")
    upsert_template(temp_db, "t1", "c1", version=1, coords_corrections={"name": "OLD"}, coord_basis="topmost")
    insert_receipt(temp_db, "R1", "/x/R1.jpg", None, {"name": ""})
    sp = tmp_path / "R1-structured_data.json"; sp.write_text('{"name": ""}')
    history = {"version": 2, "coords_corrections": {"name": _box(100, 110)}}
    svc = CorrectionProposalService(
        df_check=lambda *a, **k: history, db_clinic_lookup=lambda db, n: "c1",
        db_load_basis=lambda db, c: "topmost",
    )
    proposal = svc.build_proposal([_entry("山田太郎", 100, 110)], {"name": "", "clinic": "X", "amount": 3800}, temp_db)
    proposal["receipt_id"] = "R1"; proposal["structured_data_path"] = str(sp)
    monkeypatch.setattr(svc_mod, "_apply_structured_file", lambda *a, **k: False)
    assert svc.approve(proposal, temp_db) is False
    with get_db_connection(temp_db) as conn:
        # DB は反映済み（templates 更新・receipt 反映）— 部分反映は「戻り値 False で判明」する
        assert conn.execute("SELECT version FROM templates WHERE id='t1'").fetchone()[0] == 2
```

### Step2 失敗確認（現行 approve は file 失敗でも True を返す→赤）
```bash
uv run pytest tests/test_correction_proposal_service.py::test_approve_returns_false_when_structured_file_write_fails -q
```

### Step3 実装（correction_proposal_service.py approve() 書き換え）
- ① with_receipt（structured_updates=corrections）で DB 反映（apply_approved_correction+add_correction ループを削除）。
- ② file 反映失敗時は False を返す（DB 反映済みはログで明示）。f-string 補間ありのまま。
```python
        from app.db import apply_approved_correction_with_receipt

        applied = apply_approved_correction_with_receipt(
            db_path, str(clinic_id), approved_coords,
            changed_fields=list(corrections.keys()),
            history_reason="template_history_approval",
            receipt_id=str(receipt_id),
            structured_updates=dict(corrections),
        )
        if not applied:
            return False
        if not _apply_structured_file(structured_path, corrections):
            self._log(f"[correction_proposal] approve: DB updated but structured file failed: {structured_path}")
            return False
        return True
```
- `_load_history` と `__init__` の `db_load_history` 引数・`HistoryLoader` 型を削除（build は _df_check を使うため）。テストが `db_load_history=` を渡していないことを確認（grep 済み：渡していない）。
- `compute_corrections` の `if not isinstance(coords, Mapping): return {}` に `LOG.debug(...)` を追加（[中-5]）。
- 補間なし f-string（"[correction_proposal] approve skipped: receipt_id / structured_data_path missing"）の f を除去（[低-6]）。

### Step4 通過確認
```bash
uv run pytest tests/test_correction_proposal_service.py tests/test_db.py -q
```

### Step5 コミット（要確認）: `fix #75: approve を単一 Tx 化+file失敗を戻り値区別、_load_history削除（PR #76 [高-2][高-3][中-4][中-5][低-6]）`

---

## T4: ドキュメント整合（任意）
- `.hermes/rules/template-history-reference.md` と `specs/template-history-correction-approval-spec.md` の「apply_approved_correction」記述を with_receipt ベースに整理（現状approve 経由なら機能同一のため diff が正になる）。
- 必要なら PR 本文修正（[低-7]）：テンプレ変数・box 記述・装飾。※PR 本文は後工程。

## T5: 検証まとめ
```bash
cd /home/nabu_dvl/workspace/OCR_app/medical_exp_deduction_calc
uv run pytest tests/test_db.py tests/test_correction_proposal_service.py tests/test_template_history_reference.py -q
uv run pytest -q     # 全回帰（PR 時 528 passed）
black .
```
期待: 全 green（528 + 追加分）。
