# Issue #72 実装タスク（TDD）

実測ベースライン（2026-12-04）: フルスイート **487 passed / 0 failed**。
ファイル別: `tests/test_image_processing_service.py` = **27**、`tests/test_receipt_processor.py` = **11**。

最終期待: **495 passed / 0 failed**（487 + raw_switch 4 + CLI 2 + watcher 2 = 495）。

コミットは**実行前にグループ分けをユーザーに確認**してからまとめて行う（各 Task の commit 手順は
グループ確定後に実行）。日本語の .md を write_file した後は必ず
`uv run python -c "print(open('<path>',encoding='utf-8').read().count(chr(0xFFFD)))"` で
U+FFFD 混入 0 を確認する。

```mermaid
flowchart TD
  A[Task1 raw_switch.py 純関数+unit] --> B[Task2 CLI 統合]
  A --> C[Task3 Watcher 統合]
  B --> D[Task4 挙動確認+命名 doc]
  C --> D
  D --> E[Task5 date anchor 調査+ADR更新]
  E --> F[Task6 ADR Skill 化]
  F --> G[最終フルスイート+コミットグループ提案]
```

---

## Task 1: raw 昇格の純関数 `app/raw_switch.py` を実装

**目的**: 前処理済み raw を正規名へ昇格し、原本を previous に退避する冪等な純関数を作る。

### 1-a: 失敗テストを書く（RED）

`tests/test_raw_switch.py`（新規。`.gitignore` の `test_*.py` に該当し、追加は `git add -f` が必要）:

```python
"""Tests for app/raw_switch.py — promote_preprocessed_raw()."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from app.raw_switch import promote_preprocessed_raw


def _write(path: Path, entries: list) -> None:
    path.write_text(json.dumps(entries), encoding="utf-8")


def test_promote_moves_preprocessed_to_plain_and_archives_original(tmp_path: Path):
    plain = tmp_path / "img_m-raw_data.json"
    pre = tmp_path / "img_m-raw_data.preprocessed.json"
    _write(plain, [{"text": "original"}])
    _write(pre, [{"text": "preprocessed"}])

    result = promote_preprocessed_raw(plain, pre)

    assert result == plain
    assert json.loads(plain.read_text()) == [{"text": "preprocessed"}]
    previous = tmp_path / "img_m-raw_data.previous.json"
    assert json.loads(previous.read_text()) == [{"text": "original"}]


def test_noop_when_preprocessed_missing(tmp_path: Path):
    plain = tmp_path / "img_m-raw_data.json"
    _write(plain, [{"text": "original"}])
    missing = tmp_path / "img_m-raw_data.preprocessed.json"

    assert promote_preprocessed_raw(plain, missing) is None
    assert not (tmp_path / "img_m-raw_data.previous.json").exists()
    assert json.loads(plain.read_text()) == [{"text": "original"}]  # 不変


def test_noop_when_already_promoted(tmp_path: Path):
    plain = tmp_path / "img_m-raw_data.json"
    pre = tmp_path / "img_m-raw_data.preprocessed.json"
    prev = tmp_path / "img_m-raw_data.previous.json"
    _write(plain, [{"text": "current"}])
    _write(pre, [{"text": "new"}])
    _write(prev, [{"text": "old"}])

    assert promote_preprocessed_raw(plain, pre) is None
    assert json.loads(plain.read_text()) == [{"text": "current"}]  # 再昇格しない


def test_rolls_back_on_promote_failure(tmp_path: Path, monkeypatch):
    plain = tmp_path / "img_m-raw_data.json"
    pre = tmp_path / "img_m-raw_data.preprocessed.json"
    _write(plain, [{"text": "original"}])
    _write(pre, [{"text": "preprocessed"}])

    real_rename = os.rename
    calls = {"n": 0}

    def failing_rename(src, dst):
        calls["n"] += 1
        if calls["n"] == 1:
            return real_rename(src, dst)  # 原本->previous は成功
        raise OSError("simulated promote failure")

    monkeypatch.setattr("app.raw_switch.os.rename", failing_rename)

    with pytest.raises(OSError):
        promote_preprocessed_raw(plain, pre)

    assert json.loads(plain.read_text()) == [{"text": "original"}]  # 巻き戻しで復元
    assert not (tmp_path / "img_m-raw_data.previous.json").exists()
```

