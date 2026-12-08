# Issue #75: 実装タスク一覧（template_history 補正計算・承認・DB反映）

## 優先順位・依存関係

```mermaid
graph LR
    T0[T0: tasks/issue_75 文書保存] --> T1[T1: db.apply_approved_correction + テスト]
    T1 --> T2[T2: 補正計算 compute_corrections + テスト]
    T3[T3: CorrectionProposalService.build_proposal + テスト]
    T4[T4: approve 統合（単一トランザクション）+ structured data 更新のテスト]
    T4 --> T5[T5: docs(.hermes/rules / spec)（任意）]
```

**実装順序（推奨）**: T0 → T1 → T2 → T3 → T4 → T5。
コミットは各 Task 末尾に `feat #75: <説明>`（T5 のみ `docs #75: ...`）。事前に `.hermes/rules/adr-001-consensus.md` で
ADR 001 合意を再確認し、**date anchor 前提の設計をしない**。

## 実装の進め方（ハンドオーバー向け）

- **TDD サイクル**: 各 Task は Step1（失敗テスト）→ Step2（失敗確認）→ Step3（最小実装）→
  Step4（通過確認）→ Step5（コミット）の順で実施する。実装前に必ず失敗を確認すること。
- **ブランチ**: `feature/75-history-reflect-flow-approval`（既存）。直接 `main` へ push しない。
- **コミットのまとめ方**: ユーザーは auto-commit を好まない。**各 Step5 のコミット前に**、
  どのファイルをどのメッセージでまとめるか「コミットのグループ」をユーザー/上位エージェントに
  確認してからコミットする。1 Task = 1 コミットを基本とする。
- **テスト実行環境**: `.python-version` が 3.11 で plain `python` は失敗する。必ず `uv run pytest ...` を使用する。
- **baseline の実測**: 計画内の期待 pass 数は概算。**T0 の前に** `uv run pytest -q` で実際の baseline を実測し、
  最終 = baseline + 追加テスト数を確認する（他 PR の merge で計画時の数値は古くなる）。
- **新規テストファイルの追跡**: `git status --short tests/test_correction_proposal_service.py` で `??` なら
  `git add <file>`、`ignored` なら `git add -f <file>`（`.gitignore` の `test_*.py` に注意）。既存ファイルへの追記を優先。

---

## T0: tasks/issue_75 文書を保存する

本内容（plan.md / tasks.md）を保存済み。確認のみ行う。

### Step 1–4
- `tasks/issue_75/plan.md`（実装計画）と `tasks/issue_75/tasks.md`（本書）が存在することを確認。
- **日本語文書のため U+FFFD 検証**:
  ```bash
  uv run python -c "print(open('tasks/issue_75/plan.md',encoding='utf-8').read().count(chr(0xFFFD)))"
  uv run python -c "print(open('tasks/issue_75/tasks.md',encoding='utf-8').read().count(chr(0xFFFD)))"
  ```
  期待出力: `0`（両方）。0 でない場合は read_file で該当箇所を確認し `patch` で修復。
- 続行前に `uv run pytest -q` でフル suite baseline を実測し記録する。

### Step 5
コミット（要確認）: `docs #75: tasks/issue_75 実装計画・実装タスク`

---

## T1: db.py に `apply_approved_correction`（原子的・topmost guard）を追加

**優先度: 高** — DB 反映の永続化境界そのもの。

### Step 1: 失敗テスト（`tests/test_db.py` に追記）

`tests/test_db.py` へ追加（既存の temp_db フィクスチャが `run_migrations` を使っており流用可。無ければ既存に倣って `tmp_path`+`run_migrations`）：

