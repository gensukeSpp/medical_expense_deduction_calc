# Issue #64: 実装タスク一覧

## 優先順位・依存関係

```mermaid
graph LR
    T1[Task1: 純粋判定関数+テスト] --> T2[Task2: db へ get_latest_template_history_by_clinic + テスト]
    T2 --> T3[Task3: TemplateHistoryReferenceChecker 参照・表示 + テスト]
    T3 --> T4[Task4: ReceiptProcessingService への統合 + e2e 確認]
    T4 --> T5[Task5: ドキュメント（.hermes/rules リンク）]
```

**実装順序（推奨）**: Task 1 → Task 2 → Task 3 → Task 4 → Task 5
コミットは各 Task 末尾に `feat #64: <説明>`（Task 5 のみ `docs #64: <説明>`）。

> **重要**: 本 Issue は「表示（ログ出力）のみ」。`templates.coords_corrections` や structured data の
> 値を書き換えてはならない。疑わしい挙動を実装しないこと。

---

## 実装の進め方（次回ハンドオーバー）

- **実行方式**: このタスクは独立セッション（subagent 等）でも作業可能。各 Task はファイルパス・
  コピペ可能なコード・確認コマンド・期待出力を完結させてあり、コードベースの事前知識なしで進められる。
- **TDD サイクル**: 各 Task は Step1（失敗テスト）→ Step2（失敗確認）→ Step3（最小実装）→
  Step4（通過確認）→ Step5（コミット）の順で実施する。実装前に必ず失敗を確認すること。
- **分岐点（`main` から feature ブランチ）**: この Issue 用のブランチを切る。
  AGENTS.md の規則に従い `feature/64-template-history-reference` 等。直接 `main` へ push しない。
- **コミットのまとめ方**: ユーザーは auto-commit を好まない。**各 Step5 のコミット前に**、
  どのファイルをどのメッセージでまとめるか「コミットのグループ」をユーザー/上位エージェントに
  確認してからコミットする。1 Task = 1 コミットを基本とする。
- **テスト実行環境**: `.python-version` が 3.11 で plain `python` は失敗する。必ず
  `uv run pytest ...` を使用する。
- **テスト実行の全体順**: Task1→3 は `tests/test_template_history_reference.py`、Task2 は
  `tests/test_db.py`。最後に「検証まとめ」の全コマンドを流して回帰確認する。
- **ドキュメント反映**: Task5 は `.hermes/rules/template-history-reference.md` 新規＋`AGENTS.md`
  の「関連ファイル」節にリンク追記（AGENTS.md は安定情報のみに留める流儀）。
- **次回 Issue への持ち越しを実装しない**: 複数 box の値同定拡張・テンプレ学習済み y オフセット基準
  （代替 2）・date anchor 削除・coords 置換（処理の流れ 4, 5）は本 Issue で**実装しない**。

> テスト実行はプロジェクト標準（`.python-version` が 3.11 で plain `python` は失敗する）:
> ```bash
> cd /home/nabu_dvl/workspace/OCR_app/medical_exp_deduction_calc
> uv run pytest tests/test_template_history_reference.py -q
> ```

---

## Task 1: 純粋判定関数（`evaluate_extraction` 等）とテスト

**優先度: 高** — 判定ロジック本体。

### Step 1: 失敗テストを書く

`tests/test_template_history_reference.py` を新規作成（`tests/conftest.py` の autouse フィクスチャが
リポジトリ `data/` への書込みを検出するため、テストは tmp / 実 DB 読み取りのみ）：

