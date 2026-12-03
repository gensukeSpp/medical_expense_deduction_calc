# PR #69 レビュー 低-4 対応計画: 「調剤」キーワードの非名称行除外

## 背景

PR #69 レビュー（`.github/reports/pr-69-review.md`）低-4 の指摘:

- `app/llm_extractor.py` の `_CLINIC_NAME_RE` に「調剤」単独が含まれるため、「調剤日」
  「調剤報酬」等の非名称行も clinic 候補に入る。DB に類似名がなければ解決されず無害だが、
  `find_clinic_by_text_similarity` を余分に走らせる。
- 対応案は (a) 正規表現を「調剤薬局」に限定するか、(b) 日付・金額を含む行を除外する。

## 対応方針

| 項目 | 決定 | 理由 |
|------|------|------|
| 除外方式 | **(b) 日付・金額を含む行を除外** | ユーザー指定（2026-12-03）。正規表現自体は変更しない |
| 判定ロジック | `parse_date` / `parse_amount` が値を返す行を除外 | 実データと同一の解析ロジックを再利用。NFKC 正規化済みテキストに対して判定するため全角数字等も同一扱い |
| 適用範囲 | `extract_clinic_candidates` のみ | 指摘の主対象は候補抽出（Step0 の DB 類似走査）。`extract_clinic_from_lines`（モック抽出）は spec「MockLLMClient.extract_fields は変更しない」を維持 |
| 誤除外リスク | 許容範囲 | クリニック名行に日付・金額を含むケースは無い。漢数字店名（二十四軒等）は `parse_amount` の `[0-9]+` パターンに引かないため誤除外されないことをテストで固定 |

## 実装内容

- `app/llm_extractor.py`:
  - `_is_date_or_amount_line()` ヘルパーを追加。`parse_date` / `parse_amount` が値を返す
    （= 日付・金額を含む）行かどうかを判定する。
  - `extract_clinic_candidates` のキーワード判定に `not _is_date_or_amount_line(text)` を追加。
  - docstring に指摘 4 の記述を追記。
- `tests/test_llm_wrapper.py`: テスト 1 件追加。
  - `test_extract_clinic_candidates_excludes_date_and_amount_lines`:
    「調剤日 2026/09/29」「調剤報酬 1,990円」を除外し、「なの花薬局札幌二十四軒店」
    （漢数字を含む名称行）を残す。
- `specs/clinic-template-selection-spec.md`: 判定仕様に除外条件を追記、検証のテスト件数を更新。

## 検証結果

- `uv run pytest tests/test_llm_wrapper.py tests/test_structural_parser.py -q`: 35 passed
  （spec 更新時 33 + 指摘 3 対応時 +1 + 本対応 +1）。
- 全テスト `uv run pytest -q`: 481 passed（回帰なし）。
- `black --check`: 変更ファイル 2 件とも left unchanged。

## 残課題

- なし（指摘 4 は本対応で完了。「調剤日」等のラベルのみの行は日付・金額を伴わないため
  候補に残るが、レビュー本文のとおり DB 類似名がなければ無害）。