### 1-b: 実装（GREEN）

`app/raw_switch.py`:

```python
"""Promote the preprocessed raw OCR file to the canonical name (Issue #72).

The Web feedback path resolves OCR boxes for template learning by the canonical
name ``{stem}_{mtime}-raw_data.json`` (ocr_coordinate_service.py:49-55 lists it
first; receipt_file_repository.load_raw_data globs it). When OCR was re-run under
preprocessing, the best boxes live in ``-raw_data.preprocessed.json``, so the
plain-named file is stale. After structured data is generated from the
preprocessed raw, promote it to the canonical name and archive the original as
``-raw_data.previous.json``.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


def promote_preprocessed_raw(plain_path: Path, preprocessed_path: Path) -> Optional[Path]:
    """Promote preprocessed raw to the canonical -raw_data.json name (Issue #72).

    Renames ``preprocessed_path`` -> ``plain_path`` and archives the previous
    plain file as ``<stem>-raw_data.previous.json``. Idempotent: no-op and returns
    None when either file is missing or a previous file already exists. On a
    rename failure the original plain file is never lost (best-effort rollback).

    Args:
        plain_path: canonical ``{stem}_{mtime}-raw_data.json`` path.
        preprocessed_path: ``{stem}_{mtime}-raw_data.preprocessed.json`` path.

    Returns:
        The canonical path after promotion, or None when nothing was promoted.
    """
    if not plain_path.exists() or not preprocessed_path.exists():
        return None
    previous_path = Path(str(plain_path).replace("-raw_data.json", "-raw_data.previous.json"))
    if previous_path.exists():
        logger.info("Promotion already applied; previous file exists: %s", previous_path)
        return None
    try:
        os.rename(plain_path, previous_path)
    except OSError:
        logger.exception("Failed to archive %s to %s", plain_path, previous_path)
        raise
    try:
        os.rename(preprocessed_path, plain_path)
    except OSError:
        # 原本を復元: archive を戻すことで canonical ファイルを再構築する
        try:
            os.rename(previous_path, plain_path)
        except OSError:
            logger.exception("Rollback failed for %s; original preserved at %s", plain_path, previous_path)
        logger.exception("Failed to promote %s to %s; rolled back", preprocessed_path, plain_path)
        raise
    logger.info("Promoted %s -> %s (original archived to %s)", preprocessed_path, plain_path, previous_path)
    return plain_path
```

### 1-c: 検証

```bash
uv run pytest tests/test_raw_switch.py -q
# 期待: 4 passed in ...
```

```bash
uv run pytest -q
# 期待: 491 passed / 0 failed（487 + 4）
```

### 1-d: コミット（グループ確定後）

`git add -f tests/test_raw_switch.py app/raw_switch.py && git commit -m "feat #72: raw_switch.py 昇格ヘルパー + unit test"`

---

## Task 2: CLI 経路（`ImageProcessingService.process()`）へ昇格統合

**目的**: CLI/Path A で structured 生成成功時に正規名へ昇格し、失敗時は昇格しないことを固定。

### 2-a: 失敗テストを書く（RED）

`tests/test_image_processing_service.py` の `TestProcessPreprocessRetry` に追加（既存 import 済みの
`json` / `patch` を使用）:

