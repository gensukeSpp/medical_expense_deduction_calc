"""Issue #75: 補正計算・承認判定・DB反映のサービス層テスト。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.db_migrations import run_migrations

SCHEMA_PATH = "docs/schema.sql"


@pytest.fixture
def temp_db(tmp_path: Path) -> Path:
    """スキーマ適用済みの一時 DB ファイルを返す（tests/test_db.py に倣う）。"""
    db_file = tmp_path / "test_db.sqlite3"
    run_migrations(db_file, SCHEMA_PATH)
    return db_file


def _box(y0: int, y1: int) -> list:
    """4点 box [[x,y],...]（x は 0-100、y は y0-y1 の範囲）。"""
    return [[0, y0], [100, y0], [100, y1], [0, y1]]


def _entry(text: str, y0: int, y1: int) -> dict:
    return {"text": text, "confidence": 0.9, "box": _box(y0, y1)}


# ── T2: compute_corrections（純関数） ─────────────────────────────


def test_compute_corrections_returns_diff_fields_only():
    """差分のあるフィールドだけ返す。name は normalize_text、amount は parse_amount で比較する。

    計画文書のコピペテスト（amount 3800 vs "3,800円"）は「同一値→補正対象外」の
    判定則と矛盾するため、実差のある 3500 vs 3,800円(=3800) に修正している。
    """
    from app.services.correction_proposal_service import CorrectionProposalService

    svc = CorrectionProposalService()
    ocr = [_entry("山田太郎", 100, 110), _entry("3,800円", 15, 25)]
    structured = {"name": "山田", "amount": 3500}
    history = {"version": 3, "coords_corrections": {"name": _box(100, 110), "amount": _box(15, 25)}}

    out = svc.compute_corrections(ocr, structured, history)
    assert set(out.keys()) == {"name", "amount"}
    assert out["name"] == {"before": "山田", "after": "山田太郎"}
    assert out["amount"] == {"before": 3500, "after": 3800}


def test_compute_corrections_name_only():
    """name のみ差分があるとき（amount は同一）は name だけを含む。"""
    from app.services.correction_proposal_service import CorrectionProposalService

    svc = CorrectionProposalService()
    ocr = [_entry("山田太郎", 100, 110), _entry("3,800円", 15, 25)]
    structured = {"name": "", "amount": 3800}
    history = {"version": 3, "coords_corrections": {"name": _box(100, 110), "amount": _box(15, 25)}}

    out = svc.compute_corrections(ocr, structured, history)
    assert set(out.keys()) == {"name"}


def test_compute_corrections_no_diff_returns_empty():
    """現値と補正後値が同一のフィールドは差分なし（空 dict）を返す。"""
    from app.services.correction_proposal_service import CorrectionProposalService

    svc = CorrectionProposalService()
    ocr = [_entry("山田", 100, 110), _entry("3,800円", 15, 25)]
    structured = {"name": "山田", "amount": 3800}
    history = {"version": 3, "coords_corrections": {"name": _box(100, 110), "amount": _box(15, 25)}}

    assert svc.compute_corrections(ocr, structured, history) == {}


def test_compute_corrections_ignores_field_without_coords_or_value():
    """履歴 coords に無いフィールドや近傍読取で値_None のフィールドは対象外。"""
    from app.services.correction_proposal_service import CorrectionProposalService

    svc = CorrectionProposalService()
    ocr = [_entry("山田", 100, 110)]
    structured = {"name": "山田", "amount": 3800}

    # 履歴 coords に name=None（box 無し）、amount の box も無い
    history = {"version": 3, "coords_corrections": {"name": None}}
    assert svc.compute_corrections(ocr, structured, history) == {}

    # amount の box はあるが閾値内に OCR エントリが無い（遠方）→ 抽出値 None → 対象外
    history_far = {"version": 3, "coords_corrections": {"amount": _box(5000, 5010)}}
    assert svc.compute_corrections(ocr, structured, history_far) == {}


# ── T3: build_proposal（承認判定 + topmost ガード） ───────────────


def test_build_proposal_none_when_no_history_or_anomaly():
    """#64 判定（df_check）が None（異常なし・履歴なし・対象不一致）のとき提案しない。"""
    from app.services.correction_proposal_service import CorrectionProposalService

    svc = CorrectionProposalService(df_check=lambda *a, **k: None)
    out = svc.build_proposal([], {"name": "山田", "clinic": "X", "amount": 3800}, "/tmp/x.db")
    assert out is None


