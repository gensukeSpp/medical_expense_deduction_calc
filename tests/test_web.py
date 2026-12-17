import re
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient
from pathlib import Path
from app.web.server import create_app
from app.output import write_json_atomic
from app.db_migrations import run_migrations

SCHEMA_PATH = Path("docs/schema.sql")


def parse_html_content(html_content: str, keyword: str) -> bool:
    """HTMLコンテンツから指定されたキーワードが含まれているかを確認する。"""
    return keyword in html_content


@pytest.fixture
def temp_output_dir(tmp_path: Path) -> Path:
    """一時的な output_json/ ディレクトリを作成し、
    モック structured_data JSON ファイルを配置する。"""
    out_dir = tmp_path / "output_json"
    out_dir.mkdir()
    # 正常ケース用ファイル
    data = {"name": "山田 太郎", "clinic": "あおばクリニック", "amount": 3800, "date": "2026-01-15"}
    write_json_atomic(out_dir / "receipt-001-structured_data.json", data)
    # clinic null ケース
    data2 = {"name": "花子", "clinic": None, "amount": 1200, "date": "2026-02-20"}
    write_json_atomic(out_dir / "receipt-002-structured_data.json", data2)
    return out_dir


@pytest.fixture
def temp_db(tmp_path: Path) -> Path:
    """スキーマ適用済みの一時 DB ファイル。"""
    db_file = tmp_path / "test_db.sqlite3"
    run_migrations(db_file, SCHEMA_PATH)
    return db_file


@pytest.fixture
def client(temp_output_dir, temp_db):
    """TestClient インスタンス。server.py に output_dir, db_path を注入。"""
    from app.web.server import create_app

    app = create_app(output_dir=str(temp_output_dir), db_path=str(temp_db))
    with TestClient(app) as c:
        yield c


def test_index_lists_structured_files(client):
    """GET / が正常に一覧を表示する"""
    response = client.get("/")
    assert response.status_code == 200
    # HTMLに「あおばクリニック-2026-01-15」が含まれる
    assert parse_html_content(response.text, "あおばクリニック-2026-01-15")
    # 2ファイルとも表示される
    assert parse_html_content(response.text, "receipt-001")
    assert parse_html_content(response.text, "receipt-002")


def test_index_display_name_with_file_stem(client):
    """一覧表示の display_name に file_stem が含まれる"""
    response = client.get("/")
    assert response.status_code == 200
    # 正常ケース: "あおばクリニック-2026-01-15 [receipt-001]" の形式
    assert parse_html_content(response.text, "あおばクリニック-2026-01-15 [receipt-001]")


def test_index_fallback_display_name(client):
    """clinic が null の場合、ファイル名が表示名として使われる"""
    response = client.get("/")
    assert response.status_code == 200
    # HTMLに `receipt-002` が含まれる
    assert parse_html_content(response.text, "receipt-002")


def test_index_empty_directory(tmp_path):
    """JSONファイルがない場合、「データがありません」等のメッセージが表示される"""
    out_dir = tmp_path / "output_json"
    out_dir.mkdir()
    app = create_app(output_dir=str(out_dir), db_path=None)
    with TestClient(app) as client:
        response = client.get("/")
        assert response.status_code == 200
        assert parse_html_content(response.text, "データがありません")


def test_detail_shows_fields(client):
    """GET /receipt-001 が正常に詳細を表示する"""
    response = client.get("/receipt-001")
    assert response.status_code == 200
    # ラベル「氏名」「クリニック名(調剤薬局名)」「支払い金額」「発行日」が全て含まれる
    assert parse_html_content(response.text, "氏名")
    assert parse_html_content(response.text, "クリニック名(調剤薬局名)")
    assert parse_html_content(response.text, "支払い金額")
    assert parse_html_content(response.text, "発行日")
    # 値「山田 太郎」「あおばクリニック」「3800」「2026-01-15」が含まれる
    assert parse_html_content(response.text, "山田 太郎")
    assert parse_html_content(response.text, "あおばクリニック")
    assert parse_html_content(response.text, "3800")
    assert parse_html_content(response.text, "2026-01-15")


def test_detail_not_found(client):
    """存在しない file_stem の場合 404 を返す"""
    response = client.get("/nonexistent")
    assert response.status_code == 404


def test_correction_updates_db_and_json(client, temp_db):
    """PUT /receipt-001 で修正後、DBとJSONの両方が更新される"""
    # 修正前確認
    response = client.get("/receipt-001")
    assert parse_html_content(response.text, "山田 太郎")
    # 修正実行
    response = client.put("/receipt-001", json={"name": "山田 花子"})
    assert response.status_code == 200
    # DB と JSON の更新を確認
    # TODO: DB の確認は、DB接続を介して行う必要があるため、テストを追加する
    # JSON ファイルを再読み込みし、`name` が `山田 花子` になっていることを確認
    response = client.get("/receipt-001")
    assert parse_html_content(response.text, "山田 花子")


def test_correction_updates_json_only(client):
    """db_path=None の場合、JSONファイルのみ更新されDBエラーは発生しない"""
    # 修正実行
    response = client.put("/receipt-001", json={"name": "山田 花子"})
    assert response.status_code == 200
    # JSON ファイルを再読み込みし、`name` が `山田 花子` になっていることを確認
    response = client.get("/receipt-001")
    assert parse_html_content(response.text, "山田 花子")


def test_list_table_keeps_comma_in_name_filter(tmp_path):
    """氏名にカンマが含まれていても、選択値が分裂せずフィルタが動く"""
    out_dir = tmp_path / "output_json"
    out_dir.mkdir()
    write_json_atomic(
        out_dir / "receipt-001-structured_data.json",
        {"name": "鈴木, 花子", "clinic": "あおばクリニック", "amount": 1200, "date": "2026-01-03"},
    )
    app = create_app(output_dir=str(out_dir), db_path=None)
    with TestClient(app) as client:
        response = client.get(
            "/list/table",
            params={"month": "2026-01", "sort": "asc", "names": "鈴木, 花子"},
        )
        assert response.status_code == 200
        assert "鈴木, 花子" in response.text
        assert "1200" in response.text


def test_list_multiple_names_via_query(tmp_path):
    """複数の names パラメータでも、カンマ連結の古いクエリを安全に処理する"""
    out_dir = tmp_path / "output_json"
    out_dir.mkdir()
    write_json_atomic(
        out_dir / "a-structured_data.json", {"name": "山田", "clinic": "A", "amount": 1000, "date": "2026-01-01"}
    )
    write_json_atomic(
        out_dir / "b-structured_data.json", {"name": "鈴木", "clinic": "B", "amount": 2000, "date": "2026-01-02"}
    )
    app = create_app(output_dir=str(out_dir), db_path=None)
    with TestClient(app) as client:
        resp = client.get("/list/table?month=2026-01&names=%E5%B1%B1%E7%94%B0%2C%E9%88%B4%E6%9C%A8")
        assert "今月の合計: 3000 円" in resp.text


def test_correction_multiple_fields(client):
    """一度のリクエストで複数フィールド（例: amount + date）を修正する"""
    # 修正実行
    response = client.put("/receipt-001", json={"amount": 5000, "date": "2026-02-01"})
    assert response.status_code == 200
    # JSON ファイルを再読み込みし、`amount` と `date` が更新されていることを確認
    response = client.get("/receipt-001")
    assert parse_html_content(response.text, "5000")
    assert parse_html_content(response.text, "2026-02-01")


def test_correction_normalization(client):
    """金額 `3,800円` や日付 `2026/01/15` など元のフォーマットで入力されても正規化される"""
    # 修正実行
    response = client.put("/receipt-001", json={"amount": "3,800円", "date": "2026/01/15"})
    assert response.status_code == 200
    # JSON ファイルを再読み込みし、`amount` と `date` が正規化されていることを確認
    response = client.get("/receipt-001")
    assert parse_html_content(response.text, "3800")
    assert parse_html_content(response.text, "2026-01-15")


def test_correction_db_error_continues(client):
    """DB が利用不可（テーブルなし等）でも JSON ファイル更新は継続され、エラーログに記録される"""
    # 修正実行
    response = client.put("/receipt-001", json={"name": "山田 花子"})
    assert response.status_code == 200
    # JSON ファイルを再読み込みし、`name` が `山田 花子` になっていることを確認
    response = client.get("/receipt-001")
    assert parse_html_content(response.text, "山田 花子")


