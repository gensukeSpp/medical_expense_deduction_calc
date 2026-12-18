# medical-exp-deduction-calc

軽量な領収書 OCR パイプライン (PaddleOCR ベース)。医療費控除の確定申告に向けた、領収書の読み取りとデータ入力の簡略化を目的としたアプリです。

## 機能概要

領収書画像を入力すると、次の流れで構造化データを生成します。

```
画像投入 -> OCR (PaddleOCR, テキスト + 座標) -> クリニック名特定 ->
過去テンプレートの座標補正値を適用 -> 日付 / 金額等の抽出・正規化 ->
JSON 出力 + (DB 連携時) SQLite へ保存
```

主な機能:

- **OCR 抽出**: PaddleOCR (lang=japan, CPU デフォルト) で領収書画像からテキストと座標を取得し、日付・金額・クリニック名等を抽出して正規化
- **テンプレート学習**: クリニックごとに座標テンプレートを DB に蓄積し、2 回目以降は座標補正値で精度を改善。ユーザーの Web 修正内容もフィードバックとして学習
- **フォルダ監視**: 指定ディレクトリに画像が保存されると自動処理 (polling / watchdog inotify)。処理済み・失敗画像は各ディレクトリへ移動
- **CLI 承認**: template_history 補正案が生成された場合、対話プロンプトで承認 / 拒否を選択可能 (既定は「いいえ」= 安全側)
- **Web UI**: 月別一覧表示、フィールド修正、クリニックテンプレート管理、watch 操作パネル

本リポジトリは Phase 1 (読み込み、抽出、修正、キャッシュ) のみを実装しています。医療費控除額の計算 (Phase 2) は未着手です。

## セットアップ

依存管理は uv を使用します。

```bash
# 依存のインストール (uv.lock / pyproject.toml から)
uv sync

# もしくは従来の venv + pip の場合
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## CLI 使い方

すべて `uv run python main.py ...` で実行します。

```bash
# 単一画像処理
uv run python main.py --input-dir ~/Downloads/receipts --image-name IMG_001.jpg

# 単一画像処理 + 前処理 (低Confidence時に自動 / 強制)
uv run python main.py --input-dir ~/Downloads/receipts --image-name IMG_001.jpg \
    --preprocess-mode clahe+adaptive --preprocess-force

# 既存 OCR JSON から構造データ生成
uv run python main.py --input-json output_json/IMG-raw_data.json --db-path data/db.sqlite3

# フォルダ監視 (polling)
uv run python main.py --watch --input-dir ~/Downloads/receipts --poll-interval 10

# フォルダ監視 (watchdog inotify)
uv run python main.py --watch --use-watchdog --input-dir ~/Downloads/receipts

# 1 回だけスキャンして終了
uv run python main.py --watch --input-dir ~/Downloads/receipts --run-once