```python
"""Issue #64: template_history 参照判定の純関数・参照チェッカのテスト。"""
from __future__ import annotations

from app.services.template_history_reference import (
    doc_y_span,
    find_label_y,
    find_value_y,
    is_far,
    evaluate_extraction,
    DEFAULT_Y_RATIO,
)


def _box(y0: int, y1: int) -> list:
    """上辺 y0 / 下辺 y1 の 4 点 box を生成（x は固定）。"""
    return [[0, y0], [100, y0], [100, y1], [0, y1]]


def _entry(text: str, y0: int, y1: int) -> dict:
    return {"text": text, "confidence": 0.9, "box": _box(y0, y1)}


def _span() -> list:
    return [_entry("合計", 10, 20), _entry("様", 100, 110), _entry("3,800円", 15, 25)]


def test_doc_y_span():
    assert doc_y_span(_span()) == 100


def test_is_far_boundary():
    span = 100
    assert is_far(0, 24, span, 0.25) is False   # ちょうど 0.25*span（> でない）
    assert is_far(0, 26, span, 0.25) is True


def test_find_label_y_sama():
    entries = [_entry("山田太郎", 100, 110), _entry("様", 100, 110), _entry("合計", 10, 20)]
    assert find_label_y(entries, ("様", "氏名")) == 105


def test_find_value_y_matched():
    entries = [_entry("3,800", 15, 25), _entry("合計", 10, 20)]
    assert find_value_y(entries, "3,800円") == 20


def test_value_empty_is_anomaly():
    structured = {"name": "", "clinic": "X", "amount": None, "date": None}
    assert evaluate_extraction(_span(), structured) == {"name": True, "amount": True}


def test_value_missing_in_ocr_is_anomaly():
    structured = {"name": "山田", "clinic": "X", "amount": 3800, "date": None}
    entries = [_entry("様", 100, 110), _entry("合計", 10, 20)]
    assert evaluate_extraction(entries, structured)["name"] is True   # 値 box が見つからない


def test_value_far_from_label_is_anomaly():
    structured = {"name": "山田", "clinic": "X", "amount": 3800, "date": None}
    # 値(山田)は y=10..20、様は y=100..110 → 差 85 > 25
    entries = [_entry("山田", 10, 20), _entry("様", 100, 110), _entry("合計", 10, 20), _entry("3,800", 15, 25)]
    assert evaluate_extraction(entries, structured)["name"] is True


def test_near_label_not_anomaly():
    structured = {"name": "山田", "clinic": "X", "amount": 3800, "date": None}
    entries = [_entry("山田", 100, 110), _entry("様", 100, 110), _entry("合計", 10, 20), _entry("3,800", 15, 25)]
    res = evaluate_extraction(entries, structured)
    assert res == {"name": False, "amount": False}
```

### Step 2: 失敗を確認

```bash
uv run pytest tests/test_template_history_reference.py -q
```
期待出力: `ImportError`（モジュール未存在）。Task1 の新関数のみ。

### Step 3: 実装（最小）

`app/services/template_history_reference.py` を新規作成：