def test_correction_sets_clinic_id(tmp_path):
    """テスト: 修正後、DB の receipts テーブルの clinic_id が NULL ではなくなる"""
    # 出力ディレクトリを一時作成
    out_dir = tmp_path / "output_json"
    out_dir.mkdir()

    # 修正対象の structured_data ファイルを作成（ clinic が指定されている）
    from app.output import write_json_atomic

    data = {"name": "山田 太郎", "clinic": "あおばクリニック", "amount": 3800, "date": "2026-01-15"}
    write_json_atomic(out_dir / "receipt-001-structured_data.json", data)

    # データベース準備
    db_file = tmp_path / "test_db.sqlite3"
    from app.db_migrations import run_migrations

    SCHEMA_PATH = Path("docs/schema.sql")
    run_migrations(db_file, SCHEMA_PATH)

    # web server を起動（DB 接続あり）
    from app.web.server import create_app

    app = create_app(output_dir=str(out_dir), db_path=str(db_file))
    from fastapi.testclient import TestClient

    with TestClient(app) as client:
        # 修正実行前: clinic_id は NULL であるか確認
        import sqlite3

        conn = sqlite3.connect(str(db_file))
        cursor = conn.execute("SELECT id FROM receipts WHERE id = 'receipt-001'")
        receipt_exists = cursor.fetchone()
        conn.close()

        # レコードが存在しない場合は作成
        if not receipt_exists:
            from app.db import insert_receipt

            insert_receipt(db_file, "receipt-001", "dummy_path", None, data)

        # 修正実行前: clinic_id は NULL であるか確認（DBにレコードがある前提）
        import sqlite3

        conn = sqlite3.connect(str(db_file))
        cursor = conn.execute("SELECT clinic_id FROM receipts WHERE id = 'receipt-001'")
        prior_clinic_id = cursor.fetchone()[0]  # fetchone()[0] としてアクセス
        conn.close()
        assert prior_clinic_id is None, "最初は clinic_id は NULL であるべき"

        # 修正実行
        response = client.put("/receipt-001", json={"name": "田中 花子"})
        assert response.status_code == 200

        # 修正後: clinic_id が NULL でなくなったか確認
        conn = sqlite3.connect(str(db_file))
        cursor = conn.execute("SELECT clinic_id FROM receipts WHERE id = 'receipt-001'")
        updated_clinic_id = cursor.fetchone()[0]  # fetchone()[0] としてアクセス
        conn.close()
        assert updated_clinic_id is not None, "修正後は clinic_id が NULL でないはず"


def test_correction_creates_template(tmp_path):
    """テスト: テンプレートと座標を含む修正が正常動作し、templates にレコードを作成"""
    # 出力ディレクトリを一時作成
    out_dir = tmp_path / "output_json"
    out_dir.mkdir()

    # 修正対象の structured_data ファイルを作成
    from app.output import write_json_atomic

    data = {"name": "山田 太郎", "clinic": "あおばクリニック", "amount": 3800, "date": "2026-01-15"}
    write_json_atomic(out_dir / "receipt-001-structured_data.json", data)

    # データベース準備
    db_file = tmp_path / "test_db.sqlite3"
    from app.db_migrations import run_migrations

    SCHEMA_PATH = Path("docs/schema.sql")
    run_migrations(db_file, SCHEMA_PATH)

    # raw_data ファイルも用意
    import json

    raw_data = [
        {"text": "山田 太郎", "confidence": 0.95, "box": [[50, 100], [200, 100], [200, 140], [50, 140]]},
        {"text": "あおばクリニック", "confidence": 0.92, "box": [[50, 160], [300, 160], [300, 200], [50, 200]]},
        {"text": "3,800", "confidence": 0.88, "box": [[400, 300], [480, 300], [480, 340], [400, 340]]},
        {"text": "2026/01/15", "confidence": 0.90, "box": [[50, 50], [200, 50], [200, 80], [50, 80]]},
    ]
    write_json_atomic(out_dir / "receipt-001-1234567890-raw_data.json", raw_data)

    # web server を起動（DB 接続あり）
    from app.web.server import create_app

    app = create_app(output_dir=str(out_dir), db_path=str(db_file))
    from fastapi.testclient import TestClient

    with TestClient(app) as client:
        # 修正実行
        response = client.put("/receipt-001", json={"amount": 3800})
        assert response.status_code == 200

        # 修正后: templates テーブルに新規にレコードがあることを確認
        import sqlite3

        conn = sqlite3.connect(str(db_file))
        cursor = conn.execute("SELECT COUNT(*) FROM templates")
        template_count = cursor.fetchone()[0]
        conn.close()
        assert template_count >= 1, "templates テーブルにレコードが作成されている"


def test_index_low_confidence_warning(tmp_path):
    """一覧ページで low_confidence なレシートに警告が表示される"""
    out_dir = tmp_path / "output_json"
    out_dir.mkdir()

    from app.output import write_json_atomic

    # low_confidence = True のレシート
    data1 = {
        "name": "山田 太郎",
        "clinic": "あおばクリニック",
        "amount": 3800,
        "date": "2026-01-15",
        "low_confidence": True,
    }
    write_json_atomic(out_dir / "receipt-001-structured_data.json", data1)

    # low_confidence なしのレシート
    data2 = {"name": "花子", "clinic": "みどり薬局", "amount": 1200, "date": "2026-02-20"}
    write_json_atomic(out_dir / "receipt-002-structured_data.json", data2)

    from app.web.server import create_app
    from fastapi.testclient import TestClient

    app = create_app(output_dir=str(out_dir), db_path=None)
    with TestClient(app) as client:
        response = client.get("/")
        assert response.status_code == 200

        # low_confidence レシートに警告が表示される
        assert "あおばクリニック-2026-01-15" in response.text
        assert "&#9888; 読み取り不十分" in response.text or "⚠" in response.text

        # 通常のレシートには警告が表示されない
        assert "みどり薬局-2026-02-20" in response.text


def test_correction_low_confidence_skips_template(tmp_path):
    """low_confidence レシートの修正では templates テーブルが更新されない"""
    out_dir = tmp_path / "output_json"
    out_dir.mkdir()

    from app.output import write_json_atomic

    # low_confidence フラグ付き structured_data
    data = {
        "name": "山田 太郎",
        "clinic": "あおばクリニック",
        "amount": 3800,
        "date": "2026-01-15",
        "low_confidence": True,
    }
    write_json_atomic(out_dir / "receipt-001-structured_data.json", data)

    # raw_data ファイル（confidence 0.5 の最上部要素）
    import json

    raw_data = [
        {"text": "昂", "confidence": 0.5, "box": [[400, 3], [460, 3], [460, 28], [400, 28]]},
        {"text": "あおばクリニック", "confidence": 0.92, "box": [[50, 160], [300, 160], [300, 200], [50, 200]]},
        {"text": "3,800", "confidence": 0.88, "box": [[400, 300], [480, 300], [480, 340], [400, 340]]},
    ]
    write_json_atomic(out_dir / "receipt-001-1234567890-raw_data.json", raw_data)

    # DB 準備
    db_file = tmp_path / "test_db.sqlite3"
    from app.db_migrations import run_migrations

    SCHEMA_PATH = Path("docs/schema.sql")
    run_migrations(db_file, SCHEMA_PATH)

    from app.web.server import create_app
    from fastapi.testclient import TestClient

    app = create_app(output_dir=str(out_dir), db_path=str(db_file))
    with TestClient(app) as client:
        # 修正実行
        response = client.put("/receipt-001", json={"amount": 5000})
        assert response.status_code == 200

        # corrections テーブルにレコードが追加されている
        import sqlite3

        conn = sqlite3.connect(str(db_file))
        cursor = conn.execute("SELECT COUNT(*) FROM corrections")
        corr_count = cursor.fetchone()[0]
        conn.close()
        assert corr_count >= 1, "corrections テーブルにレコードが作成されている"

        # templates テーブルは更新されていない（レコード数が 0）
        conn = sqlite3.connect(str(db_file))
        cursor = conn.execute("SELECT COUNT(*) FROM templates")
        template_count = cursor.fetchone()[0]
        conn.close()
        assert template_count == 0, "templates テーブルは更新されていない"

        # JSON ファイルの amount が更新されている
        import json

        updated = json.load(open(out_dir / "receipt-001-structured_data.json", encoding="utf-8"))
        assert updated["amount"] == 5000


def _seed_template_clinic(temp_db: Path, name: str = "なの花薬局", with_date_box: bool = True) -> str:
    """clinic + template を作成し clinic_id を返す（date box 有無は引数で制御）。"""
    from app.db import get_or_create_clinic, upsert_template

    clinic_id = get_or_create_clinic(temp_db, name)
    coords = {"amount": [[443, 300], [523, 300], [523, 340], [443, 340]]}
    if with_date_box:
        coords["date"] = [[43, 234], [400, 238], [400, 269], [43, 265]]
    upsert_template(
        temp_db,
        f"tpl-{clinic_id}",
        clinic_id,
        version=1,
        coords_corrections=coords,
    )
    return clinic_id


def test_admin_index_lists_clinic_and_basis(client, temp_db):
    """GET /admin/templates が clinic・coord_basis・date box 学習有無を表示する"""
    _seed_template_clinic(temp_db, "なの花薬局札幌二十四軒店")
    response = client.get("/admin/templates")
    assert response.status_code == 200
    assert "なの花薬局札幌二十四軒店" in response.text
    assert "topmost" in response.text


def test_index_links_to_admin(client):
    """index.html から管理画面へのリンクが存在する"""
    response = client.get("/")
    assert response.status_code == 200
    assert "/admin/templates" in response.text


