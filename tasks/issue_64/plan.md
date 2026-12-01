# Issue #64: template_history 参照判定基準（実装計画）

## 目的（Goal）

structured data（`*-structured_data.json`）の `name` / `amount` の抽出値が「壊れている」
可能性を y 座標基準で判定し、基準に適合したときに `template_history` の最新版
`coords_corrections` の値を**表示（ログ出力）のみ行う**機能を実装する。実際の比較表示・
`templates.coords_corrections` への置換（処理の流れ 4, 5）は次回 Issue で行う（今回スコープ外）。

## 現状（コンテキスト）

- structured data は `app/structural_parser.py::ReceiptProcessingService.process()` で生成される
  （`name` / `clinic` / `amount` / `date` / `low_confidence` の dict）。
  - 呼び出しは `process_input_json()` の 1 箇所のみ（Path A: `ReceiptProcessor._sync_process` から、
    Path B: `--input-json` から。両経路が合流する単一フック点）。
- OCR raw data は box 付きリスト `[{text, confidence, box}...]`（`box=[[x1,y1],[x2,y2],[x3,y3],[x4,y4]]`、
  y 座標は topmost 正規化済み＝最小 y を 0 に shift するのみで**スケールしない**＝原画像ピクセル値）。
  辞書形式 `{"words": [...]}` もある（`ExtractionService._get_ocr_entries()` で両対応済み）。
- `templates.coords_corrections` はフィールド名（`name` / `amount` 等）→ box 座標マップ。
  `template_history` はテンプレートの過去版スナップショット（`clinic_id` / `version` / `coords_corrections`）。
- DB ヘルパとして `get_latest_template_by_clinic()` / `insert_template_history()` はあるが、
  **`template_history` の最新版を取得する関数は未実装**（追加が必要）。
- 現実 DB（`data/*.sqlite3`）には templates / template_history は 0 件（新規機能）。実データでの
  `様` / `氏名` / `合計` が box に存在することは `output_json/IMG_20260710_131328_*-raw_data.json`
  で確認済み（`相原` の y 中心≈124、`様` の y 中心≈122：正常時は極めて近い）。
- ADR 001（`docs/adr/001_*.md`）は「topmost 基準維持、date anchor は今後段階的に書き換え」。
  Issue #64 はその「topmost 強化案 ii」（structured data チェックからの `template_history` 回帰）の実装。

## 設計方針（対策の取捨選択）

| 観点 | 決定 | 理由 |
|------|------|------|
| 統合フック点 | `ReceiptProcessingService.process()` の normalize（工程2）と write（工程4）の間 | 両経路が合流する単一箇所で、`ocr_json` と `structured` が揃っている |
| 新モジュール | `app/services/template_history_reference.py` に新規 | AGENTS.md の Service layer（SRP・DI）に従う。判定（純関数）と参照・表示（DB/ログ）を分離 |
| 「相当数」判定 | y 差を **`document の y-span（OCR 全 box の max 下辺 − min 上辺）の比率`** で評価。`DEFAULT_Y_RATIO = 0.25`（25%）。**ユーザー承認済み（2026-11-27）** | y 座標は原画像ピクセル値で画像サイズにより変動するため、絶対 px は不適。doc y-span（=検出したテキスト領域の高さ）で正規化すると解像度非依存になる。Issue 著者の見解（画像高さの 25~30%）と整合。代替 2（テンプレ学習済みオフセット基準）は次回の精度向上策として注記 |
| ラベルの座標ソース | OCR テキスト検索（`様` / `氏名` / `合計`）で y を取得。テンプレ不要 | テンプレ未学習のクリニックでも判別可能＆純関数でテスト可能。判定は「抽出値とラベルが同領域にあるか」の相対チェックに閉じる |
| ラベル未検出時 | y 差チェックはスキップし「異常なし」扱い（値の空/NULL チェックのみ有効） | 誤検知（ラベルが OCR で読めないだけで本来正常）を防ぐ保守的な既定。テストで明示 |
| 参照結果 | `evaluate_extraction()` が異常判定、異常あり＆履歴ありの場合のみ最新版 `coords_corrections` を `LOG.info` で表示。履歴なしは何も表示しない | 受け入れ要件「3-1, 3-2 の場合は表示されない」をそのまま満たす。本 Issue は表示のみ（`templates` は更新しない） |
| date anchor | **本 Issue では新コードに date anchor 概念を持ち込まない**。既存 date anchor コードの削除は行わない。**対象外（ユーザー決定 2026-11-27）** | ADR 001「急なリファクタはしない」。削除は coords 置換を行う次回 Issue で、影響範囲を考慮しながら進める |

## 相当数（\`y_ratio\`）の提案

### 推奨案（**採用決定**）: document y-span の比率

```
is_far(y1, y2, span) = span > 0 and abs(y1 - y2) > 0.25 * span
span = max(box 下辺 y) - min(box 上辺 y)   # OCR 全 box から算出（画像高さの代理）
```