```python
"""template_history 参照判定（Issue #64）。

structured data の name / amount 抽出値が「壊れている」可能性を y 座標で判定し、
基準に適合した場合のみ template_history の最新 coords_corrections を表示（ログ）する。

本 Issue は表示のみ。値や templates.coords_corrections は書き換えない。
"""
from __future__ import annotations

import logging
from typing import Any, Callable, Mapping, Optional, Sequence, Tuple

LOG = logging.getLogger("template_history_reference")

# 相当数：y 差が doc y-span（OCR 全 box の max 下辺 - min 上辺）のこの比率を超えたら異常。
DEFAULT_Y_RATIO: float = 0.25

NAME_LABELS: Tuple[str, ...] = ("様", "氏名")
AMOUNT_LABELS: Tuple[str, ...] = ("合計",)


def _normalize(text: str) -> str:
    # app.normalization.normalize_text を再利用（DRY）
    from app.normalization import normalize_text
    return normalize_text(text)


def box_y_center(box: Optional[Sequence[Sequence[float]]]) -> Optional[float]:
    """4 点 box の y 中心。box 不正なら None。"""
    if not box or len(box) < 4:
        return None
    try:
        y0 = box[0][1]
        y2 = box[2][1]
        return (y0 + y2) / 2.0
    except (IndexError, TypeError):
        return None


def doc_y_span(ocr_entries: Sequence[dict]) -> float:
    """OCR 全 box の垂直 span（max 下辺 y - min 上辺 y）。0 if box 不足。"""
    tops: list[float] = []
    bottoms: list[float] = []
    for e in ocr_entries:
        box = e.get("box")
        if not box or len(box) < 4:
            continue
        try:
            tops.append(box[0][1])
            bottoms.append(box[2][1])
        except (IndexError, TypeError):
            continue
    if not tops:
        return 0.0
    return max(bottoms) - min(tops)


def is_far(y_a: float, y_b: float, span: float, ratio: float = DEFAULT_Y_RATIO) -> bool:
    """2 点の y 差が span の ratio 倍より大きいか（相当数かけ離れているか）。"""
    if span <= 0:
        return False
    return abs(y_a - y_b) > ratio * span


def find_label_y(ocr_entries: Sequence[dict], label_texts: Sequence[str]) -> Optional[float]:
    """OCR からいずれかのラベル文字列に一致する entry の y 中心を返す。最上段優先。"""
    norm_labels = {_normalize(t) for t in label_texts}
    best: Optional[float] = None
    for e in ocr_entries:
        t = _normalize(str(e.get("text", "")))
        if not t or t not in norm_labels:
            continue
        cy = box_y_center(e.get("box"))
        if cy is None:
            continue
        if best is None or cy < best:
            best = cy
    return best


def find_value_y(ocr_entries: Sequence[dict], value_text: str) -> Optional[float]:
    """抽出値の文字列と完全一致する entry の y 中心を返す。ない場合は None。"""
    if not value_text:
        return None
    nv = _normalize(str(value_text))
    if not nv:
        return None
    for e in ocr_entries:
        if _normalize(str(e.get("text", ""))) == nv:
            cy = box_y_center(e.get("box"))
            if cy is not None:
                return cy
    return None


def _field_anomaly(
    value, ocr_entries, labels, span, y_ratio, is_amount: bool
) -> bool:
    if is_amount:
        if value is None:
            return True
    else:
        if value is None or str(value).strip() == "":
            return True

    value_y = find_value_y(ocr_entries, str(value))
    if value_y is None:
        return True  # 値 box が同定できない＝値抽出が壊れている側に倒す
    label_y = find_label_y(ocr_entries, labels)
    if label_y is None:
        return False  # ラベル未検出は判定不能として異常扱いしない（保守）
    return is_far(value_y, label_y, span, y_ratio)


def evaluate_extraction(
    ocr_entries: Sequence[dict],
    structured: Mapping[str, Any],
    y_ratio: float = DEFAULT_Y_RATIO,
) -> dict:
    """name / amount の異常判定を返す。{"name": bool, "amount": bool}。

    True = template_history 参照の判定基準に適合（値が空/NULL、またはラベルと y 座標で
    相当数かけ離れている）。
    """
    span = doc_y_span(ocr_entries)
    name_anomaly = _field_anomaly(structured.get("name"), ocr_entries, NAME_LABELS, span, y_ratio, is_amount=False)
    amount_anomaly = _field_anomaly(structured.get("amount"), ocr_entries, AMOUNT_LABELS, span, y_ratio, is_amount=True)
    return {"name": name_anomaly, "amount": amount_anomaly}
```

### Step 4: 通過を確認

```bash
uv run pytest tests/test_template_history_reference.py -q
```
期待出力: 全テスト pass（Task1 の 8 関数）。

### Step 5: コミット

```bash
git add app/services/template_history_reference.py tests/test_template_history_reference.py
git commit -m "feat #64: template_history 参照判定の純関数（evaluate_extraction）"
```

> コミットはユーザー確認後に実施する（ユーザーの流儀: auto-commit しない）。

---

## Task 2: DB ヘルパ `get_latest_template_history_by_clinic` + テスト

### Step 1: 失敗テスト

`tests/test_db.py` に追加:

```python
def test_get_latest_template_history_by_clinic(tmp_path):
    from app.db import get_db_connection, get_latest_template_history_by_clinic, insert_template_history
    db_path = tmp_path / "t.db"
    conn = get_db_connection(db_path)
    c = conn.cursor()
    c.execute("INSERT INTO clinics (id, name) VALUES ('cl1','X'),('cl2','Y')")
    conn.commit(); conn.close()

    assert get_latest_template_history_by_clinic(db_path, "cl1") is None  # 履歴なし

    ids = ["h1", "h2", "h3"]
    for i, hid in enumerate(ids, start=1):
        insert_template_history(db_path, hid, "tmpl1", "cl1", i, {"name": [[0, f"{i}0", 10, 20], 0]}, None)
    r = get_latest_template_history_by_clinic(db_path, "cl1")
    assert r is not None and r["version"] == 3
    assert r["coords_corrections"] == {"name": [[0, "30", 10, 20], 0]}
```

（`insert_template_history` の `coords_corrections` は JSON 化されるため、辞書の値は
JSON 化できる構造にすること。テストでは例示を単純な dict に読み替えて可。）

### Step 2: 失敗を確認

```bash
uv run pytest tests/test_db.py -q
```
期待出力: 1 failed（`ImportError` / `AttributeError`: 関数未定義）。

### Step 3: 実装

`app/db.py` に追加（`get_latest_template_by_clinic` の近く）:

```python
def get_latest_template_history_by_clinic(
    db_path: str | Path, clinic_id: str
) -> Optional[Dict[str, Any]]:
    """Retrieve the latest (highest version) template_history row for a clinic.

    Args:
        db_path: Path to the SQLite database.
        clinic_id: The clinic ID.

    Returns:
        Optional[Dict[str, Any]]: row as a dict with coords_corrections decoded
        (keys: id, clinic_id, version, coords_corrections, changed_fields,
        change_reason, created_at), or None if no history exists.
    """
    conn = get_db_connection(db_path)
    try:
        cursor = conn.execute(
            """
            SELECT id, clinic_id, version, coords_corrections, changed_fields,
                   change_reason, created_at
            FROM template_history
            WHERE clinic_id = ?
            ORDER BY version DESC
            LIMIT 1
            """,
            (clinic_id,),
        )
        row = cursor.fetchone()
        if row is None:
            return None
        result = dict(row)
        if result["coords_corrections"]:
            result["coords_corrections"] = json.loads(result["coords_corrections"])
        return result
    finally:
        conn.close()
```

（`app/db.py` 冒頭に `import json` は既存。`Path` import 済みを確認すること。）

### Step 4: 通過を確認

```bash
uv run pytest tests/test_db.py -q
```
期待出力: 全 pass（既存 + 新 1）。

### Step 5: コミット

```bash
git commit -m "feat #64: template_history 最新版取得ヘルパ get_latest_template_history_by_clinic"
```

---

## Task 3: `TemplateHistoryReferenceChecker`（参照・表示）+ テスト

### Step 1: 失敗テスト

`tests/test_template_history_reference.py` に追加:

```python
class _FakeHistoryLoader:
    """clinic_id -> coords を返すフェイク（None は履歴なし）。"""
    def __init__(self, mapping):
        self.mapping = mapping
    def __call__(self, db_path, clinic_id):
        return self.mapping.get(clinic_id)


def _checker(loader, logs):
    from app.services.template_history_reference import TemplateHistoryReferenceChecker
    chk = TemplateHistoryReferenceChecker(history_loader=loader, clinic_lookup=lambda db, name: name, log=logs.append)
    return chk


def test_reference_no_anomaly_no_display():
    from app.services.template_history_reference import TemplateHistoryReferenceChecker
    entries = [_entry("山田", 100, 110), _entry("様", 100, 110), _entry("合計", 10, 20), _entry("3,800", 15, 25)]
    structured = {"name": "山田", "clinic": "X", "amount": 3800, "date": None}
    logs = []
    chk = TemplateHistoryReferenceChecker(history_loader=lambda db, c: None, clinic_lookup=lambda db, n: "cl1", log=logs.append)
    out = chk.check(entries, structured, "/tmp/x.db")
    assert out is None and logs == []


def test_reference_anomaly_no_history_no_display():
    entries = [_entry("山田", 10, 20), _entry("様", 100, 110), _entry("合計", 10, 20), _entry("3,800", 15, 25)]
    structured = {"name": "山田", "clinic": "X", "amount": 3800, "date": None}  # name は 様 から乖離
    logs = []
    chk = TemplateHistoryReferenceChecker(history_loader=lambda db, c: None, clinic_lookup=lambda db, n: "cl1", log=logs.append)
    out = chk.check(entries, structured, "/tmp/x.db")
    assert out is None and logs == []


def test_reference_anomaly_with_history_displays():
    entries = [_entry("山田", 10, 20), _entry("様", 100, 110), _entry("合計", 10, 20), _entry("3,800", 15, 25)]
    structured = {"name": "山田", "clinic": "X", "amount": 3800, "date": None}
    history = {"version": 3, "coords_corrections": {"name": [[0, 100, 10, 110]], "amount": [[0, 10, 10, 20]]}}
    logs = []
    chk = TemplateHistoryReferenceChecker(
        history_loader=lambda db, c: history, clinic_lookup=lambda db, n: "cl1", log=logs.append
    )
    out = chk.check(entries, structured, "/tmp/x.db")
    assert out == history
    assert any("template_history" in m and "cl1" in m for m in logs)
```

