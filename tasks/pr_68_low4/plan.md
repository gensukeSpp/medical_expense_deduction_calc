# PR #68 レビュー 低-4 対応計画: 値 box 照合の完全一致依存

## 背景

PR #68 レビュー（`.github/reports/pr-68-review.md`）低-4 の指摘:

- `name` は normalize 後の box 全体一致のみ。OCR が「山田太郎様」のように敬称を結合した
  box を返すと値 box が見つからず、常に「異常」判定（偽陽性）になりうる。
- `amount` は全 OCR entry を `parse_amount` し、一致する別の box（電話番号の一部など）が
  あると異常を見逃す（偽陰性）になりうる。
- 修正案: 実データで偽陽性・偽陰性の件数を確認し、必要なら部分一致（normalize 後の包含）や
  金額のラベル近傍限定を検討する。テストを 1 件追加して挙動を固定する。

## 実データ計測結果（2026-12-01 実施）

対象: `output_json/` の実データ 2 件（raw_data.json + structured_data.json のペア）。

| データ | structured | 現行判定 | OCR box の実態 | 評価 |
|--------|-----------|----------|----------------|------|
| IMG_20260929_104148_1796015688 | name=「相原　学」 amount=1450 | name=True / amount=False | 「相原」(y=91) +「様」(y=103.5) の分割 box | name は偽陽性。ただし姓・名分割 box の複数 box 同定ケースで、plan.md 他相談事項 2 にて「次回 Issue 持ち越し」決定済み |
| IMG_20260929_104357_1796017080 | name=「学」 amount=null | name=True / amount=True | 「相原」(y=83) +「**学様**」(y=88) の敬称結合 box | name は偽陽性。レビュー指摘の「敬称結合 box」ケースが実データで発生 |

- **name 偽陽性: 2/2 件**。うち 1 件（104357）は包含判定で解決可能。もう 1 件（104148）は
  複数 box 同定（次回持ち越し済み）。
- **amount 偽陰性: 0/2 件**。`parse_amount` が値を返す box は「￥1,450」（正しい金額 box）と
  「023394」（郵便番号らしき数値、抽出値と不一致のため無害）のみ。電話番号の一部が一致する
  ケースは未発生。

## 対応方針

| 項目 | 決定 | 理由 |
|------|------|------|
| name の包含判定 | **導入**。normalize 後、抽出値が box テキストに含まれる場合も値 box とみなす | 敬称結合 box（「学様」「山田太郎様」）の偽陽性を実データで確認済み。レビュー修正案「部分一致（normalize 後の包含）」に合致 |
| amount への包含判定 | **適用しない** | 文字列包含は `1450` が `14500` box に誤一致する。金額の表記差吸収は既存の `parse_amount` 経由数値照合が担う |
| amount のラベル近傍限定 | **見送り** | 実データ 2 件で偽陰性未発生。導入すると y 乖離判定（相当数）が実質無効化される仕様変更を伴うため、偽陰性が実データで確認されてから検討 |
| 複数 box 同定（104148 ケース） | **対応しない** | plan.md 他相談事項 2 で「次回 Issue 持ち越し」決定済み（2026-11-27） |

## 実装内容

- `app/services/template_history_reference.py`:
  - `_find_value_ys()` に `allow_substring` 引数を追加（既定 False、既存呼び出しに影響なし）。
  - `_field_anomaly()` から `allow_substring=not is_amount` で呼び出し（name のみ包含判定）。
- `tests/test_template_history_reference.py`: テスト 3 件追加。
  - `test_substring_box_is_matched_for_name`: 敬称結合 box「学様」+ 抽出値「学」で name 正常
    （実データ IMG_20260929_104357 ケース）。
  - `test_substring_value_far_from_label_is_anomaly`: 包含一致 box がラベルから遠い場合は異常のまま。
  - `test_amount_does_not_use_substring_match`: 金額は文字列包含で照合しない。
- `specs/template-history-reference-spec.md`: 判定仕様表の「値 box」行に包含一致を追記、
  金額の部分一致不適用を明記、テスト件数を更新（レビュー 低-3 も同時解消）。

## 検証結果

- `uv run pytest tests/test_template_history_reference.py -q`: 24 passed（既存 21 + 新規 3）。
- 全テスト `uv run pytest -q`: **470 passed**（レビュー時 464 + db 関連追加 3 + 本対応 3）。
- 実データ再計測: IMG_20260929_104357 の name が True → **False** に改善（偽陽性解消）。
  IMG_20260929_104148 は複数 box 同定ケースのため True のまま（次回持ち越し通り）。
- `black`: 変更ファイル 2 件とも整形済み（left unchanged）。

## 残課題（次回以降）

- 複数 box 同定（姓・名分割 box の y 代表）: plan.md 他相談事項 2 の通り次回 Issue で拡張。
- amount のラベル近傍限定: 実データで偽陰性（電話番号の一部が金額一致するケース）が確認されたら
  検討。導入時は y 乖離判定との整合（仕様変更）を含めて設計する。
