"""Codex agent histories recovered from logged request bodies.

llm-router logs every prepared ``v1/responses`` request as an indented JSON
body, so the conversation the Codex CLI sent -- developer instructions, the
user prompt, reasoning blocks, assistant messages, tool calls and their
outputs -- is already in the log. This module turns those bodies into a
browsable history:

- :class:`PayloadBlockReader` reassembles one request body from the log lines
  it spans (same recovery rule the ``llm-router-plugins`` eval exporter uses);
- :func:`iter_log_records` / :func:`collect_log_files` walk a file or a
  directory of rotated logs, oldest rotation first;
- :class:`ConversationIndex` groups requests into **sessions**
  (``client_metadata.thread_id``), chains them into **runs** (a request whose
  ``input`` extends the previous one) and stores every item once, keyed by its
  stable id -- one measured session repeats the same 1241 items 97 times.

A request also carries the CLI's own description of itself: the router
flattens the request headers into ``client_metadata``, and
``x-codex-turn-metadata`` is an escaped JSON document saying which context
window the request belongs to, whether its history was new, which sandbox it
ran in and -- most usefully -- the workspace it ran in, with the remote, the
commit and whether the tree was dirty.

The line below each body is the router's answer to it: a ``Codex routing:``
decision, optionally preceded by ``Codex routing memory not written:`` naming
the reason the memory that decision consulted refused to be written back.

Only summaries live in memory: a request keeps its decision, its counters and
the ids it carried; item texts are projected once through
:mod:`payload_items`. The raw body behind the detail drawer is fetched on
demand (byte offset, cached body or a rescan), which is what lets a 300 MB
corpus be pointed at without loading it.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from collections import Counter, deque
from pathlib import Path
from typing import Any, Deque, Dict, Iterator, List, Optional, Tuple

from .events import parse_ts_epoch
from .parser import (
    MemorySkipBuffer,
    is_codex_routing_line,
    parse_codex_routing_line,
    request_context_id,
    strip_request_context,
)
from .payload_items import ITEM_TEXT_CAP, clip, compact_item, session_meta
from .events import parse_ts_epoch

#: ``2026-10-09 04:57:14,037 INFO logger.name: message``
LOG_LINE_RE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d{1,6})?)\s+"
    r"(?P<level>[A-Z]+)\s+(?P<logger>\S+?):\s?(?P<msg>.*)$"
)
# The root object of a pretty-printed body closes at column 0; an indented
# ``  }`` is an inner object and must not close the block.
BLOCK_CLOSE = "}"

MAX_SESSIONS = 400
MAX_STEPS_PER_SESSION = 4000
MAX_ITEMS_PER_SESSION = 6000
#: Raw bodies kept for the deep-dive drawer when the source is a live tail
#: (a tail knows line numbers, not byte offsets).
MAX_BODY_CACHE = 96
MAX_BODY_CACHE_BYTES = 48 * 1024 * 1024
#: Items a request may lose or gain without breaking the run chain (Codex
#: prunes encrypted reasoning items between turns).
RUN_PRUNE_TOLERANCE = 8
#: Ids kept per step; the chain rule only ever compares a prefix.
MAX_STEP_IDS = 1000
MAX_CONTEXT_POINTS = 160
MAX_DECISION_BACKLOOK = 64
BLOCK_MAX_LINES = 200_000
BLOCK_MAX_BYTES = 24 * 1024 * 1024
#: How many *lines* one rescan may read. It is not a count of blocks: a body of
#: 5 000 lines is one block, and the walk that looks for it has to cross every
#: line above it. So this is the reader's own cap on how long a body may be.
MAX_RESCAN_LINES = BLOCK_MAX_LINES
AUX_MODES = ("aux_title", "compaction")
#: The header the Codex CLI fills with a JSON description of the turn; the
#: router flattens request headers into ``client_metadata``, so it arrives as
#: an escaped string rather than an object.
TURN_METADATA_KEY = "x-codex-turn-metadata"
#: How much of a commit hash to keep. Twelve is what ``git log --oneline`` shows.
COMMIT_SHORT = 12


# --------------------------------------------------------------- block reader
def _opens_body(match: Optional["re.Match"]) -> bool:
    """True when a matched log line's message ends with the ``{`` of a body."""
    return match is not None and match.group("msg").rstrip().endswith("{")


class PayloadBlockReader:
    """Reassembles the pretty-printed request body a router log is made of.

    A body starts on a log line whose message ends with ``{`` and ends on a lone
    ``}``. A line that looks like a log line *inside* the body means another
    logger interleaved with it, so the block is dropped and counted rather than
    guessed at -- the same rule ``scripts/plugins/auto_codex/eval`` applies.
    """

    def __init__(self, max_lines: int = BLOCK_MAX_LINES, max_bytes: int = BLOCK_MAX_BYTES) -> None:
        self.max_lines = int(max_lines)
        self.max_bytes = int(max_bytes)
        self.blocks = 0
        self.dropped = 0
        self.truncated = 0
        #: How the file is made: the log line that opened a body, the lines that
        #: sat inside it and the ``}`` that closed it. Kept because the rest of
        #: the log is accounted for against them -- of 484 602 lines of
        #: ``sample_logs_3``, 114 opened a body, 480 892 sat inside one and 114
        #: closed it.
        self.open_lines = 0
        self.body_lines = 0
        self.close_lines = 0
        self._buffer: List[str] = []
        self._start_line = 0
        self._start_ts = ""
        self._start_offset: Optional[int] = None
        self._bytes = 0
        #: Set by the line that closed a block, for :meth:`is_body_line`.
        self._just_closed = False

    @property
    def pending(self) -> bool:
        return bool(self._buffer)

    def is_body_line(self, line: str) -> bool:
        """True when *line* belonged to a request body, not to the log stream.

        Call it with the line that was just :meth:`feed`: while a body is still
        buffered, every line it has not closed belongs to it; a line that looks
        like a log line instead made the reader *drop* the block, so that line
        really did come from another logger. The line that *closed* the block
        belongs to it as well -- the bare ``}``, wearing the request marker the
        router tags it with, is the last line of the body and not a log line.

        This matters because a body quotes whatever the agent had read: a README
        documenting the ``Codex routing:`` format, a tool output that pasted a
        log, a source file with ``mode= %s`` in it. One recorded log holds 334
        ``Codex routing:`` lines of which 48 sit inside bodies. It also matters
        to the readers behind the gate: of the 484 602 lines of the 2026-12-06
        log, 480 892 are body lines, 114 are the closers and 53 are the
        traceback of a boot that would not start.
        """
        if self._just_closed:
            self._just_closed = False
            return True
        return bool(self._buffer) or _opens_body(LOG_LINE_RE.match(strip_request_context(line)))

    def _reset(self) -> None:
        self._buffer = []
        self._start_line = 0
        self._start_ts = ""
        self._start_offset = None
        self._bytes = 0

    def feed(
        self,
        line: str,
        line_no: int = 0,
        offset: Optional[int] = None,
        request_id: str = "",
    ) -> Optional[Dict]:
        """Feed one log line; return the completed block, if this line closed it.

        *request_id* is the id the router tagged this very line with, lifted by
        the caller before the marker is stripped -- the marker is the only place
        it is written. The reader keeps it to name the body the line closed: the
        ``}`` that ends a request body carries the id of the request whose body
        it was, so a block is labelled with the router's own number for it even
        when no ``Codex routing:`` line survives below the body.
        """
        # The marker comes off first: the router tags the line it just wrote
        # with the request it belongs to, the closing ``}`` of a body included,
        # and ``} [request_id=...]`` is not the ``}`` the block ends on.
        line = strip_request_context(line)
        match = LOG_LINE_RE.match(line)
        self._just_closed = False
        if self._buffer:
            if line.rstrip() == BLOCK_CLOSE:
                self._just_closed = True
                self.close_lines += 1
                block = {
                    "line": self._start_line,
                    "ts": self._start_ts,
                    "offset": self._start_offset,
                    "request_id": request_id,
                    # The buffer holds the lines *after* the opening brace, so
                    # the root object is closed here rather than by a log line.
                    "text": "\n".join(self._buffer) + "\n}",
                }
                self._reset()
                self.blocks += 1
                return block
            if match is not None:
                self.dropped += 1
                self._reset()
                return None
            self._buffer.append(line)
            self.body_lines += 1
            self._bytes += len(line)
            if len(self._buffer) > self.max_lines or self._bytes > self.max_bytes:
                self.truncated += 1
                self._reset()
            return None
        if _opens_body(match):
            self._start_line = line_no
            self._start_ts = match.group("ts") or ""
            self._start_offset = offset
            self._buffer = ["{"]
            self._bytes = 1
            self.open_lines += 1
        return None


