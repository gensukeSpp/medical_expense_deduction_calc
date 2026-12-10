"""template_history 補正の CLI 承認 UI（Issue #77）。

Issue #75 の共有サービス（CorrectionProposalService）を CLI の処理経路から利用し、
補正候補（差分のある name / amount）を対話 UI で表示・明示承認する。拒否・キャンセル・
非対話環境では自動承認・DB 更新をせず、通常の処理を継続する（#74 CLI 要件 / #77 スコープ）。

判定・反映は全て CorrectionProposalService に委譲し、CLI 側で DB を直接更新しない。
座標基準は ADR 001 に従い topmost/leftmost を正とし、date 基準や date/topmost 変換は扱わない。
Web 経路（WatchController -> watcher.scan_and_process）は on_processed を渡さないため、
この承認 UI は発火しない。
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Any, Callable, Literal, Mapping, Optional, Sequence

LOG = logging.getLogger("cli_approval")

# 承認フローの実行結果ステータス
CliApprovalStatus = Literal[
    "no_proposal", "skipped_non_interactive", "rejected", "cancelled", "approved", "approve_failed"
]

Asker = Callable[[str], Optional[bool]]
Display = Callable[[str], None]
CanPrompt = Callable[[], bool]


def _default_can_prompt() -> bool:
    """stdin が TTY の場合のみ対話可能と判定する（非対話では確認を出さない）。"""
    try:
        return bool(sys.stdin.isatty())
    except Exception:
        return False


def _default_asker(question: str) -> Optional[bool]:
    """questionary.confirm で yes/no を聞く。既定は「いいえ」（安全側）。中断は None。"""
    import questionary

    try:
        return questionary.confirm(question, default=False).ask()
    except (KeyboardInterrupt, EOFError):
        return None


def _default_display(message: str) -> None:
    print(message)


def _resolve_receipt_id(db_path: Any, canonical_raw_path: Path) -> Optional[str]:
    """canonical raw パスから receipt を特定する（read-only。INSERT しない）。

    前処理あり経路（#72 昇格）では receipt 行の source_path が -raw_data.preprocessed.json の
    まま残るため、正規名での検索に失敗した場合は preprocessed 名でも再試行する。

    Args:
        db_path: SQLite パス。
        canonical_raw_path: 正規名 {stem}_{mtime}-raw_data.json パス。

    Returns:
        receipt id（str）、見つからなければ None。
    """
    from app.db import get_receipt_by_source_path

    for candidate in (
        str(canonical_raw_path),
        str(canonical_raw_path).replace("-raw_data.json", "-raw_data.preprocessed.json"),
    ):
        row = get_receipt_by_source_path(db_path, candidate)
        if row:
            return str(row["id"])
    return None


def run_cli_approval(
    ocr_entries: Sequence[dict[str, Any]],
    structured: Mapping[str, Any],
    db_path: Any,
    structured_data_path: Path,
    receipt_id: Optional[str] = None,
    *,
    asker: Optional[Asker] = None,
    display: Optional[Display] = None,
    can_prompt: Optional[CanPrompt] = None,
    service: Any = None,
) -> CliApprovalStatus:
    """補正案の表示・承認確認・反映を一気通貫で行う（CLI 承認 UI 本体）。

    Args:
        ocr_entries: OCR エントリ一覧（text / confidence / box を含む）。
        structured: 現 structured data（clinic / name / amount）。
        db_path: SQLite パス。None なら何もしない。
        structured_data_path: 承認時に反映する *-structured_data.json のパス。
        receipt_id: 承認対象レシートの id。None なら何もしない。
        asker: 「承認するか」を bool|None で返す callable（None=中断）。既定は questionary。
        display: 差分表示用 callable。既定は print。
        can_prompt: 対話可能かの判定 callable。既定は sys.stdin.isatty()。
        service: CorrectionProposalService 相当（build_proposal / approve）。既定は新規生成。

    Returns:
        ステータス文字列（approved / rejected / cancelled / no_proposal /
        skipped_non_interactive / approve_failed）。
    """
    ask = asker or _default_asker
    show = display or _default_display
    promptable = can_prompt or _default_can_prompt
    svc = service
    if svc is None:
        from app.services.correction_proposal_service import CorrectionProposalService

        svc = CorrectionProposalService()

    if db_path is None or not structured or not receipt_id:
        return "no_proposal"

    proposal = svc.build_proposal(ocr_entries, structured, db_path)
    if proposal is None:
        return "no_proposal"

    proposal["receipt_id"] = str(receipt_id)
    proposal["structured_data_path"] = str(structured_data_path)

    corrections = proposal.get("corrections") or {}
    if not corrections:
        return "no_proposal"

    # 非対話環境（パイプ・cron・テスト等）では表示もプロンプトも行わず継続する。
    if not promptable():
        LOG.info("[cli_approval] non-interactive; skip approval (no DB change)")
        return "skipped_non_interactive"

    lines = [f"=== 補正案（template_history）: {proposal.get('clinic')} ==="]
    for field, diff in corrections.items():
        lines.append(f"  {field}: {diff.get('before')!r} -> {diff.get('after')!r}")
    for line in lines:
        show(line)

    answer = ask("上記の補正を反映しますか？")
    if answer is None:
        LOG.info("[cli_approval] cancelled by user; no DB change")
        return "cancelled"
    if not answer:
        LOG.info("[cli_approval] rejected by user; no DB change")
        return "rejected"

    if svc.approve(proposal, db_path):
        LOG.info("[cli_approval] approved and applied: %s", proposal.get("clinic"))
        return "approved"
    # approve=False は「DB は更新済みだが structured ファイル反映失敗」の可能性を含む。
    LOG.warning("[cli_approval] approve returned False (possible partial: DB updated, file failed)")
    return "approve_failed"
