import cv2
import numpy as np
from pathlib import Path
import threading
import time
import json
import sys
from unittest.mock import MagicMock, patch

from app import watcher as watcher_module
from app.watcher import process_one, run_loop, run_watchdog, scan_and_process


class FakeOCR:
    def predict(self, img):
        # Return a simple list-shaped result matching pipeline expectations
        box = [[0, 0], [10, 0], [10, 10], [0, 10]]
        return [[[box, ["TEST_TEXT", 0.95]]]]


def test_scan_and_process_run_once(tmp_path):
    input_dir = tmp_path / "input"
    output_dir = tmp_path / "output"
    processed_dir = tmp_path / "processed"
    failed_dir = tmp_path / "failed"

    input_dir.mkdir()

    # create a small dummy image
    img = np.zeros((64, 64, 3), dtype=np.uint8)
    img_path = input_dir / "test.jpg"
    assert cv2.imwrite(str(img_path), img)

    ocr = FakeOCR()

    processed_count = scan_and_process(
        input_dir=input_dir,
        ocr=ocr,
        output_dir=output_dir,
        processed_dir=processed_dir,
        failed_dir=failed_dir,
        max_files=None,
        retries=0,
    )

    assert processed_count == 1

    # Two JSON files should be created: raw_data + structured_data
    raw_outputs = list(output_dir.glob("*-raw_data.json"))
    structured_outputs = list(output_dir.glob("*-structured_data.json"))
    assert len(raw_outputs) == 1
    assert len(structured_outputs) == 1

    # original should NOT be moved to processed
    assert not (processed_dir / "test.jpg").exists()
    assert (input_dir / "test.jpg").exists()
    assert not (failed_dir / "test.jpg").exists()


def test_process_skips_file_still_writing(tmp_path):
    """Create a file that is being written while scan runs. First scan should skip, second should process."""
    input_dir = tmp_path / "input2"
    output_dir = tmp_path / "output2"
    processed_dir = tmp_path / "processed2"
    failed_dir = tmp_path / "failed2"

    input_dir.mkdir()

    img_path = input_dir / "inprogress.jpg"

    # create a dummy valid image
    img = np.zeros((64, 64, 3), dtype=np.uint8)
    cv2.imwrite(str(img_path), img)

    # background writer that appends data for ~2 seconds
    def writer(path: Path):
        for _ in range(6):
            time.sleep(0.3)
            with open(path, "ab") as f:
                f.write(b"x" * 512)

    t = threading.Thread(target=writer, args=(img_path,), daemon=True)
    t.start()

    ocr = FakeOCR()

    # First scan attempts processing but should skip because file is unstable
    processed_count = scan_and_process(
        input_dir=input_dir,
        ocr=ocr,
        output_dir=output_dir,
        processed_dir=processed_dir,
        failed_dir=failed_dir,
        max_files=None,
        retries=0,
    )
    assert processed_count == 0
    assert img_path.exists()

    # Wait for writer to finish and add a small buffer
    t.join()
    time.sleep(1)

    # Second scan should process the now-stable file
    processed_count2 = scan_and_process(
        input_dir=input_dir,
        ocr=ocr,
        output_dir=output_dir,
        processed_dir=processed_dir,
        failed_dir=failed_dir,
        max_files=None,
        retries=2,  # Increased retries
    )
    assert processed_count2 == 1

    # Two JSON files created: raw_data + structured_data
    raw_outputs = list(output_dir.glob("*-raw_data.json"))
    structured_outputs = list(output_dir.glob("*-structured_data.json"))
    assert len(raw_outputs) == 1
    assert len(structured_outputs) == 1
    # should NOT be in processed
    assert not (processed_dir / "inprogress.jpg").exists()
    assert (input_dir / "inprogress.jpg").exists()


