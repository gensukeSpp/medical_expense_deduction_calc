---
created: 2026-11-27
updated: 2026-12-10
---

# template_history 参照判定 仕様（Issue #64）

## 背景

structured data の `name` / `amount` が OCR 上の本来の位置から大きく外れて抽出された場合、
同じクリニックの過去テンプレート（`template_history`）を調査する手がかりにする。
本 Issue のスコープは調査用のログ表示までで、抽出値やテンプレートの更新は行わない。

## 処理フロー

1. OCR JSON からリスト形式（`{"words": [...]}` を含む）の entry を取得する。
2. `evaluate_extraction()` で `name` / `amount` の異常を判定する。
3. `ReceiptProcessingService.process()` は従来 normalize 直後に参照 checker を呼んでいたが、
   Issue #72 の前処理 raw 昇格と整合させるため、昇格後（最終 raw 確定後）に呼ぶよう移した。
   呼び出しは各オーケストレーター（`ImageProcessingService` / `ReceiptProcessor`）の
   末尾で `run_template_history_reference(raw_path, structured, db_path)` を実行する。
   JSON 入力経路（`main.py --input-json`、前処理・昇格なし）は構造化抽出後に
   `run_template_history_reference()` を呼ぶ。
   `process_input_json()` 自体は参照表示を行わない。参照表示は呼び出し元の責務であり、
   `process_input_json()` を直接呼ぶ経路（開発用スクリプト等）では参照表示が行われない
   （PR #73 レビュー M5）。
4. 異常あり、かつクリニック名を完全一致で `clinic_id` に変換できた場合だけ、
   そのクリニックの `template_history` 最新 version を取得する。
5. 履歴があれば INFO ログへ参照判定結果（clinic / clinic_id / anomalies / version）を表示する。
   ※ Issue #77（2026-12-10 ユーザーフィードバック）により `coords_corrections`（生 box 座標）
   の表示は廃止した。補正前後の値の表示は #77 の CLI 承認 UI が担う
   （`specs/template-history-cli-approval-spec.md`）。

## 判定仕様

| 項目 | 仕様 |
|------|------|
| 対象 | `name` / `amount` |
| 空値 | `name` が空/NULL、`amount` が NULL の場合は異常 |
| 値 box | 抽出値と一致する OCR box がなければ異常。`name` は正規化後の完全一致に加え、抽出値が box テキストに含まれる場合（敬称結合 box: 「学様」等）も値 box とみなす |
| ラベル | `name`: `様` / `氏名`、`amount`: `合計`。OCR テキストがラベルを含む場合に認識する |
| ラベルなし | y 座標乖離は判定不能のため異常扱いしない |
| 複数出現 | ラベルと値が近い組が存在すれば正常と判定する |
| 相当数 | `abs(value_y - label_y) > 0.25 * doc_y_span` |
| doc y-span | OCR 全 box の max 下辺 y - min 上辺 y。回転 box は全頂点の min/max y を使用 |

金額は `3800` と `3,800円` の表記差を吸収するため、金額として解釈した値が一致する場合も
値 box の照合対象とする。金額に文字列の部分一致は適用しない（`1450` が `14500` box に
誤一致するのを防ぐ）。

## 参照・表示条件

| clinic_id | template_history | 結果 |
|-----------|-------------------|------|
| 一致なし | 任意 | 表示なし、戻り値 None |
| 一致あり | 最新版が version 0 / coords 空・NULL・不正JSON / なし | 表示なし、戻り値 None。古い版へフォールバックしない |
| 一致あり | 最新版が version >= 1 かつ coords が空でない有効JSON | 最新版を表示し、履歴 dict を返す |

## データ永続化

- DB スキーマ変更なし。
- `template_history` とクリニック名の参照は SQLite の `mode=ro` URI 接続を使用する。
- 存在しない DB パスはファイルを作成せず `None` として扱う。接続には `PRAGMA query_only=ON` を併用する。
- `templates.coords_corrections`、structured data、receipt の更新なし。

## 受け入れ要件との対応

- clinic_id 一致なしの場合、`coords_corrections` を表示しない。
- template_history がない場合、`coords_corrections` を表示しない。
- `name` / `amount` の空値、値 box 不在、y 座標乖離を判定する。
- 表示専用の実装であり、structured data や template の値は変更しない。

## 検証

- `tests/test_template_history_reference.py`: 判定・表示条件・統合呼び出し。
- `tests/test_db.py`: クリニック latest template_history の取得。
- 全テスト: `uv run pytest -q`（470 passed）。
