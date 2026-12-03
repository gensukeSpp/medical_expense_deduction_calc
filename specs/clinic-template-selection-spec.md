---
created: 2026-12-01
updated: 2026-12-03
---

# clinic 名テンプレート選択（coords_corrections 判定） 仕様（Issue #65）

## 背景

調剤薬局レシートには処方元クリニック名（医療機関欄）と薬局名の **複数の候補名** が含まれる。
mock 抽出（`extract_clinic_from_lines`）はキーワード（クリニック|医院|診療所|薬局|調剤|clinic）に
一致する **最初** の行だけを返すため、レシート上部の医療機関名（例: しんかメンタルクリニック）が
誤って `clinic` に採用される問題があった。さらに `_apply_template_corrections()` の検索チェーン
（完全一致 → テキスト類似度 → layout）が失敗するため、正しい位置の OCR box が検索されず、
薬局名のテンプレートが適用されなかった。

本 Issue は、DB の `templates.coords_corrections["clinic"]` を使ったテンプレート優先判定を
追加し、薬局名候補がテンプレートと近接する場合に薬局名を採用する。

## 設計判断（確定済み）

| 項目 | 判断 | 根拠 |
| --- | --- | --- |
| 判定層 | テンプレート適用層 `_apply_template_corrections`（案D） | DB + ocr_entries を保持。抽出層への DB 結合を避ける |
| 候補名 → box 参照 | ocr_entries 直接参照（name+box ペアで列挙） | mock がエントリから候補を生成するため box は同一オブジェクト上にある |
| テンプレート無し候補 | スキップ（案A） | 厳密解釈（先頭候補が DB 無しなら即採用）では本 Issue の修正ゴールを達成しない。ユーザー確定（2026-12-01、PR #69 レビュー指摘 1 の選択肢 (a)）。Issue #65 本文も案Aに修正済み |
| 閾値 | `DEFAULT_PROXIMITY_THRESHOLD` = 50（中心距離 `<=`） | 本 Issue は閾値を変えない。Web の 20px との不整合は #66、浮動小数点境界は #67 で別途扱う |
| coord_basis | date 基準 template は候補選択対象外 | date 基準座標は topmost の raw と照合不可（#40 と同様のガード） |

## 処理フロー

```
OCR JSON
  └─ extract_clinic_candidates(ocr_entries)     # OCR 順に name+box の候補を列挙
       └─ select_clinic_by_template(candidates) # 候補ごとに DB テンプレートと近接判定
            └─ Step 0: 採用があれば clinic/template を設定
                 └─ Step 1 ガードが `if not template and clinic:` に変わりスキップ
            └─ 全候補不採用 → Step 1/2/3（従来チェーン）→ それも失敗なら最初の候補のまま
```

1. `MockLLMClient.extract_fields` は変更しない。`extracted["clinic"]` = 最初の候補
   （テンプレート無し時のフォールバック値）。
2. `extract_clinic_candidates(ocr_entries)` が OCR 順に `{"name", "box"}` の候補を返す。
   box を持たない / キーワード非該当エントリは除外。
3. `select_clinic_by_template(candidates, db_path, threshold=50)` が候補を OCR 順に処理し、
   **初めて** テンプレートと近接した候補を採用する。
4. `_apply_template_corrections` 冒頭の Step0 で採用があれば `clinic` / `template` /
   `matched_clinic_name` を設定し、Step1（完全一致）をスキップする。
5. 末尾の `if matched_clinic_name != clinic_name: extracted["clinic"] = matched_clinic_name`
   が正しい名へ上書きする（`clinic_name` 自体は変更しない）。

## 判定仕様（select_clinic_by_template）

候補抽出（`extract_clinic_candidates`）はエントリテキストを `normalize_lines` と同一の
NFKC 正規化（`unicodedata.normalize("NFKC", str(text))`）を適用してからキーワード判定し、
`name` も正規化後の文字列を返す。半角カナ等の表記揺れをモック抽出・DB clinic 名
（NFKC 済み保存）と揃える（PR #69 レビュー指摘 2）。
キーワードに「調剤」単独を含むため「調剤日」「調剤報酬」等の非名称行もキーワード一致する。
`parse_date` / `parse_amount` が値を返す（= 日付・金額を含む）行は候補から除外し、
`find_clinic_by_text_similarity` の余分な走査を防ぐ（PR #69 レビュー指摘 4）。
名称行に日付・金額を含むケースは無く、漢数字店名（二十四軒等）は `parse_amount` の
`[0-9]+` パターンに引かないため誤除外しない。

