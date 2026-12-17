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
BasisLoader = Callable[[Any, str], Optional[str]]
ClinicLookup = Callable[[Any, str], Optional[str]]

# [PR80-P2-1] 承認反映の outcome（apply_approval の戻り値。bool の二重意味を解体する）
APPROVAL_APPLIED = "applied"  # DB + structured ファイルとも反映済み
APPROVAL_NOT_APPLIED = "not_applied"  # 事前検証失敗・ガード拒否（DB 不変）
APPROVAL_DB_APPLIED_FILE_FAILED = "db_applied_file_failed"  # DB 承認済み・structured ファイル書込失敗


class CorrectionProposalService:
    """補正計算・承認判定・DB 反映の共通サービス。"""

    def __init__(
        self,
        df_check: Optional[DiffCheck] = None,
        db_load_basis: Optional[BasisLoader] = None,
        db_clinic_lookup: Optional[ClinicLookup] = None,
        log: Optional[Callable[[str], None]] = None,
    ) -> None:
        """参照先・判定関数を注入可能にし、単体テストで DB/OCR を起動せず検証できる。

        Args:
            df_check: #64 の異常判定 + 履歴参照を返す callable（既定は
                TemplateHistoryReferenceChecker.check。入力: ocr_entries, structured, db_path。
                異常なし・対象不一致・履歴なしの場合は None を返す）。
            db_load_basis: clinic_id から最新テンプレの coord_basis を取得（テスト注入用）。
            db_clinic_lookup: クリニック名から ID を取得（テスト注入用。read-only）。
            log: ログ用コールバック。
        """
        if df_check is None:
            from app.services.template_history_reference import TemplateHistoryReferenceChecker

            df_check = TemplateHistoryReferenceChecker(log=log).check
        self._df_check = df_check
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
            # 履歴 coords が想定外の型（例: JSON 文字列のまま）は無言で差分なし扱いにせず通知する
            # （PR #76 レビュー [中-5]。通常は get_latest_template_history_by_clinic が decode 済み dict を返す）。
            LOG.debug("compute_corrections: coords_corrections is not a Mapping: %r", type(coords).__name__)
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
        # db 側 apply_approved_correction も同様に None を topmost 扱いしない（PR #76 [高-2]）。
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
    def apply_approval(self, proposal: Optional[Mapping[str, Any]], db_path: Any) -> str:
        """承認済み proposal を DB へ原子的に反映し、structured data を更新する（outcome 付き）。

        反映対象は ①templates.coords_corrections（+ 履歴スナップショット）と
        ②承認した受信レシートの structured data（diff フィールドの補正後値）の両方。
        ① と ② は単一トランザクション（apply_approved_correction_with_receipt）で適用し、
        **部分反映を防ぐ**（PR #76 レビュー [高-3]。templates 更新が受けられなければ
        structured も更新されない）。③structured_data.json ファイル反映は DB 外のため
        別ステップとし、失敗を outcome で区別する（PR #80 review [P2]#1）。
        process_input_json は再実行しない（receipt 二重登録禁止）。

        proposal に receipt_id / structured_data_path が無い、または receipt 行・
        structured ファイルが存在しない場合は何も反映しない（APPROVAL_NOT_APPLIED）。

        Tx が True を返す場合は「DB 承認済み」を意味する。PR #80 の重複防止ガード
        （apply_approved_correction_with_receipt 内の Tx 内マーカー照会）により、
        部分反映後の再試行でも「既に承認済み」ケースは DB を再実行せず True になる
        （= ファイル修復のみ試行され、DB 行数は増えない）。

        Args:
            proposal: build_proposal の戻り値（UI 層が receipt_id と
                structured_data_path を設定して承認する）。
            db_path: SQLite パス。

        Returns:
            APPROVAL_APPLIED: DB + structured ファイルとも反映済み。
            APPROVAL_NOT_APPLIED: proposal 無効・対象欠落・ガード拒否（DB 不変）。
            APPROVAL_DB_APPLIED_FILE_FAILED: DB は承認済みだが structured ファイル書込失敗
                （再試行はファイル修復のみ。DB の重複反映なし）。
        """
        if not proposal:
            return APPROVAL_NOT_APPLIED
        clinic_id = proposal.get("clinic_id")
        approved_coords = proposal.get("approved_coords")
        corrections = proposal.get("corrections") or {}
        receipt_id = proposal.get("receipt_id")
        structured_path = proposal.get("structured_data_path")
        if not clinic_id or not approved_coords:
            return APPROVAL_NOT_APPLIED
        # 承認対象の受信レシート（反映対象②）が特定できなければ no-op。
        if not receipt_id or not structured_path:
            self._log("[correction_proposal] approve skipped: receipt_id / structured_data_path missing")
            return APPROVAL_NOT_APPLIED

        from app.db import apply_approved_correction_with_receipt, get_receipt

        # 事前検証: receipt 行と structured ファイルの存在（部分反映を避ける）。
        if get_receipt(db_path, str(receipt_id)) is None:
            self._log(f"[correction_proposal] approve skipped: receipt not found: {receipt_id}")
            return APPROVAL_NOT_APPLIED
        if not Path(structured_path).is_file():
            self._log(f"[correction_proposal] approve skipped: structured file missing: {structured_path}")
            return APPROVAL_NOT_APPLIED

        # ①templates 更新 + ②receipts 更新 を単一トランザクションで適用。
        # ② 適用時のエラーは同一 Tx により ① も巻き戻る（apply_approved_correction_with_receipt が
        # ValueError を伝播させる。呼び出し側で値を反映しない安全側にする）。
        applied = apply_approved_correction_with_receipt(
            db_path,
            str(clinic_id),
            approved_coords,
            changed_fields=list(corrections.keys()),
            history_reason="template_history_approval",
            receipt_id=str(receipt_id),
            structured_updates=dict(corrections),
        )
        if not applied:
            # テンプレ未学習 / 非 topmost → 反映しない（structured data も更新しない）。
            return APPROVAL_NOT_APPLIED

        # ③ structured_data.json ファイル反映（DB 外・別ステップ）。失敗を outcome で区別する。
        if not _apply_structured_file(structured_path, corrections):
            # DB（templates / receipts）は既に commit 済み。部分反映を outcome で明示する。
            self._log(f"[correction_proposal] approve: DB updated but structured file failed: {structured_path}")
            return APPROVAL_DB_APPLIED_FILE_FAILED
        return APPROVAL_APPLIED

    def approve(self, proposal: Optional[Mapping[str, Any]], db_path: Any) -> bool:
        """承認反映の bool 互換ラッパー（CLI #77 等）。詳細は apply_approval の outcome 参照。

        Returns:
            反映成功（APPROVAL_APPLIED）なら True。それ以外は False。
            「未反映」と「DB 反映済み・ファイル未反映」の区別は apply_approval を使う。
        """
        return self.apply_approval(proposal, db_path) == APPROVAL_APPLIED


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
