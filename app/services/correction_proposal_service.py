"""template_history 由来の補正提案サービス（Issue #75）。

CLI / Web が共有する: ①補正結果の計算（raw OCR + structured + history coords の差分）、
②承認判定（履歴/対象/topmost/差分の各ガード）、③承認反映（原子的 DB 更新 + structured data 更新）。
scope は DB 反映境界まで。CLI/Web UI の対話・HTTP は親 Issue #74 で実装する。

ADR 001 に従い座標基準は topmost/leftmost を正とし、coord_basis が topmost と
確認できない場合（'date' または不明）は補正提案を作らず反映もしない。
date/topmost 変換は行わない。
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

from app.coord_search import VALUE_READ_PROXIMITY, search_fields_by_proximity
from app.normalization import normalize_text, parse_amount

LOG = logging.getLogger("correction_proposal_service")

# 注入関数の型
DiffCheck = Callable[..., Optional[Mapping[str, Any]]]
HistoryLoader = Callable[[Any, str], Optional[Mapping[str, Any]]]
BasisLoader = Callable[[Any, str], Optional[str]]
ClinicLookup = Callable[[Any, str], Optional[str]]


class CorrectionProposalService:
    """補正計算・承認判定・DB 反映の共通サービス。"""

    def __init__(
        self,
        df_check: Optional[DiffCheck] = None,
        db_load_history: Optional[HistoryLoader] = None,
        db_load_basis: Optional[BasisLoader] = None,
        db_clinic_lookup: Optional[ClinicLookup] = None,
        log: Optional[Callable[[str], None]] = None,
    ) -> None:
        """参照先・判定関数を注入可能にし、単体テストで DB/OCR を起動せず検証できる。

        Args:
            df_check: #64 の異常判定 + 履歴参照を返す callable（既定は
                TemplateHistoryReferenceChecker.check。入力: ocr_entries, structured, db_path。
                異常なし・対象不一致・履歴なしの場合は None を返す）。
            db_load_history: clinic_id から最新 template_history を取得（テスト注入用）。
            db_load_basis: clinic_id から最新テンプレの coord_basis を取得（テスト注入用）。
            db_clinic_lookup: クリニック名から ID を取得（テスト注入用。read-only）。
            log: ログ用コールバック。
        """
        if df_check is None:
            from app.services.template_history_reference import TemplateHistoryReferenceChecker

            df_check = TemplateHistoryReferenceChecker(log=log).check
        self._df_check = df_check
        self._db_load_history = db_load_history
        self._db_load_basis = db_load_basis
        self._db_clinic_lookup = db_clinic_lookup
        self._log = log or LOG.info

    # ── 1. 補正計算（純関数） ────────────────────────────────
    def compute_corrections(
        self,
        ocr_entries: Sequence[dict[str, Any]],
        structured: Mapping[str, Any],
        history: Mapping[str, Any],
    ) -> dict[str, dict[str, Any]]:
        """履歴 coords で読んだ補正後値を現 structured 値と比較し、差分のあるフィールドだけ返す。

        ``history['coords_corrections']`` の name / amount box を OCR entries に
        :func:`search_fields_by_proximity`（READ 系閾値 ``VALUE_READ_PROXIMITY``=50）で
        適用して補正後値を得る。name は ``normalize_text``、amount は ``parse_amount``
        で正規化して現値と比較し、異なるもののみ
        ``{"field": {"before": 現値, "after": 補正後値}}`` として返す。
        履歴 coords に box が無いフィールド・近傍読取で値が得られないフィールド・
        差分なしの場合は空 dict を返す。

        Args:
            ocr_entries: OCR エントリ一覧（text / confidence / box を含む）。
            structured: 現 structured data（name / amount 等）。
            history: template_history 行（coords_corrections を含む）。

        Returns:
            差分のあるフィールドの補正案 dict。差分なしなら空 dict。
        """
        coords = history.get("coords_corrections") or {}
        if not isinstance(coords, Mapping):
            return {}
        field_box_map = {f: coords.get(f) for f in ("name", "amount") if coords.get(f) is not None}
        if not field_box_map:
            return {}
        extracted = search_fields_by_proximity(list(ocr_entries), field_box_map, threshold=VALUE_READ_PROXIMITY)

        corrections: dict[str, dict[str, Any]] = {}

        # name: normalize_text で正規化して比較（after は OCR テキスト str）。
        if extracted.get("name"):
            after = str(extracted["name"])
            current_name = str(structured.get("name") or "")
            if normalize_text(after) != normalize_text(current_name):
                corrections["name"] = {"before": structured.get("name"), "after": after}

        # amount: parse_amount で数値比較（after は数値 int。パース不能なら提案しない）。
        if extracted.get("amount"):
            after_text = str(extracted["amount"])
            after_num = parse_amount(after_text)
            if after_num is not None:
                current_amount = structured.get("amount")
                current_num = parse_amount(str(current_amount)) if current_amount else None
                if current_num != after_num:
                    corrections["amount"] = {"before": current_amount, "after": after_num}

        return corrections

    # ── 2. 承認判定 ────────────────────────────────
    def _resolve_clinic_id(self, db_path: Any, clinic_name: str) -> Optional[str]:
        """clinic 名から ID を取得する（read-only。INSERT はしない）。"""
        if self._db_clinic_lookup:
            return self._db_clinic_lookup(db_path, clinic_name)
        from app.db import get_clinic_by_name

        row = get_clinic_by_name(db_path, clinic_name)
        return str(row["id"]) if row else None

    def _load_basis(self, db_path: Any, clinic_id: str) -> Optional[str]:
        """clinic の最新テンプレ coord_basis を返す。テンプレ未学習なら None。"""
        if self._db_load_basis:
            return self._db_load_basis(db_path, clinic_id)
        from app.db import get_latest_template_by_clinic

        tpl = get_latest_template_by_clinic(db_path, clinic_id)
        return (tpl or {}).get("coord_basis")

    def _load_history(self, db_path: Any, clinic_id: str) -> Optional[Mapping[str, Any]]:
        """clinic_id から最新 template_history を返す（read-only）。

        UI 層（親 Issue #74）やテストからの利用を想定した DI シーム。
        build_proposal の履歴は既定で df_check（#64 check 相当）の戻り値を使う。
        """
        if self._db_load_history:
            return self._db_load_history(db_path, clinic_id)
        from app.db import get_latest_template_history_by_clinic

        return get_latest_template_history_by_clinic(db_path, clinic_id)

    def build_proposal(
        self,
        ocr_entries: Sequence[dict[str, Any]],
        structured: Mapping[str, Any],
        db_path: Any,
    ) -> Optional[dict[str, Any]]:
        """#64 判定 → topmost ガード → 差分計算まで通し、補正候補を返す。

        異常なし・履歴なし・クリニック不一致・topmost でない（'date' または不明）・
        差分なしのいずれかで None。DB は書き換えない。clinic 名→ID は read-only で
        解決し、クリニックを INSERT しない。ADR 001 に従い date/topmost 変換はしない。

        Args:
            ocr_entries: OCR エントリ一覧（text / confidence / box を含む）。
            structured: 現 structured data（clinic 名を含む）。
            db_path: SQLite パス。None なら判定を行わない。

        Returns:
            補正提案 dict（clinic / clinic_id / history / corrections /
            approved_coords）。条件不一致なら None。
        """
        if db_path is None or not structured:
            return None
        history = self._df_check(ocr_entries, structured, db_path)
        if history is None:
            return None
        clinic_name = str(structured.get("clinic") or "").strip()
        if not clinic_name:
            return None
        clinic_id = self._resolve_clinic_id(db_path, clinic_name)
        if clinic_id is None:
            return None
        basis = self._load_basis(db_path, clinic_id)
        # build 側は topmost 明示のみ通す（None=不明も安全側に弾く）。
        # db 側 apply_approved_correction は (coord_basis or "topmost") で扱う非対称は意図的。
        if basis != "topmost":
            return None
        corrections = self.compute_corrections(ocr_entries, structured, history)
        if not corrections:
            return None
        coords = history.get("coords_corrections")
        approved_coords = dict(coords) if isinstance(coords, Mapping) else {}
        return {
            "clinic": clinic_name,
            "clinic_id": clinic_id,
            "history": dict(history),
            "corrections": corrections,
            "approved_coords": approved_coords,
        }

    # ── 3. 承認反映 ────────────────────────────────
    def approve(self, proposal: Optional[Mapping[str, Any]], db_path: Any) -> bool:
        """承認済み proposal を DB へ原子的に反映し、structured data を更新する。

        反映対象は ①templates.coords_corrections（+ 履歴スナップショット、
        apply_approved_correction の単一トランザクション・topmost ガード）と
        ②承認した受信レシートの structured data（diff フィールドの補正後値）の両方。
        ②は既存の receipt 更新経路を使う（add_correction で receipts.normalized_json /
        corrections 行、ファイルは write_json_atomic）。process_input_json は
        再実行しない（receipt 二重登録禁止）。

        proposal に receipt_id / structured_data_path が無い、または receipt 行・
        structured ファイルが存在しない場合は何も反映しない（False）。
        apply_approved_correction が False（テンプレ無し / 非 topmost）のときも
        structured data を更新しない（両者は連動）。

        Args:
            proposal: build_proposal の戻り値（UI 層が receipt_id と
                structured_data_path を設定して承認する）。
            db_path: SQLite パス。

        Returns:
            反映成功なら True。proposal 無効・対象欠落・ガード拒否なら False。
        """
        if not proposal:
            return False
        clinic_id = proposal.get("clinic_id")
        approved_coords = proposal.get("approved_coords")
        corrections = proposal.get("corrections") or {}
        receipt_id = proposal.get("receipt_id")
        structured_path = proposal.get("structured_data_path")
        if not clinic_id or not approved_coords:
            return False
        # 承認対象の受信レシート（反映対象②）が特定できなければ no-op。
        if not receipt_id or not structured_path:
            self._log(f"[correction_proposal] approve skipped: receipt_id / structured_data_path missing")
            return False

        from app.db import add_correction, apply_approved_correction, get_receipt

        # 事前検証: receipt 行と structured ファイルの存在（部分反映を避ける）。
        if get_receipt(db_path, str(receipt_id)) is None:
            self._log(f"[correction_proposal] approve skipped: receipt not found: {receipt_id}")
            return False
        if not Path(structured_path).is_file():
            self._log(f"[correction_proposal] approve skipped: structured file missing: {structured_path}")
            return False

        applied = apply_approved_correction(
            db_path,
            str(clinic_id),
            approved_coords,
            changed_fields=list(corrections.keys()),
            history_reason="template_history_approval",
            receipt_id=str(receipt_id),
        )
        if not applied:
            # テンプレ未学習 / 非 topmost → 反映しない（structured data も更新しない）。
            return False

        # ② 受信レシートの structured data を補正後値へ更新（既存経路）。
        for field, diff in corrections.items():
            before = diff.get("before")
            after = diff.get("after")
            add_correction(
                db_path,
                str(receipt_id),
                field,
                old_value=None if before is None else str(before),
                new_value=None if after is None else str(after),
            )
        if not _apply_structured_file(structured_path, corrections):
            # DB は更新済み。ファイル反映の失敗は警告のみ（best-effort）。
            self._log(f"[correction_proposal] structured file update failed: {structured_path}")
        return True


def _apply_structured_file(structured_path: Any, corrections: Mapping[str, Mapping[str, Any]]) -> bool:
    """既存 structured JSON を読み、diff フィールドを補正後値へ置換して原子書き込みする。

    ファイルが存在しない・読めない場合は例外を投げずに False を返す（approve は
    存在を事前検証しており、これは防御的な吸収）。corrections に無いフィールドは
    変更しない。補正後値（after）は native 型のまま書き込む（structured ファイルの
    型規約 — name=str / amount=int — を維持する）。

    Args:
        structured_path: structured data ファイル（*-structured_data.json）パス。
        corrections: 補正提案（{"field": {"before": …, "after": …}}）。

    Returns:
        ファイル更新に成功したら True。それ以外は False。
    """
    path = Path(structured_path)
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as exc:
        LOG.warning("Failed to read structured file %s: %s", path, exc)
        return False
    if not isinstance(data, dict):
        LOG.warning("Structured file is not a JSON object: %s", path)
        return False
    for field, diff in corrections.items():
        data[field] = diff.get("after")
    try:
        from app.output import write_json_atomic

        write_json_atomic(path, data)
    except OSError as exc:
        LOG.warning("Failed to write structured file %s: %s", path, exc)
        return False
    return True
