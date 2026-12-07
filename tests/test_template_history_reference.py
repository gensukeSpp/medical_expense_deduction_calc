"""Issue #64: template_history 参照判定の純関数・参照チェッカのテスト。"""

from __future__ import annotations

from unittest.mock import patch

import pytest


@pytest.fixture
def temp_db(tmp_path):
    """Issue #64 用の schema 適用済み一時 DB。"""
    from app.db_migrations import run_migrations

    db_path = tmp_path / "test_db.sqlite3"
    run_migrations(db_path, "docs/schema.sql")
    return db_path


def _box(y0: int, y1: int) -> list:
    """上辺 y0 / 下辺 y1 の 4 点 box を生成（x は固定）。"""
    return [[0, y0], [100, y0], [100, y1], [0, y1]]


def _entry(text: str, y0: int, y1: int) -> dict:
    return {"text": text, "confidence": 0.9, "box": _box(y0, y1)}


def _span() -> list:
    return [_entry("合計", 10, 20), _entry("様", 100, 110), _entry("3,800円", 15, 25)]


def test_doc_y_span():
    from app.services.template_history_reference import doc_y_span

    assert doc_y_span(_span()) == 100


def test_is_far_boundary():
    from app.services.template_history_reference import is_far

    span = 100
    assert is_far(0, 24, span, 0.25) is False
    assert is_far(0, 26, span, 0.25) is True


def test_find_label_y_sama():
    """「様」ラベル box が検出され、name 値との y 乖離判定が行われる。

    name 値が「様」ラベルから離れている場合は異常とみなす。ラベルが認識されない
    場合は「ラベルなし」で異常にならないため、判定結果でラベル検出を確認できる。
    """
    from app.services.template_history_reference import evaluate_extraction

    structured = {"name": "山田太郎", "clinic": "X", "amount": 3800, "date": None}
    entries = [
        _entry("山田太郎", 100, 110),
        _entry("様", 10, 20),
        _entry("合計", 10, 20),
        _entry("3,800円", 105, 115),
    ]
    assert evaluate_extraction(entries, structured)["name"] is True


def test_find_value_y_matched():
    """金額の表記差（``3,800円`` vs ``3800``）を吸収して値 box を同定する。

    値 box が同定できなければ異常になるため、判定結果で同定の成否を確認できる。
    """
    from app.services.template_history_reference import evaluate_extraction

    structured = {"name": "山田", "clinic": "X", "amount": 3800, "date": None}
    entries = [
        _entry("山田", 100, 110),
        _entry("様", 100, 110),
        _entry("合計", 10, 20),
        _entry("3,800円", 15, 25),
    ]
    assert evaluate_extraction(entries, structured)["amount"] is False


def test_value_empty_is_anomaly():
    from app.services.template_history_reference import evaluate_extraction

    structured = {"name": "", "clinic": "X", "amount": None, "date": None}
    assert evaluate_extraction(_span(), structured) == {"name": True, "amount": True}


def test_value_missing_in_ocr_is_anomaly():
    from app.services.template_history_reference import evaluate_extraction

    structured = {"name": "山田", "clinic": "X", "amount": 3800, "date": None}
    entries = [_entry("様", 100, 110), _entry("合計", 10, 20)]
    assert evaluate_extraction(entries, structured)["name"] is True


def test_value_far_from_label_is_anomaly():
    from app.services.template_history_reference import evaluate_extraction

    structured = {"name": "山田", "clinic": "X", "amount": 3800, "date": None}
    entries = [_entry("山田", 10, 20), _entry("様", 100, 110), _entry("合計", 10, 20), _entry("3,800", 15, 25)]
    assert evaluate_extraction(entries, structured)["name"] is True


def test_near_label_not_anomaly():
    from app.services.template_history_reference import evaluate_extraction

    structured = {"name": "山田", "clinic": "X", "amount": 3800, "date": None}
    entries = [_entry("山田", 100, 110), _entry("様", 100, 110), _entry("合計", 10, 20), _entry("3,800円", 15, 25)]
    res = evaluate_extraction(entries, structured)
    assert res == {"name": False, "amount": False}


