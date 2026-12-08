# Issue #75: template_history 補正計算・承認・DB反映（実装計画）

## Goal（1 文）

CLI / Web が共有できる「template_history 由来の補正計算・承認判定・DB 反映」の共通サービス層を実装し、
**明示承認時のみ** `templates.coords_corrections` を単一トランザクションで安全に更新する永続化境界を確立する。

## 現状（コンテキスト）

- Issue #64 が実装済み：`app/services/template_history_reference.py` の
  `TemplateHistoryReferenceChecker.check()` が、structured data の `name`/`amount` の y 座標異常を判定し、
  異常あり＆クリニック一致＆履歴ありのとき最新 `template_history.coords_corrections` を**表示のみ**（DB 書換なし）で返す。
  - 呼び出しは `finalize_after_structured()`（CLI `ImageProcessingService` と Watcher `ReceiptProcessor` の両経路で共通）の末尾。
- `app/db.py` に read-only ヘルパ済み：
  - `get_latest_template_history_by_clinic(db_path, clinic_id)` → 最新履歴（version>=1 かつ coords 非空のみ）。
    `coord_basis` は**返さない**（template_history は coord_basis 列を持たない）。
  - `get_latest_template_by_clinic(db_path, clinic_id)` → 最新テンプレート（`coord_basis` を含む）。
  - `upsert_template(...)` / `insert_template_history(...)` / `update_template_basis(...)`（原子性の見本）。
- 現行 `process_correction_feedback()`（`app/template_feedback.py`）は非原子的（upsert と history を別接続で行う）。
  対照に `update_template_basis()` は単一 `with conn` で参照→history 挿入→UPDATE する原子的な見本。
- `templates.coords_corrections` は field→box マップ（`name`/`amount` 等、単一/複数 box 両対応）。
  生 OCR から coords で値を読む既存関数 `app/coord_search.py::search_fields_by_proximity(entries, field_box_map, threshold)`。
  - READ 系は `VALUE_READ_PROXIMITY=50.0`、LEARN 系は `TEMPLATE_LEARN_PROXIMITY=20.0`（名前付き定数。
    **参照・補正読み取りには 50 を使う**。20 は Web feedback の書込み用）。
- `app/normalization.py`：`normalize_text()` / `parse_amount()` があり、表記差（カンマ/円/様）を吸収する。
- ADR 001：座標基準は **topmost/leftmost が正**。date anchor 前提の提案・date 変換は行わない。
  テンプレートが topmost と確認できない場合は承認・反映を行わない。
- DB schema（`docs/schema.sql`）：
  - `templates(id, clinic_id, version, coords_corrections, coord_basis NOT NULL DEFAULT 'topmost', created_at)`
  - `template_history(id, template_id, clinic_id, version, coords_corrections, changed_fields, change_reason DEFAULT 'user_correction', receipt_id, created_at)`
- テスト実行は `uv run pytest ...`（`.python-version`=3.11 で plain `python` 不可）。新規テストファイル追跡は
  `git status --short <file>` で `??` なら `git add <file>`、`ignored` なら `git add -f <file>`（`.gitignore` の `test_*.py` に注意）。

## 設計方針 / アーキテクチャ

補正計算・承認・反映を **共有サービス層** に置き、CLI / Web が同じ判定・表示内容・反映処理を使う。DB 更新は単一トランザクション。

```
構造:
  補正計算 (差分)  ... CorrectionProposalService.compute_corrections()      … 純関数, ocr_json+structured+history → diff
  候補生成        ... CorrectionProposalService.build_proposal()            … 異常判定 + topmost guard + diff → proposal | None
  承認反映        ... CorrectionProposalService.approve()  → db.apply_approved_correction()   … 単一トランザクション (topmost guard 含む)
```

### 決めたポイント