def iter_log_records(path: Any, reader: Optional[PayloadBlockReader] = None) -> Iterator[Dict]:
    """Yield ``{"kind": "payload" | "decision", ...}`` records of one log file.

    The file is read in binary so the offset carried by every payload record is
    a real byte position the drawer can seek back to later. Decision records are
    interleaved because the ``Codex routing:`` line belongs to the request that
    was just logged above it.
    """
    reader = reader if reader is not None else PayloadBlockReader()
    memory = MemorySkipBuffer()
    with open(path, "rb") as handle:
        number = 0
        while True:
            offset = handle.tell()
            raw = handle.readline()
            if not raw:
                break
            number += 1
            text = raw.decode("utf-8", "replace").rstrip("\n")
            # The id is lifted before the marker is stripped, because the marker
            # is the only place the router writes it.
            request_id = request_context_id(text) or ""
            # The router's request marker is off before anybody reads the line:
            # the block reader needs the bare ``}`` and the decision below it
            # needs its last field to be the field, not the marker.
            line = strip_request_context(text)
            # Fed before anything else reads the line: a refusal is claimed only
            # by the decision on the very next one, and only the distance
            # between them says whether that decision ever arrived.
            memory.feed(line)
            block = reader.feed(line, line_no=number, offset=offset, request_id=request_id)
            if block is not None:
                yield {"kind": "payload", **block}
            elif not reader.is_body_line(line):
                # A `Codex routing:` line inside a body is a quote, not a
                # decision; the refusal above it names no request of its own.
                decision = parse_codex_routing_line(line, line_no=number)
                if decision is not None:
                    # The decision names the request it answered -- its own id,
                    # not the one below it, because the body was already closed.
                    decision.request_id = request_id
                    record = decision.to_dict()
                    reason = memory.take()
                    if reason:
                        record["memory_skip"] = reason
                    yield {"kind": "decision", "decision": record, "line": number, "ts": decision.ts}


def _rotation_index(name: str) -> int:
    match = re.search(r"\.log\.(\d+)$", name)
    return int(match.group(1)) if match else 0


def collect_log_files(path: Any) -> List[Path]:
    """Router log files behind ``--conversations``, oldest rotation first.

    ``logrotate`` keeps the live body in ``x.log`` and pushes older ones to
    ``x.log.1``, ``x.log.2``, ..., so the rotation number sorts *descending*:
    walking the directory alphabetically would read a session newest-first and
    chain its runs backwards.
    """
    target = Path(path)
    if target.is_file():
        return [target]
    if not target.is_dir():
        return []
    files = [p for p in target.rglob("*") if p.is_file() and ".log" in p.name]
    return sorted(files, key=lambda p: (str(p.parent), p.name.rsplit(".log", 1)[0], -_rotation_index(p.name)))


def _loads_body(text: str) -> Optional[Dict]:
    try:
        parsed = json.loads(text)
    except (ValueError, RecursionError):
        return None
    return parsed if isinstance(parsed, dict) else None


def read_block_at(path: Any, offset: int, line_no: int = 1) -> Optional[Dict]:
    """The request body that starts at ``offset`` in *path* (None if unreadable).

    A seek, so this is the fast route: the walk that fills the index from a
    corpus knows the byte every body was read at, and the drawer goes straight
    back to it. A live tail knows line numbers only, and that is the route
    :func:`find_block` is for.
    """
    reader = PayloadBlockReader()
    with open(path, "rb") as handle:
        handle.seek(int(offset))
        number = int(line_no) - 1
        limit = number + MAX_RESCAN_LINES
        while number < limit:
            raw = handle.readline()
            if not raw:
                break
            number += 1
            block = reader.feed(
                raw.decode("utf-8", "replace").rstrip("\n"), line_no=number, offset=None
            )
            if block is not None:
                return block
    return None


def find_block(path: Any, line_no: int) -> Optional[Dict]:
    """The request body logged at line *line_no*, found by walking the file.

    Two walks: the first to the line the body is logged at -- which is the only
    bound this one needs, because a body of 5 000 lines starts every 5 000 lines
    and the file says where each of them is -- and the second to read the body
    itself, however long it is.

    It used to stop after ``MAX_RESCAN_BLOCKS`` *lines*, a cap written as though
    it counted blocks. A body runs to 5 000 lines, so 20 000 lines reached the
    fourth body of a log and no further: of the 114 requests ``sample_logs_3``
    logs the drawer could reassemble **one**, and the other 113 answered
    ``payload niedostępny`` -- from the one place the raw body is shown.
    """
    reader = PayloadBlockReader()
    target = int(line_no)
    with open(path, "rb") as handle:
        number = 0
        while number < target - 1:
            raw = handle.readline()
            if not raw:
                return None
            number += 1
            reader.feed(raw.decode("utf-8", "replace").rstrip("\n"), line_no=number)
        limit = target - 1 + MAX_RESCAN_LINES
        while number < limit:
            raw = handle.readline()
            if not raw:
                return None
            number += 1
            block = reader.feed(raw.decode("utf-8", "replace").rstrip("\n"), line_no=number)
            if block is not None:
                # A block that opened above the line asked for means that line is
                # inside somebody else's body, not the start of one.
                return block if block["line"] == target else None
    return None


# ------------------------------------------------------------------- decisions
# Fields that make a decision worth keeping. ``model`` is deliberately absent:
# an exported document repeats the backend on every request, routed or not.
_DECISION_FIELDS = (
    "mode", "source", "layer", "similarity", "class", "reason",
    "evidence", "memory", "semantic", "error", "gold_label",
)


def normalize_decision(raw: Optional[Dict]) -> Optional[Dict]:
    """Flatten a parsed ``Codex routing:`` line or an exported ``decision``.

    Both shapes carry the same idea under different names (``request_class`` vs
    ``class``); the exported document additionally knows ``layer`` and the
    ``gold_label`` the routing evaluation labelled the request with.
    """
    if not raw:
        return None
    mode = raw.get("mode")
    decision = {
        "mode": mode or None,
        "source": raw.get("source") or None,
        "model": raw.get("model") or None,
        "layer": raw.get("layer") or None,
        "similarity": raw.get("similarity"),
        "class": raw.get("class") or raw.get("request_class") or None,
        "reason": raw.get("reason") or None,
        "evidence": raw.get("evidence") or None,
        "memory": raw.get("memory") or None,
        "semantic": raw.get("semantic") or None,
        "error": raw.get("error") or None,
        "gold_label": raw.get("gold_label") or None,
        # Not a verdict: the reason the memory behind `memory` was not written.
        "memory_skip": raw.get("memory_skip") or None,
        # Not a verdict either: the id the router gives the request this
        # decision answered, so a request can be grepped for in the log.
        "request_id": raw.get("request_id") or None,
        "ts": raw.get("ts") or None,
        "line_no": raw.get("line_no") or 0,
    }
    # Only the *verdict* fields count here: an exported document repeats the
    # backend ``model`` on every request, and the gold export can carry nothing
    # but ``gold_label`` (the router never decided, the evaluation did) — which
    # is still worth attaching to the request instead of throwing away.
    if not any(decision[field] is not None for field in _DECISION_FIELDS):
        return None
    return decision


