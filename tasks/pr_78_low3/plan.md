# PR #78 レビュー L3: 承認中の polling 同期ブロックを設計上の許容として明記

## 背景

PR #78 レビュー L3 では、「承認中に polling ループが同期ブロックされる」ことが指摘された。

- 場所: [`app/watcher.py`](app/watcher.py) の `run_loop`（`scan_and_process` 内で `on_processed` が同期実行）
- 影響: 承認待ちの間、新規画像の処理が止まる。UX 上の注意点。
- レビューの修正方針: 「設計上の許容として明記するとよい」

## 決定（2026-12-11 ユーザーフィードバック）

**新規画像の遅延を許容する。** コードの動作変更（polling ループの非同期化・ワーカースレッド化）は行わない。

理由:

- CLI 対話運用では承認を最優先し、新規画像は次サイクル（既定 10 秒後）で処理される。実用上の遅延は小さい。
- 承認の同時発火防止は PR #78 レビュー M1 の専用ワーカー直列化（`_start_serialized_approval_worker`）が既に担っている。polling ループ自体を非同期化すると、OCR 処理との競合や PaddleOCR インスタンスのスレッド安全性など新たな設計判断が増え、L3（低優先度）のスコープに見合わない。
- watchdog 経路は既に `_delayed` スレッド + 承認専用ワーカーで非同期に近い動作であり、ブロックが問題になるのは polling 経路のみ。

## 対応内容（ドキュメントのみ・コード動作は不変）

| ファイル | 変更内容 |
|----------|----------|
| [`app/watcher.py`](app/watcher.py) | `run_loop` に docstring を追加し、承認中の同期ブロックが設計上の許容である旨を記載 |
| [`specs/template-history-cli-approval-spec.md`](specs/template-history-cli-approval-spec.md) | 「リスク・トレードオフ」節に「polling ループの同期ブロックは設計上の許容（新規画像の遅延を許容）」を追記。ヘッダー `updated` も更新 |
| [`.github/reports/pr-78-review.md`](.github/reports/pr-78-review.md) | L3 節に「実装済み（2026-12-11）」注記を追加 |

## 完了条件

- [x] `run_loop` の docstring に L3 許容を記載した
- [x] spec のリスク・トレードオフ節に L3 許容を記載した
- [x] レビューファイルの L3 に実装済み注記を追加した
- [x] コード動作は不変（テスト追加・変更なし。black チェックのみ実施）