def test_build_proposal_none_when_clinic_not_found():
    """クリニック名が DB に見つからなければ提案しない（read-only 解決、INSERT しない）。"""
    from app.services.correction_proposal_service import CorrectionProposalService

    history = {"version": 2, "coords_corrections": {"name": _box(100, 110)}}
    svc = CorrectionProposalService(
        df_check=lambda *a, **k: history,
        db_clinic_lookup=lambda db, name: None,
    )
    entry = _entry("山田太郎", 100, 110)
    out = svc.build_proposal([entry], {"name": "", "clinic": "不明医院", "amount": 3800}, "/tmp/x.db")
    assert out is None


def test_build_proposal_none_when_non_topmost_template():
    """coord_basis が date なら、補正候補ができても提案しない（ガードが None を返す）。"""
    from app.services.correction_proposal_service import CorrectionProposalService

    history = {"version": 2, "coords_corrections": {"name": _box(100, 110)}}
    svc = CorrectionProposalService(
        df_check=lambda *a, **k: history,
        db_clinic_lookup=lambda db, name: "c1",
        db_load_basis=lambda db, clinic: "date",
    )
    entry = _entry("山田太郎", 100, 110)
    out = svc.build_proposal([entry], {"name": "", "clinic": "X", "amount": 3800}, "/tmp/x.db")
    assert out is None


def test_build_proposal_none_when_basis_unknown():
    """coord_basis が不明（None）なら提案しない — 安全側（build は None を弾く）。"""
    from app.services.correction_proposal_service import CorrectionProposalService

    history = {"version": 2, "coords_corrections": {"name": _box(100, 110)}}
    svc = CorrectionProposalService(
        df_check=lambda *a, **k: history,
        db_clinic_lookup=lambda db, name: "c1",
        db_load_basis=lambda db, clinic: None,
    )
    entry = _entry("山田太郎", 100, 110)
    out = svc.build_proposal([entry], {"name": "", "clinic": "X", "amount": 3800}, "/tmp/x.db")
    assert out is None


def test_build_proposal_none_when_no_diff():
    """現値と補正後値に差分がなければ提案しない（補正候補なし）。"""
    from app.services.correction_proposal_service import CorrectionProposalService

    history = {"version": 2, "coords_corrections": {"name": _box(100, 110)}}
    svc = CorrectionProposalService(
        df_check=lambda *a, **k: history,
        db_clinic_lookup=lambda db, name: "c1",
        db_load_basis=lambda db, clinic: "topmost",
    )
    entry = _entry("山田太郎", 100, 110)
    # structured name が補正後値と同一 → 差分なし
    out = svc.build_proposal([entry], {"name": "山田太郎", "clinic": "X", "amount": 3800}, "/tmp/x.db")
    assert out is None


def test_build_proposal_none_when_inputs_invalid():
    """db_path / structured / クリニック名が欠けていれば提案しない。"""
    from app.services.correction_proposal_service import CorrectionProposalService

    svc = CorrectionProposalService(df_check=lambda *a, **k: {"version": 1, "coords_corrections": {}})
    assert svc.build_proposal([], {"name": "山田"}, None) is None
    assert svc.build_proposal([], {}, "/tmp/x.db") is None
    assert svc.build_proposal([], {"clinic": ""}, "/tmp/x.db") is None


