"""Issue #77: template_history 補正の CLI 承認 UI のテスト。

asker / display / service / can_prompt を注入し、対話（questionary）・実 DB・OCR を
起動せずに判定・分岐を検証する。E2E（run_cli_approval_for_image）は T2 で追加する。
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from app.db_migrations import run_migrations

from app.cli_approval import _resolve_receipt_id, run_cli_approval

SCHEMA_PATH = "docs/schema.sql"


@pytest.fixture
def temp_db(tmp_path: Path) -> Path:
    """スキーマ適用済みの一時 DB ファイルを返す（tests/test_correction_proposal_service.py に倣う）。"""
    db_file = tmp_path / "test_db.sqlite3"
    run_migrations(db_file, SCHEMA_PATH)
    return db_file


def _box(y0: int, y1: int) -> list:
    """4点 box [[x,y],...]（x は 0-100、y は y0-y1 の範囲）。"""
    return [[0, y0], [100, y0], [100, y1], [0, y1]]


def _entry(text: str, y0: int, y1: int) -> dict:
    return {"text": text, "confidence": 0.9, "box": _box(y0, y1)}


def _history() -> dict:
    return {
        "version": 2,
        "coords_corrections": {"name": _box(100, 110), "amount": _box(200, 210)},
    }


def _proposal() -> dict:
    return {
        "clinic": "X",
        "clinic_id": "c1",
        "history": _history(),
        "corrections": {
            "name": {"before": "", "after": "山田太郎"},
            "amount": {"before": 3800, "after": 1450},
        },
        "approved_coords": _history()["coords_corrections"],
    }


def _make_service(build_result=_proposal(), approve_result: bool = True) -> MagicMock:
    svc = MagicMock()
    svc.build_proposal.return_value = build_result
    svc.approve.return_value = approve_result
    return svc


# ── 中核 run_cli_approval ──────────────────────────────


def test_run_returns_no_proposal_without_db():
    svc = _make_service()
    asker = MagicMock(return_value=True)
    status = run_cli_approval([], {"clinic": "X"}, None, Path("/x/s.json"), "R1", asker=asker, service=svc)
    assert status == "no_proposal"
    svc.build_proposal.assert_not_called()
    asker.assert_not_called()


def test_run_skips_when_build_returns_none():
    svc = _make_service(build_result=None)
    asker = MagicMock(return_value=True)
    status = run_cli_approval(
        [_entry("山田太郎", 100, 110)],
        {"clinic": "X"},
        "db.sqlite3",
        Path("/x/s.json"),
        "R1",
        asker=asker,
        service=svc,
    )
    assert status == "no_proposal"
    asker.assert_not_called()
    svc.approve.assert_not_called()


def test_run_displays_diff_and_approves(tmp_path):
    svc = _make_service(approve_result=True)
    asker = MagicMock(return_value=True)
    display = MagicMock()
    structured_path = tmp_path / "s.json"
    status = run_cli_approval(
        [_entry("山田太郎", 100, 110)],
        {"clinic": "X"},
        "db.sqlite3",
        structured_path,
        "R1",
        asker=asker,
        display=display,
        service=svc,
        can_prompt=lambda: True,
    )
    assert status == "approved"
    shown = "".join(call.args[0] for call in display.call_args_list)
    assert "name" in shown and "山田太郎" in shown
    assert "amount" in shown and "3800" in shown and "1450" in shown
    prop = svc.approve.call_args.args[0]
    assert prop["receipt_id"] == "R1"
    assert prop["structured_data_path"] == str(structured_path)


def test_run_rejects_without_approving():
    svc = _make_service(approve_result=True)
    asker = MagicMock(return_value=False)
    status = run_cli_approval(
        [], {"clinic": "X"}, "db.sqlite3", Path("/x/s.json"), "R1", asker=asker, service=svc, can_prompt=lambda: True
    )
    assert status == "rejected"
    svc.approve.assert_not_called()


def test_run_cancelled_on_abort():
    svc = _make_service()
    asker = MagicMock(return_value=None)  # Ctrl-C / abort
    status = run_cli_approval(
        [], {"clinic": "X"}, "db.sqlite3", Path("/x/s.json"), "R1", asker=asker, service=svc, can_prompt=lambda: True
    )
    assert status == "cancelled"
    svc.approve.assert_not_called()


def test_run_skips_when_non_interactive():
    svc = _make_service()
    asker = MagicMock(return_value=True)
    display = MagicMock()
    status = run_cli_approval(
        [],
        {"clinic": "X"},
        "db.sqlite3",
        Path("/x/s.json"),
        "R1",
        asker=asker,
        display=display,
        service=svc,
        can_prompt=lambda: False,
    )
    assert status == "skipped_non_interactive"
    asker.assert_not_called()
    display.assert_not_called()
    svc.approve.assert_not_called()


def test_run_returns_approve_failed():
    svc = _make_service(approve_result=False)
    asker = MagicMock(return_value=True)
    status = run_cli_approval(
        [], {"clinic": "X"}, "db.sqlite3", Path("/x/s.json"), "R1", asker=asker, service=svc, can_prompt=lambda: True
    )
    assert status == "approve_failed"


def test_run_skips_when_receipt_missing():
    svc = _make_service()
    asker = MagicMock(return_value=True)
    status = run_cli_approval(
        [_entry("山田太郎", 100, 110)],
        {"clinic": "X"},
        "db.sqlite3",
        Path("/x/s.json"),
        None,
        asker=asker,
        service=svc,
    )
    assert status == "no_proposal"
    asker.assert_not_called()


def test_resolve_receipt_id_falls_back_to_preprocessed_source(temp_db):
    from app.db import insert_receipt

    # #72 昇格後: receipt 行の source は preprocessed 名のまま残る（canonical 名は存在しない）
    insert_receipt(temp_db, "R1", "/x/IMG_1_123-raw_data.preprocessed.json", None, {"name": ""})
    assert _resolve_receipt_id(temp_db, Path("/x/IMG_1_123-raw_data.json")) == "R1"
