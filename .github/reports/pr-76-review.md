# PR #76 レビュー記録

- 対象: PR #76 `feat Issue #75: template history 補正・承認・反映のサービス層`（DRAFT）
- 関連 Issue: #75（親: #74 ※未取得）
- ブランチ: feature/history-reflect-flow-approval/75（比較先: origin/main）
- 作成日: 2026-12-08
- レビュー観点: 目的との整合、Issue 受け入れ条件、既存挙動への影響、バグ、保守性

## 0. 参照資料の確認状況

確認できたもの:
- PR 本文: `gh pr view 76`（変更 10 ファイル、+1878 / -0）
- Issue #75 本文（2026-12-07 の訂正注記を含む）
- tasks/issue_75/plan.md, tasks/issue_75/tasks.md
- specs/template-history-correction-approval-spec.md（新規）
- 差分本体: app/db.py (apply_approved_correction), app/services/correction_proposal_service.py, tests/test_correction_proposal_service.py, tests/test_db.py
- 参照先の既存実装: app/services/template_history_reference.py (check), app/db.py (add_correction, get_latest_template_history_by_clinic), app/coord_search.py, app/output.py (write_json_atomic)
- テスト実行: tests/test_correction_proposal_service.py + tests/test_db.py + tests/test_template_history_reference.py = 74 passed

存在しない、または未確認のもの:
- docs/architecture/ 配下: 本件の対象外（レビュー範囲外）
- 親 Issue #74: 未取得。plan.md が #74 との矛盾を整理しているため、後続で確認が必要
- 全件テスト（uv run pytest）: 528 passed を実測（PR 本文の記載と一致）
- better-code-review-graph: 影響範囲の取得は実施（changed_files 明示、max_depth=1、include_source=false）。ただし応答が約 812KB と大きく、summary と impacted_files のみ利用。review の guidance「テスト未カバー」は query(tests_for) の結果と矛盾しており、guidance 側の判定の不整合と判断（graph last_updated は 2026-12-08T11:26:47）

## 1. 総評

Issue #75 の目的は「CLI / Web 共通の補正計算・承認判定・DB 反映サービス」を作り、承認時のみ安全に永続化することである。PR #76 はその骨格（compute / build / approve の 3 層、topmost ガード、no-op 事前検証、process_input_json 非再実行）を実装し、テストも通っている。

一方で、Issue #75 本文の 2026-12-07 訂正（取り消し線）と実装の間に重大な食い違いがある。Issue は「templates.coords_corrections の更新は不適切」として変更したと読めるが、PR は templates 更新と履歴スナップショットを実装し、spec / plan もそれを前提に書かれている。この点は実装の方向を決める必要があるため、まず確認が必要である。

加えて、topmost 安全境界の DB 層が NULL を topmost 扱いする点（受け入れ条件「座標基準不明では DB を変更しない」に反する）、および承認時の DB 更新と structured 更新が非原子的で部分反映が起こり得る点を指摘する。

判定: マージ前に指摘 1〜3 の対応・確認が必要。

## 2. 良い点

- compute_corrections は純関数で、name は normalize_text、amount は parse_amount で比較しており、表記差（カンマ・円）による偽の差分を避けている。
- READ 系閾値 VALUE_READ_PROXIMITY=50 を使い、LEARN 系の 20 と混同していない（correction_proposal_service.py の compute_corrections）。
- build_proposal は #64 判定 → clinic 解決（INSERT なし）→ topmost ガード → 差分の順で、DB を書き換えない。
- approve は receipt 行と structured ファイルの存在を事前検証し、部分反映を避けている。テストで receipts 件数・templates 件数の不変を確認している（test_correction_proposal_service.py:265〜328）。
- process_input_json の再実行を mock の assert_not_called で固定しており、二重登録防止が検証されている（:331〜360）。
- date 変換を行わず ADR 001 に従っている。
- TDD の RED 実測が PR 本文に記録されている。

## 3. 指摘事項

### [高-1] 承認時の templates 更新は Issue #75 の訂正と矛盾する（スコープ判断が必要）