### Step 2: 失敗を確認

```bash
uv run pytest tests/test_template_history_reference.py -q
```
期待出力: 新 3 テストが `NameError`（クラス未定義）で failed。

### Step 3: 実装

`app/services/template_history_reference.py` に追加:

```python
HistoryLoader = Callable[[Any, str], Optional[Mapping[str, Any]]]
ClinicLookup = Callable[[Any, str], Optional[str]]


class TemplateHistoryReferenceChecker:
    """判定基準に適合したとき template_history の最新 coords を表示（ログ）する。"""

    def __init__(
        self,
        db_load_history: Optional[HistoryLoader] = None,
        db_clinic_name_to_id: Optional[ClinicLookup] = None,
        log: Optional[Callable[[str], None]] = None,
        y_ratio: float = DEFAULT_Y_RATIO,
    ):
        self._load_history = db_load_history or self._default_load_history
        self._clinic_lookup = db_clinic_name_to_id or self._default_clinic_lookup
        self._log = log or LOG.info
        self._y_ratio = y_ratio

    @staticmethod
    def _default_load_history(db_path, clinic_id):
        from app.db import get_latest_template_history_by_clinic
        return get_latest_template_history_by_clinic(db_path, clinic_id)

    @staticmethod
    def _default_clinic_lookup(db_path, clinic_name):
        from app.db import get_clinic_by_name
        row = get_clinic_by_name(db_path, clinic_name)
        return row["id"] if row else None

    @staticmethod
    def _entries(ocr_json) -> list:
        # リスト / {"words": [...]} 両対応（ExtractionService._get_ocr_entries を再利用）
        from app.structural_parser import ExtractionService
        return ExtractionService._get_ocr_entries(ocr_json)

    def check(self, ocr_json, structured, db_path) -> Optional[dict]:
        """判定 → 参照。異常なし/履歴なしは None（表示しない）。判定で異常ありは
        template_history 最新 coords を表示して返す。"""
        if db_path is None:
            return None
        entries = self._entries(ocr_json)
        anomalies = evaluate_extraction(entries, structured, self._y_ratio)
        if not any(anomalies.values()):
            return None

        clinic_name = (structured.get("clinic") or "").strip()
        if not clinic_name:
            return None
        clinic_id = self._clinic_lookup(db_path, clinic_name)
        if clinic_id is None:            # 処理の流れ 3-1: 一致 clinic_id なし
            return None
        history = self._load_history(db_path, clinic_id)
        if history is None:              # 処理の流れ 3-2: version>=1 の履歴なし
            return None

        # 表示のみ（値 / templates は変更しない）。判定されたことの事実確認として閲覧用に出す。
        self._log(
            f"[template_history] 参照判定: clinic={clinic_name} anomalies={anomalies} "
            f"→ version={history.get('version')} coords={history.get('coords_corrections')}"
        )
        return history
```

### Step 4: 通過を確認

```bash
uv run pytest tests/test_template_history_reference.py -q
```
期待出力: 全 pass（Task1 8 + Task3 3）。既存 `test_db.py` も `uv run pytest tests/test_db.py -q` で pass。