def test_build_proposal_returns_proposal_with_diffs():
    """異常 + topmost + 差分が揃っていれば補正提案を返す（approved_coords 含む）。"""
    from app.services.correction_proposal_service import CorrectionProposalService

    history = {"version": 2, "coords_corrections": {"name": _box(100, 110)}}
    svc = CorrectionProposalService(
        df_check=lambda *a, **k: history,
        db_clinic_lookup=lambda db, name: "c1",
        db_load_basis=lambda db, clinic: "topmost",
    )
    entry = _entry("山田太郎", 100, 110)
    out = svc.build_proposal([entry], {"name": "", "clinic": "X", "amount": 3800}, "/tmp/x.db")
    assert out is not None
    assert out["clinic"] == "X"
    assert out["clinic_id"] == "c1"
    assert out["history"] == history
    assert set(out["corrections"].keys()) == {"name"}
    assert out["corrections"]["name"]["before"] == ""
    assert out["corrections"]["name"]["after"] == "山田太郎"
    assert out["approved_coords"] == {"name": _box(100, 110)}


# ── T4: approve（DB 反映統合 + structured data 更新） ─────────────


def test_approve_returns_false_when_structured_file_write_fails(temp_db, tmp_path, monkeypatch):
    """structured_data.json ファイル反映失敗時は False（部分反映を戻り値で区別，PR #76 [高-3]）。

    DB（templates / normalized_json）は既に更新済み（適用は成功）だが、ファイル書き込みが
    失敗した場合に approve が False を返すことを固定する。
    """
    import app.services.correction_proposal_service as svc_mod
    from app.db import get_db_connection, insert_receipt, upsert_clinic, upsert_template
    from app.services.correction_proposal_service import CorrectionProposalService

    upsert_clinic(temp_db, "c1", "X")
    upsert_template(temp_db, "t1", "c1", version=1, coords_corrections={"name": "OLD"}, coord_basis="topmost")
    insert_receipt(temp_db, "R1", "/x/R1.jpg", None, {"name": ""})

    history = {"version": 2, "coords_corrections": {"name": _box(100, 110)}}
    svc = CorrectionProposalService(
        df_check=lambda *a, **k: history,
        db_clinic_lookup=lambda db, name: "c1",
        db_load_basis=lambda db, clinic: "topmost",
    )
    entry = _entry("山田太郎", 100, 110)
    proposal = svc.build_proposal([entry], {"name": "", "clinic": "X", "amount": 3800}, temp_db)
    assert proposal is not None
    proposal["receipt_id"] = "R1"
    structured_path = tmp_path / "R1-structured_data.json"
    structured_path.write_text(json.dumps({"name": ""}, ensure_ascii=False), encoding="utf-8")
    proposal["structured_data_path"] = str(structured_path)

    # ファイル書き込みが失敗するよう monkeypatch（False を返す）
    monkeypatch.setattr(svc_mod, "_apply_structured_file", lambda *a, **k: False)
    assert svc.approve(proposal, temp_db) is False
    # DB 側は更新済み（ファイル失敗は「部分反映リスク」を戻り値で示す）
    with get_db_connection(temp_db) as conn:
        t = conn.execute("SELECT version FROM templates WHERE id='t1'").fetchone()
        assert t["version"] == 2


