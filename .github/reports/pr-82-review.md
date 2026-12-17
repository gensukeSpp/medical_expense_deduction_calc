# PR #82 レビュー

## 総評

PR #82 は Issue #81 の要件に沿っており、重大な問題は見つかりませんでした。Web 編集と補填保存を `_scan_lock` で直列化し、busy 時に 409 を返す変更です。通常時の動作や busy 時の応答について、追加テストもあります。

## 指摘事項

### [P3] HTMX の 409 応答処理を `htmx:beforeSwap` に寄せると意図が明確

- 箇所: `app/web/templates/detail.html:171-180`、`app/web/templates/list.html:20-29`
- HTMX は既定で 409 応答を swap しません。現状のイベントハンドラーと `preventDefault()` でも処理できますが、`htmx:beforeSwap` で扱うと、エラー応答の swap 制御であることがより明確になります。
- 非ブロッキングの改善提案です。

## Issue 整合性・変更妥当性

- 編集・補填保存を承認・拒否と同じ排他境界に置き、busy 時に 409 と専用メッセージを返す方針は Issue #81 の目的に整合しています。
- `_scan_lock` を保持しているケースと通常時の動作を確認するテストがあり、重大な周辺ロジックへの影響は見当たりません。
- **ブロッキング指摘なし。**

## graph impact query

依頼された `query(action="impact", repo_root="...", base="origin/main", changed_files=["app/services/watch_controller.py"], max_depth=1, max_payload_bytes=100000)` の結果:

- 変更ファイル: `app/services/watch_controller.py`
- 直接変更ノード: 29
- 1 ホップ以内の影響ノード: 33
- 追加影響ファイル: 5
- 結果ペイロードは切り詰められているため、個別の影響ノード・エッジの一覧は未確認。グラフ結果は影響範囲の補助情報として扱いました。
