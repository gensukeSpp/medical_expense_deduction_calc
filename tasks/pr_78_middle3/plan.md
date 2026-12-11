# PR #78 レビュー M3: raw mtime 単位での評価済みキャッシュ

## 背景

PR #78 レビュー M3 では、「未判断の画像が毎サイクル再評価され、ログと I/O が増え続ける」問題が指摘された。

現状 [`run_cli_approval_for_image()`](app/cli_approval.py:202) で `_DECIDED` に記録されるのは「判断ステータス」（approved/rejected/cancelled/approve_failed/error）のみである。`no_proposal`（補正案なし）や `skipped_non_interactive`（非対話）は記録されないため、ウォッチャーの毎サイクルで同じ画像に対して `build_proposal()` が再実行され、DB 参照・ファイル読込・ログ出力が増え続ける。

## 解決策: `_EVALUATED` キャッシュの追加

`_DECIDED` とは別のキャッシュ層 `_EVALUATED` を導入し、`no_proposal` や `skipped_non_interactive` の結果も raw mtime キーで記録する。画像が差し替えられて mtime が変化した場合のみ再評価される。

### 設計判断

| 項目 | 決定内容 |
|------|----------|
| キャッシュキー | `{stem}_{mtime}` （既存の `_DECIDED` と同一形式） |
| キャッシュ保存先 | プロセス内 `set[str]` （H1 の永続化とは別レイヤー） |
| キャッシュ有効期限 | 無限（mtime 変化まで有効） |
| ログレベル | 変更なし（INFO のまま維持） |
| リセット関数 | `reset_evaluation_cache()` を追加（テスト分離用） |

### 動作フロー

```mermaid
graph TD
    A[run_cli_approval_for_image 呼出] --> B{key in _EVALUATED?}
    B -->|Yes| C["already_evaluated" を返す]
    B -->|No| D[build_proposal 実行]
    D --> E{proposal is None?}
    E -->|Yes| F["no_proposal" を返し _EVALUATED に記録]
    E -->|No| G{corrections empty?}
    G -->|Yes| H["no_proposal" を返し _EVALUATED に記録]
    G -->|No| I{can_prompt?}
    I -->|No| J["skipped_non_interactive" を返し _EVALUATED に記録]
    I -->|Yes| K[承認フロー実行]
    K --> L[判断ステータスを _DECIDED に記録]
```

### 変更範囲

| ファイル | 変更内容 |
|----------|----------|
| [`app/cli_approval.py`](app/cli_approval.py) | `_EVALUATED` set 追加、`reset_evaluation_cache()` 追加、`run_cli_approval_for_image()` の修正 |
| [`tests/test_cli_approval.py`](tests/test_cli_approval.py) | キャッシュ動作のテスト追加 |

## テスト方針

1. **キャッシュ記録**: `no_proposal` 返却時に `_EVALUATED` に key が記録される
2. **キャッシュヒット**: 同一 key で再呼出時に "already_evaluated" を返す
3. **mtime 変化時**: key が変わるので再評価される
4. **リセット関数**: `reset_evaluation_cache()` でキャッシュが空になる
5. **判断ステータスとの共存**: 同一画像が `_DECIDED` と `_EVALUATED` の両方に記録されることがない（排他）

## ドキュメント更新

- module docstring に `_EVALUATED` の説明を追加
- 「同じ画像に同じ判断を二度要求しない」に加えて「評価済み（補正案なし）もキャッシュする」旨を記載
