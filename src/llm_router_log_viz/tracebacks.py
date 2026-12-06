"""The traceback a router log writes under the line that failed.

Every other reader of this log claims lines that *open* with a timestamp: the
request ledger, the host probes, the diagnostics counters, the routing
decisions and the request bodies. Python writes the rest. A record whose
handler caught an exception prints its message and then the traceback beneath
it, and not one of those lines carries a timestamp:

.. code-block:: text

    2026-12-06 04:49:49,712 ERROR __main__: Failed to start the server
    Traceback (most recent call last):
      File "/mnt/data2/.../llm_router_api/rest_api.py", line 176, in main
        run_gunicorn_server(
      ...
    redis.exceptions.ConnectionError: Error -2 connecting to http://10.0.0.5:6379. ...
    2026-12-06 04:53:23,219 WARNING __main__: VERBOSE MODE IS ON: ...

So a reader that only looks at timestamped lines never sees it -- and this is
the one place the log says *where* the router died. On the 2026-12-06 log the
counters alone read ``boot x3`` next to one ``start_failed``; this says that the
first of those boots died in ``redis_based_interface._clear_buffers`` because
the Redis at ``http://192.168.100.67:6379`` did not resolve, and that the name
lookup had already failed once underneath it (``socket.gaierror``), which is why
the block reads as two chained tracebacks.

A request body quotes tracebacks too -- the agent's tool outputs are full of
them -- so the reader is only ever fed the lines that survived the block gate
in :meth:`~llm_router_log_viz.conversations.PayloadBlockReader.is_body_line`:
a ``Traceback`` inside a logged body is a quote of somebody's terminal, not a
crash of this router.

Two rules do all the work:

- a line that opens with a timestamp ends the block being accumulated, and the
  record above it owns what was accumulated;
- a frame whose file lives in the router's own tree is a frame worth naming;
  the same frame inside ``site-packages`` is one of twenty.

Everything the block says is kept as counts plus the frames themselves, and the
frames travel only with the detailed snapshot: a log of 398 MB answers
"why did this boot fail" with fifty-odd lines, and the SSE delta must not carry
them twice a second.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from .parser import strip_request_context

#: A log record opens with its timestamp. Everything between two records belongs
#: to the record above it -- that is where Python writes the traceback.
_RECORD_OPEN_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}")
_RECORD_RE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d{1,6})?)\s+"
    r"(?P<level>[A-Z]+)\s+(?P<logger>\S+?):\s?(?P<msg>.*)$"
)
_OPENER = "Traceback (most recent call last):"
#: The sentence Python writes between two chained tracebacks. Neither is a frame
#: and neither is an exception, so both are recognised by name.
_CHAIN_LINKS = frozenset({
    "During handling of the above exception, another exception occurred:",
    "The above exception was the direct cause of the following exception:",
})
_FRAME_RE = re.compile(
    r"^\s+File \"(?P<path>[^\"]+)\", line (?P<line>\d+)(?:, in (?P<func>.*?))?\s*$"
)
#: The head of an exception line is a dotted path and nothing else, so
#: ``Error processing line 1 of .../x.pth:`` is a note and not a class.
_EXCEPTION_RE = re.compile(r"^[A-Za-z_][\w.]*$")
#: The router's own tree. This whole app reads logs *of* llm-router, so naming
#: the package is honest: a frame in it is a frame a maintainer can open.
_ROUTER_RE = re.compile(r"llm_router_api[/\\]|llm_router[/\\]|llm-router[/\\]")
#: Everything a framework installed for the router rather than wrote for it.
_LIB_RE = re.compile(
    r"[/\\](?:site|dist)-packages[/\\]|^/usr/(?:local/)?lib(?:64)?/python\d"
)

#: How many tracebacks to keep. They are written once per failure, and a log of
#: 398 MB holds one.
MAX_TRACEBACKS = 24
#: Frames kept per traceback; Python prints every frame of every library it
#: walked through, and the tail of a redis retry chain says nothing new.
MAX_FRAMES = 60
#: Caps on one accumulated block, so a stray multi-line record cannot grow it.
MAX_BLOCK_LINES = 2000
MAX_BLOCK_BYTES = 512 * 1024
#: A source line is whatever the router had on that line of code; the exception
#: detail runs to the end of the sentence. Both are clipped, not wrapped.
SOURCE_CLIP = 200
DETAIL_CLIP = 400
NOTE_CLIP = 200
MAX_NOTES = 8


def _where(path: str) -> str:
    """``router`` / ``lib`` / ``local`` -- whose code this frame is."""
    if _ROUTER_RE.search(path or ""):
        return "router"
    if _LIB_RE.search(path or ""):
        return "lib"
    return "local"


def _clip(text: str, cap: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= cap else text[:cap]


def _exception_of(text: str) -> Dict[str, str]:
    """Split ``redis.exceptions.ConnectionError: Error -2 connecting to ...``."""
    head, sep, rest = text.partition(":")
    if sep and _EXCEPTION_RE.match(head.strip()):
        return {"class": head.strip(), "detail": _clip(rest, DETAIL_CLIP)}
    return {"class": "", "detail": _clip(text, DETAIL_CLIP)}


def parse_traceback(
    lines: List[str],
    trigger: Optional[Dict] = None,
    line_no: int = 0,
) -> Optional[Dict]:
    """One accumulated block of continuation lines, or ``None``.

    Returns the record it was written under, the exception that was raised, the
    exceptions it was chained to, every frame with the code line under it, and
    how those frames divide between the router's own tree and the libraries.

    Indentation is relative, not absolute: the ``Traceback`` line of the block
    sets the column every frame is deeper than, so a traceback printed *inside*
    another one -- which is how a ``.pth`` file that failed to load reads -- is
    parsed as well as one printed at column 0.
    """
    sections: List[Dict] = []
    notes: List[str] = []
    dropped_frames = 0
    base = 0
    for raw in lines:
        text = (raw or "").rstrip()
        if not text.strip():
            continue
        stripped = text.strip()
        indent = len(text) - len(text.lstrip())
        if stripped == _OPENER:
            base = indent
            sections.append({"frames": [], "exception": None})
            continue
        if stripped in _CHAIN_LINKS:
            continue
        current = sections[-1] if sections else None
        if indent <= base:
            # No deeper than the block itself, so it is not a frame: it is the
            # exception that ends the section above it, or text under it.
            if current is None:
                if len(notes) < MAX_NOTES:
                    notes.append(_clip(stripped, NOTE_CLIP))
                continue
            if current["exception"] is None:
                current["exception"] = _exception_of(stripped)
            elif len(notes) < MAX_NOTES:
                notes.append(_clip(stripped, NOTE_CLIP))
            continue
        match = _FRAME_RE.match(text)
        if match is not None:
            if current is None:
                continue
            if len(current["frames"]) >= MAX_FRAMES:
                dropped_frames += 1
                continue
            current["frames"].append({
                "path": match.group("path"),
                "line": int(match.group("line")),
                "func": (match.group("func") or "").strip(),
                "source": "",
                "where": _where(match.group("path")),
            })
            continue
        if current is not None and current["frames"]:
            current["frames"][-1]["source"] = _clip(text, SOURCE_CLIP)

    if not sections:
        return None
    frames = [frame for section in sections for frame in section["frames"]]
    raised = sections[-1]["exception"] or {"class": "", "detail": ""}
    causes = [
        section["exception"]
        for section in sections[:-1]
        if section["exception"] is not None
    ]
    trigger = trigger or {}
    return {
        "line": line_no or trigger.get("line") or 0,
        "ts": trigger.get("ts") or "",
        "level": trigger.get("level") or "",
        "logger": trigger.get("logger") or "",
        "message": trigger.get("message") or "",
        "exception": raised,
        "causes": causes,
        "chain": len(sections),
        "frames": frames,
        "dropped_frames": dropped_frames,
        "notes": notes,
        "lines": len(lines),
        "frame_counts": {
            "total": len(frames),
            "router": sum(1 for frame in frames if frame["where"] == "router"),
            "lib": sum(1 for frame in frames if frame["where"] == "lib"),
            "local": sum(1 for frame in frames if frame["where"] == "local"),
        },
    }


def _trigger_of(text: str, line_no: int) -> Dict:
    """The record a traceback would be written under."""
    match = _RECORD_RE.match(strip_request_context(text))
    if match is None:
        return {"ts": "", "level": "", "logger": "", "message": _clip(text, DETAIL_CLIP),
                "line": line_no}
    return {
        "ts": match.group("ts") or "",
        "level": match.group("level") or "",
        "logger": match.group("logger") or "",
        "message": _clip(match.group("msg") or "", DETAIL_CLIP),
        "line": line_no,
    }


class TracebackReader:
    """Claims the lines a router log writes *under* a record.

    Fed with the lines that already passed the body gate, so it sees the whole
    log except what the request bodies quote. A block ends on the next record;
    whether it was a traceback is decided once, at the end.
    """

    def __init__(self, max_lines: int = MAX_BLOCK_LINES, max_bytes: int = MAX_BLOCK_BYTES) -> None:
        self.max_lines = int(max_lines)
        self.max_bytes = int(max_bytes)
        self.tracebacks: List[Dict] = []
        #: Blocks of continuation lines seen, and how many of them said nothing.
        self.groups = 0
        self.unclaimed = 0
        self.dropped = 0
        #: Continuation lines a kept traceback accounted for.
        self.claimed_lines = 0
        #: Lines buffered under a record, i.e. the lines of the file this reader
        #: took. Not the same number as ``claimed_lines``, which counts only the
        #: lines a traceback that was *kept* parsed -- but it is the one that
        #: says which lines were read here, line by line, while they arrive.
        self.read_lines = 0
        self._buffer: List[str] = []
        self._bytes = 0
        self._start_line = 0
        self._trigger: Optional[Dict] = None

    @property
    def pending(self) -> bool:
        return bool(self._buffer)

    def _reset(self) -> None:
        self._buffer = []
        self._bytes = 0

    def _flush(self) -> Optional[Dict]:
        if not self._buffer:
            return None
        self.groups += 1
        block, self._buffer = self._buffer, []
        self._bytes = 0
        parsed = parse_traceback(block, trigger=self._trigger, line_no=self._start_line)
        if parsed is None:
            self.unclaimed += 1
            return None
        self.tracebacks.append(parsed)
        del self.tracebacks[:-MAX_TRACEBACKS]
        self.claimed_lines += parsed["lines"]
        return parsed

    def feed(self, line: str, line_no: int = 0) -> Optional[Dict]:
        """Feed one line; return the traceback this line closed, if any."""
        text = strip_request_context(line)
        if _RECORD_OPEN_RE.match(text):
            # The record itself is a line of the log with a timestamp of its own,
            # so it is not counted here: whatever claims it, claims it as itself.
            closed = self._flush()
            self._start_line = line_no
            self._trigger = _trigger_of(text, line_no)
            return closed
        if self._trigger is None:
            # Nothing above it: the log starts mid-block, or the first record
            # came later. A traceback with no owner names no request and no boot.
            return None
        self._buffer.append(text)
        self.read_lines += 1
        self._bytes += len(text) + 1
        if len(self._buffer) > self.max_lines or self._bytes > self.max_bytes:
            self.dropped += 1
            self._reset()
        return None

    def flush(self) -> Optional[Dict]:
        """Close the block at end of file, for a tail that stops growing."""
        return self._flush()

    def snapshot(self, detailed: bool = True) -> Dict:
        """The kept tracebacks; the frames ride along only when *detailed*."""
        items = []
        for item in self.tracebacks:
            view = {key: value for key, value in item.items() if key != "frames"}
            if detailed:
                view["frames"] = list(item["frames"])
            items.append(view)
        counts = [item["frame_counts"] for item in self.tracebacks]
        return {
            "items": items,
            "totals": {
                "tracebacks": len(self.tracebacks),
                "lines": self.claimed_lines,
                "frames": sum(count["total"] for count in counts),
                "router_frames": sum(count["router"] for count in counts),
                "groups": self.groups,
                "unclaimed": self.unclaimed,
                "dropped": self.dropped,
            },
        }
