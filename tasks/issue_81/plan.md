# Issue #81 実装計画: Web 領収書編集・補填保存と補正承認の書込み競合を防止

## 目的

Web の領収書編集・補填額保存と template_history 補正承認が、同じ structured JSON を
並行して read-modify-write し、更新内容を失う競合を防ぐ。
書込み自体は `write_json_atomic` で原子的でも、読込→変更→書戻しの全体がロックされないため、
交互実行で一方の更新が他方の古い内容で上書きされる。

この競合を、既存のプロセス内直列化機構 `WatchController.exclusive_section()`（`_scan_lock`）を
追加の 2 route に適用して解消する。

## 対応方針（修正候補①を採用）

Issue の「対応方針」どおり修正候補①を採用する。

- 既存 `WatchController.exclusive_section()`（`_scan_lock`）を **Web 領収書編集**と**補填額保存** の
  route に適用し、既存の補正承認・拒否と同じ排他境界に入れる。
- ロック取得失敗（watch のスキャン中 / pending 処理中）は **409** で応答する。
- 全操作（承認・拒否・編集・補填保存）が単一の `_scan_lock` でプロセス内直列化される。

## 書き込み経路と現状の直列化状態（cross-path serialization table）

structured JSON を書き換える / clinic template を read-modify-write する全経路:

| 経路 | route | 書込対象 | 現状 | 本対応後 |
| --- | --- | --- | --- | --- |
| 補正承認 | `POST /corrections/{stem}/approve` | templates / template_history / structured JSON | ??（PR #80 で `exclusive_section` 適用済み） | 変更なし |
| 補正拒否 | `POST /corrections/{stem}/reject` | （in-memory 拒否記録のみ・DB/file 不変） | ??（PR #80 で `exclusive_section` 適用済み） | 変更なし |
| Web 編集 | `PUT /{stem}` | structured JSON + clinic template read-modify-write | **ロックなし** | `exclusive_section` で追加 |
| 補填保存 | `PUT /list/items/{stem}/compensation` | structured JSON（compensation キー） | **ロックなし** | `exclusive_section` で追加 |

スコープ外（Issue 明記）:
- CLI 承認など別プロセスとの競合（CLI と Web の同時操作は想定しない）。
- 楽観ロック / file_stem・clinic 単位ロックの導入。

## 409 のメッセージ

watch 処理中（scan / pending）の編集・補填保存 409 で UI に表示するメッセージ:

> 画像読み込み中でなければ、 watch を停止させてください

実装:
- `app/services/watch_controller.py` に定数 `WATCH_EDIT_BUSY_MESSAGE` を追加する
  （既存 `BUSY_MESSAGE` の隣）。編集・補填の 2 route がこの定数を 409 の detail に使う。
- 補正承認・拒否は既存 `BUSY_MESSAGE`（"処理中です。完了までお待ちください"）のまま変更しない。
  承認・拒否の 409 は JS fetch + `showError` で表示され、既存テスト
  `test_approve_409_while_scan_running` が `BUSY_MESSAGE` を assert するため。

## UI 側の 409 表示（htmx 系 route）

編集・補填保存は htmx 1.9.12（`hx-put`）。409 応答を htmx が放置すると、対象（編集フォーム /
一覧テーブル領域）が応答本文で上書きされ、ユーザーの入力値や表が消える。

対策（本 Issue で採用）:
- `htmx:responseError` イベントリスナーを `detail.html` と `list.html` に追加。
- 409 のとき `evt.preventDefault()` で default swap を止め、`detail`（上記メッセージ）を
  各ページの `#busy-error` 表示要素に出す。
- 編集フォームの入力値・一覧表を保持したままメッセージを表示する。

## ファイル変更一覧

| ファイル | 変更 |
| --- | --- |
| `app/services/watch_controller.py` | `WATCH_EDIT_BUSY_MESSAGE` 定数を追加（`BUSY_MESSAGE` の隣） |
| `app/web/server.py` | 編集 `PUT /{stem}` と補填 `PUT /list/items/{stem}/compensation` を `controller.exclusive_section()` でラップ。`WatchBusyError` → 409（detail = 上記メッセージ）。定数 import 追加 |
| `app/web/templates/detail.html` | `htmx:responseError` ハンドラ + `#busy-error` 表示要素 |
| `app/web/templates/list.html` | 同上（一覧断片ではなくページ本体側に追加） |
| `tests/test_web.py` | 排他 409・ロック保持窓・UI 表示のテスト 4 件を追加 |

## 実装ステップ（概要）

1. `watch_controller.py` に定数追加 → server.py へ import（`WATCH_EDIT_BUSY_MESSAGE`）。
2. 補填保存 route を `exclusive_section` でラップ（409 + メッセージ）。
3. Web 編集 route を `exclusive_section` でラップ（409 + メッセージ）。
4. `detail.html` / `list.html` に `htmx:responseError` + `#busy-error` を追加。
5. テスト（排他 409 / ロック保持窓 / UI 表示）を追加して full-suite を検証。

## テスト・検証（baseline 実測 2026-12-17）

- `uv run pytest tests/test_web.py -q` baseline: **83 passed**
- `uv run pytest -q`（full suite）baseline: **616 passed**

新規テスト 4 件はすべて `tests/test_web.py` に追加する。
期待値: test_web.py **87 passed**、full suite **620 passed**。

## 相談事項 / 決定

| 項目 | 決定 |
| --- | --- |
| 修正候補 | ①（exclusive_section 適用）を Issue どおり採用。A/B/C の選択肢なし |
| 409 メッセージ | 新定数 `WATCH_EDIT_BUSY_MESSAGE` を編集・補填のみに適用。承認・拒否は `BUSY_MESSAGE` のまま（既存テスト維持のため）。統一は follow-up 候補 |
| UI の 409 表示 | htmx:responseError + preventDefault + `#busy-error`（htmx 1.9 に `hx-target-error` が無いため swap 破壊を防ぐ） |
| file_stem パストラバーサルガード | 編集・補填 route には現状 `_require_safe_file_stem` が無い。本 Issue のスコープ外（フォローアップ候補・指摘のみ） |
| 競合の残存 | CLI 別プロセスとの競合は Issue 明記どおり対象外（plus: ファイル last-write-wins は SQLite / OS 範囲） |

## 受け入れ条件との対応

- 編集・補填保存が承認と同一の排他境界で直列化 → Task 2・3 で route を `exclusive_section` に追加。
- watch スキャン中 / pending 中は 409 + 上記メッセージ → Task 1〜3（route）+ Task 4（UI 表示）。
- 通常時の編集・補填は成功し、補填額と補正内容の両方を保持 → 既存テスト
  `test_list_acceptance_row_level_compensation` / `test_list_detail_edit_keeps_compensation` /
  `test_approve_endpoint_updates_and_returns_fragment` が継続 green。
- route / service / controller のテストで排他 409 と成功時データ保持 → Task 5 の新規テスト。