# Web UI 起動
uv run python main.py --serve --port 8000 --db-path data/db.sqlite3
```

### 引数一覧

| 引数                   | 説明                                                                 | デフォルト              |
| ---------------------- | -------------------------------------------------------------------- | ----------------------- |
| `--input-dir`          | 入力画像ディレクトリ                                                 | `~/Downloads/receipts`  |
| `--image-name`         | 単一画像処理 (ファイル名)                                            | None                    |
| `--output-dir`         | JSON 出力先                                                          | `output_json`           |
| `--input-json`         | 既存 OCR JSON 処理                                                   | None                    |
| `--model`              | LLM モデル名 or `mock`                                               | `mock`                  |
| `--watch`              | フォルダ監視モード                                                   | False                   |
| `--use-watchdog`       | watchdog (inotify) 使用                                              | False                   |
| `--processed-dir`      | 処理済み画像先 / 前処理済み画像保存先                                | `processed`             |
| `--failed-dir`         | 失敗画像先                                                           | `failed`                |
| `--poll-interval`      | ポーリング間隔 (秒)                                                  | 10                      |
| `--run-once`           | 1 回スキャンして終了                                                 | False                   |
| `--retries`            | 失敗時のリトライ回数                                                 | 1                       |
| `--db-path`            | SQLite パス (指定時のみ DB へ保存)                                   | None                    |
| `--serve`              | Web UI サーバー起動 (他の処理オプションは無視)                       | False                   |
| `--host`               | Web サーバーホスト (ループバックのみ許可)                            | `127.0.0.1`             |
| `--port`               | Web サーバーポート                                                   | 8000                    |
| `--preprocess-mode`    | 前処理モード: `none` / `clahe` / `adaptive` / `clahe+adaptive`        | `none`                  |
| `--preprocess-force`   | Confidence に関係なく前処理を強制適用 (`--preprocess-mode` ≠ none 時のみ) | False              |
| `--target-short-side`  | リサイズ時、短辺の目標サイズ (px)                                    | 960                     |

### 出力ファイル

`--output-dir` (既定 `output_json/`) 配下に以下の JSON が作成されます。

- raw JSON: `{image_stem}_{mtime}-raw_data.json`
- 構造化データ: `{image_stem}_{mtime}-structured_data.json`
- 低 Confidence 時の前処理再試行では、前処理済み raw JSON が生成本体に昇格し、原本は `-raw_data.previous.json` に退避します。前処理済み画像は `processed/preprocessed_{画像名}` に保存されます。

画像は処理後に `processed/` へ移動、読込不能など失敗時は `failed/` へ移動します。

### template_history 補正の CLI 承認

`--db-path` を指定して単一画像処理 / フォルダ監視を実行したとき、参照判定に適合し補正差分がある場合のみ、`name` / `amount` の補正案 (補正前 -> 補正後) を表示して承認確認を行います。質問の既定は「いいえ」= 安全側で、「はい」を選んだ場合のみテンプレートの座標補正値と受信レシートの structured data が更新されます。拒否 / キャンセル / 非対話環境では DB を変更せず処理を継続します。

対話を伴うため、フォルダ監視は polling または `--run-once` での利用を推奨します。`--input-json` 経路では表示のみ (更新なし)、`--serve` 経由の Watcher は対象外です。

### Web UI の要点

- `--serve` では OCR を遅延初期化するため起動が高速 (PaddleOCR は初回スキャン時に生成)
- 操作パネルは選択＝確定 (指定フォルダ・前処理・DB ファイル選択、watch ON/OFF)
- 画像アップロードは指定フォルダへのコピーのみ。処理は watch のポーリングが実施
- セキュリティ上の制約: 起動はループバックホストのみ (`0.0.0.0` 等は起動拒否)、指定フォルダはホームディレクトリ配下のみ、同名画像の再読み込みは上書きしない

## 開発

- Python 3.11 を推奨。pyenv を使って切り替えるか、システム Python を利用してください。
- テスト実行: pytest (実行時は `PYTHONPATH=. pytest` や `python -m pytest` を使用してください)
- コード整形: `black .` (pyproject.toml の設定に従う)
- アーキテクチャ・設計判断の詳細は `AGENTS.md`、開発環境セットアップは `docs/DEVELOPMENT.md` を参照してください。

## データベース (SQLite)

このアプリケーションは、抽出したデータや OCR 座標、ユーザーの修正データを永続化するために SQLite を使用します。

### 1. 初期化

以下のコマンドを実行して、データベースファイルを初期化しテーブルスキーマを作成します。

```bash
python -m app.db_migrations init --db-path data/db.sqlite3
```

### 2. データ永続化の有効化

CLI モードで結果をデータベースに保存するには、`--db-path` オプションを指定して実行します。

```bash
python main.py --input-json <path_to_ocr_json> --db-path data/db.sqlite3
```

※ `--db-path` を指定しない場合、DB への書き込みは行われず、既存の JSON ファイル出力のみが行われます。

### 3. バックアップとデータ移行の注意点

- **バックアップ**: データベースは単一のファイル (`data/db.sqlite3`) に保存されます。バックアップを行う場合は、このファイルを別の安全な場所にコピーしてください。
- **データ移行 (マイグレーション)**: スキーマに変更がある場合は、`docs/schema.sql` を更新し、移行スクリプトを拡張するか手動で `ALTER TABLE` などを実行してください。本番環境のデータが上書きされないよう注意してください。
- **同時アクセス**: SQLite はファイルロックを使用するため、複数のプロセスから同時に書き込みを行うと `database is locked` エラーが発生することがあります。本番運用では書き込み要求が重ならないようにするか、タイムアウト設定を適切に行ってください。

## 追加情報

- 要件定義: `要件定義書.md`
- スキーマ: `docs/schema.sql`
- 開発環境: `docs/DEVELOPMENT.md`
- ~~アーキテクチャスナップショット: `docs/architecture/` 配下~~