def test_missing_label_is_not_anomaly_when_value_is_found():
    from app.services.template_history_reference import evaluate_extraction

    structured = {"name": "山田", "clinic": "X", "amount": 3800, "date": None}
    entries = [_entry("山田", 100, 110), _entry("3,800", 15, 25)]
    assert evaluate_extraction(entries, structured) == {"name": False, "amount": False}


def test_substring_box_is_matched_for_name():
    """敬称結合 box（例: 「学様」）でも name の値 box を同定する。

    実データ IMG_20260929_104357 で OCR が「学様」を 1 box で返すケースの
    偽陽性（値 box 不在扱い）を防ぐ（PR #68 レビュー 低-4）。
    """
    from app.services.template_history_reference import evaluate_extraction

    structured = {"name": "学", "clinic": "X", "amount": 3800, "date": None}
    entries = [
        _entry("相原", 80, 86),
        _entry("学様", 84, 92),
        _entry("合計", 10, 20),
        _entry("3,800円", 15, 25),
    ]
    assert evaluate_extraction(entries, structured)["name"] is False


def test_substring_value_far_from_label_is_anomaly():
    """包含一致した box がラベルから遠い場合は異常のまま。"""
    from app.services.template_history_reference import evaluate_extraction

    structured = {"name": "山田", "clinic": "X", "amount": 3800, "date": None}
    entries = [
        _entry("山田太郎", 10, 20),
        _entry("様", 100, 110),
        _entry("合計", 10, 20),
        _entry("3,800円", 15, 25),
    ]
    assert evaluate_extraction(entries, structured)["name"] is True


def test_amount_does_not_use_substring_match():
    """金額は文字列包含で照合しない（数値照合のみ）。

    ``1450`` が ``14500`` box に包含一致すると誤同定するため、金額の
    表記差吸収は parse_amount 経由の数値照合に限定する。
    """
    from app.services.template_history_reference import evaluate_extraction

    structured = {"name": "山田", "clinic": "X", "amount": 1450, "date": None}
    entries = [
        _entry("山田", 100, 110),
        _entry("様", 100, 110),
        _entry("合計", 10, 20),
        _entry("14500", 15, 25),
    ]
    assert evaluate_extraction(entries, structured)["amount"] is True


def test_label_variants_are_recognized():
    """「学様」「保険合計」のような結合・複合 box もラベルとして認識する。

    値 box から離れた位置にあるラベル box が認識されれば y 乖離判定が行われ、
    異常とみなす。認識されない場合は「ラベルなし」として異常にならないため、
    判定結果の差でラベル認識を確認できる。
    """
    from app.services.template_history_reference import evaluate_extraction

    structured = {"name": "相原学", "clinic": "X", "amount": 3800, "date": None}
    entries = [
        _entry("相原学", 100, 110),
        _entry("学様", 10, 20),
        _entry("3,800円", 100, 110),
        _entry("保険合計", 10, 20),
    ]
    res = evaluate_extraction(entries, structured)
    assert res == {"name": True, "amount": True}


def test_rotated_box_uses_all_points_for_center_and_span():
    from app.services.template_history_reference import box_y_center, doc_y_span

    rotated = [[10, 78], [12, 72], [50, 80], [48, 86]]
    entries = [{"text": "回転", "box": rotated}]
    assert box_y_center(rotated) == 79
    assert doc_y_span(entries) == 14


def test_label_is_paired_with_nearest_label_above_value():
    from app.services.template_history_reference import evaluate_extraction

    structured = {"name": "山田", "clinic": "X", "amount": 3800, "date": None}
    entries = [
        _entry("山田", 800, 810),
        _entry("様", 790, 800),
        _entry("保険合計", 10, 20),
        _entry("領収額合計", 780, 790),
        _entry("3,800円", 800, 810),
    ]
    assert evaluate_extraction(entries, structured) == {"name": False, "amount": False}


def test_duplicate_value_uses_pair_with_nearest_label():
    from app.services.template_history_reference import evaluate_extraction

    structured = {"name": "山田", "clinic": "X", "amount": 3800, "date": None}
    entries = [
        _entry("山田", 10, 20),
        _entry("山田", 800, 810),
        _entry("様", 790, 800),
        _entry("保険合計", 10, 20),
        _entry("領収額合計", 780, 790),
        _entry("3,800円", 800, 810),
        _entry("3,800円", 15, 25),
    ]
    assert evaluate_extraction(entries, structured) == {"name": False, "amount": False}


