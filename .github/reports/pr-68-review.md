# PR #68 レビュー記録

対象: feat #261201: Issue #64 template_history 参照判定基準
PR 状態: DRAFT / head 74abe06 / base main（ローカル main なし、比較対象は origin/main）
ブランチ: feature/template-history-reference-anchor/64（ローカル HEAD = PR head を確認済み）

## 参照資料の確認

- Issue: PR 本文・ブランチ名に Issue 番号 #64 あり。closingIssuesReferences は空。`gh issue view 64` は未実行（記録上は Issue #64 と推定）。
- タスク計画: tasks/issue_64/plan.md（存在）、tasks/issue_64/tasks.md（存在）。overview.md / architecture.md / test-plan.md は存在しない（tasks/issue_64/ 配下に無い）。
- 仕様書: specs/template-history-reference-spec.md（存在、本 PR 追加。対象機能と一致）。
- ルール: .hermes/rules/template-history-reference.md（存在、対象外のエージェント設定）。
- アーキテクチャ文書: docs/architecture/ 配下は対象外（レビュー範囲外）。
- 対象外（レビュー範囲外）: AGENTS.md, .hermes/ 配下, .hermes/plans/ 配下。

## 比較対象と検証環境

- 差分: git diff origin/main...origin/feature/template-history-reference-anchor/64（11 ファイル, +1591 / -4）。gh の files 一覧と一致。
- ローカル作業ツリーには無関係な未コミット変更（.vscode/mcp.json 削除、requirements.txt、tasks/issue_65/ など）があるが、レビューには含めていない。
- テストは detached worktree（PR head 74abe06）で実行し、終了後に削除済み。

## 総評

template_history（過去テンプレートの座標補正履歴）を参照する判定ロジックを追加する PR。name / amount の抽出値が OCR 上のラベル（様・氏名 / 合計）から y 座標で大きく離れている場合に異常とみなし、クリニック完全一致かつ有効な履歴がある場合のみ、最新 coords_corrections をログに表示する。structured data・templates・receipts は書き換えない「表示のみ」の設計。

実装は仕様書とおおむね一致しており、DI（Protocol）、例外隔離、読み取り専用の検証テストなど丁寧に作られている。テストは PR head で 464 passed を再現できた。指摘は主に「仕様の曖昧さ」「読み取り専用の担保」「デッドコード・ドキュメントのずれ」で、いずれもマージを止めるほどの欠陥は見つからなかった。ただし DRAFT のため、以下の中優先度の点は確定前に決めておくとよい。

## 良い点

- 判定（template_history_reference.py）、DB 取得（db.py）、統合（structural_parser.py）の責務分離が明確。checker は Protocol 経由で DI できる（structural_parser.py:29-40, 245-262）。
- ReceiptProcessingService.process() の 3.5 段で checker の例外を捕捉し、書き出し処理を止めない（structural_parser.py:289-299）。
- get_ocr_entries の公開化（_get_ocr_entries → get_ocr_entries）で、他の呼び出し元（structural_parser.py 内 3 箇所）が全て更新されている。旧名の残存はない。
- 履歴選択は ORDER BY version DESC, created_at DESC, rowid DESC で決定的（db.py:479-495）。
- 回転 box を全頂点の min/max y で扱い、テストで検証（テスト test_rotated_box_uses_all_points_for_center_and_span）。
- 「templates / template_history / receipts が変わらない」ことを before/after の比較でテスト（test_reference_does_not_modify_templates_or_history）。
- 仕様書の判定表・参照条件表が実装の分岐と対応している。

## 指摘事項

### 中

1. 「読み取り専用」の担保が無い（app/db.py:10-19 get_db_connection、app/services/template_history_reference.py の _default_load_history 経由）
   - 内容: PR 本文は「DB を読み取り専用で参照」と記載しているが、実装は sqlite3.connect(str(db_path)) の通常接続で、mode=ro の URI を使っていない。さらに get_db_connection は db_path.parent.mkdir() を実行し、存在しないパスに対して空の DB ファイルを作成しうる。
   - 影響: 本来 DB が存在すべき場面で db_path が誤っていると、空 DB が生成され、以降 "no such table" が異常時ごとに logger.exception で出力される。「読み取り専用」の保証はテスト上 SELECT 後の内容比較のみ。
   - 修正案: 参照専用の接続ヘルパーを用意し、`sqlite3.connect(f"file:{path}?mode=ro", uri=True)` で開く。存在しないパスは早期に None 扱いとする。PR 本文の文言も「SELECT のみで参照し、内容を変更しないことをテストで確認」に揃えるか、担保を実装する。

2. 「有効な履歴」の選択規則が仕様の文言と異なる可能性（app/db.py:476-500 の WHERE 句）
   - 内容: SQL の WHERE で version>=1 と coords_corrections != '{}' を先に絞ってから ORDER BY version DESC する。そのため、最新 version の coords が空の場合、古い version の有効な coords にフォールバックする。
   - 仕様との関係: 仕様書の参照条件表は「version 0 / coords 空 / なし → 表示なし」と書いてあり、フォールバック挙動は明記されていない。PR 本文は「有効な履歴がある場合のみ最新 coords_corrections」とあり、「有効な中から最新」と解釈すれば実装どおりだが、「最新が空なら表示しない」と解釈すれば不一致。
   - 影響: 最新版が空になった後の古い座標が「最新」として表示されうる。表示のみのため実害は小さいが、調査時の誤誘導になりうる。
   - 修正案: どちらの意図かを決めて仕様書の参照条件表に 1 行で明記する。フォールバックを許すなら仕様に明記、禁止するなら「最新 version を取得 → version>=1 かつ coords 非空なら採用」に変更し、そのテストを追加する。

