"""Issue #79: Web 補正承認サービス（CorrectionApprovalService）のテスト。

Web 層オーケストレーターは補正計算・反映を共有 CorrectionProposalService（#75）に委譲する。
実 DB + 実ファイル（2026-12-11 probe 検証済み形状・plan.md 現状節）で
読取系（build_for_receipt / list_pending_proposals）・拒否系（DB 不変）を検証する。
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.db_migrations import run_migrations
from app.output import write_json_atomic

SCHEMA_PATH = "docs/schema.sql"


@pytest.fixture(autouse=True)
def _reset_rejections():
    """in-memory 拒否記録（Q3=A）のテスト分離。"""
    from app.services.correction_approval_service import reset_rejections

    reset_rejections()
    yield
    reset_rejections()


@pytest.fixture
def temp_db(tmp_path: Path) -> Path:
    """スキーマ適用済みの一時 DB ファイルを返す（tests/test_correction_proposal_service.py に倣う）。"""
    db_file = tmp_path / "test_db.sqlite3"
    run_migrations(db_file, SCHEMA_PATH)
    return db_file


def _box(y0: int, y1: int) -> list:
    """4点 box [[x,y],...]（x は 0-100、y は y0-y1 の範囲）。"""
    return [[0, y0], [100, y0], [100, y1], [0, y1]]


def _exec(db: Path, sql: str) -> None:
    from app.db import get_db_connection

    conn = get_db_connection(db)
    try:
        with conn:
            conn.execute(sql)
    finally:
        conn.close()


@pytest.fixture
def proposal_env(tmp_path: Path, temp_db: Path) -> SimpleNamespace:
    """補正候補が作られるフルセット（clinic + template(topmost) + history + receipt + raw/structured）。

    2026-12-11 の実データ probe と同じ形状:
    build_proposal → {name: 山田→山田太郎, amount: 3500→3800} / approve → True を確認済み。
    """
    from app.db import insert_receipt, insert_template_history, upsert_clinic, upsert_template

    out_dir = tmp_path / "output_json"
    out_dir.mkdir()
    upsert_clinic(temp_db, "c1", "あおばクリニック")
    hist_coords = {"name": _box(100, 110), "amount": _box(15, 25)}
    upsert_template(temp_db, "t1", "c1", 1, {"name": _box(900, 910)}, coord_basis="topmost")
    insert_template_history(temp_db, "h1", "t1", "c1", 1, hist_coords, json.dumps(["name", "amount"]))

    raw_path = out_dir / "IMG_001_100-raw_data.json"
    structured_path = out_dir / "IMG_001_100-structured_data.json"
    entries = [
        {"text": "山田太郎", "confidence": 0.9, "box": _box(100, 110)},
        {"text": "-様", "confidence": 0.9, "box": _box(500, 510)},
        {"text": "3,800円", "confidence": 0.9, "box": _box(15, 25)},
    ]
    structured = {"name": "山田", "clinic": "あおばクリニック", "amount": 3500, "date": "2026-01-15"}
    write_json_atomic(raw_path, entries)
    write_json_atomic(structured_path, structured)
    insert_receipt(temp_db, "R1", str(raw_path), None, dict(structured))
    return SimpleNamespace(
        out_dir=out_dir,
        db=temp_db,
        file_stem="IMG_001_100",
        raw_path=raw_path,
        structured_path=structured_path,
        entries=entries,
        structured=structured,
        hist_coords=hist_coords,
    )


# ── T1: build_for_receipt / list_pending_proposals / reject ─────────────


def test_build_for_receipt_returns_proposal_with_receipt_fields(proposal_env):
    """ハッピーパス: proposal に receipt_id / structured_data_path / file_stem が付く（approve 契約）。"""
    from app.services.correction_approval_service import CorrectionApprovalService

    svc = CorrectionApprovalService(proposal_env.out_dir, proposal_env.db)
    proposal = svc.build_for_receipt(proposal_env.file_stem)
    assert proposal is not None
    assert proposal["clinic"] == "あおばクリニック"
    assert proposal["receipt_id"] == "R1"
    assert proposal["structured_data_path"] == str(proposal_env.structured_path)
    assert proposal["file_stem"] == proposal_env.file_stem
    assert proposal["corrections"]["name"] == {"before": "山田", "after": "山田太郎"}
    assert proposal["corrections"]["amount"] == {"before": 3500, "after": 3800}


def test_build_for_receipt_none_when_raw_missing(proposal_env):
    """raw 欠落 → 候補なし（#77 の no_proposal と同じ安全側）。"""
    from app.services.correction_approval_service import CorrectionApprovalService

    proposal_env.raw_path.unlink()
    svc = CorrectionApprovalService(proposal_env.out_dir, proposal_env.db)
    assert svc.build_for_receipt(proposal_env.file_stem) is None