- 根拠:
  - Issue #75 スコープ 4 行目: 「承認時は対象クリニックの ~~templates.coords_corrections を単一トランザクションで更新し…~~（2026-12-07: 適切でないため変更）structured data（…）は既存経路で適用」
  - 同 5 行目: 「承認時は structured data も補正後値へ更新。…」
  - 受け入れ条件「承認時の更新はトランザクションで原子的に行われ、元の履歴は保持される」は取り消されずに残っており、解釈が割れる。
  - 実装: correction_proposal_service.py approve() の①（apply_approved_correction）が templates を UPDATE し、template_history にスナップショットを挿入する（db.py 約 745〜780 行）。
  - spec / plan はこの templates 更新を前提に書かれ、plan は「#75 を正」として固定している。
- 影響: Issue の訂正どおりなら、templates 更新と apply_approved_correction、およびそのテスト（test_db.py:428〜、test_correction_proposal_service.py:203〜 の templates アサーション）が不要になる。逆に templates 更新が正しいなら Issue 本文の取り消し線と spec / plan の整理が必要。
- 対応案: Issue 作成者（gensukeSpp）に、templates 更新の要否を確定してもらう。確定後、Issue 本文・spec・plan・PR の実装を一致させる。Issue 側の判断が「不要」なら、apply_approved_correction と templates 関連テストを削除し、structured 更新のみで受け入れ条件を満たす形へ変更する。

### [高-2] DB 層の topmost ガードが NULL（不明）を topmost 扱いする

- 場所: app/db.py:755 `if row is None or (row["coord_basis"] or "topmost") != "topmost": return False`
- 問題: Issue 受け入れ条件「座標基準不明/非 topmost のいずれでも DB は変更されない」、および ADR 001 の「topmost と確認できない場合は反映しない」に反する。build 層は None を弾くが、approve() は任意の proposal dict を受けるため、build を経由せずに呼べば db 層だけがガードになる。
- 影響: schema の NOT NULL DEFAULT により現状は発生頻度が低いが、安全境界が二重防御になっていない。spec の「レガシー行を尊重する」という理由付けは、Issue の安全条件より優先されるべきではない。
- 対応案: `if row is None or row["coord_basis"] != "topmost": return False` に変更。spec の非対称の記述（spec 「build=安全側、db=行の値を尊重」）も削除または修正。None を入力した場合のテストを db 層に追加する。

### [高-3] 承認時の DB 更新と structured 更新が非原子的で、部分反映が起こり得る

- 場所: correction_proposal_service.py approve()
  - ①apply_approved_correction は独立トランザクションで templates を commit する（db.py）。
  - ②add_correction は field ごとに別接続・別 commit で実行される（db.py:345〜）。
  - ③_apply_structured_file の失敗は警告ログのみで、True を返す。
- 問題:
  - ②の add_correction が例外を投げた場合（DB ロック、JSON 破損など）、templates は更新済みで receipts.normalized_json は未更新のまま例外が伝播する。
  - ③で失敗すると DB と *-structured_data.json が不一致のまま True を返す。spec は「ファイルと normalized_json は同じ値を保つ」と定めており、その前提が崩れる。
- 影響: 承認済みなのに受信レシートの値が古い、またはファイルと DB が食い違う状態が残る。テストは add_correction 失敗・ファイル書き込み失敗のケースを検証していない。
- 対応案: ①と②を同一の sqlite トランザクションにまとめる（add_correction 相当の処理を同じ接続で実行する内部関数を用意する）。③は失敗を呼び出し側へ返す（戻り値で部分成功を区別する）か、再試行・補償を明記する。少なくとも、add_correction 失敗時の挙動と、ファイル失敗時の戻り値をテストで固定する。

### [中-4] _load_history（DI シーム）がデッドコード

- 場所: correction_proposal_service.py:136〜、db_load_history の引数
- 問題: _load_history は定義されているが呼び出しがない（grep で確認）。build_proposal は df_check の戻り値を使うため、spec の「UI 層（#74）からの利用を想定」は現状実装されていない。
- 対応案: 削除するか、build_proposal から実際に使う形にする。どちらにするかは #74 の UI 実装の計画に合わせる。

### [中-5] 補正計算の失敗が無言で空結果になる

- 場所: compute_corrections の `if not isinstance(coords, Mapping): return {}` と `if not field_box_map: return {}`
- 問題: 履歴の coords_corrections が想定外の型（例: JSON 文字列のまま）だった場合、例外もログもなく「差分なし」として扱われ、承認対象が作られないまま気付けない。現在の get_latest_template_history_by_clinic は decode 済み dict を返すため今は発生しないが、将来のリファクタで壊れやすい。
- 対応案: 型不正は log 出力する、または TypeError を投げる。少なくとも debug ログを追加する。