### 低

3. 仕様書のテスト件数が古い（specs/template-history-reference-spec.md の「全テスト: 454 passed」）
   - 実測: PR head で `pytest -q` は 464 passed（PR 本文と一致）。仕様書だけ古い。
   - 修正案: 仕様書の件数を更新、または件数を書かない。

4. 名前・金額の値 box 照合が完全一致依存（template_history_reference.py の _find_value_ys、約 111-146 行）
   - name は normalize 後の box 全体一致のみ。OCR が「山田太郎様」のように様を結合した box を返すと、値 box が見つからず常に「異常」判定になり偽陽性になりうる。
   - amount は全 OCR entry を parse_amount し、一致する別の box（電話番号の一部など）があれば異常を見逃す偽陰性になりうる。
   - 仕様上は「値 box がなければ異常」と定義されており設計通りだが、実データで偽陽性が多い場合は見直し対象。
   - 修正案: 実データ（tasks の検証データ）で偽陽性・偽陰性の件数を確認し、必要なら部分一致（normalize 後の包含）や金額のラベル近傍限定を検討する。テストを 1 件追加して挙動を固定する。

5. テスト専用のヘルパーが残っている（template_history_reference.py の find_label_y / find_value_y、約 94-160 行）
   - 判定本体（_field_anomaly 約 181 行）は _find_label_ys / _find_value_ys を使い、全ペアの any() で判定しており、find_label_y / find_value_y は本番から呼ばれていない（テストからのみ参照）。
   - find_value_y は candidates[0] を返すため、ペア判定の意味論と一致しない。
   - 修正案: 本番で使わないなら削除し、テストは _field_anomaly 経由に寄せる。残すなら docstring に「テスト補助」と明記する。

6. _field_anomaly の分岐が冗長（template_history_reference.py 約 165-172 行）
   - is_amount 分岐と elif 分岐が同じ結果（None / 空文字で True）を返している。
   - 修正案: 条件を 1 つにまとめる。

7. 参照判定ログに医療関連の情報が出る（template_history_reference.py の check 内 self._log）
   - INFO ログにクリニック名と coords_corrections を出力する。ログ先（logs/）は gitignore 対象で、ローカル運用なら実害は小さい。ログを外部に送る運用が無いことを確認しておくとよい。
   - 対応: 情報のみ。対応不要の見込み。

## 改善提案

- 1（読み取り専用の担保）と 2（有効履歴の規則）は、仕様の確定を先に行ってからコードを直す順番を推奨する。
- 3 は仕様書の更新で完了する。
- 4 は実データでの偽陽性・偽陰性の計測を次の作業として切り出すとよい。
- 5・6 は小さなリファクタで、このまま同 PR に含めてもよい。
- DRAFT 解除前に、仕様書の判定表（「値 box 不在」「ラベルなし」）と実装の差がないことを、テストケース名と 1 対 1 で対応づける表があると確認しやすい。

## 検証

実行したもの（PR head 74abe06 の detached worktree、終了後に削除）:
- tests/test_template_history_reference.py + tests/test_db.py: 40 passed
- 全テスト（pytest -q、.venv の Python 3.11）: 464 passed（PR 本文の値と一致）

確認したもの（ソースを読んで確認）:
- process() 内で ocr_json / structured が 3.5 段の前に定義されている（structural_parser.py:270-287）。
- get_ocr_entries のリネームに伴う旧名 _get_ocr_entries の残存なし（git grep）。
- get_clinic_by_name / get_db_connection / normalize_text / parse_amount が存在する。
- テストファイル 2 件は git check-ignore で除外されていない（再現可能）。
- グラフ（better-code-review-graph）は changed_files 明示 + max_depth=1 + include_source=false で実行。結果は「変更 6 ファイル、影響 26 ファイル、99 ノード」。ただしグラフは作業ツリー基準のスナップショットのため、影響ファイルは参考値。影響ファイルの多くは PR 外の既存ファイルであり、テスト網羅の警告（59 関数）も PR 本文の対象とは別の既存関数が中心だった。

実行していないもの:
- black / git diff --check（PR 本文の主張は未再確認）
- 実データ（tasks の検証データ）での偽陽性・偽陰性の確認
- Issue #64 本体（gh issue view 64 は未実施。番号は PR 本文・ブランチから推定）
- PR 本文にある「独立レビューで指摘した P1/P2 を修正済み」の確認（履歴外のため検証不可）

## 優先度メモ（タスク番号の割り当て用）

- 中-1: 読み取り専用の担保（db.py / get_db_connection）
- 中-2: 有効履歴の選択規則（db.py 条件と仕様の参照条件表）
- 低-3: 仕様書のテスト件数
- 低-4: 値 box 照合の偽陽性・偽陰性（実データ計測を含む）
- 低-5: テスト専用ヘルパー（find_label_y / find_value_y）
- 低-6: _field_anomaly の冗長分岐
- 情報-7: 参照判定ログの内容