def test_scan_and_process_skips_when_output_exists(tmp_path):
    """If output JSON already exists for the image (based on mtime naming), scanner should skip processing without moving image."""
    input_dir = tmp_path / "input3"
    output_dir = tmp_path / "output3"
    processed_dir = tmp_path / "processed3"
    failed_dir = tmp_path / "failed3"

    input_dir.mkdir()

    # create image
    img = np.zeros((32, 32, 3), dtype=np.uint8)
    img_path = input_dir / "already.jpg"
    assert cv2.imwrite(str(img_path), img)

    # compute expected output name based on mtime
    mtime = int(img_path.stat().st_mtime)
    out_fname = f"{img_path.stem}_{mtime}-raw_data.json"
    out_path = output_dir / out_fname
    output_dir.mkdir()

    # create a pre-existing JSON file to simulate prior processing
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump([{"text": "PREV", "confidence": 1.0, "box": []}], f)

    class RaisingOCR:
        def predict(self, img):
            raise RuntimeError("OCR should not be called when output exists")

    ocr = RaisingOCR()

    processed_count = scan_and_process(
        input_dir=input_dir,
        ocr=ocr,
        output_dir=output_dir,
        processed_dir=processed_dir,
        failed_dir=failed_dir,
        max_files=None,
        retries=0,
    )

    assert processed_count == 1
    # should NOT be in processed
    assert not (processed_dir / "already.jpg").exists()
    assert (input_dir / "already.jpg").exists()
    assert (out_path).exists()


def test_scan_and_process_forces_preprocessing_for_confident_receipt(tmp_path):
    input_dir = tmp_path / "input-force"
    output_dir = tmp_path / "output-force"
    processed_dir = tmp_path / "processed-force"
    failed_dir = tmp_path / "failed-force"
    input_dir.mkdir()

    img_path = input_dir / "confident.jpg"
    assert cv2.imwrite(str(img_path), np.full((64, 64, 3), 120, dtype=np.uint8))

    count = scan_and_process(
        input_dir=input_dir,
        ocr=FakeOCR(),
        output_dir=output_dir,
        processed_dir=processed_dir,
        failed_dir=failed_dir,
        retries=0,
        preprocess_mode="clahe",
        preprocess_force=True,
        target_short_side=64,
    )

    assert count == 1
    mtime = int(img_path.stat().st_mtime)
    # Issue #72: structured data 生成成功後は前処理済み raw が正規名へ昇格し、
    # 原本は -raw_data.previous.json に退避する（-raw_data.preprocessed.json は残らない）。
    assert (output_dir / f"confident_{mtime}-raw_data.json").exists()
    assert (output_dir / f"confident_{mtime}-raw_data.previous.json").exists()
    assert not (output_dir / f"confident_{mtime}-raw_data.preprocessed.json").exists()
    assert (processed_dir / "preprocessed_confident.jpg").exists()
    assert len(list(output_dir.glob("*-structured_data.json"))) == 1


def test_run_loop_forwards_preprocess_force(tmp_path):
    args = [tmp_path / name for name in ("input", "output", "processed", "failed")]
    with (
        patch("app.watcher.PaddleOCR"),
        patch("app.watcher.scan_and_process", return_value=0) as scan,
    ):
        run_loop(*args, run_once=True, preprocess_force=True)

    assert scan.call_args.kwargs["preprocess_force"] is True


def test_run_watchdog_fallback_forwards_preprocess_force(tmp_path):
    args = [tmp_path / name for name in ("input", "output", "processed", "failed")]
    with (
        patch.dict(sys.modules, {"watchdog": None, "watchdog.observers": None, "watchdog.events": None}),
        patch("app.watcher.run_loop") as run,
    ):
        run_watchdog(*args, preprocess_force=True)

    assert run.call_args.kwargs["preprocess_force"] is True


def test_unreadable_image_moved_to_failed_and_not_reprocessed(tmp_path):
    """Issue #60: 読込不能画像は 1 サイクルで failed/ へ移動し、次のサイクルで再処理されない"""
    input_dir = tmp_path / "input-u"
    output_dir = tmp_path / "output-u"
    processed_dir = tmp_path / "processed-u"
    failed_dir = tmp_path / "failed-u"

    input_dir.mkdir()
    # 読込不能画像: cv2.imread が読めないバイナリを .jpg として配置（resize 失敗 → []）
    bad = input_dir / "broken.jpg"
    bad.write_bytes(b"\x00\x01\x02 not a real image")

    ocr = FakeOCR()

    first = scan_and_process(
        input_dir=input_dir,
        ocr=ocr,
        output_dir=output_dir,
        processed_dir=processed_dir,
        failed_dir=failed_dir,
        retries=0,
    )
    assert first == 0  # 失敗扱い（成功数に数えない）
    assert not (input_dir / "broken.jpg").exists()  # input から取り除かれた
    assert (failed_dir / "broken.jpg").exists()  # failed/ へ退避された
    assert len(list(output_dir.glob("*-raw_data.json"))) == 0

    # 次のサイクル: 元画像が input にないため再処理されない
    second = scan_and_process(
        input_dir=input_dir,
        ocr=ocr,
        output_dir=output_dir,
        processed_dir=processed_dir,
        failed_dir=failed_dir,
        retries=0,
    )
    assert second == 0
    assert not (input_dir / "broken.jpg").exists()
    assert (failed_dir / "broken.jpg").exists()