候補ごとに **OCR 順** で以下の判定を行い、採用で即 return する。

| 条件 | 動作 |
|------|------|
| clinic 解決: `get_clinic_by_name` 完全一致 → 無ければ `find_clinic_by_text_similarity`（閾値 0.6） | 解決できない候補はスキップ（案A） |
| テンプレート無し（`get_latest_template_by_clinic` が None） | スキップ（案A） |
| template の `coord_basis` != topmost（date 基準） | スキップ（#40 と同様） |
| `coords_corrections["clinic"]` が無い、または候補 box が無い | スキップ |
| `_box_center` が None（不正 box） | スキップ |
| 中心距離 `math.dist(template_center, candidate_center) <= 50` | **採用** → `{"name", "clinic", "template"}` を返す |
| 中心距離 > 50 | 次の候補へ |

- `_box_center(box)` は box[0] と box[2] の中点（coord_search と同じ基準）。
- 全候補が不採用 ⇒ None（呼び出し側で最初の候補へフォールバック）。
- 「最初の候補を採用」は全候補不採用時の最終フォールバックのみ。先頭候補がテンプレート無しでも
  即採用しない（案A確定）。Issue #65 本文初版の「DB テンプレートなし: 最初の候補をそのまま採択」は
  このフォールバックを指すものとして、2026-12-01 に本文を修正済み。

## フォールバック（後方互換）

- `select_clinic_by_template` が None のときは従来チェーン（Step1 完全一致 → Step2 テキスト類似度
  → Step3 layout）がそのまま動作する。
- Step0 は Step2/Step3 と同様に個別の try/except で例外を隔離する（PR #69 レビュー指摘 3）。
  Step0 内で例外（DB 読み取り障害等）が発生しても `logger.warning` を出して従来チェーン
  （Step2/Step3・`get_or_create_clinic`）を継続し、外側の except には落ちない。
- 従来チェーンも失敗した場合、`extracted["clinic"]` は mock の最初の候補のまま。
- 既存 seed テンプレートは `coords_corrections` に **clinic キーを持たない** ため、
  Step0 は clinic_box None で全候補スキップ ⇒ 既存テストの挙動は不変。

## データ永続化

- **DB スキーマ変更なし**、カラム追加なし。
- Step0 の判定は読み取りのみ（`get_clinic_by_name` / `get_all_clinics` /
  `get_latest_template_by_clinic` / `find_clinic_by_text_similarity`）。
- clinic 作成は従来どおり後段の `get_or_create_clinic` のみ（Step0 では作成しない）。

## 受け入れ要件との対応

- 調剤薬局レシートで、mock が先頭の医療機関名を返してもテンプレートと近接する薬局名候補が採用される。
- 全候補が不採用の場合（DB に該当テンプレートが無いレシート等）は最初の候補（医療機関名）のまま
  （従来互換の最終フォールバック）。先頭候補がテンプレート無しでも即採用しない（案A確定）。
- date 基準テンプレートは候補選択・layout 照合の両方で対象外のまま。

## 検証

- `tests/test_llm_wrapper.py`: `extract_clinic_candidates` の OCR 順・除外（+2）・NFKC 正規化
  （半角カナ、+1 / PR #69 レビュー指摘 2）・日付・金額行の除外（+1 / PR #69 レビュー指摘 4）。
- `tests/test_structural_parser.py`: `select_clinic_by_template` の採用/閾値外/DB 無し/date 基準
  （+4）+ 統合 2 件（+2）+ Step0 例外隔離（+1 / PR #69 レビュー指摘 3）。
- 対象 2 ファイル: `uv run pytest tests/test_llm_wrapper.py tests/test_structural_parser.py -q` = **35 passed**。
- 全テスト: `uv run pytest -q` = **481 passed**（回帰なし）。