```python
    def test_promotes_preprocessed_raw_after_successful_extraction(
        self, service: ImageProcessingService, image_path: Path, output_dir: Path, tmp_path: Path
    ):
        mtime = int(image_path.stat().st_mtime)
        raw_path = output_dir / f"receipt-001_{mtime}-raw_data.json"
        preprocessed_raw_path = output_dir / f"receipt-001_{mtime}-raw_data.preprocessed.json"
        processed_dir = tmp_path / "processed"
        processed_dir.mkdir()

        with (
            patch.object(service, "_run_ocr"),
            patch.object(service, "_get_topmost_confidence", return_value=(True, 0.5)),
            patch.object(service, "_preprocess_and_retry", return_value=preprocessed_raw_path),
            patch.object(service, "_normalize_coords", return_value=False),
            patch.object(service, "_parse_structured", return_value={"clinic": "A"}),
            patch.object(service, "_apply_low_confidence_flag"),
            patch("app.raw_switch.promote_preprocessed_raw") as mock_promote,
        ):
            service.process(
                image_path,
                output_dir,
                model="mock",
                db_path=None,
                processed_dir=processed_dir,
                preprocess_mode="clahe+adaptive",
            )

        mock_promote.assert_called_once_with(raw_path, preprocessed_raw_path)

    def test_does_not_promote_when_extraction_failed(
        self, service: ImageProcessingService, image_path: Path, output_dir: Path, tmp_path: Path
    ):
        mtime = int(image_path.stat().st_mtime)
        raw_path = output_dir / f"receipt-001_{mtime}-raw_data.json"
        preprocessed_raw_path = output_dir / f"receipt-001_{mtime}-raw_data.preprocessed.json"
        processed_dir = tmp_path / "processed"
        processed_dir.mkdir()

        with (
            patch.object(service, "_run_ocr"),
            patch.object(service, "_get_topmost_confidence", return_value=(True, 0.5)),
            patch.object(service, "_preprocess_and_retry", return_value=preprocessed_raw_path),
            patch.object(service, "_normalize_coords", return_value=False),
            patch.object(service, "_parse_structured", return_value=None),
            patch.object(service, "_apply_low_confidence_flag"),
            patch("app.raw_switch.promote_preprocessed_raw") as mock_promote,
        ):
            service.process(
                image_path,
                output_dir,
                model="mock",
                db_path=None,
                processed_dir=processed_dir,
                preprocess_mode="clahe+adaptive",
            )

        mock_promote.assert_not_called()
```

実行して **2 failed**（`ModuleNotFoundError: app.raw_switch` 相当）を確認してから実装する。

### 2-b: 実装（GREEN）

`app/services/image_processing_service.py` の `process()`。現在の末尾は:

```python
        if low_confidence:
            self._apply_low_confidence_flag(image_path, output_dir, mtime)
```

この直後に追加:

```python
        # Issue #72: structured data 生成成功時のみ、前処理済み raw を正規名へ昇格する。
        # 後続の Web フィードバック/テンプレート学習が正規名 -raw_data.json で box を参照するため、
        # 前処理結果を canonical に反映し原本は -raw_data.previous.json に退避する。
        # （前処理なし＝active_raw_path == output_json_path のときは何もしない）
        if structured is not None and active_raw_path != output_json_path:
            try:
                from app.raw_switch import promote_preprocessed_raw

                promote_preprocessed_raw(output_json_path, active_raw_path)
            except Exception:
                logger.exception("Failed to promote preprocessed raw for %s", output_json_path)
```

### 2-c: 検証

```bash
uv run pytest tests/test_image_processing_service.py -q
# 期待: 29 passed（27 + 2）
```

```bash
uv run pytest -q
# 期待: 493 passed / 0 failed
```

### 2-d: コミット（グループ確定後）

`git commit -m "feat #72: CLI 経路へ前処理 raw 昇格を統合"`（Task 3 の後、watcher テストとまとめて 1 コミット可）

---

## Task 3: Watcher 経路（`ReceiptProcessor._sync_process()`）へ昇格統合

**目的**: Path B（Watcher）でも同じ昇格を適用し、失敗時は昇格しないことを固定。

### 3-a: 失敗テストを書く（RED）

`tests/test_receipt_processor.py` の `TestSyncProcess` に追加（既存の
`@patch("app.ocr_pipeline.process_image")` / `@patch("app.structural_parser.process_input_json")`
のパターンを踏襲）:

```python
    @patch("app.raw_switch.promote_preprocessed_raw")
    @patch(
        "app.coord_normalizer.normalize_coordinates",
        return_value={"normalized": False, "low_confidence": False, "topmost_confidence": 0.95},
    )
    @patch("app.ocr_pipeline.process_image")
    @patch("app.structural_parser.process_input_json", return_value={"clinic": "A"})
    def test_promotes_preprocessed_raw_after_successful_extraction(
        self,
        mock_process_input_json,
        mock_process_image,
        mock_normalize_coordinates,
        mock_promote,
        processor: ReceiptProcessor,
        image_path: Path,
    ):
        # 有効画像で OCR 0 行の場合、process_image は出力 raw JSON を書く（Issue #60 ガード対策）
        def write_raw(image_path, output_json_path, **kwargs):
            output_json_path.parent.mkdir(parents=True, exist_ok=True)
            output_json_path.write_text("[]")
            return []

        mock_process_image.side_effect = write_raw
        processor.processed_dir = processor.file_repository.processed_dir
        processor.preprocess_mode = "clahe"
        processor.preprocess_force = True
        processor.target_short_side = 1200
        processor.output_dir.mkdir(parents=True, exist_ok=True)

        result = processor._sync_process(image_path)

        assert result is True
        mtime = int(image_path.stat().st_mtime)
        output_json_path = processor.output_dir / f"{image_path.stem}_{mtime}-raw_data.json"
        preprocessed_raw_path = processor.output_dir / f"{image_path.stem}_{mtime}-raw_data.preprocessed.json"
        mock_promote.assert_called_once_with(output_json_path, preprocessed_raw_path)

    @patch("app.raw_switch.promote_preprocessed_raw")
    @patch(
        "app.coord_normalizer.normalize_coordinates",
        return_value={"normalized": False, "low_confidence": False, "topmost_confidence": 0.95},
    )
    @patch("app.ocr_pipeline.process_image")
    @patch("app.structural_parser.process_input_json", return_value=None)
    def test_does_not_promote_when_extraction_failed(
        self,
        mock_process_input_json,
        mock_process_image,
        mock_normalize_coordinates,
        mock_promote,
        processor: ReceiptProcessor,
        image_path: Path,
    ):
        def write_raw(image_path, output_json_path, **kwargs):
            output_json_path.parent.mkdir(parents=True, exist_ok=True)
            output_json_path.write_text("[]")
            return []

        mock_process_image.side_effect = write_raw
        processor.processed_dir = processor.file_repository.processed_dir
        processor.preprocess_mode = "clahe"
        processor.preprocess_force = True
        processor.output_dir.mkdir(parents=True, exist_ok=True)

        result = processor._sync_process(image_path)

        assert result is True
        mock_promote.assert_not_called()
```

実行して **2 failed** を確認してから実装する。

### 3-b: 実装（GREEN）

`app/services/receipt_processor.py` の `_sync_process()`。現在は:

```python
                # Set low_confidence flag in structured data if needed
                if low_confidence:
                    ...
                    except Exception:
                        LOG.exception("Failed to set low_confidence flag for %s", output_json_path)

                # Cleanup resized image
                if resized_path and resized_path.exists():
                    self.file_repository.cleanup_file(resized_path)
```

low_confidence flag ブロック直後（`# Cleanup resized image` の前）に追加:

```python
                # Issue #72: structured data 生成成功時のみ、前処理済み raw を正規名へ昇格する。
                # 後続の Web フィードバック/テンプレート学習が正規名 -raw_data.json で box を参照するため、
                # 前処理結果を canonical に反映し原本は -raw_data.previous.json に退避する。
                if structured is not None and active_raw_path != output_json_path:
                    try:
                        from app.raw_switch import promote_preprocessed_raw

                        promote_preprocessed_raw(output_json_path, active_raw_path)
                    except Exception:
                        LOG.exception("Failed to promote preprocessed raw for %s", active_raw_path)
```

### 3-c: 検証

```bash
uv run pytest tests/test_receipt_processor.py -q
# 期待: 13 passed（11 + 2）
```

```bash
uv run pytest -q
# 期待: 495 passed / 0 failed
```

### 3-d: コミット（グループ確定後）

`git commit -m "feat #72: Watcher 経路へ前処理 raw 昇格を統合"`

---

## Task 4: low-confidence/失敗時挙動の確認と命名規則 doc 更新

**目的**: 受理条件「low confidence 時は学習をスキップする動作がテストで確認される」「データ保全」を
既存テストで担保し、命名規則を doc に反映する。コード変更はこの Task では**無し**。

### 4-a: 挙動確認（既存テストが担保）