```python
def test_apply_approved_correction_updates_atomically(temp_db):
    """承認で templates 更新 + 新 history が原子的に入る。元の template_history 行は保持。"""
    import json

    from app.db import (
        apply_approved_correction,
        get_db_connection,
        insert_template_history,
        upsert_clinic,
        upsert_template,
    )

    upsert_clinic(temp_db, "c1", "X")
    upsert_template(temp_db, "t1", "c1", version=2, coords_corrections={"name": "OLD"}, coord_basis="topmost")
    insert_template_history(temp_db, "h1", "t1", "c1", 2, {"name": "OLD"}, '["name"]', "user_correction")

    applied = apply_approved_correction(
        temp_db, "c1", {"name": "NEW", "amount": "AMT"},
        changed_fields=["name", "amount"], receipt_id="r1",
    )
    assert applied is True

    with get_db_connection(temp_db) as conn:
        t = conn.execute("SELECT version, coords_corrections, coord_basis FROM templates WHERE id='t1'").fetchone()
        hist = conn.execute(
            "SELECT template_id, version, coords_corrections, change_reason, receipt_id FROM template_history ORDER BY rowid"
        ).fetchall()
        src = conn.execute("SELECT id, coords_corrections FROM template_history WHERE id='h1'").fetchone()

    assert t["version"] == 3
    assert t["coord_basis"] == "topmost"
    assert json.loads(t["coords_corrections"]) == {"name": "NEW", "amount": "AMT"}
    assert len(hist) == 2  # 元 h1 + 承認時スナップショット
    assert hist[1]["template_id"] == "t1"
    assert json.loads(hist[1]["coords_corrections"]) == {"name": "OLD"}   # 承認前 coords を記録
    assert hist[1]["change_reason"] == "template_history_approval"
    assert hist[1]["receipt_id"] == "r1"
    assert src["id"] == "h1"          # 元行は不変
    assert src["coords_corrections"] == '{"name": "OLD"}'


def test_apply_approved_correction_rejects_non_topmost(temp_db):
    """coord_basis が topmost でない（date/不明）場合は反映しない。"""
    from app.db import apply_approved_correction, get_db_connection, upsert_clinic, upsert_template

    upsert_clinic(temp_db, "c1", "X")
    upsert_template(temp_db, "t1", "c1", version=1, coords_corrections={"name": "A"}, coord_basis="date")

    assert apply_approved_correction(temp_db, "c1", {"name": "B"}, changed_fields=["name"]) is False

    with get_db_connection(temp_db) as conn:
        t = conn.execute("SELECT coords_corrections, version, coord_basis FROM templates WHERE id='t1'").fetchone()
        n_hist = conn.execute("SELECT COUNT(*) AS c FROM template_history").fetchone()["c"]
    assert t["coords_corrections"] == '{"name": "A"}'
    assert t["version"] == 1
    assert t["coord_basis"] == "date"
    assert n_hist == 0   # スナップショットも挿入されない


def test_apply_approved_correction_rejects_null_basis(temp_db):
    """coord_basis が NULL（基準不明）でも topmost 扱いせず反映しない（PR #76 レビュー [高-2]）。"""
    import sqlite3

    from app.db import apply_approved_correction, get_db_connection, upsert_clinic

    upsert_clinic(temp_db, "c1", "X")
    # coord_basis を NULL で挿入（NOT NULL DEFAULT をバイパスするため明示 UPDATE）
    with get_db_connection(temp_db) as conn:
        conn.execute(
            "INSERT INTO templates (id, clinic_id, version, coords_corrections, coord_basis) VALUES (?, ?, ?, ?, NULL)",
            ("t1", "c1", 1, '{"name": "A"}'),
        )

    assert apply_approved_correction(temp_db, "c1", {"name": "B"}, changed_fields=["name"]) is False

    with get_db_connection(temp_db) as conn:
        t = conn.execute("SELECT coords_corrections, version, coord_basis FROM templates WHERE id='t1'").fetchone()
        n_hist = conn.execute("SELECT COUNT(*) AS c FROM template_history").fetchone()["c"]
    assert t["coord_basis"] is None
    assert t["coords_corrections"] == '{"name": "A"}'
    assert n_hist == 0


def test_apply_approved_correction_no_template_noop(temp_db):
    """テンプレ未学習クリニックは no-op（False）で例外を投げず、行を作らない。"""
    from app.db import apply_approved_correction, get_db_connection, upsert_clinic

    upsert_clinic(temp_db, "c2", "Y")
    assert apply_approved_correction(temp_db, "c2", {"name": "B"}, changed_fields=["name"]) is False
    with get_db_connection(temp_db) as conn:
        assert conn.execute("SELECT COUNT(*) AS c FROM templates").fetchone()["c"] == 0
        assert conn.execute("SELECT COUNT(*) AS c FROM template_history").fetchone()["c"] == 0
```

### Step 2: 失敗確認
```bash
uv run pytest tests/test_db.py -q
```
（4 件が ImportError / AttributeError で red（NULL テスト含む）。既存 DB テストは影響を受けず pass 維持を確認）

### Step 3: 最小実装（`app/db.py` 末尾に追加）

