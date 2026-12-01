# Issue #65 実装タスク詳細 (TDD)

## 依存グラフ

```mermaid
flowchart TD
  Task1[Task1: extract_clinic_candidates + 単体テスト]
  Task2[Task2: select_clinic_by_template/_box_center + 単体テスト]
  Task3[Task3: _apply_template_corrections に Step0 統合 + 統合テスト]
  Task1 --> Task3
  Task2 --> Task3
```

- ベースライン（計画時測定）: `uv run pytest tests/test_llm_wrapper.py tests/test_structural_parser.py -q` = **24 passed**
  - tests/test_llm_wrapper.py = 6 / tests/test_structural_parser.py = 18
- 最終期待: **32 passed**（+8）

コミットは**ユーザーの確認後**にグループ化して実施する（本セッションの規約）。コミット前は必ず `git diff` を確認する。テスト追加は既存の追跡済みファイルへ追加するため `git add -f` は不要な想定。

---

## Task 1: `app/llm_extractor.py` に `extract_clinic_candidates` を追加

#### 1. テスト追加（RED）

`tests/test_llm_wrapper.py` 末尾に追加:

```python
def test_extract_clinic_candidates_order_and_boxes():
    """OCR 順に name+box で候補を返す (Issue #65)。"""
    from app.llm_extractor import extract_clinic_candidates

    entries = [
        {"text": "しんかメンタルクリニック", "confidence": 0.95,
         "box": [[19, 169], [456, 172], [456, 206], [19, 203]]},
        {"text": "2026/09/02", "confidence": 0.90,
         "box": [[10, 235], [400, 238], [400, 269], [10, 265]]},
        {"text": "なの花薬局札幌二十四軒店", "confidence": 0.97,
         "box": [[11, 959], [474, 951], [474, 988], [11, 996]]},
    ]
    cands = extract_clinic_candidates(entries)
    assert [c["name"] for c in cands] == ["しんかメンタルクリニック", "なの花薬局札幌二十四軒店"]
    assert cands[0]["box"] == [[19, 169], [456, 172], [456, 206], [19, 203]]
    assert cands[1]["box"] == [[11, 959], [474, 951], [474, 988], [11, 996]]


def test_extract_clinic_candidates_skips_boxless_and_nonmatches():
    """box なし・非該当エントリは候補に含めない (Issue #65)。"""
    from app.llm_extractor import extract_clinic_candidates

    entries = [
        {"text": "しんかメンタルクリニック", "confidence": 0.95,
         "box": [[19, 169], [456, 172], [456, 206], [19, 203]]},
        {"text": "ただのテキスト", "confidence": 0.90,
         "box": [[60, 300], [200, 300], [200, 340], [60, 340]]},
        {"text": "なの花薬局札幌二十四軒店", "confidence": 0.97, "box": None},
        {"text": "処方せん", "confidence": 0.90,
         "box": [[20, 400], [200, 400], [200, 440], [20, 440]]},
    ]
    cands = extract_clinic_candidates(entries)
    assert [c["name"] for c in cands] == ["しんかメンタルクリニック"]
    assert cands[0]["box"] == [[19, 169], [456, 172], [456, 206], [19, 203]]
```

期待出力（実装前）:

```
uv run pytest tests/test_llm_wrapper.py -q
# 2 failed, 6 passed（extract_clinic_candidates 未定義の ImportError）
```

#### 2. 実装（GREEN）

`app/llm_extractor.py` の `extract_clinic_from_lines` を、キーワード正規表現の定数へ切り出しつつ再利用する形に変更し、`extract_clinic_candidates` を追加。

```python
_CLINIC_NAME_RE = re.compile(r"クリニック|医院|診療所|薬局|調剤|clinic")


def extract_clinic_from_lines(lines: List[str]) -> Optional[str]:
    for line in lines:
        if _CLINIC_NAME_RE.search(line):
            return line.strip()
    return None


def extract_clinic_candidates(
    ocr_entries: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """クリニック / 調剤薬局名の候補（OCR 順）を name+box で返す (Issue #65)。

    既存 extract_clinic_from_lines のキーワード判定をエントリ単位（box 付き）で
    行う。box はテンプレート coords_corrections との近接判定に使うため、box の無い
    エントリは候補から除外する。
    """
    out: List[Dict[str, Any]] = []
    for entry in ocr_entries or []:
        text = entry.get("text", "")
        box = entry.get("box")
        if not text or not box:
            continue
        if _CLINIC_NAME_RE.search(text):
            out.append({"name": str(text).strip(), "box": box})
    return out
```

