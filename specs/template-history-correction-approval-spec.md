---
created: 2026-12-08
updated: 2026-12-08
---

# template_history 補正計算・承認・DB反映 仕様（Issue #75）

## 背景

Issue #64 が `template_history` 参照判定を「表示のみ」で実装した。本 Issue はその上で、
CLI / Web が共有できる「補正計算・承認判定・DB 反映」の共通サービス層を確立する。
**明示承認時のみ** `templates.coords_corrections` を単一トランザクションで更新する
永続化境界がスコープ。CLI/Web UI の対話・HTTP は親 Issue #74 の別 PR で実装する。

## アーキテクチャ

```
構造:
  補正計算 (差分)  ... CorrectionProposalService.compute_corrections()   … 純関数
  候補生成        ... CorrectionProposalService.build_proposal()         … 異常判定 + topmost guard + diff
  承認反映        ... CorrectionProposalService.approve()                … DB 更新のオーケストレーション
                    └─ app.db.apply_approved_correction_with_receipt()   … ①templates + ②receipts を単一 Tx (topmost guard)
                    │    └─ _apply_corrections_to_receipt()              … receipts.normalized_json + corrections 行
                    ├─ app.db.apply_approved_correction()                … 構造更新を伴わない薄いラッパー
                    └─ _apply_structured_file()                          … *-structured_data.json 原子書き込み（DB 外・別 step）
```

呼び出し経路:

1. `build_proposal(ocr_entries, structured, db_path)` — DB は一切書換えない。
   `df_check`（既定: #64 の `TemplateHistoryReferenceChecker.check`、history or None を返す）
   → クリニック名→ID（read-only、INSERT しない）→ `coord_basis` 判定 → 差分計算 → proposal。
2. UI 層（#74）が proposal を提示し、承認なら `proposal["receipt_id"]` と
   `proposal["structured_data_path"]` を設定して `approve(proposal, db_path)` を呼ぶ。
   拒否・キャンセルの場合は `approve` を呼ばない（DB 不変）。

## 補正計算（compute_corrections）

- 履歴 `coords_corrections` の name / amount box を OCR entries に
  `search_fields_by_proximity(..., threshold=VALUE_READ_PROXIMITY)`（READ 系 50.0。
  LEARN 系の `TEMPLATE_LEARN_PROXIMITY=20.0` と混同しない）で適用して補正後値を読む。
- 比較は正規化してから行う:
  - `name`: `normalize_text()` で正規化して比較。`after` は OCR テキスト（str）。
  - `amount`: `parse_amount()` で数値比較。`after` は数値（int）。パース不能なら提案しない。
- 抽出値が None（近傍に box 一致なし・履歴 coords に box 無し）または現値と同一の
  フィールドは補正対象にしない。差分のあるフィールドだけ
  `{"field": {"before": 現値, "after": 補正後値}}` として返す。差分なしは空 dict。

## build_proposal のガード（いずれかに該当すれば None）

| ガード | 条件 | 結果 |
|--------|------|------|
| 入力欠落 | `db_path is None` または `structured` 空 | None |
| 異常なし / 履歴なし / 対象不一致 | `df_check`（#64 check 相当）が None | None |
| クリニック名なし | `structured.clinic` 空 | None |
| クリニック未登録 | 名→ID 解決が None（INSERT しない） | None |
| 非 topmost | `coord_basis != "topmost"`（`"date"` / None=不明を含む） | None |
| 差分なし | `compute_corrections` が空 | None |

topmost ガードは build 時と db 関数内の両方で行う（二重防御）。
**build / db の両層とも** `coord_basis != "topmost"` で厳密判定し、NULL（基準不明）を
topmost 扱いしない（PR #76 レビュー [高-2]。受け入れ条件「座標基準不明/非topmost では
DB を変更しない」に整合）。非対称はない。

## approve の反映対象と原子性

承認（`approve`）時のみ、次を反映する:

1. **templates.coords_corrections**（+ 履歴スナップショット）と
   **受信レシートの structured data**（diff フィールド）は、`db.apply_approved_correction_with_receipt()`
   が**単一 `with conn` トランザクション**でまとめて適用する（PR #76 レビュー [高-3] による部分反映防止）:
   ①最新テンプレ参照 → ②`coord_basis` が topmost でなければ中断（無変更・False）→
   ③承認前 coords を `template_history` にスナップショット挿入
   （`change_reason="template_history_approval"`、承認 receipt を `receipt_id` に記録）→
   ④templates を approved_coords と `version+1` で UPDATE →
   ⑤`receipt_id` と structured_updates があれば同一接続で `_apply_corrections_to_receipt()` を実行
   （`receipts.normalized_json` 更新 + `corrections` 行挿入。receipt 行未存在や after 欠如は
   ValueError を起こし、同一 Tx により ① もロールバック）。
   **承認元の template_history 行は変更・削除しない。**
