"""Unit tests for SQLite database operations and schema migration."""

from __future__ import annotations
import json
import pytest
import sqlite3
from pathlib import Path

from app.db import (
    get_db_connection,
    get_read_only_db_connection,
    insert_receipt,
    get_receipt,
    get_receipt_by_source_path,
    escape_like,
    upsert_clinic,
    get_clinic_by_name,
    get_clinic_by_id,
    get_or_create_clinic,
    get_all_clinics,
    upsert_template,
    get_latest_template_history_by_clinic,
    get_all_templates_with_names,
    insert_template_history,
    add_correction,
    insert_user,
)
from app.db_migrations import run_migrations

SCHEMA_PATH = "docs/schema.sql"


@pytest.fixture
def temp_db(tmp_path: Path) -> Path:
    """Fixture to initialize a temporary DB file with schema applied."""
    db_file = tmp_path / "test_db.sqlite3"
    run_migrations(db_file, SCHEMA_PATH)
    return db_file


def test_read_only_connection_rejects_writes(temp_db: Path) -> None:
    """Read-only history connections cannot execute INSERT or UPDATE statements."""
    conn = get_read_only_db_connection(temp_db)
    assert conn is not None
    try:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute(
                "INSERT INTO clinics (id, name) VALUES (?, ?)",
                ("write-attempt", "should-be-rejected"),
            )
    finally:
        conn.close()


def test_missing_db_is_not_created_by_read_only_helpers(tmp_path: Path) -> None:
    """Missing DB paths return None and do not create a file or parent directory."""
    missing_db = tmp_path / "missing" / "test.sqlite3"

    assert get_read_only_db_connection(missing_db) is None
    assert get_clinic_by_name(missing_db, "X") is None
    assert get_latest_template_history_by_clinic(missing_db, "clinic-1") is None
    assert not missing_db.exists()
    assert not missing_db.parent.exists()


def test_schema_creation(temp_db: Path) -> None:
    """Verify that all required tables are successfully created by migrations."""
    conn = get_db_connection(temp_db)
    cursor = conn.execute("SELECT name FROM sqlite_master WHERE type='table';")
    tables = [row["name"] for row in cursor.fetchall()]
    conn.close()

    assert "users" in tables
    assert "clinics" in tables
    assert "receipts" in tables
    assert "templates" in tables
    assert "corrections" in tables


def test_insert_and_get_receipt(temp_db: Path) -> None:
    """Verify inserting and retrieving a receipt with JSON structures and clinic reference."""
    receipt_id = "test-receipt-uuid-1"
    source_path = "test/path/to/image.png"
    ocr_json = {"words": [{"text": "clinic name"}]}
    normalized_json = {"clinic": "clinic name", "amount": 1000, "date": "2026-06-19"}

    # Insert clinic first to satisfy FOREIGN KEY constraint
    clinic_id = "test-clinic-uuid"
    upsert_clinic(temp_db, clinic_id, "clinic name")

    insert_receipt(
        temp_db,
        receipt_id,
        source_path,
        ocr_json,
        normalized_json,
        clinic_id,
    )

    receipt = get_receipt(temp_db, receipt_id)
    assert receipt is not None
    assert receipt["id"] == receipt_id
    assert receipt["source_path"] == source_path
    assert receipt["ocr_json"] == ocr_json
    assert receipt["normalized_json"] == normalized_json
    assert receipt["clinic_id"] == clinic_id


def test_escape_like() -> None:
    """LIKE wildcards and the escape character itself are escaped (PR #78 L1)."""
    assert escape_like("IMG_001") == "IMG\\_001"
    assert escape_like("100%clinic") == "100\\%clinic"
    assert escape_like("back\\slash") == "back\\\\slash"
    assert escape_like("plain-stem") == "plain-stem"


