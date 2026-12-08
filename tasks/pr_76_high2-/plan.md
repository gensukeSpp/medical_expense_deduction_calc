# PR #76 レビュー 高優先指摘対応（[高-1]/[高-2]/[高-3]/他）

## Goal（1 文）
PR #76（Issue #75 実装）のレビューで指摘された高優先事項のうち、コード修正を要する [高-2]（coord_basis NULL を topmost 扱いしない）と [高-3]（approve の ①templates と ②receipts を単一トランザクション化、ファイル失敗を戻り値で区別）を実装し、併せて [中-4]/[中-5]/[低-6] を対処する。[高-1]（Issue 校正）は前ターンで GitHub Issue #75 本文に反映済み。

## 現状
- `app/services/correction_proposal_service.py` と `app/db.py::apply_approved_correction` は PR #76 で実装・コミット済み（`git log` abfe3d2〜）。
- 全テスト 528 passed（PR 時実測）、対象 3 ファイル 74 passed（今回実測）。
- [高-2]: db.py:755 `(row["coord_basis"] or "topmost") != "topmost"` が NULL を topmost 扱い。
- [高-3]: approve() が ①apply_approved_correction（独立 Tx）→ ②add_correction（field 毎に別接続・別 commit）→ ③_apply_structured_file（失敗は警告のみ・True 維持）の順で、部分反映が起こる。
- [中-4]: `_load_history` は呼び出し無し（デッドコード）。テストは `df_check` 注入を使い `db_load_history`/`_load_history` に依存しない。
- [中-5]: `compute_corrections` が coords 型不正を無言で `{}` に。
- [低-6]: approve の f-string に補間なし。

## 設計方針
- db.py に `apply_approved_correction_with_receipt(db_path, clinic_id, approved_coords, changed_fields, history_reason, receipt_id, structured_updates)` を新設し、①templates+history と ②receipts(normalized_json+corrections 行) を**同一 `with conn`** で適用。`apply_approved_correction` は `structured_updates=None` で呼ぶ薄いラッパーに統一（既存呼び出し・テスト互換）。
- topmost ガードは `row["coord_basis"] != "topmost"`（NULL は反映しない、[高-2]）。
- approve() は with_receipt 一発で DB 反映し、structured_data.json ファイル失敗時は False を返す（[高-3]，DB 反映済みをログで明示）。
- _load_history / db_load_history 引数を削除（[中-4]、YAGNI＋テスト非依存）。compute_corrections の型不正に debug ログ（[中-5]）。補間の無い f-string を除去（[低-6]）。

## ファイル変更一覧
| ファイル | 変更 |
|----------|------|
| `app/db.py` | `apply_approved_correction` を with_receipt の薄いラッパー化 + NULL ガード修正 + `apply_approved_correction_with_receipt` 新設 |
| `app/services/correction_proposal_service.py` | approve() を with_receipt 使用に書き換え、_load_history/db_load_history 削除、type warning debug ログ、f-string 修正 |
| `tests/test_db.py` | NULL basis 拒否テスト追記、with_receipt の成功/失敗系テスト |
| `tests/test_correction_proposal_service.py` | approve 失敗時（file / add 例外）テスト追記、既存 approve テストの expect 調整 |

## 受け入れ条件 → テスト
| 条件 | テスト |
|------|--------|
| NULL（基準不明）は反映しない | `test_apply_approved_correction_rejects_null_basis` |
| ①templates と ②receipts が単一 Tx（部分反映なし） | with_receipt 成功で templates+history+receipts 同時反映 / 失敗（None）で全部不変 |
| ファイル反映失敗が戻り値で区別される | approve で structured ファイル欠損時 False（既存 noop テストで担保）+ 書込失敗 mock テスト |
| デッドコード除去（_load_history / db_load_history） | import されない（grep で確認） |
| 型不正の通知 | compute_corrections に debug ログ追加（単体で spec 確認） |

## リスク
- with_receipt 化で既存 `apply_approved_correction` の意味（templates のみ）が変わる。既存 db テストがラッパー互換を維持することを確認する。
- approve の戻り値変更（file 失敗 False）で UI 層（未実装）は仕様変更の影響を受けるが、本 Issue はサービス層まで。