- y 座標は原画像ピクセル値（topmost 正規化は shift のみ）のため、**画像サイズに依存**する。
  絶対 px 閾値は解像度が変わると意味を失う。
- 一方ボックス比・文書高さ比は解像度非依存。`doc y-span`（検出テキスト領域の垂直範囲）は
  画像高さの良好な代理値（画像メタデータ不要、raw JSON だけで計算可能）。
- 正常なレシートでは `様` は氏名の末尾、`合計` は金額の直上/同列にあり、y 差は小さい。
  25% は「通常の行間隔」（数% 程度）より遥かに大きいため、**逆さま出力・先頭欠落等の大幅な乱れのみを拾う** 緩いマージン。誤検知を避けつつ異常を検出する。

### 代替案

1. **値ボックス高さの倍数**（例: `abs(y1-y2) > 6 * value_box_height`）
   - 長所: doc y-span より線間変動に敏感。文書全体が大きくて値同士の間隔も広い場合に有効。
   - 短所: 値 box が複数 box にまたがる（姓・名分割）とき高さの推定が不安定。値の同定失敗で発火しやすい。
2. **テンプレ学習済みのラベル−値 y オフセットを基準にする**（同クリニックの過去版との差分）
   - 長所: 学習済みクリニックでは最も正確。誤検知が最小。
   - 短所: 初回・テンプレ未学習クリニックで使えない。`templates` 依存が入り、本 Issue の
     「テンプレ不要・自己完結」方針と矛盾。判定計算が複雑になる（次回 Issue 以降の精度向上策として検討）。
   - **ユーザー関心対象（2026-11-27）**: 次回 Issue での検討候補に昇格。doc y-span 比率（全体の緩いマージン）と
     併用することで「初回/未学習は比率で、学習済みはオフセットで」の 2 段構成が考えられる。詳細は次回で設計。
3. **絶対 px 閾値**（例: 200px）
   - **不採用**: 画像解像度・リサイズ `--target-short-side` によって結果が変わる。

### 提案の位置づけ

`DEFAULT_Y_RATIO = 0.25` は**定数として中央定義**し、本 Issue では表示のみなので実データ
（`様` / `合計` が読める実レシート）で `取得 y 差` をログに記録して検証する。次回 Issue（比較・
置換）の前、または実レシート確認後に比率を調整するのが現実的。テストでは境界値（0.25 ちょうど
で false、超 で true）を固定し、比率は引数注入で変えられる設計にする。

## 他相談事項

1. **date anchor 削除のスコープ**（**決定 2026-11-27: 本 Issue 対象外**）: Issue 補足「ADR 001 に則り
   関連ファイル内の data anchor 部分を取り除く」は、本 Issue では**対象外**とする。理由: 本 Issue は
   structured data の判定とログ表示のみで、`app/date_anchor.py` / `coord_basis` / `apply_date_basis_force`
   等の削除は blast radius が大きく、coords 置換（次回 Issue）と同時に行う方が安全。次回 Issue で影響範囲を
   考慮しながら進める。
2. **値の複数 box 同定**（**決定 2026-11-27: 次回に持ち越し**）: 姓・名が別 box（例: 相原 ／ 学）の場合、
   `find_value_y()` の「単一 box 完全一致」では値 box を特定できない。本 Issue は表示のみなので
   「値 box 未特定＝異常扱い（保守側）」で実装する。実適用（次回 Issue）で「複数 box の y 代表（全 box の
   y 範囲中央）」へ拡張する。
3. **表示先**: ログ（`logging`）+ 標準出力で可視化する案。Web 版の画面表示は次回 Issue（比較表示）で
   扱う想定。コンソール版 CLI でも `LOG.info` が出力されることを確認する。
4. **ラベル語**: `様` の他 `氏名`、金額は `合計` を既定に。レシートにより `内訳` / `小計` 等の
   バリエーションがある場合、実データ確認後に定数配列へ追加する想定。

## 受け入れ要件（本 Issue の検証対象）

- 処理の流れ 3-1（一致 `clinic_id` なし）または 3-2（`version >= 1` の履歴なし）に当てはまる場合、
  **表示はされない**（`coords_corrections` をログ出力しない、戻り値 None）。
- `name` / `amount` の照合（空値・NULL・y 座標乖離）と判定のテストを実装する。

## リスク・トレードオフ・未確定事項

- **「相当数」の妥当性は実データなしで確定できない**: 表示のみ実装なので実害は小さいが、比率の
  最終確定は次回 Issue 前に実レシートでの y 差観測が必要。
- **値 box 完全一致の限界**: 複数 box 分割名で発火しやすい（誤検知方向）。表示のみなので安全側。
- **スコープ境界**: 実際の補正適用（structured data 値の書き換え）は含まない。誤って「補正した」
  かのような挙動を実装しないこと（表示のみ）。
- **date anchor 削除の是非**: 要相談（上記）。
