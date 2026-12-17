# PR #80 レビュー

## 参照資料・レビュー範囲

- PR: #80「feat Issue #79: Web 承認 UI / API」（DRAFT）、ブランチ `feature/web-approval-api/79`。PR本文、コミット、変更ファイルを確認。
- Issue: #79（対象）、#74（親 Epic）、#75（共有サービス依存）を `gh issue view` で確認。コミットメッセージにあった #77 も確認したが、これは同じ親 Issue の CLI 承認 UI であり、本 PR の実装対象ではない。
- タスク資料:
  - `tasks/issue_79/plan.md`、`tasks/issue_79/tasks.md` は存在し確認済み。`overview.md`、`architecture.md`、`test-plan.md`（および `test_plan.md`）は存在しない。
  - 依存する `tasks/issue_75/plan.md`、`tasks/issue_75/tasks.md` は存在し確認済み。`overview.md`、`architecture.md`、`test_plan.md` は存在しない。
  - CLI 側の `tasks/issue_77/plan.md`、`tasks/issue_77/tasks.md` は兄弟 Issue の資料として存在を確認。CLI 実装は本 PR のスコープ外。
- 機能仕様: `specs/template-history-web-approval-spec.md`、`specs/template-history-correction-approval-spec.md`、`specs/template-history-cli-approval-spec.md`、`specs/template-history-reference-spec.md` を確認。変更対象に対応する仕様を優先し、共有サービス・履歴参照・CLI の前提も照合した。`docs/architecture/*` はレビュー対象外のため参照していない。
- 差異: Issue #79 の受け入れ条件には htmx 更新時の明示承認も記載されている一方、PR・タスク・Web 仕様は htmx を使わず fetch POST を採用している。htmx 経路自体はないものの、表示だけでは承認せずボタン押下時にのみ POST するため、受け入れ条件の趣旨とは整合する。タスク・仕様と実装方針にその他の重大な不一致は見当たらない。
- 比較基準: ローカル `main` は存在しないため `origin/main`（`2947616e`）を使用し、`git diff origin/main...HEAD` で確認。レビュー対象 HEAD は `788bc2d`。エージェント関連ファイルおよび `.github/` 配下は指定どおり製品コードレビュー対象外。
- 既存レポート: `.github/reports/pr-80-review.md` は存在しなかったため新規作成。

## 総評

Issue #79 の目的に沿って、共有 `CorrectionProposalService` を Web から利用し、候補表示・明示承認・拒否をサービス層と薄い HTTP 境界に分けている。提案内容をサーバー側で再構築し、クライアントから承認座標を受け取らない設計も妥当。対象テストは `uv run pytest -q tests/test_correction_approval_service.py tests/test_web.py` で **92 passed**。一方、DB 更新後のファイル書き込み失敗時に承認記録を重複させる経路、DB 選択後に画面が更新されない経路、watcher の処理開始との競合が残る。

## 良い点

- `CorrectionApprovalService` は補正計算・永続化を共有サービスへ委譲し、route はガード・委譲・HTTP エラー変換に留めている。
- 承認時にクライアントから proposal や座標を受け取らず再構築するため、画面表示内容を改ざんして別の補正を適用する経路を作っていない。
- 拒否は共有 approve を呼ばず、承認前後の templates / structured data 不変をテストしている。
- busy、file stem、候補なし、DB 未選択などの経路と、候補表示・承認・拒否をサービス／Web の両テストで確認している。

## 指摘事項

### [P2] DB 反映後のファイル書き込み失敗を 409 として再試行可能なままにしている

- 箇所: `app/services/correction_approval_service.py:178-185`、`app/web/templates/index.html:72-86`
- 共有サービスの `approve()` は templates と receipts の DB トランザクションを commit した後、structured JSON ファイルを書き込む。ファイル書き込みに失敗すると `False` を返すが、本サービスはそれを通常の `CorrectionConflictError` に変換して 409 を返す。フロントエンドは失敗時にエラー表示するだけで、カードを更新・無効化しない。
- その状態では structured JSON が古いままなので、同じカードから再度承認すると古い値を基に proposal が再構築される。共有 DB 更新処理は再適用を検出せず、テンプレートの version/history と corrections 行を再度追加し得る。つまり、資料で定める「二重承認は候補なし（404）」がこの部分失敗経路では成立せず、同じ承認を重複記録する可能性がある。仕様・計画には DB 更新済みの部分反映リスク自体は記載されているが、再試行時の重複防止・回復方法は定義されていない。
- 対応案: 「未反映」と「DB 反映済み・ファイル未反映」を区別し、後者は DB 更新を再実行せずファイルを修復できるようにする。少なくとも承認結果の冪等性（receipt / decision 単位の重複防止）を設け、部分成功をクライアントに明示して再承認カードを残さないこと。

### [P2] DB 切替後に補正カードを再取得しない

- 箇所: `app/web/templates/index.html:138-150`
- DB 適用／新規作成後、`postDbPath` は `/config` の応答を捨てて `fetchStatus()` の結果を `applyStatus()` に渡すだけで、`#correction-region` は更新しない。DB 未選択でページを開いた場合、既存 DB を選択しても一覧のカードは空のままになり、別途ページをリロードするまで候補が表示されない。
- 対応案: DB 設定成功後に `GET /corrections` を再取得して領域を置換するか、トップページをリロードする。

### [P2] Busy 判定と承認処理が watcher のスキャン開始に対して原子的でない

- 箇所: `app/web/server.py:115-118`（承認・拒否 route のガード）
- `controller.is_processing` / `pending_process` を確認してからサービスを呼ぶまで、watcher のスキャン開始を排他していない。`WatchController._run_scan()` は `_scan_lock` を取得して処理を開始するため、ガード直後にスキャンが始まると、承認が同じ DB／structured ファイルを並行して読み書きし得る。busy 時は 409 にするという Issue の方針を競合時に保証できない。
- 対応案: controller 側にスキャンと共有する原子的な操作境界を設け、busy 確認から承認／拒否完了までを同じロックで直列化する（拒否は状態変更のみでも同じ境界で扱う）。

## 改善提案

- 上記のファイル書き込み失敗を注入するテストを追加し、DB が一度だけ更新されること、再試行時に history / corrections が重複しないこと、UI が部分成功状態を誤って再承認させないことを固定する。
- 現在のテストでは共有 approve の `False` を例外化する一般経路は検証しているが、`False` が「DB 未反映」と「DB 反映済み・ファイル失敗」の両方を意味する点は別々に扱われていない。
- DB 切替後の補正断片更新と、スキャン開始直前に承認要求が来る競合をそれぞれテストで固定する。

## graph 補助情報

- 初回 stats の Last updated は `2026-12-15 13:56:06`。レビュー開始時の HEAD より後だったが、レビュー開始時に `origin/main` 基準で incremental update も実施（15 files re-parsed、0 nodes / 0 edges updated）。確認後の Last updated は `2026-12-15 14:14:44`。
- `query(action="impact", base="origin/main", max_depth=1, max_payload_bytes=100000)` は変更されたソース／テスト 6 ファイルを指定して実行。結果は 173 directly changed nodes、32 impacted nodes、追加影響ファイル 14 件。出力は edges を含み truncated（10/32 nodes、60/1947 edges）。グラフは補助情報としてのみ使用し、変更ファイル・依存実装・DB 更新処理はソースで確認した。
- stats: 78 files、1,251 nodes、10,774 edges。グラフ更新時の unresolved CALLS は 3,821/6,074。impact の空欄・欠落を「影響なし」とは解釈していない。
