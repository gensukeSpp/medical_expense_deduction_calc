# PR #78 レビュー M3: 実装タスク一覧（raw mtime 単位での評価済みキャッシュ）

## 依存関係

```mermaid
graph LR
    T1[T1: _EVALUATED キャッシュ追加] --> T2[T2: run_cli_approval_for_image 修正]
    T2 --> T3[T3: テスト追加]
    T3 --> T4[T4: ドキュメント更新]
```

**実装順序**: T1 → T2 → T3 → T4。

---

## T1: `_EVALUATED` キャッシュの追加

### 目的

`no_proposal` および `skipped_non_interactive` の結果を raw mtime キーで記録するキャッシュ層を追加する。

### 変更箇所: [`app/cli_approval.py`](app/cli_approval.py)

#### Step 1: `_EVALUATED` set とリセット関数を追加

[`_DECIDED`](app/cli_approval.py:55) の直後（約 65 行目）に以下を追加:

```python
# 「評価済み」セット: no_proposal / skipped_non_interactive を記録し、
# 同一 mtime バージョンの再評価を防ぐ（PR #78 レビュー M3）。
# キーは canonical raw パス（{stem}_{mtime}-raw_data.json）。
_EVALUATED: set[str] = set()


def reset_evaluation_cache() -> None:
    """評価済みセットを空にする。テスト分離用。"""
    _EVALUATED.clear()
```

#### Step 2: module docstring の更新

モジュール冒頭の docstring に `_EVALUATED` の説明を追加:

```
同じ画像に同じ判断を二度要求しない（2026-12-10 ユーザーフィードバック）。判断（承認 / 拒否 /
キャンセル / approve_failed）はプロセス内で {stem}_{mtime}-raw_data.json パス単位に
記録し、再スキャン（polling watcher のサイクル等）では再表示せず "already_decided" で
抜ける。画像が差し替えられ（mtime 変化）た場合は新しい判断対象になる。

補正案がない画像や非対話環境でも毎サイクル build_proposal が走るのを防ぐため、
"no_proposal" / "skipped_non_interactive" の結果も {stem}_{mtime} キーで
{_EVALUATED} に記録する（PR #78 レビュー M3）。これにより同一バージョンの
画像に対する不要な I/O・DB 参照・ログ出力を抑制する。
```

### 検証

- `uv run python -c "from app.cli_approval import _EVALUATED, reset_evaluation_cache; print('OK')"` でインポート確認
- black チェック: `uv run black --check app/cli_approval.py`

---

## T2: `run_cli_approval_for_image` の修正

### 目的

`_EVALUATED` キャッシュをチェック・記録し、`no_proposal` / `skipped_non_interactive` の結果をキャッシュする。

### 変更箇所: [`app/cli_approval.py`](app/cli_approval.py) の `run_cli_approval_for_image()`

#### Step 1: キャッシュチェックの追加

既存の `_DECIDED` チェック（約 246 行目）の直後に `_EVALUATED` チェックを追加:

```python
# PR #78 レビュー M3: 評価済み（no_proposal / skipped_non_interactive）もキャッシュ。
if str(raw_path) in _EVALUATED:
    LOG.info("[cli_approval] already evaluated for %s; skip re-evaluation", raw_path)
    return "already_evaluated"
```

#### Step 2: キャッシュ記録の追加

`run_cli_approval()` の戻り値を受け取る部分（約 272-282 行目）を修正:

```python
        status = run_cli_approval(
            ocr_entries,
            structured,
            db_path,
            structured_path,
            receipt_id,
            asker=asker,
            display=display,
            can_prompt=can_prompt,
            service=service,
        )

        # PR #78 レビュー M3: no_proposal / skipped_non_interactive もキャッシュ。
        if status in ("no_proposal", "skipped_non_interactive"):
            _EVALUATED.add(str(raw_path))
```

#### Step 3: 戻り値の型注釈更新

[`CliApprovalStatus`](app/cli_approval.py:35) リテラルに `"already_evaluated"` を追加:

```python
CliApprovalStatus = Literal[
    "no_proposal",
    "skipped_non_interactive",
    "rejected",
    "cancelled",
    "approved",
    "approve_failed",
    "already_decided",
    "already_evaluated",
    "error",
]
```

### 検証

- 単一画像経路で `no_proposal` 返却時に "already_evaluated" が返ることを確認
- mtime 変化時に key が変わり再評価されることを確認

---

## T3: テスト追加

### 目的

`_EVALUATED` キャッシュの動作を検証するテストを追加する。

### 追加テストケース: [`tests/test_cli_approval.py`](tests/test_cli_approval.py)

#### テスト 1: `test_evaluation_cache_no_proposal`

- `build_proposal` が `None` を返す stub で `run_cli_approval_for_image` を呼ぶ
- 初回は "no_proposal" を返す
- 再呼出時は "already_evaluated" を返す

#### テスト 2: `test_evaluation_cache_skipped_non_interactive`

- `can_prompt=False` で `run_cli_approval_for_image` を呼ぶ
- 初回は "skipped_non_interactive" を返す
- 再呼出時は "already_evaluated" を返す

#### テスト 3: `test_evaluation_cache_mtime_change`

- 異なる mtime で 2 回呼出
- key が変わるため両方とも再評価される（"already_evaluated" にならない）

#### テスト 4: `test_reset_evaluation_cache`

- `reset_evaluation_cache()` 呼び出し後に `_EVALUATED` が空になる
- 再呼出時に再評価される

#### テスト 5: `test_evaluation_and_decided_exclusive`

- `no_proposal` の後は `_EVALUATED` に記録され、`_DECIDED` には記録されない
- `approved` の後は `_DECIDED` に記録され、`_EVALUATED` には記録されない

### テスト実行

```bash
uv run pytest tests/test_cli_approval.py -v -k evaluation
```

---

## T4: ドキュメント更新

### 目的

module docstring と必要に応じて spec ファイルを更新する。

### 変更箇所

1. [`app/cli_approval.py`](app/cli_approval.py) の module docstring（T1 で既に記載済み）
2. 必要に応じて `.github/reports/pr-78-review.md` の M3 節に「実装済み」マークを追加

---

## 完了条件

- [x] T1: `_EVALUATED` set と `reset_evaluation_cache()` が追加された
- [x] T2: `run_cli_approval_for_image()` がキャッシュをチェック・記録する
- [x] T3: 全テストが pass する（全 572 件 = 既存 567 件 + 新規 5 件。tasks.md 作成時の見積 559 件より既存テストが増えていた）
- [x] T4: module docstring が更新された
- [x] black チェックが pass する