```bash
uv run pytest tests/test_image_processing_service.py -q
# 期待: 29 passed。以下をこの中で担保されていることとして確認:
#  - 前処理済みが low confidence でも _apply_low_confidence_flag が従来どおり走る
#    （test_low_confidence_triggers_preprocess_retry_keeps_both_raw 等）
#  - 昇格は _apply_low_confidence_flag とは独立（flag 付与が先、昇格が後）
```

```bash
uv run pytest -q
# 期待: 495 passed / 0 failed
```

### 4-b: 命名規則 doc 更新

`.hermes/rules/ocr-preprocessing.md` の出力命名部に「Issue #72: 前処理昇格」を追記:

```markdown
### Issue #72: 前処理済み raw の正規名昇格

- structured data 生成**成功後**、`{stem}_{mtime}-raw_data.preprocessed.json` を
  正規名 `{stem}_{mtime}-raw_data.json` へ昇格し、原本は
  `{stem}_{mtime}-raw_data.previous.json` に退避する（前処理なし画像は不変）。
- 昇格により、正規名で raw box を参照するテンプレート補正・学習（Web フィードバック）が
  前処理の OCR 結果を利用できる。
- `-raw_data.preprocessed.json` は昇格後に存在しない（`-raw_data.json` へ rename）。
  structured_data.json の命名（`{stem}_{mtime}-structured_data.json`）は不変。
- low_confidence 判定と `low_confidence: true` フラグ付与は昇格と独立で従来どおり。
```

`AGENTS.md` の「出力ファイル命名」要点（「前処理済み raw JSON: `{stem}_{mtime}-raw_data.preprocessed.json`」
の行）に追記: 「前処理後: 前処理済みを `{stem}_{mtime}-raw_data.json` へ昇格し原本を
`{stem}_{mtime}-raw_data.previous.json` に退避（Issue #72）。詳細は `.hermes/rules/ocr-preprocessing.md`」。

### 4-c: 検証

```bash
uv run python -c "print(open('.hermes/rules/ocr-preprocessing.md',encoding='utf-8').read().count(chr(0xFFFD)))"
# 期待: 0
```

### 4-d: コミット（グループ確定後）

`git commit -m "docs #72: previous.json 命名規則と ADR 001 更新"`（Task 5 の ADR 更新とまとめて 1 コミット可）

---

## Task 5: date anchor 使用箇所の網羅調査・分類と ADR 001 更新

**目的**: ADR 001 の段階整理を実施。調査結果を分類表にまとめ、ADR 001 に反映する。既存テストは green 維持。

### 5-a: 調査（read-only）

```bash
uv run - <<'EOF'
import subprocess, re
# 早い grep で使用箇所を網羅（search_files と同等の確認）
EOF
# 実際には search_files で以下を全検索し、ファイル・行・用途を列挙する:
#   pattern: date_anchor|coord_basis|apply_date_anchor_normalization|apply_date_basis_force|ANCHOR_UNRESOLVED|_shift_correction_to_date_basis|shift_template_coords
```

`tasks/issue_72/date_anchor_survey.md`（**調査成果物**）を作成し、各箇所を分類:

| 分類 | 判定 | 扱い |
|------|------|------|
| 削除可能（安全） | 既存テスト green かつ他機能非依存 | 削除 or デッドコード注記 |
| 保留（理由あり） | date-basis 動作を assert するテストが green 要求 | 残す理由＋次策を ADR に記録 |
| deprecated 化 | 検証専用の | 注記のみ、削除しない |

**想定される保留箇所（仮説・実装時に再確認）**:
- `image_processing_service.py:90-100` / `receipt_processor.py:230-244`（date anchor + force 呼び出し）
  → `test_*anchor*` / `TestDateBasisForceIntegration` が green 要求 → 保留
- `app/template_feedback.py:78-108,170`（date 基準修正・`_shift_correction_to_date_basis`）
  → Issue #51 の date-basis 修正テストが green 要求 → 保留
- `app/structural_parser.py:164,184`（coord_basis ガード・date テンプレ除外）→ 保留
- `app/verify_date_anchor.py` → deprecated 注記で温存（既存 README/AGENTS 参照維持）

### 5-b: ADR 001 更新