def _float(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _similarity(value: Any) -> Optional[float]:
    number = _float(value)
    return None if number is None else round(number, 3)


def _int_field(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _epoch_ms(value: Any) -> Optional[float]:
    """Milliseconds since the epoch, as the seconds the rest of the module uses."""
    millis = _float(value)
    return None if millis is None else millis / 1000.0


def _turn_metadata(metadata: Dict) -> Dict:
    """The JSON document the CLI hides inside ``x-codex-turn-metadata``.

    The router flattens the request's headers into ``client_metadata``, so the
    CLI's own description of the turn arrives as an escaped string. It says
    which context window the request belongs to, whether the history behind it
    was new, which sandbox it ran in and which workspace — with the remote, the
    commit and whether the tree was dirty.
    """
    raw = metadata.get(TURN_METADATA_KEY)
    if not isinstance(raw, str) or not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _workspace(workspaces: Any) -> Tuple[str, Dict]:
    """The one workspace a turn ran in, as ``(path, facts)``.

    Codex reports a map, and a turn is run from one directory, so the first
    entry is the answer; anything else is kept by the caller's own accounting.
    """
    if not isinstance(workspaces, dict) or not workspaces:
        return "", {}
    path = next(iter(workspaces))
    facts = workspaces.get(path)
    return path, (facts if isinstance(facts, dict) else {})


def _effort(payload: Dict, turn: Dict) -> str:
    """How much thinking the request asked the model for.

    The CLI says it twice -- as ``reasoning.effort`` on the request itself and
    as ``reasoning_effort`` in the turn metadata it hides in the headers. On
    the measured log the two agree on 113 of 114 requests; the one that
    disagrees is the compaction call, which carries a turn effort of none and
    is sent with ``xhigh`` anyway, so the request wins.
    """
    reasoning = payload.get("reasoning")
    effort = reasoning.get("effort") if isinstance(reasoning, dict) else None
    return str(effort or turn.get("reasoning_effort") or "")


# ---------------------------------------------------------------------- index
class ConversationIndex:
    """Sessions, runs and items recovered from Codex request bodies."""

    def __init__(
        self,
        live_source: Optional[str] = None,
        max_sessions: int = MAX_SESSIONS,
        max_steps: int = MAX_STEPS_PER_SESSION,
        max_items: int = MAX_ITEMS_PER_SESSION,
        body_cache: int = MAX_BODY_CACHE,
        body_cache_bytes: int = MAX_BODY_CACHE_BYTES,
    ) -> None:
        self.live_source = live_source
        self.max_sessions = int(max_sessions)
        self.max_steps = int(max_steps)
        self.max_items = int(max_items)
        self.body_cache = int(body_cache)
        self.body_cache_bytes = int(body_cache_bytes)
        self.lock = threading.RLock()
        self.sessions: Dict[str, Dict] = {}
        self.session_order: List[str] = []
        self.steps: List[Dict] = []
        self.files: List[Dict] = []
        self.scanning: Optional[Dict] = None
        self.totals: Counter = Counter()
        self._bodies: Deque[Tuple[str, str]] = deque()
        self._body_bytes = 0
        self._reader = PayloadBlockReader()
        #: The refusal of a routing memory, held for the decision below it.
        self._pending_memory = MemorySkipBuffer()

    # ------------------------------------------------------------- live path
    @property
    def reader(self) -> PayloadBlockReader:
        """The live-tail block reader (counters are useful in the UI)."""
        return self._reader

    def ingest_line(self, line: str, line_no: int = 0, source: Optional[str] = None) -> Optional[Dict]:
        """Feed one line of the tail; return the step when a body completed.

        Decision lines are handled here as well: they follow their request, so
        attaching on arrival keeps the pairing in stream order.
        """
        source = source or self.live_source
        # The id is lifted before the marker is stripped, because the marker is
        # the only place the router writes it.
        request_id = request_context_id(line) or ""
        # Off with the router's request marker: the body closes on a bare ``}``
        # and the decision below it ends on its last field.
        line = strip_request_context(line)
        # Fed before anything else reads the line: a refusal of a routing memory
        # is claimed only by the decision on the very next one, and only the
        # distance between them says whether that decision ever arrived.
        self._pending_memory.feed(line)
        block = self._reader.feed(line, line_no=line_no, offset=None, request_id=request_id)
        step = None
        if block is not None:
            payload = _loads_body(block["text"])
            if payload is not None:
                step = self.add_payload(
                    source=source or "?",
                    line=block["line"],
                    ts=block["ts"],
                    payload=payload,
                    body=block["text"],
                    request_id=request_id,
                )
        elif not self._reader.is_body_line(line) and is_codex_routing_line(line):
            # A `Codex routing:` line inside a body is a quote, not a decision;
            # the refusal above it names no request of its own.
            parsed = parse_codex_routing_line(line, line_no=line_no)
            if parsed is not None:
                # The decision names the request it answered -- its own id, not
                # the one below it, because the body was already closed.
                parsed.request_id = request_id
                record = parsed.to_dict()
                reason = self._pending_memory.take()
                if reason:
                    record["memory_skip"] = reason
                self.add_decision(record, source=source)
        return step

    def is_body_line(self, line: str) -> bool:
        """True when *line* is part of a logged request body, not a log line.

        Ask after :meth:`ingest_line` has fed it. The router spreads one request
        over many lines and a body quotes whatever the agent had read, so those
        lines carry no routing decision, no provider line and no diagnostics.
        """
        return self._reader.is_body_line(line)

    # ------------------------------------------------------------- deep view
    def _remember_body(self, key: Tuple[str, int], text: str) -> None:
        self._bodies.append((key, text))
        self._body_bytes += len(text)
        while self._bodies and (
            len(self._bodies) > self.body_cache or self._body_bytes > self.body_cache_bytes
        ):
            _, old = self._bodies.popleft()
            self._body_bytes -= len(old)

    def _cached_body(self, key: Tuple[str, int]) -> Optional[str]:
        for candidate, text in reversed(self._bodies):
            if candidate == key:
                return text
        return None

    # ------------------------------------------------------------ ingestion
    def add_payload(
        self,
        source: str,
        line: int,
        ts: str,
        payload: Dict,
        offset: Optional[int] = None,
        body: Optional[str] = None,
        doc_file: Optional[str] = None,
        request_id: str = "",
    ) -> Optional[Dict]:
        """Record one request body and the items it carried.

        Returns the step, or ``None`` when the body is not a dict, the session
        is full, or the same request was already recorded (the corpus ships
        rotated logs *and* copies of them, so duplicates are counted, not
        stored twice).
        """
        if not isinstance(payload, dict):
            return None
        items = payload.get("input")
        if not isinstance(items, list):
            items = []
        metadata = payload.get("client_metadata")
        metadata = metadata if isinstance(metadata, dict) else {}
        turn = _turn_metadata(metadata)
        repo_path, repo = _workspace(turn.get("workspaces"))
        remote = ""
        urls = repo.get("associated_remote_urls")
        if isinstance(urls, dict) and urls:
            remote = str(next(iter(urls.values())) or "")
        commit = str(repo.get("latest_git_commit_hash") or "")[:COMMIT_SHORT]
        dirty = repo.get("has_changes")
        thread = (
            metadata.get("thread_id")
            or metadata.get("session_id")
            or payload.get("prompt_cache_key")
            or "unknown"
        )
        epoch = parse_ts_epoch(ts or "")
        with self.lock:
            session = self._session(str(thread), source)
            dedupe_key = (ts, line, len(items))
            if dedupe_key in session["keys"]:
                self.totals["duplicates"] += 1
                return None
            if len(session["steps"]) >= self.max_steps:
                self.totals["steps_capped"] += 1
                return None
            seq = len(session["steps"]) + 1
            step: Dict[str, Any] = {
                "seq": seq,
                "source": source,
                "source_name": Path(source).name if source else "?",
                "line": int(line or 0),
                "offset": offset,
                "doc_file": doc_file,
                "ts": ts or "",
                "epoch": epoch,
                # The router's own number for this request, from the ``}`` that
                # closed the body it was logged as. Empty for an exported corpus,
                # which knows the request but not the router's id for it.
                "request_id": request_id or "",
                "session": session["id"],
                "model": str(payload.get("model") or "-"),
                # What the request asked the backend for. The build that logs
                # bodies says it here and not on the ``[POST]`` line, and
                # `DashboardState` carries it over to the request record.
                "stream": payload.get("stream")
                if isinstance(payload.get("stream"), bool) else None,
                "thread": str(thread),
                "turn_id": metadata.get("turn_id") or None,
                "root_turn_id": metadata.get("root_turn_id") or None,
                "cache_key": payload.get("prompt_cache_key") or None,
                # What the CLI said about the turn, not what the router decided.
                "request_kind": str(turn.get("request_kind") or ""),
                "window": _int_field(turn.get("window_number")),
                "window_id": str(
                    turn.get("context_window_id") or metadata.get("x-codex-window-id") or ""
                ),
                "installation": str(
                    turn.get("installation_id") or metadata.get("x-codex-installation-id") or ""
                ),
                "repo": repo_path,
                "repo_remote": remote,
                "repo_commit": commit,
                "repo_dirty": bool(dirty) if dirty is not None else None,
                # Not every turn runs in a checkout: the CLI says `projectless`
                # instead of naming a workspace, which is why a session can have
                # no repository at all.
                "workspace_kind": str(turn.get("workspace_kind") or ""),
                "history_init": str(turn.get("history_initialization") or ""),
                "turn_start_epoch": _epoch_ms(turn.get("turn_started_at_unix_ms")),
                "item_ids": [str(item.get("id") or "") for item in items if isinstance(item, dict)][
                    :MAX_STEP_IDS
                ],
                "n_items": len(items),
                "n_tools": len(payload.get("tools") or []),
                # A tool declaration need not carry a name: the web-search tool
                # arrives as ``{"type": "web_search", "external_web_access": true}``.
                "tools": [
                    str(tool.get("name") or tool.get("type") or "?")
                    for tool in (payload.get("tools") or [])
                    if isinstance(tool, dict)
                ][:24],
                # What the request asked the model for, next to what it did.
                "effort": _effort(payload, turn),
                # Why the CLI rewrote its own history, when it did.
                "compaction": turn.get("compaction")
                if isinstance(turn.get("compaction"), dict) else None,
                "has_text": bool(payload.get("text")),
                "instructions_chars": len(payload.get("instructions") or ""),
                "instructions_hash": _hash(payload.get("instructions")),
                "reasoning": payload.get("reasoning") if isinstance(payload.get("reasoning"), dict) else {},
                "kb": 0,
                "decision": None,
                "recorded": None,
                "routed": False,
                "tool_calls": {},
                "category_counts": {},
                "exit_counts": {},
                "prompt": "",
                "delta": 0,
                "turn": 0,
                "run": 0,
            }
            session["keys"].add(dedupe_key)
            session["steps"].append(step)
            self.steps.append(step)
            session["source_counts"][source] += 1
            session["model_counts"][step["model"]] += 1
            if step["window_id"]:
                session["window_ids"].add(step["window_id"])
            if step["request_kind"]:
                session["request_kinds"][step["request_kind"]] += 1
            if step["workspace_kind"]:
                session["workspace_kinds"][step["workspace_kind"]] += 1
            if step["effort"]:
                session["effort_counts"][step["effort"]] += 1
            if step["repo"]:
                repo = session["repos"].setdefault(step["repo"], {
                    "path": step["repo"],
                    "remote": step["repo_remote"],
                    "commits": set(),
                    "requests": 0,
                    "dirty": 0,
                    "clean": 0,
                })
                if step["repo_remote"] and not repo["remote"]:
                    repo["remote"] = step["repo_remote"]
                if step["repo_commit"]:
                    repo["commits"].add(step["repo_commit"])
                repo["requests"] += 1
                if step["repo_dirty"] is True:
                    repo["dirty"] += 1
                elif step["repo_dirty"] is False:
                    repo["clean"] += 1
            if epoch is not None:
                if session["start_epoch"] is None:
                    session["start_epoch"] = epoch
                    session["start_ts"] = ts
                session["end_epoch"] = epoch
                session["end_ts"] = ts
            session["peak_items"] = max(session["peak_items"], len(items))
            session["last_items"] = len(items)
            self._collect_items(session, step, items)
            self.totals["requests"] += 1
            self.totals["items"] += step["delta"]
            if body is not None and offset is None:
                self._remember_body((source, int(line or 0)), body)
            return step

    def _collect_items(self, session: Dict, step: Dict, items: List[Any]) -> None:
        """Store the items of a request that this session has not seen yet."""
        added: Counter = Counter()
        added_kb = 0
        for raw in items:
            if not isinstance(raw, dict):
                continue
            compacted = compact_item(raw)
            if compacted is None:
                continue
            item_id = compacted["id"] or f"anon:{len(session['items'])}"
            if item_id in session["items"]:
                continue
            if len(session["items"]) >= self.max_items:
                self.totals["items_capped"] += 1
                break
            compacted["step"] = step["seq"]
            session["items"][item_id] = compacted
            added_kb += len(compacted.get("text") or "")
            added["items"] += 1
            kind = compacted["type"]
            if kind == "function_call":
                added["calls"] += 1
                session["tool_counts"][compacted.get("name") or "?"] += 1
                session["category_counts"][compacted.get("category") or "other"] += 1
                step["tool_calls"][compacted.get("name") or "?"] = (
                    step["tool_calls"].get(compacted.get("name") or "?", 0) + 1
                )
                category = compacted.get("category") or "other"
                step["category_counts"][category] = step["category_counts"].get(category, 0) + 1
                if compacted.get("name") == "exec_command":
                    session["commands"] += 1
                    added["commands"] += 1
            elif kind == "function_call_output":
                code = compacted.get("exit_code")
                bucket = "none" if code is None else str(code)
                session["exit_counts"][bucket] += 1
                step["exit_counts"][bucket] = step["exit_counts"].get(bucket, 0) + 1
                if code not in (None, 0):
                    session["failed"] += 1
                    added["failed"] += 1
            elif kind == "message" and compacted.get("is_prompt") and not step["prompt"]:
                step["prompt"] = " ".join((compacted.get("text") or "").split())[:200]
        step["delta"] = added["items"]
        step["tool_calls"] = dict(step["tool_calls"])
        step["category_counts"] = dict(step["category_counts"])
        step["exit_counts"] = dict(step["exit_counts"])
        session["kb_running"] += added_kb
        step["kb"] = session["kb_running"] // 1024

    def add_decision(self, decision: Dict, source: Optional[str] = None) -> Optional[Dict]:
        """Attach a ``Codex routing:`` line to the request that preceded it."""
        normalized = normalize_decision(decision)
        if normalized is None:
            return None
        line_no = int(normalized.get("line_no") or 0)
        request_id = normalized.get("request_id") or ""
        with self.lock:
            window = self.steps[-MAX_DECISION_BACKLOOK:]
            # The id first. Two requests can be in flight at once and the router
            # logs both bodies before it logs either decision, so the order the
            # decisions arrive in is not the order the requests were made in --
            # on the measured log 4 of 114 decisions were logged against a body
            # that was not theirs. An id-less decision falls back to the nearest
            # undecided request, which is the only guess left.
            by_id = self._undecided(window, source, line_no, request_id)
            step = by_id or self._undecided(window, source, line_no, "")
            if step is None:
                return None
            self._apply_decision(step, normalized)
            return step

    @staticmethod
    def _undecided(
        window: List[Dict], source: Optional[str], line_no: int, request_id: str
    ) -> Optional[Dict]:
        """The request a decision may belong to, newest first.

        An empty *request_id* means the decision carries no id to go by, so any
        undecided request is a candidate; otherwise only the request the router
        numbered the same as the decision is one.
        """
        for step in reversed(window):
            if step.get("decision") is not None:
                continue
            if source and step["source"] != source:
                continue
            if line_no and step["line"] and step["line"] > line_no:
                continue
            if request_id and step.get("request_id") not in ("", request_id):
                continue
            return step
        return None

    @staticmethod
    def _count_modes(session: Dict, decision: Optional[Dict]) -> None:
        """Count the mode a decision carries, falling back to its gold label.

        The gold export labels requests the router never routed, so a session
        built from it would otherwise look like it had no routing at all — and
        every title-generation session in it would escape the "bez aux" filter.
        """
        if not decision:
            return
        mode = decision.get("mode")
        if mode:
            session["mode_counts"][mode] += 1
            session["last_mode"] = mode
        elif decision.get("gold_label"):
            session["gold_counts"][decision["gold_label"]] += 1

    def _count_decision(self, session: Dict, decision: Optional[Dict]) -> None:
        """Charge one session with what a decision said, beyond its mode."""
        self._count_modes(session, decision)
        # The routing memory is the router's own learning: `memory` says what it
        # found, `memory_skip` says that it refused to write what it learned.
        if not decision:
            return
        if decision.get("memory"):
            session["memory_counts"][decision["memory"]] += 1
        if decision.get("memory_skip"):
            session["memory_skips"][decision["memory_skip"]] += 1

    def _apply_decision(self, step: Dict, decision: Dict) -> None:
        step["decision"] = decision
        step["routed"] = bool(decision.get("mode"))
        session = self.sessions.get(step["session"])
        if session is None:
            return
        self._count_decision(session, decision)

    def add_doc(self, doc: Dict, doc_file: Optional[str] = None) -> Optional[Dict]:
        """Record one document of an exported ``codex_payload_NNN.json`` corpus."""
        payload = doc.get("payload")
        if not isinstance(payload, dict):
            return None
        source = doc.get("source") or doc_file or "?"
        step = self.add_payload(
            source=str(source),
            line=int(doc.get("line") or 0),
            ts=doc.get("logged_at") or "",
            payload=payload,
            doc_file=doc_file,
        )
        if step is None:
            return None
        step["doc_id"] = doc.get("id")
        step["decision"] = normalize_decision(doc.get("decision"))
        step["recorded"] = doc.get("recorded") or None
        step["routed"] = bool(doc.get("routed", step["decision"] is not None))
        session = self.sessions.get(step["session"])
        if session is not None:
            self._count_decision(session, step["decision"])
        return step

    def _session(self, thread: str, source: str) -> Dict:
        session = self.sessions.get(thread)
        if session is None:
            if len(self.sessions) >= self.max_sessions:
                victim = min(self.sessions, key=lambda key: len(self.sessions[key]["steps"]))
                dropped = self.sessions.pop(victim)
                self.session_order = [key for key in self.session_order if key != victim]
                self.totals["sessions_dropped"] += len(dropped["steps"])
            session = {
                "id": thread,
                "thread": thread,
                "steps": [],
                "keys": set(),
                "items": {},
                "sources": [],
                "source_counts": Counter(),
                "start_ts": "",
                "end_ts": "",
                "start_epoch": None,
                "end_epoch": None,
                "mode_counts": Counter(),
                "gold_counts": Counter(),
                "tool_counts": Counter(),
                "category_counts": Counter(),
                "exit_counts": Counter(),
                "model_counts": Counter(),
                # How much thinking the CLI asked for, request by request.
                "effort_counts": Counter(),
                # What the routing memory answered, and how often it refused to
                # write what a turn had taught it.
                "memory_counts": Counter(),
                "memory_skips": Counter(),
                "commands": 0,
                "failed": 0,
                "kb_running": 0,
                "peak_items": 0,
                "last_items": 0,
                "last_mode": None,
                # Context windows and repositories the CLI described, so the rail
                # can say how much of a session was one window in one checkout.
                "window_ids": set(),
                "request_kinds": Counter(),
                "workspace_kinds": Counter(),
                "repos": {},
                "_meta": None,
                "_ordered": None,
                "_runs": None,
                "_version": -1,
            }
            self.sessions[thread] = session
            self.session_order.append(thread)
        if source and source not in session["sources"]:
            session["sources"].append(source)
        session["_version"] += 1
        return session

    # ------------------------------------------------------------- scanning
    def scan(self, path: Any, progress: bool = False) -> Dict:
        """Index every request body of a log file or a directory of logs."""
        files = collect_log_files(path)
        started = time.time()
        if progress:
            with self.lock:
                self.scanning = {
                    "files_total": len(files),
                    "files_done": 0,
                    "current": "",
                    "requests": 0,
                    "started": started,
                    "done": False,
                    "error": None,
                }
        for file in files:
            name = str(file)
            if progress:
                with self.lock:
                    self.scanning["current"] = name
            reader = PayloadBlockReader()
            found = 0
            added = 0
            try:
                for record in iter_log_records(file, reader=reader):
                    if record["kind"] == "payload":
                        body = _loads_body(record["text"])
                        if body is not None:
                            found += 1
                        step = self.add_payload(
                            source=name,
                            line=record["line"],
                            ts=record["ts"],
                            payload=body or {},
                            offset=record.get("offset"),
                    request_id=record.get("request_id") or "",
                        )
                    else:
                        step = None
                        self.add_decision(record["decision"], source=name)
                    if step is not None:
                        added += 1
            except OSError:
                with self.lock:
                    if self.scanning:
                        self.scanning["error"] = name
                continue
            with self.lock:
                self.files.append(
                    {
                        "path": name,
                        "name": file.name,
                        "parent": str(file.parent.name),
                        # A file the live tail already read contributes blocks but
                        # no new requests, so both numbers are reported.
                        "requests": found,
                        "new": added,
                        "blocks": reader.blocks,
                        "dropped": reader.dropped,
                        "truncated": reader.truncated,
                    }
                )
                self.totals["files"] += 1
                if progress:
                    self.scanning["files_done"] += 1
                    self.scanning["requests"] += added
        with self.lock:
            if progress and self.scanning:
                self.scanning["done"] = True
                self.scanning["finished"] = time.time()
        return {
            "files": len(files),
            "requests": sum(len(session["steps"]) for session in self.sessions.values()),
            "sessions": len(self.sessions),
            "seconds": round(time.time() - started, 2),
            "path": str(path),
        }

    def scan_payloads_dir(self, path: Any, progress: bool = False) -> Dict:
        """Index a directory of exported ``codex_payload_NNN.json`` documents."""
        directory = Path(path)
        files = sorted(directory.glob("*.json")) if directory.is_dir() else (
            [directory] if directory.is_file() else []
        )
        started = time.time()
        if progress:
            with self.lock:
                self.scanning = {
                    "files_total": len(files),
                    "files_done": 0,
                    "current": "",
                    "requests": 0,
                    "started": started,
                    "done": False,
                    "error": None,
                }
        count = 0
        for file in files:
            if progress:
                with self.lock:
                    self.scanning["current"] = str(file)
            doc = None
            added = False
            try:
                doc = json.loads(file.read_text(encoding="utf-8", errors="replace"))
                added = self.add_doc(doc, doc_file=str(file)) is not None
            except (OSError, ValueError, RecursionError):
                doc = None
            if added:
                count += 1
            with self.lock:
                self.files.append(
                    {
                        "path": str(file),
                        "name": file.name,
                        "parent": str(file.parent.name),
                        "requests": 1 if doc is not None else 0,
                        "new": 1 if added else 0,
                        "blocks": 1 if doc is not None else 0,
                        "dropped": 0,
                        "truncated": 0,
                    }
                )
                self.totals["files"] += 1
                if progress:
                    self.scanning["files_done"] += 1
                    self.scanning["requests"] += 1
        with self.lock:
            if progress and self.scanning:
                self.scanning["done"] = True
                self.scanning["finished"] = time.time()
        return {
            "files": len(files),
            "requests": count,
            "sessions": len(self.sessions),
            "seconds": round(time.time() - started, 2),
            "path": str(path),
        }

    # ------------------------------------------------------------- derivation
    def _meta(self, session: Dict) -> Dict:
        if session.get("_meta") is None:
            session["_meta"] = session_meta(list(session["items"].values()))
        return session["_meta"]

    def _ordered(self, session: Dict) -> List[Dict]:
        """Requests in chronological order, with their turn index assigned.

        Insertion order is *arrival* order, which is not chronological when a
        corpus is walked rotation-by-rotation; sorting by timestamp is what makes
        the run chain (and the timeline) read the way the agent worked.
        """
        cached = session.get("_ordered")
        if cached is not None and cached[0] == session["_version"]:
            return cached[1]
        steps = sorted(
            session["steps"],
            key=lambda step: (step["epoch"] or 0.0, step["source"], step["line"], step["seq"]),
        )
        turn = 0
        key: Optional[str] = None
        for index, step in enumerate(steps):
            root = step.get("root_turn_id") or step.get("turn_id") or ""
            turn_key = root or (("p:" + step["prompt"][:80]) if step["prompt"] else "aux")
            if key is not None and turn_key != key:
                turn += 1
            key = turn_key
            step["turn"] = turn
            step["run"] = 0
        session["_ordered"] = (session["_version"], steps, turn + 1 if steps else 0)
        return steps

    def _turn_count(self, session: Dict) -> int:
        ordered = session.get("_ordered")
        return ordered[2] if ordered and ordered[0] == session["_version"] else (
            len(self._ordered(session)) if session["steps"] else 0
        )

    @staticmethod
    def _extends(previous: List[str], current: List[str]) -> bool:
        """True when *current* is *previous* plus a few new items.

        Both directions are bounded. A compaction or a fresh conversation in the
        same thread re-sends the developer message and the first prompt, so only
        the common *prefix* length separates "the agent kept working" from "a new
        run started here" -- and the tolerance scales with the chain, otherwise a
        six-item chain would match anything.
        """
        if not current:
            return False
        limit = min(len(previous), len(current))
        if abs(len(current) - len(previous)) > RUN_PRUNE_TOLERANCE:
            return False
        common = 0
        while common < limit and previous[common] == current[common]:
            common += 1
        tolerance = min(RUN_PRUNE_TOLERANCE, max(2, limit // 4))
        return common >= limit - tolerance

    def _runs(self, session: Dict, steps: List[Dict]) -> List[Dict]:
        cached = session.get("_runs")
        if cached is not None and cached[0] == session["_version"]:
            return cached[1]
        runs: List[Dict] = []
        last_ids: List[str] = []
        for step in steps:
            ids = step["item_ids"]
            if not runs or not self._extends(last_ids, ids):
                runs.append(
                    {
                        "index": len(runs),
                        "start_ts": step["ts"],
                        "end_ts": step["ts"],
                        "start_epoch": step["epoch"],
                        "end_epoch": step["epoch"],
                        "steps": [],
                        "items": 0,
                        "modes": Counter(),
                        "turns": 0,
                    }
                )
            run = runs[-1]
            run["steps"].append(step["seq"])
            run["end_ts"] = step["ts"]
            run["end_epoch"] = step["epoch"]
            run["items"] += step["delta"]
            mode = (step["decision"] or {}).get("mode")
            if mode:
                run["modes"][mode] += 1
            step["run"] = run["index"]
            last_ids = ids
        for run in runs:
            run["modes"] = dict(run["modes"])
        session["_runs"] = (session["_version"], runs)
        return runs

    def _step_view(
        self,
        step: Dict,
        meta: Optional[Dict] = None,
        outcomes: Optional[Dict[str, Dict]] = None,
    ) -> Dict:
        decision = step.get("decision") or {}
        recorded = step.get("recorded") or {}
        return {
            "seq": step["seq"],
            "run": step.get("run", 0),
            "turn": step.get("turn", 0),
            "ts": step["ts"],
            "short_ts": (step["ts"] or "").split(" ")[-1][:12],
            "source": step["source"],
            "source_name": step["source_name"],
            "line": step["line"],
            "has_offset": step.get("offset") is not None,
            "doc_file": step.get("doc_file"),
            "doc_id": step.get("doc_id"),
            # The router's number for this request: the id every line of its
            # life carries, so the request can be grepped for in the log.
            "request_id": step.get("request_id") or decision.get("request_id") or "",
            # ... and what the router did with it, looked up by that id: the
            # payload says what the agent asked for, this says where it went.
            "router": (outcomes or {}).get(
                step.get("request_id") or decision.get("request_id") or ""
            ) or {},
            "model": step["model"],
            "n_items": step["n_items"],
            "delta": step["delta"],
            "n_tools": step["n_tools"],
            "tools": step["tools"],
            "has_text": step["has_text"],
            "instructions_chars": step["instructions_chars"],
            "instructions_hash": step["instructions_hash"],
            "reasoning": step["reasoning"],
            "effort": step.get("effort") or "",
            "compaction": step.get("compaction"),
            "tool_calls": step["tool_calls"],
            "categories": step["category_counts"],
            "exits": step["exit_counts"],
            "prompt": step["prompt"],
            "routed": step["routed"],
            "mode": decision.get("mode"),
            "layer": decision.get("layer"),
            "similarity": _similarity(decision.get("similarity")),
            "class": decision.get("class"),
            "reason": decision.get("reason"),
            "evidence": decision.get("evidence"),
            "memory": decision.get("memory"),
            "semantic": decision.get("semantic"),
            "gold_label": decision.get("gold_label"),
            "memory_skip": decision.get("memory_skip"),
            "recorded_mode": recorded.get("mode"),
            "recorded_source": recorded.get("source"),
            "thread": step["thread"],
            "root_turn_id": step.get("root_turn_id"),
            "cache_key": step.get("cache_key"),
            "request_kind": step.get("request_kind") or "",
            "window": step.get("window"),
            "window_id": step.get("window_id") or "",
            "repo": step.get("repo") or "",
            "repo_remote": step.get("repo_remote") or "",
            "repo_commit": step.get("repo_commit") or "",
            "repo_dirty": step.get("repo_dirty"),
            "workspace_kind": step.get("workspace_kind") or "",
            "history_init": step.get("history_init") or "",
            "turn_start_epoch": step.get("turn_start_epoch"),
            "cwd": (meta or {}).get("cwd") or "",
        }

    def _entries(self, session: Dict, steps: List[Dict]) -> List[Dict]:
        """The deduplicated item list, tool outputs nested under their call.

        A call and its result arrive in the same request, so the result is
        attached to the call instead of being listed on its own; an output whose
        call is not in this session (the call sits in an earlier run) stays a
        standalone entry.
        """
        turn_of = {step["seq"]: step.get("turn", 0) for step in steps}
        items = list(session["items"].values())
        call_ids = {
            item.get("call_id") for item in items if item["type"] == "function_call"
        }
        outputs = {
            item["call_id"]: item
            for item in items
            if item["type"] == "function_call_output" and item.get("call_id") in call_ids
        }
        nested = {item["id"] for item in outputs.values()}
        entries: List[Dict] = []
        for item in items:
            if item["id"] in nested:
                continue
            entry = dict(item)
            entry["turn"] = turn_of.get(item.get("step"), 0)
            entry["text"] = clip(entry.get("text") or "", ITEM_TEXT_CAP)[0]
            if entry["type"] == "function_call" and entry.get("call_id") in outputs:
                output = outputs[entry["call_id"]]
                entry["output"] = {
                    "text": clip(output.get("text") or "", ITEM_TEXT_CAP)[0],
                    "exit_code": output.get("exit_code"),
                    "wall_s": output.get("wall_s"),
                    "tokens": output.get("tokens"),
                    "lines": output.get("lines"),
                    "chars": output.get("chars"),
                    "running": output.get("running"),
                    "truncated": output.get("truncated"),
                    "step": output.get("step"),
                }
            entries.append(entry)
        # Outputs whose call sits in an earlier run are still worth showing.
        matched = set(outputs)
        for item in items:
            if item["type"] != "function_call_output":
                continue
            if item.get("call_id") in matched:
                continue
            entry = dict(item)
            entry["turn"] = turn_of.get(item.get("step"), 0)
            entry["type"] = "output"
            entries.append(entry)
        entries.sort(key=lambda entry: entry.get("step") or 0)
        return entries

    def _charts(
        self, session: Dict, steps: List[Dict], outcomes: Optional[Dict[str, Dict]] = None
    ) -> Dict:
        stride = max(1, -(-len(steps) // MAX_CONTEXT_POINTS))
        context = [
            {
                "seq": step["seq"],
                "ts": step["ts"],
                "short_ts": (step["ts"] or "").split(" ")[-1][:8],
                "items": step["n_items"],
                "delta": step["delta"],
                "mode": (step["decision"] or {}).get("mode"),
                "turn": step.get("turn", 0),
                "run": step.get("run", 0),
                "compaction": (step["decision"] or {}).get("mode") == "compaction",
            }
            for step in steps[::stride]
        ]

        def bars(counter: Counter, key: str = "name") -> List[Dict]:
            total = sum(counter.values()) or 1
            return [
                {key: name, "count": count, "pct": round(100.0 * count / total, 1)}
                for name, count in counter.most_common()
            ]

        # `memory=-` is what `parse_codex_routing_line` writes for a decision
        # whose line carried no memory field at all: the absence of a verdict,
        # not a fourth one. A corpus logged by an older router is entirely made
        # of those, and a chart of one dash at 100 % says nothing.
        reported = Counter(
            {name: count for name, count in session["memory_counts"].items() if name not in ("-", "")}
        )

        return {
            "context": context,
            "context_stride": stride,
            "tools": bars(session["tool_counts"]),
            "categories": bars(session["category_counts"], "category"),
            "exits": bars(session["exit_counts"], "code"),
            "modes": bars(session["mode_counts"], "mode"),
            "memory": bars(reported, "memory"),
            "effort": bars(session["effort_counts"], "effort"),
            "time": self._time_split(steps, outcomes or {}),
        }

    def _time_split(self, steps: List[Dict], outcomes: Dict[str, Dict]) -> Dict:
        """Where the wall-clock time of a session went: the router, or the agent.

        A step is one request the CLI sent, so the distance between two of them is a
        whole turn -- reading the reply, running the tools it asked for, writing the
        next prompt. The router's own number covers only the slice *inside* one of
        them, from the load balancer picking a host to the reply, so what is left of
        the distance belongs to the agent.

        Two things keep the split honest. A request the log never answered carries no
        duration, so its slice is missing and the agent's share is an upper bound;
        and two requests may overlap, which makes a gap negative, so it is clamped to
        zero instead of being subtracted from the request after it.
        """
        points: List[Dict[str, Any]] = []
        router_ms = 0.0
        answered = 0
        for index, step in enumerate(steps):
            key = step.get("request_id") or (step.get("decision") or {}).get("request_id") or ""
            duration = ((outcomes or {}).get(key) or {}).get("duration_ms")
            duration = float(duration) if isinstance(duration, (int, float)) else None
            if duration is not None:
                router_ms += duration
                answered += 1
            agent_ms: Optional[float] = None
            if index + 1 < len(steps):
                here = step.get("epoch")
                there = steps[index + 1].get("epoch")
                if here is not None and there is not None:
                    agent_ms = max(0.0, (there - here) * 1000.0 - (duration or 0.0))
            points.append(
                {
                    "seq": step["seq"],
                    "ts": step["ts"],
                    "short_ts": (step["ts"] or "").split(" ")[-1][:12],
                    "mode": (step["decision"] or {}).get("mode"),
                    "router_ms": duration,
                    "agent_ms": None if agent_ms is None else round(agent_ms, 1),
                }
            )

        first = steps[0].get("epoch") if steps else None
        last = steps[-1].get("epoch") if steps else None
        span_ms = (
            round((last - first) * 1000.0, 1)
            if first is not None and last is not None
            else None
        )
        gaps = sorted(point["agent_ms"] for point in points if point["agent_ms"] is not None)
        return {
            "points": points,
            "span_ms": span_ms,
            "router_ms": round(router_ms, 1),
            "agent_ms": round(max(0.0, span_ms - router_ms), 1) if span_ms is not None else None,
            "router_pct": round(100.0 * router_ms / span_ms, 1) if span_ms else None,
            "answered": answered,
            # Requests whose reply the log never wrote, so no duration for them.
            "unmeasured": len(steps) - answered,
            "median_ms": gaps[len(gaps) // 2] if gaps else None,
            "longest": max(
                (point for point in points if point["agent_ms"] is not None),
                key=lambda point: point["agent_ms"],
                default=None,
            ),
        }

    def _compact_session(self, session: Dict, steps: List[Dict]) -> Dict:
        meta = self._meta(session)
        runs = self._runs(session, steps)
        routed = sum(1 for step in steps if (step["decision"] or {}).get("mode"))
        undecided = sum(1 for step in steps if step["decision"] is None)
        total = sum(len(step["tool_calls"]) for step in steps)
        aux = sum(session["mode_counts"].get(mode, 0) for mode in AUX_MODES)
        aux += sum(session["gold_counts"].get(mode, 0) for mode in AUX_MODES)
        verdicts = Counter(session["mode_counts"])
        verdicts.update(session["gold_counts"])
        return {
            "id": session["id"],
            "thread": session["thread"],
            "short_id": session["thread"][:8],
            "title": meta["title"],
            "cwd": meta["cwd"],
            "cwd_name": Path(meta["cwd"]).name if meta["cwd"] else "",
            "requests": len(session["steps"]),
            "runs": len(runs),
            "turns": self._turn_count(session),
            "tool_calls": total,
            "commands": session["commands"],
            "failed": session["failed"],
            "routed": routed,
            "unrouted": len(steps) - routed - undecided,
            "undecided": undecided,
            "aux": aux,
            "modes": dict(session["mode_counts"]),
            # Labels the *evaluation* supplied for requests the router never
            # routed; kept apart so "TRYB YROUTERA" stays the router's answer.
            "gold_modes": dict(session["gold_counts"]),
            "categories": dict(session["category_counts"]),
            "exits": dict(session["exit_counts"]),
            "tools": dict(session["tool_counts"]),
            "models": dict(session["model_counts"]),
            "memory": dict(session["memory_counts"]),
            "memory_skips": dict(session["memory_skips"]),
            # Decisions whose line carried no memory field, so they are counted
            # but never drawn: the chart is a verdict, this is its missing part.
            "memory_unreported": session["memory_counts"].get("-", 0),
            "sources": [Path(name).name for name in session["sources"]],
            "source_paths": list(session["sources"]),
            "windows": len(session["window_ids"]),
            "request_kinds": dict(session["request_kinds"]),
            "workspace_kinds": dict(session["workspace_kinds"]),
            "repos": [
                {
                    "path": repo["path"],
                    "name": Path(repo["path"]).name,
                    "remote": repo["remote"],
                    "commits": sorted(repo["commits"]),
                    "requests": repo["requests"],
                    "dirty": repo["dirty"],
                    "clean": repo["clean"],
                }
                for repo in sorted(session["repos"].values(), key=lambda item: -item["requests"])
            ],
            "start_ts": session["start_ts"],
            "end_ts": session["end_ts"],
            "start_epoch": session["start_epoch"],
            "end_epoch": session["end_epoch"],
            "span_s": _span(session),
            "peak_items": session["peak_items"],
            "last_items": session["last_items"],
            "last_mode": session["last_mode"],
            # Title-generation and compaction requests are not "work": they only
            # carry the prompt, so the rail can hide them behind one toggle.
            "aux_only": bool(verdicts) and all(
                mode in AUX_MODES for mode in verdicts
            ),
            "items": len(session["items"]),
            "kb_total": session["kb_running"] // 1024,
        }

    # ------------------------------------------------------------------ public
    def snapshot(self) -> Dict:
        """Compact view: one row per session, for the rail and the header chip."""
        with self.lock:
            sessions = []
            for key in self.session_order:
                session = self.sessions.get(key)
                if session is None:
                    continue
                steps = self._ordered(session)
                compact = self._compact_session(session, steps)
                stride = max(1, -(-len(steps) // MAX_CONTEXT_POINTS))
                compact["context"] = [step["n_items"] for step in steps[::stride]]
                compact["prompts"] = [
                    {"turn": step["turn"], "ts": step["ts"], "prompt": step["prompt"]}
                    for step in steps
                    if step["prompt"]
                ][-24:]
                sessions.append(compact)
            sessions.sort(key=lambda row: (-(row["end_epoch"] or 0.0), -row["requests"]))
            totals = dict(self.totals)
            totals.update(
                {
                    "sessions": len(self.sessions),
                    "requests": sum(row["requests"] for row in sessions),
                    "tool_calls": sum(row["tool_calls"] for row in sessions),
                    "commands": sum(row["commands"] for row in sessions),
                    "failed": sum(row["failed"] for row in sessions),
                }
            )
            reader = self._reader
            return {
                "sessions": sessions,
                "totals": totals,
                "files": list(self.files),
                "files_shown": len(self.files),
                "scanning": dict(self.scanning) if self.scanning else None,
                "sources": {"live": self.live_source},
                "reader": {
                    "blocks": reader.blocks,
                    "dropped": reader.dropped,
                    "truncated": reader.truncated,
                    "pending": reader.pending,
                },
                "limits": {
                    "sessions": self.max_sessions,
                    "steps": self.max_steps,
                    "items": self.max_items,
                },
            }

    def conversation(
        self,
        session_id: Any,
        outcomes: Optional[Dict[str, Dict]] = None,
    ) -> Optional[Dict]:
        """Everything the timeline renders for one session.

        *outcomes* is ``RouterEventLog.by_request_id()``: the request records
        live in the routing model and the steps here, so the join is made by the
        caller that holds both.
        """
        with self.lock:
            session = self.sessions.get(str(session_id))
            if session is None:
                return None
            steps = self._ordered(session)
            meta = self._meta(session)
            runs = self._runs(session, steps)
            compact = self._compact_session(session, steps)
            return {
                "session": compact,
                "meta": meta,
                "steps": [self._step_view(step, meta, outcomes) for step in steps],
                "runs": [
                    {**run, "start_ts": run["start_ts"], "end_ts": run["end_ts"]} for run in runs
                ],
                "entries": self._entries(session, steps),
                "charts": self._charts(session, steps, outcomes),
                "totals": dict(self.totals),
                "scanning": dict(self.scanning) if self.scanning else None,
            }

    def request_payload(self, session_id: Any, seq: Any) -> Optional[Dict]:
        """The raw request body behind one step (drawer deep-dive)."""
        with self.lock:
            session = self.sessions.get(str(session_id))
            if session is None:
                return None
            step = next((s for s in session["steps"] if s["seq"] == int(seq)), None)
            if step is None:
                return None
            view = self._step_view(step, self._meta(session))
            payload: Optional[Dict] = None
            origin = "unavailable"
            doc_file = step.get("doc_file")
            if doc_file:
                try:
                    doc = json.loads(Path(doc_file).read_text(encoding="utf-8", errors="replace"))
                    payload = doc.get("payload") if isinstance(doc, dict) else None
                    origin = "export"
                except (OSError, ValueError, RecursionError):
                    payload = None
            if payload is None:
                cached = self._cached_body((step["source"], step["line"]))
                if cached is not None:
                    payload = _loads_body(cached)
                    origin = "cache"
            if payload is None and step.get("offset") is not None:
                try:
                    block = read_block_at(step["source"], step["offset"])
                except OSError:
                    block = None
                if block is not None:
                    payload = _loads_body(block["text"])
                    origin = "offset"
            if payload is None:
                try:
                    block = find_block(step["source"], step["line"])
                except OSError:
                    block = None
                if block is not None:
                    payload = _loads_body(block["text"])
                    origin = "rescan"
            return {
                "step": view,
                "payload": payload,
                "origin": origin,
                "instructions": (payload or {}).get("instructions") or "",
                "tools": [
                    tool.get("name")
                    for tool in ((payload or {}).get("tools") or [])
                    if isinstance(tool, dict)
                ],
            }


def _hash(text: Any) -> Optional[str]:
    if not isinstance(text, str) or not text:
        return None
    return hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()[:12]


def _span(session: Dict) -> Optional[float]:
    start = session.get("start_epoch")
    end = session.get("end_epoch")
    if start is None or end is None:
        return None
    return round(max(0.0, end - start), 1)
