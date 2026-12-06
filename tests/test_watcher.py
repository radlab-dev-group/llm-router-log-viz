import os
import time
from pathlib import Path

from llm_router_log_viz.watcher import LogWatcher


def test_watcher_reads_existing_and_appended_lines(tmp_path: Path):
    log = tmp_path / "router.log"
    log.write_text("line1\nline2\n", encoding="utf-8")

    seen = []

    def on_line(line, line_no):
        seen.append((line_no, line))

    watcher = LogWatcher(str(log), on_line=on_line, poll_interval=0.05, read_from_start=True)
    watcher.start()
    try:
        time.sleep(0.3)
        assert [l for _, l in seen] == ["line1", "line2"]

        with log.open("a", encoding="utf-8") as f:
            f.write("line3\n")
            f.flush()

        time.sleep(0.3)
        assert [l for _, l in seen] == ["line1", "line2", "line3"]
    finally:
        watcher.stop()


# ------------------------------------------------------------------- chunking
def _collector():
    seen: list = []

    def on_line(line, line_no):
        seen.append((line_no, line))

    return seen, on_line


def _run(log: Path, on_line, chunk_bytes: int = 1 << 20, **kwargs):
    watcher = LogWatcher(
        str(log), on_line=on_line, poll_interval=0.02, chunk_bytes=chunk_bytes, **kwargs
    )
    watcher.start()
    return watcher


def test_a_line_split_across_chunks_arrives_whole(tmp_path: Path):
    """Four bytes at a time: every boundary lands inside a line or a newline."""
    log = tmp_path / "router.log"
    lines = ["a", "bb", "ccc", "dddd", "e" * 50, "", "g" * 7, "koniec"]
    log.write_text("\n".join(lines) + "\n", encoding="utf-8")
    seen, on_line = _collector()
    watcher = _run(log, on_line, chunk_bytes=4)
    try:
        watcher.initial_read_done.wait(timeout=5)
        time.sleep(0.2)
    finally:
        watcher.stop()
    assert [line for _, line in seen] == lines
    assert [n for n, _ in seen] == list(range(1, len(lines) + 1))


def test_a_line_longer_than_the_chunk_is_not_lost(tmp_path: Path):
    log = tmp_path / "router.log"
    long_line = "x" * 500
    log.write_text(f"przed\n{long_line}\npopo\n", encoding="utf-8")
    seen, on_line = _collector()
    watcher = _run(log, on_line, chunk_bytes=8)
    try:
        watcher.initial_read_done.wait(timeout=5)
        time.sleep(0.2)
    finally:
        watcher.stop()
    assert [line for _, line in seen] == ["przed", long_line, "popo"]


def test_a_partial_tail_line_is_held_until_the_rest_arrives(tmp_path: Path):
    log = tmp_path / "router.log"
    log.write_text("gotowe\npoł", encoding="utf-8")
    seen, on_line = _collector()
    watcher = _run(log, on_line)
    try:
        watcher.initial_read_done.wait(timeout=5)
        time.sleep(0.2)
        # The writer has not finished the line, so it is not a line yet.
        assert [line for _, line in seen] == ["gotowe"]
        with log.open("a", encoding="utf-8") as handle:
            handle.write("owa\n")
            handle.flush()
        time.sleep(0.3)
    finally:
        watcher.stop()
    assert [line for _, line in seen] == ["gotowe", "połowa"]
    assert [n for n, _ in seen] == [1, 2]