### Step 5: コミット

```bash
git commit -m "feat #64: TemplateHistoryReferenceChecker（判定→template_history 最新 coords 表示）"
```

---

## Task 4: `ReceiptProcessingService` への統合 + e2e 確認

### Step 1: 統合コード

`app/structural_parser.py::ReceiptProcessingService`：

- コンストラクタ末尾に任意引数 `reference_checker: Optional[Any] = None` を追加。
- `process()` の「3. Normalize」の直後（`structured = ...` の後、write の前）に呼ぶ:

```python
        # 3.5 template_history 参照判定（Issue #64）: 表示のみ。db_path なし/異常なし/履歴なしは何もしない
        try:
            checker = self.reference_checker
            if checker is None:
                from app.services.template_history_reference import TemplateHistoryReferenceChecker
                checker = TemplateHistoryReferenceChecker()
            checker.check(ocr_json, structured, self.repository.db_path)
        except Exception:
            logger.exception("template_history reference check failed for %s", input_path)
```

- `process_input_json()` の `ReceiptProcessingService(...)` 生成に `reference_checker=None`（既定）を渡す
  （既存 5 引数のまま動く。生成後 Lazy に既定が使われる）。

### Step 2: 検証（失敗→成功の TDD は統合では変更不能な差分なし）

ユニットは Task1/3 済みのため、統合は「実行して要動作（エラーなし）」と単体テスト網羅で
確認する。以下で回帰確認:

```bash
# Task1/Task3 の単体テスト
uv run pytest tests/test_template_history_reference.py tests/test_db.py -q
# 既存の構造化パイプライン回帰（この統合で壊れないこと）
uv run pytest tests/test_structural_parser.py tests/test_receipt_processor.py -q
```

期待出力: いずれも pass。`import` / コンストラクタ疎結合のため既存テストは不変。

### Step 3: e2e（実データ・DB なしで表示が出ないこと）

```bash
uv run pytest tests/test_e2e_structured_outputs.py -q
```
期待出力: pass（実 DB が `data/*.sqlite3` にあっても、`db_path` が None の経路はスキップ）。

### Step 4: コミット

```bash
git commit -m "feat #64: structured 生成時に template_history 参照判定を統合（表示のみ）"
```

---

## Task 5: ドキュメント

### Step 1: `.hermes/rules/` に新ルール追加

`.hermes/rules/template-history-reference.md` を新規作成（頻度の高い判定基準は AGENTS.md 直書きせず
rules へ分離）:

```markdown
# template_history 参照判定（Issue #64）

- 対象: structured data の `name` / `amount`。
- 判定: `evaluate_extraction()`（app/services/template_history_reference.py）。値が空/NULL、
  またはラベル（name=`様`/`氏名`、amount=`合計`）と y 中心が `DEFAULT_Y_RATIO(0.25) * doc y-span` 超乖離。
- 参照: 判定適合時のみ、同 clinic の `template_history` 最新 version の `coords_corrections` を
  ログ表示。clinic_id 不一致（3-1）or 履歴なし（3-2）は表示しない。
- 本 Issue は表示のみ。`templates.coords_corrections` への置換は次回 Issue。
- doc y-span = OCR 全 box の max 下辺 - min 上辺（解像度非依存の比率基準）。
```

### Step 2: AGENTS.md の「関連ファイル」節にリンク追記

`AGENTS.md` の rules 列挙に追加:
```markdown
  - template_history 参照判定・相当数: `.hermes/rules/template-history-reference.md`
```

### Step 3: 確認とコミット

```bash
git add .hermes/rules/template-history-reference.md AGENTS.md
git commit -m "docs #64: template_history 参照判定ルールを .hermes/rules に分離"
```

---

## 検証まとめ（全 Task 完了時の実行コマンド）

```bash
cd /home/nabu_dvl/workspace/OCR_app/medical_exp_deduction_calc
uv run pytest tests/test_template_history_reference.py tests/test_db.py -q
uv run pytest tests/test_structural_parser.py tests/test_receipt_processor.py tests/test_e2e_structured_outputs.py -q
```

期待: 全 pass。