# ── Issue #77: CLI 承認フック（on_processed） ───────────


def test_process_one_invokes_on_processed_on_success(tmp_path):
    image = tmp_path / "a.jpg"
    image.write_bytes(b"x")
    on_processed = MagicMock()
    with patch("app.watcher.ReceiptProcessor._sync_process", lambda self, p: True):
        ok = process_one(
            image,
            MagicMock(),
            tmp_path / "output",
            tmp_path / "processed",
            tmp_path / "failed",
            db_path=None,
            on_processed=on_processed,
        )
    assert ok is True
    on_processed.assert_called_once_with(image)


def test_scan_and_process_passes_on_processed_to_process_one(tmp_path):
    (tmp_path / "a.jpg").write_bytes(b"x")
    on_processed = MagicMock()
    with patch("app.watcher.process_one", return_value=True) as proc:
        n = scan_and_process(
            tmp_path,
            MagicMock(),
            tmp_path / "output",
            tmp_path / "processed",
            tmp_path / "failed",
            on_processed=on_processed,
        )
    assert n == 1
    proc.assert_called_once()
    assert proc.call_args.kwargs.get("on_processed") is on_processed


def test_run_loop_wires_default_approval_callback(tmp_path):
    args = [tmp_path / name for name in ("input", "output", "processed", "failed")]
    with (
        patch("app.watcher.PaddleOCR"),
        patch("app.watcher.scan_and_process", return_value=0) as scan,
    ):
        run_loop(*args, run_once=True, poll_interval=0, db_path=tmp_path / "db.sqlite3")
    # CLI watcher（run_loop）は既定で承認コールバックを scan へ渡す（Web は渡さない）
    assert callable(scan.call_args.kwargs.get("on_processed"))


# ── PR #78 レビュー M1: watchdog 既定 callback の承認直列化 ───────────


def test_serialized_approval_worker_processes_one_at_a_time(tmp_path):
    """PR #78 レビュー M1: 承認ワーカーは同時に 1 件しか実行しない（プロンプト直列化）。"""
    from app.watcher import _start_serialized_approval_worker

    images = [tmp_path / f"img{i}.jpg" for i in range(4)]
    for p in images:
        p.write_bytes(b"x")

    lock = threading.Lock()
    active: list[Path] = []
    max_concurrency = [0]
    done: list[Path] = []

    def fake_approval(image_path, out_dir, db_path, **kwargs):
        with lock:
            active.append(image_path)
            max_concurrency[0] = max(max_concurrency[0], len(active))
        time.sleep(0.05)
        with lock:
            active.pop()
            done.append(image_path)
        return "no_proposal"

    with patch("app.cli_approval.run_cli_approval_for_image", side_effect=fake_approval):
        approval_queue = _start_serialized_approval_worker(tmp_path / "output", tmp_path / "db.sqlite3")
        for p in images:
            approval_queue.put(p)
        approval_queue.join()  # 全件の task_done を待つ

    assert [p.name for p in done] == [p.name for p in images]  # FIFO 順
    assert max_concurrency[0] == 1  # プロンプト（承認）は常に 1 つだけ