```python
def apply_approved_correction(
    db_path: str | Path,
    clinic_id: str,
    approved_coords: Dict[str, Any],
    changed_fields: list[str] | None = None,
    history_reason: str = "template_history_approval",
    receipt_id: str | None = None,
) -> bool:
    """承認済み補正座標を clinic の最新テンプレートへ原子的に反映する（Issue #75）。

    単一トランザクションで、①最新テンプレ参照 → ②topmost でなければ中断（無変更）→
    ③承認前 coords を template_history にスナップショット挿入 → ④templates を
    approved_coords と version+1 で UPDATE する。承認元の template_history 行は
    変更・削除しない。ADR 001 に従い coord_basis が topmost と確認できない場合は
    反映しない（date 基準への変換は行わない）。

    Args:
        db_path: SQLite パス。
        clinic_id: 対象クリニック ID。
        approved_coords: 反映する coords_corrections dict（承認済み履歴座標）。
        changed_fields: history に記録する変更フィールド名。None なら approved_coords のキー。
        history_reason: 挿入する history スナップショットの理由（既定 'template_history_approval'）。
        receipt_id: この承認に関連する receipt ID（任意）。

    Returns:
        True で反映成功。テンプレ未学習または coord_basis が topmost でない場合は False。
    """
    conn = get_db_connection(db_path)
    try:
        with conn:
            cursor = conn.execute(
                """
                SELECT id, version, coords_corrections, coord_basis
                FROM templates
                WHERE clinic_id = ?
                ORDER BY version DESC
                LIMIT 1
                """,
                (clinic_id,),
            )
            row = cursor.fetchone()
            # NULL（基準不明）も topmost 扱いしない（PR #76 レビュー [高-2]）。schema の
            # NOT NULL DEFAULT 'topmost' は実データ保証とせず、行の値で厳密判定する。
            if row is None or row["coord_basis"] != "topmost":
                return False

            old_coords = json.loads(row["coords_corrections"]) if row["coords_corrections"] else {}
            changed = json.dumps(changed_fields if changed_fields is not None else list(approved_coords.keys()), ensure_ascii=False)

            import uuid

            history_id = str(uuid.uuid4())
            conn.execute(
                """
                INSERT INTO template_history
                    (id, template_id, clinic_id, version, coords_corrections, changed_fields, change_reason, receipt_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    history_id, row["id"], clinic_id, row["version"],
                    json.dumps(old_coords, ensure_ascii=False) if old_coords else None,
                    changed, history_reason, receipt_id,
                ),
            )
            conn.execute(
                "UPDATE templates SET coords_corrections = ?, version = ? WHERE id = ?",
                (json.dumps(approved_coords, ensure_ascii=False), row["version"] + 1, row["id"]),
            )
        return True
    finally:
        conn.close()
```

### Step 4: 通過確認
```bash
uv run pytest tests/test_db.py -q
```
（追加 3 件 green。既存分と合算した pass 数を実測で再集計する）

### Step 5
コミット（要確認）: `feat #75: db.apply_approved_correction で承認反映を原子的に実装`

---

## T2: 補正計算 `compute_corrections`（純関数）+ テスト

**優先度: 高** — 差分のある name/amount だけを返す。

### Step 1: 失敗テスト（`tests/test_correction_proposal_service.py` 新規）

```python
"""Issue #75: 補正計算・承認判定・DB反映のサービス層テスト。"""
from __future__ import annotations


def _box(y0: int, y1: int) -> list:
    return [[0, y0], [100, y0], [100, y1], [0, y1]]


def _entry(text: str, y0: int, y1: int) -> dict:
    return {"text": text, "confidence": 0.9, "box": _box(y0, y1)}


def test_compute_corrections_returns_diff_fields_only():
    from app.services.correction_proposal_service import CorrectionProposalService

    svc = CorrectionProposalService()
    ocr = [_entry("山田太郎", 100, 110), _entry("3,800円", 15, 25)]
    structured = {"name": "山田", "amount": 3800}
    history = {"version": 3, "coords_corrections": {"name": _box(100, 110), "amount": _box(15, 25)}}

    out = svc.compute_corrections(ocr, structured, history)
    assert set(out.keys()) == {"name", "amount"}
    assert out["name"] == {"before": "山田", "after": "山田太郎"}
    assert out["amount"] == {"before": 3800, "after": "3,800円"}


def test_compute_corrections_name_only():
    from app.services.correction_proposal_service import CorrectionProposalService

    svc = CorrectionProposalService()
    ocr = [_entry("山田太郎", 100, 110), _entry("3,800円", 15, 25)]
    structured = {"name": "", "amount": 3800}
    history = {"version": 3, "coords_corrections": {"name": _box(100, 110), "amount": _box(15, 25)}}

    out = svc.compute_corrections(ocr, structured, history)
    assert set(out.keys()) == {"name"}


def test_compute_corrections_no_diff_returns_empty():
    from app.services.correction_proposal_service import CorrectionProposalService

    svc = CorrectionProposalService()
    ocr = [_entry("山田", 100, 110), _entry("3,800円", 15, 25)]
    structured = {"name": "山田", "amount": 3800}
    history = {"version": 3, "coords_corrections": {"name": _box(100, 110), "amount": _box(15, 25)}}

    assert svc.compute_corrections(ocr, structured, history) == {}


def test_compute_corrections_ignores_field_without_coords_or_value():
    """履歴 coords に無いフィールドや抽出値 None は対象外。"""
    from app.services.correction_proposal_service import CorrectionProposalService

    svc = CorrectionProposalService()
    ocr = [_entry("山田", 100, 110)]
    structured = {"name": "山田", "amount": 3800}
    history = {"version": 3, "coords_corrections": {"name": None}}   # amount の box 無し

    assert svc.compute_corrections(ocr, structured, history) == {}
```

