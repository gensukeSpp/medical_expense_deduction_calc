# Issue #65 実装計画 — clinic 名の mock 抽出を coords_corrections テンプレートで判定する

- ブランチ: `fix/65-clinic-template-selection`
- コミット: `fix #65: <desc>`
- ステータス: 計画（未実装）。コミットはユーザー確認後にグループ化して実施。

## 目標

調剤薬局レシートで、mock 抽出が先頭のクリニック名（医療機関欄）に反応して誤った clinic 名を返す問題を、DB の `templates.coords_corrections` を使ったテンプレート優先判定で解決する。

- レシート内のクリニック / 調剤薬局名候補を OCR 順で列挙
- DB テンプレート `coords_corrections["clinic"]` との中心距離を閾値（`DEFAULT_PROXIMITY_THRESHOLD`=50）で判定し、閾値内の候補を採用
- テンプレートが無い候補はスキップ（案A）。全候補が不採用なら最初の候補をそのまま使用（従来互換）

## 背景と原因（実データでの再現）

- `output_json/IMG_20260929_104357_1796017080-raw_data.json`
  - 上部 y=169: 「しんかメンタルクリニック」(医療機関欄の値)
  - 下部 y=951: 「なの花薬局札幌二十四軒店」box=[[11,959],[474,951],[474,988],[11,996]]
- `MockLLMClient.extract_clinic_from_lines()` はキーワード（クリニック|医院|診療所|薬局|調剤|clinic）に一致する**最初**の行だけを返す ⇒ 「しんかメンタルクリニック」を返す
- `_apply_template_corrections()` の検索チェーン（完全一致 → テキスト類似度 → layout）が失敗し、正しい位置の OCR box が検索されない

## 方針（確定済みの判断）

| 項目 | 判断 | 根拠 |
| --- | --- | --- |
| 判定層 | テンプレート適用層（`_apply_template_corrections`） | 案D。DB + ocr_entries を保持。抽出層への DB 結合を避ける。ユーザー確定 |
| 候補名 → box の参照 | ocr_entries 直接参照（候補を name+box ペアで列挙） | 案D。mock がエントリから候補を生成するため box は同一オブジェクト上にある。ユーザー確定 |
| テンプレート無し候補の扱い | スキップ（案A） | ユーザー確定（2026-12-01、PR #69 レビュー指摘 1 の選択肢 (a)）。厳密解釈（先頭候補が DB 無しなら即採用）だと本件の修正ゴールを達成しないため、Issue #65 本文も案Aに修正済み |
| 閾値 | `DEFAULT_PROXIMITY_THRESHOLD`=50 を再利用 | 本 issue は閾値を変えない。Web の 20px との不整合は #66 で別途扱う |
| coord_basis | date 基準 template は候補選択対象外（#40 と同様のガード） | date 基準座標は topmost の raw と照合不可 |

## 設計（コード変更）

### app/llm_extractor.py
- `_CLINIC_NAME_RE` にキーワード正規表現を切り出し、`extract_clinic_from_lines` はそれを再利用（既存挙動を維持）
- 新規 `extract_clinic_candidates(ocr_entries) -> List[dict]` … OCR 順に `{"name", "box"}` を返す。box を持たない / 非該当エントリは除外
- `MockLLMClient.extract_fields` は変更しない（`extracted["clinic"]` = 最初の候補。テンプレート無し時のフォールバック値）

### app/structural_parser.py
- `import math`、typing に `Tuple` 追加、`from app.llm_extractor import extract_clinic_candidates` 追加
- 新規 `_box_center(box) -> Optional[Tuple[float,float]]`（box[0] と box[2] の中点。coord_search と同じ基準）
- 新規 `select_clinic_by_template(candidates, db_path, proximity_threshold=50) -> Optional[dict]`
  - 候補を OCR 順に処理
  - 各候補で `get_clinic_by_name` → 無ければ `find_clinic_by_text_similarity` → clinic 解決
  - clinic が解決できない、またはテンプレートが無い ⇒ スキップ（案A）
  - date 基準 template ⇒ スキップ
  - `coords_corrections["clinic"]` と候補 box の中心距離 `<= proximity_threshold` ⇒ `{"name","clinic","template"}` を返す
  - 全候補不採用 ⇒ None（呼び出し側で最初の候補へフォールバック）