def test_get_receipt_by_source_path_like_escape_wildcards(temp_db: Path) -> None:
    """Stem wildcards must not act as LIKE patterns; extension fallback still works."""
    upsert_clinic(temp_db, "clinic-1", "Clinic 1")
    insert_receipt(
        temp_db,
        "receipt-1",
        "dir/IMG_001.png",
        {"words": []},
        {"clinic": "Clinic 1"},
        "clinic-1",
    )

    # "_" must not match an arbitrary single character (IMGX001 != IMG_001).
    assert get_receipt_by_source_path(temp_db, "dir/IMGX001.jpg") is None

    # Extension-different fallback by stem still matches.
    receipt = get_receipt_by_source_path(temp_db, "dir/IMG_001.jpg")
    assert receipt is not None
    assert receipt["id"] == "receipt-1"


def test_get_receipt_by_source_path_like_escape_percent(temp_db: Path) -> None:
    """A "%" in the stem must not behave as a LIKE wildcard."""
    upsert_clinic(temp_db, "clinic-1", "Clinic 1")
    insert_receipt(
        temp_db,
        "receipt-1",
        "dir/100%clinic.png",
        {"words": []},
        {"clinic": "Clinic 1"},
        "clinic-1",
    )

    # "%" must not match an arbitrary string (100Xclinic != 100%clinic).
    assert get_receipt_by_source_path(temp_db, "dir/100Xclinic.jpg") is None

    receipt = get_receipt_by_source_path(temp_db, "dir/100%clinic.jpg")
    assert receipt is not None
    assert receipt["id"] == "receipt-1"


def test_get_receipt_by_source_path_exact_match_preferred(temp_db: Path) -> None:
    """Exact source_path match wins over stem-based LIKE matches deterministically."""
    upsert_clinic(temp_db, "clinic-1", "Clinic 1")
    # Inserted first: a LIKE-only candidate with a smaller rowid.
    insert_receipt(
        temp_db,
        "receipt-like",
        "dir/IMG_001.png",
        {"words": []},
        {"clinic": "Clinic 1"},
        "clinic-1",
    )
    # Exact match for the queried path.
    insert_receipt(
        temp_db,
        "receipt-exact",
        "dir/IMG_001.jpg",
        {"words": []},
        {"clinic": "Clinic 1"},
        "clinic-1",
    )

    receipt = get_receipt_by_source_path(temp_db, "dir/IMG_001.jpg")
    assert receipt is not None
    assert receipt["id"] == "receipt-exact"


def test_clinic_upsert(temp_db: Path) -> None:
    """Verify upsert operations on clinics, including handling unique constraints."""
    clinic_id = "clinic-1"
    upsert_clinic(temp_db, clinic_id, "Test Clinic")

    clinic = get_clinic_by_name(temp_db, "Test Clinic")
    assert clinic is not None
    assert clinic["id"] == clinic_id
    assert clinic["name"] == "Test Clinic"

    # Conflicted name should result in update (keeping unique constraint satisfied)
    new_clinic_id = "clinic-2"
    upsert_clinic(temp_db, new_clinic_id, "Test Clinic")
    clinic = get_clinic_by_name(temp_db, "Test Clinic")
    assert clinic is not None
    assert clinic["id"] == new_clinic_id


def test_upsert_template(temp_db: Path) -> None:
    """Verify templates upsert updates the correction data successfully."""
    clinic_id = "clinic-1"
    upsert_clinic(temp_db, clinic_id, "Clinic 1")

    template_id = "tpl-1"
    coords_corrections = {"amount": {"x_offset": 10, "y_offset": 5}}
    upsert_template(temp_db, template_id, clinic_id, 1, coords_corrections)

    # Query templates directly
    with get_db_connection(temp_db) as conn:
        row = conn.execute("SELECT * FROM templates WHERE id = ?", (template_id,)).fetchone()
        assert row is not None
        assert row["clinic_id"] == clinic_id
        assert row["version"] == 1
        assert json.loads(row["coords_corrections"]) == coords_corrections

    # Update templated config
    coords_corrections_updated = {"amount": {"x_offset": 15, "y_offset": -2}}
    upsert_template(temp_db, template_id, clinic_id, 2, coords_corrections_updated)

    with get_db_connection(temp_db) as conn:
        row = conn.execute("SELECT * FROM templates WHERE id = ?", (template_id,)).fetchone()
        assert row is not None
        assert row["version"] == 2
        assert json.loads(row["coords_corrections"]) == coords_corrections_updated