> **補足**: `corrections` の value（`before`/`after`）を structured の元型（str/int）で返すか、
> 抽出後テキスト（str）で返すかは fixture の期待値で固定する。上記は「after = OCR テキスト（str）」を想定。
> 実装時に赤テストの期待値と一致させて調整する（`amount` の after を数値化するなら `parse_amount(after)` を使う）。

### Step 2: 失敗確認
```bash
uv run pytest tests/test_correction_proposal_service.py -q
```
（ImportError/AttributeError で 4 件 red）

### Step 3: 最小実装（`app/services/correction_proposal_service.py` 新規）

```python
"""template_history 由来の補正提案サービス（Issue #75）。

CLI / Web が共有する: ①補正結果の計算（raw OCR + structured + history coords の差分）、
②承認判定（履歴/対象/topmost/差分の各ガード）、③承認反映（原子的 DB 更新）。
scope は DB 反映境界まで。CLI/Web UI の対話・HTTP は親 Issue #74 で実装する。

ADR 001 に従い座標基準は topmost/leftmost を正とし、date 基準（coord_basis が topmost と
確認できない場合）は補正提案を作らず反映もしない。date/topmost 変換は行わない。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

from app.coord_search import VALUE_READ_PROXIMITY, search_fields_by_proximity
from app.normalization import normalize_text, parse_amount

LOG = logging.getLogger("correction_proposal_service")

# 注入関数の型
DiffCheck = Callable[..., Optional[Mapping[str, Any]]]
HistoryLoader = Callable[[Any, str], Optional[Mapping[str, Any]]]
BasisLoader = Callable[[Any, str], Optional[str]]
ClinicLookup = Callable[[Any, str], Optional[str]]


class CorrectionProposalService:
    """補正計算・承認判定・DB 反映の共通サービス。"""

    def __init__(
        self,
        df_check: Optional[DiffCheck] = None,
        db_load_history: Optional[HistoryLoader] = None,
        db_load_basis: Optional[BasisLoader] = None,
        db_clinic_lookup: Optional[ClinicLookup] = None,
        log: Optional[Callable[[str], None]] = None,
    ) -> None:
        """参照先・判定関数を注入可能にし、単体テストで DB/OCR を起動せず検証できる。

        Args:
            df_check: #64 の異常判定 + 履歴参照を返す callable（既定は
                TemplateHistoryReferenceChecker.check。入力: ocr_entries, structured, db_path）。
            db_load_history: clinic_id から履歴を取得（テスト注入用）。
            db_load_basis: clinic_id から coord_basis を取得（テスト注入用）。
            db_clinic_lookup: clinic 名から ID を取得（テスト注入用）。
            log: ログ用コールバック。
        """
        if df_check is None:
            from app.services.template_history_reference import TemplateHistoryReferenceChecker

            df_check = TemplateHistoryReferenceChecker(log=log).check
        self._df_check = df_check
        self._db_load_history = db_load_history
        self._db_load_basis = db_load_basis
        self._db_clinic_lookup = db_clinic_lookup
        self._log = log or LOG.info

    # ── 1. 補正計算（純関数） ────
    def compute_corrections(
        self,
        ocr_entries: Sequence[Mapping[str, Any]],
        structured: Mapping[str, Any],
        history: Mapping[str, Any],
    ) -> dict[str, dict[str, Any]]:
        """履歴 coords で読んだ補正値を現 structured 値と比較し、差分のあるフィールドだけ返す。

        history['coords_corrections'] の name/amount box を OCR に適用して補正後値を求め、
        現値（name=normalize_text / amount=parse_amount）と異なるもののみ
        {"field": {"before": 現値, "after": 補正後値}} として返す。差分なしは空 dict。
        """
        coords = history.get("coords_corrections") or {}
        field_box_map = {f: coords.get(f) for f in ("name", "amount") if coords.get(f) is not None}
        if not field_box_map:
            return {}
        extracted = search_fields_by_proximity(ocr_entries, field_box_map, threshold=VALUE_READ_PROXIMITY)

        corrections: dict[str, dict[str, Any]] = {}
        current_name = str(structured.get("name") or "")
        if field_box_map.get("name") is not None and extracted.get("name"):
            after = str(extracted["name"])
            if normalize_text(after) != normalize_text(current_name):
                corrections["name"] = {"before": structured.get("name"), "after": after}

        current_amount = structured.get("amount") or ""
        if field_box_map.get("amount") is not None and extracted.get("amount"):
            after = str(extracted["amount"])
            try:
                after_num = parse_amount(after)
            except (TypeError, ValueError):
                after_num = None
            try:
                current_num = parse_amount(str(current_amount)) if current_amount else None
            except (TypeError, ValueError):
                current_num = None
            if after_num is not None and current_num != after_num:
                corrections["amount"] = {"before": structured.get("amount"), "after": after}
        return corrections
```

