"""Folder scanner / watcher for OCR batch processing.

Usage (simple):
python app/watcher.py --input-dir ~/Downloads/receipts --output-dir output_json --processed-dir processed --poll-interval 10

Notes:
- Uses polling by default (no extra deps). If watchdog is installed it will not be required, polling is adequate.
- Requires PaddleOCR; ensure environment set up via `uv add` as requested.

Refactored structure (SRP):
- FileRepository: file system operations (stability check, image detection, failed copy, cleanup)
- ReceiptProcessor: business logic (OCR -> normalization -> structural parsing)
- PollingMonitor: polling-based file monitoring (future use)
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterable

from paddleocr import PaddleOCR

from .services.file_repository import FileRepository
from .services.receipt_processor import ReceiptProcessor

LOG = logging.getLogger("ocr_watcher")

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff"}


def is_image_file(p: Path) -> bool:
    #  _resized や temp などの文字列を含むファイル名を明示的に無視する
    if "_resized" in p.name or "temp" in p.name:
        return False
    return p.is_file() and p.suffix.lower() in IMAGE_EXT


def is_file_stable(p: Path, interval: float = 0.5, checks: int = 3) -> bool:
    """Return True if file size remains unchanged across consecutive checks.

    The function samples file size, then performs `checks` sleeps of `interval` seconds,
    ensuring the size stays identical across all checks. Returns False on any error.
    """
    try:
        prev = p.stat().st_size
    except Exception:
        return False
    for _ in range(checks):
        time.sleep(interval)
        try:
            curr = p.stat().st_size
        except Exception:
            return False
        if curr != prev:
            return False
        prev = curr
    return True


def scan_images(input_dir: Path) -> list[Path]:
    """Return sorted list of candidate image files in input_dir (non-recursive)."""
    return sorted([p for p in input_dir.iterdir() if is_image_file(p)])


def process_one(
    image_path: Path,
    ocr,
    output_dir: Path,
    processed_dir: Path,
    failed_dir: Path,
    retries: int = 1,
    model: str = "mock",
    db_path: Path | str | None = None,
    preprocess_mode: str = "none",
    target_short_side: int = 960,
    preprocess_force: bool = False,
    on_processed: "Callable[[Path], Any] | None" = None,
) -> bool:
    """Process a single image. Returns True on success, False on failure.

    Legacy wrapper that delegates to ReceiptProcessor.

    Args:
        on_processed: Issue #77 の CLI 承認コールバック。success 時のみ
            ``on_processed(image_path)`` を呼ぶ（Web 経路は渡さないため発火しない）。
    """
    file_repo = FileRepository(
        output_dir=output_dir,
        processed_dir=processed_dir,
        failed_dir=failed_dir,
    )
    processor = ReceiptProcessor(
        ocr=ocr,
        file_repository=file_repo,
        output_dir=output_dir,
        model=model,
        db_path=db_path,
        retries=retries,
        processed_dir=processed_dir,
        preprocess_mode=preprocess_mode,
        preprocess_force=preprocess_force,
        target_short_side=target_short_side,
    )
    result = processor._sync_process(image_path)
    if result and on_processed is not None:
        on_processed(image_path)
    return result


def scan_and_process(
    input_dir: Path,
    ocr,
    output_dir: Path,
    processed_dir: Path,
    failed_dir: Path,
    max_files: int | None = None,
    retries: int = 1,
    model: str = "mock",
    db_path: Path | str | None = None,
    preprocess_mode: str = "none",
    target_short_side: int = 960,
    preprocess_force: bool = False,
    on_processed: "Callable[[Path], Any] | None" = None,
) -> int:
    """Scan input_dir and process found images. Returns number of processed files.

    Args:
        on_processed: Issue #77 の CLI 承認コールバック。各 success 画像へ
            ``process_one`` 経由で渡す。Web（WatchController）は渡さないため発火しない。
    """
    input_dir.mkdir(parents=True, exist_ok=True)
    processed = 0
    candidates = scan_images(input_dir)

    for p in candidates:
        if max_files is not None and processed >= max_files:
            break
        try:
            success = process_one(
                p,
                ocr,
                output_dir,
                processed_dir,
                failed_dir,
                retries=retries,
                model=model,
                db_path=db_path,
                preprocess_mode=preprocess_mode,
                preprocess_force=preprocess_force,
                target_short_side=target_short_side,
                on_processed=on_processed,
            )
            if success:
                processed += 1
        except Exception:
            LOG.exception("Unexpected error while handling %s", p)
    return processed


def run_loop(
    input_dir: Path,
    output_dir: Path,
    processed_dir: Path,
    failed_dir: Path,
    poll_interval: int = 10,
    run_once: bool = False,
    retries: int = 1,
    model: str = "mock",
    db_path: Path | str | None = None,
    preprocess_mode: str = "none",
    target_short_side: int = 960,
    preprocess_force: bool = False,
    on_processed: "Callable[[Path], Any] | None" = None,
):
    """Run a polling watcher loop.

    Args:
        on_processed: Issue #77 の CLI 承認コールバック。未指定時は既定コールバック
            （``run_cli_approval_for_image`` の遅延 import 版）を組込む
            （Web 経路は渡さないため発火しない）。

    Note (PR #78 レビュー L3): 承認プロンプト（questionary）は ``scan_and_process``
    内で同期実行されるため、承認待ちの間は polling ループがブロックされ、
    新規画像の処理が止まる。これは設計上の許容とする（CLI 対話運用では承認を
    最優先し、新規画像は次サイクルで処理される。承認の直列化は M1 の専用ワーカー
    が担い、polling ループ自体の非同期化は行わない）。
    """
    LOG.info("Starting watcher: input=%s output=%s processed=%s", input_dir, output_dir, processed_dir)

    # Issue #77: CLI watcher は既定で補正承認コールバックを組み込む（Web は渡さないため発火しない）
    if on_processed is None:
        from app.cli_approval import run_cli_approval_for_image

        on_processed = lambda p: run_cli_approval_for_image(p, output_dir, db_path)

    ocr = PaddleOCR(use_angle_cls=True, lang="japan", enable_mkldnn=False)

    while True:
        try:
            n = scan_and_process(
                input_dir,
                ocr,
                output_dir,
                processed_dir,
                failed_dir,
                retries=retries,
                model=model,
                db_path=db_path,
                preprocess_mode=preprocess_mode,
                preprocess_force=preprocess_force,
                target_short_side=target_short_side,
                on_processed=on_processed,
            )
            if n > 0:
                LOG.info("Processed %d files this cycle", n)
            else:
                LOG.debug("No files to process")
        except Exception:
            LOG.exception("Watcher encountered an unexpected error")

        if run_once:
            break
        time.sleep(poll_interval)


def _start_serialized_approval_worker(
    output_dir: Path,
    db_path: Path | str | None,
) -> "queue.Queue[Path]":
    """Start a single background worker that serializes CLI approval prompts.

    PR #78 レビュー M1: watchdog モードでは複数の ``_delayed`` スレッドが同時に
    ``on_processed`` を呼び得る。承認（questionary プロンプト）を queue.Queue +
    専用スレッド 1 本へ直列化し、プロンプトが常に 1 つだけ出るようにする。
    承認呼出が 1 スレッドに集約されるため、``_DECIDED`` の check-then-add 競合も
    同一プロセス内では発生しない。

    Args:
        output_dir: 承認フローへ渡す JSON 出力ディレクトリ。
        db_path: 承認フローへ渡す SQLite パス。

    Returns:
        承認対象の画像パスを put する queue。put された画像はワーカーが順番に
        ``run_cli_approval_for_image`` へ渡す。ワーカーは daemon スレッドで、
        プロセス終了時に自動終了する。
    """
    from app.cli_approval import run_cli_approval_for_image

    approval_queue: "queue.Queue[Path]" = queue.Queue()

    def _worker() -> None:
        while True:
            image_path = approval_queue.get()
            try:
                run_cli_approval_for_image(image_path, output_dir, db_path)
            except Exception:
                # ワーカーを死なせない（死ぬと以降の承認が全く動かなくなる）。
                # 例外の内容は握り潰さずログへ出す。
                LOG.exception("[watcher] approval worker failed for %s", image_path)
            finally:
                approval_queue.task_done()

    threading.Thread(target=_worker, daemon=True, name="cli-approval-worker").start()
    return approval_queue


def run_watchdog(
    input_dir: Path,
    output_dir: Path,
    processed_dir: Path,
    failed_dir: Path,
    poll_interval: int = 10,
    retries: int = 1,
    model: str = "mock",
    db_path: Path | str | None = None,
    preprocess_mode: str = "none",
    target_short_side: int = 960,
    preprocess_force: bool = False,
    on_processed: "Callable[[Path], Any] | None" = None,
):
    """Run an inotify-style watcher using watchdog. Falls back to polling if watchdog isn't available.

    Args:
        on_processed: Issue #77 の CLI 承認コールバック。polling フォールバックと
            ``_delayed`` スレッドの両方へ渡す。未指定時は承認を専用ワーカー 1 本へ
            直列化した既定コールバックを組込む（PR #78 レビュー M1: 複数の
            ``_delayed`` スレッドから同時にプロンプトが出ないようにする）。
    """
    try:
        from watchdog.observers import Observer
        from watchdog.events import FileSystemEventHandler, FileCreatedEvent
    except Exception as e:
        LOG.warning("watchdog not available, falling back to polling: %s", e)
        # fallback to polling loop
        run_loop(
            input_dir,
            output_dir,
            processed_dir,
            failed_dir,
            poll_interval=poll_interval,
            run_once=False,
            retries=retries,
            model=model,
            db_path=db_path,
            preprocess_mode=preprocess_mode,
            preprocess_force=preprocess_force,
            target_short_side=target_short_side,
            on_processed=on_processed,
        )
        return

    ocr = PaddleOCR(use_angle_cls=True, lang="japan", enable_mkldnn=False)

    # Issue #77: CLI watcher は既定で補正承認コールバックを組み込む（Web は渡さないため発火しない）。
    # PR #78 レビュー M1: watchdog の _delayed は複数スレッドで on_processed を呼び得るため、
    # 承認（対話プロンプト）を専用ワーカー 1 本へ直列化する。プロンプトは常に 1 つだけ出る。
    if on_processed is None:
        approval_queue = _start_serialized_approval_worker(output_dir, db_path)

        on_processed = lambda p: approval_queue.put(p)

    class Handler(FileSystemEventHandler):
        def on_created(self, event):
            try:
                if isinstance(event, FileCreatedEvent):
                    p = Path(event.src_path)
                    if is_image_file(p):
                        LOG.info("Detected new file via watchdog: %s", p)
                        # process in background after ensuring file is stable

                        def _delayed():
                            # wait until stable or timeout
                            if not is_file_stable(p, interval=0.5, checks=4):
                                LOG.info("New file not stable after wait, skipping for now: %s", p)
                                return
                            process_one(
                                p,
                                ocr,
                                output_dir,
                                processed_dir,
                                failed_dir,
                                retries=retries,
                                model=model,
                                db_path=db_path,
                                preprocess_mode=preprocess_mode,
                                preprocess_force=preprocess_force,
                                target_short_side=target_short_side,
                                on_processed=on_processed,
                            )

                        t = threading.Thread(target=_delayed, daemon=True)
                        t.start()
            except Exception:
                LOG.exception("Error handling created event %s", getattr(event, "src_path", event))

    observer = Observer()
    handler = Handler()
    observer.schedule(handler, str(input_dir), recursive=False)
    observer.start()
    LOG.info("Watchdog observer started on %s", input_dir)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        LOG.info("Stopping watchdog observer")
        observer.stop()
    observer.join()


def parse_args(argv: Iterable[str] | None = None):
    """Parse command-line arguments. For compatibility with tests."""
    from app.args import setup_args

    # 使用 main.py で定義された引数体系
    args = setup_args(list(argv) if argv is not None else None)
    return args


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    from app.args import setup_args, setup_directories

    args = setup_args()
    input_dir, output_dir, processed_dir, failed_dir = setup_directories(args)

    if args.use_watchdog:
        try:
            run_watchdog(
                input_dir,
                output_dir,
                processed_dir,
                failed_dir,
                poll_interval=args.poll_interval,
                retries=args.retries,
                model=args.model,
                db_path=args.db_path,
                preprocess_mode=args.preprocess_mode,
                preprocess_force=args.preprocess_force,
                target_short_side=args.target_short_side,
            )
        except Exception:
            LOG.exception("Watchdog failed, falling back to polling loop")
            run_loop(
                input_dir,
                output_dir,
                processed_dir,
                failed_dir,
                poll_interval=args.poll_interval,
                run_once=args.run_once,
                retries=args.retries,
                model=args.model,
                db_path=args.db_path,
                preprocess_mode=args.preprocess_mode,
                preprocess_force=args.preprocess_force,
                target_short_side=args.target_short_side,
            )
    else:
        run_loop(
            input_dir,
            output_dir,
            processed_dir,
            failed_dir,
            poll_interval=args.poll_interval,
            run_once=args.run_once,
            retries=args.retries,
            model=args.model,
            db_path=args.db_path,
            preprocess_mode=args.preprocess_mode,
            preprocess_force=args.preprocess_force,
            target_short_side=args.target_short_side,
        )
