# Issue #66 / #67 実装タスク (tasks.md)

※ コミットについて: このリポジトリのユーザー設定により、各タスク完了時点ではコミットしない。
下記の「コミット（提案）」行は全タスク完了後にファイル→コミットのグループ分けをユーザーへ確認し、
承認後に実行するための提案メッセージである。作業ツリーのノイズ（`000-format.md` / `test_logic.py` /
`test_logic_2.py` / `requirements.txt` / `.vscode/mcp.json` 削除 / `.vscode/mcp.json.bak`）は
いずれのコミットにも含めない。

```mermaid
graph TD
    T1[Task1: coord_search 定数 + epsilon] --> T2[Task2: structural_parser 定数参照 + Step0 epsilon]
    T1 --> T3[Task3: date_anchor epsilon]
    T1 --> T4[Task4: ocr_coordinate_service 明示閾値 + 書き込み限定]
    T2 --> T5[Task5: docs + 全件テスト]
    T3 --> T5
    T4 --> T5
```

---

## Task 1: `app/coord_search.py` — 目的別命名定数と epsilon 許容

### 1-1. RED: 境界テストを追加して失敗を確認

`tests/test_coord_search.py` の末尾に追加（import ブロックは変更不要。テスト内で遅延 import する）:

```python
class TestProximityBoundaryEpsilon:
    """Issue #67: 距離が閾値ちょうど付近（threshold < d <= threshold + eps）で miss しない。"""

    @staticmethod
    def _box_at_center(cx: float, cy: float, w: float = 100.0, h: float = 40.0) -> list:
        return [
            [cx - w / 2, cy - h / 2],
            [cx + w / 2, cy - h / 2],
            [cx + w / 2, cy + h / 2],
            [cx - w / 2, cy + h / 2],
        ]

    def test_just_over_threshold_matches_with_epsilon(self):
        # 中心距離 = 20.0000005（20.0 < d <= 20.0 + 1e-6）→ 一致する
        target = self._box_at_center(0.0, 0.0)
        entry = {"text": "境界", "confidence": 0.9, "box": self._box_at_center(0.0, 20.0000005)}
        result = search_by_proximity([entry], target, threshold=20.0)
        assert result is not None
        assert result["text"] == "境界"
```

実行: `uv run pytest tests/test_coord_search.py -q`
期待出力: `46 passed, 1 failed in ~2s`（追加した 1 件のみ失敗。`20.0000005 <= 20.0` が False のため）

### 1-2. GREEN: 定数追加 + デフォルト参照化 + epsilon

`app/coord_search.py` の `from app.normalization import normalize_text` 直後に追加:

```python
# ── proximity 閾値（px）— Issue #66 ──────────────────────────────
# 値読み取り経路（前方補正 / layout マッチ / date anchor / clinic 候補選択）:
VALUE_READ_PROXIMITY: float = 50.0
# テンプレート学習経路（Web feedback の coords_corrections 書き込み）:
TEMPLATE_LEARN_PROXIMITY: float = 20.0
# 浮動小数点境界の許容（距離が閾値ちょうど付近で miss しないように）— Issue #67
PROXIMITY_EPSILON: float = 1e-6
```

デフォルト引数を定数参照に変更（値は従来どおり 20.0 / 50.0 で挙動不変）:

```python
def search_by_proximity(
    ocr_entries: List[Dict[str, Any]],
    target_box: List[List[int]],
    threshold: float = TEMPLATE_LEARN_PROXIMITY,
) -> Optional[Dict[str, Any]]:
```
```python
def search_by_proximity_multi(
    ocr_entries: List[Dict[str, Any]],
    field_box_map: Dict[str, List[List[int]]],
    threshold: float = TEMPLATE_LEARN_PROXIMITY,
) -> Dict[str, Optional[Dict[str, Any]]]:
```
```python
def search_fields_by_proximity(
    ocr_entries: List[Dict[str, Any]],
    field_box_map: Dict[str, Any],
    threshold: float = TEMPLATE_LEARN_PROXIMITY,
) -> Dict[str, Optional[str]]:
```
```python
def match_template_by_layout(
    ocr_entries: list[dict[str, Any]],
    templates: list[dict[str, Any]],
    proximity_threshold: float = VALUE_READ_PROXIMITY,
    match_ratio: float = 0.6,
) -> Optional[dict[str, Any]]:
```
（`match_template_by_layout` の docstring「Default 50.0 (DEFAULT_PROXIMITY_THRESHOLD)」→
「Default ``VALUE_READ_PROXIMITY`` (50.0)」に更新）