def test_run_watchdog_default_callback_serializes_approval(tmp_path):
    """PR #78 レビュー M1: watchdog 既定 callback は承認を専用ワーカー 1 本へ直列化する。

    複数の _delayed スレッドが同時に on_processed を呼んでも、承認
    （run_cli_approval_for_image）は同時に 1 つしか実行されない。
    """
    from watchdog.events import FileCreatedEvent

    input_dir = tmp_path / "input-wd"
    output_dir = tmp_path / "output-wd"
    input_dir.mkdir()
    images = []
    for i in range(3):
        p = input_dir / f"img{i}.jpg"
        p.write_bytes(b"x")
        images.append(p)

    handler_holder = {}

    class FakeObserver:
        def schedule(self, handler, path, recursive=False):
            handler_holder["handler"] = handler

        def start(self):
            pass

        def stop(self):
            pass

        def join(self):
            pass

    lock = threading.Lock()
    active: list[Path] = []
    max_concurrency = [0]
    done: list[Path] = []

    def fake_approval(image_path, out_dir, db_path, **kwargs):
        with lock:
            active.append(image_path)
            max_concurrency[0] = max(max_concurrency[0], len(active))
        time.sleep(0.05)
        with lock:
            active.pop()
            done.append(image_path)
        return "no_proposal"

    def fake_process_one(image_path, ocr, out_dir, proc_dir, fail_dir, **kwargs):
        cb = kwargs.get("on_processed")
        if cb is not None:
            cb(image_path)
        return True

    real_sleep = time.sleep
    sleeps: list[float] = []

    def fake_sleep(seconds):
        if sleeps:
            real_sleep(seconds)
            return
        sleeps.append(seconds)
        raise KeyboardInterrupt  # メインループを 1 周で抜ける

    real_start = watcher_module._start_serialized_approval_worker
    queues = []

    def spy_start(output_dir, db_path):
        approval_queue = real_start(output_dir, db_path)
        queues.append(approval_queue)
        return approval_queue

    with (
        patch("app.watcher.PaddleOCR"),
        patch("app.watcher.time.sleep", side_effect=fake_sleep),
        patch("app.watcher.is_file_stable", return_value=True),
        patch("app.watcher.process_one", side_effect=fake_process_one),
        patch("app.cli_approval.run_cli_approval_for_image", side_effect=fake_approval),
        patch("watchdog.observers.Observer", FakeObserver),
        patch("app.watcher._start_serialized_approval_worker", side_effect=spy_start),
    ):
        run_watchdog(
            input_dir,
            output_dir,
            tmp_path / "processed-wd",
            tmp_path / "failed-wd",
            db_path=tmp_path / "db.sqlite3",
        )

        handler = handler_holder["handler"]
        threads = [threading.Thread(target=handler.on_created, args=(FileCreatedEvent(str(p)),)) for p in images]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        # 承認ワーカーが全件処理するのを待つ（_delayed からの put 完了も含む）
        deadline = time.time() + 5
        while time.time() < deadline and len(done) < len(images):
            real_sleep(0.05)

    assert len(queues) == 1  # 既定 callback は直列化ワーカーを起動する
    assert len(done) == len(images)
    assert max_concurrency[0] == 1  # プロンプト（承認）は常に 1 つだけ


def test_serialized_approval_worker_passes_output_dir_and_db_path(tmp_path):
    """PR #78 レビュー M1/M4: 直列化ワーカーは run_cli_approval_for_image へ
    (image_path, output_dir, db_path) を位置引数で渡す（既定 callback の引数整合）。
    引数がずれると承認対象の raw / structured を特定できなくなるため固定する。
    """
    from app.watcher import _start_serialized_approval_worker

    image = tmp_path / "img.jpg"
    image.write_bytes(b"x")
    output_dir = tmp_path / "output"
    db_path = tmp_path / "db.sqlite3"

    received: list[tuple] = []

    def fake_approval(image_path, out_dir, db, **kwargs):
        received.append((image_path, out_dir, db))
        return "no_proposal"

    with patch("app.cli_approval.run_cli_approval_for_image", side_effect=fake_approval):
        approval_queue = _start_serialized_approval_worker(output_dir, db_path)
        approval_queue.put(image)
        approval_queue.join()  # 全件の task_done を待つ

    assert received == [(image, output_dir, db_path)]