| 観点 | 決定 |
|------|------|
| 補正値の算出 | history の `coords_corrections` の box（`name`/`amount`）で `search_fields_by_proximity(..., VALUE_READ_PROXIMITY)` を OCR entries に適用して読む（#64 参照判定の履歴 coords を使う）。`様` 除去・複数 box 連結は `search_fields_by_proximity` が既に処理。 |
| 差分判定 | `name` は `normalize_text`、`amount` は `parse_amount` で正規化して比較。抽出値が None または現値と同一ならそのフィールドは補正対象に**しない**。 |
| 補正候補なし | 履歴なし / 対象不一致 / 異常なし（#64 判定が None）/ 差分なし → **proposal は None**（承認対象を作らない）。 |
| topmost ガード | `get_latest_template_by_clinic().coord_basis` が `'topmost'` でない（`'date'` または None/不明）場合は **補正提案を作らず、DB を変更しない**。ガードは build 時と **db 関数内の両方**で行う（二重防御）。 |
| 承認時 DB | `apply_approved_correction(db_path, clinic_id, approved_coords, changed_fields, reason, receipt_id)` を **単一 `with conn`** で実行：①現テンプレ参照（id/version/coords/basis）→ ②basis!=topmost なら中断（False）→ ③現 coords を template_history にスナップショット挿入 → ④templates を approved_coords と version+1 で UPDATE。**承認元の template_history 行は変更・削除しない**。 |
| structured data 永続化（固定する決定・**承認時は変更**） | **承認（「はい」選択）時に既存の structured data（`*-structured_data.json` と `receipts.normalized_json`）の diff フィールド（name / amount）を補正後値へ更新する**。反映対象は ①`templates.coords_corrections`（将来の他レシート抽出用）+ ②承認した受信レシートの structured data、の両方。②は既存の receipt 更新経路（`db.add_correction` 相当：`receipts.normalized_json` + `corrections` 行の更新、必要なら `ReceiptUpdater.update_receipt`）を使い、**`process_input_json()` を再実行しない**（receipt 二重登録禁止）。`update_receipt_ocr_json_by_source` は ocr_json（raw box）更新用であり structured 値は更新できないため使わない。テストで「承認時のみ structured data が補正後値へ変化し、拒否/キャンセル/差分なし/非topmostでは不変、receipt 行数は常に不変」を固定。 |
| 実行タイミング | 本 Issue は共有サービス層 = DB 反映境界。CLI/Web UI の対話・HTTP は親 Issue #74 の別 PR で実装。本 Issue のテストはサービス層 API と DB 原子性を対象とする。 |

### date anchor / 重複登録の扱い

- date anchor を新規に依存・拡張しない。date/topmost 変換・`shift_template_to_date_basis` は呼ばない。
  既存 date コードの削除もしない（ADR 001 の段階廃止方針）。
- `process_input_json()` は呼ばない。承認時の structured data 書き換えは既存の receipt 更新経路（`db.add_correction` 相当 / `ReceiptUpdater.update_receipt`）を使う。`update_receipt_ocr_json_by_source` は ocr_json（raw box）用であり structured 値の更新には使わない。

## ファイル変更一覧

| ファイル | 変更 |
|----------|------|
| `app/db.py` | 追加: `apply_approved_correction(...)`（原子的・topmost guard） |
| `app/services/correction_proposal_service.py` | 新規: `CorrectionProposalService`（計算 / build / approve） |
| `tests/test_correction_proposal_service.py` | 新規: サービス層テスト |
| `tests/test_db.py` | 追加: `apply_approved_correction` のテスト |
| `tasks/issue_75/plan.md` / `tasks.md` | 本内容を分割保存（task T0） |
| `specs/template-history-correction-approval-spec.md` | 実装後の仕様書（task T5・任意） |
| `.hermes/rules/template-history-reference.md` | 補正反映の節を追記（task T5・任意） |

## 受け入れ条件 → テスト対応

| 受け入れ条件 | テスト |
|--------------|--------|
| CLI/Web 共有の補正結果と承認・反映サービス | `test_correction_proposal_service.py` のクラス・API |
| 差分のある name/amount だけが補正案に含まれる | diff テスト（name のみ / amount のみ / 両方 / 差分なし None） |
| 履歴なし・対象不一致・差分なし・拒否・キャンセル・座標基準不明/非topmost で DB 不変更 | each で「承認しない限り DB 不変」を assert（build 後 & approve 呼ばない状態） |
| 承認時はトランザクションで原子的、元履歴保持 | `apply_approved_correction` テスト（成功時 templates+新 history、元 history 行は同一 rowid/coords を保持） |
| 承認後の structured data の扱いと重複登録防止 | 承認時のみ structured data（name/amount の diff フィールド）が補正後値へ更新される / 拒否・キャンセル・差分なしでは不変。receipt 行数は常に不変 + `process_input_json` を呼ばない mock 検証 |
| 適用先は topmost のみ | `coord_basis='date'` / None テンプレで build=None かつ db 関数が False を返す |

