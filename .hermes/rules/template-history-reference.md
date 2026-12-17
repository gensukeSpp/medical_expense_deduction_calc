# template_history 参照判定（Issue #64）

structured data の `name` / `amount` 抽出値が壊れている可能性を OCR box の y 座標で判定し、
基準に適合した場合に限り、参照判定結果（clinic / clinic_id / anomalies / version）をログへ表示する。
※ Issue #77（2026-12-10 ユーザーフィードバック）により `coords_corrections`（生 box 座標）
のログ表示は廃止した。補正前後の値の表示は #77 の CLI 承認 UI（before -> after）が担う。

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

## #75 補正反映（approve / apply_approved_correction）

「次回 Issue」として Issue #75 が補正計算・承認・DB反映の共有サービス層を実装した。
参照判定（本ファイル上部）は表示のみのまま据え置き、承認経路だけが追加された。

- サービス: `app/services/correction_proposal_service.py::CorrectionProposalService`
  - `compute_corrections(ocr_entries, structured, history)` — 純関数。履歴 coords の
    name/amount box を `search_fields_by_proximity(..., VALUE_READ_PROXIMITY=50)` で
    読み、現値（name=`normalize_text` / amount=`parse_amount`）と比較して
    **差分のあるフィールドだけ** `{"field": {"before": 現値, "after": 補正後値}}` で返す。
  - `build_proposal(ocr_entries, structured, db_path)` — #64 判定（df_check、history or
    None）→ クリニック名→ID（read-only）→ topmost ガード（`coord_basis != "topmost"`
    は `"date"` / None=不明含め弾く）→ 差分計算。DB は書換えない。条件不一致は None。
  - `approve(proposal, db_path)` — UI 層が `receipt_id` / `structured_data_path` を設定
    して呼ぶ。**明示承認時のみ**反映する。
- DB: `app/db.py::apply_approved_correction()` — 単一トランザクションで
  ①最新テンプレ参照 → ②非 topmost なら中断（False・無変更）→ ③承認前 coords を
  `template_history` にスナップショット挿入（`change_reason="template_history_approval"`、
  承認 receipt を `receipt_id` に記録）→ ④templates を approved_coords + version+1 で
  UPDATE。**承認元の template_history 行は変更・削除しない。**
- structured data（承認時のみ・既存経路）: `add_correction()` で
  `receipts.normalized_json` + `corrections` 行、`*-structured_data.json` は
  `_apply_structured_file()`（write_json_atomic）。`process_input_json()` の再実行
  （receipt 二重登録）は禁止。`update_receipt_ocr_json_by_source` は ocr_json 用なので
  structured 更新に使わない。`ReceiptUpdater.update_receipt` も使わない（テンプレート
  学習（coord feedback）まで回るため。承認反映は学習ではなく適用）。
- no-op（False・DB 不変）: proposal 無効 / receipt_id・structured_data_path 欠落 /
  receipt 行不在 / structured ファイル不在 / templates 未学習・非 topmost。
  ①が False のとき②も更新しない（連動）。
- 詳細仕様: `specs/template-history-correction-approval-spec.md`。
  CLI/Web UI の対話・HTTP は親 Issue #74（別 PR）。

## #79 Web 承認 UI / API（CorrectionApprovalService）

Issue #79 で Web 経路が追加された。共有 `CorrectionProposalService`（#75）を Web から
利用するオーケストレーター `app/services/correction_approval_service.py` を新設し、
route（`app/web/server.py`）は薄い境界（ガード → サービス呼出 → 例外の HTTPException 化 →
断片返却）のみ。CLI 承認 UI（#77）は `on_processed` 注入方式で Web に発火しないため、
Web 承認は fetch/HTTP の独立経路。

- **表示位置**: トップページ（`/`・index.html）の「表示名」一覧の直上 `#correction-region`
  （corrections.html 断片の include）。`/list` には置かない。
- **トリガー**: 「読み込む」（POST /images）連動・一件ずつ。/images はコピーのみで処理は
  watch 非同期 → 補正案は処理完了＋ポーリング reload（structured_count 増加検知）後に現れる。
- **探索スコープ**: 描画時に保留中の全補正案を計算・表示（month スコープなし・状態なし・
  restart 安全）。差分のある name/amount のみ表示。候補なし・差分なし・履歴なし・非 topmost は
  共有 build_proposal が None → カード非表示。
- **承認は明示 POST のみ**: `POST /corrections/{file_stem}/approve`。proposal 本体は
  サーバー側で再構築する（クライアントから approved_coords 等を受け取らない = 改ざん防止）。
  反映は #75 の `approve` に一任（templates + structured + 履歴スナップショットを単一 Tx・
  process_input_json 再実行なし）。表示・再描画だけでは承認にならない。
- **拒否は DB 不変**: `POST /corrections/{file_stem}/reject`。共有 approve を呼ばず
  in-memory 記録（`_REJECTED`・キー=file_stem）でカードを非表示にする。restart で記録は消える
  （CLI #77 `_DECIDED` と同一挙動・永続化は対象外）。
- **fetch 基**: トップページは htmx を読まない。イベント委譲で fetch POST し、応答断片を
  `#correction-region` の innerHTML に置換。`/list` の htmx は触らない。
- **失敗経路マッピング**: db_path None → 503 / 候補なし・不正参照・receipt 不在 → 404 /
  controller busy（scan 処理中・処理待ち）→ 409 / file_stem 不正（空・`/`・`\`・`..`）→ 400
  （`_is_safe_file_stem`）。承認済み receipts は差分なしのため再 approve は 404（= 既に反映）。
- 詳細仕様: `specs/template-history-web-approval-spec.md`。
