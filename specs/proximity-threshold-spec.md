---
title: proximity-threshold-spec
created: 2026-12-03
updated: 2026-12-03
---

# proximity 閾値の目的別定数・epsilon 許容・Web 書き込みスコープ仕様 (Issue #66/#67)

## 背景

proximity 検索の閾値が処理経路で異なり（CLI 読み取り 50px / Web 学習 20px）、
黙示デフォルト依存と float 厳密比較による境界 miss があった。

- Issue #66: Web feedback(20px) と CLI(50px) の proximity 閾値・書き込みスコープの不整合を整理する。
- Issue #67: proximity 判定の浮動小数点境界で候補を誤って落とす（miss）ことを防ぐ。

## 閾値の定義（app/coord_search.py）

| 定数 | 値 | 用途 |
|------|-----|------|
| `VALUE_READ_PROXIMITY` | 50.0 | 値読み取り: CLI 前方補正 / layout マッチ / date anchor / clinic 候補選択 (Step0) |
| `TEMPLATE_LEARN_PROXIMITY` | 20.0 | テンプレート学習: Web feedback の coords_corrections 書き込み |
| `PROXIMITY_EPSILON` | 1e-6 | 浮動小数点境界の許容。判定は `distance <= threshold + PROXIMITY_EPSILON` |

- 各呼び出し経路は関数デフォルトに依存せず、目的別定数を明示して渡す。
- `structural_parser.DEFAULT_PROXIMITY_THRESHOLD` は `VALUE_READ_PROXIMITY` の参照（値 50.0 不変）。
- `match_template_by_layout` の `proximity_threshold` デフォルトは `VALUE_READ_PROXIMITY`。
- `search_by_proximity` / `search_by_proximity_multi` / `search_fields_by_proximity` の
  デフォルトは `TEMPLATE_LEARN_PROXIMITY`（従来値 20.0 と同一）。

## Web feedback の書き込みスコープ

- `_resolve_coord_results` の proximity はユーザー修正対象フィールド (`field_queries`) に限定して
  `coord_results` へ書き込む。未修正フィールドの coords は書き換えない（別行 box による
  テンプレート汚染と CLI 前方補正への波及を防止）。
- テキスト検索戦略が先に解決済みのフィールドは proximity で上書きしない（従来どおり）。

## epsilon 適用箇所

- `search_by_proximity` の採用判定（coord_search.py）
- `select_clinic_by_template` の候補採用判定（structural_parser.py, Issue #65 Step0）
- `resolve_date_anchor` topmost 分岐の within 判定・date 分岐の out-of-threshold カウント（date_anchor.py）

## 受け入れ条件との対応

- [x] 関数デフォルトに依存せず各経路が意図した閾値を明示
- [x] Web feedback で未修正フィールドの coords が書き換わらない
- [x] `test_proximity_threshold_default`（== 50.0）と `test_process_feedback_multi_line_reject` を維持

## 検証結果（2026-12-03 実測）

| 対象 | 結果 |
|------|------|
| `tests/test_coord_search.py` | 48 passed |
| `tests/test_structural_parser.py` | 26 passed |
| `tests/test_coordinate_service.py` | 5 passed |
| `tests/test_date_anchor.py` + `branches` + `coverage` | 70 passed |
| 全件 `uv run pytest -q` | 487 passed, 0 failed |

## 変更ファイル

| ファイル | 種別 | 内容 |
|---------|------|------|
| `app/coord_search.py` | 変更 | 目的別定数追加・既定値参照化・採用判定に epsilon |
| `app/structural_parser.py` | 変更 | `DEFAULT_PROXIMITY_THRESHOLD` の参照化・Step0 に epsilon |
| `app/date_anchor.py` | 変更 | topmost/date 分岐の境界判定に epsilon |
| `app/services/ocr_coordinate_service.py` | 変更 | 閾値明示・proximity 書き込みを修正対象フィールドに限定 |
| `tests/test_coord_search.py` | 変更 | 境界 epsilon・定数テスト |
| `tests/test_structural_parser.py` | 変更 | Step0 境界 epsilon テスト |
| `tests/test_date_anchor.py` | 変更 | topmost 境界 epsilon テスト |
| `tests/test_coordinate_service.py` | 変更 | 未修正フィールド非上書きテスト |

## 次の Issue

- PR #69 レビュー指摘 6 の根本対策（Step0 のレイアウト非依存化による clinic 抽出率低下）は
  Issue #70 として起票済み。本仕様では扱わない。