期待出力（実装後）:

```
uv run pytest tests/test_llm_wrapper.py -q
# 8 passed
```

---

## Task 2: `app/structural_parser.py` に `select_clinic_by_template` / `_box_center` を追加

#### 1. テスト追加（RED）

`tests/test_structural_parser.py` 末尾に追加:

```python
class TestSelectClinicByTemplate:
    """Issue #65: coords_corrections テンプレートによる clinic 候補の選択。"""

    @staticmethod
    def _seed_pharmacy(temp_db: Path, clinic_box, *, coord_basis="topmost") -> str:
        from app.db import get_or_create_clinic, upsert_template

        clinic_id = get_or_create_clinic(temp_db, "なの花薬局札幌二十四軒店")
        upsert_template(
            temp_db,
            str(uuid.uuid4()),
            clinic_id,
            version=1,
            coords_corrections={"clinic": clinic_box},
        )
        if coord_basis != "topmost":
            from app.db import get_db_connection

            with get_db_connection(temp_db) as conn:
                conn.execute(
                    "UPDATE templates SET coord_basis = ? WHERE clinic_id = ?",
                    (coord_basis, clinic_id),
                )
        return clinic_id

    @staticmethod
    def _candidates():
        return [
            {"name": "しんかメンタルクリニック", "box": [[19, 169], [456, 172], [456, 206], [19, 203]]},
            {"name": "なの花薬局札幌二十四軒店", "box": [[11, 959], [474, 951], [474, 988], [11, 996]]},
        ]

    def test_prefers_matching_template_candidate(self, temp_db):
        from app.structural_parser import select_clinic_by_template

        self._seed_pharmacy(temp_db, [[20, 944], [527, 940], [527, 977], [20, 981]])
        sel = select_clinic_by_template(self._candidates(), temp_db)
        assert sel is not None
        assert sel["name"] == "なの花薬局札幌二十四軒店"

    def test_skips_candidate_with_far_template(self, temp_db):
        from app.structural_parser import select_clinic_by_template

        # テンプレート clinic box が候補から大きく離れている（レシート外）
        self._seed_pharmacy(temp_db, [[0, 9999], [10, 9999], [10, 10010], [0, 10010]])
        sel = select_clinic_by_template(self._candidates(), temp_db)
        assert sel is None

    def test_none_when_no_db_template(self, temp_db):
        from app.structural_parser import select_clinic_by_template

        assert select_clinic_by_template(self._candidates(), temp_db) is None

    def test_skips_date_basis_template(self, temp_db):
        from app.structural_parser import select_clinic_by_template

        self._seed_pharmacy(temp_db, [[20, 944], [527, 940], [527, 977], [20, 981]], coord_basis="date")
        sel = select_clinic_by_template(self._candidates(), temp_db)
        assert sel is None
```

期待出力（実装前）:

```
uv run pytest tests/test_structural_parser.py -q
# 4 failed, 18 passed（select_clinic_by_template 未定義の ImportError）
```

#### 2. 実装（GREEN）

`app/structural_parser.py`:

- import に `import math` を追加（冒頭の `import uuid` の前後）
- `from typing import Any, Dict, List, Optional, Protocol` に `Tuple` を追加
- import を追加: `from app.coord_search import (... find_clinic_by_text_similarity ...)` は既存。**追加不要**。`select_clinic_by_template` は `get_all_clinics`, `get_clinic_by_name`, `get_latest_template_by_clinic`（既存 import 済み）を使う
- モジュール末尾にヘルパーと選択関数を追加:

```python
def _box_center(box: List[List[int]]) -> Optional[Tuple[float, float]]:
    """4 点 box の中心（box[0] と box[2] の中点）。coord_search と同じ基準。"""
    if not box or len(box) < 2:
        return None
    try:
        return ((box[0][0] + box[2][0]) / 2.0, (box[0][1] + box[2][1]) / 2.0)
    except (IndexError, TypeError):
        return None


def select_clinic_by_template(
    candidates: List[Dict[str, Any]],
    db_path: Path,
    proximity_threshold: float = DEFAULT_PROXIMITY_THRESHOLD,
) -> Optional[Dict[str, Any]]:
    """OCR 順 clinic 候補のうち、DB テンプレート coords_corrections['clinic'] と
    近接（中心距離 <= threshold）する初めの候補を選ぶ (Issue #65, 案D/案A)。

    - テンプレートを持たない候補はスキップする（案A）。
    - date 基準テンプレートは topmost の raw と照合不可のためスキップする（#40 と同様）。
    - 全候補が不採用のときは None を返し、呼び出し側で最初の候補にフォールバックする。

    Args:
        candidates: extract_clinic_candidates の返り値（OCR 順の name+box）。
        db_path: DB パス。
        proximity_threshold: 近接判定の中心距離（px）。

    Returns:
        {'name', 'clinic', 'template'}。該当なしなら None。
    """
    if not candidates or db_path is None:
        return None
    clinics = get_all_clinics(db_path)
    for cand in candidates:
        name = cand["name"]
        clinic = get_clinic_by_name(db_path, name)
        if clinic is None:
            clinic = find_clinic_by_text_similarity(name, clinics)
        if clinic is None:
            continue  # DB データなし → スキップ（案A）
        template = get_latest_template_by_clinic(db_path, clinic["id"])
        if not template:
            continue
        if (template.get("coord_basis") or "topmost") != "topmost":
            continue  # date 基準は照合不可
        coords = template.get("coords_corrections") or {}
        clinic_box = coords.get("clinic")
        cand_box = cand.get("box")
        if clinic_box is None or cand_box is None:
            continue
        t_center = _box_center(clinic_box)
        c_center = _box_center(cand_box)
        if t_center is None or c_center is None:
            continue
        if math.dist(t_center, c_center) <= proximity_threshold:
            return {"name": name, "clinic": clinic, "template": template}
    return None
```

期待出力（実装後）:

```
uv run pytest tests/test_structural_parser.py -q
# 22 passed
```

---

## Task 3: `_apply_template_corrections` に Step0 統合 + 統合テスト

#### 1. テスト追加（RED）

`tests/test_structural_parser.py` の `TestSelectClinicByTemplate` クラス内（または同クラス末尾）に追加:

```python
    def test_clinic_receipt_picks_matching_template_candidate(self, temp_output_dir, temp_db):
        """Issue #65: 調剤薬局レシートで mock が医療機関名を返しても、テンプレート
        clinic 候補（薬局名）が採用される。レイアウトマッチ（Step3）では落ちるよう
        amount をレシート外座標にして区別する。"""
        from app.db import get_or_create_clinic

        cid = get_or_create_clinic(temp_db, "なの花薬局札幌二十四軒店")
        upsert_template(
            temp_db,
            str(uuid.uuid4()),
            cid,
            version=1,
            coords_corrections={
                "clinic": [[20, 944], [527, 940], [527, 977], [20, 981]],
                "amount": [[0, 9999], [10, 9999], [10, 10010], [0, 10010]],  # レイアウト rate を 0.5 に下げる
            },
        )
        ocr = [
            {"text": "相原 学", "confidence": 0.95, "box": [[18, 51], [244, 49], [252, 123], [74, 119]]},
            {"text": "しんかメンタルクリニック", "confidence": 0.95, "box": [[19, 169], [456, 172], [456, 206], [19, 203]]},
            {"text": "調剂日：2026/09/02", "confidence": 0.90, "box": [[10, 235], [400, 238], [400, 269], [10, 265]]},
            {"text": "￥1,450", "confidence": 0.90, "box": [[492, 677], [691, 682], [689, 717], [547, 710]]},
            {"text": "なの花薬局札幌二十四軒店", "confidence": 0.97, "box": [[11, 959], [474, 951], [474, 988], [11, 996]]},
        ]
        raw_path = temp_output_dir / "pharmacy-receipt.json"
        write_json_atomic(raw_path, ocr)
        result = process_input_json(raw_path, model="mock", output_dir=temp_output_dir, db_path=temp_db)
        assert result is not None
        assert result["clinic"] == "なの花薬局札幌二十四軒店"

    def test_clinic_candidate_selection_no_template_keeps_first(self, temp_output_dir, temp_db):
        """Issue #65: DB テンプレートが無ければ最初の候補（医療機関名）のまま（後方互換）。"""
        ocr = [
            {"text": "相原 学", "confidence": 0.95, "box": [[18, 51], [244, 49], [252, 123], [74, 119]]},
            {"text": "しんかメンタルクリニック", "confidence": 0.95, "box": [[19, 169], [456, 172], [456, 206], [19, 203]]},
            {"text": "調剂日：2026/09/02", "confidence": 0.90, "box": [[10, 235], [400, 238], [400, 269], [10, 265]]},
            {"text": "￥1,450", "confidence": 0.90, "box": [[492, 677], [691, 682], [689, 717], [547, 710]]},
            {"text": "なの花薬局札幌二十四軒店", "confidence": 0.97, "box": [[11, 959], [474, 951], [474, 988], [11, 996]]},
        ]
        raw_path = temp_output_dir / "pharmacy-no-template.json"
        write_json_atomic(raw_path, ocr)
        result = process_input_json(raw_path, model="mock", output_dir=temp_output_dir, db_path=temp_db)
        assert result is not None
        assert result["clinic"] == "しんかメンタルクリニック"
```

