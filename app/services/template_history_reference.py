"""template_history 参照判定（Issue #64）と structured 確定後の後処理。

structured data の name / amount 抽出値が壊れている可能性を y 座標で判定し、
基準に適合した場合のみ参照判定結果（clinic / anomalies / version）をログ表示する。
※ Issue #77（2026-12-10 ユーザーフィードバック）により ``coords_corrections``
（生 box 座標）のログ表示は廃止した。補正前後の値の表示は #77 の承認 UI が担う。

本 Issue は表示のみ。値や ``templates.coords_corrections`` は書き換えない。

あわせて、CLI (ImageProcessingService) と Watcher (ReceiptProcessor) の両経路で
重複していた「structured 確定後の後処理」（前処理 raw の昇格 + template_history
参照判定）を :func:`finalize_after_structured` に集約する（PR #73 レビュー M2）。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

LOG = logging.getLogger("template_history_reference")

# 相当数: y 差が doc y-span のこの比率を超えたら異常とする。
DEFAULT_Y_RATIO: float = 0.25

NAME_LABELS: tuple[str, ...] = ("様", "氏名")
AMOUNT_LABELS: tuple[str, ...] = ("合計",)


def _normalize(text: str) -> str:
    """比較用にテキストを正規化する。"""
    from app.normalization import normalize_text

    return normalize_text(text)


def _box_y_bounds(box: Optional[Sequence[Sequence[float]]]) -> Optional[tuple[float, float]]:
    """box の全点から y の最小値・最大値を返す。"""
    if not box:
        return None
    ys: list[float] = []
    for point in box:
        try:
            ys.append(float(point[1]))
        except (IndexError, TypeError, ValueError):
            continue
    if not ys:
        return None
    return min(ys), max(ys)


def box_y_center(box: Optional[Sequence[Sequence[float]]]) -> Optional[float]:
    """box の y 中心を返す。不正な box なら None。"""
    bounds = _box_y_bounds(box)
    if bounds is None:
        return None
    top, bottom = bounds
    return (top + bottom) / 2.0


def doc_y_span(ocr_entries: Sequence[Mapping[str, Any]]) -> float:
    """OCR 全 box の垂直 span（max 下辺 y - min 上辺 y）を返す。"""
    tops: list[float] = []
    bottoms: list[float] = []
    for entry in ocr_entries:
        bounds = _box_y_bounds(entry.get("box"))
        if bounds is None:
            continue
        top, bottom = bounds
        tops.append(top)
        bottoms.append(bottom)
    if not tops:
        return 0.0
    return max(bottoms) - min(tops)


def is_far(y_a: float, y_b: float, span: float, ratio: float = DEFAULT_Y_RATIO) -> bool:
    """2 点の y 差が span の ratio 倍より大きいか判定する。"""
    if span <= 0:
        return False
    return abs(y_a - y_b) > ratio * span


def _find_label_ys(
    ocr_entries: Sequence[Mapping[str, Any]],
    label_texts: Sequence[str],
) -> list[float]:
    """ラベル文字列を含む OCR entry の y 中心一覧を返す。"""
    normalized_labels = {_normalize(text) for text in label_texts}
    candidates: list[float] = []
    for entry in ocr_entries:
        text = _normalize(str(entry.get("text", "")))
        if not text or not any(label in text for label in normalized_labels):
            continue
        center_y = box_y_center(entry.get("box"))
        if center_y is not None:
            candidates.append(center_y)
    return candidates


def _find_value_ys(
    ocr_entries: Sequence[Mapping[str, Any]],
    value_text: str,
    allow_substring: bool = False,
) -> list[float]:
    """抽出値と一致する OCR entry の y 中心一覧を返す。

    ``allow_substring`` が True の場合、正規化後の box テキストが抽出値を含む
    場合も値 box とみなす（例: 「山田太郎様」のように敬称が結合した box）。
    金額には適用しない（表記差の吸収は parse_amount 経由の数値照合が担い、
    文字列包含は ``1450`` と ``14500`` の誤一致を招く）。
    """
    if not value_text:
        return []
    normalized_value = _normalize(str(value_text))
    if not normalized_value:
        return []

    numeric_value: Optional[int] = None
    raw_value = str(value_text).strip()
    if raw_value.isdigit():
        numeric_value = int(raw_value)
    else:
        try:
            from app.normalization import parse_amount

            numeric_value = parse_amount(raw_value)
        except (TypeError, ValueError):
            numeric_value = None

    candidates: list[float] = []
    for entry in ocr_entries:
        entry_text = str(entry.get("text", ""))
        normalized_entry = _normalize(entry_text)
        matched = normalized_entry == normalized_value
        if not matched and allow_substring:
            matched = normalized_value in normalized_entry
        if not matched and numeric_value is not None:
            try:
                from app.normalization import parse_amount

                matched = parse_amount(entry_text) == numeric_value
            except (TypeError, ValueError):
                matched = False
        if matched:
            center_y = box_y_center(entry.get("box"))
            if center_y is not None:
                candidates.append(center_y)
    return candidates


def _field_anomaly(
    value: Any,
    ocr_entries: Sequence[Mapping[str, Any]],
    labels: Sequence[str],
    span: float,
    y_ratio: float,
    is_amount: bool,
) -> bool:
    """単一フィールドが異常かを判定する。"""
    if value is None or str(value).strip() == "":
        return True

    value_ys = _find_value_ys(ocr_entries, str(value), allow_substring=not is_amount)
    if not value_ys:
        return True

    label_ys = _find_label_ys(ocr_entries, labels)
    if not label_ys:
        return False
    return not any(not is_far(value_y, label_y, span, y_ratio) for value_y in value_ys for label_y in label_ys)


def evaluate_extraction(
    ocr_entries: Sequence[Mapping[str, Any]],
    structured: Mapping[str, Any],
    y_ratio: float = DEFAULT_Y_RATIO,
) -> dict[str, bool]:
    """name / amount の異常判定を返す。

    True は、値が空/NULL、またはラベルと y 座標で相当数かけ離れていることを示す。
    """
    span = doc_y_span(ocr_entries)
    name_anomaly = _field_anomaly(structured.get("name"), ocr_entries, NAME_LABELS, span, y_ratio, is_amount=False)
    amount_anomaly = _field_anomaly(
        structured.get("amount"), ocr_entries, AMOUNT_LABELS, span, y_ratio, is_amount=True
    )
    return {"name": name_anomaly, "amount": amount_anomaly}


HistoryLoader = Callable[[Any, str], Optional[Mapping[str, Any]]]
ClinicLookup = Callable[[Any, str], Optional[str]]


class TemplateHistoryReferenceChecker:
    """判定基準に適合したとき参照判定結果（clinic / anomalies / version）を表示する。

    ※ coords_corrections（生 box 座標）の表示は #77（2026-12-10）で廃止した。
    """

    def __init__(
        self,
        db_load_history: Optional[HistoryLoader] = None,
        db_clinic_name_to_id: Optional[ClinicLookup] = None,
        log: Optional[Callable[[str], None]] = None,
        y_ratio: float = DEFAULT_Y_RATIO,
    ) -> None:
        """参照先と出力先を設定する。

        Args:
            db_load_history: クリニック ID から最新履歴を取得する関数。
            db_clinic_name_to_id: クリニック名から ID を取得する関数。
            log: 表示用コールバック。
            y_ratio: 判定に使う y 差の比率。
        """
        self._load_history = db_load_history or self._default_load_history
        self._clinic_lookup = db_clinic_name_to_id or self._default_clinic_lookup
        self._log = log or LOG.info
        self._y_ratio = y_ratio

    @staticmethod
    def _default_load_history(db_path: Any, clinic_id: str) -> Optional[Mapping[str, Any]]:
        """DB からクリニックの最新 template_history を取得する。"""
        from app.db import get_latest_template_history_by_clinic

        return get_latest_template_history_by_clinic(db_path, clinic_id)

    @staticmethod
    def _default_clinic_lookup(db_path: Any, clinic_name: str) -> Optional[str]:
        """DB からクリニック名を完全一致で ID へ変換する。"""
        from app.db import get_clinic_by_name

        row = get_clinic_by_name(db_path, clinic_name)
        return str(row["id"]) if row else None

    @staticmethod
    def _entries(ocr_json: Any) -> Sequence[Mapping[str, Any]]:
        """OCR JSON をリスト形式の entry へ変換する。"""
        from app.structural_parser import ExtractionService

        return ExtractionService.get_ocr_entries(ocr_json)

    def check(
        self,
        ocr_json: Any,
        structured: Mapping[str, Any],
        db_path: Any,
    ) -> Optional[Mapping[str, Any]]:
        """異常判定後、該当履歴があれば表示して返す。

        異常なし、クリニック ID 不一致、履歴なしの場合は表示せず None を返す。
        """
        if db_path is None:
            return None

        entries = self._entries(ocr_json)
        anomalies = evaluate_extraction(entries, structured, self._y_ratio)
        if not any(anomalies.values()):
            return None

        clinic_name = str(structured.get("clinic") or "").strip()
        if not clinic_name:
            return None
        clinic_id = self._clinic_lookup(db_path, clinic_name)
        if clinic_id is None:
            return None
        history = self._load_history(db_path, clinic_id)
        if history is None:
            return None

        # Issue #77（2026-12-10 ユーザーフィードバック）: coords_corrections の表示は不要
        # （補正前後の値は #77 の承認 UI が before -> after で示すため、生 coords の出力は廃止）。
        self._log(
            f"[template_history] 参照判定: clinic={clinic_name.replace(chr(10), ' ')} "
            f"clinic_id={clinic_id} anomalies={anomalies} version={history.get('version')}"
        )
        return history


def run_template_history_reference(
    raw_path: Path | str,
    structured: Mapping[str, Any],
    db_path: Any,
    log: Optional[Callable[[str], None]] = None,
) -> Optional[Mapping[str, Any]]:
    """昇格後（最終 raw）に対して template_history 参照判定を実行する（Issue #64）。

    raw ファイルを読み、異常判定→履歴参照→ログ表示を通しで行うヘルパー。
    structured 生成・raw 昇格後に末尾で呼ぶのが意図された用法。表示のみで
    抽出値やテンプレートは書き換えない。

    Args:
        raw_path: 正規名 raw OCR JSON（昇格後の canonical）パス。
        structured: 構造化抽出結果。
        db_path: SQLite パス。None なら判定を行わない。
        log: ログ用コールバック（テスト用。None なら LOG.info）。

    Returns:
        適合した template_history 履歴 dict、条件不一致なら None。
    """
    if db_path is None or not structured:
        return None
    try:
        from app.input import read_json

        ocr_json = read_json(Path(raw_path))
    except Exception:
        LOG.exception("Failed to load raw for template_history reference: %s", raw_path)
        return None
    checker = TemplateHistoryReferenceChecker(log=log)
    return checker.check(ocr_json, structured, db_path)


def finalize_after_structured(
    output_json_path: Path | str,
    active_raw_path: Path | str,
    structured: Optional[Mapping[str, Any]],
    db_path: Any,
) -> None:
    """structured 確定後の後処理（raw 昇格 + template_history 参照判定）を通しで行う。

    Issue #72 の前処理 raw 昇格と Issue #64 の template_history 参照判定は、
    CLI (ImageProcessingService) と Watcher (ReceiptProcessor) の両経路で
    同一の手順が必要なため、ここに集約する（PR #73 レビュー M2）。
    ログの対象パスは canonical 正規名（``output_json_path``）に統一する。

    Args:
        output_json_path: canonical ``{stem}_{mtime}-raw_data.json`` パス。
        active_raw_path: structured 生成に使った raw パス（前処理済みの場合あり）。
        structured: 構造化抽出結果。None の場合は何もしない。
        db_path: SQLite パス。None なら template_history 参照判定をスキップする。
    """
    if structured is None:
        return

    # Issue #72: structured data 生成成功時のみ、前処理済み raw を正規名へ昇格する。
    # 後続の Web フィードバック/テンプレート学習が正規名 -raw_data.json で box を参照するため、
    # 前処理結果を canonical に反映し原本は -raw_data.previous.json に退避する。
    # （前処理なし＝active_raw_path == output_json_path のときは何もしない）
    if Path(active_raw_path) != Path(output_json_path):
        try:
            from app.raw_switch import promote_preprocessed_raw

            promote_preprocessed_raw(Path(output_json_path), Path(active_raw_path))
        except Exception:
            LOG.exception("Failed to promote preprocessed raw for %s", output_json_path)

    # Issue #64: template_history 参照判定（表示のみ）を最後（raw 昇格後）に実行する。
    # structured 生成・昇格が完了した canonical raw を対象に、最終状態で
    # name / amount 異常を判定して履歴を表示する（表示のみ・値は書き換えない）。
    if db_path:
        try:
            run_template_history_reference(Path(output_json_path), structured, db_path)
        except Exception:
            LOG.exception("template_history reference check failed for %s", output_json_path)