def test_approve_updates_templates_and_structured(temp_db, tmp_path):
    """承認で templates 更新・履歴スナップショット追加・受信レシートの structured data
    （receipts.normalized_json / ファイル）が diff フィールドの補正後値へ更新される。

    approve 前に DB は何も変わらない。receipt 行数は増えない（二重登録しない）。
    """
    from app.db import get_db_connection, insert_receipt, upsert_clinic, upsert_template
    from app.services.correction_proposal_service import CorrectionProposalService

    upsert_clinic(temp_db, "c1", "X")
    upsert_template(temp_db, "t1", "c1", version=1, coords_corrections={"name": "OLD"}, coord_basis="topmost")
    # add_correction / template_history.receipt_id FK のため承認対象 receipt を先に登録する。
    insert_receipt(temp_db, "R1", "/images/R1.jpg", None, {"name": "", "amount": 3800})

    history = {"version": 2, "coords_corrections": {"name": _box(100, 110)}}
    svc = CorrectionProposalService(
        df_check=lambda *a, **k: history,
        db_clinic_lookup=lambda db, name: "c1",
        db_load_basis=lambda db, clinic: "topmost",
    )
    entry = _entry("山田太郎", 100, 110)
    proposal = svc.build_proposal([entry], {"name": "", "clinic": "X", "amount": 3800}, temp_db)
    assert proposal is not None
    proposal["receipt_id"] = "R1"
    structured_path = tmp_path / "R1-structured_data.json"
    structured_path.write_text(
        json.dumps({"name": "", "clinic": "X", "amount": 3800}, ensure_ascii=False), encoding="utf-8"
    )
    proposal["structured_data_path"] = str(structured_path)

    # 承認前: templates 不変・履歴なし・structured ファイルは旧値
    with get_db_connection(temp_db) as conn:
        assert (
            conn.execute("SELECT coords_corrections FROM templates WHERE id='t1'").fetchone()[0] == '{"name": "OLD"}'
        )
        pre = conn.execute("SELECT COUNT(*) AS c FROM template_history").fetchone()["c"]
        pre_receipts = conn.execute("SELECT COUNT(*) AS c FROM receipts").fetchone()["c"]
    assert json.loads(structured_path.read_text(encoding="utf-8"))["name"] == ""

    assert svc.approve(proposal, temp_db) is True

    with get_db_connection(temp_db) as conn:
        t = conn.execute("SELECT version, coords_corrections FROM templates WHERE id='t1'").fetchone()
        post = conn.execute("SELECT COUNT(*) AS c FROM template_history").fetchone()["c"]
        post_receipts = conn.execute("SELECT COUNT(*) AS c FROM receipts").fetchone()["c"]
        r = conn.execute("SELECT normalized_json FROM receipts WHERE id='R1'").fetchone()
        snap = conn.execute(
            "SELECT change_reason, receipt_id FROM template_history ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
    assert t["version"] == 2
    assert json.loads(t["coords_corrections"]) == {"name": _box(100, 110)}
    assert post == pre + 1  # 承認時スナップショットのみ追加
    assert snap["change_reason"] == "template_history_approval"
    assert snap["receipt_id"] == "R1"  # スナップショットは承認 receipt を記録
    assert post_receipts == pre_receipts  # receipt 行は増えない（二重登録しない）
    # 受信レシートの structured data は補正後値へ更新される（ファイルと normalized_json の両方）
    data = json.loads(structured_path.read_text(encoding="utf-8"))
    assert data["name"] == "山田太郎"
    assert data["amount"] == 3800  # 差分なしフィールドは不変
    assert json.loads(r[0])["name"] == "山田太郎"


def test_approve_noop_when_receipt_or_structured_invalid(temp_db):
    """receipt_id / structured_data_path の欠落は no-op（False）で例外なく何も変えない。"""
    from app.db import get_db_connection, upsert_clinic, upsert_template
    from app.services.correction_proposal_service import CorrectionProposalService

    upsert_clinic(temp_db, "c1", "X")
    upsert_template(temp_db, "t1", "c1", version=1, coords_corrections={"name": "OLD"}, coord_basis="topmost")
    history = {"version": 2, "coords_corrections": {"name": _box(100, 110)}}
    svc = CorrectionProposalService(
        df_check=lambda *a, **k: history,
        db_clinic_lookup=lambda db, name: "c1",
        db_load_basis=lambda db, clinic: "topmost",
    )
    entry = _entry("山田太郎", 100, 110)
    proposal = svc.build_proposal([entry], {"name": "", "clinic": "X", "amount": 3800}, temp_db)
    assert proposal is not None
    # receipt_id も structured_data_path も無い → approve は何も変えない
    ok = svc.approve(proposal, temp_db)
    assert ok is False
    with get_db_connection(temp_db) as conn:
        assert (
            conn.execute("SELECT coords_corrections FROM templates WHERE id='t1'").fetchone()[0] == '{"name": "OLD"}'
        )
        assert conn.execute("SELECT COUNT(*) AS c FROM template_history").fetchone()["c"] == 0


def test_approve_noop_when_receipt_row_missing(temp_db, tmp_path):
    """receipt_id が指す receipt 行が存在しなければ no-op（False）。templates も変えない。"""
    from app.db import get_db_connection, upsert_clinic, upsert_template
    from app.services.correction_proposal_service import CorrectionProposalService

    upsert_clinic(temp_db, "c1", "X")
    upsert_template(temp_db, "t1", "c1", version=1, coords_corrections={"name": "OLD"}, coord_basis="topmost")
    history = {"version": 2, "coords_corrections": {"name": _box(100, 110)}}
    svc = CorrectionProposalService(
        df_check=lambda *a, **k: history,
        db_clinic_lookup=lambda db, name: "c1",
        db_load_basis=lambda db, clinic: "topmost",
    )
    entry = _entry("山田太郎", 100, 110)
    proposal = svc.build_proposal([entry], {"name": "", "clinic": "X", "amount": 3800}, temp_db)
    assert proposal is not None
    proposal["receipt_id"] = "GHOST"  # 存在しない receipt
    proposal["structured_data_path"] = str(tmp_path / "R1-structured_data.json")
    assert svc.approve(proposal, temp_db) is False
    with get_db_connection(temp_db) as conn:
        assert (
            conn.execute("SELECT coords_corrections FROM templates WHERE id='t1'").fetchone()[0] == '{"name": "OLD"}'
        )
        assert conn.execute("SELECT COUNT(*) AS c FROM template_history").fetchone()["c"] == 0


def test_reject_leaves_db_unchanged(temp_db):
    """拒否（approve を呼ばない）場合は DB 不変＝サービス層は黙って変更しない。"""
    from app.db import get_db_connection
    from app.services.correction_proposal_service import CorrectionProposalService

    svc = CorrectionProposalService()
    # build_proposal 自体が DB を書換えないことを確認（履歴無しで None、例外なし）
    assert svc.build_proposal([], {"name": "", "clinic": "X", "amount": 3800}, temp_db) is None
    with get_db_connection(temp_db) as conn:
        assert conn.execute("SELECT COUNT(*) AS c FROM templates").fetchone()["c"] == 0
        assert conn.execute("SELECT COUNT(*) AS c FROM template_history").fetchone()["c"] == 0
        assert conn.execute("SELECT COUNT(*) AS c FROM receipts").fetchone()["c"] == 0


def test_approve_does_not_rerun_process_input_json(temp_db, tmp_path):
    """承認処理が process_input_json を再実行せず receipt を二重登録しない。"""
    from unittest.mock import patch

    from app.db import get_db_connection, insert_receipt, upsert_clinic, upsert_template
    from app.services.correction_proposal_service import CorrectionProposalService

    upsert_clinic(temp_db, "c1", "X")
    upsert_template(temp_db, "t1", "c1", version=1, coords_corrections={"name": "OLD"}, coord_basis="topmost")
    insert_receipt(temp_db, "R1", "/images/R1.jpg", None, {"name": ""})
    structured_path = tmp_path / "R1-structured_data.json"
    structured_path.write_text(json.dumps({"name": ""}, ensure_ascii=False), encoding="utf-8")

    history = {"version": 2, "coords_corrections": {"name": _box(100, 110)}}
    svc = CorrectionProposalService(
        df_check=lambda *a, **k: history,
        db_clinic_lookup=lambda db, name: "c1",
        db_load_basis=lambda db, clinic: "topmost",
    )
    entry = _entry("山田太郎", 100, 110)
    proposal = svc.build_proposal([entry], {"name": "", "clinic": "X", "amount": 3800}, temp_db)
    assert proposal is not None
    proposal["receipt_id"] = "R1"
    proposal["structured_data_path"] = str(structured_path)

    with patch("app.structural_parser.process_input_json") as m:
        assert svc.approve(proposal, temp_db) is True
    m.assert_not_called()
    with get_db_connection(temp_db) as conn:
        assert conn.execute("SELECT COUNT(*) AS c FROM receipts").fetchone()["c"] == 1


# ── PR #80: 承認反映の重複防止ガード（[P2]#1） ─────────────────────


def test_duplicate_approval_does_not_duplicate_db_rows(temp_db, tmp_path):
    """同一 receipt への 2 回目の承認反映は DB を重複させない（PR #80 review [P2]#1）。

    1 回目: templates version 1→2 + template_history 1 行 + corrections 1 行。
    2 回目: 変更なし（version 据え置き・履歴/corrections 行の増加なし）で True。
    """
    from app.db import (
        apply_approved_correction_with_receipt,
        get_db_connection,
        insert_receipt,
        upsert_clinic,
        upsert_template,
    )

    upsert_clinic(temp_db, "c1", "X")
    upsert_template(temp_db, "t1", "c1", version=1, coords_corrections={"name": "OLD"}, coord_basis="topmost")
    insert_receipt(temp_db, "R1", "/x/R1.jpg", None, {"name": ""})

    coords = {"name": _box(100, 110)}
    updates = {"name": {"before": "", "after": "山田太郎"}}

    def _apply() -> bool:
        return apply_approved_correction_with_receipt(
            temp_db,
            "c1",
            coords,
            changed_fields=["name"],
            history_reason="template_history_approval",
            receipt_id="R1",
            structured_updates=updates,
        )

    def _snapshot():
        with get_db_connection(temp_db) as conn:
            return (
                conn.execute("SELECT version FROM templates WHERE id='t1'").fetchone()["version"],
                conn.execute("SELECT COUNT(*) AS c FROM template_history").fetchone()["c"],
                conn.execute("SELECT COUNT(*) AS c FROM corrections").fetchone()["c"],
                conn.execute("SELECT normalized_json FROM receipts WHERE id='R1'").fetchone()[0],
            )

    # 1 回目: 反映される（version 2・履歴 1 行・corrections 1 行）
    assert _apply() is True
    v1, hist1, corr1, norm1 = _snapshot()
    assert (v1, hist1, corr1) == (2, 1, 1)

    # 2 回目: 同一呼び出し → True だが DB は重複しない（ガードで再実行されない）
    assert _apply() is True
    v2, hist2, corr2, norm2 = _snapshot()
    assert v2 == v1  # version 据え置き（+1 しない）
    assert hist2 == hist1  # 履歴行の増加なし
    assert corr2 == corr1  # corrections 行の増加なし
    assert norm2 == norm1  # receipts.normalized_json も不変


def test_apply_approval_outcomes_and_file_repair_retry(temp_db, tmp_path, monkeypatch):
    """apply_approval の outcome 3 状態 + 部分反映後の再試行はファイル修復のみ（PR #80 review [P2]#1）。

    - ハッピーパス: "applied"（DB version+1・ファイル反映済み）
    - 事前検証失敗（receipt_id 欠落）: "not_applied"（DB 不変）
    - ファイル書込失敗（stateful 注入: 1 回目だけ False）:
        "db_applied_file_failed"・DB は更新済み（version+1・履歴/corrections 各 1 行）
      再試行（2 回目は実関数へ委譲）:
        "applied"・ファイルが修復される・version/履歴/corrections は増えない
    """
    import app.services.correction_proposal_service as svc_mod
    from app.db import get_db_connection, insert_receipt, upsert_clinic, upsert_template
    from app.services.correction_proposal_service import (
        APPROVAL_APPLIED,
        APPROVAL_DB_APPLIED_FILE_FAILED,
        APPROVAL_NOT_APPLIED,
        CorrectionProposalService,
    )

    def _snapshot(db: Path):
        with get_db_connection(db) as conn:
            return (
                conn.execute("SELECT version FROM templates WHERE id='t1'").fetchone()["version"],
                conn.execute("SELECT COUNT(*) AS c FROM template_history").fetchone()["c"],
                conn.execute("SELECT COUNT(*) AS c FROM corrections").fetchone()["c"],
            )

    history = {"version": 2, "coords_corrections": {"name": _box(100, 110)}}
    svc = CorrectionProposalService(
        df_check=lambda *a, **k: history,
        db_clinic_lookup=lambda db, name: "c1",
        db_load_basis=lambda db, clinic: "topmost",
    )
    entry = _entry("山田太郎", 100, 110)

    # セットアップ: clinic + template(topmost, version 1) + receipt
    upsert_clinic(temp_db, "c1", "X")
    upsert_template(temp_db, "t1", "c1", version=1, coords_corrections={"name": "OLD"}, coord_basis="topmost")
    insert_receipt(temp_db, "R1", "/x/R1.jpg", None, {"name": ""})

    # ── not_applied: receipt_id 欠落 → 事前検証失敗・DB 不変 ──
    proposal = svc.build_proposal([entry], {"name": "", "clinic": "X", "amount": 3800}, temp_db)
    assert proposal is not None
    structured_path = tmp_path / "R1-structured_data.json"
    structured_path.write_text(json.dumps({"name": ""}, ensure_ascii=False), encoding="utf-8")
    proposal["structured_data_path"] = str(structured_path)
    # receipt_id 未設定 → not_applied（DB は何も変わらない）
    assert svc.apply_approval(proposal, temp_db) == APPROVAL_NOT_APPLIED
    assert _snapshot(temp_db) == (1, 0, 0)

    # ── applied: ハッピーパス ──
    proposal["receipt_id"] = "R1"
    assert svc.apply_approval(proposal, temp_db) == APPROVAL_APPLIED
    assert _snapshot(temp_db) == (2, 1, 1)
    assert json.loads(structured_path.read_text(encoding="utf-8"))["name"] == "山田太郎"

    # ── db_applied_file_failed → 再試行はファイル修復のみ（DB 重複なし） ──
    db2 = tmp_path / "db2.sqlite3"
    run_migrations(db2, SCHEMA_PATH)
    upsert_clinic(db2, "c1", "X")
    upsert_template(db2, "t1", "c1", version=1, coords_corrections={"name": "OLD"}, coord_basis="topmost")
    insert_receipt(db2, "R1", "/x/R1.jpg", None, {"name": ""})
    proposal2 = svc.build_proposal([entry], {"name": "", "clinic": "X", "amount": 3800}, db2)
    assert proposal2 is not None
    proposal2["receipt_id"] = "R1"
    structured2 = tmp_path / "R2-structured_data.json"
    structured2.write_text(json.dumps({"name": ""}, ensure_ascii=False), encoding="utf-8")
    proposal2["structured_data_path"] = str(structured2)

    # stateful fake: 1 回目のみファイル書込失敗を再現（2 回目は実関数へ委譲）
    real_apply = svc_mod._apply_structured_file
    state = {"calls": 0}

    def flaky(*args, **kwargs):
        state["calls"] += 1
        if state["calls"] == 1:
            return False
        return real_apply(*args, **kwargs)

    monkeypatch.setattr(svc_mod, "_apply_structured_file", flaky)
    assert svc.apply_approval(proposal2, db2) == APPROVAL_DB_APPLIED_FILE_FAILED
    # DB は更新済み（部分反映: DB 反映済み・ファイル未反映）
    assert _snapshot(db2) == (2, 1, 1)
    # 再試行（注入は stateful: 2 回目は実関数）→ ファイル修復のみ・DB 行数は増えない
    assert svc.apply_approval(proposal2, db2) == APPROVAL_APPLIED
    assert _snapshot(db2) == (2, 1, 1)
    assert json.loads(structured2.read_text(encoding="utf-8"))["name"] == "山田太郎"