def test_reference_no_anomaly_no_display():
    from app.services.template_history_reference import TemplateHistoryReferenceChecker

    entries = [_entry("山田", 100, 110), _entry("様", 100, 110), _entry("合計", 10, 20), _entry("3,800", 15, 25)]
    structured = {"name": "山田", "clinic": "X", "amount": 3800, "date": None}
    logs: list[str] = []
    checker = TemplateHistoryReferenceChecker(
        db_load_history=lambda db, clinic_id: None,
        db_clinic_name_to_id=lambda db, name: "cl1",
        log=logs.append,
    )

    assert checker.check(entries, structured, "/tmp/x.db") is None
    assert logs == []


def test_reference_anomaly_no_history_no_display():
    from app.services.template_history_reference import TemplateHistoryReferenceChecker

    entries = [_entry("山田", 10, 20), _entry("様", 100, 110), _entry("合計", 10, 20), _entry("3,800", 15, 25)]
    structured = {"name": "山田", "clinic": "X", "amount": 3800, "date": None}
    logs: list[str] = []
    checker = TemplateHistoryReferenceChecker(
        db_load_history=lambda db, clinic_id: None,
        db_clinic_name_to_id=lambda db, name: "cl1",
        log=logs.append,
    )

    assert checker.check(entries, structured, "/tmp/x.db") is None
    assert logs == []


def test_reference_anomaly_with_history_displays():
    from app.services.template_history_reference import TemplateHistoryReferenceChecker

    entries = [_entry("山田", 10, 20), _entry("様", 100, 110), _entry("合計", 10, 20), _entry("3,800", 15, 25)]
    structured = {"name": "山田", "clinic": "X", "amount": 3800, "date": None}
    history = {
        "version": 3,
        "coords_corrections": {"name": [[0, 100, 10, 110]], "amount": [[0, 10, 10, 20]]},
    }
    logs: list[str] = []
    checker = TemplateHistoryReferenceChecker(
        db_load_history=lambda db, clinic_id: history,
        db_clinic_name_to_id=lambda db, name: "cl1",
        log=logs.append,
    )

    assert checker.check(entries, structured, "/tmp/x.db") == history
    assert any("template_history" in message and "cl1" in message for message in logs)


def test_reference_no_clinic_id_no_display():
    from app.services.template_history_reference import TemplateHistoryReferenceChecker

    entries = [_entry("山田", 10, 20), _entry("様", 100, 110), _entry("合計", 10, 20), _entry("3,800", 15, 25)]
    structured = {"name": "山田", "clinic": "X", "amount": 3800, "date": None}
    logs: list[str] = []
    checker = TemplateHistoryReferenceChecker(
        db_load_history=lambda db, clinic_id: {"version": 1, "coords_corrections": {}},
        db_clinic_name_to_id=lambda db, name: None,
        log=logs.append,
    )

    assert checker.check(entries, structured, "/tmp/x.db") is None
    assert logs == []


def test_reference_without_db_path_does_not_display():
    from app.services.template_history_reference import TemplateHistoryReferenceChecker

    entries = [_entry("山田", 10, 20), _entry("様", 100, 110)]
    structured = {"name": "山田", "clinic": "X", "amount": None, "date": None}
    logs: list[str] = []
    checker = TemplateHistoryReferenceChecker(log=logs.append)

    assert checker.check(entries, structured, None) is None
    assert logs == []


def test_reference_supports_words_dict_ocr_json():
    from app.services.template_history_reference import TemplateHistoryReferenceChecker

    ocr_json = {"words": [_entry("山田", 10, 20), _entry("様", 100, 110)]}
    structured = {"name": "山田", "clinic": "X", "amount": None, "date": None}
    history = {"version": 2, "coords_corrections": {"name": []}}
    logs: list[str] = []
    checker = TemplateHistoryReferenceChecker(
        db_load_history=lambda db, clinic_id: history,
        db_clinic_name_to_id=lambda db, name: "cl1",
        log=logs.append,
    )

    assert checker.check(ocr_json, structured, "/tmp/x.db") == history
    assert logs