def test_build_for_receipt_none_when_receipt_unresolvable(proposal_env):
    """receipt 解決不可（#72 昇格の source ズレ・未登録）→ 候補なし。"""
    from app.services.correction_approval_service import CorrectionApprovalService

    stem2 = "IMG_002_200"
    write_json_atomic(proposal_env.out_dir / f"{stem2}-raw_data.json", proposal_env.entries)
    write_json_atomic(proposal_env.out_dir / f"{stem2}-structured_data.json", dict(proposal_env.structured))
    svc = CorrectionApprovalService(proposal_env.out_dir, proposal_env.db)
    assert svc.build_for_receipt(stem2) is None


def test_build_for_receipt_none_when_no_history(proposal_env):
    """template_history 無し（#64 判定 None）→ 候補なし。"""
    from app.services.correction_approval_service import CorrectionApprovalService

    _exec(proposal_env.db, "DELETE FROM template_history")
    svc = CorrectionApprovalService(proposal_env.out_dir, proposal_env.db)
    assert svc.build_for_receipt(proposal_env.file_stem) is None


def test_build_for_receipt_none_when_date_basis(proposal_env):
    """ADR 001 / #75 ガード: coord_basis='date' → 候補なし（Web 層は追加ガード不要）。"""
    from app.db import upsert_template
    from app.services.correction_approval_service import CorrectionApprovalService

    upsert_template(proposal_env.db, "t2", "c1", 2, {"name": _box(800, 810)}, coord_basis="date")
    svc = CorrectionApprovalService(proposal_env.out_dir, proposal_env.db)
    assert svc.build_for_receipt(proposal_env.file_stem) is None


def test_build_for_receipt_none_when_no_diff(proposal_env):
    """現値と補正後値が同一 → 候補なし（カード非表示の受け入れ条件）。"""
    from app.services.correction_approval_service import CorrectionApprovalService

    write_json_atomic(
        proposal_env.structured_path,
        {"name": "山田太郎", "clinic": "あおばクリニック", "amount": 3800, "date": "2026-01-15"},
    )
    svc = CorrectionApprovalService(proposal_env.out_dir, proposal_env.db)
    assert svc.build_for_receipt(proposal_env.file_stem) is None


def test_list_pending_proposals_month_scope(proposal_env):
    """month は任意フィルタ（サービス機能・Web は None=全件 Q1c=A）。2026-01 に候補 / 2026-02 は空 / 未指定は全件。"""
    from app.services.correction_approval_service import CorrectionApprovalService

    svc = CorrectionApprovalService(proposal_env.out_dir, proposal_env.db)
    jan = svc.list_pending_proposals("2026-01")
    assert len(jan) == 1
    assert jan[0]["file_stem"] == proposal_env.file_stem
    assert jan[0]["clinic"] == "あおばクリニック"
    assert svc.list_pending_proposals("2026-02") == []
    assert len(svc.list_pending_proposals()) == 1
    assert len(svc.list_pending_proposals(None)) == 1


def test_list_pending_proposals_empty_without_db(proposal_env):
    """DB 未選択 → 読取系は空リスト（カード非表示・例外なし）。"""
    from app.services.correction_approval_service import CorrectionApprovalService

    svc = CorrectionApprovalService(proposal_env.out_dir, None)
    assert svc.list_pending_proposals("2026-01") == []
    assert svc.build_for_receipt(proposal_env.file_stem) is None


def test_reject_leaves_db_unchanged(proposal_env):
    """Q3: 拒否は共有 approve を呼ばない → templates / 履歴 / receipts / structured ファイルとも不変。"""
    from app.db import get_db_connection, get_latest_template_by_clinic
    from app.services.correction_approval_service import CorrectionApprovalService

    svc = CorrectionApprovalService(proposal_env.out_dir, proposal_env.db)
    svc.reject(proposal_env.file_stem)

    tpl = get_latest_template_by_clinic(proposal_env.db, "c1")
    assert tpl["version"] == 1
    assert tpl["coords_corrections"] == {"name": _box(900, 910)}
    with get_db_connection(proposal_env.db) as conn:
        assert conn.execute("SELECT COUNT(*) AS c FROM template_history").fetchone()["c"] == 1
        norm = conn.execute("SELECT normalized_json FROM receipts WHERE id='R1'").fetchone()[0]
    assert json.loads(norm)["name"] == "山田"
    assert json.loads(proposal_env.structured_path.read_text(encoding="utf-8"))["name"] == "山田"


def test_reject_hides_card_until_reset(proposal_env):
    """Q3=A: in-memory 拒否記録 → カード非表示。reset_rejections() で復元（テスト分離）。"""
    from app.services.correction_approval_service import CorrectionApprovalService, reset_rejections

    svc = CorrectionApprovalService(proposal_env.out_dir, proposal_env.db)
    assert len(svc.list_pending_proposals()) == 1
    svc.reject(proposal_env.file_stem)
    assert svc.list_pending_proposals() == []
    reset_rejections()
    assert len(svc.list_pending_proposals()) == 1