- `_apply_template_corrections` に Step0（候補のテンプレート選択）を挿入
  - 既存のクラス冒頭の初期化（clinic/template/matched_clinic_name = None）の直後に追加
  - `extract_clinic_candidates(self.get_ocr_entries(ocr_json))` → `select_clinic_by_template(...)` で採用があれば clinic/template/matched_clinic_name を設定
  - `clinic_name` は変更しない（抽出の最初の候補のまま）。末尾の `if matched_clinic_name != clinic_name: extracted["clinic"] = matched_clinic_name` が正しい名へ上書きする
  - Step1 のガードを `if clinic:` から `if not template and clinic:` に変更（Step0 で解決済みならスキップ）
  - 既存 Step2/Step3（類似度 / layout）はそのまま残す。Step0 が不採用なら従来どおり動く

### 既存テストへの影響（後方互換）
- 既存の seed テンプレートは `coords_corrections` に **clinic キーを持たない**ため、Step0 の `select_clinic_by_template` は clinic_box None で `continue` ⇒ すべて従来チェーンにフォールバック。既存 18 テストは挙動不変

## 実装ステップ

詳細タスクは `tasks/issue_65/tasks.md` を参照（TDD: 各タスク RED → GREEN）。

1. Task 1: `extract_clinic_candidates` + 単体テスト（tests/test_llm_wrapper.py 追加 2 件）
2. Task 2: `select_clinic_by_template` / `_box_center` + 単体テスト（tests/test_structural_parser.py 追加 4 件）
3. Task 3: `_apply_template_corrections` への Step0 挿入 + 統合テスト（同ファイルに 2 件）

## テスト計画

- ベースライン（計画時測定）: `uv run pytest tests/test_llm_wrapper.py tests/test_structural_parser.py -q` = **24 passed**
  - test_llm_wrapper.py = 6 / test_structural_parser.py = 18
- 追加件数: llm_wrapper +2 / structural +6（計 +8）⇒ 最終 32 passed

| テスト | 期待 |
| --- | --- |
| extract_clinic_candidates が OCR 順に name+box を返す | 2 候補を順に |
| extract_clinic_candidates が box なし・非該当を除外 | 対象のみ |
| select が coords_corrections と一致する候補を優先（中心距離 33.6 ≤ 50） | なの花薬局 |
| select が閾値外のテンプレートをスキップ | None |
| select が DB テンプレート無しで None | None |
| select が date 基準テンプレートをスキップ | None |
| 統合: 調剤薬局レシートで薬局名を採用 | clinic = なの花薬局札幌二十四軒店 |
| 統合: テンプレート無しでは最初の候補 | clinic = しんかメンタルクリニック |

## 相談事項（解決済み）

- 案A（テンプレート無し候補はスキップ）を**ユーザー確定**（2026-12-01、PR #69 レビュー指摘 1 の選択肢 (a)）。厳密解釈（先頭候補に DB データが無ければ即採用）は本 issue のゴール（なの花薬局採用）を達成しないため不可。「最初の候補をそのまま採用」は**全候補が不採用だったときの最終フォールバック**として実装する。Issue #65 本文・`specs/clinic-template-selection-spec.md` も案Aに修正済み
- 判定層（案D）・box 参照方法（案D）はユーザー確定済み

## リスク / 未確定事項

- テンプレートの `coords_corrections["clinic"]` が未学習（clinic キーなし）の既存レシートは、従来どおり最初の候補にフォールバックする（挙動不変）
- テキスト類似度マッチ（`find_clinic_by_text_similarity`）は閾値 0.6 を再利用。候補名の OCR 揺れで誤選択する懸念はごく小さい（閾値 0.6 を下回らない類似名のみヒット）
- 本 issue は閾値 50 のままとし、Web(20px) との不整合は **#66**、浮動小数点境界は **#67** で別途対応（対象外）

## 関連 Issue

- #66: Web feedback(20px) と CLI(50px) の proximity 閾値・書き込みスコープ（今回の閾値は変えない）
- #67: proximity 判定の浮動小数点境界（`distance <= threshold`）