def test_reference_does_not_modify_templates_or_history(temp_db):
    from app.db import get_db_connection, insert_template_history, upsert_clinic, upsert_template
    from app.services.template_history_reference import TemplateHistoryReferenceChecker

    upsert_clinic(temp_db, "clinic-1", "X")
    upsert_template(temp_db, "tmpl-1", "clinic-1", version=1, coords_corrections={"name": "v1"})
    insert_template_history(temp_db, "history-1", "tmpl-1", "clinic-1", 1, {"name": "v1"}, None)
    entries = [_entry("山田", 10, 20), _entry("様", 100, 110)]
    structured = {"name": "山田", "clinic": "X", "amount": None, "date": None}

    with get_db_connection(temp_db) as conn:
        before = conn.execute("SELECT id, coords_corrections FROM templates").fetchall()
        history_before = conn.execute("SELECT id, coords_corrections FROM template_history").fetchall()

    checker = TemplateHistoryReferenceChecker()
    checker.check(entries, structured, temp_db)

    with get_db_connection(temp_db) as conn:
        after = conn.execute("SELECT id, coords_corrections FROM templates").fetchall()
        history_after = conn.execute("SELECT id, coords_corrections FROM template_history").fetchall()

    assert after == before
    assert history_after == history_before


def test_run_template_history_reference_helper(tmp_path):
    """`run_template_history_reference()` が raw を読み判定→履歴表示までを通し行う。"""
    from app.services.template_history_reference import run_template_history_reference

    raw_path = tmp_path / "raw.json"
    raw_path.write_text(
        '[{"text": "山田", "box": [[0,10],[100,10],[100,110],[0,110]]},'
        ' {"text": "様", "box": [[0,100],[100,100],[100,110],[0,110]]}]',
        encoding="utf-8",
    )
    structured = {"name": "山田", "clinic": "X", "amount": None, "date": None}
    # 実 DB パスだが存在しない（モード ro で開くと None 扱い）→ 履歴なしとなり表示なしで None。
    assert run_template_history_reference(raw_path, structured, str(tmp_path / "missing.db")) is None


def test_run_template_history_reference_loading_failure_returns_none(tmp_path):
    """raw 読み込み失敗時も例外を伝播させず None を返す。"""
    from app.services.template_history_reference import run_template_history_reference

    assert run_template_history_reference(tmp_path / "nope.json", {"name": "X"}, tmp_path / "x.db") is None


def test_run_template_history_reference_skips_without_db_or_structured(tmp_path):
    """db_path 未指定 or structured 空のときは何もしない。"""
    from app.services.template_history_reference import run_template_history_reference

    raw_path = tmp_path / "raw.json"
    raw_path.write_text("[]", encoding="utf-8")

    assert run_template_history_reference(raw_path, {"name": "X"}, None) is None
    assert run_template_history_reference(raw_path, {}, "/tmp/x.db") is None


def test_run_template_history_reference_uses_injected_lookup():
    """カスタム lookup/loader を注入して表示まで倣える（単体）。"""
    from app.services.template_history_reference import TemplateHistoryReferenceChecker

    entries = [_entry("山田", 10, 20), _entry("様", 100, 110)]
    history = {"version": 1, "coords_corrections": {"name": []}}
    logs: list[str] = []
    checker = TemplateHistoryReferenceChecker(
        db_load_history=lambda db, c: history,
        db_clinic_name_to_id=lambda db, n: "cl1",
        log=logs.append,
    )
    out = checker.check(entries, {"name": "山田", "clinic": "X", "amount": None}, "/tmp/x.db")
    assert out == history
    assert logs