# ── T2: approve（共有反映 + 例外マップ） ────────────────


def test_approve_updates_templates_and_structured(proposal_env):
    """明示承認 → 共有 #75 経由で反映: templates version+1 / 履歴スナップショット / structured 更新 / receipt 行数不変。"""
    from app.db import get_db_connection
    from app.services.correction_approval_service import CorrectionApprovalService

    svc = CorrectionApprovalService(proposal_env.out_dir, proposal_env.db)
    assert svc.approve(proposal_env.file_stem) is True

    with get_db_connection(proposal_env.db) as conn:
        t = conn.execute("SELECT version, coords_corrections FROM templates WHERE id='t1'").fetchone()
        hist_count = conn.execute("SELECT COUNT(*) AS c FROM template_history").fetchone()["c"]
        snap = conn.execute(
            "SELECT change_reason, receipt_id FROM template_history ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
        norm = conn.execute("SELECT normalized_json FROM receipts WHERE id='R1'").fetchone()[0]
        receipts_count = conn.execute("SELECT COUNT(*) AS c FROM receipts").fetchone()["c"]
    assert t["version"] == 2
    assert json.loads(t["coords_corrections"]) == proposal_env.hist_coords
    assert hist_count == 2  # h1 + 承認スナップショット
    assert snap["change_reason"] == "template_history_approval"
    assert snap["receipt_id"] == "R1"
    assert json.loads(norm)["name"] == "山田太郎"
    assert receipts_count == 1  # process_input_json 再実行による二重登録なし
    data = json.loads(proposal_env.structured_path.read_text(encoding="utf-8"))
    assert data["name"] == "山田太郎"
    assert data["amount"] == 3800


def test_approve_then_no_proposal_again(proposal_env):
    """承認後は差分なし → build_for_receipt None（再描画でカード消滅・Q5=A）。"""
    from app.services.correction_approval_service import CorrectionApprovalService

    svc = CorrectionApprovalService(proposal_env.out_dir, proposal_env.db)
    assert svc.approve(proposal_env.file_stem) is True
    assert svc.build_for_receipt(proposal_env.file_stem) is None
    assert svc.list_pending_proposals("2026-01") == []


def test_approve_raises_not_found_when_no_proposal(proposal_env):
    """候補なし → ProposalNotFoundError（route は 404 へマップ）。"""
    from app.services.correction_approval_service import (
        CorrectionApprovalService,
        ProposalNotFoundError,
    )

    svc = CorrectionApprovalService(proposal_env.out_dir, proposal_env.db)
    with pytest.raises(ProposalNotFoundError):
        svc.approve("NO_SUCH_STEM")


def test_approve_raises_unavailable_when_no_db(proposal_env):
    """DB 未選択 → CorrectionServiceUnavailable（route は 503 へマップ）。"""
    from app.services.correction_approval_service import (
        CorrectionApprovalService,
        CorrectionServiceUnavailable,
    )

    svc = CorrectionApprovalService(proposal_env.out_dir, None)
    with pytest.raises(CorrectionServiceUnavailable):
        svc.approve(proposal_env.file_stem)


def test_approve_raises_conflict_when_shared_approve_fails(proposal_env):
    """共有 apply_approval が not_applied → CorrectionConflictError（route は 409 へマップ）。

    fake 注入で DI seams も検証する（PR #80 以降の seam 契約は apply_approval の outcome）。
    """
    from unittest.mock import MagicMock

    from app.services.correction_approval_service import (
        CorrectionApprovalService,
        CorrectionConflictError,
    )
    from app.services.correction_proposal_service import APPROVAL_NOT_APPLIED

    fake = MagicMock()
    fake.build_proposal.return_value = {
        "clinic": "あおばクリニック",
        "clinic_id": "c1",
        "history": {},
        "corrections": {"name": {"before": "山田", "after": "山田太郎"}},
        "approved_coords": {"name": _box(100, 110)},
    }
    fake.apply_approval.return_value = APPROVAL_NOT_APPLIED
    svc = CorrectionApprovalService(proposal_env.out_dir, proposal_env.db, proposal_service=fake)
    with pytest.raises(CorrectionConflictError):
        svc.approve(proposal_env.file_stem)
    fake.apply_approval.assert_called_once()


def test_approve_raises_partial_error_when_file_write_fails(proposal_env, monkeypatch):
    """DB 反映済み・ファイル書込失敗 → CorrectionPartialApplyError（route は 409・detail に部分反映明示）。"""
    import app.services.correction_proposal_service as svc_mod
    from app.db import get_db_connection
    from app.services.correction_approval_service import (
        CorrectionApprovalService,
        CorrectionPartialApplyError,
    )

    monkeypatch.setattr(svc_mod, "_apply_structured_file", lambda *a, **k: False)
    svc = CorrectionApprovalService(proposal_env.out_dir, proposal_env.db)
    with pytest.raises(CorrectionPartialApplyError) as ei:
        svc.approve(proposal_env.file_stem)
    # detail に部分反映（DB 更新済み・ファイル未反映）を明示する
    assert "DB は更新済み" in str(ei.value)
    # DB は更新済み（template version == 2）
    with get_db_connection(proposal_env.db) as conn:
        t = conn.execute("SELECT version FROM templates WHERE id='t1'").fetchone()
    assert t["version"] == 2
    # structured ファイルは未修復（旧値のまま）
    data = json.loads(proposal_env.structured_path.read_text(encoding="utf-8"))
    assert data["name"] == "山田"


def test_approve_conflict_when_not_applied(proposal_env):
    """not_applied（ガード拒否）→ 従来どおり CorrectionConflictError（部分反映例外ではない）。"""
    from unittest.mock import MagicMock

    from app.services.correction_approval_service import (
        CorrectionApprovalService,
        CorrectionConflictError,
        CorrectionPartialApplyError,
    )
    from app.services.correction_proposal_service import APPROVAL_NOT_APPLIED

    fake = MagicMock()
    fake.build_proposal.return_value = {
        "clinic": "あおばクリニック",
        "clinic_id": "c1",
        "history": {},
        "corrections": {"name": {"before": "山田", "after": "山田太郎"}},
        "approved_coords": {"name": _box(100, 110)},
    }
    fake.apply_approval.return_value = APPROVAL_NOT_APPLIED
    svc = CorrectionApprovalService(proposal_env.out_dir, proposal_env.db, proposal_service=fake)
    with pytest.raises(CorrectionConflictError) as ei:
        svc.approve(proposal_env.file_stem)
    # 部分反映例外ではない（厳密に CorrectionConflictError）
    assert type(ei.value) is CorrectionConflictError
    assert not isinstance(ei.value, CorrectionPartialApplyError)


def test_reapproval_after_partial_does_not_duplicate_db(proposal_env, monkeypatch):
    """部分反映後の再承認は DB 重複なし（T1 ガード）+ 修復成功時は True。"""
    import app.services.correction_proposal_service as svc_mod
    from app.db import get_db_connection
    from app.services.correction_approval_service import (
        CorrectionApprovalService,
        CorrectionPartialApplyError,
    )

    # stateful fake: 1 回目だけファイル書込失敗（2 回目は実関数へ委譲 = 修復成功条件）
    real_apply = svc_mod._apply_structured_file
    state = {"calls": 0}

    def flaky(*args, **kwargs):
        state["calls"] += 1
        if state["calls"] == 1:
            return False
        return real_apply(*args, **kwargs)

    # 実世界の形状: template coords は学習済み（正しい値の位置を指す）。
    # 承認スナップショットには承認前の template coords が入るため、これを正しい値の
    # box にしておくことで「再承認時の proposal 再構築で差分が残る」経路を再現する
    # （fixture 既定の box(900,910) は OCR エントリから離れており差分が再構築できない）。
    from app.db import upsert_template

    upsert_template(proposal_env.db, "t1", "c1", 1, dict(proposal_env.hist_coords), coord_basis="topmost")

    monkeypatch.setattr(svc_mod, "_apply_structured_file", flaky)
    svc = CorrectionApprovalService(proposal_env.out_dir, proposal_env.db)
    with pytest.raises(CorrectionPartialApplyError):
        svc.approve(proposal_env.file_stem)

    def _snapshot():
        with get_db_connection(proposal_env.db) as conn:
            return (
                conn.execute("SELECT version FROM templates WHERE id='t1'").fetchone()["version"],
                conn.execute("SELECT COUNT(*) AS c FROM template_history").fetchone()["c"],
                conn.execute("SELECT COUNT(*) AS c FROM corrections").fetchone()["c"],
            )

    v1, hist1, corr1 = _snapshot()
    # h1 + 承認スナップショット / corrections は name・amount 各 1 行
    assert (v1, hist1, corr1) == (2, 2, 2)
    # 2 回目: 注入は stateful（2 回目は実関数）→ 承認成功・DB は重複しない
    assert svc.approve(proposal_env.file_stem) is True
    v2, hist2, corr2 = _snapshot()
    assert (v2, hist2, corr2) == (v1, hist1, corr1)  # version / 履歴 / corrections とも不変
    # structured ファイルは修復済み
    data = json.loads(proposal_env.structured_path.read_text(encoding="utf-8"))
    assert data["name"] == "山田太郎"
    assert data["amount"] == 3800