def test_the_pending_buffer_stays_within_one_chunk(tmp_path: Path):
    """The whole point: a 400 KB log must not cost 400 KB, nor a 398 MB one."""
    log = tmp_path / "router.log"
    lines = [f"2026-12-06 00:00:0{i % 10},00{i % 100} INFO ep: line {i}" for i in range(20000)]
    log.write_text("\n".join(lines) + "\n", encoding="utf-8")
    seen, on_line = _collector()
    peaks: list = []
    # Built before it is started: the callback reads the watcher's own buffer,
    # and the thread must not run ahead of the name it is bound to.
    watcher = LogWatcher(
        str(log),
        on_line=lambda line, no: (on_line(line, no), peaks.append(len(watcher._pending))),
        poll_interval=0.02,
        chunk_bytes=256,
    )
    watcher.start()
    try:
        watcher.initial_read_done.wait(timeout=30)
        time.sleep(0.2)
    finally:
        watcher.stop()
    assert [line for _, line in seen] == lines
    assert peaks and max(peaks) <= 256


def test_a_truncated_file_restarts_from_the_beginning(tmp_path: Path):
    log = tmp_path / "router.log"
    log.write_text("aaa\nbbb\nccc\n", encoding="utf-8")
    seen, on_line = _collector()
    watcher = _run(log, on_line)
    try:
        watcher.initial_read_done.wait(timeout=5)
        time.sleep(0.2)
        log.write_text("z\n", encoding="utf-8")  # shorter than the offset reached
        time.sleep(0.3)
    finally:
        watcher.stop()
    assert seen == [(1, "aaa"), (2, "bbb"), (3, "ccc"), (1, "z")]


def test_a_rotated_file_does_not_inherit_the_half_line(tmp_path: Path):
    log = tmp_path / "router.log"
    log.write_text("połowa", encoding="utf-8")
    seen, on_line = _collector()
    watcher = _run(log, on_line)
    try:
        watcher.initial_read_done.wait(timeout=5)
        time.sleep(0.2)
        assert seen == []
        # A rename over the path is always a new inode, so the watcher must
        # notice the rotation and drop what the old file had left open.
        fresh = tmp_path / "fresh.log"
        fresh.write_text("świeży\n", encoding="utf-8")
        os.replace(fresh, log)
        time.sleep(0.3)
    finally:
        watcher.stop()
    assert seen == [(1, "świeży")]


def test_a_crlf_terminator_leaves_no_carriage_return(tmp_path: Path):
    log = tmp_path / "router.log"
    log.write_bytes(b"raz\r\ndwa\r\n")
    seen, on_line = _collector()
    watcher = _run(log, on_line, chunk_bytes=3)
    try:
        watcher.initial_read_done.wait(timeout=5)
        time.sleep(0.2)
    finally:
        watcher.stop()
    assert [line for _, line in seen] == ["raz", "dwa"]


# ------------------------------------------------------------------ the end
def test_a_log_that_is_not_followed_announces_that_it_is_finished(tmp_path: Path):
    """Whatever block the file ended inside can only be closed once the file is
    known to be finished -- which for ``follow=False`` is when it is drained."""
    log = tmp_path / "router.log"
    log.write_text("line1\nline2\n", encoding="utf-8")
    seen, on_line = _collector()
    done: list = []

    watcher = LogWatcher(
        str(log), on_line=on_line, poll_interval=0.05, follow=False,
        on_done=lambda: done.append(len(seen)),
    )
    watcher.start()
    watcher._thread.join(timeout=3)
    assert [line for _, line in seen] == ["line1", "line2"]
    # Once, and after the last line -- not on the first poll of an empty file.
    assert done == [2]
    time.sleep(0.2)
    assert done == [2]


def test_a_log_that_is_followed_does_not(tmp_path: Path):
    """A block closed on a poll boundary would be split by the lines that arrive
    after it, so a tail never says it is finished."""
    log = tmp_path / "router.log"
    log.write_text("line1\n", encoding="utf-8")
    seen, on_line = _collector()
    done: list = []

    watcher = LogWatcher(
        str(log), on_line=on_line, poll_interval=0.05, follow=True,
        on_done=lambda: done.append(len(seen)),
    )
    watcher.start()
    try:
        time.sleep(0.3)
        assert [line for _, line in seen] == ["line1"]
        assert watcher.initial_read_done.is_set()
        assert done == []
    finally:
        watcher.stop()
