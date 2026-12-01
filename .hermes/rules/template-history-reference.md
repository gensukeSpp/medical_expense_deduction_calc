# template_history 参照判定（Issue #64）

structured data の `name` / `amount` 抽出値が壊れている可能性を OCR box の y 座標で判定し、
基準に適合した場合に限り、同じクリニックの `template_history` 最新版
`coords_corrections` をログへ表示する。

## 判定基準

- 対象: structured data の `name` / `amount`。
- 判定関数: `app/services/template_history_reference.py::evaluate_extraction()`。
- 次のいずれかなら異常とする。
  - `name` が空文字/NULL、または `amount` が NULL。
  - OCR から抽出値と完全一致する box が特定できない。
  - 値 box とラベル box の y 中心差が `DEFAULT_Y_RATIO (0.25) * doc y-span` を超える。
- ラベルは `name` = `様` / `氏名`、`amount` = `合計`。OCR テキストがラベルを含む場合に
  認識し、実データ常见的 `学様` / `保険合計` / `領収額合計` も対象とする。
- doc y-span = OCR 全 box の max 下辺 y - min 上辺 y。絶対 px ではなく比率を使うため、
  画像解像度に依存しない。回転 box は全頂点の min/max y を使う。
- ラベルが OCR にない場合は y 座標乖離を判定不能として異常扱いしない。
- 同じ値が複数回現れる場合は、ラベルと値が近い組が存在すれば正常と判定する。

## 参照条件

- `ReceiptProcessingService.process()` の normalize 直後（出力 write 前）で判定する。
- 異常なし、またはクリニック名を完全一致で `clinic_id` へ解決できない場合は表示しない。
- `clinic_id` に `template_history` が存在しない場合も表示しない。`version >= 1` かつ
  `coords_corrections` が空でない有効な JSON の最新行だけを採用する。
- 最新行が version 0 / coords 空・NULL・不正 JSON の場合、古い版へフォールバックせず表示しない。
- 履歴参照とクリニック名参照は `mode=ro` 接続を使用する。存在しない DB パスは作成せず、
  参照不能として扱う。接続には `PRAGMA query_only=ON` を併用する。

## スコープ

本 Issue は表示（ログ出力）のみ。

- structured data の値は書き換えない。
- `templates.coords_corrections` も更新しない。
- 複数 box に分割された値の同定、テンプレート学習済み y オフセット基準、date anchor の
  削除・変更、coords の置換は対象外。実際の比較表示・置換は次回 Issue で行う。