`search_by_proximity` の採用判定（coord_search.py:161）:

```python
    if best_entry is not None and best_distance <= threshold + PROXIMITY_EPSILON:
        return best_entry
```

### 1-3. 定数テスト + 超過 reject テストを追加して全体確認

`TestProximityBoundaryEpsilon` クラス内に追加:

```python
    def test_beyond_epsilon_rejects(self):
        # 中心距離 = 20.000002（> 20.0 + 1e-6）→ 不一致のまま
        target = self._box_at_center(0.0, 0.0)
        entry = {"text": "遠い", "confidence": 0.9, "box": self._box_at_center(0.0, 20.000002)}
        result = search_by_proximity([entry], target, threshold=20.0)
        assert result is None

    def test_named_threshold_constants(self):
        from app.coord_search import (
            VALUE_READ_PROXIMITY,
            TEMPLATE_LEARN_PROXIMITY,
            PROXIMITY_EPSILON,
        )

        assert VALUE_READ_PROXIMITY == 50.0
        assert TEMPLATE_LEARN_PROXIMITY == 20.0
        assert PROXIMITY_EPSILON == 1e-6
```

実行: `uv run pytest tests/test_coord_search.py -q`
期待出力: `48 passed in ~2s`

コミット（提案）: `feat #66,#67: coord_search に目的別 proximity 定数と epsilon 許容を追加`

---

## Task 2: `app/structural_parser.py` — 定数参照化と Step0 epsilon

### 2-1. RED: Step0 境界テストを追加して失敗を確認

`tests/test_structural_parser.py` の `TestSelectClinicByTemplate` クラス内（
`test_skips_date_basis_template` の後）に追加:

```python
    def test_boundary_distance_within_epsilon_adopts_candidate(self, temp_db):
        """Issue #67: 中心距離が 50px をわずかに超える候補も epsilon で採用される。"""
        from app.structural_parser import select_clinic_by_template

        # テンプレート clinic box 中心 (242.5, 923.4999995) と候補 box 中心 (242.5, 973.5)
        # の距離 = 50.0000005（50.0 < d <= 50.0 + 1e-6）
        self._seed_pharmacy(temp_db, [[-8, 908.0], [493, 908.0], [493, 938.999999], [-8, 938.999999]])
        sel = select_clinic_by_template(self._candidates(), temp_db)
        assert sel is not None
        assert sel["name"] == "なの花薬局札幌二十四軒店"
```

実行: `uv run pytest tests/test_structural_parser.py::TestSelectClinicByTemplate::test_boundary_distance_within_epsilon_adopts_candidate -q`
期待出力: `1 failed in ~1s`（`math.dist(...) <= 50.0` が False のため None を返し失敗）

### 2-2. GREEN: 実装

`app/structural_parser.py` の import（coord_search から）に定数を追加:

```python
from app.coord_search import (
    search_fields_by_proximity,
    find_clinic_by_text_similarity,
    match_template_by_layout,
    VALUE_READ_PROXIMITY,
    PROXIMITY_EPSILON,
)
```

定数定義（structural_parser.py:44）を置き換え（値 50.0 は不変）:

```python
# Default pixel proximity threshold for coordinate-based template matching.
DEFAULT_PROXIMITY_THRESHOLD: float = VALUE_READ_PROXIMITY
```

Step0 の採用判定（structural_parser.py:422）:

```python
        if math.dist(t_center, c_center) <= proximity_threshold + PROXIMITY_EPSILON:
            return {"name": name, "clinic": clinic, "template": template}
```

### 2-3. 全体確認

実行: `uv run pytest tests/test_structural_parser.py -q`
期待出力: `26 passed in ~6s`（`test_proximity_threshold_default` == 50.0 も維持）