def test_add_correction(temp_db: Path) -> None:
    """Verify add_correction logs correction AND updates receipt's normalized_json in transaction."""
    clinic_id = "clinic-1"
    upsert_clinic(temp_db, clinic_id, "Clinic 1")

    user_id = "user-1"
    insert_user(temp_db, user_id, "Alice")

    receipt_id = "receipt-1"
    normalized_json = {"amount": 1000, "date": "2026-06-18"}
    insert_receipt(temp_db, receipt_id, "img.png", {}, normalized_json, clinic_id)

    add_correction(
        db_path=temp_db,
        receipt_id=receipt_id,
        field_name="amount",
        old_value="1000",
        new_value="1500",
        user_id=user_id,
    )

    # Check correction insertion
    with get_db_connection(temp_db) as conn:
        # Since correction_id is generated internally, get the last inserted correction
        row = conn.execute("SELECT * FROM corrections ORDER BY rowid DESC LIMIT 1").fetchone()
        assert row is not None
        assert row["receipt_id"] == receipt_id
        assert row["field_name"] == "amount"
        assert row["old_value"] == "1000"
        assert row["new_value"] == "1500"
        assert row["user_id"] == user_id

    # Check receipt update (amount must be changed to '1500')
    receipt = get_receipt(temp_db, receipt_id)
    assert receipt is not None
    assert receipt["normalized_json"]["amount"] == "1500"


def test_add_correction_nonexistent_receipt(temp_db: Path) -> None:
    """Verify add_correction raises ValueError if receipt doesn't exist."""
    with pytest.raises(ValueError, match="Receipt with ID .* does not exist"):
        add_correction(
            db_path=temp_db,
            receipt_id="nonexistent-receipt",
            field_name="amount",
            old_value="1000",
            new_value="1200",
        )


def test_add_correction_same_field_twice(temp_db: Path) -> None:
    """Verify add_correction works correctly for sequential corrections on the same field."""
    clinic_id = "clinic-twice"
    upsert_clinic(temp_db, clinic_id, "Test Clinic Twice")

    receipt_id = "receipt-twice"
    normalized_json = {"amount": 1000, "date": "2026-06-18"}
    insert_receipt(temp_db, receipt_id, "img.png", {}, normalized_json, clinic_id)

    # First correction: amount 1000 -> 2000
    add_correction(
        db_path=temp_db,
        receipt_id=receipt_id,
        field_name="amount",
        old_value="1000",
        new_value="2000",
    )

    # Verify first correction
    conn = get_db_connection(temp_db)
    try:
        row = conn.execute("SELECT * FROM corrections ORDER BY rowid DESC LIMIT 1").fetchone()
        assert row["field_name"] == "amount"
        assert row["old_value"] == "1000"
        assert row["new_value"] == "2000"
    finally:
        conn.close()

    receipt = get_receipt(temp_db, receipt_id)
    assert receipt is not None
    assert receipt["normalized_json"]["amount"] == "2000"

    # Second correction: amount 2000 -> 3000 (same field, sequential)
    add_correction(
        db_path=temp_db,
        receipt_id=receipt_id,
        field_name="amount",
        old_value="2000",
        new_value="3000",
    )

    # Verify second correction
    conn = get_db_connection(temp_db)
    try:
        rows = conn.execute(
            "SELECT * FROM corrections WHERE receipt_id = ? ORDER BY rowid",
            (receipt_id,),
        ).fetchall()
        assert len(rows) == 2
        assert rows[1]["field_name"] == "amount"
        assert rows[1]["old_value"] == "2000"
        assert rows[1]["new_value"] == "3000"
    finally:
        conn.close()

    receipt = get_receipt(temp_db, receipt_id)
    assert receipt is not None
    assert receipt["normalized_json"]["amount"] == "3000"