def test_run_watchdog_with_explicit_on_processed_skips_serialized_worker(tmp_path):
    """PR #78 レビュー M1/M4: on_processed 明示指定時は直列化ワーカーを起動せず、
    指定 callback をそのまま _delayed -> process_one へ渡す（注入式の維持）。
    Web 経路が scan_and_process に callback を渡す場合の互換性を守る。
    """
    from watchdog.events import FileCreatedEvent

    input_dir = tmp_path / "input-wd-explicit"
    output_dir = tmp_path / "output-wd-explicit"
    input_dir.mkdir()
    image = input_dir / "img.jpg"
    image.write_bytes(b"x")

    handler_holder = {}

    class FakeObserver:
        def schedule(self, handler, path, recursive=False):
            handler_holder["handler"] = handler

        def start(self):
            pass

        def stop(self):
            pass

        def join(self):
            pass

    sentinel = MagicMock()
    received_cb: list = []
    processed_event = threading.Event()

    def fake_process_one(image_path, ocr, out_dir, proc_dir, fail_dir, **kwargs):
        received_cb.append(kwargs.get("on_processed"))
        cb = kwargs.get("on_processed")
        if cb is not None:
            cb(image_path)
        processed_event.set()
        return True

    real_sleep = time.sleep
    sleeps: list[float] = []

    def fake_sleep(seconds):
        if sleeps:
            real_sleep(seconds)
            return
        sleeps.append(seconds)
        raise KeyboardInterrupt  # メインループを 1 周で抜ける

    with (
        patch("app.watcher.PaddleOCR"),
        patch("app.watcher.time.sleep", side_effect=fake_sleep),
        patch("app.watcher.is_file_stable", return_value=True),
        patch("app.watcher.process_one", side_effect=fake_process_one),
        patch("watchdog.observers.Observer", FakeObserver),
        patch("app.watcher._start_serialized_approval_worker") as start_worker,
    ):
        run_watchdog(
            input_dir,
            output_dir,
            tmp_path / "processed-wd-explicit",
            tmp_path / "failed-wd-explicit",
            db_path=tmp_path / "db.sqlite3",
            on_processed=sentinel,
        )

        handler = handler_holder["handler"]
        handler.on_created(FileCreatedEvent(str(image)))
        assert processed_event.wait(timeout=5)

    start_worker.assert_not_called()  # 明示指定時は直列化ワーカーを起動しない
    assert received_cb == [sentinel]  # 指定 callback がそのまま使われる


def test_scan_and_process_swallows_on_processed_exception_and_continues(tmp_path):
    """PR #78 レビュー M2/M4: 承認コールバックの例外は scan_and_process の except で
    握られ、外へ伝播せず残りの画像の処理も続行する（watcher が毎サイクル異常終了しない）。
    """
    input_dir = tmp_path / "input-m2"
    output_dir = tmp_path / "output-m2"
    input_dir.mkdir()
    for i in range(2):
        assert cv2.imwrite(str(input_dir / f"img{i}.jpg"), np.zeros((32, 32, 3), dtype=np.uint8))

    calls: list[Path] = []

    def raising_on_processed(p):
        calls.append(p)
        raise RuntimeError("approval hook failed")

    # 例外が外へ伝播しない（この行に到達すること自体が回帰の検証）
    scan_and_process(
        input_dir,
        FakeOCR(),
        output_dir,
        tmp_path / "processed-m2",
        tmp_path / "failed-m2",
        retries=0,
        on_processed=raising_on_processed,
    )
    assert len(calls) == 2  # 1 画像目の callback が例外を投げても 2 画像目の処理へ進む
    assert len(list(output_dir.glob("*-raw_data.json"))) == 2
    assert len(list(output_dir.glob("*-structured_data.json"))) == 2


def test_scan_and_process_with_approval_hook_error_does_not_reach_scan_except(tmp_path, caplog):
    """PR #78 レビュー M2/M4: 承認フロー内部の例外は run_cli_approval_for_image で吸収され
    （"error" 返却）、scan_and_process の except（Unexpected error ログ・毎サイクル再発）
    に到達しない。run_loop の既定 callback と同じ構造で結合して検証する。
    """
    import logging

    from app.cli_approval import run_cli_approval_for_image

    input_dir = tmp_path / "input-m2b"
    output_dir = tmp_path / "output-m2b"
    input_dir.mkdir()
    assert cv2.imwrite(str(input_dir / "hook.jpg"), np.zeros((32, 32, 3), dtype=np.uint8))

    # run_loop の既定 callback と同じ構造: run_cli_approval_for_image(p, output_dir, db_path)
    db_path = tmp_path / "db.sqlite3"

    def hook(p):
        return run_cli_approval_for_image(p, output_dir, db_path)

    with caplog.at_level(logging.ERROR):
        with patch("app.db.get_receipt_by_source_path", side_effect=RuntimeError("db broken")):
            n = scan_and_process(
                input_dir,
                FakeOCR(),
                output_dir,
                tmp_path / "processed-m2b",
                tmp_path / "failed-m2b",
                retries=0,
                on_processed=hook,
            )

    assert n == 1  # 画像処理自体は成功（承認は "error" で抜ける）
    unexpected = [r for r in caplog.records if "Unexpected error while handling" in r.getMessage()]
    assert unexpected == []  # scan_and_process の except に到達しない（毎サイクル再発しない）
    absorbed = [r for r in caplog.records if "approval flow failed" in r.getMessage()]
    assert absorbed  # 承認フロー内で例外が吸収・記録されている
