"""Promote the preprocessed raw OCR file to the canonical name (Issue #72).

The Web feedback path resolves OCR boxes for template learning by the canonical
name ``{stem}_{mtime}-raw_data.json`` (ocr_coordinate_service.py lists it
first; receipt_file_repository.load_raw_data globs it). When OCR was re-run
under preprocessing, the best boxes live in ``-raw_data.preprocessed.json``, so
the plain-named file is stale. After structured data is generated from the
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
    plain file as ``<stem>-raw_data.previous.json``. When a previous file
    already exists (same image re-run), the promotion still happens: the
    preprocessed file overwrites the plain file via ``os.replace`` while the
    previous file is kept untouched (the first original is preserved). This is
    because a CLI re-run overwrites the plain file with a fresh
    non-preprocessed raw, which would leave the canonical name stale.
    No-op and returns None when either file is missing. On a rename failure in
    the first-run path the original plain file is never lost (best-effort
    rollback).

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
        # 再実行 (PR #73 レビュー H1): previous は初回原本を保持し上書きしない。
        # plain は CLI 再実行の _run_ocr で前処理なし raw に上書きされているため、
        # 前処理済み raw を plain へ上書きして昇格をやり直す。
        # os.replace は原子的なので失敗時も plain は無傷（rollback 不要）。
        try:
            os.replace(preprocessed_path, plain_path)
        except OSError:
            logger.exception("Failed to re-promote %s to %s", preprocessed_path, plain_path)
            raise
        logger.info(
            "Re-promoted %s -> %s (previous kept as first original: %s)",
            preprocessed_path,
            plain_path,
            previous_path,
        )
        return plain_path
    try:
        os.rename(plain_path, previous_path)
    except OSError:
        logger.exception("Failed to archive %s to %s", plain_path, previous_path)
        raise
    try:
        os.rename(preprocessed_path, plain_path)
    except OSError:
        # 原本を復元: archive を戻すことで canonical ファイルを再構築する
        # ※ os.replace を使うのはテスト都合（test_rolls_back_on_promote_failure が
        #   os.rename を monkeypatch するため、rollback を os.rename にすると
        #   monkeypatch の影響を受ける）。POSIX では os.rename と os.replace は同じ
        #   rename(2) であり、障害耐性に差は無い。
        try:
            os.replace(previous_path, plain_path)
            logger.exception("Failed to promote %s to %s; rolled back", preprocessed_path, plain_path)
        except OSError:
            # rollback 失敗時は canonical raw が存在しないまま処理が継続し、後続の
            # raw 読込は previous を拾わない。運用者が発見できるよう canonical 不在と
            # 原本の所在を明示する。
            logger.exception(
                "Failed to promote %s to %s and rollback failed: canonical raw %s is missing; "
                "original preserved at %s",
                preprocessed_path,
                plain_path,
                plain_path,
                previous_path,
            )
        raise
    logger.info("Promoted %s -> %s (original archived to %s)", preprocessed_path, plain_path, previous_path)
    return plain_path
