# Issue #72: date anchor 使用箇所の網羅調査・分類（Feature B）

調査日: 2026-12-04
対象 ADR: `docs/adr/001_date-anchor-abandoned-topmost-maintained.md`（date anchor 断念・topmost 基準維持）

## 調査方法

`search_files` で以下の識別子を `app/` と `tests/` 全体から全件検索し、定義・呼び出し・条件分岐を列挙した。

- `date_anchor` / `coord_basis`
- `apply_date_anchor_normalization` / `apply_date_basis_force`
- `ANCHOR_UNRESOLVED`（理由定数群 `ANCHOR_OK` / `NO_DB` / `NO_DATE_OR_CLINIC` /
  `NO_TEMPLATE` / `NO_DATE_COORDS` / `NO_OCR_ENTRIES` / `NOT_NORMALIZED`）
- `_shift_correction_to_date_basis` / `shift_template_coords` / `shift_template_to_date_basis`
- `normalize_coordinates_by_anchor` / `find_date_candidates` / `resolve_date_anchor`
- `update_template_basis`

## 分類基準

ADR 001 の「急なリファクタはしない・段階的整理」と、Issue #72 の受理条件
「既存テスト green 維持」を両立するため、削除判定は次の 2 条件を**両方**満たす場合に限った。

1. 削除しても既存テストが green である（date-basis 動作を assert するテストが無い）
2. 他機能（#50 force 補完 / #51 date-basis 修正 / #42 手動切替 / #40 layout 除外 /
   coord_basis ガード）が依存しない

## 分類結果サマリ

| 分類 | 件数 | 判定 |
|------|------|------|
| 削除可能（安全） | 0 件 | 本 Issue での構造削除は**行わない** |
| 保留（理由あり） | 10 箇所 | date-basis 動作を assert する既存テストが green 要求／他機能が依存 |
| deprecated 化（温存） | 1 箇所 | `app/verify_date_anchor.py`（検証専用 CLI） |

**結論**: 现状で安全に削除できる構造的分岐は存在しない。Feature B の成果は
「調査 → 分類 → 残す理由の明文化」であり、コード削除は行わない。

## 保留箇所明细（残す理由＋次策）

| # | 場所 | 用途 | 残す理由 | 次策 |
|---|------|------|----------|--------|
| 1 | `app/services/image_processing_service.py:91-100` | CLI 経路で `apply_date_anchor_normalization` / `apply_date_basis_force` を呼び出し | `tests/test_image_processing_service.py` に anchor 呼び出し・force 発火・低Confidence スキップの assert がある（green 要求） | topmost 強化 Issue で「force 呼び出しは topmost 側再補正へ転用」する方針で再評価 |
| 2 | `app/services/receipt_processor.py:232-242` | Watcher 経路で同上 | `tests/test_receipt_processor.py::TestDateBasisForceIntegration` / `TestForceNotCalledForOtherAnchorReasons` が assert | 同上（両経路で対を保って整理する） |
| 3 | `app/date_anchor.py:92` `resolve_date_anchor()` | date 候補の解決（候補 0/1/複数時の曖昧判定） | `tests/test_date_anchor.py` / `test_date_anchor_branches.py` / `test_date_anchor_coverage.py` が多数 assert。`verify_date_anchor.py` からも使用 | deprecated 前提で温存。anchor 再提案時はまず本関数のテストを見直す |
| 4 | `app/date_anchor.py:247` `apply_date_anchor_normalization()` | anchor 解決成功時の raw 再正規化 + template の topmost→date 移行 | #1/#2 経由で使用。戻り値 `(bool, detail)` の契約が複数テストで固定されている | 同上 |
| 5 | `app/date_anchor.py:383` `apply_date_basis_force()` | anchor 解決不能（`ANCHOR_UNRESOLVED`）時の date 基準 template からの補完抽出 | `tests/test_date_anchor.py`（10 箇所超）が assert。Issue #50 の受入要件 | ADR 001 Decision 4 どおり「date anchor には採用しない」。topmost 側の再補正へ転用する候補として再評価 |
| 6 | `app/date_anchor.py:334-346` 内の `update_template_basis` 呼び出し | anchor 成功時の template 基底移行（topmost→date） | #4 に依存。`tests/test_migrations.py` が `update_template_basis` の永続化を assert | DB スキーマ（`coord_basis` 列）は残す方針（ADR Consequences） |
| 7 | `app/coord_normalizer.py:280` `shift_template_coords()` / `:310` `shift_template_to_date_basis()` | template 座標の基底シフト | `app/template_feedback.py:169`（Issue #51 の date 基準修正）と `app/services/template_admin_service.py:70`（Issue #42 手動切替）が使用。`tests/test_coord_normalizer.py` も assert | Issue #51 の date-basis 修正経路が依存するため保留。手動切替 UI 撤去 Issue 実施時に一部分削除可能 |
| 8 | `app/coord_normalizer.py` `normalize_coordinates_by_anchor()` | anchor 基準での raw 再正規化 | #4 と `app/verify_date_anchor.py:177` が使用。`tests/test_coord_normalizer.py` / `test_date_anchor_coverage.py` が assert | deprecated 前提で温存 |
| 9 | `app/template_feedback.py:78-108,142-190`（`_shift_correction_to_date_basis`） | date 基準 template への Web 修正座標の変換（Issue #51） | `tests/test_feedback.py` が date 基準修正の挙動を assert（green 要求） | #7 と同じ。date 基準 template が減った段階で整理可能 |
| 10 | `app/structural_parser.py:164`（layout マッチング候補から date template 除外）/ `:184-188`（`coord_basis != "date"` ガード） | date 基準 template と topmost 基準 raw の基底不一致防止（Issue #40） | `tests/test_structural_parser.py` がガードの挙動を assert（`assert_not_called` を含む） | **誤上書き防止の安全装置**のため、date anchor 廃止後も topmost へ戻すまでは必須。最優先で温存する |

## deprecated 化（削除しない）箇所

| 場所 | 用途 | 扱い |
|------|------|------|
| `app/verify_date_anchor.py` | Issue #47 の read-only 検証 CLI。date anchor 経路を実データで再生し、候補選択と抽出結果を報告する | ADR 001 方針により **deprecated 注記のみ**を付与し、温存する。`AGENTS.md` の「関連ファイル」から参照を外さない（実データ検証の手段として引き続き有用） |

## 削除できた構造的分岐

なし。

理由:
- date-basis 動作を assert する既存テストが `tests/test_date_anchor.py`,
  `tests/test_date_anchor_branches.py`, `tests/test_date_anchor_coverage.py`,
  `tests/test_image_processing_service.py`, `tests/test_receipt_processor.py`,
  `tests/test_feedback.py`, `tests/test_structural_parser.py`, `tests/test_migrations.py`,
  `tests/test_coord_normalizer.py`, `tests/test_verify_date_anchor.py` の 10 ファイルに分散し、
  Issue #72 の受理条件「既存テスト green 維持」と衝突する。
- #10（基底不一致ガード）は誤上書き防止の安全装置であり、date anchor 自体を消しても
  topmost 強化が完了するまで必要。

## ADR 001 への反映

`docs/adr/001_date-anchor-abandoned-topmost-maintained.md` の Consequences に
本調査の結果（削除 0 件・10 箇所保留・1 箇所 deprecated 化）と、
Issue #64（案ii 実装済み）・Issue #72（raw 昇格）の実施内容を追記した。