コミット（提案）: `feat #66,#67: structural_parser の閾値を VALUE_READ_PROXIMITY 参照にし Step0 に epsilon 適用`

---

## Task 3: `app/date_anchor.py` — 境界判定に epsilon

### 3-1. RED: topmost 分岐の境界テストを追加して失敗を確認

`tests/test_date_anchor.py` の `TestResolveDateAnchor` クラス内（
`test_duplicate_ambiguous_returns_none` の後）に追加:

```python
    def test_duplicate_unique_by_proximity_boundary_epsilon(self):
        # Issue #67: 2 候補のうち 1 つが中心距離 50.0000005（50px をわずかに超える）→ epsilon で採用
        box_a = [[0, 0], [20, 0], [20, 10], [0, 10]]  # 中心 (10, 5) → 距離 ~81.4 > 50 で圏外
        box_b = [[50, 110.0000005], [80, 110.0000005], [80, 120.0000005], [50, 120.0000005]]  # 中心 (65, 115.0000005)
        template = [[50, 60], [80, 60], [80, 70], [50, 70]]  # 中心 (65, 65) → box_b との距離 50.0000005
        entries = [
            {"text": "2026/01/15", "box": box_a},
            {"text": "2026/01/15", "box": box_b},
        ]
        result = resolve_date_anchor(entries, "2026-01-15", template_date_box=template)
        assert result == box_b
```

実行: `uv run pytest tests/test_date_anchor.py::TestResolveDateAnchor::test_duplicate_unique_by_proximity_boundary_epsilon -q`
期待出力: `1 failed in ~1s`（`within` が空になり None を返すため）

### 3-2. GREEN: 実装

`app/date_anchor.py` の topmost 分岐（date_anchor.py:131 のローカル import に定数を追加）:

```python
    from app.coord_search import _calculate_box_center, PROXIMITY_EPSILON
```

date_anchor.py:155:

```python
        within = [box for distance, box in scored if distance <= proximity_threshold + PROXIMITY_EPSILON]
```

date 分岐（date_anchor.py:199 のローカル import に定数を追加）:

```python
    from app.coord_search import _calculate_box_center, PROXIMITY_EPSILON
```

date_anchor.py:235（out-of-threshold カウントも同じ境界クラスのため一貫させる）:

```python
            if nearest > proximity_threshold + PROXIMITY_EPSILON:
                outside += 1
```

### 3-3. 全体確認

実行: `uv run pytest tests/test_date_anchor.py tests/test_date_anchor_branches.py tests/test_date_anchor_coverage.py -q`
期待出力: `70 passed in ~5s`
（算出: test_date_anchor.py 33 + 1（新規）= 34、branches 4、coverage 32 → 合計 70）

コミット（提案）: `feat #67: date_anchor の境界判定に epsilon 許容を適用`

---

## Task 4: `app/services/ocr_coordinate_service.py` — 明示閾値と書き込みスコープ限定

### 4-1. RED: 未修正フィールドの coords が書き換わらないテストを追加して失敗を確認

`tests/test_coordinate_service.py` の末尾に追加:

```python
class TestProcessFeedbackWriteScope:
    """Issue #66: Web feedback の proximity 書き込みは修正対象フィールドのみ。"""

    def test_uncorrected_field_coords_not_overwritten(self, temp_db: Path, tmp_path: Path):
        from app.db import upsert_template, get_latest_template_by_clinic

        clinic_id = str(uuid.uuid4())
        receipt_id = str(uuid.uuid4())
        upsert_clinic(temp_db, clinic_id, "テストクリニック4")

        # テンプレート: clinic box は「別レイアウトから学習済み」の位置（中心 (100, 120)）
        template_clinic_box = [[60, 100], [140, 100], [140, 140], [60, 140]]
        upsert_template(
            temp_db,
            str(uuid.uuid4()),
            clinic_id,
            version=1,
            coords_corrections={"clinic": template_clinic_box},
        )

        # OCR: clinic 行（中心 (100, 100)）の 19px 下に別行「診療」（中心 (100, 121)）が存在
        # → proximity(20px) は clinic に対して別行 box を拾ってしまう
        ocr_entries = [
            {"text": "あおばクリニック", "confidence": 0.92, "box": [[50, 80], [150, 80], [150, 120], [50, 120]]},
            {"text": "診療", "confidence": 0.90, "box": [[50, 101], [150, 101], [150, 141], [50, 141]]},
            {"text": "3,800", "confidence": 0.88, "box": [[400, 300], [480, 300], [480, 340], [400, 340]]},
        ]
        insert_receipt(
            temp_db,
            receipt_id=receipt_id,
            source_path=str(tmp_path / "receipt4.json"),
            ocr_json=ocr_entries,
            normalized_json={"name": "", "clinic": "テストクリニック4", "amount": 0},
            clinic_id=clinic_id,
        )

        service = OCRCoordinateService(db_path=temp_db, output_dir=tmp_path)
        result = service.process_feedback(
            file_stem="receipt4",
            file_path=tmp_path / "receipt4-structured_data.json",
            old_data={"name": "", "clinic": "テストクリニック4", "amount": 0},
            updates={"amount": "3,800"},  # amount のみ修正
            receipt_id=receipt_id,
            clinic_id=clinic_id,
        )

        assert result is not None
        assert result["updated_fields"] == ["amount"]

        # 未修正フィールド (clinic) の coords は書き換わらない（別行 box で汚染されない）
        template = get_latest_template_by_clinic(temp_db, clinic_id)
        assert template["coords_corrections"]["clinic"] == template_clinic_box
```

実行: `uv run pytest tests/test_coordinate_service.py -q`
期待出力: `5 run, 1 failed in ~2s`（旧実装は proximity が clinic に「診療」box を書き込むため最後の assert が失敗）

### 4-2. GREEN: 実装

`app/services/ocr_coordinate_service.py` の import（ocr_coordinate_service.py:9）:

```python
from app.coord_search import search_by_proximity_multi, TEMPLATE_LEARN_PROXIMITY
```

`_resolve_coord_results` の proximity ブロック（ocr_coordinate_service.py:140-151）を置き換え:

```python
        template = self.repository.get_latest_template_by_clinic(clinic_id)
        if template and template.get("coords_corrections"):
            proximity_results = search_by_proximity_multi(
                ocr_entries,
                template["coords_corrections"],
                threshold=TEMPLATE_LEARN_PROXIMITY,
            )
            for field_name, match in proximity_results.items():
                # Issue #66: テンプレート学習はユーザー修正対象フィールド (field_queries) に限定する。
                # 未修正フィールドの coords を自動書き込みすると、別行 box を拾って
                # テンプレートを汚染し、CLI 前方補正の誤上書きに波及する。
                if field_name not in field_queries:
                    continue
                # 修正対象フィールドに対してすでに検索戦略で新しい座標が見つかっている場合はスキップする
                if coord_results.get(field_name) is not None:
                    continue
                if match and match.get("box"):
                    coord_results[field_name] = match["box"]
                else:
                    coord_results[field_name] = None
```

### 4-3. 全体確認

実行: `uv run pytest tests/test_coordinate_service.py -q`
期待出力: `5 passed in ~2s`

コミット（提案）: `fix #66: Web feedback の proximity 書き込みを修正対象フィールドに限定`

---

## Task 5: ドキュメント更新 + 全件テスト

### 5-1. spec 新規作成

`specs/proximity-threshold-spec.md` を作成（機能起点命名、frontmatter に created/updated）:

```markdown
---
title: proximity-threshold-spec
created: 2026-12-03
updated: 2026-12-03
---

# proximity 閾値の目的別定数・epsilon 許容・Web 書き込みスコープ仕様 (Issue #66/#67)

## 背景

proximity 検索の閾値が処理経路で異なり（CLI 読み取り 50px / Web 学習 20px）、
黙示デフォルト依存と float 厳密比較による境界 miss があった。

## 閾値の定義（app/coord_search.py）

| 定数 | 値 | 用途 |
|------|-----|------|
| `VALUE_READ_PROXIMITY` | 50.0 | 値読み取り: CLI 前方補正 / layout マッチ / date anchor / clinic 候補選択 (Step0) |
| `TEMPLATE_LEARN_PROXIMITY` | 20.0 | テンプレート学習: Web feedback の coords_corrections 書き込み |
| `PROXIMITY_EPSILON` | 1e-6 | 浮動小数点境界の許容。判定は `distance <= threshold + PROXIMITY_EPSILON` |

- 各呼び出し経路は関数デフォルトに依存せず、目的別定数を明示して渡す。
- `structural_parser.DEFAULT_PROXIMITY_THRESHOLD` は `VALUE_READ_PROXIMITY` の参照（値 50.0 不変）。

## Web feedback の書き込みスコープ

- `_resolve_coord_results` の proximity はユーザー修正対象フィールド (`field_queries`) に限定して
  `coord_results` へ書き込む。未修正フィールドの coords は書き換えない（別行 box による
  テンプレート汚染と CLI 前方補正への波及を防止）。
- テキスト検索戦略が先に解決済みのフィールドは proximity で上書きしない（従来どおり）。

## epsilon 適用箇所

- `search_by_proximity` の採用判定（coord_search.py）
- `select_clinic_by_template` の候補採用判定（structural_parser.py, Issue #65 Step0）
- `resolve_date_anchor` topmost 分岐の within 判定・date 分岐の out-of-threshold カウント（date_anchor.py）

## 受け入れ条件との対応

- [x] 関数デフォルトに依存せず各経路が意図した閾値を明示
- [x] Web feedback で未修正フィールドの coords が書き換わらない
- [x] `test_proximity_threshold_default`（== 50.0）と `test_process_feedback_multi_line_reject` を維持
```

### 5-2. rules 更新

`.hermes/rules/coordinate-normalization.md` の「使用する閾値」表（40-46 行）を更新:

```markdown
| 項目 | 値 | 出典 |
|------|-----|------|
| proximity（値読み取り: 前方補正 / layout / date anchor / clinic 候補選択） | 50.0 px | `VALUE_READ_PROXIMITY`（`DEFAULT_PROXIMITY_THRESHOLD` はその参照） |
| proximity（テンプレート学習: Web feedback 書き込み） | 20.0 px | `TEMPLATE_LEARN_PROXIMITY`（黙示デフォルトに依存しない） |
| 距離判定の境界許容 | 1e-6 px | `PROXIMITY_EPSILON`（`distance <= threshold + eps`。Web 書き込みは修正対象フィールドのみ #66/#67） |
| テキスト照合 | `parse_date()` ISO 一致 | 表記ゆれ（`/`・`年`・`−`・和暦）を同一比較 |
| 低 Confidence ゲート | 0.8（既存） | anchor は低Confidence判定後 |
```

### 5-3. AGENTS.md 更新

AGENTS.md の「関連ファイル」リストに 1 行追加:

```markdown
  - proximity 閾値の目的別定数・epsilon・Web 書き込みスコープ: `specs/proximity-threshold-spec.md`
```

### 5-4. 全件テスト

実行: `uv run pytest -q`
期待出力: 新規テスト 5 件（Task1: +2 / Task2: +1 / Task3: +1 / Task4: +1）が
全タスク完了後の全件数に加算される。実行時点の baseline に +5 した数（例: baseline 394 → **399 passed, 0 failed**）。
（※ baseline は実行時に変動しうるため、全件テスト実行前の実測 baseline と最終実測数をタスク完了報告に記載する）

### 5-5. 整形

実行: `uv run black .`
期待出力: 変更ファイルが整形される（black は line-length=119 設定）

コミット（提案）: `docs #66,#67: proximity 閾値 spec・rules・AGENTS.md を更新`

---

## 検証の最終確認

- 影響ファイル全件: `uv run pytest tests/test_coord_search.py tests/test_structural_parser.py tests/test_coordinate_service.py tests/test_date_anchor.py tests/test_date_anchor_branches.py tests/test_date_anchor_coverage.py -q`
- 全件: `uv run pytest -q`
- 日本語ドキュメント（plan.md / tasks.md / spec）は write_file 後に
  `uv run python -c "print(open('<path>',encoding='utf-8').read().count(chr(0xFFFD)))"` で
  U+FFFD 混入がないこと（0 であること）を確認する。
