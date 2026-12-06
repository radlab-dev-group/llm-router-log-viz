from __future__ import annotations

from collections import Counter, OrderedDict, deque
from typing import Deque, Dict, List, Optional, Tuple

from .events import RouterEventLog, parse_ts_epoch
from .conversations import ConversationIndex
from .diagnostics import DiagnosticsRegistry
from .hosts import STALE_AFTER_S, HostRegistry
from .knowledge import KnowledgeRegistry
from .parser import KNOWN_MODES, RoutingEvent

MAX_RAW_LINES = 400
# Routing decisions are small dicts and the replay UI walks them, so the
# retention window is deliberately wider than one screen of history.
MAX_EVENTS = 5000
MAX_REQUESTS = 2000
#: How many decision changes are remembered, for the same reason the request
#: changes are: a decision is logged before its reply lands, so a client is
#: told about it twice -- once when it is decided, once when it is answered.
MAX_EVENT_CHANGES = 4096
#: How many bodies may be waiting for the request they belong to. A router with
#: four workers holds four; the rest is a log that never announces what it logs.
MAX_PENDING_STREAM = 512
SESSION_GAP_S = 120.0
BUCKET_S = 30


class DashboardState:
    """Aggregates routing events, correlated requests and sessions.

    ``snapshot()`` keeps every key the v0 dashboard consumed and adds
    ``requests`` / ``sessions``.
    """

    def __init__(
        self,
        session_gap_s: float = SESSION_GAP_S,
        max_events: int = MAX_EVENTS,
        stale_after_s: float = STALE_AFTER_S,
    ) -> None:
        self.session_gap_s = float(session_gap_s)
        self.max_events = int(max_events)
        self.raw_lines: deque = deque(maxlen=MAX_RAW_LINES)
        self.events: List[dict] = []
        self.requests = RouterEventLog()
        self.transition_log: List[dict] = []
        self.mode_counts: Counter = Counter()
        self.source_counts: Counter = Counter()
        self.class_counts: Counter = Counter()
        self.model_counts: Counter = Counter()
        self.total_events = 0
        self.last_mode: Optional[str] = None
        self.last_event: Optional[dict] = None
        self.sessions: List[dict] = []
        self._last_routing_epoch: Optional[float] = None
        self._event_by_line: Dict[int, dict] = {}
        #: ``(revision, seq)`` of every decision the reply changed, newest last.
        self.event_changes: Deque[Tuple[int, int]] = deque()
        self._event_by_seq: Dict[int, dict] = {}
        self.hosts = HostRegistry(stale_after_s=stale_after_s)
        # Two more readers of the same stream: the knowledge layer's own
        # telemetry and the "everything else that goes wrong" diagnostics.
        self.knowledge = KnowledgeRegistry()
        self.diagnostics = DiagnosticsRegistry()
        # One more reader of the same stream: the request bodies the router logs
        # carry the whole agent conversation, so the tail feeds the history index
        # as well. Its detail lives behind /api/conversations, not in the stream.
        self.conversations = ConversationIndex()
        #: ``{request_id: stream}`` of a body that closed *before* the request it
        #: belongs to was announced -- see :meth:`_stream_from_body`.
        self._pending_stream: "OrderedDict[str, bool]" = OrderedDict()

    # ----------------------------------------------------------------- raw
    def add_raw_line(self, line: str) -> None:
        self.raw_lines.append(line.rstrip("\n"))

    # ------------------------------------------------------------ sessions
    def _open_new_session(self, epoch: Optional[float]) -> dict:
        session = {
            "id": len(self.sessions) + 1,
            "requests": 0,
            "modes": Counter(),
            "start_ts": "",
            "start_epoch": epoch,
            "end_ts": "",
            "end_epoch": epoch,
        }
        self.sessions.append(session)
        return session

    def _assign_session(self, epoch: Optional[float], ts: str) -> dict:
        if not self.sessions:
            session = self._open_new_session(epoch)
        elif (
            epoch is not None
            and self._last_routing_epoch is not None
            and epoch - self._last_routing_epoch > self.session_gap_s
        ):
            session = self._open_new_session(epoch)
        else:
            session = self.sessions[-1]
        if epoch is not None:
            if session["start_epoch"] is None:
                session["start_epoch"] = epoch
            session["end_epoch"] = epoch
            session["end_ts"] = ts
        if not session["start_ts"] and ts:
            session["start_ts"] = ts
        self._last_routing_epoch = epoch
        return session

    # -------------------------------------------------------------- events
    def changed_events(self, revision: int) -> List[dict]:
        """The decisions whose answer landed after *revision*, oldest first.

        A decision is logged when it is made and answered seconds later, so a
        client that was told about the decision holds a row with no host, no
        status and no duration unless it is told again.
        """
        seqs = {seq for rev, seq in self.event_changes if rev > revision}
        return [self._event_by_seq[seq] for seq in sorted(seqs) if seq in self._event_by_seq]

    def _answered(self, ev: Optional[dict]) -> None:
        """Note that a stored decision gained its answer, and remember it."""
        if not ev:
            return
        self.event_changes.append((self.requests.revision, ev["seq"]))
        while len(self.event_changes) > MAX_EVENT_CHANGES:
            self.event_changes.popleft()

    def add_event(self, event: RoutingEvent) -> dict:
        ts_epoch = parse_ts_epoch(event.ts)
        session = self._assign_session(ts_epoch, event.ts)
        session["requests"] += 1
        session["modes"][event.mode] += 1

        ev = event.to_dict()
        ev["session"] = session["id"]
        ev["ts_epoch"] = ts_epoch
        ev["seq"] = self.total_events + 1
        self.events.append(ev)
        self._event_by_seq[ev["seq"]] = ev
        if event.line_no:
            self._event_by_line[event.line_no] = ev
        if len(self.events) > self.max_events:
            dropped = self.events.pop(0)
            # Drop the line index too, otherwise the lookup table outlives the
            # events it points at and keeps stale dicts alive forever.
            if dropped.get("line_no"):
                self._event_by_line.pop(dropped["line_no"], None)
            self._event_by_seq.pop(dropped.get("seq"), None)

        self.total_events += 1
        self.mode_counts[event.mode] += 1
        self.source_counts[event.source] += 1
        self.class_counts[event.request_class] += 1
        self.model_counts[event.model] += 1

        # Transitions are only meaningful inside one session: a new session
        # must not inherit the previous session's last mode.
        if self.last_mode is not None and session["id"] == getattr(self, "_last_session_id", None):
            self.transition_log.append(
                {
                    "from": self.last_mode,
                    "to": event.mode,
                    "session": session["id"],
                    "seq": self.total_events,
                    "ts": event.ts,
                }
            )
        self.last_mode = event.mode
        self._last_session_id = session["id"]
        self.last_event = ev
        return ev

    def add_request_line(self, line: str, line_no: int = 0) -> Optional[str]:
        """Correlate one raw line; routing lines also feed :meth:`add_event`.

        Provider-monitor / keep-alive lines carry no request information, so
        they are folded into the host registry here as well; that keeps a
        single ingestion entry point for every line of the log.
        """
        # The block reader goes first: it owns the one fact every other reader
        # needs. A request body is logged over many lines and quotes whatever
        # the agent had read -- a README documenting the `Codex routing:`
        # format, a tool output that pasted a log -- so the lines between the
        # braces are not log lines and must not reach anyone.
        step = self.conversations.ingest_line(line, line_no=line_no)
        if step is not None:
            self._stream_from_body(step)
        if self.conversations.is_body_line(line):
            return None
        self.hosts.ingest(line, line_no=line_no)
        self.knowledge.ingest(line, line_no=line_no)
        self.diagnostics.ingest(line, line_no=line_no)
        result = self.requests.ingest(line, line_no=line_no)
        if result is None:
            return None
        kind, record = result
        if record is not None and record.request_id in self._pending_stream:
            # A body that closed before this request was announced.
            self._set_stream(record, self._pending_stream.pop(record.request_id))
        if kind == "routing" and record is not None and record.routing is not None:
            ev = self.add_event(record.routing)
            ev["duration_ms"] = record.duration_ms
            ev["status"] = record.status
            ev["host"] = record.host
            record.session = ev["session"]
        elif record is not None and self.sessions:
            record.session = self.sessions[-1]["id"]
        # The reply / backend lines arrive after the decision; refresh the
        # stored event dict so the dashboard shows dur=/http=/host= inline.
        if record is not None and record.routing is not None:
            ev = self._event_by_line.get(record.routing.line_no)
            if ev is not None:
                before = (ev.get("duration_ms"), ev.get("status"), ev.get("host"))
                ev["duration_ms"] = record.duration_ms
                ev["status"] = record.status
                ev["host"] = record.host
                if before != (ev["duration_ms"], ev["status"], ev["host"]):
                    # Only when something actually landed: the decision line
                    # itself runs through here too, with nothing to add yet.
                    self._answered(ev)
            record.session = self.sessions[-1]["id"]
        if len(self.requests.requests) > MAX_REQUESTS:
            self.requests.requests.pop(0)
        return kind

    def _stream_from_body(self, step: dict) -> None:
        """Whether the request was streamed, from the body that asked for it.

        ``RequestRecord.stream`` is read off the ``POST /v1/... model=X
        stream=true`` line, a shape the older build writes and this one does not:
        the build that logs bodies writes ``"stream": true`` inside them, and all
        114 bodies of ``sample_logs_3`` say it. So the record was reading
        ``false`` about 98 streamed requests, and the ``request_id`` the ``}``
        that closed the body carried is what joins the two halves.
        """
        request_id = step.get("request_id")
        stream = step.get("stream")
        if not request_id or stream is None:
            return
        record = self.requests.record_by_id(request_id)
        if record is None:
            # The router writes the body when it *receives* a request and the
            # decision when it dispatches it, so with two in flight -- and for
            # the 16 requests of ``sample_logs_3`` that were announced by
            # neither -- the body closes before the request exists. It waits.
            self._pending_stream[request_id] = bool(stream)
            while len(self._pending_stream) > MAX_PENDING_STREAM:
                self._pending_stream.popitem(last=False)
            return
        self._set_stream(record, bool(stream))

    def _set_stream(self, record, stream: bool) -> None:
        if record.stream == stream:
            return
        record.stream = stream
        self.requests.touch(record)

    # --------------------------------------------------------- transitions
    def _transition_matrix(self, session_id: Optional[int] = None) -> Dict[str, Dict[str, int]]:
        matrix: Dict[str, Dict[str, int]] = {}
        for entry in self.transition_log:
            if session_id is not None and entry.get("session") != session_id:
                continue
            row = matrix.setdefault(entry["from"], {})
            row[entry["to"]] = row.get(entry["to"], 0) + 1
        return matrix

    def _nodes(self) -> List[dict]:
        nodes = []
        seen = set()
        for mode in KNOWN_MODES:
            nodes.append({"id": mode, "count": int(self.mode_counts.get(mode, 0))})
            seen.add(mode)
        for mode, count in self.mode_counts.items():
            if mode not in seen:
                nodes.append({"id": mode, "count": int(count)})
        return nodes

    def _edges(self, session_id: Optional[int] = None) -> List[dict]:
        edges = []
        for src, targets in self._transition_matrix(session_id).items():
            for dst, count in targets.items():
                edges.append({"from": src, "to": dst, "count": int(count)})
        edges.sort(key=lambda e: (-e["count"], e["from"], e["to"]))
        return edges

    def _sessions_view(self) -> List[dict]:
        return [
            {
                "id": s["id"],
                "requests": s["requests"],
                "modes": dict(s["modes"]),
                "start_ts": s["start_ts"],
                "end_ts": s["end_ts"],
            }
            for s in self.sessions
        ]

    def aggregates(self) -> dict:
        """Derived views recomputed on demand: graph and counters."""
        return {
            "nodes": self._nodes(),
            "edges": self._edges(),
            "counts": {
                "mode": dict(self.mode_counts),
                "source": dict(self.source_counts),
                "class": dict(self.class_counts),
                "model": dict(self.model_counts),
            },
            "total_events": self.total_events,
            "last_event": self.last_event,
            "sessions": self._sessions_view(),
            # Compact host view: the sparkline travels as a string, per-probe
            # detail stays behind GET /api/hosts.
            "hosts": self.hosts.snapshot(detailed=False),
            # Same rule for the two new registries: the compact view travels
            # with every snapshot/delta, full detail behind /api/knowledge and
            # /api/diagnostics.
            "knowledge": self.knowledge.snapshot(detailed=False),
            "diagnostics": self.diagnostics.snapshot(detailed=False),
        }

    def snapshot(self) -> dict:
        return {
            "raw_lines": list(self.raw_lines),
            "events": list(self.events),
            "timeline": list(self.events)[-50:][::-1],
            "requests": [r.to_dict() for r in self.requests.requests],
            "session_gap_s": self.session_gap_s,
            **self.aggregates(),
        }
