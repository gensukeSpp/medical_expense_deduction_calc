# PR #68 レビュー 低-4 対応タスク

## タスク一覧

- [x] 実データ計測（output_json/ 2 件）: name 偽陽性 2/2、amount 偽陰性 0/2 を確認
- [x] 対応方針決定: name 包含判定を導入、amount は現行維持（plan.md 参照）
- [x] `_find_value_ys()` に `allow_substring` 引数追加（`app/services/template_history_reference.py`）
- [x] `_field_anomaly()` から `allow_substring=not is_amount` で呼び出し
- [x] テスト 3 件追加（`tests/test_template_history_reference.py`）
- [x] 実データ再計測: IMG_20260929_104357 の name 偽陽性解消を確認
- [x] 仕様書更新（`specs/template-history-reference-spec.md`）: 値 box 定義 + テスト件数 470 passed
- [x] black 整形確認（left unchanged）
- [x] 全テスト実行: 470 passed

## コミット

- ユーザー確認後に `fix #64: レビュー低-4 name 値 box 照合に包含判定を追加` 等でコミットする
  （既存未コミット変更: レビュー中-1/中-2 対応の `app/db.py` / `tests/test_db.py` / 仕様書参照条件節と
  同一 PR に含めるか、コミットを分けるかはユーザー判断）。