class TestFinalizeAfterStructured:
    """`finalize_after_structured()` — structured 確定後の後処理（PR #73 レビュー M2）。"""

    def test_noop_without_structured(self, tmp_path):
        """structured が None のときは昇格も参照判定も行わない。"""
        from app.services.template_history_reference import finalize_after_structured

        output_json_path = tmp_path / "img_1-raw_data.json"
        active_raw_path = tmp_path / "img_1-raw_data.preprocessed.json"

        with (
            patch("app.raw_switch.promote_preprocessed_raw") as mock_promote,
            patch("app.services.template_history_reference.run_template_history_reference") as mock_ref,
        ):
            finalize_after_structured(output_json_path, active_raw_path, None, tmp_path / "db.sqlite3")

        mock_promote.assert_not_called()
        mock_ref.assert_not_called()

    def test_promotes_when_preprocessed(self, tmp_path):
        """前処理済み raw（active != canonical）があるとき promote が呼ばれる。"""
        from app.services.template_history_reference import finalize_after_structured

        output_json_path = tmp_path / "img_1-raw_data.json"
        active_raw_path = tmp_path / "img_1-raw_data.preprocessed.json"

        with (
            patch("app.raw_switch.promote_preprocessed_raw") as mock_promote,
            patch("app.services.template_history_reference.run_template_history_reference") as mock_ref,
        ):
            finalize_after_structured(output_json_path, active_raw_path, {"clinic": "A"}, None)

        mock_promote.assert_called_once_with(output_json_path, active_raw_path)
        # db_path なしのため参照判定はスキップ
        mock_ref.assert_not_called()

    def test_skips_promotion_without_preprocessing(self, tmp_path):
        """前処理なし（active == canonical）のとき promote は呼ばれず、参照判定のみ実行される。"""
        from app.services.template_history_reference import finalize_after_structured

        output_json_path = tmp_path / "img_1-raw_data.json"

        with (
            patch("app.raw_switch.promote_preprocessed_raw") as mock_promote,
            patch("app.services.template_history_reference.run_template_history_reference") as mock_ref,
        ):
            finalize_after_structured(output_json_path, output_json_path, {"clinic": "A"}, tmp_path / "db.sqlite3")

        mock_promote.assert_not_called()
        mock_ref.assert_called_once_with(output_json_path, {"clinic": "A"}, tmp_path / "db.sqlite3")

    def test_runs_reference_with_db_path(self, tmp_path):
        """db_path ありのとき参照判定が canonical raw を対象に呼ばれる。"""
        from app.services.template_history_reference import finalize_after_structured

        output_json_path = tmp_path / "img_1-raw_data.json"
        active_raw_path = tmp_path / "img_1-raw_data.preprocessed.json"
        db_path = tmp_path / "db.sqlite3"

        with (
            patch("app.raw_switch.promote_preprocessed_raw"),
            patch("app.services.template_history_reference.run_template_history_reference") as mock_ref,
        ):
            finalize_after_structured(output_json_path, active_raw_path, {"clinic": "A"}, db_path)

        mock_ref.assert_called_once_with(output_json_path, {"clinic": "A"}, db_path)

    def test_continues_after_promotion_failure(self, tmp_path):
        """昇格が失敗しても例外を握り、参照判定は実行される。"""
        from app.services.template_history_reference import finalize_after_structured

        output_json_path = tmp_path / "img_1-raw_data.json"
        active_raw_path = tmp_path / "img_1-raw_data.preprocessed.json"
        db_path = tmp_path / "db.sqlite3"

        with (
            patch("app.raw_switch.promote_preprocessed_raw", side_effect=OSError("disk full")),
            patch("app.services.template_history_reference.run_template_history_reference") as mock_ref,
        ):
            # 例外が伝播しないこと
            finalize_after_structured(output_json_path, active_raw_path, {"clinic": "A"}, db_path)

        mock_ref.assert_called_once_with(output_json_path, {"clinic": "A"}, db_path)

    def test_swallows_reference_failure(self, tmp_path):
        """参照判定が失敗しても例外を握る（後続処理を止めない）。"""
        from app.services.template_history_reference import finalize_after_structured

        output_json_path = tmp_path / "img_1-raw_data.json"

        with (
            patch("app.raw_switch.promote_preprocessed_raw"),
            patch(
                "app.services.template_history_reference.run_template_history_reference",
                side_effect=RuntimeError("boom"),
            ),
        ):
            # 例外が伝播しないこと
            finalize_after_structured(output_json_path, output_json_path, {"clinic": "A"}, tmp_path / "db.sqlite3")
