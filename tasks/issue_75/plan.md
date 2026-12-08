# Issue #75: template_history 補正計算・承認・DB反映（実装計画）

## Goal（1 文）

CLI / Web が共有できる「template_history 由来の補正計算・承認判定・DB 反映」の共通サービス層を実装し、
**明示承認時のみ** ①`templates.coords_corrections`（単一トランザクションで更新・履歴スナップショット記録）と
②受信レシートの structured data（diff フィールド）を安全に永続化する永続化境界を確立する。
（②の追加と「templates 更新必要」の確定は PR #76 レビュー [高-1] を経て Issue #75 本文に反映済み）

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
| topmost ガード | `get_latest_template_by_clinic().coord_basis` が `'topmost'` と一致しない（`'date'` または None/不明）場合は **補正提案を作らず、DB を変更しない**。ガードは build 時と **db 関数内の両方**で行う（二重防御）。**NULL（基準不明）も topmost 扱いしない**（PR #76 レビュー [高-2] 反映）。 |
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
| `app/db.py` | 追加: `apply_approved_correction_with_receipt(...)`（原子的・topmost guard・①templates ②receipts を単一トランザクション化）。※ PR #76 レビュー [高-3] で approve を単一トランザクションにするため、templates 専用版は必要なら with_receipt 版へ統合 |
| `app/services/correction_proposal_service.py` | 新規: `CorrectionProposalService`（計算 / build / approve） |
| `tests/test_correction_proposal_service.py` | 新規: サービス層テスト |
| `tests/test_db.py` | 追加: `apply_approved_correction_with_receipt` のテスト（含: NULL basis 拒否・高-2） |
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
- **coord_basis None / 不明は反映しない（[高-2] 反映）**: schema は `NOT NULL DEFAULT 'topmost'` だが、防御的に db 関数も `row["coord_basis"] != "topmost"` で None を反映対象外とし、テストで固定する（Issue 受け入れ条件「座標基準不明/非topmost では DB 変更なし」に整合）。build / db の両層で None を topmost 扱いしない（二重防御を実際に担保）。
- **テストコピペの前提**: tasks.md 内のコピペテストは fixture 実態に合わせて赤→緑で修正する。期待 pass 数は実装着手時に `uv run pytest -q` で実測した baseline を基準に再集計する。

## Issue #74 / #75 の矛盾（訂正）箇所

この Issue の見直しで判明した #74（親 Issue）と #75 の相違・矛盾を以下に整理する。
**実装時に #75 を正とし、#74 の文言はこの通りに訂正する前提とすること。**

| # | 矛盾 / 曖昧 | #74 の記述 | 校正後 #75 / 採用 | 備考 |
|---|------------|-----------|-------------------|------|
| 1 | templates 更新の要否 | 処理フロー 5「はいの場合のみ、承認済みの履歴座標を templates.coords_corrections に反映する」＝ templates 更新あり。受け入れ条件「承認時の更新はトランザクションで原子的」 | **templates 更新を必要と確定**（2026-12-08 Issue 校正で取り消し線を解除）。承認時は ①templates.coords_corrections + 履歴スナップショット（単一トランザクション）と ②structured data の両方を反映。 | PR #76 レビュー [高-1] の結論。templates 更新を削らず両対応とする。 |
| 2 | structured data の変更対象 | 処理フロー 6「いいえの場合 structured data と templates のいずれも変更しない」＝ structured data が変更対象に含まれる含み | **承認時は受信レシートの structured data（name/amount）を補正後値へ更新**。「いいえ/拒否/キャンセル」では structured data も不変。 | 決定 #75 スコープ「承認時は structured data も補正後値へ更新」を反映。 |
| 3 | structured data 更新の経路 | 共通実装要件「必要 な同期は既存更新経路を使う」 | 既存更新経路 = `db.add_correction` 相当（`normalized_json` + `corrections` 行）。**`update_receipt_ocr_json_by_source` は ocr_json（raw box）用なので structured 更新には使わない**。 | 決定 #75 スコープ「db.add_correction 相当に特定」を反映。 |
| 4 | 承認反映の原子性の対象 | 共通実装要件「DB 書き換えは単一トランザクションで行い、templates 更新と履歴スナップショット更新を原子的にすること」 | templates + 履歴スナップショットは同一トランザクション（`apply_approved_correction`）。structured data（②）は既存経路で適用。 | 高-3（approve の非原子的部分反映）は実装時の対応課題。 |
| 5 | 適用スコープ境界 | 共通実装要件で「CLI / Web が同じ判定・表示内容・反映処理」を求める が UI 実装は別 PR | 本 Issue は共有サービス層（`CorrectionProposalService` + db）のみ。CLI 承認 UI / Web 承認 UI は親 Issue #74 の別 PR。 | 不変。 |

※ 2026-12-08: PR #76 レビュー [高-1] により「templates 更新必要」を確定し、Issue #75 本文を校正した。
  本 plan はこの決定に従う（templates 更新を削る案は不採用）。
※ レビュー同時指摘（本 plan で扱う範囲）:
  - **高-2**: db 層の topmost ガードを `(row["coord_basis"] or "topmost") != "topmost"` から
    `row["coord_basis"] != "topmost"` に変更し、NULL（基準不明）を反映せずテストで固定する（Issue 受け入れ条件に整合）。
  - **高-3**: approve() の ①templates 更新と ②structured 更新を同一トランザクションにまとめる（または失敗時の戻り値を固定）。部分反映を防ぐ。
  - **中-4 / 中-5 / 低-6 / 低-7**: `_load_history` のデッドコード、型不正の無言空結果、補間なし f-string、PR 本文不備。実装時に低〜中優先で対応。

## PR #76 レビュー反映（2026-12-08）※本節は Issue / plan / tasks の校正記録

- **[高-1] 解決済み**: Issue #75 本文を校正（templates 更新必要を確定・取り消し線解除）。plan/tasks は元から
  templates 更新前提のため実装内容は一致（本節を追加）。
- **[高-2] 対応含む**: tasks.md T1 の `apply_approved_correction` 実装に「NULL を topmost 扱いしない」ガードへ修正する
  旨を反映すること（下記「実装時の整合」参照）。
- **[高-3] 対応含む**: tasks.md T4 の approve に「①と②を同一トランザクション or 失敗時戻り値固定」を反映すること。
- **残対応（高-2 / 高-3 / 中-4 / 中-5 / 低-6 / 低-7）**: 実装フェーズで tasks.md の該当タスクに組み込み済みか確認する。