### [低-6] 承認スキップ時の f-string に補間がない

- 場所: correction_proposal_service.py approve() の `self._log(f"[correction_proposal] approve skipped: receipt_id / structured_data_path missing")`
- 対応案: f を外す（ruff F541 相当）。

### [低-7] PR 本文の記載不備

- 「T{num} は、tasks/issue_75/tasks.md に沿ったもの」: テンプレートの変数がそのまま残っている。
- 「T3 の box [[[0, 100, 10, 110](https://github.com/…/compare/…)]]」: 自動リンク化で box の記述が壊れている（実データの説明として不正確）。
- 「**」の余分な装飾、「~~」の取り消し線の混在。
- 対応案: PR 本文を修正する。

### [低-8] 変更範囲とテスト件数の確認

- graph の summary: 変更 4 ファイルから影響ファイル 21 件、差分 +1878 行（うち tasks.md 786 行）。レビュー範囲を広げる要因のため、後続の PR 分割を検討してもよい（必須ではない）。
- 受け入れ条件の「テストで固定」は概ね満たしている。ただし [高-3] の失敗系テストは未整備。

## 4. 改善提案

優先順:
1. [高-1] Issue #75 の訂正（templates 更新の要否）を Issue 作成者に確認し、Issue / spec / plan / 実装を一致させる。
2. [高-2] db.py:755 の NULL 許容を削除し、NULL 入力時に False になるテストを追加する。
3. [高-3] approve の ①②を単一トランザクションにまとめる。少なくとも add_correction 失敗時・ファイル書き込み失敗時の挙動を明示し、テストで固定する。
4. [中-4] _load_history の扱いを決める（削除、または build_proposal で使用）。
5. [中-5] 型不正時の無言の空結果をなくす。
6. [低-6, 低-7] 細部の修正。

全件テスト（uv run pytest）は 528 passed を実測済み（PR 本文の記載と一致）。ただし全件通過はバグの不在を意味せず、上記の高優先度指摘（特に高-2・高-3 の失敗系）は現行テストが検証していないため、対応が必要。

## 5. 優先度別の指摘一覧（タスク番号の割り当て用）

| ID | 優先度 | 場所 | 概要 | 割当タスク |
|----|--------|------|------|-----------|
| H-1 | 高 | Issue #75 / spec / plan / db.py apply_approved_correction | templates 更新の要否が Issue 訂正と矛盾 | 未割当 |
| H-2 | 高 | app/db.py:755 | coord_basis NULL を topmost 扱い（安全境界違反） | 未割当 |
| H-3 | 高 | correction_proposal_service.py approve() | templates / receipt / structured の非原子的更新と失敗時の戻り値 | 未割当 |
| M-4 | 中 | correction_proposal_service.py _load_history | デッドコード | 未割当 |
| M-5 | 中 | correction_proposal_service.py compute_corrections | 型不正時の無言の空結果 | 未割当 |
| L-6 | 低 | correction_proposal_service.py approve() | 補間なし f-string | 未割当 |
| L-7 | 低 | PR #76 本文 | テンプレ変数の残存・box 記述の破損 | 未割当 |
| L-8 | 低 | PR 全体 | 変更規模（tasks.md 786 行、影響 21 ファイル） | 未割当 |

## 6. 追記: 検証メモ

- テスト: tests/test_correction_proposal_service.py + tests/test_db.py + tests/test_template_history_reference.py = 74 passed（実測）
- グラフ: review の guidance は apply_approved_correction を「テスト未カバー」とするが、query(pattern="tests_for", target=…) では 3 件のテストが紐付いている（apply_approved_correction: test_db.py:428 / 467 / 485）。approve も 7 件（test_correction_proposal_service.py:203〜360 ほか）が紐付いている。よって review guidance 側の判定が誤りと判断し、テストの欠落は認めない。ただし「テスト未カバー」の一覧が誤っている点は、グラフ側の不整合として記録しておく。
- 対象外としたもの: AGENTS.md, .github/copilot-instructions.md（レビュー範囲除外）、docs/architecture/*（対象外）
- ワークツリーの未追跡ファイル（000-format.md, requirements.txt, test_logic.py, test_logic_2.py）は PR に含まれず、レビュー対象外。