> **実装時の修正点**: 赤テストの期待値（`after` の型・`before` の値）に合わせる。コピペコードは草案であり、
> fixture 実態との整合は実装者が行う（例: `amount` 抽出が `parse_amount` で数値のみ返る場合は after を数値化、
> 文字列のまま返る場合は str のまま）。

### Step 4: 通過確認
```bash
uv run pytest tests/test_correction_proposal_service.py -q
```
（4 件 green）

### Step 5
コミット（要確認）: `feat #75: 補正差分 compute_corrections を追加`

---

## T3: `build_proposal`（承認判定 + topmost guard）+ テスト

### Step 1: 失敗テスト（既存ファイルに追記）

```python
def test_build_proposal_none_when_no_anomaly():
    """#64 判定が異常なしのとき提案は作らない。"""
    from app.services.correction_proposal_service import CorrectionProposalService

    svc = CorrectionProposalService(df_check=lambda *a, **k: {"name": False, "amount": False})
    assert svc.build_proposal([], {"name": "山田", "clinic": "X", "amount": 3800}, "/tmp/x.db") is None


def test_build_proposal_none_when_non_topmost_template():
    """coord_basis が date（or 不明）なら提案を作らない。"""
    from app.services.correction_proposal_service import CorrectionProposalService

    svc = CorrectionProposalService(
        df_check=lambda *a, **k: {"name": True, "amount": False},
        db_load_basis=lambda db, clinic: "date",
    )
    assert svc.build_proposal([], {"name": "", "clinic": "X", "amount": 3800}, "/tmp/x.db") is None


def test_build_proposal_returns_proposal_with_diffs():
    from app.services.correction_proposal_service import CorrectionProposalService

    history = {"version": 2, "coords_corrections": {"name": [[0, 100, 10, 110]]}}
    svc = CorrectionProposalService(
        df_check=lambda *a, **k: {"name": True, "amount": False},
        db_load_basis=lambda db, clinic: "topmost",
        db_load_history=lambda db, clinic: history,
    )
    entry = {"text": "山田太郎", "confidence": 0.9, "box": [[0, 100], [100, 100], [100, 110], [0, 110]]}
    out = svc.build_proposal([entry], {"name": "", "clinic": "X", "amount": 3800}, "/tmp/x.db")
    assert out is not None
    assert out["clinic"] == "X"
    assert set(out["corrections"].keys()) == {"name"}
    assert out["corrections"]["name"]["after"] == "山田太郎"
```

> **補足**: build_proposal の流れは「df_check → clinic 名→ID（read-only）→ basis 判定 → compute → proposal」。
> df_check に #64 のチェッカーを注入する設計ゆえ、テストでは `df_check` が「history を含む結果」を返す必要がある。
> #64 の `check()` は history dict を返すため、`lambda *a, **k: history` で良い。⇔ df_check が異常 bool を返す
> 設計の場合は T2/T3 のテスト期待値と実装を合わせて表記を統一する（本 plan では「df_check = #64 check 相当
> （history or None）」を採る）。

### Step 2: 失敗確認
```bash
uv run pytest tests/test_correction_proposal_service.py -q
```
（red: 3 件追加。T2 の 4 件は green のまま合算）

### Step 3: 最小実装（`CorrectionProposalService` に追記）

```python
    # ── 2. 承認判定 ────
    def _resolve_clinic_id(self, db_path: Any, clinic_name: str) -> Optional[str]:
        """clinic 名から ID を取得する（read-only。INSERT はしない）。"""
        if self._db_clinic_lookup:
            return self._db_clinic_lookup(db_path, clinic_name)
        from app.db import get_clinic_by_name

        row = get_clinic_by_name(db_path, clinic_name)
        return str(row["id"]) if row else None

    def _load_basis(self, db_path: Any, clinic_id: str) -> Optional[str]:
        """clinic の最新テンプレ coord_basis を返す。テンプレ未学習なら None。"""
        if self._db_load_basis:
            return self._db_load_basis(db_path, clinic_id)
        from app.db import get_latest_template_by_clinic

        tpl = get_latest_template_by_clinic(db_path, clinic_id)
        return (tpl or {}).get("coord_basis")

    def _load_history(self, db_path: Any, clinic_id: str) -> Optional[Mapping[str, Any]]:
        """clinic_id から最新履歴を返す（read-only）。"""
        if self._db_load_history:
            return self._db_load_history(db_path, clinic_id)
        from app.db import get_latest_template_history_by_clinic

        return get_latest_template_history_by_clinic(db_path, clinic_id)

    def build_proposal(
        self,
        ocr_entries: Sequence[Mapping[str, Any]],
        structured: Mapping[str, Any],
        db_path: Any,
    ) -> Optional[Mapping[str, Any]]:
        """#64 判定 → topmost ガード → 差分計算まで通し、補正候補を返す。

        異常なし・履歴なし・クリニック不一致・topmost でない・差分なしのいずれかで None。
        DB は書換えない。clinic 名→ID は read-only で解決し、クリニックを INSERT しない。
        """
        if db_path is None or not structured:
            return None
        history = self._df_check(ocr_entries, structured, db_path)
        if history is None:
            return None
        clinic_name = str(structured.get("clinic") or "").strip()
        if not clinic_name:
            return None
        clinic_id = self._resolve_clinic_id(db_path, clinic_name)
        if clinic_id is None:
            return None
        basis = self._load_basis(db_path, clinic_id)
        if basis != "topmost":
            return None
        corrections = self.compute_corrections(ocr_entries, structured, history)
        if not corrections:
            return None
        return {
            "clinic": clinic_name,
            "clinic_id": clinic_id,
            "history": dict(history),
            "corrections": corrections,
            "approved_coords": {
                k: v for k, v in (history.get("coords_corrections") or {}).items()
            },
        }
```

