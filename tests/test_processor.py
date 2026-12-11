"""Issue #77: CLI 単一画像処理（app/processor.py）の承認フックのテスト。"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

from app.processor import process_single_image


def _write_image(tmp_path: Path) -> Path:
    p = tmp_path / "IMG_1.jpg"
    p.write_bytes(b"fake-image")
    return p


def test_single_image_runs_cli_approval_when_db_set(tmp_path):
    image = _write_image(tmp_path)
    output_dir = tmp_path / "out"
    db_path = tmp_path / "db.sqlite3"
    with (
        patch("app.processor.ImageProcessingService") as svc_cls,
        patch("app.cli_approval.run_cli_approval_for_image") as approval,
    ):
        svc_cls.return_value.process = MagicMock()
        process_single_image("IMG_1.jpg", tmp_path, output_dir, tmp_path / "processed", "mock", db_path, MagicMock())
        approval.assert_called_once()
        args = approval.call_args.args
        assert args[0] == image
        assert args[1] == output_dir
        assert args[2] == db_path


def test_single_image_skips_approval_without_db(tmp_path):
    _write_image(tmp_path)
    with (
        patch("app.processor.ImageProcessingService") as svc_cls,
        patch("app.cli_approval.run_cli_approval_for_image") as approval,
    ):
        svc_cls.return_value.process = MagicMock()
        process_single_image(
            "IMG_1.jpg", tmp_path, tmp_path / "out", tmp_path / "processed", "mock", None, MagicMock()
        )
        approval.assert_not_called()


def test_single_image_approval_hook_exception_does_not_abort(tmp_path):
    """PR #78 レビュー M2: 承認フックの例外で処理成功後が異常終了しない（sys.exit しない）。"""
    _write_image(tmp_path)
    with (
        patch("app.processor.ImageProcessingService") as svc_cls,
        patch("app.cli_approval.run_cli_approval_for_image", side_effect=RuntimeError("hook failed")),
    ):
        svc_cls.return_value.process = MagicMock()
        # 例外が伝播せず正常 return すること（exit code 非 0 を防ぐ）
        process_single_image(
            "IMG_1.jpg",
            tmp_path,
            tmp_path / "out",
            tmp_path / "processed",
            "mock",
            tmp_path / "db.sqlite3",
            MagicMock(),
        )
        svc_cls.return_value.process.assert_called_once()
