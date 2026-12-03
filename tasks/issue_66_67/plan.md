# Issue #66 / #67 実装計画 (plan.md)

- 対象: [Issue #66] Web feedback(20px) と CLI(50px) の proximity 閾値・書き込みスコープの不整合を整理 / [Issue #67] proximity 判定の浮動小数点境界
- ブランチ: `feature/cli-web-ajust/66-67`（main へマージ前。`tasks/issue_66_67/` は空）
- 関連: PR #69 レビュー `.github/reports/pr-69-review.md` 指摘 6（clinic 抽出率の低下について本計画で言及）
- 作業ツリーのノイズ（`.vscode/mcp.json` 削除、untracked: `000-format.md` / `test_logic.py` / `test_logic_2.py` / `requirements.txt` / `.vscode/mcp.json.bak`）には触れない。

## Goal

proximity 検索の閾値を「目的別の命名定数」に分離して各経路で明示し、Web feedback のテンプレート学習書き込みをユーザー修正対象フィールドに限定し（#66）、距離判定に epsilon 許容を入れて浮動小数点境界での miss を防ぐ（#67）。

## 現状把握（threshold の使われ方）

| 経路 | 呼び出し | 閾値 | 種別 |
|------|---------|------|------|
| CLI 前方補正 | `structural_parser.py:191` `search_fields_by_proximity` | `DEFAULT_PROXIMITY_THRESHOLD` = **50.0**（明示） | 読み取り |
| layout マッチ | `match_template_by_layout`（coord_search.py:318） | デフォルト **50.0**（リテラル） | 読み取り |
| clinic 候補選択（Step0, #65） | `structural_parser.py:422` `select_clinic_by_template` | `DEFAULT_PROXIMITY_THRESHOLD` = 50.0 | 読み取り |
| date anchor（topmost 分岐） | `date_anchor.py:155` | `proximity_threshold`（既定 50.0） | 読み取り |
| date anchor（date 分岐） | `date_anchor.py:235`（`nearest > threshold` の out-of-threshold カウント） | 同上 | 読み取り |
| Web feedback | `ocr_coordinate_service.py:142` `search_by_proximity_multi` | **黙示デフォルト 20.0** | 学習（書き込み） |
| coord_search 関数デフォルト | `search_by_proximity` / `_multi` / `search_fields_by_proximity` | 20.0（黙示） | デフォルト依存 |

問題:
- 20px < d <= 50px のケースで「CLI は拾う / Web は拾わない」不整合（#66）。
- Web feedback は `_resolve_coord_results` の proximity 結果を**全フィールド**（`coords_corrections` のキー全部）に書き込み、ユーザーが修正していないフィールドの coords も書き換える（テンプレート汚染 → CLI 前方補正の誤上書きに波及）。
- `distance <= threshold` が float 厳密比較のため、表示上 50.0 でも実値 `50.0000…1` で miss（#67）。同クラスの比較が `coord_search.py:161` / `structural_parser.py:422` / `date_anchor.py:155`（および date 分岐の `:235`）に存在。

## 対策の取捨選択

### #66: 定数値を 50px で強制統一 → **不採用**（issue の検討結果を踏襲）

1. Web は学習（書き込み）、CLI は値読み取りで用途が異なる。
2. `_resolve_coord_results` の proximity は全フィールドに走り、閾値を 50px に広げると行間（約20〜30px）の別行 box を誤書き込みしやすくなりテンプレートを汚染。
3. `tests/test_coordinate_service.py::test_process_feedback_multi_line_reject` が「別行を拾わない」ことを意図として固定。
4. 実データ（33.6px）は clinic 名修正で TEXT 戦略が拾うため 50 は blocker ではない。

### #66: 採用案（issue の推奨対応）

- 目的別命名定数を `app/coord_search.py` に定義:
  - `VALUE_READ_PROXIMITY = 50.0`（前方補正 / layout マッチ / date anchor / clinic 候補選択）
  - `TEMPLATE_LEARN_PROXIMITY = 20.0`（Web feedback のテンプレート学習）
- 黙示デフォルト依存を排除し、各呼び出しで明示。`structural_parser.DEFAULT_PROXIMITY_THRESHOLD` は `VALUE_READ_PROXIMITY` の参照に（値 50.0 は不変 → `test_proximity_threshold_default` 維持）。
- **Web の proximity 書き込みを `field_queries`（ユーザー修正対象）に限定**し、未修正フィールドの coords を自動書き込みしない。

### #67: epsilon 許容（クラス修正）

- `coord_search.PROXIMITY_EPSILON = 1e-6` を定義し、`distance <= threshold + PROXIMITY_EPSILON` に。
- 同クラスの比較 3 箇所 + date 分岐の out-of-threshold 判定に適用:
  1. `coord_search.py:161`（`search_by_proximity` の採用判定）
  2. `structural_parser.py:422`（`select_clinic_by_template` の Step0 候補採用）
  3. `date_anchor.py:155`（topmost 分岐の within 判定）
  4. `date_anchor.py:235`（date 分岐の `nearest > threshold` → `nearest > threshold + eps`。一貫性のための防御的変更、テストは topmost 分岐のみ追加）
- `date_anchor.py` の関数シグネチャ既定値（`50.0` リテラル 4 箇所）は今回は変更しない（呼び出し側がすべて明示渡しのため。定数化は任意のリファクタとして残す）。

## PR #69 レビュー指摘 6 と clinic 抽出率への言及

指摘 6 の内容: Step0（clinic 候補選択）の近接判定は「テンプレート自身の clinic box」基準。テンプレートが別レイアウトのレシートから学習されていると、正しい候補でも閾値外になり不採用 → 従来チェーン（先頭候補＝医療機関名）へフォールバック → **clinic 抽出率の低下**につながる。レビューは「#66（閾値の整理）の範囲として扱うのが妥当」としている。

本計画との関係:

1. **#67 の epsilon は clinic 抽出率を（境界付近で）改善する**: 中心距離がちょうど 50px をわずかに超える候補が、これまでは不採用（抽出率低下の一因）だったが、epsilon で採用されるようになる。
2. **#66 の定数化は Step0 の判定基準を変えない**: READ 閾値 50.0 のままなので、clinic 候補選択の抽出率を下げない。
3. **#66 の書き込みスコープ限定のトレードオフ**: clinic フィールドをユーザーが修正しない限り template の clinic coords が更新されなくなる（別行 box による汚染は防げるが、古いレイアウトの clinic coords が残る）。clinic coords は clinic フィールドを修正した際に学習される。このトレードオフは issue 本文の推奨対応そのものであり、受け入れ条件の「未修正フィールドの coords が書き換わらない」に合致。
4. **指摘 6 の根本対策（レイアウト非依存の候補判定 / 複数レイアウト対応テンプレート等）は #66 のスコープ外** → 別 issue 起票を推奨（相談事項 Q1）。

## ファイル変更表

| ファイル | 変更内容 |
|---------|---------|
| `app/coord_search.py` | 目的別定数 `VALUE_READ_PROXIMITY` / `TEMPLATE_LEARN_PROXIMITY` / `PROXIMITY_EPSILON` 追加。3 関数のデフォルトを定数参照に、`match_template_by_layout` のデフォルトを `VALUE_READ_PROXIMITY` に。`search_by_proximity` の採用判定に epsilon（#67） |
| `app/structural_parser.py` | `DEFAULT_PROXIMITY_THRESHOLD = VALUE_READ_PROXIMITY`（値 50.0 不変）。`select_clinic_by_template` の判定に epsilon |
| `app/date_anchor.py` | topmost 分岐 `:155` と date 分岐 `:235` に epsilon（ローカル import） |
| `app/services/ocr_coordinate_service.py` | `search_by_proximity_multi` に `threshold=TEMPLATE_LEARN_PROXIMITY` を明示。proximity 書き込みを `field_queries` 限定に |
| `tests/test_coord_search.py` | 定数テスト + 境界 epsilon テスト（一致 / 超過 reject） |
| `tests/test_structural_parser.py` | Step0 境界 epsilon テスト（`TestSelectClinicByTemplate` に 1 件） |
| `tests/test_date_anchor.py` | topmost 分岐の境界 epsilon テスト（`TestResolveDateAnchor` に 1 件） |
| `tests/test_coordinate_service.py` | 未修正フィールドの coords が書き換わらないテスト（新クラス 1 件） |
| `specs/proximity-threshold-spec.md` | 新規 spec（閾値の目的別定義・epsilon・書き込みスコープ） |
| `.hermes/rules/coordinate-normalization.md` | 「使用する閾値」表に目的別定数・epsilon を追記 |
| `AGENTS.md` | 関連ファイルに spec リンク 1 行追記 |

## 実装ステップ概要（詳細は tasks.md）

1. `coord_search.py`: 定数 + デフォルト参照化 + epsilon（#67 境界テスト RED→GREEN）
2. `structural_parser.py`: `DEFAULT_PROXIMITY_THRESHOLD` の定数参照化 + Step0 epsilon
3. `date_anchor.py`: epsilon（topmost / date 分岐）
4. `ocr_coordinate_service.py`: 明示閾値 + 書き込みスコープ限定
5. ドキュメント（spec / rules / AGENTS.md）+ 全件テスト

## テスト / 検証（2026-12-03 実測 baseline、全て pass）

| ファイル | baseline |
|---------|---------|
| `tests/test_coord_search.py` | 45 passed |
| `tests/test_structural_parser.py` | 25 passed |
| `tests/test_coordinate_service.py` | 4 passed |
| `tests/test_date_anchor.py` | 33 passed |
| `tests/test_date_anchor_branches.py` | 4 passed |
| `tests/test_date_anchor_coverage.py` | 32 passed |

各タスクの期待出力は tasks.md に記載。最終タスクで `uv run pytest -q` 全件を確認する。

## リスク・トレードオフ・相談事項

| # | 事項 | 内容 / 推奨 |
|---|------|------------|
| Q1 | 指摘 6 の根本対策（clinic 抽出率） | 今回のスコープ外。**Issue #70 として起票済み**（2026-12-03, enhancement/backend）。例: Step0 の判定をレイアウト非依存化、またはテンプレート複数レイアウト対応。本計画では #67 epsilon による境界改善 + #66 書き込み限定（汚染防止）のみ実施。 |
| Q2 | date_anchor のシグネチャ既定値 50.0 リテラル | 定数化はしない（呼び出し側が明示渡しのため）。希望があれば別途リファクタ。 |
| Q3 | コミット | ユーザー設定により**自動コミットしない**。全タスク完了後にファイル→コミットのグループ分けを確認してから実行（tasks.md のコミット行は提案メッセージ）。 |
| リスク | `test_process_feedback_multi_line_reject` 等の既存テスト | 書き込みスコープ限定はテンプレート未シードの既存 feedback テスト（proximity ブロック自体が走らない）に影響しない。baseline で確認済み。 |
| リスク | epsilon による境界の採択変化 | 影響は「ちょうど閾値付近の box が拾われる」方向のみ。既存テストの距離は全て閾値から十分離れており影響なし。 |