> **実装時の整合**: `_df_check` が「history or None」を返す前提（#64 の `check()` と同じ形）。テストの
> `df_check` mock も history/None を返すようにする。赤テストと合わせて調整。

### Step 4: 通過確認
```bash
uv run pytest tests/test_correction_proposal_service.py -q
```
（3 件追加が green、計 7 件）

### Step 5
コミット（要確認）: `feat #75: 補正提案 build_proposal（#64判定+topmostガード）`

---

## T4: `approve`（DB 反映統合 = 単一トランザクション + structured data 更新）+ テスト

### Step 1: 失敗テスト（追記）

```python
def test_approve_updates_templates_and_structured(temp_db, tmp_path):
    """承認（approve 呼び出し）で templates 更新・履歴スナップショット追加・受信レシートの
    structured data（receipts.normalized_json / ファイル）が diff フィールド補正後値へ更新される。

    approve 前に何も DB は変わらない。receipt 行数は増えない（二重登録しない）。
    """
    import json as _json

    from app.db import add_correction, get_db_connection, upsert_clinic, upsert_template
    from app.services.correction_proposal_service import CorrectionProposalService

    upsert_clinic(temp_db, "c1", "X")
    upsert_template(temp_db, "t1", "c1", version=1, coords_corrections={"name": "OLD"}, coord_basis="topmost")

    history = {"version": 2, "coords_corrections": {"name": [[0, 100, 10, 110]]}}
    svc = CorrectionProposalService(
        df_check=lambda *a, **k: history,
        db_load_basis=lambda db, clinic: "topmost",
        db_load_history=lambda db, clinic: history,
    )
    entry = {"text": "山田太郎", "box": [[0, 100], [100, 100], [100, 110], [0, 110]], "confidence": 0.9}
    proposal = svc.build_proposal([entry], {"name": "", "clinic": "X", "amount": 3800}, temp_db)
    assert proposal is not None
    proposal["receipt_id"] = "R1"          # 承認対象の受信レシートを明示
    proposal["structured_data_path"] = str(tmp_path / "R1-structured_data.json")  # 反映対象ファイル

    # 承認前: templates 不変・history 増えない・structured ファイル不在
    with get_db_connection(temp_db) as conn:
        assert conn.execute("SELECT coords_corrections FROM templates WHERE id='t1'").fetchone()[0] == '{"name": "OLD"}'
        pre = conn.execute("SELECT COUNT(*) AS c FROM template_history").fetchone()["c"]
        pre_receipts = conn.execute("SELECT COUNT(*) AS c FROM receipts").fetchone()["c"]
    assert not tmp_path.joinpath("R1-structured_data.json").exists()

    svc.approve(proposal, temp_db)

    with get_db_connection(temp_db) as conn:
        t = conn.execute("SELECT version, coords_corrections FROM templates WHERE id='t1'").fetchone()
        post = conn.execute("SELECT COUNT(*) AS c FROM template_history").fetchone()["c"]
        post_receipts = conn.execute("SELECT COUNT(*) AS c FROM receipts").fetchone()["c"]
    assert t["version"] == 2
    assert t["coords_corrections"] != '{"name": "OLD"}'
    assert post == pre + 1
    assert post_receipts == pre_receipts                 # receipt 行は増えない
    # 受信レシートの structured data は補正後値へ更新される
    assert tmp_path.joinpath("R1-structured_data.json").exists()
    # 元履歴行（h1 相当）はそのまま（count +1 は承認時スナップショットのみ）


def test_approve_noop_when_receipt_or_structured_invalid(temp_db):
    """receipt_id / structured_data_path の欠落は no-op（False）で例外なく何も変えない。"""
    from app.db import get_db_connection, upsert_clinic, upsert_template
    from app.services.correction_proposal_service import CorrectionProposalService

    upsert_clinic(temp_db, "c1", "X")
    upsert_template(temp_db, "t1", "c1", version=1, coords_corrections={"name": "OLD"}, coord_basis="topmost")
    history = {"version": 2, "coords_corrections": {"name": [[0, 100, 10, 110]]}}
    svc = CorrectionProposalService(
        df_check=lambda *a, **k: history,
        db_load_basis=lambda db, clinic: "topmost",
        db_load_history=lambda db, clinic: history,
    )
    entry = {"text": "山田太郎", "box": [[0, 100], [100, 100], [100, 110], [0, 110]], "confidence": 0.9}
    proposal = svc.build_proposal([entry], {"name": "", "clinic": "X", "amount": 3800}, temp_db)
    assert proposal is not None
    # receipt_id も structured_data_path も無い → approve は何も変えない
    ok = svc.approve(proposal, temp_db)
    assert ok is False
    with get_db_connection(temp_db) as conn:
        assert conn.execute("SELECT coords_corrections FROM templates WHERE id='t1'").fetchone()[0] == '{"name": "OLD"}'
        assert conn.execute("SELECT COUNT(*) AS c FROM template_history").fetchone()["c"] == 0


def test_reject_leaves_db_unchanged(temp_db):
    """拒否（approve を呼ばない）場合は DB 不変＝サービス層は黙って変更しない。"""
    from app.db import get_db_connection
    from app.services.correction_proposal_service import CorrectionProposalService

    svc = CorrectionProposalService()
    # build_proposal 自体が DB を書換えないことを確認（履歴無しで None、例外なし）
    assert svc.build_proposal([], {"name": "", "clinic": "X", "amount": 3800}, temp_db) is None
    with get_db_connection(temp_db) as conn:
        assert conn.execute("SELECT COUNT(*) AS c FROM templates").fetchone()["c"] == 0
        assert conn.execute("SELECT COUNT(*) AS c FROM template_history").fetchone()["c"] == 0
        assert conn.execute("SELECT COUNT(*) AS c FROM receipts").fetchone()["c"] == 0


def test_approve_does_not_rerun_process_input_json(tmp_path):
    """承認処理が process_input_json を再実行せず receipt を二重登録しない。"""
    import json as _json
    from unittest.mock import patch

    from app.services.correction_proposal_service import CorrectionProposalService

    svc = CorrectionProposalService(
        df_check=lambda *a, **k: {"version": 2, "coords_corrections": {"name": [[0, 100, 10, 110]]}},
        db_load_basis=lambda db, clinic: "topmost",
        db_load_history=lambda db, clinic: {"version": 2, "coords_corrections": {"name": [[0, 100, 10, 110]]}},
    )
    entry = {"text": "山田太郎", "box": [[0, 100], [100, 100], [100, 110], [0, 110]], "confidence": 0.9}
    proposal = svc.build_proposal([entry], {"name": "", "clinic": "X", "amount": 3800}, str(tmp_path / "db.sqlite3"))
    proposal["receipt_id"] = "R1"
    proposal["structured_data_path"] = str(tmp_path / "R1-structured_data.json")

    with patch("app.structural_parser.process_input_json") as m:
        svc.approve(proposal, str(tmp_path / "db.sqlite3"))
    m.assert_not_called()
```