def test_add_correction_conflict_resolved(temp_db: Path) -> None:
    """Verify add_correction resolves old_value mismatch by using current value."""
    clinic_id = "clinic-conflict"
    upsert_clinic(temp_db, clinic_id, "Test Clinic Conflict")

    receipt_id = "receipt-conflict"
    normalized_json = {"amount": 1000}
    insert_receipt(temp_db, receipt_id, "img.png", {}, normalized_json, clinic_id)

    # Correct amount from 1000 -> 2000
    add_correction(temp_db, receipt_id, "amount", "1000", "2000")

    # Now normalized_json has amount="2000"
    # Try correction with wrong old_value "1000" (should auto-resolve)
    add_correction(temp_db, receipt_id, "amount", "1000", "3000")

    receipt = get_receipt(temp_db, receipt_id)
    assert receipt is not None
    assert receipt["normalized_json"]["amount"] == "3000"


def test_get_all_clinics(temp_db: Path) -> None:
    """複数クリニック登録後、全件が取得できる"""
    upsert_clinic(temp_db, "uuid-1", "ABCクリニック")
    upsert_clinic(temp_db, "uuid-2", "あおばクリニック")
    upsert_clinic(temp_db, "uuid-3", "デンタルクリニック")

    clinics = get_all_clinics(temp_db)
    assert len(clinics) == 3
    names = [c["name"] for c in clinics]
    assert "ABCクリニック" in names
    assert "あおばクリニック" in names
    assert "デンタルクリニック" in names


def test_get_all_clinics_empty(temp_db: Path) -> None:
    """クリニック未登録時に空リストが返る"""
    clinics = get_all_clinics(temp_db)
    assert clinics == []


def test_get_all_templates_with_names(temp_db: Path) -> None:
    """テンプレートがクリニック名付きで取得できる"""
    upsert_clinic(temp_db, "uuid-1", "ABCクリニック")
    upsert_template(
        temp_db,
        "tmpl-1",
        "uuid-1",
        version=1,
        coords_corrections={"amount": [[0, 0], [10, 0], [10, 10], [0, 10]]},
    )

    templates = get_all_templates_with_names(temp_db)
    assert len(templates) == 1
    assert templates[0]["clinic_name"] == "ABCクリニック"
    assert templates[0]["coords_corrections"] == {"amount": [[0, 0], [10, 0], [10, 10], [0, 10]]}


def test_get_all_templates_with_names_only_latest(temp_db: Path) -> None:
    """複数バージョンがある場合、最新版のみ取得される"""
    upsert_clinic(temp_db, "uuid-1", "ABCクリニック")
    upsert_template(
        temp_db,
        "tmpl-1",
        "uuid-1",
        version=1,
        coords_corrections={"amount": [[0, 0], [10, 0], [10, 10], [0, 10]]},
    )
    upsert_template(
        temp_db,
        "tmpl-1",
        "uuid-1",
        version=2,
        coords_corrections={"amount": [[5, 5], [15, 5], [15, 15], [5, 15]]},
    )

    templates = get_all_templates_with_names(temp_db)
    assert len(templates) == 1
    assert templates[0]["version"] == 2  # 最新版のみ


def test_get_all_templates_with_names_empty(temp_db: Path) -> None:
    """テンプレート未登録時に空リストが返る"""
    templates = get_all_templates_with_names(temp_db)
    assert templates == []


def test_get_latest_template_history_by_clinic(temp_db: Path) -> None:
    """クリニックの template_history は最新 version の 1 件を返す。"""
    upsert_clinic(temp_db, "clinic-1", "X")
    upsert_template(temp_db, "tmpl-1", "clinic-1", version=1, coords_corrections={"name": "v1"})

    assert get_latest_template_history_by_clinic(temp_db, "clinic-1") is None

    for version in range(1, 4):
        insert_template_history(
            temp_db,
            f"history-{version}",
            "tmpl-1",
            "clinic-1",
            version,
            {"name": f"v{version}"},
            None,
        )

    result = get_latest_template_history_by_clinic(temp_db, "clinic-1")
    assert result is not None
    assert result["version"] == 3
    assert result["coords_corrections"] == {"name": "v3"}


def test_get_latest_template_history_ignores_version_zero_and_null_coords(temp_db: Path) -> None:
    """version 0 または coords なしの履歴は参照候補にしない。"""
    upsert_clinic(temp_db, "clinic-1", "X")
    upsert_template(temp_db, "tmpl-1", "clinic-1", version=1, coords_corrections={"name": "v1"})
    insert_template_history(temp_db, "history-0", "tmpl-1", "clinic-1", 0, None, None)

    assert get_latest_template_history_by_clinic(temp_db, "clinic-1") is None


