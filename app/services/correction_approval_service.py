"""template_history 補正の Web 承認 UI / API（Issue #79）。

Web 層のオーケストレーター（SRP）。補正計算・承認判定・DB 反映は共有
CorrectionProposalService（#75）に全て委譲し、本サービスは
「ファイル読込 / receipt_id 解決 / proposal への receipt_id・structured_data_path 付与 /
HTTP マップ用の結果・ドメイン例外の返却」のみを行う。

- build_for_receipt / list_pending_proposals: read-only（DB 書き換えない）。
- approve: file_stem から proposal を再構築してから共有 approve を呼ぶ
  （templates + structured data + 履歴スナップショットを単一 Tx）。
  proposal 本体はクライアントから受け取らない（改ざん防止）。
- reject: 共有 approve を呼ばない（DB 不変）。in-memory 記録（Q3=A）でカードを非表示にする。

ADR 001 に従い座標基準は topmost/leftmost を正とする。非 topmost（'date' / 不明）は
共有サービスの build_proposal が拒否するため、Web 層では追加ガードを設けない。
file_stem は呼び出し側（route）での検証を前提とする（パストラバーサル防止は
server.py の _is_safe_file_stem を参照）。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Optional

LOG = logging.getLogger("correction_approval_service")

# 拒否記録（Q3=A: in-memory）。キーは file_stem。プロセス内のみ（restart で消える）。
_REJECTED: set[str] = set()


def reset_rejections() -> None:
    """拒否記録を空にする。テスト分離用。"""
    _REJECTED.clear()


class CorrectionServiceUnavailable(RuntimeError):
    """DB 未選択 / 補正サービス利用不可（→ HTTP 503）。"""


class ProposalNotFoundError(ValueError):
    """補正候補なし / 不正なクリニック・履歴参照 / receipt 解決不可（→ HTTP 404）。"""


class CorrectionConflictError(RuntimeError):
    """承認時の反映失敗（テンプレ未学習・非 topmost・ファイル書込失敗等）（→ HTTP 409）。"""


class CorrectionPartialApplyError(CorrectionConflictError):
    """DB は承認済みだが structured ファイル書込失敗（→ HTTP 409・detail で部分反映を明示）。

    [PR80-P2-1] 再承認しても DB を重複させない（Tx 内マーカーガード）。
    再試行は structured ファイル修復のみを試行する。
    CorrectionConflictError のサブクラスのため、route の既存 409 マップがそのまま効く。
    """


class CorrectionApprovalService:
    """Web 補正承認オーケストレーター。計算・反映は共有サービス（#75）に委譲する。"""

    def __init__(self, output_dir: Any, db_path: Any, *, proposal_service: Any = None) -> None:
        """Args:
        output_dir: structured_data.json / raw_data.json が置かれるディレクトリ。
        db_path: SQLite パス。None なら補正案は作れない（read 系は空・approve は 503 例外）。
        proposal_service: 共有 CorrectionProposalService 相当（テスト注入用。既定は実物）。
        """
        self.output_dir = Path(output_dir)
        self.db_path = db_path
        self._proposal_service = proposal_service

    def _proposal(self) -> Any:
        if self._proposal_service is None:
            from app.services.correction_proposal_service import CorrectionProposalService

            self._proposal_service = CorrectionProposalService()
        return self._proposal_service

    def _resolve_receipt_id(self, canonical_raw_path: Path) -> Optional[str]:
        """receipt 解決: 正規名 → preprocessed 名フォールバック（#77 _resolve_receipt_id と同論理）。

        前処理あり経路（#72 昇格）では receipt 行の source_path が
        -raw_data.preprocessed.json のまま残るため、正規名での検索に失敗したら
        preprocessed 名でも再試行する。read-only（INSERT しない）。
        """
        from app.db import get_receipt_by_source_path

        for candidate in (
            str(canonical_raw_path),
            str(canonical_raw_path).replace("-raw_data.json", "-raw_data.preprocessed.json"),
        ):
            row = get_receipt_by_source_path(self.db_path, candidate)
            if row:
                return str(row["id"])
        return None

    def _build(self, file_stem: str, structured: dict) -> Optional[dict]:
        """file_stem + 既読 structured から proposal を構築する（read-only）。"""
        if self.db_path is None:
            return None
        from app.input import read_json
        from app.structural_parser import ExtractionService

        raw_path = self.output_dir / f"{file_stem}-raw_data.json"
        structured_path = self.output_dir / f"{file_stem}-structured_data.json"
        if not raw_path.is_file():
            return None
        receipt_id = self._resolve_receipt_id(raw_path)
        if receipt_id is None:
            return None
        try:
            ocr_entries = ExtractionService.get_ocr_entries(read_json(raw_path))
        except Exception:
            LOG.warning("Failed to load raw for %s", file_stem)
            return None
        proposal = self._proposal().build_proposal(ocr_entries, structured, self.db_path)
        if proposal is None:
            return None
        # approve 契約（#75）: UI 層が receipt_id / structured_data_path を設定する。
        proposal["receipt_id"] = receipt_id
        proposal["structured_data_path"] = str(structured_path)
        proposal["file_stem"] = file_stem
        return proposal

    def build_for_receipt(self, file_stem: str) -> Optional[dict]:
        """file_stem → proposal（receipt_id / structured_data_path / file_stem 付与）。候補なしなら None。"""
        structured_path = self.output_dir / f"{file_stem}-structured_data.json"
        if not structured_path.is_file():
            return None
        from app.input import read_json

        try:
            structured = read_json(structured_path)
        except Exception:
            LOG.warning("Failed to load structured for %s", file_stem)
            return None
        if not isinstance(structured, dict) or not structured:
            return None
        return self._build(file_stem, structured)

    def list_pending_proposals(self, month: Optional[str] = None) -> list[dict]:
        """補正案カード。描画時全保留案（Q1c=A・Web は month=None）。month は任意フィルタ、拒否記録（Q3=A）除外・DB なしは空。"""
        if self.db_path is None:
            return []
        from app.calc import month_of
        from app.input import read_json

        proposals: list[dict] = []
        for path in sorted(self.output_dir.glob("*-structured_data.json")):
            file_stem = path.stem.replace("-structured_data", "")
            if file_stem in _REJECTED:
                continue
            try:
                structured = read_json(path)
            except Exception:
                continue
            if not isinstance(structured, dict):
                continue
            if month and month_of(str(structured.get("date") or "")) != month:
                continue
            proposal = self._build(file_stem, structured)
            if proposal is not None:
                proposals.append(proposal)
        return proposals

    def approve(self, file_stem: str) -> bool:
        """明示承認: proposal を再構築してから共有 apply_approval（#75）で反映する。

        反映対象（templates.coords_corrections + 履歴スナップショット + 受信レシートの
        structured data）は共有サービス側で単一トランザクション。process_input_json は
        再実行しない（receipt 二重登録禁止・#75 契約）。

        [PR80-P2-1] 共有サービスの outcome で「未反映」と「DB 反映済み・ファイル未反映」を
        区別する。部分反映（CorrectionPartialApplyError）後の再承認は DB を重複させない
        （Tx 内マーカーガード）ため、カードは残置して修復経路とする。

        Raises:
            CorrectionServiceUnavailable: db_path 未設定（→ route は 503）。
            ProposalNotFoundError: 補正候補なし / 不正参照（→ route は 404）。
            CorrectionConflictError: 共有 apply_approval が not_applied（テンプレ未学習・
                非 topmost 等のガード拒否。DB 不変。→ route は 409）。
            CorrectionPartialApplyError: DB は更新済みだが structured ファイル書込失敗
                （→ route は 409・detail に部分反映を明示）。

        Returns:
            True（反映成功）。False は返さず例外で通知する（route が HTTP エラーにマップするため）。
        """
        if self.db_path is None:
            raise CorrectionServiceUnavailable("DB が設定されていません")
        proposal = self.build_for_receipt(file_stem)
        if proposal is None:
            raise ProposalNotFoundError(f"補正候補がありません: {file_stem}")
        from app.services.correction_proposal_service import (
            APPROVAL_APPLIED,
            APPROVAL_DB_APPLIED_FILE_FAILED,
        )

        try:
            outcome = self._proposal().apply_approval(proposal, self.db_path)
        except ValueError as exc:
            # 共有 Tx 内の ValueError（receipt 行不在など）は全体ロールバック済み。
            raise CorrectionConflictError(f"補正の反映に失敗しました: {exc}") from exc
        if outcome == APPROVAL_APPLIED:
            return True
        if outcome == APPROVAL_DB_APPLIED_FILE_FAILED:
            raise CorrectionPartialApplyError(
                "DB は更新済みですが structured ファイルの書き込みに失敗しました"
                "（再試行はファイル修復のみを行います。DB の重複反映はありません）"
            )
        raise CorrectionConflictError("補正の反映に失敗しました（テンプレ未学習 / 非 topmost 等）")

    def reject(self, file_stem: str) -> None:
        """明示拒否: 共有 approve を呼ばない（DB 不変）。in-memory 記録でカードを非表示（Q3=A）。"""
        _REJECTED.add(file_stem)
        LOG.info("[correction_approval] rejected; no DB change: %s", file_stem)
