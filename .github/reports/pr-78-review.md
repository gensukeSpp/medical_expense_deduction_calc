# PR #78 レビュー記録: feat #77: CLI 承認 UI

対象: https://github.com/gensukeSpp/medical_expense_deduction_calc/pull/78（DRAFT）
PR head: 94b54f6（ローカル HEAD・origin ブランチと一致。gh の headRefOid と照合済み）
比較対象: origin/main...origin/feature/cli-approval-ui/77（17 files, +2186 / -21。gh の additions/deletions と一致）
関連 Issue: #77（OPEN）／親 Issue #74／依存 Issue #75（CLOSED）
関連 task: tasks/issue_77/plan.md, tasks/issue_77/tasks.md
関連 spec: specs/template-history-cli-approval-spec.md（本 PR で新規）、specs/template-history-reference-spec.md（変更あり）
※ docs/architecture/* と AGENTS.md / .hermes/ / .github/ 配下の変更はレビュー対象外として除外した。

## 参照資料の確認状況

確認済み:
- gh pr view 78 / gh pr diff 78 --name-only / gh issue view 77
- tasks/issue_77/plan.md（Q1 questionary 採用、Q2 「db.add_correction 相当」の解釈を記載）
- specs/template-history-cli-approval-spec.md（ステータス表、hook 点表、同一画像の再要求禁止の仕様）
- 関連既存コード: app/services/receipt_processor.py（_sync_process）、app/services/file_repository.py、app/db.py（get_receipt_by_source_path）、app/services/correction_proposal_service.py（build_proposal / approve）、app/services/watch_controller.py、app/services/file_monitor.py

存在しない／確認不能:
- tasks/issue_77 以外の task 文書: 本 Issue の対象外のため確認せず。
- docs/architecture/*: レビュー対象外（AGENTS.md の方針）。
- uv.lock: .gitignore:18 で除外されており、git 追跡されていないため確認不能（後述 L2）。

## 検証に使ったコマンド・結果

- PR head 一致確認: gh pr view 78 --json headRefOid → 94b54f6... = git rev-parse origin/feature/cli-approval-ui/77。
- 影響範囲: query(action="impact", repo_root=<repo>, base="origin/main", changed_files=["app/cli_approval.py"], max_depth=1, max_payload_bytes=100000)
  結果: changed nodes 8 / impacted nodes 26 / 追加影響ファイル 6。
  影響ファイル: app/db.py, app/input.py, app/services/correction_proposal_service.py, app/processor.py, app/watcher.py, tests/test_cli_approval.py。
  影響ノード（非 File）: get_receipt_by_source_path, read_json, process_single_image, CorrectionProposalService.build_proposal / approve, run_loop, run_watchdog, テスト群。
  注: graph の鮮度（graph stats の Last updated）は確認していない。結果は scope の補助として扱い、結論は全変更ファイルの読解で行った。
- テスト（PR head の worktree、scratch で実行。終了後に削除）:
  PYTHONPATH=. .venv/bin/python -m pytest -q -p no:cacheprovider → 554 passed（PR 本文の 554 と一致）
  対象 4 ファイル（test_cli_approval / test_processor / test_watcher_integration / test_template_history_reference）→ 62 passed
  test_cli_approval.py の実数は 17 件（PR 本文の「13 テスト」は古い記述）。
- black --check（変更 7 ファイル）→ 7 files would be left unchanged。
- 再現（例外伝播）: svc.build_proposal が RuntimeError を投げる stub で run_cli_approval を呼ぶ → RuntimeError が呼び出し元へ伝播（確認済み）。

---

## 総評

単一画像処理（processor.py）と CLI Watcher（watcher.py の run_loop / run_watchdog）に、補正案の対話承認フックを追加する PR。承認判定と DB 反映は #75 の CorrectionProposalService に委譲され、CLI 側で DB を直接更新しない設計になっている。Web 経路（WatchController → scan_and_process）は on_processed を渡さないため、プロンプトは発火しない（watch_controller.py:64 と watcher.py の既定 None で確認）。

主な懸念は「同じ画像に同じ判断を二度要求しない」の実装範囲である。判断の記録がプロセス内メモリ（_DECIDED）だけなので、ウォッチャー再起動や単一画像の再実行では、既に拒否・キャンセルした画像に再度プロンプトが出る。PR 本文はこの要件を満たしたと記載しているが、実際にはプロセス内でしか満たしていない。

## 良い点

- 承認 UI の責務が分離されている（cli_approval.py:7）。DB 更新は approve()（#75）へ委譲し、CLI は直接書き込まない。
- Web 非発火の設計: on_processed を注入式にし、Web の scan_and_process 呼び出しでは None のまま（watcher.py:107, 153）。
- 安全側の既定: 既定「いいえ」（_default_asker）、非 TTY では表示もプロンプトもしない（skipped_non_interactive）、拒否・キャンセル・非対話では approve を呼ばない。テストで固定されている。
- 判断ステータスと非判断ステータス（no_proposal / skipped_non_interactive）の区別が spec の表と code で一致している（_JUDGMENT_STATUSES、cli_approval.py:52）。
- 依存注入（asker / display / can_prompt / service）でテスト可能な構造。
- #64 の coords_corrections ログ廃止は参照判定の結果表示を維持しており、#64 テスト（33 件）は無変更で通る。
- 全テスト 554 passed、black 整形済み。

## 指摘事項

### 高

H1. 同一画像の判断がプロセス再起動で失われ、再度プロンプトが出る（要件未充足）
- 場所: app/cli_approval.py:48（_DECIDED はモジュール変数 set、永続化なし）、:229-231（already_decided 判定）、:264（記録）
- 根拠: 処理済み画像は入力フォルダから移動されない。app/services/receipt_processor.py:130-132 は output が既存なら True を返して skip するだけで、move_to_processed は定義のみで呼ばれていない（move_to_failed のみ使用）。そのため再起動後の scan_images（watcher.py:64, 137）は全画像を再走査し、on_processed → run_cli_approval_for_image が再び走る。単一画像経路（processor.py:84-87）も同じで、--image-name を再実行すると毎回プロンプトが出る。
- 影響: 拒否・キャンセルした画像を、ウォッチャーを再起動するたびに再確認することになる。ユーザーのフィードバック「同じ画像に同じ判断を二度要求しない」を満たさず、PR 本文の「二度要求しない」記載も過大。spec の上限記述「画像枚数 × 1」もプロセス内でしか成立しない。
- 修正方針: 判断を永続化する。候補は (a) DB に判断テーブル（キー = source_path + mtime、status）を追加、(b) raw_data / structured_data に approval 状態フィールドを書く、(c) 判断マーカーファイルを output_dir に置く。いずれも #75 のサービス外の変更になるため、スコープ（Issue #77 は「サービスに触れない」）と照らして方針を決める必要がある。最低限、spec と PR 本文に「プロセス内限定」を明記し、ユーザーに受容可否を確認すること。テストは「reset_approval_decisions() 後も判断が残る（永続化された）」ケースを追加する。
- 注: end-to-end の再起動再現はしていない（コード読解による確認）。

H2. Issue #77 の要件文言と plan の解釈が一致していない（要確認）
- 場所: Issue #77 本文「単一画像処理、Watcher、および `db.add_correction` 相当の CLI 経路で同じ承認ルールを適用する」。plan.md:32, 88-90, 172, 186 では `--input-json` は対象外、「db.add_correction 相当」は反映セマンティクスと解釈（Q2 案A）。
- 根拠: Issue 本文に取り消し線・改訂注記は見当たらない。実装は processor と watcher のみにフックし、main.py:112 の --input-json 経路（run_template_history_reference）には何も足していない。
- 影響: 受け入れ条件 4 の範囲（単一画像 / Watcher / 非対話 / 承認・拒否）は満たすが、Issue 本文の文言に従うと CLI の第 3 経路が未実装になる。解釈の正否は Issue 作成者（ユーザー）が決める事項。
- 修正方針: 実装前にユーザーへ「--input-json 経路を承認対象に含めるか」を確認する。含めない場合は Issue 本文を改訂（取り消し線と日付付き注記）し、plan の Q2 の結論を反映させる。含める場合は run_template_history_reference 経路に hook を追加する。

### 中

M1. watchdog モードで承認プロンプトが並行スレッドから同時に出る
- 場所: app/watcher.py:276-296（_delayed を Thread で起動し、各スレッドが process_one → on_processed を呼ぶ）、:264（既定 on_processed）
- 根拠: 同じ stdin に対して複数の questionary.confirm が同時に起動し得る。_DECIDED の check-then-add も非原子的（cli_approval.py:45-47 で既知の競合として記載済み）。run_watchdog の既定 callback 組込み（:261-264）と _delayed 経由の承認は tests に無い（test_watcher_integration.py の既定 callback テストは run_loop 側のみ）。
- 影響: 複数画像が同時に入ると、プロンプトが重なり、回答が別の画像に対応してしまう恐れがある。DB 反映は approve の単一 Tx で守られるが、ユーザーが誤った補正を承認するリスクがある。
- 修正方針: 承認をワーカー 1 本（queue.Queue + 専用スレッド、またはメインループ）へ直列化し、プロンプトは常に 1 つだけ出るようにする。run_watchdog の既定 callback 経路にテストを追加する。

M2. 承認処理の例外が握り潰される、または単一画像経路で異常終了になる
- 場所: app/cli_approval.py:145-148（build_proposal）、:236（_resolve_receipt_id の DB 参照）、:178（approve）。try で囲まれているのは :241-249 の読込部分のみ。app/processor.py:84-87 は try/except の外（成功後）。
- 確認: 補正計算の stub が RuntimeError を投げると run_cli_approval はそのまま伝播する（確認済み）。
- 影響:
  - 単一画像: 処理は成功しているのに、承認フックの例外で traceback を出して異常終了する（exit code が非 0 になる）。
  - Watcher: scan_and_process の except（watcher.py:157-158）でログのみ。判断は記録されないため、次サイクルでも同じ例外が再発し、毎サイクル（既定 10 秒）エラーログが出続ける。
- 修正方針: run_cli_approval_for_image の本体を try/except で囲み、LOG.exception のうえ "no_proposal" 相当または新ステータス（例 "error"）を返す。processor.py のフックも例外を吸収して処理結果に影響させない。例外経路のテストを追加する（build_proposal / approve が例外を投げるケース）。

M3. 未判断の画像が毎サイクル再評価され、ログとI/Oが増え続ける
- 場所: app/cli_approval.py:230-239（no_proposal / 非対話 skip は記録されない）、app/cli_approval.py:161（LOG.info）
- 根拠: 入力フォルダの画像は残り続けるため（H1 参照）、補正案がない画像や非 TTY 環境（docker-compose の --watch、cron など）では、毎サイクル build_proposal・receipt 検索・ファイル読込が走る。非 TTY では「non-interactive; skip approval」の INFO ログも毎サイクル出る。
- 影響: 画像が蓄積するほど I/O と DB 参照が増える。ログの可読性が下がる。
- 修正方針: 「判断」ではないため記録しない、という仕様自体は維持してもよいが、非対話時のログは DEBUG に落とす、もしくは raw mtime 単位で「評価済み（補正案なし）」をキャッシュして同一バージョンでは再評価しない、などを検討する。
- 実装済み（2026-12-11）: raw mtime 単位の評価済みキャッシュ `_EVALUATED` を追加（app/cli_approval.py）。`no_proposal` / `skipped_non_interactive` を {stem}_{mtime} キーで記録し、同一バージョンの再呼出は "already_evaluated" で抜ける。リセット用に `reset_evaluation_cache()` を追加、テスト 5 件追加（tests/test_cli_approval.py）。詳細は tasks/pr_78_middle3/plan.md。

M4. 承認テストの範囲が不足している
- 不足: 再起動またぐ動作（H1）、watchdog 既定 callback（M1）、承認例外経路（M2）、Web 経路で実際に WatchController から発火しないことの結合テスト（現状は既定引数の検査のみ）。
- 修正方針: 上記 4 系統の回帰テストを追加する。PR 本文の「各経路をテストで検証」は、現状では単一画像 / Watcher(polling) / 非対話 / 承認・拒否に限られる。

### 低

L1. get_receipt_by_source_path の LIKE パターンが未エスケープ
- 場所: app/db.py:444-451（既存関数。本 PR では _resolve_receipt_id から利用）
- 内容: パターン `%/{stem}.%` の stem 内の `_` は SQLite LIKE で任意 1 文字に一致し、`%` もエスケープされていない。fetchone に ORDER BY が無いため、複数一致時の返却行は不定。
- 影響: 理論上は別画像の receipt を承認対象に取り違える可能性。現実的な発生頻度は低い。未再現。
- 修正方針: `LIKE ? ESCAPE '\'` で `_` `%` をエスケープする、または stem 完全一致（source_path = ? OR source_path IN (...)）に置き換える。
- 実装済み（2026-12-11）: `escape_like()` を新設し `LIKE ? ESCAPE '\\'` で `_` / `%` / `\` をエスケープ（app/db.py）。あわせて完全一致優先の `ORDER BY CASE WHEN source_path = ? THEN 0 ELSE 1 END, id` + `LIMIT 1` を追加し、複数一致時の返却行を決定化。テスト 4 件追加（tests/test_db.py: `escape_like` 単体 / `_`・`%` 非ワイルドカード化 / 完全一致優先）。

L2. questionary の依存が lock されていない
- 場所: pyproject.toml（questionary>=2.1.1 を追加）。uv.lock は .gitignore:18 で除外され、git 非追跡。
- 影響: 環境ごとに解決される版が変わる可能性。PR 本文でも「uv.lock は gitignore 対象のためコミット対象外」と明記しているため、既知事項。
- 修正方針: プロジェクト全体の lock 方針を別途決める（本 PR の範囲外）。

L3. 承認中に polling ループが同期ブロックされる
- 場所: app/watcher.py:187-203（on_processed は scan_and_process 内で同期実行）
- 影響: 承認待ちの間、新規画像の処理が止まる。UX 上の注意点。設計上の許容として明記するとよい。
- 実装済み（2026-12-11）: 新規画像の遅延を許容する判断で、コード動作は変更せずドキュメントに明記。
  `run_loop` の docstring に「承認待ちの間は polling ループがブロックされ新規画像の処理が止まる。
  設計上の許容（CLI 対話運用では承認を最優先し、新規画像は次サイクルで処理される）」を追記（app/watcher.py）。
  spec の「リスク・トレードオフ」節にも同旨を追記（specs/template-history-cli-approval-spec.md）。
  詳細は tasks/pr_78_low3/plan.md。

L4. cancelled を「判断」として記録する
- 場所: app/cli_approval.py:52（_JUDGMENT_STATUSES に cancelled）、:171-173
- 影響: Ctrl+C や EOF で中断しただけの画像が、プロセス終了まで承認できなくなる（H1 の永続化を入れるなら、この扱いも見直すとよい）。
- 修正方針: cancelled は記録しない、またはユーザーの意図（今は判断しない）を明示するため別扱いにする。spec の表も合わせて更新する。

L5. ドキュメントの数値の古さ
- PR 本文の「tests/test_cli_approval.py — 13 テスト」は実数 17 件と不一致（spec は 17 で整合）。PR 本文を更新する。
- 実装済み（2026-12-11）: PR 本文のテスト数を実数に更新（test_cli_approval.py 13 → 26、フルスイート 554 → 576）。あわせて L1 対応の節を追記。

## 改善提案

1. H1 の永続化方針をユーザーに確認し、受容するならプロセス内限定を spec・PR 本文に明記する。永続化するなら判断テーブルまたは判断マーカーの設計を task 化する。
2. H2 はユーザーへ確認（--input-json を含めるか）。結論を Issue 本文と plan に反映する。
3. M2 の例外吸収を最優先で入れる（単一画像の異常終了は利用者に直接見えるため）。
4. M1 の承認直列化、M4 の回帰テスト追加。
5. L1 の LIKE エスケープは別 Issue でも可。

## 指摘の優先度（task 割り当て用）

| ID | 優先度 | 概要 | 対象ファイル:行 |
|----|--------|------|------------------|
| H1 | 高 | 判断がプロセス内のみ。再起動で再プロンプト | cli_approval.py:48, 229, 264 / receipt_processor.py:130 |
| H2 | 高（要確認） | 「db.add_correction 相当」の解釈が Issue と plan で不一致 | Issue #77 / plan.md:172, 186 |
| M1 | 中 | watchdog の並行プロンプト | watcher.py:276-296, 264 |
| M2 | 中 | 承認例外の握り潰し・単一画像の異常終了 | cli_approval.py:145-148, 236, 178 / processor.py:84-87 |
| M3 | 中 | 未判断画像の毎サイクル再評価・非対話ログ増加 | cli_approval.py:161, 230-239 |
| M4 | 中 | テスト不足（再起動・watchdog既定・例外・Web結合） | tests/test_cli_approval.py ほか |
| L1 | 低 | LIKE 未エスケープ | db.py:451 |
| L2 | 低 | uv.lock 非追跡で依存未固定 | pyproject.toml / .gitignore:18 |
| L3 | 低 | 承認中の polling 同期ブロック | watcher.py:187-203 |
| L4 | 低 | cancelled を判断として記録 | cli_approval.py:52, 171-173 |
| L5 | 低 | PR 本文のテスト数の古さ | PR 本文 |

## 未実施・制約

- 実 TTY でのプロンプト表示と回答操作は未実施（questionary の動作は読解と既存テストの範囲のみ）。
- watchdog の実 observer 起動と並行着信の再現は未実施（M1 はコード読解）。
- 再起動をまたぐ end-to-end の再現は未実施（H1 はコード読解。mock の asker を使った単体の再現はしていない）。
- graph の鮮度は未確認（impact は補助情報として扱い、結論はソース読解で出した）。
- docs/architecture/* は対象外（AGENTS.md の方針）。
