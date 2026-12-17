"""Database helper module using SQLite."""

from __future__ import annotations
import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, Optional


def get_db_connection(db_path: str | Path) -> sqlite3.Connection:
    """Establish a connection to the SQLite database.

    Args:
        db_path: Path to the database file.

    Returns:
        sqlite3.Connection: Connection object with row_factory set and foreign keys enabled.
    """
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def get_read_only_db_connection(db_path: str | Path) -> Optional[sqlite3.Connection]:
    """Open an existing SQLite database through a read-only URI connection.

    Returns None without creating the file or its parent directory when the
    database path is missing or cannot be opened.
    """
    db_path = Path(db_path).expanduser()
    if not db_path.is_file():
        return None

    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True)
    except sqlite3.OperationalError:
        return None

    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON;")
    return conn


def insert_receipt(
    db_path: str | Path,
    receipt_id: str,
    source_path: str,
    ocr_json: Dict[str, Any] | None,
    normalized_json: Dict[str, Any] | None,
    clinic_id: str | None = None,
) -> None:
    """Insert a new receipt record into the database.

    Args:
        db_path: Path to the SQLite database.
        receipt_id: UUID string.
        source_path: Path of the source image or PDF.
        ocr_json: Raw OCR data as dict.
        normalized_json: Normalized data (date, amount, etc.) as dict.
        clinic_id: Optional clinic ID referencing clinics table.
    """
    ocr_str = json.dumps(ocr_json, ensure_ascii=False) if ocr_json is not None else None
    norm_str = json.dumps(normalized_json, ensure_ascii=False) if normalized_json is not None else None

    """
    コンテキストマネージャ（with conn:）として使用された場合、トランザクションのコミット/ロールバックのみを管理し、接続のクローズ（close()）は行いません。\n
    このため、with get_db_connection(db_path) as conn: のように呼び出すと、関数が終了してもデータベース接続（およびファイル記述子）がオープンされたままになり、コネクションリークが発生します。
    """
    conn = get_db_connection(db_path)
    try:
        with conn:
            conn.execute(
                """
                INSERT INTO receipts (id, source_path, ocr_json, normalized_json, clinic_id)
                VALUES (?, ?, ?, ?, ?)
                """,
                (receipt_id, str(source_path), ocr_str, norm_str, clinic_id),
            )
    finally:
        conn.close()


def get_receipt(db_path: str | Path, receipt_id: str) -> Optional[Dict[str, Any]]:
    """Retrieve a receipt from the database.

    Args:
        db_path: Path to the SQLite database.
        receipt_id: UUID string.

    Returns:
        Optional[Dict[str, Any]]: The receipt row as a dict, with JSON fields decoded,
                                  or None if not found.
    """
    conn = get_db_connection(db_path)
    try:
        cursor = conn.execute(
            """
            SELECT id, source_path, ocr_json, normalized_json, clinic_id, created_at
            FROM receipts
            WHERE id = ?
            """,
            (receipt_id,),
        )
        row = cursor.fetchone()
        if row is None:
            return None

        result = dict(row)
        if result["ocr_json"]:
            result["ocr_json"] = json.loads(result["ocr_json"])
        if result["normalized_json"]:
            result["normalized_json"] = json.loads(result["normalized_json"])
        return result
    finally:
        conn.close()


def upsert_clinic(db_path: str | Path, clinic_id: str, name: str) -> None:
    """Insert or update a clinic.

    Args:
        db_path: Path to the SQLite database.
        clinic_id: ID of the clinic.
        name: Name of the clinic.
    """
    conn = get_db_connection(db_path)
    try:
        with conn:
            conn.execute(
                """
                INSERT INTO clinics (id, name)
                VALUES (?, ?)
                ON CONFLICT(name) DO UPDATE SET id = excluded.id
                """,
                (clinic_id, name),
            )
    finally:
        conn.close()


