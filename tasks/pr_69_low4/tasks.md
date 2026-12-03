# PR #69 レビュー 低-4 対応タスク

## タスク一覧

- [x] 対応方針決定: 日付・金額を含む行を除外（plan.md 参照）
- [x] `_is_date_or_amount_line()` ヘルパー追加（`app/llm_extractor.py`）
- [x] `extract_clinic_candidates` のキーワード判定にフィルタ追加
- [x] テスト 1 件追加（`tests/test_llm_wrapper.py`）
- [x] 仕様書更新（`specs/clinic-template-selection-spec.md`）: 除外条件 + テスト件数 35 / 481 passed
- [x] black 整形確認（left unchanged）
- [x] 全テスト実行: 481 passed

## コミット

- ユーザー確認後に `fix #65: レビュー低-4 調剤キーワードの非名称行（日付・金額）を候補から除外` 等でコミットする
  （既存未コミット変更: レビュー高-1 / 中-2 / 中-3 対応と同一 PR に含めるか、コミットを分けるかはユーザー判断）。