2. **`*-structured_data.json` ファイル反映**は DB 外のため別ステップとする:
   `_apply_structured_file()`（読み込み→after 置換→`write_json_atomic`）。正常時はファイルと
   normalized_json が同じ値を保つ。**失敗時は approve が False を返す**（DB は既に commit 済み
   であることを戻り値で区別。部分反映のリスクを呼び出し側へ明示）。
   **`process_input_json()` は再実行しない**（receipt 二重登録禁止。mock の
   `assert_not_called` で固定）。`update_receipt_ocr_json_by_source` は ocr_json
   （raw box）更新用であり structured 値の更新には使わない。
   `ReceiptUpdater.update_receipt` はテンプレート学習（coord feedback）まで回るため
   使用しない（承認反映は学習ではなく適用）。

no-op（False・DB 不変）となる条件:

- proposal 空 / `clinic_id`・`approved_coords` 欠落
- `receipt_id` または `structured_data_path` 欠落
- `receipt_id` が指す receipt 行が存在しない（FK 安全・部分反映防止の事前検証）
- `structured_data_path` のファイルが存在しない（事前検証）
- `apply_approved_correction_with_receipt` が False（テンプレ未学習 / 非 topmost）
  — このとき structured data も更新しない（①と②は連動）
- ① ② 適用時の ValueError（receipt 行未存在 / structured update 不整合）— 全体ロールバック
- structured ファイル書き込みの失敗 — **approve は False を返す**（DB は更新済み）。
  ファイルのみ設定が無い場合も False（事前検証）。

※ `apply_approved_correction()`（templates のみ）は with_receipt の薄いラッパーとして後方互換に残す。

## 決定事項

| 決定 | 内容 |
|------|------|
| structured data の永続化 | **承認時のみ** diff フィールド（name/amount）を補正後値へ更新する。拒否・キャンセル・差分なし・非 topmost では不変（テストで固定） |
| 更新経路 | ①templates（+履歴）と ②receipts(normalized_json + corrections 行) は単一トランザクション（`apply_approved_correction_with_receipt`）。structured_data.json は DB 外・別 step（`_apply_structured_file`）。`process_input_json` 再実行による二重登録禁止 |
| 原子性の対象 | ①templates 更新 + 履歴スナップショット + ②receipts 更新を同一トランザクション（PR #76 [高-3]）。ファイル反映は DB 外（失敗を戻り値で区別） |
| 実行タイミング | 本 Issue は共有サービス層 = DB 反映境界まで。CLI/Web UI は #74 |
| date anchor | 新規に依存・拡張しない。date/topmost 変換・`shift_template_to_date_basis` は呼ばない（ADR 001） |
| 補正値の正しさ | 保証しない。履歴 coords での近傍読取値が誤っていても承認時に反映される。値の正誤の最終判断は UI 承認（#74）が担う |

## 受け入れ条件との対応

| 受け入れ条件 | 実装 / テスト |
|--------------|----------------|
| CLI/Web 共有の補正結果と承認・反映サービス | `CorrectionProposalService`（compute / build / approve）+ `app/services/correction_proposal_service.py` のクラス・API |
| 差分のある name/amount だけが補正案に含まれる | `test_compute_corrections_*`（name のみ / amount のみ / 両方 / 差分なし None / coords・値なし対象外） |
| 履歴なし・対象不一致・差分なし・拒否・キャンセル・座標基準不明/非topmost で DB 不変更 | `test_build_proposal_none_*` / `test_reject_leaves_db_unchanged`（build 後 & approve 呼ばない状態） |
| 承認時はトランザクションで原子的、元履歴保持 | `test_apply_approved_correction_with_receipt_atomic`（templates+新 history+receipts 同時反映）、`..._rolls_back_on_failure`（②失敗で①も巻き戻る）、元 history 行は同一 coords を保持 |
| 承認後の structured data の扱いと重複登録防止 | `test_approve_updates_templates_and_structured` / `test_approve_returns_false_when_structured_file_write_fails`（承認時のみ structured 変化、receipt 行数不変、file 失敗 False、`process_input_json` mock `assert_not_called`） |
| 適用先は topmost のみ | `coord_basis="date"` / None で build=None かつ db 関数 False |

## 検証

- `tests/test_correction_proposal_service.py`: サービス層（計算・提案・承認・no-op・二重登録防止・file 失敗 False）。
- `tests/test_db.py`: `apply_approved_correction_with_receipt`（原子的更新・非 topmost/NULL 拒否・テンプレ無し no-op・②失敗ロールバック）。
- 全テスト: `uv run pytest -q`（PR #76 時 528 passed。追加分は本対応で増加）。