def get_clinic_by_name(db_path: str | Path, name: str) -> Optional[Dict[str, Any]]:
    """Retrieve a clinic by its name.

    Args:
        db_path: Path to the SQLite database.
        name: Name of the clinic.

    Returns:
        Optional[Dict[str, Any]]: The clinic row as a dict, or None if not found.
    """
    conn = get_read_only_db_connection(db_path)
    if conn is None:
        return None
    try:
        cursor = conn.execute(
            "SELECT id, name, created_at FROM clinics WHERE name = ?",
            (name,),
        )
        row = cursor.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_clinic_by_id(db_path: str | Path, clinic_id: str) -> Optional[Dict[str, Any]]:
    """Retrieve a clinic by its ID.

    Args:
        db_path: Path to the SQLite database.
        clinic_id: The clinic ID.

    Returns:
        Optional[Dict[str, Any]]: The clinic dict with keys id, name, created_at,
                                  or None if no such clinic exists.
    """
    conn = get_db_connection(db_path)
    try:
        cursor = conn.execute(
            "SELECT id, name, created_at FROM clinics WHERE id = ?",
            (clinic_id,),
        )
        row = cursor.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


"""
get_clinic_by_name の接続リークを修正すると同時に、マルチプロセス環境での競合状態（レースコンディション）を安全に回避するための get_or_create_clinic ヘルパー関数を追加します。\n
これにより、同じクリニック名が同時に処理された場合でも、一意のクリニックIDを安全に取得・作成できるようになります。
"""


def get_or_create_clinic(db_path: str | Path, name: str) -> str:
    """Get the ID of a clinic by name, creating it if it doesn't exist.

    Args:
        db_path: Path to the SQLite database.
        name: Name of the clinic.

    Returns:
        str: The clinic ID.
    """
    import uuid

    clinic = get_clinic_by_name(db_path, name)
    if clinic:
        return clinic["id"]

    new_id = str(uuid.uuid4())
    conn = get_db_connection(db_path)
    try:
        with conn:
            conn.execute(
                "INSERT INTO clinics (id, name) VALUES (?, ?)",
                (new_id, name),
            )
        return new_id
    except sqlite3.IntegrityError:
        clinic = get_clinic_by_name(db_path, name)
        if clinic:
            return clinic["id"]
        raise
    finally:
        conn.close()


def get_all_clinics(db_path: str | Path) -> list[dict[str, Any]]:
    """Get all clinics from the database.

    Args:
        db_path: Path to the SQLite database.

    Returns:
        List of clinic dicts with keys id, name, created_at.
        Empty list if no clinics exist.
    """
    conn = get_db_connection(db_path)
    try:
        cursor = conn.execute("SELECT id, name, created_at FROM clinics ORDER BY name")
        return [dict(row) for row in cursor.fetchall()]
    finally:
        conn.close()


def get_all_templates_with_names(db_path: str | Path) -> list[dict[str, Any]]:
    """Get all templates with their associated clinic names.

    Only the latest version of each clinic's template is returned.
    coords_corrections is JSON-decoded. coord_basis is included so callers
    can guard against mixing coordinate bases (Issue #40).

    Args:
        db_path: Path to the SQLite database.

    Returns:
        List of template dicts with keys id, clinic_id, version,
        coords_corrections, created_at, clinic_name, coord_basis.
        Empty list if no templates exist.
    """
    conn = get_db_connection(db_path)
    try:
        cursor = conn.execute("""
            SELECT t.id, t.clinic_id, t.version, t.coords_corrections,
                   t.created_at, c.name as clinic_name, t.coord_basis
            FROM templates t
            JOIN clinics c ON t.clinic_id = c.id
            WHERE t.version = (
                SELECT MAX(t2.version) FROM templates t2 WHERE t2.clinic_id = t.clinic_id
            )
            """)
        results = []
        for row in cursor.fetchall():
            result = dict(row)
            if result["coords_corrections"]:
                result["coords_corrections"] = json.loads(result["coords_corrections"])
            results.append(result)
        return results
    finally:
        conn.close()