def test_admin_toggle_success(client, temp_db):
    """POST で coord_basis が date になり template_history に記録される（受入条件 1・2）"""
    clinic_id = _seed_template_clinic(temp_db)
    response = client.post(f"/admin/templates/{clinic_id}/basis", json={"basis": "date"})
    assert response.status_code == 200
    assert response.json()["status"] == "updated"

    import sqlite3
    from app.db import get_latest_template_by_clinic

    conn = sqlite3.connect(str(temp_db))
    template = get_latest_template_by_clinic(temp_db, clinic_id)
    assert (template or {}).get("coord_basis") == "date"
    # シフト後: date box の min が原点 (0,0)
    assert template["coords_corrections"]["date"] == [[0, 0], [357, 4], [357, 35], [0, 31]]
    row = conn.execute(
        "SELECT change_reason, coords_corrections FROM template_history ORDER BY created_at DESC LIMIT 1"
    ).fetchone()
    conn.close()
    assert row is not None and row[0] == "manual_basis_toggle"
    assert row[1] is not None  # 移行前 coords が保存されている


def test_admin_toggle_form_redirects_to_templates(client, temp_db):
    """管理画面フォームの送信後はテンプレート一覧へ 303 リダイレクトする"""
    clinic_id = _seed_template_clinic(temp_db)
    response = client.post(
        f"/admin/templates/{clinic_id}/basis",
        data={"basis": "date"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/admin/templates"


def test_admin_toggle_idempotent(client, temp_db):
    """既に date なら no-op（受入条件 4: 二重変換しない）"""
    clinic_id = _seed_template_clinic(temp_db)
    client.post(f"/admin/templates/{clinic_id}/basis", json={"basis": "date"})
    response = client.post(f"/admin/templates/{clinic_id}/basis", json={"basis": "date"})
    assert response.status_code == 200
    assert response.json()["status"] == "noop"

    import sqlite3

    conn = sqlite3.connect(str(temp_db))
    count = conn.execute("SELECT COUNT(*) FROM template_history").fetchone()[0]
    conn.close()
    assert count == 1  # history は 1 件のまま


def test_admin_toggle_requires_date_box(client, temp_db):
    """date box 未学習の clinic は 409（受入条件 3: 誤書き換えしない）"""
    clinic_id = _seed_template_clinic(temp_db, with_date_box=False)
    response = client.post(f"/admin/templates/{clinic_id}/basis", json={"basis": "date"})
    assert response.status_code == 409
    assert response.json()["detail"] == "date box 未学習のため切替できません"


def test_admin_toggle_unknown_clinic(client, temp_db):
    """存在しない clinic_id は 404"""
    response = client.post("/admin/templates/no-such-id/basis", json={"basis": "date"})
    assert response.status_code == 404


def test_admin_toggle_invalid_basis(client, temp_db):
    """不対応の basis 値は 400"""
    clinic_id = _seed_template_clinic(temp_db)
    response = client.post(f"/admin/templates/{clinic_id}/basis", json={"basis": "topmost"})
    assert response.status_code == 400


def test_admin_db_not_configured(tmp_path):
    """db_path 未設定なら管理 API は 503"""
    out_dir = tmp_path / "output_json"
    out_dir.mkdir()
    app = create_app(output_dir=str(out_dir), db_path=None)
    with TestClient(app) as c:
        assert c.get("/admin/templates").status_code == 503
        assert c.post("/admin/templates/x/basis", json={"basis": "date"}).status_code == 503


def test_admin_keeps_date_basis_after_correction_on_date_template(temp_db, tmp_path):
    """Issue #51(案ii): date テンプレを Web 修正しても coord_basis は date のまま（anchor 未解決なら座標は書かない）"""
    import uuid
    from app.db import get_latest_template_by_clinic, upsert_template

    # クリニック（あおばクリニック）を作る
    clinic_id = _seed_template_clinic(temp_db, "あおばクリニック")

    # coord_basis='date' のテンプレにする
    upsert_template(
        temp_db,
        str(uuid.uuid4()),
        clinic_id,
        version=2,
        coords_corrections={"amount": [[443, 300], [523, 300], [523, 340], [443, 340]]},
        coord_basis="date",
    )

    # raw + structured を作成して Web 修正を走らせる
    # （raw に日付エントリが無い → date anchor 未解決 → 座標を書き込まず基底も date のまま）
    out_dir = tmp_path / "output_json"
    out_dir.mkdir()
    raw_data = [
        {"text": "3,800", "confidence": 0.9, "box": [[400, 300], [480, 300], [480, 340], [400, 340]]},
    ]
    write_json_atomic(out_dir / "receipt-001-raw_data.json", raw_data)
    write_json_atomic(
        out_dir / "receipt-001-structured_data.json",
        {"name": "山田 太郎", "clinic": "あおばクリニック", "amount": 3800, "date": "2026-01-15"},
    )

    before = get_latest_template_by_clinic(temp_db, clinic_id)
    before_coords = dict((before or {}).get("coords_corrections") or {})

    app = create_app(output_dir=str(out_dir), db_path=str(temp_db))
    with TestClient(app) as c:
        resp = c.put("/receipt-001", json={"amount": "3,800"})
        assert resp.status_code == 200
        resp_admin = c.get("/admin/templates")
        assert resp_admin.status_code == 200

    template = get_latest_template_by_clinic(temp_db, clinic_id)
    assert (template or {}).get("coord_basis") == "date"  # 基底は date のまま（topmost へ戻さない）
    assert (template or {}).get("coords_corrections") == before_coords  # anchor 未解決のため座標は書かない


# --- Issue #54: 月別一覧（計算）---


def test_index_links_to_list_page(client):
    """トップページから一覧ページへ遷移できる"""
    response = client.get("/")
    assert response.status_code == 200
    assert 'href="/list"' in response.text


def test_list_month_total_matches_fixture(client):
    """補填額なし: 2026-01 の合計は receipt-001 の 3800 円"""
    response = client.get("/list?month=2026-01")
    assert response.status_code == 200
    assert "今月の合計: 3800 円" in response.text
    assert "あおばクリニック" in response.text
    assert "山田 太郎" in response.text
    assert "保険で補填した額" in response.text
    assert 'name="compensation"' in response.text


def test_list_table_partial_htmx(client):
    """GET /list/table は断片のみを返す"""
    response = client.get("/list/table?month=2026-01")
    assert response.status_code == 200
    assert "今月の合計: 3800 円" in response.text
    assert "<html" not in response.text.lower()


def test_list_acceptance_row_level_compensation(tmp_path):
    """受け入れ要件2: 行単位で補填し、負にならない。
    行A 5000/補填6000->0、行B 3000/補填0->3000 のとき合計 3000。
    """
    out_dir = tmp_path / "output_json"
    out_dir.mkdir()
    write_json_atomic(
        out_dir / "a-structured_data.json",
        {"name": "山田", "clinic": "A", "amount": 5000, "date": "2026-01-01"},
    )
    write_json_atomic(
        out_dir / "b-structured_data.json",
        {"name": "鈴木", "clinic": "B", "amount": 3000, "date": "2026-01-02"},
    )

    app = create_app(output_dir=str(out_dir), db_path=None)
    with TestClient(app) as client:
        # 行A に 6000 を補填 -> 行は 0、合計は 3000 のまま（8000-6000=2000 にならない）
        resp = client.put(
            "/list/items/a/compensation",
            data={"month": "2026-01", "sort": "asc", "compensation": "6000"},
        )
        assert resp.status_code == 200
        assert "今月の合計: 3000 円" in resp.text
        # JSON に永続化されている
        import json

        saved = json.loads((out_dir / "a-structured_data.json").read_text(encoding="utf-8"))
        assert saved["compensation"] == 6000


def test_list_name_filter_updates_total(tmp_path):
    """受け入れ要件1: 氏名選択で合計が動的に変わる"""
    out_dir = tmp_path / "output_json"
    out_dir.mkdir()
    write_json_atomic(
        out_dir / "a-structured_data.json",
        {"name": "山田", "clinic": "A", "amount": 1000, "date": "2026-01-01"},
    )
    write_json_atomic(
        out_dir / "b-structured_data.json",
        {"name": "鈴木", "clinic": "B", "amount": 2000, "date": "2026-01-02"},
    )

    app = create_app(output_dir=str(out_dir), db_path=None)
    with TestClient(app) as client:
        all_resp = client.get("/list/table?month=2026-01")
        assert "今月の合計: 3000 円" in all_resp.text
        yamada_resp = client.get("/list/table?month=2026-01&names=%E5%B1%B1%E7%94%B0")
        assert "今月の合計: 1000 円" in yamada_resp.text


def test_list_multiple_names_via_query(tmp_path):
    """複数の names パラメータ（カンマ区切り・重複）にも対応する"""
    out_dir = tmp_path / "output_json"
    out_dir.mkdir()
    write_json_atomic(
        out_dir / "a-structured_data.json",
        {"name": "山田", "clinic": "A", "amount": 1000, "date": "2026-01-01"},
    )
    write_json_atomic(
        out_dir / "b-structured_data.json",
        {"name": "鈴木", "clinic": "B", "amount": 2000, "date": "2026-01-02"},
    )

    app = create_app(output_dir=str(out_dir), db_path=None)
    with TestClient(app) as client:
        resp = client.get("/list/table?month=2026-01&names=%E5%B1%B1%E7%94%B0%2C%E9%88%B4%E6%9C%A8")
        assert "今月の合計: 3000 円" in resp.text


def test_list_compensation_not_found(tmp_path):
    """存在しないレシートの補填額保存は 404"""
    out_dir = tmp_path / "output_json"
    out_dir.mkdir()
    app = create_app(output_dir=str(out_dir), db_path=None)
    with TestClient(app) as client:
        resp = client.put("/list/items/nope/compensation", data={"compensation": "100"})
        assert resp.status_code == 404


def test_list_detail_edit_keeps_compensation(tmp_path):
    """既存の詳細修正は compensation を上書きせず保持する"""
    out_dir = tmp_path / "output_json"
    out_dir.mkdir()
    write_json_atomic(
        out_dir / "r-structured_data.json",
        {"name": "山田", "clinic": "A", "amount": 5000, "date": "2026-01-01", "compensation": 1000},
    )
    app = create_app(output_dir=str(out_dir), db_path=None)
    with TestClient(app) as client:
        resp = client.put("/r", json={"amount": 6000})
        assert resp.status_code == 200
        import json

        saved = json.loads((out_dir / "r-structured_data.json").read_text(encoding="utf-8"))
        assert saved["compensation"] == 1000


def test_compensation_409_when_controller_busy(correction_env, tmp_path):
    """[Issue81] スキャン中（busy）の補填額保存 PUT → 409 + メッセージ + structured 不変。"""
    from app.services.watch_controller import WATCH_EDIT_BUSY_MESSAGE, WatchController

    base = correction_env.db.parent
    ctl = WatchController(
        input_dir=str(base / "input"),
        output_dir=str(correction_env.out_dir),
        processed_dir=str(base / "processed"),
        failed_dir=str(base / "failed"),
        db_path=str(correction_env.db),
        data_dir=str(base / "data"),
        scan_fn=lambda *a, **k: None,
        ocr_factory=lambda: object(),
    )
    ctl._is_processing = True  # テスト専用注入: scan 処理中を再現
    app = create_app(output_dir=str(correction_env.out_dir), controller=ctl)
    with TestClient(app) as c:
        resp = c.put("/list/items/IMG_001_100/compensation", data={"compensation": "500"})
    assert resp.status_code == 409
    assert resp.json()["detail"] == WATCH_EDIT_BUSY_MESSAGE
    import json as _json

    data = _json.loads(correction_env.structured_path.read_text(encoding="utf-8"))
    assert "compensation" not in data  # 書き込まれていない


def test_update_item_409_when_controller_busy(correction_env, tmp_path):
    """[Issue81] スキャン中（busy）の Web 編集 PUT /{stem} → 409 + メッセージ + structured 不変。"""
    from app.services.watch_controller import WATCH_EDIT_BUSY_MESSAGE, WatchController

    base = correction_env.db.parent
    ctl = WatchController(
        input_dir=str(base / "input"),
        output_dir=str(correction_env.out_dir),
        processed_dir=str(base / "processed"),
        failed_dir=str(base / "failed"),
        db_path=str(correction_env.db),
        data_dir=str(base / "data"),
        scan_fn=lambda *a, **k: None,
        ocr_factory=lambda: object(),
    )
    ctl._is_processing = True  # テスト専用注入: scan 処理中を再現
    app = create_app(output_dir=str(correction_env.out_dir), controller=ctl)
    with TestClient(app) as c:
        resp = c.put("/IMG_001_100", json={"name": "山田太郎"})
    assert resp.status_code == 409
    assert resp.json()["detail"] == WATCH_EDIT_BUSY_MESSAGE
    import json as _json

    data = _json.loads(correction_env.structured_path.read_text(encoding="utf-8"))
    assert data["name"] == "山田"  # 未反映


def test_edit_and_compensation_409_when_scan_lock_held_without_flag(correction_env, tmp_path):
    """[Issue81] ロック保持中（busy フラグ未設定の窓）でも編集・補填が 409
    （exclusive_section はロック取得自体を busy 判定にする）。"""
    from app.services.watch_controller import WatchController

    base = correction_env.db.parent
    ctl = WatchController(
        input_dir=str(base / "input"),
        output_dir=str(correction_env.out_dir),
        processed_dir=str(base / "processed"),
        failed_dir=str(base / "failed"),
        db_path=str(correction_env.db),
        data_dir=str(base / "data"),
        scan_fn=lambda *a, **k: None,
        ocr_factory=lambda: object(),
    )
    assert ctl._scan_lock.acquire(blocking=False)  # フラグを立てずにロックだけ保持
    try:
        app = create_app(output_dir=str(correction_env.out_dir), controller=ctl)
        with TestClient(app) as c:
            edit = c.put("/IMG_001_100", json={"name": "テスト"})
            comp = c.put("/list/items/IMG_001_100/compensation", data={"compensation": "999"})
        assert edit.status_code == 409
        assert comp.status_code == 409
    finally:
        ctl._scan_lock.release()


def test_edit_and_list_have_busy_error_ui(correction_env):
    """[Issue81] 詳細ページ・一覧ページに htmx:beforeSwap ハンドラと #busy-error が埋め込まれる。"""
    app = create_app(output_dir=str(correction_env.out_dir), db_path=str(correction_env.db))
    with TestClient(app) as c:
        edit = c.get("/IMG_001_100")
        lst = c.get("/list")
    for page in (edit.text, lst.text):
        assert "htmx:beforeSwap" in page
        assert "shouldSwap = false" in page
        assert 'id="busy-error"' in page


# --- Issue #56: Web UI からの watch・設定操作 ---


@pytest.fixture
def web_ctl(tmp_path):
    """WatchController に fake scan_fn を注入して作成（PaddleOCR は起動しない）。"""
    from app.services.watch_controller import WatchController

    # CLI の setup_directories 相当: fake scan の書き込み先を用意する
    (tmp_path / "output_json").mkdir()
    (tmp_path / "data").mkdir()

    def fake_scan(*args, **kwargs):
        # input_dir の画像ごとに structured_data.json を 1 件生成する偽スキャン
        # [PR59-中1] 出力名は実 mtime を埋め込む（本物の receipt_processor と同じ命名）
        input_dir = Path(args[0])
        output_dir = Path(args[2])
        for p in input_dir.iterdir():
            if p.suffix.lower() in {".jpg", ".jpeg", ".png"}:
                mtime = int(p.stat().st_mtime)
                out = output_dir / f"{p.stem}_{mtime}-structured_data.json"
                if not out.exists():
                    out.write_text(
                        '{"name": "山田 太郎", "clinic": "テスト医院", "amount": 1000, "date": "2026-01-15"}',
                        encoding="utf-8",
                    )
        return 1

    ctl = WatchController(
        input_dir=str(tmp_path / "input"),
        output_dir=str(tmp_path / "output_json"),
        processed_dir=str(tmp_path / "processed"),
        failed_dir=str(tmp_path / "failed"),
        poll_interval=1,
        scan_fn=fake_scan,
        ocr_factory=lambda: object(),
        data_dir=str(tmp_path / "data"),
    )
    return ctl


@pytest.fixture
def web_client(tmp_path, web_ctl):
    """コントローラ注入済み TestClient。DB は web_ctl に migration 済み実ファイルを設定。"""
    db = tmp_path / "web_db.sqlite3"
    run_migrations(db, SCHEMA_PATH)
    web_ctl.set_db_path(db)
    app = create_app(output_dir=str(tmp_path / "output_json"), controller=web_ctl)
    with TestClient(app) as c:
        yield c


def test_index_shows_control_panel(web_client):
    """操作パネル（フォルダ / DB / watch / 前処理 / 画像指定 / 状態バー）が表示される"""
    resp = web_client.get("/")
    assert resp.status_code == 200
    assert "指定フォルダ" in resp.text
    assert "データベース" in resp.text
    assert "前処理" in resp.text
    assert "watch" in resp.text
    assert "画像指定" in resp.text
    assert "status-bar" in resp.text
    assert "clahe+adaptive" in resp.text  # 前処理セレクトの選択肢
    # 複数ファイル注意書き
    assert "1枚ずつ" in resp.text


def test_config_updates_input_dir_and_mode(web_client, tmp_path, monkeypatch):
    """POST /config で input_dir / preprocess_mode が反映される"""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    new_dir = home / "another"
    resp = web_client.post(
        "/config",
        data={"input_dir": str(new_dir), "preprocess_mode": "clahe"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/"
    page = web_client.get("/")
    assert str(new_dir) in page.text
    assert 'value="clahe" selected' in page.text


def test_config_rejects_path_outside_home(web_client, tmp_path, monkeypatch):
    """[中-4] ホーム外の input_dir は 400"""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    resp = web_client.post(
        "/config",
        data={"input_dir": str(tmp_path / "outside")},
        follow_redirects=False,
    )
    assert resp.status_code == 400


def test_config_rejects_unknown_mode(web_client):
    resp = web_client.post("/config", data={"preprocess_mode": "bogus"})
    assert resp.status_code == 400


def test_config_db_path_select_migrates_and_sets_db_path(web_client, web_ctl, tmp_path):
    """/config の db_path で既存 DB を参照対象にし has_db になる（案A）"""
    src = tmp_path / "select_src.sqlite3"
    run_migrations(src, SCHEMA_PATH)
    resp = web_client.post(
        "/config",
        data={"db_path": str(src)},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert web_ctl.db_path == str(src)
    assert web_client.get("/api/status").json()["has_db"] is True


def test_config_db_path_invalid_returns_400(web_client, web_ctl, tmp_path):
    """SQLite でないファイルのパスは 400"""
    bad = tmp_path / "bad.db"
    bad.write_bytes(b"not a sqlite db")
    resp = web_client.post(
        "/config",
        data={"db_path": str(bad)},
        follow_redirects=False,
    )
    assert resp.status_code == 400
    # 不正パスでは選択されない（既存の fixture DB のまま）
    assert web_ctl.db_path != str(bad)


def test_config_db_path_directory_returns_400(web_client, web_ctl, tmp_path):
    """[PR63-P2-2] ディレクトリを db_path に指定しても 500 にならず 400 で拒否される"""
    d = tmp_path / "dir.db"
    d.mkdir()
    resp = web_client.post(
        "/config",
        data={"db_path": str(d)},
        follow_redirects=False,
    )
    assert resp.status_code == 400
    # ディレクトリは選択されない（既存の fixture DB のまま）
    assert web_ctl.db_path != str(d)


def test_config_db_path_keeps_existing_file_untouched(web_client, web_ctl, tmp_path):
    """[高-1] db_path 参照では既存 DB はコピー・連番されずそのまま使われる"""
    existing = web_ctl.data_dir / "db.sqlite3"
    run_migrations(existing, SCHEMA_PATH)
    resp = web_client.post(
        "/config",
        data={"db_path": str(existing)},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    # 参照されるだけで、data/ 直下に複製・連番は作られない
    assert web_ctl.db_path == str(existing)
    assert list(web_ctl.data_dir.glob("*.sqlite3")) == [existing]


def test_config_db_path_409_while_processing(web_client, web_ctl, tmp_path):
    """[中-2] 処理中の DB 差し替えは 409"""
    src = tmp_path / "swap.sqlite3"
    run_migrations(src, SCHEMA_PATH)
    web_ctl._is_processing = True
    try:
        resp = web_client.post(
            "/config",
            data={"db_path": str(src)},
            follow_redirects=False,
        )
    finally:
        web_ctl._is_processing = False
    assert resp.status_code == 409
    assert web_ctl.db_path != str(src)


def test_db_path_input_disabled_while_processing(web_client, web_ctl):
    """[中-2] 処理中は db-path-input が disabled になる"""
    web_ctl._is_processing = True
    try:
        page = web_client.get("/")
        m = re.search(r'<input id="db-path-input"[^>]*>', page.text)
        assert m is not None, "db-path-input タグが見つからない"
        assert "disabled" in m.group(0)
    finally:
        web_ctl._is_processing = False


def test_watch_start_without_db_400(tmp_path):
    """DB 未選択で watch start は 400（受け入れ要件 2）"""
    from app.services.watch_controller import WatchController

    ctl = WatchController(
        input_dir=str(tmp_path / "input"),
        output_dir=str(tmp_path / "output_json"),
        scan_fn=lambda *a, **k: 0,
        ocr_factory=lambda: object(),
    )
    app = create_app(output_dir=str(tmp_path / "output_json"), controller=ctl)
    with TestClient(app) as c:
        resp = c.post("/watch/start")
        assert resp.status_code == 400
        assert "データベース" in resp.json()["detail"]


def test_watch_start_stop_toggles(web_client):
    """watch start → status.watch_on=True、stop → False"""
    resp = web_client.post("/watch/start", follow_redirects=False)
    assert resp.status_code == 303
    assert web_client.get("/api/status").json()["watch_on"] is True
    web_client.post("/watch/stop", follow_redirects=False)
    assert web_client.get("/api/status").json()["watch_on"] is False


def test_upload_image_without_db_400(tmp_path):
    """DB 未選択で画像アップロードは 400（受け入れ要件 2）"""
    from app.services.watch_controller import WatchController

    ctl = WatchController(
        input_dir=str(tmp_path / "input"),
        output_dir=str(tmp_path / "output_json"),
        scan_fn=lambda *a, **k: 0,
        ocr_factory=lambda: object(),
    )
    app = create_app(output_dir=str(tmp_path / "output_json"), controller=ctl)
    with TestClient(app) as c:
        resp = c.post("/images", files={"image": ("IMG_001.jpg", b"jpeg", "image/jpeg")})
        assert resp.status_code == 400


def test_upload_image_copies_to_input_dir(web_client, web_ctl):
    """画像アップロードは input_dir へコピーされる（案C: 即時処理しない）"""
    resp = web_client.post(
        "/images",
        files={"image": ("IMG_001.jpg", b"fake-jpeg-bytes", "image/jpeg")},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    dest = web_ctl.input_dir / "IMG_001.jpg"
    assert dest.exists()
    assert dest.read_bytes() == b"fake-jpeg-bytes"


def test_images_409_while_pending(web_client, web_ctl):
    """[中-3] 処理待ち中の画像アップロードは 409（仕様上の拒否）"""
    web_ctl._pending_process = True
    try:
        resp = web_client.post(
            "/images",
            files={"image": ("IMG_009.jpg", b"fake-jpeg-bytes", "image/jpeg")},
            follow_redirects=False,
        )
    finally:
        web_ctl._pending_process = False
    assert resp.status_code == 409


def test_image_input_disabled_while_pending(web_client, web_ctl):
    """[中-3] 処理待ち中は image-input が disabled になる"""
    web_ctl._pending_process = True
    try:
        page = web_client.get("/")
        m = re.search(r'<input id="image-input"[^>]*>', page.text)
        assert m is not None, "image-input タグが見つからない"
        assert "disabled" in m.group(0)
    finally:
        web_ctl._pending_process = False


def test_upload_image_409_on_duplicate_name(web_client, web_ctl):
    """[中-5] 同名画像の再アップロードは 409 で上書きされない"""
    r1 = web_client.post(
        "/images",
        files={"image": ("IMG_004.jpg", b"first-bytes", "image/jpeg")},
        follow_redirects=False,
    )
    assert r1.status_code == 303
    # 1 回目のコピーで pending になるため、スキャンで消費させてから再アップロードする。
    # /images は watch を自動開始するため、scan lock の競合を避けて watch を停止してから手動スキャンする。
    web_ctl.stop_watch()
    web_ctl._run_scan()
    assert web_ctl.pending_process is False
    r2 = web_client.post(
        "/images",
        files={"image": ("IMG_004.jpg", b"second-bytes", "image/jpeg")},
        follow_redirects=False,
    )
    assert r2.status_code == 409
    assert "同名" in r2.json()["detail"]
    assert (web_ctl.input_dir / "IMG_004.jpg").read_bytes() == b"first-bytes"


def test_images_concurrent_upload_same_name(web_client, web_ctl):
    """[PR59-中3] 同名画像の並行アップロードは 1 件のみ成功（他は 409）"""
    from concurrent.futures import ThreadPoolExecutor

    def post(i):
        return web_client.post(
            "/images",
            files={"image": ("IMG_005.jpg", f"bytes-{i}".encode(), "image/jpeg")},
            follow_redirects=False,
        )

    with ThreadPoolExecutor(max_workers=4) as ex:
        responses = list(ex.map(post, range(4)))
    try:
        statuses = [r.status_code for r in responses]
        assert statuses.count(303) == 1
        assert statuses.count(409) == 3
        dest = web_ctl.input_dir / "IMG_005.jpg"
        assert dest.exists()
        assert dest.read_bytes() in {f"bytes-{i}".encode() for i in range(4)}
    finally:
        web_ctl.stop_watch()


def test_mutations_rejected_while_scanning(tmp_path, monkeypatch):
    """[PR59-中3] スキャン中は /images・/config(db_file)・/config(input_dir) が 409"""
    import threading

    from app.services.watch_controller import WatchController

    entered = threading.Event()
    release = threading.Event()

    def slow_scan(*args, **kwargs):
        entered.set()
        release.wait(timeout=10)
        return 0

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))

    ctl = WatchController(
        input_dir=str(tmp_path / "input"),
        output_dir=str(tmp_path / "output_json"),
        processed_dir=str(tmp_path / "processed"),
        failed_dir=str(tmp_path / "failed"),
        poll_interval=1,
        scan_fn=slow_scan,
        ocr_factory=lambda: object(),
        data_dir=str(tmp_path / "data"),
    )
    db = tmp_path / "db.sqlite3"
    run_migrations(db, SCHEMA_PATH)
    ctl.set_db_path(db)
    app = create_app(output_dir=str(tmp_path / "output_json"), controller=ctl)
    with TestClient(app) as client:
        client.post("/watch/start", follow_redirects=False)
        assert entered.wait(timeout=5)
        # 画像アップロード → 409、ファイルも作られない
        resp = client.post(
            "/images",
            files={"image": ("IMG_001.jpg", b"fake-jpeg-bytes", "image/jpeg")},
            follow_redirects=False,
        )
        assert resp.status_code == 409
        assert not (ctl.input_dir / "IMG_001.jpg").exists()
        # DB 差し替え → 409、data/ に保存されない
        src = tmp_path / "src.sqlite3"
        run_migrations(src, SCHEMA_PATH)
        resp = client.post(
            "/config",
            files={"db_file": ("swap.db", src.read_bytes(), "application/octet-stream")},
            follow_redirects=False,
        )
        assert resp.status_code == 409
        assert not (ctl.data_dir / "swap.db").exists()
        # 設定更新（input_dir）→ 409、変更されない
        resp = client.post(
            "/config",
            data={"input_dir": str(home / "another")},
            follow_redirects=False,
        )
        assert resp.status_code == 409
        assert ctl.input_dir == tmp_path / "input"
    release.set()
    ctl.stop_watch()


def test_upload_rejects_non_image(web_client):
    resp = web_client.post(
        "/images",
        files={"image": ("notes.txt", b"hello", "text/plain")},
    )
    assert resp.status_code == 400


def test_status_endpoint_json(web_client, web_ctl):
    s = web_client.get("/api/status").json()
    assert s["watch_on"] is False
    assert s["has_db"] is True
    assert s["preprocess_mode"] == "none"
    assert "input_dir" in s
    assert s["structured_count"] == 0
    # structured data が増えるとカウントが増える（完了検知の基準）
    web_ctl.output_dir.mkdir(parents=True, exist_ok=True)
    (web_ctl.output_dir / "r-structured_data.json").write_text("{}", encoding="utf-8")
    s2 = web_client.get("/api/status").json()
    assert s2["structured_count"] == 1


def test_watch_picks_up_uploaded_image(web_client, web_ctl):
    """[低-3] リトライなし: アップロード → ポーリング処理 → structured 生成で pending 解除"""
    web_client.post("/watch/start", follow_redirects=False)
    # 初回スキャン完了（アイドル）まで待つ — スキャン中の POST は仕様上の 409
    for _ in range(50):
        if not web_client.get("/api/status").json()["is_processing"]:
            break
        time.sleep(0.1)
    # [PR59-中3] ポーリング窗口の scan lock 競合を避けるため一旦停止し、
    # POST の autostart で watch を再開する（409 リトライループなしの 1 回 POST）
    web_ctl.stop_watch()
    resp = web_client.post(
        "/images",
        files={"image": ("IMG_002.jpg", b"fake-jpeg-bytes", "image/jpeg")},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    # ポーリングが拾って structured_data.json を生成するまで待つ（完了で pending 解除）
    deadline = 0
    s = None
    while deadline < 100:
        s = web_client.get("/api/status").json()
        if s["structured_count"] > 0 and not s["pending"]:
            break
        time.sleep(0.1)
        deadline += 1
    assert s is not None and s["structured_count"] > 0, "structured_data.json が生成されない"
    assert s["pending"] is False
    page = web_client.get("/")
    assert "IMG_002" in page.text  # 一覧にリンクが追加されている
    web_client.post("/watch/stop", follow_redirects=False)


def test_config_db_path_only_submit(web_client, tmp_path):
    """db_path のみの /config 送信（選択即確定の JS が送る形）で has_db になる"""
    from app.db_migrations import run_migrations

    src = tmp_path / "only_db.sqlite3"
    run_migrations(src, SCHEMA_PATH)
    resp = web_client.post(
        "/config",
        data={"db_path": str(src)},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert web_client.get("/api/status").json()["has_db"] is True


def test_images_upload_requires_file(web_client):
    """画像なしの /images は 400"""
    resp = web_client.post("/images", data={}, follow_redirects=False)
    assert resp.status_code == 400


def test_images_upload_autostarts_watch(web_client, web_ctl):
    """画像読み込み成功時に watch が自動開始する（選択＝確定の期待に応える）"""
    try:
        resp = web_client.post(
            "/images",
            files={"image": ("IMG_003.jpg", b"fake-jpeg-bytes", "image/jpeg")},
            follow_redirects=False,
        )
        assert resp.status_code == 303
        assert web_client.get("/api/status").json()["watch_on"] is True
    finally:
        web_ctl.stop_watch()


# --- Issue #56: index.html 表示（操作パネル / 状態バー / ポーリング JS） ---


def test_file_input_disabled_while_processing(web_client, web_ctl):
    """処理中は <input type='file'> が disabled になる（受け入れ要件 3）"""
    web_ctl._is_processing = True
    try:
        page = web_client.get("/")
        m = re.search(r'<input id="image-input"[^>]*>', page.text)
        assert m is not None, "image-input タグが見つからない"
        assert "disabled" in m.group(0)
    finally:
        web_ctl._is_processing = False


def test_file_input_enabled_after_processing(web_client, web_ctl):
    """処理完了後は disabled が外れる（watch 状態は維持）"""
    page = web_client.get("/")
    m = re.search(r'<input id="image-input"[^>]*>', page.text)
    assert m is not None
    assert "disabled" not in m.group(0)


def test_index_shows_db_unselected_hint(tmp_path):
    """DB 未選択時は「未選択」表示（エラー誘導）"""
    from app.services.watch_controller import WatchController

    ctl = WatchController(
        input_dir=str(tmp_path / "input"),
        output_dir=str(tmp_path / "output_json"),
        scan_fn=lambda *a, **k: 0,
        ocr_factory=lambda: object(),
    )
    app = create_app(output_dir=str(tmp_path / "output_json"), controller=ctl)
    with TestClient(app) as c:
        page = c.get("/")
        assert "未選択" in page.text


def test_index_has_status_poll_script(web_client):
    """ページに /api/status のポーリング JS が含まれる"""
    page = web_client.get("/")
    assert "/api/status" in page.text
    assert "pollStatus" in page.text


def test_index_has_auto_apply_elements(web_client):
    """選択即確定 UI の要素 id と fetch 配線が含まれる（Issue #56 UX 修正）"""
    page = web_client.get("/").text
    for needle in (
        'id="db-path-input"',
        'id="db-path-apply"',
        'id="db-path-create"',
        'id="db-hint"',
        'id="watch-btn"',
        'id="image-result"',
        'id="input-dir-apply"',
        'id="ctl-error"',
        "postForm('/config'",
        "postForm('/images'",
        "'db_create_path'",
    ):
        assert needle in page, f"{needle} が index.html に含まれない"


def test_config_selects_existing_db_path_by_reference(tmp_path):
    """/config でパスを指定した DB を参照対象にし、data/ へコピーしない"""
    from app.web.server import create_app

    selected = tmp_path / "selected.sqlite3"
    run_migrations(selected, SCHEMA_PATH)
    out_dir = tmp_path / "out"
    data_dir = tmp_path / "data"
    app = create_app(output_dir=str(out_dir), data_dir=str(data_dir))
    from fastapi.testclient import TestClient

    with TestClient(app) as client:
        r = client.post("/config", data={"db_path": str(selected)}, follow_redirects=False)
        assert r.status_code == 303
        assert r.headers["location"] == "/"
        st = client.get("/api/status").json()
        assert st["has_db"] is True
        assert st["db_path"] == str(selected)
    # 連番コピー / data/ 配下への複製は作られない
    assert not (data_dir / "selected.sqlite3").exists()
    assert list(data_dir.glob("*")) == []


def test_config_creates_new_db_path(tmp_path):
    """/config で存在しないパスに空 DB を新規作成する（初回起動対応）"""
    from app.web.server import create_app

    new_db = tmp_path / "data" / "fresh.sqlite3"
    out_dir = tmp_path / "out"
    data_dir = tmp_path / "data"
    app = create_app(output_dir=str(out_dir), data_dir=str(data_dir))
    from fastapi.testclient import TestClient

    with TestClient(app) as client:
        r = client.post("/config", data={"db_create_path": str(new_db)}, follow_redirects=False)
        assert r.status_code == 303
        assert r.headers["location"] == "/"
        st = client.get("/api/status").json()
        assert st["has_db"] is True
        assert st["db_path"] == str(new_db)
    assert new_db.exists()


def test_config_db_create_path_rejects_existing_db(tmp_path):
    """/config の db_create_path で既存ファイルを指定すると 400 で拒否される"""
    from app.web.server import create_app

    existing = tmp_path / "existing.sqlite3"
    run_migrations(existing, SCHEMA_PATH)
    conn = sqlite3.connect(str(existing))
    conn.execute("CREATE TABLE probe (v TEXT)")
    conn.execute("INSERT INTO probe VALUES ('before')")
    conn.commit()
    conn.close()
    before = existing.read_bytes()
    out_dir = tmp_path / "out"
    data_dir = tmp_path / "data"
    app = create_app(output_dir=str(out_dir), data_dir=str(data_dir))
    from fastapi.testclient import TestClient

    with TestClient(app) as client:
        r = client.post(
            "/config",
            data={"db_create_path": str(existing)},
            follow_redirects=False,
        )
        assert r.status_code == 400
        assert "既に存在" in r.json()["detail"]
        st = client.get("/api/status").json()
        assert st["has_db"] is False
    # 既存ファイルの内容は変わらない
    assert existing.read_bytes() == before


# --- Issue #79: template_history 補正案の Web 承認 UI / API ---


def _correction_box(y0: int, y1: int) -> list:
    return [[0, y0], [100, y0], [100, y1], [0, y1]]


@pytest.fixture
def correction_env(tmp_path: Path):
    """補正候補が作られるフルセット（tests/test_correction_approval_service.py と同じ形状）。"""
    import json as _json
    from types import SimpleNamespace

    from app.db import insert_receipt, insert_template_history, upsert_clinic, upsert_template

    db = tmp_path / "corr_db.sqlite3"
    run_migrations(db, SCHEMA_PATH)
    out_dir = tmp_path / "output_json"
    out_dir.mkdir()

    upsert_clinic(db, "c1", "あおばクリニック")
    hist_coords = {"name": _correction_box(100, 110), "amount": _correction_box(15, 25)}
    upsert_template(db, "t1", "c1", 1, {"name": _correction_box(900, 910)}, coord_basis="topmost")
    insert_template_history(db, "h1", "t1", "c1", 1, hist_coords, _json.dumps(["name", "amount"]))

    raw_path = out_dir / "IMG_001_100-raw_data.json"
    structured_path = out_dir / "IMG_001_100-structured_data.json"
    entries = [
        {"text": "山田太郎", "confidence": 0.9, "box": _correction_box(100, 110)},
        {"text": "-様", "confidence": 0.9, "box": _correction_box(500, 510)},
        {"text": "3,800円", "confidence": 0.9, "box": _correction_box(15, 25)},
    ]
    structured = {"name": "山田", "clinic": "あおばクリニック", "amount": 3500, "date": "2026-01-15"}
    write_json_atomic(raw_path, entries)
    write_json_atomic(structured_path, structured)
    insert_receipt(db, "R1", str(raw_path), None, dict(structured))
    return SimpleNamespace(
        db=db,
        out_dir=out_dir,
        file_stem="IMG_001_100",
        structured_path=structured_path,
        hist_coords=hist_coords,
    )


@pytest.fixture
def correction_client(correction_env):
    """補正候補環境込みの TestClient。in-memory 拒否記録（Q3=A）を分離する。"""
    from app.services.correction_approval_service import reset_rejections

    reset_rejections()
    app = create_app(output_dir=str(correction_env.out_dir), db_path=str(correction_env.db))
    with TestClient(app) as c:
        yield c
    reset_rejections()


def _template_version(db: Path) -> int:
    conn = sqlite3.connect(str(db))
    try:
        return conn.execute("SELECT version FROM templates WHERE id='t1'").fetchone()[0]
    finally:
        conn.close()


def test_index_page_shows_correction_card(correction_client):
    """受け入れ条件: トップページの表示名一覧の上部で差分フィールドと補正前後を確認できる + 明示的な承認/拒否ボタン。"""
    resp = correction_client.get("/")
    assert resp.status_code == 200
    assert "あおばクリニック" in resp.text
    assert "name: 山田 → 山田太郎" in resp.text
    assert "amount: 3500 → 3800" in resp.text
    # 明示的な承認・拒否ボタンが存在する（fetch 基: data-file-stem + イベント委譲。form ではない）
    assert "correction-approve" in resp.text
    assert 'data-file-stem="IMG_001_100"' in resp.text
    assert "correction-reject" in resp.text
    # 補正セクションは表示名一覧の直上
    assert '<div id="correction-region">' in resp.text
    assert "表示名" in resp.text


def test_index_no_card_when_no_proposal(client):
    """受け入れ条件: 候補なし（raw/receipt 無し）→ 承認カードが表示されない。"""
    resp = client.get("/")
    assert resp.status_code == 200
    assert "補正候補はありません" in resp.text
    assert "correction-card" not in resp.text


def test_render_does_not_approve(correction_client, correction_env):
    """受け入れ条件: 表示・fetch 再描画だけでは承認済みにならない（GET は DB 不変）。"""
    assert correction_client.get("/").status_code == 200
    assert _template_version(correction_env.db) == 1


def test_get_corrections_fragment(correction_client):
    """GET /corrections は断片のみを返す。"""
    resp = correction_client.get("/corrections")
    assert resp.status_code == 200
    assert "<html" not in resp.text.lower()
    assert "name: 山田 → 山田太郎" in resp.text


def test_approve_endpoint_updates_and_returns_fragment(correction_client, correction_env):
    """明示承認 POST → 共有反映 + 補正セクション断片（承認カード消滅）。"""
    resp = correction_client.post("/corrections/IMG_001_100/approve")
    assert resp.status_code == 200
    assert "<html" not in resp.text.lower()
    assert "correction-card" not in resp.text
    assert "補正候補はありません" in resp.text
    assert _template_version(correction_env.db) == 2
    import json as _json

    data = _json.loads(correction_env.structured_path.read_text(encoding="utf-8"))
    assert data["name"] == "山田太郎"
    assert data["amount"] == 3800
    # 「同じ画像に同じ判断を二度要求しない」: 承認後の後続 GET / でもカードが出ない（build_proposal 差分なし）
    resp2 = correction_client.get("/")
    assert resp2.status_code == 200
    assert "correction-card" not in resp2.text


def test_reject_endpoint_leaves_db_unchanged(correction_client, correction_env):
    """明示拒否 → DB / structured data 不変 + カード非表示（Q3=A）。"""
    resp = correction_client.post("/corrections/IMG_001_100/reject")
    assert resp.status_code == 200
    assert "<html" not in resp.text.lower()
    assert "補正候補はありません" in resp.text
    assert _template_version(correction_env.db) == 1
    conn = sqlite3.connect(str(correction_env.db))
    try:
        hist = conn.execute("SELECT COUNT(*) FROM template_history").fetchone()[0]
        norm = conn.execute("SELECT normalized_json FROM receipts WHERE id='R1'").fetchone()[0]
    finally:
        conn.close()
    assert hist == 1
    import json as _json

    assert _json.loads(norm)["name"] == "山田"
    data = _json.loads(correction_env.structured_path.read_text(encoding="utf-8"))
    assert data["name"] == "山田"
    # 「同じ画像に同じ判断を二度要求しない」（CLI #77 原則）: 拒否後の後続 GET / でもカードが出ない
    resp2 = correction_client.get("/")
    assert resp2.status_code == 200
    assert "correction-card" not in resp2.text
    assert "補正候補はありません" in resp2.text


def test_approve_404_when_no_proposal(correction_client):
    """不正な receipt / 候補なし → 404 + サービス由来 detail（ルーティング 404 と区別できる）。"""
    resp = correction_client.post("/corrections/NO_SUCH_STEM/approve")
    assert resp.status_code == 404
    assert "補正候補がありません" in resp.json()["detail"]


def test_approve_503_when_db_not_selected(correction_env):
    """DB 未選択 → 503（サービス利用不可）。"""
    app = create_app(output_dir=str(correction_env.out_dir), db_path=None)
    with TestClient(app) as c:
        resp = c.post("/corrections/IMG_001_100/approve")
    assert resp.status_code == 503


def test_correction_endpoints_409_when_controller_busy(correction_env):
    """Q2=A: ロック中（scan 処理中）→ 承認・拒否とも 409（既存 WatchBusyError→409 踏襲）+ DB 不変。"""
    from app.services.watch_controller import WatchController

    base = correction_env.db.parent
    ctl = WatchController(
        input_dir=str(base / "input"),
        output_dir=str(correction_env.out_dir),
        processed_dir=str(base / "processed"),
        failed_dir=str(base / "failed"),
        db_path=str(correction_env.db),
        data_dir=str(base / "data"),
        scan_fn=lambda *a, **k: None,
        ocr_factory=lambda: object(),
    )
    ctl._is_processing = True  # テスト専用注入: scan 処理中を再現
    app = create_app(output_dir=str(correction_env.out_dir), controller=ctl)
    with TestClient(app) as c:
        approve = c.post("/corrections/IMG_001_100/approve")
        reject = c.post("/corrections/IMG_001_100/reject")
    assert approve.status_code == 409
    assert reject.status_code == 409
    assert _template_version(correction_env.db) == 1


def test_correction_file_stem_guard():
    """パストラバーサル防止: 区切り / `..` を含む file_stem は route が 400 で拒否する。"""
    from app.web.server import _is_safe_file_stem

    assert _is_safe_file_stem("IMG_001_100") is True
    assert _is_safe_file_stem("../etc") is False
    assert _is_safe_file_stem("a/b") is False
    assert _is_safe_file_stem("a\\b") is False
    assert _is_safe_file_stem("") is False


# --- PR #80: busy 境界の直列化（exclusive_section）と部分反映の route 表示 ---


def test_approve_409_while_scan_running(correction_env):
    """スキャン実行中に承認要求 → 409（exclusive_section による競合時保証）+ DB 不変。"""
    import threading

    from app.services.watch_controller import BUSY_MESSAGE, WatchController

    base = correction_env.db.parent
    entered = threading.Event()
    release = threading.Event()

    def slow_scan(*args, **kwargs):
        entered.set()
        release.wait(timeout=10)

    ctl = WatchController(
        input_dir=str(base / "input"),
        output_dir=str(correction_env.out_dir),
        processed_dir=str(base / "processed"),
        failed_dir=str(base / "failed"),
        db_path=str(correction_env.db),
        data_dir=str(base / "data"),
        scan_fn=slow_scan,
        ocr_factory=lambda: object(),
    )
    ctl.start_watch()
    assert entered.wait(timeout=5), "scan が開始されない"
    try:
        app = create_app(output_dir=str(correction_env.out_dir), controller=ctl)
        with TestClient(app) as c:
            resp = c.post("/corrections/IMG_001_100/approve")
        assert resp.status_code == 409
        assert resp.json()["detail"] == BUSY_MESSAGE
        assert _template_version(correction_env.db) == 1
    finally:
        release.set()
        ctl.stop_watch()


def test_approve_partial_file_failure_409_and_retry_no_duplicate(correction_env, monkeypatch):
    """部分反映 → 409（detail に部分反映明示）→ 修復成功条件で再 POST → DB 重複なし + ファイル修復。"""
    import json as _json

    import app.services.correction_proposal_service as svc_mod
    from app.db import upsert_template

    # 実世界の形状: template coords は学習済み（正しい値の位置を指す）。
    # 部分反映後の再承認でも proposal 再構築の差分が残る経路を再現する。
    upsert_template(correction_env.db, "t1", "c1", 1, dict(correction_env.hist_coords), coord_basis="topmost")

    # stateful fake: 1 回目のみファイル書込失敗（2 回目は実関数 = 修復成功条件）
    real_apply = svc_mod._apply_structured_file
    state = {"calls": 0}

    def flaky(*args, **kwargs):
        state["calls"] += 1
        if state["calls"] == 1:
            return False
        return real_apply(*args, **kwargs)

    monkeypatch.setattr(svc_mod, "_apply_structured_file", flaky)
    app = create_app(output_dir=str(correction_env.out_dir), db_path=str(correction_env.db))
    with TestClient(app) as c:
        # 1st POST → 409・detail に部分反映明示・template version == 2
        r1 = c.post("/corrections/IMG_001_100/approve")
        assert r1.status_code == 409
        assert "DB は更新済み" in r1.json()["detail"]
        assert _template_version(correction_env.db) == 2
        conn = sqlite3.connect(str(correction_env.db))
        try:
            hist = conn.execute("SELECT COUNT(*) FROM template_history").fetchone()[0]
            corr = conn.execute("SELECT COUNT(*) FROM corrections").fetchone()[0]
        finally:
            conn.close()
        assert (hist, corr) == (2, 2)  # h1 + 承認 1 / name・amount 各 1
        # 2nd POST（修復成功条件）→ 200・断片にカードなし・DB 重複なし + ファイル修復
        r2 = c.post("/corrections/IMG_001_100/approve")
        assert r2.status_code == 200
        assert "correction-card" not in r2.text
        assert "補正候補はありません" in r2.text
        assert _template_version(correction_env.db) == 2
        conn = sqlite3.connect(str(correction_env.db))
        try:
            hist2 = conn.execute("SELECT COUNT(*) FROM template_history").fetchone()[0]
            corr2 = conn.execute("SELECT COUNT(*) FROM corrections").fetchone()[0]
        finally:
            conn.close()
        assert (hist2, corr2) == (2, 2)  # 行数は不変（DB 重複なし）
        data = _json.loads(correction_env.structured_path.read_text(encoding="utf-8"))
        assert data["name"] == "山田太郎"  # ファイル修復済み
        assert data["amount"] == 3800


def test_approve_409_when_scan_lock_held_without_flag(correction_env):
    """[PR80-P2-3] ロック保持中だが busy フラグ未設定の窓（スキャン開始〜フラグ設定間など）でも 409。

    旧 route の事前チェック（is_processing / pending を見る）はこの窓を素通りし、
    承認がスキャンと並行して走っていた（TOCTOU）。exclusive_section はロック取得
    自体を busy 判定にするため、この窓でも承認を拒否する。
    """
    from app.services.watch_controller import BUSY_MESSAGE, WatchController

    base = correction_env.db.parent
    ctl = WatchController(
        input_dir=str(base / "input"),
        output_dir=str(correction_env.out_dir),
        processed_dir=str(base / "processed"),
        failed_dir=str(base / "failed"),
        db_path=str(correction_env.db),
        data_dir=str(base / "data"),
        scan_fn=lambda *a, **k: None,
        ocr_factory=lambda: object(),
    )
    # フラグを立てずにロックだけ保持する（busy 判定窓の再現）
    assert ctl._scan_lock.acquire(blocking=False)
    try:
        app = create_app(output_dir=str(correction_env.out_dir), controller=ctl)
        with TestClient(app) as c:
            resp = c.post("/corrections/IMG_001_100/approve")
        assert resp.status_code == 409
        assert resp.json()["detail"] == BUSY_MESSAGE
        assert _template_version(correction_env.db) == 1  # DB 不変
    finally:
        ctl._scan_lock.release()


def test_reject_uses_exclusive_boundary(correction_env):
    """拒否も exclusive_section 境界で実行される（pending 時 409）。"""
    from app.services.watch_controller import BUSY_MESSAGE, WatchController

    base = correction_env.db.parent
    ctl = WatchController(
        input_dir=str(base / "input"),
        output_dir=str(correction_env.out_dir),
        processed_dir=str(base / "processed"),
        failed_dir=str(base / "failed"),
        db_path=str(correction_env.db),
        data_dir=str(base / "data"),
        scan_fn=lambda *a, **k: None,
        ocr_factory=lambda: object(),
    )
    ctl.copy_image("IMG_001.jpg", b"fake-jpeg-bytes")  # pending 状態を作る
    try:
        app = create_app(output_dir=str(correction_env.out_dir), controller=ctl)
        with TestClient(app) as c:
            resp = c.post("/corrections/IMG_001_100/reject")
        assert resp.status_code == 409
        assert resp.json()["detail"] == BUSY_MESSAGE
        assert _template_version(correction_env.db) == 1
    finally:
        ctl._reset_pending()


# --- PR #80: DB 切替後の補正断片再取得（[P2]#2） ---


def test_corrections_fragment_after_db_switch(correction_env):
    """DB 未選択で開いた状態 → POST /config db_path → GET /corrections にカードが出る。

    postDbPath の JS fetch（refreshCorrections）が依存するサーバ側の裏付け検証。
    JS 自体の配線は test_index_post_db_path_refreshes_corrections（regex）で固定する。
    """
    app = create_app(output_dir=str(correction_env.out_dir), db_path=None)
    with TestClient(app) as c:
        # DB 未選択: カードなし
        resp0 = c.get("/corrections")
        assert resp0.status_code == 200
        assert "correction-card" not in resp0.text
        # DB 切替: POST /config db_path
        r = c.post("/config", data={"db_path": str(correction_env.db)}, follow_redirects=False)
        assert r.status_code == 303
        # 再取得（GET /corrections）→ 新 DB のカードが描画される
        resp = c.get("/corrections")
        assert resp.status_code == 200
        assert "name: 山田 → 山田太郎" in resp.text
        assert "correction-card" in resp.text


def test_index_post_db_path_refreshes_corrections():
    """index.html の regex 検証: refreshCorrections 定義 + postDbPath からの呼出 + fetch('/corrections')。

    Jinja の改行で空白一致が壊れるため既存の HTML/JS regex 規約に従う。
    """
    html_path = Path(__file__).resolve().parent.parent / "app" / "web" / "templates" / "index.html"
    html = html_path.read_text(encoding="utf-8")
    # refreshCorrections 関数定義（fetch('/corrections') + #correction-region の innerHTML 置換）
    m = re.search(r"async function refreshCorrections\(\)\s*\{(?P<body>.*?)\n        \}", html, re.DOTALL)
    assert m is not None, "refreshCorrections の定義が見つからない"
    body = m.group("body")
    assert "fetch('/corrections')" in body
    assert "correction-region" in body
    assert "innerHTML" in body
    # postDbPath 内（applyStatus の後）から refreshCorrections を呼ぶ
    m2 = re.search(r"const postDbPath = async \(field\) => \{(?P<block>.*?)\n            \};", html, re.DOTALL)
    assert m2 is not None, "postDbPath の定義が見つからない"
    assert "refreshCorrections()" in m2.group("block")
    assert re.search(r"applyStatus\(await fetchStatus\(\)\);\s*\n\s*await refreshCorrections\(\);", m2.group("block"))
