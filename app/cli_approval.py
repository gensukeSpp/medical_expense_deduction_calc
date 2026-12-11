"""template_history 補正の CLI 承認 UI（Issue #77）。

Issue #75 の共有サービス（CorrectionProposalService）を CLI の処理経路から利用し、
補正候補（差分のある name / amount）を対話 UI で表示・明示承認する。拒否・キャンセル・
非対話環境では自動承認・DB 更新をせず、通常の処理を継続する（#74 CLI 要件 / #77 スコープ）。

判定・反映は全て CorrectionProposalService に委譲し、CLI 側で DB を直接更新しない。
座標基準は ADR 001 に従い topmost/leftmost を正とし、date 基準や date/topmost 変換は扱わない。
Web 経路（WatchController -> watcher.scan_and_process）は on_processed を渡さないため、
この承認 UI は発火しない。

同じ画像に同じ判断を二度要求しない（2026-12-10 ユーザーフィードバック）。判断（承認 / 拒否 /
キャンセル / approve_failed）はプロセス内で {stem}_{mtime}-raw_data.json パス単位に
記録し、再スキャン（polling watcher のサイクル等）では再表示せず "already_decided" で
抜ける。画像が差し替えられ（mtime 変化）た場合は新しい判断対象になる。

補正案がない画像や非対話環境でも毎サイクル build_proposal が走るのを防ぐため、
"no_proposal" / "skipped_non_interactive" の結果も {stem}_{mtime} キーで
_EVALUATED に記録する（PR #78 レビュー M3）。これにより同一バージョンの
画像に対する不要な I/O・DB 参照・ログ出力を抑制する。

承認フローの例外（build_proposal / approve / receipt 特定等）は入口
（run_cli_approval_for_image）で吸収し、"error" を返す（PR #78 レビュー M2）。
単一画像経路で処理成功後に異常終了しない、Watcher 経路で例外が scan_and_process の
except へ伝播して毎サイクル再発しないようにする。error も同一 mtime バージョンでは
_DECIDED に記録し、毎サイクルの再試行・ログ増幅を防ぐ（画像差し替え = mtime 変化で
新キーになるため恒久スキップではない）。
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Any, Callable, Literal, Mapping, Optional, Sequence

LOG = logging.getLogger("cli_approval")

# 承認フローの実行結果ステータス
CliApprovalStatus = Literal[
    "no_proposal",
    "skipped_non_interactive",
    "rejected",
    "cancelled",
    "approved",
    "approve_failed",
    "already_decided",
    "already_evaluated",
    "error",
]

Asker = Callable[[str], Optional[bool]]
Display = Callable[[str], None]
CanPrompt = Callable[[], bool]

# Issue #77（2026-12-10 ユーザーフィードバック）: プロセス内で既に判断済みの画像。
# キーは canonical raw パス（{stem}_{mtime}-raw_data.json）。同じ画像に同じ判断を
# 二度要求しない。画像の差し替え（mtime 変化）は新しいキーとなり再判断対象になる。
# 注: watchdog 経路の承認は watcher.py 側で専用ワーカー 1 本へ直列化されるため
# （PR #78 レビュー M1）、同一プロセス内の check-then-add 競合は発生しない。
_DECIDED: set[str] = set()

# 「判断済み」となるステータス
# no_proposal（補正案なし）と skipped_non_interactive（非対話）は判断ではないため記録しない。
_JUDGMENT_STATUSES = frozenset({"approved", "rejected", "cancelled", "approve_failed"})

# _DECIDED に記録するステータス。判断ステータスに加え "error" も記録する
# （PR #78 レビュー M2: 例外が毎サイクル再発してログが増幅するのを防ぐ。
# 画像の差し替え = mtime 変化で新キーになるため、恒久スキップにはならない）。
_RECORDED_STATUSES = _JUDGMENT_STATUSES | {"error"}

# _EVALUATED に記録するステータス（PR #78 レビュー M3）。
# no_proposal（補正案なし）と skipped_non_interactive（非対話）は判断ではないが、
# 同一 mtime バージョンでの再評価（build_proposal 再実行による I/O・DB 参照・ログ増幅）を防ぐ。
_EVALUATED_STATUSES = frozenset({"no_proposal", "skipped_non_interactive"})

# 「評価済み」セット: no_proposal / skipped_non_interactive を記録し、
# 同一 mtime バージョンの再評価を防ぐ（PR #78 レビュー M3）。
# キーは canonical raw パス（{stem}_{mtime}-raw_data.json）。
_EVALUATED: set[str] = set()


def reset_evaluation_cache() -> None:
    """評価済みセットを空にする。テスト分離用。"""
    _EVALUATED.clear()


def reset_approval_decisions() -> None:
    """判断済みセットを空にする。テスト分離用（長時間プロセスでの意図的なリセットにも使用可）。"""
    _DECIDED.clear()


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

    Raises:
        Exception: service.build_proposal / approve 等の例外は握り潰さず伝播する。
            例外の吸収は入口（run_cli_approval_for_image）の責務（PR #78 レビュー M2）。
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


def run_cli_approval_for_image(
    image_path: Path,
    output_dir: Path,
    db_path: Any,
    *,
    asker: Optional[Asker] = None,
    display: Optional[Display] = None,
    can_prompt: Optional[CanPrompt] = None,
    service: Any = None,
) -> CliApprovalStatus:
    """画像処理完了後の CLI 承認フロー（処理経路側の入口）。

    処理経路と同じ決定的規則（{stem}_{mtime}）で raw / structured パスを導出し、
    ファイル・receipt を確認して run_cli_approval へ委譲する。条件不一致や読込失敗は
    すべて "no_proposal" として安全側に抜ける。

    同じ画像に同じ判断を二度要求しない（2026-12-10 ユーザーフィードバック）。
    判断済み（approved / rejected / cancelled / approve_failed）の画像は
    "already_decided" として再表示しない。また補正案なし（no_proposal）や
    非対話スキップ（skipped_non_interactive）も評価済みとして _EVALUATED に記録し、
    同一 mtime バージョンの再呼出は "already_evaluated" で抜ける（PR #78 レビュー M3）。

    Args:
        image_path: 処理済みの入力画像パス。
        output_dir: JSON 出力ディレクトリ。
        db_path: SQLite パス。None なら何もしない。
        asker / display / can_prompt / service: run_cli_approval へそのまま渡す。

    Returns:
        ステータス文字列（run_cli_approval のものに加え "already_decided" /
        "already_evaluated" / "error"）。
        承認フローの例外は吸収され "error" として返る（呼出側の処理結果に影響させない）。
    """
    if db_path is None:
        return "no_proposal"
    try:
        mtime = int(image_path.stat().st_mtime)
    except Exception:
        import time

        mtime = int(time.time())
    raw_path = output_dir / f"{image_path.stem}_{mtime}-raw_data.json"
    structured_path = output_dir / f"{image_path.stem}_{mtime}-structured_data.json"

    # Issue #77（2026-12-10 ユーザーフィードバック）: 同じ画像に同じ判断を二度要求しない。
    # 判断済み（approved / rejected / cancelled / approve_failed / error）なら表示せず終了する。
    # 画像の差し替え（mtime 変化）はキーが変わり、新しい判断対象になる。
    if str(raw_path) in _DECIDED:
        LOG.info("[cli_approval] already decided for %s; skip approval prompt", raw_path)
        return "already_decided"

    # PR #78 レビュー M3: 評価済み（no_proposal / skipped_non_interactive）もキャッシュ。
    if str(raw_path) in _EVALUATED:
        LOG.info("[cli_approval] already evaluated for %s; skip re-evaluation", raw_path)
        return "already_evaluated"

    # PR #78 レビュー M2: 承認フローの例外を入口で吸収する。単一画像経路では処理成功後に
    # 異常終了させない、Watcher 経路では例外が scan_and_process の except へ伝播して
    # 毎サイクル再発するのを防ぐ。例外時は "error" を返し _DECIDED に記録する。
    try:
        if not raw_path.is_file() or not structured_path.is_file():
            return "no_proposal"

        receipt_id = _resolve_receipt_id(db_path, raw_path)
        if receipt_id is None:
            LOG.info("[cli_approval] receipt not found for %s; skip approval", raw_path)
            return "no_proposal"

        try:
            from app.input import read_json
            from app.structural_parser import ExtractionService

            ocr_entries = ExtractionService.get_ocr_entries(read_json(raw_path))
            structured = read_json(structured_path)
        except Exception:
            LOG.exception("[cli_approval] failed to load data for %s", image_path)
            return "no_proposal"

        status = run_cli_approval(
            ocr_entries,
            structured,
            db_path,
            structured_path,
            receipt_id,
            asker=asker,
            display=display,
            can_prompt=can_prompt,
            service=service,
        )
    except Exception:
        LOG.exception("[cli_approval] approval flow failed for %s", image_path)
        _DECIDED.add(str(raw_path))
        return "error"

    if status in _RECORDED_STATUSES:
        # 判断（または error）を _DECIDED に記録し、再スキャンでの再表示・再試行を防ぐ。
        _DECIDED.add(str(raw_path))
    if status in _EVALUATED_STATUSES:
        # PR #78 レビュー M3: 評価済み（no_proposal / skipped_non_interactive）も記録し、
        # 同一 mtime バージョンの再評価（build_proposal 再実行）を防ぐ。
        _EVALUATED.add(str(raw_path))
    return status