> **補足**: patch 対象は `app.services.correction_proposal_service` からの呼び出し名を使う。
> approve 実装が `process_input_json` を呼ばなければ（トランザクション内 import も含め）
> このテストは空回りで pass する。receipt 二重登録の never-path を固定する意図。
> **structured data 更新は既存経路**（`db.add_correction` 相当で `receipts.normalized_json` +
> `corrections` 行、ファイルは `write_json_atomic`）を使う。`ReceiptUpdater.update_receipt` は
> テンプレート学習（coord feedback）まで回るため**ここでは使わない**（承認反映は学習ではなく適用）。

### Step 2: 失敗確認
```bash
uv run pytest tests/test_correction_proposal_service.py -q
```
（red: AttributeError `approve` 未実装。追加 4 件 + T1~T3 分）

### Step 3: 最小実装（`approve` 追記）

```python
    # ── 3. 承認反映 ────
    def approve(self, proposal: Mapping[str, Any], db_path: Any) -> bool:
        """承認済み proposal を DB へ原子的に反映する（トランザクション・topmost ガード付き）。

        反映対象は ①templates.coords_corrections（+ 履歴スナップショット）と
        ②承認した受信レシートの structured data（diff フィールドの補正後値）の両方。
        **①と②（receipts.normalized_json / corrections 行）は同一 SQLite トランザクションで
        適用し、部分反映を防ぐ**（PR #76 レビュー [高-3]）。②の DB 更新は既存経路
        （db.add_correction 相当）を同じ接続で実行する内部関数に集約する。structured_data.json
        ファイル反映は同一トランザクションに入らないため、**失敗時は呼び出し側へ返し、
        成功（DB commit 済み）だけ True を返す**（部分成功の区別を戻り値で明示）。
        receipt 二重登録（process_input_json 再実行）は行わない。proposal に clinic_id /
        approved_coords が無い場合は反映しない（False）。
        """
        if not proposal:
            return False
        clinic_id = proposal.get("clinic_id")
        approved_coords = proposal.get("approved_coords")
        corrections = proposal.get("corrections") or {}
        receipt_id = proposal.get("receipt_id")
        structured_path = proposal.get("structured_data_path")
        if not clinic_id or not approved_coords:
            self._log("[correction_proposal] approve skipped: clinic_id / approved_coords missing")
            return False

        # ① templates + ② receipts(normalized_json + corrections) を単一トランザクションで適用
        from app.db import apply_approved_correction_with_receipt

        applied = apply_approved_correction_with_receipt(
            db_path,
            str(clinic_id),
            approved_coords,
            changed_fields=list(corrections.keys()),
            history_reason="template_history_approval",
            receipt_id=receipt_id,
            structured_updates={
                field: diff for field, diff in corrections.items() if receipt_id
            },
        )
        if not applied:
            return False

        # ③ structured_data.json ファイル反映（DB 外・別ステップ）
        #    失敗時は False を返し、DB は既に commit 済みであることをログで明示（部分反映の可能性）。
        if structured_path:
            ok = _apply_structured_file(structured_path, corrections)
            if not ok:
                self._log(f"[correction_proposal] approve: DB updated but file {structured_path} failed")
                return False
        return True
```