def upsert_template(
    db_path: str | Path,
    template_id: str,
    clinic_id: str,
    version: int,
    coords_corrections: Dict[str, Any],
    coord_basis: Optional[str] = None,
) -> None:
    """Upsert a template config for a clinic.

    Args:
        db_path: Path to the SQLite database.
        template_id: Unique template ID (UUID string).
        clinic_id: Associated clinic ID.
        version: Version number.
        coords_corrections: Dictionary containing OCR corrections.
        coord_basis: Optional coordinate basis ('topmost' / 'date').
            When None, keeps existing behavior (default to schema default
            'topmost' on insert; leaves the column unchanged on update).
    """
    coords_str = json.dumps(coords_corrections, ensure_ascii=False)

    # coord_basis 指定時のみ UPDATE 句に含める（None なら従来どおり不変を維持）
    if coord_basis is not None:
        update_clause = """
            clinic_id = excluded.clinic_id,
            version = excluded.version,
            coords_corrections = excluded.coords_corrections,
            coord_basis = excluded.coord_basis
        """
        values_sql = "(id, clinic_id, version, coords_corrections, coord_basis)"
        values_ph = "(?, ?, ?, ?, ?)"
        params = (template_id, clinic_id, version, coords_str, coord_basis)
    else:
        update_clause = """
            clinic_id = excluded.clinic_id,
            version = excluded.version,
            coords_corrections = excluded.coords_corrections
        """
        values_sql = "(id, clinic_id, version, coords_corrections)"
        values_ph = "(?, ?, ?, ?)"
        params = (template_id, clinic_id, version, coords_str)

    sql = f"""
        INSERT INTO templates {values_sql}
        VALUES {values_ph}
        ON CONFLICT(id) DO UPDATE SET
            {update_clause}
    """

    conn = get_db_connection(db_path)
    try:
        with conn:
            conn.execute(sql, params)
    finally:
        conn.close()