def test_get_latest_template_history_does_not_fallback_to_older_coords(temp_db: Path) -> None:
    """最新 version の coords が空なら、古い version へフォールバックしない。"""
    upsert_clinic(temp_db, "clinic-1", "X")
    upsert_template(temp_db, "tmpl-1", "clinic-1", version=2, coords_corrections={"name": "v2"})
    insert_template_history(temp_db, "history-1", "tmpl-1", "clinic-1", 1, {"name": "v1"}, None)
    insert_template_history(temp_db, "history-2", "tmpl-1", "clinic-1", 2, {}, None)

    assert get_latest_template_history_by_clinic(temp_db, "clinic-1") is None


def test_get_latest_template_history_same_version_uses_latest_created_at(temp_db: Path) -> None:
    """同じ version の履歴が複数ある場合は最新作成時刻の行を返す。"""
    upsert_clinic(temp_db, "clinic-1", "X")
    upsert_template(temp_db, "tmpl-1", "clinic-1", version=1, coords_corrections={"name": "v1"})
    insert_template_history(temp_db, "history-old", "tmpl-1", "clinic-1", 1, {"name": "old"}, None)
    insert_template_history(temp_db, "history-new", "tmpl-1", "clinic-1", 1, {"name": "new"}, None)

    result = get_latest_template_history_by_clinic(temp_db, "clinic-1")
    assert result is not None
    assert result["coords_corrections"] == {"name": "new"}


def test_get_latest_template_history_is_isolated_by_clinic(temp_db: Path) -> None:
    """他クリニックの履歴を返さない。"""
    upsert_clinic(temp_db, "clinic-1", "X")
    upsert_clinic(temp_db, "clinic-2", "Y")
    upsert_template(temp_db, "tmpl-1", "clinic-1", version=1, coords_corrections={"name": "v1"})
    upsert_template(temp_db, "tmpl-2", "clinic-2", version=1, coords_corrections={"name": "other"})
    insert_template_history(temp_db, "history-2", "tmpl-2", "clinic-2", 1, {"name": "other"}, None)

    assert get_latest_template_history_by_clinic(temp_db, "clinic-1") is None


class TestGetClinicById:
    def test_returns_clinic_dict(self, temp_db: Path):
        clinic_id = get_or_create_clinic(temp_db, "あおばクリニック")
        row = get_clinic_by_id(temp_db, clinic_id)
        assert row is not None
        assert row["id"] == clinic_id
        assert row["name"] == "あおばクリニック"

    def test_returns_none_for_unknown_id(self, temp_db: Path):
        assert get_clinic_by_id(temp_db, "no-such-id") is None


def test_apply_approved_correction_updates_atomically(temp_db: Path) -> None:
    """承認で templates 更新 + 新 history が原子的に入る。元の template_history 行は保持。"""
    from app.db import apply_approved_correction

    upsert_clinic(temp_db, "c1", "X")
    upsert_template(temp_db, "t1", "c1", version=2, coords_corrections={"name": "OLD"}, coord_basis="topmost")
    insert_template_history(temp_db, "h1", "t1", "c1", 2, {"name": "OLD"}, '["name"]', "user_correction")
    # template_history.receipt_id は receipts(id) への FK。承認対象 receipt を先に用意する。
    insert_receipt(temp_db, "r1", "/images/r1.jpg", None, None)

    applied = apply_approved_correction(
        temp_db,
        "c1",
        {"name": "NEW", "amount": "AMT"},
        changed_fields=["name", "amount"],
        receipt_id="r1",
    )
    assert applied is True

    with get_db_connection(temp_db) as conn:
        t = conn.execute("SELECT version, coords_corrections, coord_basis FROM templates WHERE id='t1'").fetchone()
        hist = conn.execute(
            "SELECT template_id, version, coords_corrections, change_reason, receipt_id "
            "FROM template_history ORDER BY rowid"
        ).fetchall()
        src = conn.execute("SELECT id, coords_corrections FROM template_history WHERE id='h1'").fetchone()

    assert t["version"] == 3
    assert t["coord_basis"] == "topmost"
    assert json.loads(t["coords_corrections"]) == {"name": "NEW", "amount": "AMT"}
    assert len(hist) == 2  # 元 h1 + 承認時スナップショット
    assert hist[1]["template_id"] == "t1"
    assert json.loads(hist[1]["coords_corrections"]) == {"name": "OLD"}  # 承認前 coords を記録
    assert hist[1]["change_reason"] == "template_history_approval"
    assert hist[1]["receipt_id"] == "r1"
    assert src["id"] == "h1"  # 元行は不変
    assert src["coords_corrections"] == '{"name": "OLD"}'


