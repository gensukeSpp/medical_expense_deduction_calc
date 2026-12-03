from __future__ import annotations

import math
import uuid
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Protocol, Tuple

from app.input import read_json
from app.llm_extractor import get_llm_client, extract_clinic_candidates
from app.normalization import normalize_extracted
from app.output import write_json_atomic
from app.error_logging import append_error
from app.db import (
    insert_receipt,
    get_or_create_clinic,
    get_clinic_by_name,
    get_latest_template_by_clinic,
    get_all_clinics,
    get_all_templates_with_names,
)
from app.coord_search import (
    search_fields_by_proximity,
    find_clinic_by_text_similarity,
    match_template_by_layout,
    VALUE_READ_PROXIMITY,
    PROXIMITY_EPSILON,
)

logger = logging.getLogger(__name__)


class TemplateHistoryReferenceCheckerProtocol(Protocol):
    """template_history 参照判定チェッカーの利用側プロトコル。"""

    def check(
        self,
        ocr_json: Any,
        structured: Dict[str, Any],
        db_path: Optional[Path | str],
    ) -> Optional[Dict[str, Any]]:
        """判定結果を返す。"""


# Default pixel proximity threshold for coordinate-based template matching.
DEFAULT_PROXIMITY_THRESHOLD: float = VALUE_READ_PROXIMITY


class OCRResultLoader:
    """Responsible for loading OCR JSON files."""

    @staticmethod
    def load(input_path: Path | str) -> Dict[str, Any]:
        path = Path(input_path)
        return read_json(path)