`docs/adr/001_date-anchor-abandoned-topmost-maintained.md`:
- `status: Implemented` を維持し、`date` 欄の下に `updated: "2026-12-04"` を追記。
- Consequences に以下を追記:
  - Issue #64（topmost 強化案 ii の `template_history` 参照判定）は `app/services/template_history_reference.py`
    として実装済み。y-span 比率（0.25）で異常判定し表示のみ。
  - Issue #72 で前処理済み raw を正規名へ昇格し、テンプレート学習が前処理結果を使うようにした。
  - date anchor の段階整理調査（`tasks/issue_72/date_anchor_survey.md`）の結果:
    現状 date-basis 動作を assert する既存テストが green 要求である限り安全に削除できる構造分岐は無く、
    `verify_date_anchor.py` は deprecated 注記で温存。各残置箇所は「残す理由＋次策」を survey 表に記録した。
    構造削除は次期 topmost 強化（Issue 起票時に）で再評価する。

### 5-c: 検証

```bash
uv run pytest -q
# 期待: 495 passed / 0 failed（調査・ADR 更新はコード非依存）
```

```bash
uv run python -c "print(open('docs/adr/001_date-anchor-abandoned-topmost-maintained.md',encoding='utf-8').read().count(chr(0xFFFD)))"
# 期待: 0
```

### 5-d: コミット（グループ確定後）

`git commit -m "docs #72: ADR 001 状態更新と date anchor 段階整理調査"`（survey 成果物込み）

---

## Task 6: ADR 001 を issue 計画 Skill に統合（Skill 化）

**目的**: 今後の Issue の合意形成として「date anchor 断念・topmost 基準維持」を Skill に固定し、
将来の date anchor 前提提案をデフォルトで行わない仕組みを作る。**git 外**（profile 書き込み）。

### 6-a: 実装（`skill_manage`）

Skill `medical-exp-receipt-issue-planning` に以下を追加:

1. 節（SKILL.md 本体）— 「## ADR 001 合意事項（date anchor）」:
   - date anchor は断念済み・topmost 基準が正（`docs/adr/001_*.md`）。
   - 新機能で date anchor 前提の提案をする場合は、その旨を明示し**ユーザーの承認を得ること**。
     承認なしで date anchor 前提で進めるのは不可。topmost の補正値維持を既定とする。
   - 参照: `references/adr-001-consensus.md`。
2. Pitfall 追加: 「date anchor 前提の提案は ADR 001 違反。`coord_basis`/`apply_date_*` を
   前提として設計を始める前に、ADR 001 合意事項を確認しユーザー承認を得る」。
3. reference ファイル `references/adr-001-consensus.md` — ADR 001 の決定・consequences・
   段階整理の現状（#64/#72）。SKILL.md 本体は最小要約に留め、詳細はこの reference に置く。

### 6-b: 検証

```bash
skill_view(name='medical-exp-receipt-issue-planning')   # 節・pitfall・reference の存在を確認
```

### 6-c: コミット

git 外（profile スキル）。コミット不要。plan.md のコミットグループに含めない。

---

## 最終検証とコミットグループ提案

```bash
uv run pytest -q
# 期待: 495 passed / 0 failed（487 + 4 + 2 + 2）
```

```bash
git status --short   # 変更ファイル一覧の確認
git diff --stat      # 差分の概算確認
```

コミットグループ提案（実行前にユーザー確認）:
1. `feat #72: raw_switch.py 昇格ヘルパー + unit test` — `app/raw_switch.py`, `tests/test_raw_switch.py`
   （`git add -f` 必要）
2. `feat #72: CLI / Watcher 経路へ前処理 raw 昇格を統合` — `app/services/image_processing_service.py`,
   `app/services/receipt_processor.py`, `tests/test_image_processing_service.py`, `tests/test_receipt_processor.py`
3. `docs #72: previous.json 命名規則と ADR 001 更新` — `.hermes/rules/ocr-preprocessing.md`, `AGENTS.md`,
   `docs/adr/001_*.md`, `tasks/issue_72/date_anchor_survey.md`
（Skill 化は git 外なので含まない）

ユーザーが希望するまで**自動コミットしない**。グループ・メッセージ確定後にまとめてコミットする。