def test_apply_approved_correction_rejects_non_topmost(temp_db: Path) -> None:
    """coord_basis が topmost でない（date/不明）場合は反映しない。"""
    from app.db import apply_approved_correction

    upsert_clinic(temp_db, "c1", "X")
    upsert_template(temp_db, "t1", "c1", version=1, coords_corrections={"name": "A"}, coord_basis="date")

    assert apply_approved_correction(temp_db, "c1", {"name": "B"}, changed_fields=["name"]) is False

    with get_db_connection(temp_db) as conn:
        t = conn.execute("SELECT coords_corrections, version, coord_basis FROM templates WHERE id='t1'").fetchone()
        n_hist = conn.execute("SELECT COUNT(*) AS c FROM template_history").fetchone()["c"]
    assert t["coords_corrections"] == '{"name": "A"}'
    assert t["version"] == 1
    assert t["coord_basis"] == "date"
    assert n_hist == 0  # スナップショットも挿入されない


def test_apply_approved_correction_rejects_null_basis(tmp_path: Path) -> None:
    """coord_basis が NULL（基準不明）でも topmost 扱いせず反映しない（PR #76 [高-2]）。

    実運用スキーマは NOT NULL DEFAULT 'topmost' のため、ガードを検証できるよう
    coord_basis を NULL 許容にした最小スキーマの DB を作る（防御層の単体検証）。
    """
    sqlite3_db = tmp_path / "nullable_basis.sqlite3"

    def _create() -> None:
        with get_db_connection(sqlite3_db) as conn:  # type: ignore[arg-type]
            conn.execute(
                "CREATE TABLE clinics (id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"
            )
            conn.execute(
                "CREATE TABLE templates (id TEXT PRIMARY KEY, clinic_id TEXT NOT NULL, version INTEGER NOT NULL, "
                "coords_corrections TEXT, coord_basis TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"
            )
            conn.execute(
                "CREATE TABLE template_history (id TEXT PRIMARY KEY, template_id TEXT NOT NULL, clinic_id TEXT NOT NULL, "
                "version INTEGER NOT NULL, coords_corrections TEXT, changed_fields TEXT, change_reason TEXT, "
                "receipt_id TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"
            )
            conn.execute("INSERT INTO clinics (id, name) VALUES ('c1', 'X')")
            conn.execute(
                "INSERT INTO templates (id, clinic_id, version, coords_corrections, coord_basis) VALUES ('t1', 'c1', 1, ?, NULL)",
                ('{"name": "A"}',),
            )

    _create()

    from app.db import apply_approved_correction

    assert apply_approved_correction(sqlite3_db, "c1", {"name": "B"}, changed_fields=["name"]) is False

    with get_db_connection(sqlite3_db) as conn:  # type: ignore[arg-type]
        t = conn.execute("SELECT coords_corrections, coord_basis FROM templates WHERE id='t1'").fetchone()
        n_hist = conn.execute("SELECT COUNT(*) AS c FROM template_history").fetchone()["c"]
    assert t["coord_basis"] is None
    assert t["coords_corrections"] == '{"name": "A"}'
    assert n_hist == 0  # スナップショットも挿入されない


