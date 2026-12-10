"""Issue #77: template_history 補正の CLI 承認 UI のテスト。

asker / display / service / can_prompt を注入し、対話（questionary）・実 DB・OCR を
起動せずに判定・分岐を検証する。E2E（run_cli_approval_for_image）は T2 で追加する。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from app.db_migrations import run_migrations

from app.cli_approval import (
    _resolve_receipt_id,
    reset_approval_decisions,
    run_cli_approval,
    run_cli_approval_for_image,
)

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


# ── 既定実装（questionary / isatty）と E2E ──────────────


def test_default_can_prompt_false_when_stdin_not_tty(monkeypatch):
    class _FakeStdin:
        def isatty(self) -> bool:
            return False

    monkeypatch.setattr("sys.stdin", _FakeStdin())
    svc = _make_service()
    asker = MagicMock(return_value=True)
    # can_prompt 未指定 → 既定の isatty 判定で非対話扱いになる
    status = run_cli_approval([], {"clinic": "X"}, "db.sqlite3", Path("/x/s.json"), "R1", asker=asker, service=svc)
    assert status == "skipped_non_interactive"
    asker.assert_not_called()


def test_default_asker_uses_questionary_confirm_with_default_false(monkeypatch):
    import questionary

    import app.cli_approval as mod

    confirm_mock = MagicMock()
    confirm_mock.ask.return_value = True
    monkeypatch.setattr(questionary, "confirm", MagicMock(return_value=confirm_mock))
    assert mod._default_asker("承認しますか？") is True
    confirm_mock.ask.assert_called_once()
    _, kwargs = questionary.confirm.call_args
    assert kwargs.get("default") is False  # 安全側: 既定は「いいえ」


def test_default_asker_returns_none_on_abort(monkeypatch):
    import questionary

    import app.cli_approval as mod

    confirm_mock = MagicMock()
    confirm_mock.ask.side_effect = KeyboardInterrupt
    monkeypatch.setattr(questionary, "confirm", MagicMock(return_value=confirm_mock))
    assert mod._default_asker("承認しますか？") is None


# ── Issue #77（2026-12-10 フィードバック）: 同じ画像に同じ判断を二度要求しない ──


@pytest.fixture(autouse=True)
def _reset_decisions():
    """テスト間で判断済みセット（process 内 dedup メモリ）を分離する。"""
    reset_approval_decisions()
    yield
    reset_approval_decisions()


def _setup_approval_env(temp_db, tmp_path):
    """承認フローの最小セット: クリニック / テンプレ / 画像 / raw / structured / receipt / サービス。"""
    from app.db import insert_receipt, upsert_clinic, upsert_template
    from app.services.correction_proposal_service import CorrectionProposalService

    upsert_clinic(temp_db, "c1", "X")
    upsert_template(temp_db, "t1", "c1", version=1, coords_corrections={"name": "OLD"}, coord_basis="topmost")
    image = tmp_path / "IMG_1.jpg"
    image.write_bytes(b"fake")
    os.utime(image, (123, 123))
    raw_path = tmp_path / "IMG_1_123-raw_data.json"
    raw_path.write_text(json.dumps([_entry("山田太郎", 100, 110)], ensure_ascii=False), encoding="utf-8")
    structured_path = tmp_path / "IMG_1_123-structured_data.json"
    structured_path.write_text(
        json.dumps({"clinic": "X", "name": "", "amount": 3800}, ensure_ascii=False), encoding="utf-8"
    )
    insert_receipt(temp_db, "R1", str(raw_path), None, {"name": "", "amount": 3800})
    service = CorrectionProposalService(
        df_check=lambda *a, **k: _history(),
        db_clinic_lookup=lambda db, name: "c1",
        db_load_basis=lambda db, clinic: "topmost",
    )
    return image, service


def test_run_cli_approval_for_image_end_to_end(temp_db, tmp_path):
    from app.db import get_db_connection

    image, service = _setup_approval_env(temp_db, tmp_path)
    asker = MagicMock(return_value=True)
    status = run_cli_approval_for_image(
        image, tmp_path, temp_db, asker=asker, service=service, can_prompt=lambda: True
    )

    assert status == "approved"
    structured_path = tmp_path / "IMG_1_123-structured_data.json"
    # structured ファイルの diff フィールド（name）が補正後値へ更新される
    assert json.loads(structured_path.read_text(encoding="utf-8"))["name"] == "山田太郎"
    # templates が version+1 かつ履歴 coords で更新される（#75 の共有サービス経由）
    with get_db_connection(temp_db) as conn:
        row = conn.execute("SELECT version, coords_corrections FROM templates WHERE id='t1'").fetchone()
        assert row["version"] == 2
        assert json.loads(row["coords_corrections"])["name"] == _box(100, 110)


def test_approved_image_is_not_asked_again(temp_db, tmp_path):
    """承認済み画像の再スキャンでは再表示しない（already_decided）。"""
    image, service = _setup_approval_env(temp_db, tmp_path)
    asker = MagicMock(return_value=True)
    first = run_cli_approval_for_image(image, tmp_path, temp_db, asker=asker, service=service, can_prompt=lambda: True)
    assert first == "approved"
    asker2 = MagicMock(return_value=True)
    second = run_cli_approval_for_image(
        image, tmp_path, temp_db, asker=asker2, service=service, can_prompt=lambda: True
    )
    assert second == "already_decided"
    asker2.assert_not_called()


def test_rejected_image_is_not_asked_again(temp_db, tmp_path):
    """拒否後も同じ画像に同じ判断を要求しない。"""
    image, service = _setup_approval_env(temp_db, tmp_path)
    asker = MagicMock(return_value=False)
    first = run_cli_approval_for_image(image, tmp_path, temp_db, asker=asker, service=service, can_prompt=lambda: True)
    assert first == "rejected"
    asker2 = MagicMock(return_value=True)
    second = run_cli_approval_for_image(
        image, tmp_path, temp_db, asker=asker2, service=service, can_prompt=lambda: True
    )
    assert second == "already_decided"
    asker2.assert_not_called()


def test_cancelled_image_is_not_asked_again(temp_db, tmp_path):
    """キャンセル（Ctrl-C / abort）後も同じ画像に同じ判断を要求しない。"""
    image, service = _setup_approval_env(temp_db, tmp_path)
    asker = MagicMock(return_value=None)
    first = run_cli_approval_for_image(image, tmp_path, temp_db, asker=asker, service=service, can_prompt=lambda: True)
    assert first == "cancelled"
    asker2 = MagicMock(return_value=True)
    second = run_cli_approval_for_image(
        image, tmp_path, temp_db, asker=asker2, service=service, can_prompt=lambda: True
    )
    assert second == "already_decided"
    asker2.assert_not_called()


def test_non_interactive_skip_is_not_recorded_as_decision(temp_db, tmp_path):
    """skipped_non_interactive は判断ではないため記録しない。後に対話可能になった時点で要求しうる。"""
    image, service = _setup_approval_env(temp_db, tmp_path)
    asker = MagicMock(return_value=True)
    first = run_cli_approval_for_image(
        image, tmp_path, temp_db, asker=asker, service=service, can_prompt=lambda: False
    )
    assert first == "skipped_non_interactive"
    asker.assert_not_called()
    second = run_cli_approval_for_image(
        image, tmp_path, temp_db, asker=asker, service=service, can_prompt=lambda: True
    )
    assert second == "approved"
    asker.assert_called_once()


# ── PR #78 レビュー M2: 承認フローの例外吸収 ──────────────


class _RaisingBuildService:
    """build_proposal が例外を投げる service stub（補正計算の異常を模擬）。"""

    def build_proposal(self, *args, **kwargs):
        raise RuntimeError("build failed")

    def approve(self, *args, **kwargs):  # pragma: no cover - 到達しない
        raise AssertionError("approve must not be called")


class _RaisingApproveService:
    """approve が例外を投げる service stub（DB 反映の異常を模擬）。build は内包 service に委譲。"""

    def __init__(self, inner):
        self._inner = inner

    def build_proposal(self, *args, **kwargs):
        return self._inner.build_proposal(*args, **kwargs)

    def approve(self, *args, **kwargs):
        raise RuntimeError("approve failed")


def test_run_cli_approval_propagates_service_exceptions():
    """中核 run_cli_approval は例外を握らない（吸収は for_image 入口の責務）。"""
    svc = _make_service()
    svc.build_proposal.side_effect = RuntimeError("build failed")
    with pytest.raises(RuntimeError):
        run_cli_approval([], {"clinic": "X"}, "db.sqlite3", Path("/x/s.json"), "R1", service=svc)


def test_for_image_returns_error_when_build_proposal_raises(temp_db, tmp_path):
    """build_proposal の例外は伝播させず "error" を返す（単一画像の異常終了を防ぐ）。"""
    image, _service = _setup_approval_env(temp_db, tmp_path)
    asker = MagicMock(return_value=True)
    status = run_cli_approval_for_image(
        image, tmp_path, temp_db, asker=asker, service=_RaisingBuildService(), can_prompt=lambda: True
    )
    assert status == "error"
    asker.assert_not_called()


def test_for_image_returns_error_when_approve_raises(temp_db, tmp_path):
    """approve の例外も伝播させず "error" を返す。"""
    image, service = _setup_approval_env(temp_db, tmp_path)
    asker = MagicMock(return_value=True)
    status = run_cli_approval_for_image(
        image,
        tmp_path,
        temp_db,
        asker=asker,
        service=_RaisingApproveService(service),
        can_prompt=lambda: True,
    )
    assert status == "error"
    asker.assert_called_once()  # プロンプトまでは出ている（approve 段階で例外）


def test_error_is_recorded_and_not_repeated(temp_db, tmp_path):
    """error も同一 mtime バージョンでは記録され、毎サイクルの再試行・ログ増幅を防ぐ。"""
    image, _service = _setup_approval_env(temp_db, tmp_path)
    svc = _RaisingBuildService()
    first = run_cli_approval_for_image(image, tmp_path, temp_db, service=svc, can_prompt=lambda: True)
    assert first == "error"
    second = run_cli_approval_for_image(image, tmp_path, temp_db, service=svc, can_prompt=lambda: True)
    assert second == "already_decided"