## リスク・トレードオフ・未確定事項

- **補正後値の「正しさ」は保証されない**: 履歴 coords で近傍読取した値が誤っていた場合も承認時に反映される。UI 承認が正しさの担保。共有サービスは「計算→反映」を助けるが値の正誤は判定しない。
- **同一 receipt の structured data 反映は approve() の責務（承認時のみ）**: 承認時、diff フィールドの補正後値を既存更新経路（`db.add_correction` 相当 / `ReceiptUpdater.update_receipt`）で受信レシートの structured data へ反映する。ファイル（`*-structured_data.json`）と `receipts.normalized_json` の両方の整合に注意（同一値を両方へ）。UI レイヤが「どの値に変えるか」を決めるのではなく、本サービスが計算済みの補正後値を適用する。値の正しさの最終判断は UI 承認が担う。
- **`search_fields_by_proximity` の閾値**: READ 系の意味で `VALUE_READ_PROXIMITY=50` を使用。LEARN の 20 と混同しない。
- **coord_basis None のレガシー行**: schema は `NOT NULL DEFAULT 'topmost'` だが、防御として db 関数は `(row["coord_basis"] or "topmost")` で None を topmost 扱いする。build 側は `basis != "topmost"` で None を弾くため「不明」は提案されない。この差は意図的（build=安全側で提案せず、db=行の明示 topmost のみ反映）。
- **テストコピペの前提**: tasks.md 内のコピペテストは fixture 実態に合わせて赤→緑で修正する。期待 pass 数は実装着手時に `uv run pytest -q` で実測した baseline を基準に再集計する。

## Issue #74 / #75 の矛盾（訂正）箇所

この Issue の見直しで判明した #74（親 Issue）と #75 の相違・矛盾を以下に整理する。
**実装時に #75 を正とし、#74 の文言はこの通りに訂正する前提とすること。**

| # | 矛盾 / 曖昧 | #74 の記述 | #75 の記述 | 訂正（採用） |
|---|------------|-----------|-----------|--------------|
| 1 | structured data の変更対象 | 処理フロー 5「はいの場合のみ、承認済みの履歴座標を templates.coords_corrections に反映する」＝ templates のみ。処理フロー 6「いいえの場合 structured data と templates のいずれも変更しない」＝ structured data が変更対象に含まれる含み | スコープ「承認後の structured data の永続化有無と内容を明示し、その決定をテストで固定する」＝ 変更可否を未確定 | **承認時は受信レシートの structured data（name/amount）を補正後値へ更新する**（本 plan）。「いいえ/拒否/キャンセル」では structured data も不変。 |
| 2 | structured data 更新の経路 | 共通実装要件「process_input_json() の再実行による receipt 二重登録は禁止し、必要な同期は既存更新経路を使う」 | 同文言（既存更新経路を明示しない） | 既存更新経路 = `db.add_correction` 相当（`normalized_json` + `corrections` 行）と `ReceiptUpdater.update_receipt`。**`update_receipt_ocr_json_by_source` は ocr_json（raw box）用なので structured 更新には使わない**（#74/#75 はこの違いを明記しておらず曖昧）。 |
| 3 | 承認反映の原子性の対象 | 共通実装要件「DB 書き換えは単一トランザクションで行い、templates 更新と履歴スナップショット更新を原子的にすること」 | スコープ「承認時は対象クリニックの templates.coords_corrections を単一トランザクションで更新し、必要な履歴スナップショットを原子的に記録する」 | templates + 履歴スナップショットは同一トランザクション（`apply_approved_correction`）。structured data（②）は別経路（既存更新）で適用。 |
| 4 | 適用スコープ境界 | 共通実装要件で「CLI / Web が同じ判定・表示内容・反映処理」を求める が UI 実装は別 PR | スコープは共有サービス層（計算・承認・DB反映）のみ | 本 Issue は共有サービス層（`CorrectionProposalService` + db）を実装。CLI 承認 UI / Web 承認 UI は親 Issue #74 の別 PR（#75 スコープ外）。 |

※ 「矛盾がある」わけではなく「#74 は未確定のまま残し、#75 が固定すべき」箇所が 1, 2 と実質同じである。本 plan では 1, 2 を明示的に固定した。
※ `tasks/issue_75/plan.md` / `tasks.md` は上記訂正を反映済み（本節追加）である。