def test_apply_approved_correction_with_receipt_atomic(temp_db: Path) -> None:
    """①templates と ②receipts(normalized_json+corrections) が同一トランザクションで反映される。"""
    from app.db import apply_approved_correction_with_receipt

    upsert_clinic(temp_db, "c1", "X")
    upsert_template(temp_db, "t1", "c1", version=1, coords_corrections={"name": "OLD"}, coord_basis="topmost")
    insert_receipt(temp_db, "R1", "/x/R1.jpg", None, {"name": ""})

    ok = apply_approved_correction_with_receipt(
        temp_db,
        "c1",
        {"name": [[0, 100, 10, 110]]},
        changed_fields=["name"],
        receipt_id="R1",
        structured_updates={"name": {"before": "", "after": "山田太郎"}},
    )
    assert ok is True
    with get_db_connection(temp_db) as conn:
        t = conn.execute("SELECT version, coords_corrections FROM templates WHERE id='t1'").fetchone()
        assert t["version"] == 2
        assert json.loads(t["coords_corrections"]) == {"name": [[0, 100, 10, 110]]}
        # 履歴スナップショット（承認前 coords）が 1 件追加
        hist = conn.execute("SELECT coords_corrections, change_reason FROM template_history").fetchone()
        assert json.loads(hist[0]) == {"name": "OLD"}
        assert hist[1] == "template_history_approval"
        # receipts.normalized_json 更新
        r = conn.execute("SELECT normalized_json FROM receipts WHERE id='R1'").fetchone()
        assert json.loads(r[0])["name"] == "山田太郎"
        # corrections 行挿入
        corr = conn.execute(
            "SELECT field_name, old_value, new_value FROM corrections WHERE receipt_id='R1'"
        ).fetchall()
        assert len(corr) == 1
        assert corr[0]["field_name"] == "name"
        assert corr[0]["old_value"] == ""
        assert corr[0]["new_value"] == "山田太郎"


def test_apply_approved_correction_with_receipt_rolls_back_on_failure(temp_db: Path) -> None:
    """② の適用が失敗すると ①templates 更新も巻き戻る（単一 Tx、PR #76 [高-3]）。

    structured_updates のフィールドに after が無いと ValueError になり、同一 Tx により
    先に実行された templates 更新 + 履歴スナップショットもロールバックすることを検証する。
    """
    from app.db import apply_approved_correction_with_receipt

    upsert_clinic(temp_db, "c1", "X")
    upsert_template(temp_db, "t1", "c1", version=1, coords_corrections={"name": "OLD"}, coord_basis="topmost")
    insert_receipt(temp_db, "R1", "/x/R1.jpg", None, {"name": ""})

    with pytest.raises(ValueError, match="Invalid structured update for field: name"):
        apply_approved_correction_with_receipt(
            temp_db,
            "c1",
            {"name": [[0, 100, 10, 110]]},
            changed_fields=["name"],
            receipt_id="R1",
            structured_updates={"name": {"before": ""}},  # after 欠如 → ValueError
        )
    # ① も巻き戻る（templates 不変・履歴 0・corrections 0）
    with get_db_connection(temp_db) as conn:
        t = conn.execute("SELECT version, coords_corrections FROM templates WHERE id='t1'").fetchone()
        assert t["version"] == 1
        assert t["coords_corrections"] == '{"name": "OLD"}'
        assert conn.execute("SELECT COUNT(*) AS c FROM template_history").fetchone()["c"] == 0
        assert conn.execute("SELECT COUNT(*) AS c FROM corrections").fetchone()["c"] == 0
        r = conn.execute("SELECT normalized_json FROM receipts WHERE id='R1'").fetchone()
        assert json.loads(r[0]) == {"name": ""}


def test_apply_approved_correction_no_template_noop(temp_db: Path) -> None:
    """テンプレ未学習クリニックは no-op（False）で例外を投げず、行を作らない。"""
    from app.db import apply_approved_correction

    upsert_clinic(temp_db, "c2", "Y")
    assert apply_approved_correction(temp_db, "c2", {"name": "B"}, changed_fields=["name"]) is False
    with get_db_connection(temp_db) as conn:
        assert conn.execute("SELECT COUNT(*) AS c FROM templates").fetchone()["c"] == 0
        assert conn.execute("SELECT COUNT(*) AS c FROM template_history").fetchone()["c"] == 0