class ExtractionService:
    """Responsible for extracting data using LLM and template-based proximity matching."""

    def __init__(self, model: str, db_path: Optional[Path | str] = None):
        self.model = model
        self.db_path = db_path if isinstance(db_path, Path) else Path(db_path) if db_path else None

    def extract(self, ocr_json: Dict[str, Any]) -> Dict[str, Any]:
        client = get_llm_client(self.model)
        extracted = client.extract_fields(ocr_json)

        # Template-based proximity extraction (MockLLMClient only)
        if self.model == "mock" and self.db_path and extracted and extracted.get("clinic"):
            extracted = self._apply_template_corrections(ocr_json, extracted)

        return extracted

    @staticmethod
    def get_ocr_entries(ocr_json: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Extract OCR entries from various OCR JSON formats.

        Supports list format (OCR pipeline output) and dict format
        with 'words' key. Box-less formats (text_lines) are skipped.

        Args:
            ocr_json: OCR JSON data in list or dict format.

        Returns:
            List of OCR entry dicts with 'text', 'confidence', 'box' keys.
            Empty list if no valid entries found.
        """
        ocr_entries: List[Dict[str, Any]] = []
        if isinstance(ocr_json, list):
            ocr_entries = ocr_json
        elif isinstance(ocr_json, dict):
            words = ocr_json.get("words", [])
            if words:
                ocr_entries = words
        return ocr_entries

    def _apply_template_corrections(
        self,
        ocr_json: Dict[str, Any],
        extracted: Dict[str, Any],
    ) -> Dict[str, Any]:
        if self.db_path is None:
            return extracted

        try:
            clinic_name = str(extracted.get("clinic", "")).strip()
            if not clinic_name:
                return extracted

            # Step 1: 完全一致（読み取り専用、作成しない）
            clinic = get_clinic_by_name(self.db_path, clinic_name)
            template = None
            matched_clinic_name: Optional[str] = None

            # Step 0 (Issue #65): clinic 候補を DB テンプレート coords_corrections で絞る。
            # 調剤薬局レシートは処方元クリニック名と薬局名の複数候補を持ち、mock 抽出は
            # 最初の候補（医療機関名）を返すことがある。テンプレートと近接する候補があれば
            # それを採用する（案D: テンプレート適用層 / 案A: テンプレート無し候補はスキップ）。
            # Step2/Step3 と同様に例外を隔離し、Step0 の障害が従来チェーン
            # （テキスト類似度・layout マッチング）に波及しないようにする。
            if not template and self.db_path and clinic_name:
                try:
                    candidates = extract_clinic_candidates(self.get_ocr_entries(ocr_json))
                    selected = select_clinic_by_template(candidates, self.db_path)
                    if selected:
                        clinic = selected["clinic"]
                        template = selected["template"]
                        matched_clinic_name = selected["name"]
                except Exception as e:
                    logger.warning("Clinic candidate selection failed: %s", e)

            if not template and clinic:
                template = get_latest_template_by_clinic(self.db_path, clinic["id"])
                matched_clinic_name = clinic_name

            # Step 2: テキスト類似度マッチング
            if not template:
                try:
                    clinics = get_all_clinics(self.db_path)
                    match = find_clinic_by_text_similarity(clinic_name, clinics)
                    if match:
                        template = get_latest_template_by_clinic(self.db_path, match["id"])
                        matched_clinic_name = match["name"]
                        logger.info(
                            "Template matched by text similarity: " "'%s' → '%s'",
                            clinic_name,
                            matched_clinic_name,
                        )
                except Exception as e:
                    logger.warning("Text similarity matching failed: %s", e)

            # Step 3: 座標レイアウトマッチング
            if not template:
                try:
                    ocr_entries = self.get_ocr_entries(ocr_json)
                    if ocr_entries:
                        all_templates = get_all_templates_with_names(self.db_path)
                        # date 基準の template は topmost 基準の raw に照合できないため、
                        # layout matching の候補から除外する（Issue #40, 案B 粒度2）。
                        # これにより name マッチング失敗時の layout fallback でも
                        # date/topmost の誤上書きを防ぐ。
                        topmost_templates = [
                            t for t in all_templates if (t.get("coord_basis") or "topmost") == "topmost"
                        ]
                        matched = match_template_by_layout(
                            ocr_entries,
                            topmost_templates,
                            proximity_threshold=DEFAULT_PROXIMITY_THRESHOLD,
                        )
                        if matched:
                            template = matched
                            matched_clinic_name = matched["clinic_name"]
                            logger.info(
                                "Template matched by layout: " "'%s' → '%s'",
                                clinic_name,
                                matched_clinic_name,
                            )
                except Exception as e:
                    logger.warning("Layout matching failed: %s", e)

            # テンプレート適用
            if template and matched_clinic_name:
                coord_basis = template.get("coord_basis") or "topmost"
                # 移行済み（date 基準）の template は topmost 基準の raw に照合できないため、
                # 座標ベースのフィールド上書きをスキップする（Issue #40, 案B 粒度1）。
                # 誤上書き防止が目的。値はテキスト抽出（LLM）にフォールバック。
                if coord_basis != "date":
                    coords = template.get("coords_corrections")
                    if coords:
                        ocr_entries = self.get_ocr_entries(ocr_json)
                        if ocr_entries:
                            proximity_texts = search_fields_by_proximity(
                                ocr_entries,
                                coords,
                                threshold=DEFAULT_PROXIMITY_THRESHOLD,
                            )
                            for field_name, concat_text in proximity_texts.items():
                                if concat_text and field_name in extracted:
                                    extracted[field_name] = concat_text

                # 正しいクリニック名で上書き（後続の get_or_create_clinic が正しい既存クリニックを参照するため）
                # は coord_basis に関係なく常に実行
                if matched_clinic_name != clinic_name:
                    extracted["clinic"] = matched_clinic_name
            else:
                # いずれもマッチなし → 新規クリニック作成（従来動作）
                get_or_create_clinic(self.db_path, clinic_name)

        except Exception as e:
            logger.error("Template proximity correction failed: %s", e)
        return extracted


class DataNormalizationService:
    """Responsible for normalizing extracted data."""

    def normalize(self, extracted: Dict[str, Any], ocr_json: Dict[str, Any]) -> Dict[str, Any]:
        return normalize_extracted(extracted, ocr_json)


class ReceiptRepository:
    """Responsible for persisting receipt data to the database."""

    def __init__(self, db_path: Optional[Path | str] = None):
        self.db_path = db_path if isinstance(db_path, Path) else Path(db_path) if db_path else None

    def save(
        self,
        receipt_id: str,
        source_path: Path,
        ocr_json: Dict[str, Any],
        structured: Dict[str, Any],
        clinic_id: Optional[str],
    ) -> None:
        if not self.db_path:
            return

        insert_receipt(
            db_path=self.db_path,
            receipt_id=receipt_id,
            source_path=str(source_path),
            ocr_json=ocr_json,
            normalized_json=structured,
            clinic_id=clinic_id,
        )


class OutputWriter:
    """Responsible for writing structured data to files."""

    def write(self, output_dir: Path, input_path: Path, structured: Dict[str, Any]) -> None:
        raw_stem = input_path.stem
        if raw_stem.endswith("-raw_data.preprocessed"):
            base_name = raw_stem[: -len("-raw_data.preprocessed")]
        elif raw_stem.endswith("-raw_data"):
            base_name = raw_stem[: -len("-raw_data")]
        else:
            base_name = raw_stem

        out_path = output_dir / f"{base_name}-structured_data.json"
        write_json_atomic(out_path, structured)


class ReceiptProcessingService:
    """Orchestrator for the receipt processing workflow."""

    def __init__(
        self,
        extractor: ExtractionService,
        normalizer: DataNormalizationService,
        repository: ReceiptRepository,
        writer: OutputWriter,
        loader: OCRResultLoader,
        reference_checker: Optional[TemplateHistoryReferenceCheckerProtocol] = None,
    ):
        self.extractor = extractor
        self.normalizer = normalizer
        self.repository = repository
        self.writer = writer
        self.loader = loader
        self.reference_checker = reference_checker

    def process(self, input_path: Path | str, output_dir: Path | str) -> Optional[Dict[str, Any]]:
        input_path = Path(input_path)
        output_dir = Path(output_dir)

        # 1. Load
        try:
            ocr_json = self.loader.load(input_path)
        except Exception as e:
            append_error(output_dir, str(input_path), str(e), "read_input", {})
            return None

        # 2. Extract
        try:
            extracted = self.extractor.extract(ocr_json)
        except Exception as e:
            append_error(output_dir, str(input_path), str(e), "llm_extract", {})
            extracted = {"name": None, "clinic": None, "amount": None, "date": None}

        # 3. Normalize
        try:
            structured = self.normalizer.normalize(extracted, ocr_json)
        except Exception as e:
            append_error(output_dir, str(input_path), str(e), "normalization", {"extracted": extracted})
            structured = extracted

        # 3.5 template_history 参照判定（Issue #64）
        # 表示のみ。DB パスなし、異常なし、クリニック/履歴不一致の場合は何もしない。
        try:
            checker = self.reference_checker
            if checker is None:
                from app.services.template_history_reference import TemplateHistoryReferenceChecker

                checker = TemplateHistoryReferenceChecker()
            checker.check(ocr_json, structured, self.repository.db_path)
        except Exception:
            logger.exception("template_history reference check failed for %s", input_path)

        # 4. Write Output
        try:
            self.writer.write(output_dir, input_path, structured)
        except Exception as e:
            append_error(output_dir, str(input_path), str(e), "write_output", {"structured": structured})
            return None

        # 5. Persist
        try:
            clinic_name = structured.get("clinic")
            clinic_id = None
            if clinic_name:
                clinic_name = str(clinic_name).strip()
                if clinic_name and self.repository.db_path:
                    clinic_id = get_or_create_clinic(self.repository.db_path, clinic_name)

            receipt_id = str(uuid.uuid4())
            self.repository.save(receipt_id, input_path, ocr_json, structured, clinic_id)
        except Exception as e:
            append_error(
                output_dir,
                str(input_path),
                f"DB persistence failed: {e}",
                "db_persistence",
                {"structured": structured},
            )

        return structured


def process_input_json(
    input_path: Path | str,
    model: str = "mock",
    output_dir: Path | str = "output_json",
    db_path: Optional[Path | str] = None,
) -> Optional[Dict[str, Any]]:
    """Legacy entry point for backward compatibility."""
    extractor = ExtractionService(model, db_path)
    normalizer = DataNormalizationService()
    repository = ReceiptRepository(db_path)
    writer = OutputWriter()
    loader = OCRResultLoader()

    service = ReceiptProcessingService(
        extractor=extractor, normalizer=normalizer, repository=repository, writer=writer, loader=loader
    )
    return service.process(input_path, output_dir)


def _box_center(box: List[List[int]]) -> Optional[Tuple[float, float]]:
    """4 点 box の中心（box[0] と box[2] の中点）。coord_search と同じ基準。"""
    if not box or len(box) < 2:
        return None
    try:
        return ((box[0][0] + box[2][0]) / 2.0, (box[0][1] + box[2][1]) / 2.0)
    except (IndexError, TypeError):
        return None


def select_clinic_by_template(
    candidates: List[Dict[str, Any]],
    db_path: Path,
    proximity_threshold: float = DEFAULT_PROXIMITY_THRESHOLD,
) -> Optional[Dict[str, Any]]:
    """OCR 順 clinic 候補のうち、DB テンプレート coords_corrections['clinic'] と
    近接（中心距離 <= threshold）する初めの候補を選ぶ (Issue #65, 案D/案A)。

    - テンプレートを持たない候補はスキップする（案A）。
    - date 基準テンプレートは topmost の raw と照合不可のためスキップする（#40 と同様）。
    - 全候補が不採用のときは None を返し、呼び出し側で最初の候補にフォールバックする。

    Args:
        candidates: extract_clinic_candidates の返り値（OCR 順の name+box）。
        db_path: DB パス。
        proximity_threshold: 近接判定の中心距離（px）。

    Returns:
        {'name', 'clinic', 'template'}。該当なしなら None。
    """
    if not candidates or db_path is None:
        return None
    clinics = get_all_clinics(db_path)
    for cand in candidates:
        name = cand["name"]
        clinic = get_clinic_by_name(db_path, name)
        if clinic is None:
            clinic = find_clinic_by_text_similarity(name, clinics)
        if clinic is None:
            continue  # DB データなし → スキップ（案A）
        template = get_latest_template_by_clinic(db_path, clinic["id"])
        if not template:
            continue
        if (template.get("coord_basis") or "topmost") != "topmost":
            continue  # date 基準は照合不可
        coords = template.get("coords_corrections") or {}
        clinic_box = coords.get("clinic")
        cand_box = cand.get("box")
        if clinic_box is None or cand_box is None:
            continue
        t_center = _box_center(clinic_box)
        c_center = _box_center(cand_box)
        if t_center is None or c_center is None:
            continue
        if math.dist(t_center, c_center) <= proximity_threshold + PROXIMITY_EPSILON:
            return {"name": name, "clinic": clinic, "template": template}
    return None