期待出力（実装前）:

```
uv run pytest tests/test_structural_parser.py -q
# 1 failed, 23 passed（Step0 未実装のため採用候補テストのみ失敗：clinic がしんか…になる）
```

補足: `test_clinic_receipt_picks_matching_template_candidate` が Step0 無しでも RED になるよう、
seed テンプレートに amount（レシート外座標）を持たせ、layout マッチ率を 1/2 = 0.5（< 0.6）に下げている。
Step0（clinic フィールドだけを見る）のみがこのケースを通す。

#### 2. 実装（GREEN）

`app/structural_parser.py`:

- import を追加: `from app.llm_extractor import get_llm_client, extract_clinic_candidates`
- `_apply_template_corrections` 冒頭（`clinic_name` 取得と `clinic = None` / `template = None` / `matched_clinic_name = None` の直後）に Step0 を挿入:

```python
            # Step 0 (Issue #65): clinic 候補を DB テンプレート coords_corrections で絞る。
            # 調剤薬局レシートは処方元クリニック名と薬局名の複数候補を持ち、mock 抽出は
            # 最初の候補（医療機関名）を返すことがある。テンプレートと近接する候補があれば
            # それを採用する（案D: テンプレート適用層 / 案A: テンプレート無し候補はスキップ）。
            if not template and self.db_path and clinic_name:
                candidates = extract_clinic_candidates(self.get_ocr_entries(ocr_json))
                selected = select_clinic_by_template(candidates, self.db_path)
                if selected:
                    clinic = selected["clinic"]
                    template = selected["template"]
                    matched_clinic_name = selected["name"]
```

- Step1 のガードを変更:

```python
            # Step 1: 完全一致（読み取り専用、作成しない）
            if clinic:  # → if not template and clinic:
```
を次のように変更:

```python
            # Step 1: 完全一致（読み取り専用、作成しない）
            if not template and clinic:
```

期待出力（実装後）:

```
uv run pytest tests/test_structural_parser.py -q
# 24 passed
```

- 最終確認: 対象 2 ファイル全体

```
uv run pytest tests/test_llm_wrapper.py tests/test_structural_parser.py -q
# 32 passed
```

---

## コミット（ユーザー確認後にグループ化）

提案コミット構成:

```
1. fix #65: clinic 名抽出を候補列挙 + coords_corrections テンプレート選択へ変更
   - app/llm_extractor.py, app/structural_parser.py
2. fix #65: clinic テンプレート選択と採用のテストを追加
   - tests/test_llm_wrapper.py, tests/test_structural_parser.py
```

計画文書（tasks/issue_65/plan.md, tasks.md）は実装コミットとは別ファイル（未追跡・計画成果物）として
扱い、コミットに含めるかはユーザー判断とする。