> **実装時の整合（[高-3] 対応）**: approve は単一トランザクションの実装に変更する。db.py に
> `apply_approved_correction_with_receipt(...)` を追加し、`apply_approved_correction` のトランザクション
> 内（同じ `with conn`）で receipts.normalized_json の diff フィールド更新 + corrections 行挿入まで行う
> （既存 `db.add_correction` のロジックを同一接続で実行する内部ヘルパーへ抽出）。`apply_approved_correction`
> （templates のみ）は legacy として残すか、with_receipt 版へ置き換える。structured_data.json ファイルは
> DB 外のため同一トランザクションに含めず、失敗を戻り値で区別する。coords_corrections 反映は topmost
> guard（NULL も除外・高-2）を維持。processing 経路の既存 add_correction の呼ばれ方に合わせて内部構造を調整。
> ※ receipt_id 無しでも templates 更新のみは行う（受信レシートのない運用）。corrections が空の場合は
> structured 更新はスキップ。

### Step 4: 通過確認
```bash
uv run pytest tests/test_correction_proposal_service.py -q
```
（追加 4 件 green、計 11 件）

### Step 5
コミット（要確認）: `feat #75: approve 反映をトランザクション+structured data 更新+重複登録防止で実装`

---

## T5: ドキュメント（任意）

### Step 1–4
- `specs/template-history-correction-approval-spec.md` 新規：背景・フロー・入出力・topmost ガード表・承認時 structured data 更新（② separate ステップ）の決定・受け入れ条件マッピング。
- `.hermes/rules/template-history-reference.md` に「#75 補正反映（approve / apply_approved_correction_with_receipt）」節を追記し、AGENTS.md 関連ファイルのリンクを維持。
- write_file 後の U+FFFD 検証を実行（`count(chr(0xFFFD))` が 0）。

### Step 5
コミット（要確認）: `docs #75: 補正計算・承認・DB反映の spec / rule`

---

## 検証まとめ（回帰）

```bash
cd /home/nabu_dvl/workspace/OCR_app/medical_exp_deduction_calc
# 対象テスト
uv run pytest tests/test_correction_proposal_service.py tests/test_db.py -q
# フル回帰（baseline は実装着手時に実測した数値 + 追加テスト数と一致すること）
uv run pytest -q
# 整形
black .
```

期待: 全 green。full-suite の実際の開始 baseline を T0 前に `uv run pytest -q` で実測し、最終 = baseline + 追加テスト数 を確認する。

## リスク・トレードオフ・未確定事項

詳細は `plan.md` の同名節を参照。要点:

- 補正後値の正しさは UI 承認が担保（本 Issue は計算→反映のみ）。
- 受信レシート自身の値への適用は UI レイヤ（#74）の責務。
- `VALUE_READ_PROXIMITY=50`（READ 系）と `TEMPLATE_LEARN_PROXIMITY=20`（LEARN 系）を混同しない。
- coord_basis None / NULL（基準不明）: build も db も「不明＝反映しない」（安全側）。db 層は `row["coord_basis"] != "topmost"` で厳密判定（PR #76 レビュー [高-2]）。
- approve の部分反映防止: ①templates 更新と ②receipts 更新は同一トランザクション（`apply_approved_correction_with_receipt`）。ファイル反映は DB 外のため失敗を戻り値で区別（PR #76 レビュー [高-3]）。
- `_load_history`（中-4）は UI 層（#74）実装まで必要ない場合は削除。
- 型不正時の無言の空結果（中-5）は debug ログ追加で対処。
- plan 内コピペテストは草案。fixture 実態に合わせて赤→緑で修正する。
