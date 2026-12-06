from __future__ import annotations

import os
import threading
import time
from typing import Callable, IO, Optional

#: How much of the file one read takes. A log of 398 MB is 2 422 007 lines, and
#: reading it with ``f.read()`` held the whole remainder as one string *and*
#: its 2.4 M-line list at the same time — 2 241 MB of peak RSS for a file of
#: 380 MB. One megabyte bounds that at the cost of 400 reads per poll.
CHUNK_BYTES = 1 << 20

_NEWLINE = b"\n"


def _text(raw: bytes) -> str:
    """One log line as text; a ``\\r\\n`` terminator loses its carriage return.

    Decoding per line rather than per chunk is what lets the reads be bounded:
    a ``\\n`` cannot occur inside a multi-byte UTF-8 sequence, so cutting the
    stream on newlines never splits a character.
    """
    line = raw.decode("utf-8", "replace")
    return line[:-1] if line.endswith("\r") else line


class LogWatcher:
    """Simple polling file watcher/tailer.

    Reads existing content and then appends new lines as the file grows.
    Designed for demo reliability, not high-throughput ingestion.

    The file is read in :data:`CHUNK_BYTES` pieces, so the memory it costs does
    not grow with its size: lines are emitted as they are completed and only the
    trailing partial line is held, across polls, until the rest of it arrives.

    With ``follow=False`` the watcher performs the initial read only and stops
    by itself once the file has been drained, so callers can wait on
    :attr:`initial_read_done` instead of sleeping for a guessed duration.
    """

    def __init__(
        self,
        path: str,
        on_line: Callable[[str, int], None],
        poll_interval: float = 0.5,
        read_from_start: bool = True,
        follow: bool = True,
        chunk_bytes: int = CHUNK_BYTES,
        on_done: Optional[Callable[[], None]] = None,
    ) -> None:
        self.path = path
        self.on_line = on_line
        #: Called once when a ``follow=False`` read has drained the file: the log
        #: is finished there, so whatever block it ended inside can be closed.
        self.on_done = on_done
        self.poll_interval = poll_interval
        self.read_from_start = read_from_start
        self.follow = follow
        self.chunk_bytes = max(1, int(chunk_bytes))
        self.initial_read_done = threading.Event()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._line_no = 0
        #: The bytes of the line being assembled, kept between polls so a line
        #: the writer has not finished does not get read twice or half-emitted.
        self._pending = b""

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self.initial_read_done.clear()
        self._thread = threading.Thread(target=self._run, name="log-watcher", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)

    def _run(self) -> None:
        # Wait for file to exist.
        while not self._stop.is_set() and not os.path.exists(self.path):
            time.sleep(self.poll_interval)

        if self._stop.is_set():
            return

        offset = 0
        inode = None
        try:
            st = os.stat(self.path)
            inode = st.st_ino
            if not self.read_from_start:
                offset = st.st_size
        except OSError:
            offset = 0

        while not self._stop.is_set():
            try:
                st = os.stat(self.path)
                current_inode = st.st_ino
                # File rotated/recreated.
                if inode is not None and current_inode != inode:
                    offset = 0
                    inode = current_inode
                    self._line_no = 0
                    self._pending = b""
                if st.st_size < offset:
                    offset = 0
                    self._line_no = 0
                    self._pending = b""

                if st.st_size > offset:
                    with open(self.path, "rb") as handle:
                        handle.seek(offset)
                        offset = self._drain(handle, offset)

                if not self.initial_read_done.is_set() and st.st_size <= offset:
                    self.initial_read_done.set()
                    if not self.follow:
                        if self.on_done is not None:
                            self.on_done()
                        return
            except FileNotFoundError:
                # File may be rotated; wait for it to reappear.
                pass
            except OSError:
                pass

            time.sleep(self.poll_interval)

    def _drain(self, handle: IO[bytes], offset: int) -> int:
        """Emit every complete line the handle yields; return the resume offset.

        The offset follows the bytes actually consumed, newline or not, while
        :attr:`_pending` keeps whatever came after the last one: the next poll
        resumes mid-line and joins the two halves instead of reading the tail
        twice.
        """
        while not self._stop.is_set():
            chunk = handle.read(self.chunk_bytes)
            if not chunk:
                break
            offset = handle.tell()
            data = self._pending + chunk
            cut = data.rfind(_NEWLINE)
            if cut < 0:
                # One line longer than the chunk: hold it and read on.
                self._pending = data
                continue
            self._pending = data[cut + 1:]
            for raw in data[:cut].split(_NEWLINE):
                self._line_no += 1
                self.on_line(_text(raw), self._line_no)
        return offset