def add_correction(
    db_path: str | Path,
    receipt_id: str,
    field_name: str,
    old_value: str | None,
    new_value: str | None,
    user_id: str | None = None,
) -> None:
    """Add a user correction for a receipt and update its normalized_json in a single transaction.

    Args:
        db_path: Path to the SQLite database.
        receipt_id: ID of the receipt to correct.
        field_name: The field name being corrected (e.g. 'amount', 'date').
        old_value: Old value before correction.
        new_value: New corrected value.
        user_id: Optional ID of the user who made the correction.
    """
    import uuid

    correction_id = str(uuid.uuid4())
    conn = get_db_connection(db_path)
    try:
        with conn:
            # Retrieve the current receipt within the transaction
            cursor = conn.execute(
                "SELECT normalized_json FROM receipts WHERE id = ?",
                (receipt_id,),
            )
            row = cursor.fetchone()
            if not row:
                raise ValueError(f"Receipt with ID {receipt_id} does not exist.")

            norm_json_str = row["normalized_json"]
            norm_data = json.loads(norm_json_str) if norm_json_str else {}

            # Bug C fix: use the current value from normalized_json as old_value
            # to allow sequential corrections on the same field.
            current_value = norm_data.get(field_name)
            if str(current_value) != str(old_value):
                # Instead of raising, use the actual current value as old_value
                # so sequential corrections work correctly.
                old_value = str(current_value) if current_value is not None else old_value

            # Update the target field in the normalized JSON
            norm_data[field_name] = new_value
            updated_norm_json_str = json.dumps(norm_data, ensure_ascii=False)

            # Execute correction insertion and receipt normalized_json update
            conn.execute(
                """
                INSERT INTO corrections (id, receipt_id, field_name, old_value, new_value, user_id)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (correction_id, receipt_id, field_name, old_value, new_value, user_id),
            )
            conn.execute(
                "UPDATE receipts SET normalized_json = ? WHERE id = ?",
                (updated_norm_json_str, receipt_id),
            )
    finally:
        conn.close()


def insert_user(db_path: str | Path, user_id: str, name: str) -> None:
    """Insert a user.

    Args:
        db_path: Path to the SQLite database.
        user_id: ID of the user.
        name: Name of the user.
    """
    conn = get_db_connection(db_path)
    try:
        with conn:
            conn.execute(
                "INSERT INTO users (id, name) VALUES (?, ?)",
                (user_id, name),
            )
    finally:
        conn.close()


def escape_like(value: str) -> str:
    """Escape SQLite LIKE wildcards for use with ``LIKE ? ESCAPE '\\'``.

    ``%`` / ``_`` are LIKE wildcards and ``\\`` is the escape character itself,
    so all three must be escaped before embedding a raw string (e.g. a file
    stem) into a LIKE pattern.

    Args:
        value: Raw string to embed in a LIKE pattern.

    Returns:
        str: Escaped string safe to use as a LIKE pattern fragment.
    """
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def get_receipt_by_source_path(db_path: str | Path, source_path: str) -> Optional[Dict[str, Any]]:
    """Retrieve a receipt by its source_path.

    Falls back to a stem-based LIKE match so that a receipt is found even when
    the file extension differs. LIKE wildcards in the stem (``%`` / ``_``) are
    escaped, and the exact match takes precedence over LIKE matches with a
    deterministic ``ORDER BY`` so the returned row is stable.

    Args:
        db_path: Path to the SQLite database.
        source_path: The source path stored in the receipts table.

    Returns:
        Optional[Dict[str, Any]]: The receipt row as a dict with JSON fields decoded,
                                  or None if not found.
    """
    conn = get_db_connection(db_path)
    try:
        """
        拡張子が異なる場合でも、ファイル名（stem）が一致すればマッチするように、LIKE 検索を用いたフォールバック処理を追加する。\n
        """
        stem = Path(source_path).stem
        cursor = conn.execute(
            """
            SELECT id, source_path, ocr_json, normalized_json, clinic_id, created_at
            FROM receipts
            WHERE source_path = ? OR source_path LIKE ? ESCAPE '\\'
            ORDER BY CASE WHEN source_path = ? THEN 0 ELSE 1 END, id
            LIMIT 1
            """,
            (source_path, f"%/{escape_like(stem)}.%", source_path),
        )
        row = cursor.fetchone()
        if row is None:
            return None

        result = dict(row)
        if result["ocr_json"]:
            result["ocr_json"] = json.loads(result["ocr_json"])
        if result["normalized_json"]:
            result["normalized_json"] = json.loads(result["normalized_json"])
        return result
    finally:
        conn.close()


def get_latest_template_by_clinic(db_path: str | Path, clinic_id: str) -> Optional[Dict[str, Any]]:
    """Retrieve the latest template (highest version) for a clinic.

    Args:
        db_path: Path to the SQLite database.
        clinic_id: The clinic ID.

    Returns:
        Optional[Dict[str, Any]]: The template row as a dict with coords_corrections decoded,
                                  or None if no template exists.
    """
    conn = get_db_connection(db_path)
    try:
        cursor = conn.execute(
            """
            SELECT id, clinic_id, version, coords_corrections, coord_basis, created_at
            FROM templates
            WHERE clinic_id = ?
            ORDER BY version DESC
            LIMIT 1
            """,
            (clinic_id,),
        )
        row = cursor.fetchone()
        if row is None:
            return None

        result = dict(row)
        if result["coords_corrections"]:
            result["coords_corrections"] = json.loads(result["coords_corrections"])
        return result
    finally:
        conn.close()


def get_latest_template_history_by_clinic(db_path: str | Path, clinic_id: str) -> Optional[Dict[str, Any]]:
    """Retrieve the latest template_history row for a clinic only if it is valid.

    Args:
        db_path: Path to the SQLite database.
        clinic_id: The clinic ID.

    Returns:
        Optional[Dict[str, Any]]: Row as a dict with coords_corrections decoded,
        or None if no history exists or the latest row is not usable.
    """
    conn = get_read_only_db_connection(db_path)
    if conn is None:
        return None
    try:
        cursor = conn.execute(
            """
            SELECT id, template_id, clinic_id, version, coords_corrections,
                   changed_fields, change_reason, receipt_id, created_at
            FROM template_history
            WHERE clinic_id = ?
            ORDER BY version DESC, created_at DESC, rowid DESC
            LIMIT 1
            """,
            (clinic_id,),
        )
        row = cursor.fetchone()
        if row is None:
            return None

        result = dict(row)
        if result["version"] < 1 or not result["coords_corrections"]:
            return None

        try:
            coords_corrections = json.loads(result["coords_corrections"])
        except (json.JSONDecodeError, TypeError):
            return None

        if not isinstance(coords_corrections, (dict, list)) or not coords_corrections:
            return None
        result["coords_corrections"] = coords_corrections
        if result["changed_fields"]:
            result["changed_fields"] = json.loads(result["changed_fields"])
        return result
    finally:
        conn.close()


def insert_template_history(
    db_path: str | Path,
    history_id: str,
    template_id: str,
    clinic_id: str,
    version: int,
    coords_corrections: Dict[str, Any] | None,
    changed_fields: str | None,
    change_reason: str = "user_correction",
    receipt_id: str | None = None,
) -> None:
    """Insert a template history record before updating the template.

    Args:
        db_path: Path to the SQLite database.
        history_id: UUID string for the history record.
        template_id: The template ID.
        clinic_id: The clinic ID.
        version: The version number at the time of this snapshot.
        coords_corrections: The coords_corrections dict to snapshot.
        changed_fields: JSON string of field names that changed.
        change_reason: Reason for the change. Defaults to 'user_correction'.
        receipt_id: Optional receipt ID associated with the change.
    """
    coords_str = json.dumps(coords_corrections, ensure_ascii=False) if coords_corrections else None
    conn = get_db_connection(db_path)
    try:
        with conn:
            conn.execute(
                """
                INSERT INTO template_history
                    (id, template_id, clinic_id, version, coords_corrections, changed_fields, change_reason, receipt_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (history_id, template_id, clinic_id, version, coords_str, changed_fields, change_reason, receipt_id),
            )
    finally:
        conn.close()


def update_template_basis(
    db_path: str | Path,
    clinic_id: str,
    new_coords: Dict[str, Any],
    changed_fields: list[str] | None = None,
    history_reason: str = "basis_migration",
) -> bool:
    """Migrate a clinic's template coordinates to a new basis in one transaction.

    Records the pre-migration coordinates into ``template_history`` and updates
    ``coords_corrections`` plus ``coord_basis`` to ``'date'`` atomically, so the
    template is never left partially migrated. If the template is already in
    ``'date'`` basis, this is a no-op (guards against double conversion).

    Args:
        db_path: Path to the SQLite database.
        clinic_id: The clinic ID whose latest template should be migrated.
        new_coords: The new (date-basis) coords_corrections dict.
        changed_fields: Optional list of field names changed by the migration.
        history_reason: Reason recorded in template_history (default 'basis_migration').

    Returns:
        True if the template was migrated, False if there was nothing to migrate
        (no template, or already in date basis).
    """
    conn = get_db_connection(db_path)
    try:
        with conn:
            cursor = conn.execute(
                """
                SELECT id, version, coords_corrections, coord_basis
                FROM templates
                WHERE clinic_id = ?
                ORDER BY version DESC
                LIMIT 1
                """,
                (clinic_id,),
            )
            row = cursor.fetchone()
            if row is None or row["coord_basis"] == "date":
                return False

            old_coords = json.loads(row["coords_corrections"]) if row["coords_corrections"] else {}

            # Snapshot the pre-migration coords into history first (same transaction).
            import uuid

            history_id = str(uuid.uuid4())
            changed_str = json.dumps(changed_fields or list(old_coords.keys()), ensure_ascii=False)
            conn.execute(
                """
                INSERT INTO template_history
                    (id, template_id, clinic_id, version, coords_corrections, changed_fields, change_reason)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    history_id,
                    row["id"],
                    clinic_id,
                    row["version"],
                    json.dumps(old_coords, ensure_ascii=False) if old_coords else None,
                    changed_str,
                    history_reason,
                ),
            )

            conn.execute(
                """
                UPDATE templates
                SET coords_corrections = ?, coord_basis = 'date'
                WHERE id = ?
                """,
                (json.dumps(new_coords, ensure_ascii=False), row["id"]),
            )
            return True
    finally:
        conn.close()


def update_receipt_ocr_json_by_source(
    db_path: str | Path,
    source_path: str,
    ocr_json: Any,
) -> bool:
    """Update a receipt's stored ocr_json, matched by its source_path.

    Used to keep the persisted OCR box coordinates consistent with the raw
    JSON after date-anchor re-normalization (Issue #39, acceptance 6). Only the
    most recent matching receipt row is updated, so calling this on a pre-existing
    DB does not create duplicate rows.

    Args:
        db_path: Path to the SQLite database.
        source_path: The source_path of the receipt to update.
        ocr_json: The new OCR data (date-anchor basis) to store.

    Returns:
        True if a matching receipt row was updated, False otherwise.
    """
    ocr_str = json.dumps(ocr_json, ensure_ascii=False)
    conn = get_db_connection(db_path)
    try:
        with conn:
            cursor = conn.execute(
                """
                UPDATE receipts
                SET ocr_json = ?
                WHERE id = (
                    SELECT id FROM receipts
                    WHERE source_path = ? OR source_path LIKE ?
                    ORDER BY created_at DESC, rowid DESC
                    LIMIT 1
                )
                """,
                (ocr_str, source_path, f"%/{Path(source_path).name}"),
            )
            return cursor.rowcount > 0
    finally:
        conn.close()


def apply_approved_correction(
    db_path: str | Path,
    clinic_id: str,
    approved_coords: Dict[str, Any],
    changed_fields: list[str] | None = None,
    history_reason: str = "template_history_approval",
    receipt_id: str | None = None,
) -> bool:
    """承認済み補正座標を clinic の最新テンプレートへ原子的に反映する（Issue #75）。

    ``apply_approved_correction_with_receipt`` の構造化データ更新を伴わない薄いラッパー
    （templates 更新 + 履歴スナップショットのみ、単一トランザクション）。details は
    そちらの docstring を参照。

    Args:
        db_path: SQLite パス。
        clinic_id: 対象クリニック ID。
        approved_coords: 反映する coords_corrections dict（承認済み履歴座標）。
        changed_fields: history に記録する変更フィールド名。None なら approved_coords のキー。
        history_reason: 挿入する history スナップショットの理由（既定 'template_history_approval'）。
        receipt_id: この承認に関連する receipt ID（任意）。

    Returns:
        True で反映成功。テンプレ未学習または coord_basis が topmost でない場合は False。
    """
    return apply_approved_correction_with_receipt(
        db_path,
        clinic_id,
        approved_coords,
        changed_fields=changed_fields,
        history_reason=history_reason,
        receipt_id=receipt_id,
        structured_updates=None,
    )


def apply_approved_correction_with_receipt(
    db_path: str | Path,
    clinic_id: str,
    approved_coords: Dict[str, Any],
    changed_fields: list[str] | None = None,
    history_reason: str = "template_history_approval",
    receipt_id: str | None = None,
    structured_updates: Dict[str, Dict[str, Any]] | None = None,
) -> bool:
    """承認済み補正を①テンプレート座標（+履歴スナップショット）と②受信レシートの structured data へ、単一トランザクションで反映する（Issue #75, PR #76 [高-3]）。

    同一 ``with conn`` 内で: ①最新テンプレ参照 → ②coord_basis が topmost でない（date/NULL）なら
    中断（無変更）→ ③承認前 coords を template_history にスナップショット挿入 → ④templates を
    approved_coords と version+1 で UPDATE。receipt_id と structured_updates が指定されていれば、
    同じ接続で receipts.normalized_json の diff フィールド更新 + corrections 行挿入まで行う
    （部分反映を防ぐ）。承認元の template_history 行は変更・削除しない。ADR 001 に従い
    date/topmost 変換は行わない。

    Args:
        db_path: SQLite パス。
        clinic_id: 対象クリニック ID。
        approved_coords: 反映する coords_corrections dict（承認済み履歴座標）。
        changed_fields: history に記録する変更フィールド名。None なら approved_coords のキー。
        history_reason: 挿入する history スナップショットの理由（既定 'template_history_approval'）。
        receipt_id: この承認に関連する receipt ID（任意。structured 更新は receipt 併用時のみ）。
        structured_updates: {field: {"before": …, "after": …}} の補正案。None/None なら
            receipts 更新を伴わない。receipt 行が存在しない場合は ValueError（全体ロールバック）。

    Returns:
        True で反映成功。テンプレ未学習または coord_basis が topmost でない場合は False。
        ② 適用中の ValueError は例外として伝播（同一 Tx により ① も巻き戻る）。

        [PR80-P2-1] receipt_id 指定時、同一 (receipt_id, history_reason) の承認マーカーが
        template_history に存在すれば DB 更新を再実行せず True を返す（=「DB は承認済み状態」）。
        部分反映（DB 反映済み・structured ファイル書込失敗）後の再試行はファイル修復のみに
        なり、DB の行数は増えない。Tx 内の照会により CLI/Web 並行承認の TOCTOU も塞ぐ。
        ``apply_approved_correction``（receipt 無しの薄いラッパー）は receipt_id=None のため
        ガード対象外（挙動不変）。
    """
    conn = get_db_connection(db_path)
    try:
        with conn:
            if receipt_id:
                # [PR80-P2-1] 承認重複防止ガード: 同一 receipt × 同一理由の承認マーカーが存在する場合、
                # DB 更新を再実行しない（部分反映後の再試行 = ファイル修復のみの経路。Tx 内照会により
                # CLI/Web 並行承認の TOCTOU も塞ぐ）。True = 「DB は承認済み状態」を意味する。
                # receipt_id 無し（apply_approved_correction thin wrapper）は対象外（挙動不変）。
                already = conn.execute(
                    "SELECT 1 FROM template_history WHERE receipt_id = ? AND change_reason = ? LIMIT 1",
                    (str(receipt_id), history_reason),
                ).fetchone()
                if already:
                    return True
            cursor = conn.execute(
                """
                SELECT id, version, coords_corrections, coord_basis
                FROM templates
                WHERE clinic_id = ?
                ORDER BY version DESC
                LIMIT 1
                """,
                (clinic_id,),
            )
            row = cursor.fetchone()
            # coord_basis 不明（None）は topmost 扱いしない（PR #76 レビュー [高-2]）。
            # Issue 受け入れ条件「座標基準不明/非 topmost では DB を変更しない」および
            # ADR 001「topmost と確認できない場合は反映しない」に従い厳密に判定する。
            if row is None or row["coord_basis"] != "topmost":
                return False

            old_coords = json.loads(row["coords_corrections"]) if row["coords_corrections"] else {}
            changed = json.dumps(
                changed_fields if changed_fields is not None else list(approved_coords.keys()),
                ensure_ascii=False,
            )

            import uuid

            history_id = str(uuid.uuid4())
            conn.execute(
                """
                INSERT INTO template_history
                    (id, template_id, clinic_id, version, coords_corrections, changed_fields, change_reason, receipt_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    history_id,
                    row["id"],
                    clinic_id,
                    row["version"],
                    json.dumps(old_coords, ensure_ascii=False) if old_coords else None,
                    changed,
                    history_reason,
                    receipt_id,
                ),
            )
            conn.execute(
                "UPDATE templates SET coords_corrections = ?, version = ? WHERE id = ?",
                (json.dumps(approved_coords, ensure_ascii=False), row["version"] + 1, row["id"]),
            )

            if receipt_id and structured_updates:
                _apply_corrections_to_receipt(conn, receipt_id, structured_updates)
        return True
    finally:
        conn.close()


def _apply_corrections_to_receipt(
    conn: sqlite3.Connection,
    receipt_id: str,
    structured_updates: Dict[str, Dict[str, Any]],
) -> None:
    """承認済み補正を単一接続（呼び出し側のトランザクション内）で receipts.normalized_json / corrections 行へ反映する内部ヘルパ。

    ``add_correction`` のロジックを同一接続で実行するもので、approve 時の ①templates 更新と
    ②structured data 更新を単一トランザクションにするために使う（PR #76 [高-3]）。receipt 行が
    存在しない場合は ValueError を起こし、呼び出し側のトランザクション全体をロールバックさせる。

    Args:
        conn: 既に開かれた（トランザクション内の）接続。
        receipt_id: 対象 receipt ID。
        structured_updates: {field: {"before": …, "after": …}}。after が欠如したフィールドは
            ValueError（不整合データの事故反映を防ぐ）。
    """
    import uuid

    row = conn.execute(
        "SELECT normalized_json FROM receipts WHERE id = ?",
        (receipt_id,),
    ).fetchone()
    if not row:
        raise ValueError(f"Receipt with ID {receipt_id} does not exist.")

    norm_data = json.loads(row["normalized_json"]) if row["normalized_json"] else {}
    for field, diff in structured_updates.items():
        if diff is None or "after" not in diff:
            raise ValueError(f"Invalid structured update for field: {field}")
        after = diff["after"]
        current = norm_data.get(field)
        old_value = None if current is None else str(current)
        conn.execute(
            """
            INSERT INTO corrections (id, receipt_id, field_name, old_value, new_value)
            VALUES (?, ?, ?, ?, ?)
            """,
            (str(uuid.uuid4()), receipt_id, field, old_value, None if after is None else str(after)),
        )
        norm_data[field] = after

    conn.execute(
        "UPDATE receipts SET normalized_json = ? WHERE id = ?",
        (json.dumps(norm_data, ensure_ascii=False), receipt_id),
    )
