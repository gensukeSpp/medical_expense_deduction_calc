# Issue #64: template_history 参照判定基準 — 実装計画

完全な実装計画・タスク・相当数提案・相談事項は、ユーザー指定の成果物として下記に保存。

- `tasks/issue_64/plan.md` — 目的・現状・設計方針・「相当数」提案・相談事項・受け入れ要件
- `tasks/issue_64/tasks.md` — TDD 型の bite-sized 実装タスク 5 件（純関数→DB ヘルパ→Checker→統合→Docs）

## 要旨

処理の流れ 1-3 まで（structured data 判定 → template_history 参照 → 表示のみ）を実装。
表示はログ出力のみで、`templates.coords_corrections` や structured 値は書き換えない（次回 Issue）。

- 判定: `app/services/template_history_reference.py::evaluate_extraction()`
  - name: 空/NULL またはラベル(`様`/`氏名`)と y 中心が乖離
  - amount: NULL またはラベル(`合計`)と y 中心が乖離
- 「相当数」: y 差 > `DEFAULT_Y_RATIO(0.25) × doc y-span`（doc y-span = OCR 全 box の max 下辺−min 上辺）
- 参照: 判定適合時のみ同 clinic の template_history 最新 version coords を表示。clinic_id 不一致/履歴なしは非表示

## 主な相談事項

1. 「相当数」: 推奨は **doc y-span の 25%**（解像度非依存、著者の見解と整合）。代替: 値 box 高さの倍数、
   テンプレ学習済み y オフセット基準、絶対 px（不採用）。
2. date anchor 削除: 本 Issue では行わず、coords 置換（次回）に回す提案。
3. 複数 box 分割名の値同定: 本 Issue は「単一 box 完全一致」、未一致は異常扱い（表示のみなので安全側）。
