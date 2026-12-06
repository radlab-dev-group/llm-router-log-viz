from __future__ import annotations

import re
from dataclasses import dataclass, asdict
from typing import Dict, Optional

CODEX_ROUTING_MARKER = "Codex routing:"
MEMORY_SKIP_MARKER = "Codex routing memory not written"

# Common log prefix timestamps: 2026-11-26 09:41:10,123 | INFO | ... or ISO-ish.
_TIMESTAMP_RE = re.compile(
    r"(?P<ts>\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d{1,6})?)"
)

# Key=value pairs. A value runs until the next " key=" token, so multi-word
# values survive (e.g. reason=git add). We keep it tolerant.
_KV_RE = re.compile(r"(?P<key>[a-zA-Z_]+)=(?P<value>.*?)(?= [a-zA-Z_]+=|$)")

KNOWN_MODES = [
    "plan",
    "implement",
    "review",
    "debug",
    "test",
    "git_review",
    "aux_title",
    "compaction",
]

#: The router appends the request it is logging to *every* line it writes, and
#: marks the ones written outside a request with a dash:
#:
#: .. code-block:: text
#:
#:     ... Codex routing: mode=implement ... memory=- [request_id=d8c0d73d...]
#:     } [request_id=d8c0d73d...]
#:     ... "GET / HTTP/1.1" 200 1508 [request_id=-]
#:
#: It is always the last thing on the line, so every reader that takes a value
#: to the end of the line has to know it is there: the bare ``}`` that closes a
#: request body, ``status=true reason=ok``, and the urllib3 reply the
#: correlation matches as ``"POST ... HTTP/1.1" 200``. So it comes off at the
#: front of every reader that reads a value to the end of the line --
#: :func:`strip_request_context` -- before any of them looks at it.
_REQUEST_CONTEXT_RE = re.compile(r"[ \t]*\[request_id=(?P<request_id>[^\]\s]*)\][ \t]*$")


def strip_request_context(line: str) -> str:
    """*line* with the router's trailing request marker taken off."""
    return _REQUEST_CONTEXT_RE.sub("", line)


#: ``llm_router_api.endpoints.endpoint_i: {}`` -- the router logging a request
#: whose body was empty, which is what a GET looks like from in here.
_EMPTY_BODY_RE = re.compile(r"llm_router_api\.endpoints\.[\w]+:\s*\{\}\s*$")


def is_empty_body_line(line: str) -> bool:
    """True when the line is a request the router logged with **no** body.

    ``endpoint_i: {}`` is one line ending in ``}``, so the block reader does not
    open on it -- and it matches none of the shapes the correlation model knows,
    so on its own it was dropped. Measured over ``sample_logs_3``: 18 such lines,
    and 15 of them name a request the log also announces as ``GET v1/models``.
    That is the reason those rows carry no host, no stream and no reply: the
    router answers a GET itself, so no upstream is ever asked to.
    """
    if ": {}" not in line:
        return False
    return bool(_EMPTY_BODY_RE.search(strip_request_context(line)))


def request_context_id(line: str) -> Optional[str]:
    """The request a log line belongs to, or ``None``.

    ``[request_id=-]`` is the router saying the line was written outside a
    request, which means the same as no marker at all. Anything else is the id
    the whole life of one request shares: the ``[POST]`` that opened it, the
    body logged under it, the ``Codex routing:`` decision, the backend chosen
    and the urllib3 reply that closed it. On the measured log all 98 replies
    carry the id of one of the 114 decisions, so the reply no longer has to be
    matched to a request by the order the lines arrived in.
    """
    match = _REQUEST_CONTEXT_RE.search(line)
    if match is None:
        return None
    return match.group("request_id") if match.group("request_id") not in ("", "-") else None


@dataclass
class RoutingEvent:
    ts: str
    raw: str
    mode: str
    source: str
    model: str
    similarity: Optional[float]
    request_class: str
    reason: str
    evidence: str
    memory: str
    semantic: str
    semantic_target: str = "-"
    semantic_similarity: Optional[float] = None
    runner_up: str = "-"
    runner_similarity: Optional[float] = None
    margin: Optional[float] = None
    semantic_threshold: Optional[float] = None
    #: The reason the router refused to write the memory behind this decision,
    #: empty when it wrote it. See :func:`parse_codex_memory_skip_line`.
    memory_skip: str = ""
    #: The router's own id for the request this decision answered, empty when
    #: the line carried none. Set by :meth:`RouterEventLog.add_routing`, which
    #: is where the id is lifted off the line.
    request_id: str = ""
    line_no: int = 0

    def to_dict(self) -> Dict:
        data = asdict(self)
        data["class"] = data.pop("request_class")
        return data


SEMANTIC_ROUTING_MARKER = "CodexRouting:"


def is_codex_routing_line(line: str) -> bool:
    return CODEX_ROUTING_MARKER in line


def is_codex_memory_skip_line(line: str) -> bool:
    return MEMORY_SKIP_MARKER in line


def parse_codex_memory_skip_line(line: str, line_no: int = 0) -> Optional[Dict]:
    """Parse the line that says a routing memory was *not* written.

    .. code-block:: text

        Codex routing memory not written: incomparable history

    It carries a reason and nothing else — no mode, no model, no request id —
    so the decision it explains can only be found by ordering: the router
    writes it on the line immediately above ``Codex routing:``. That is what
    :class:`MemorySkipBuffer` is for.
    """
    if not is_codex_memory_skip_line(line):
        return None
    reason = line.split(MEMORY_SKIP_MARKER, 1)[1].strip().lstrip(":").strip()
    return {
        "ts": extract_timestamp(line),
        "memory_skip": reason or "-",
        "line_no": line_no,
    }


class MemorySkipBuffer:
    """Holds the reason a routing memory was refused, for the next decision.

    Three readers of the same log stream need the same pairing — the request
    correlation in :mod:`~llm_router_log_viz.events`, and both the file scanner
    and the live tail in :mod:`~llm_router_log_viz.conversations` — and each of
    them reads line by line, so each of them keeps one of these.
    """

    def __init__(self) -> None:
        self._reason = ""
        #: Lines seen since the refusal. The router writes the refusal on the
        #: line immediately above the decision it explains, so only ``1`` fits.
        self._gap = 0

    def feed(self, line: str) -> bool:
        """Count one line of the stream; True when *line* was the refusal."""
        self._gap += 1
        parsed = parse_codex_memory_skip_line(line)
        if parsed is None:
            return False
        self._reason = parsed["memory_skip"]
        self._gap = 0
        return True

    def take(self) -> str:
        """The reason the decision on the very next line explained, emptied.

        Anything in between means the decision that was refused never reached
        the log, and the reason would otherwise be charged to a later, unrelated
        decision.
        """
        reason = self._reason if self._gap == 1 else ""
        self._reason = ""
        self._gap = 0
        return reason


_SEMANTIC_TARGET_RE = re.compile(
    r"semantic target=(?P<target>\S+) similarity=(?P<sim>\S+)"
    r"(?: runner_up=(?P<runner>\S+) runner_similarity=(?P<runner_sim>\S+) margin=(?P<margin>\S+))?"
)
_SEMANTIC_BELOW_RE = re.compile(
    r"semantic match '(?P<target>[^']*)' similarity=(?P<sim>\S+) is below threshold (?P<threshold>\S+)"
)


def is_semantic_routing_line(line: str) -> bool:
    return SEMANTIC_ROUTING_MARKER in line


def parse_semantic_routing_line(line: str, line_no: int = 0) -> Optional[Dict]:
    """Parse the ``CodexRouting:`` semantic-classifier line that precedes a
    ``Codex routing:`` decision.

    Two shapes exist in the wild:
      CodexRouting: semantic target=X similarity=S runner_up=Y runner_similarity=R margin=M
      CodexRouting: semantic match 'X' similarity=S is below threshold T
    Returns None if the line is not one of them.
    """
    if not is_semantic_routing_line(line):
        return None

    payload = line[line.index(SEMANTIC_ROUTING_MARKER) + len(SEMANTIC_ROUTING_MARKER):].strip()
    m = _SEMANTIC_TARGET_RE.search(payload)
    if m is not None:
        return {
            "ts": extract_timestamp(line),
            "semantic_target": m.group("target") or "-",
            "semantic_similarity": _parse_similarity(m.group("sim")),
            "runner_up": m.group("runner") or "-",
            "runner_similarity": _parse_similarity(m.group("runner_sim") or "") if m.group("runner_sim") else None,
            "margin": _parse_similarity(m.group("margin") or "") if m.group("margin") else None,
            "semantic_threshold": None,
            "line_no": line_no,
        }

    m = _SEMANTIC_BELOW_RE.search(payload)
    if m is not None:
        return {
            "ts": extract_timestamp(line),
            "semantic_target": m.group("target") or "-",
            "semantic_similarity": _parse_similarity(m.group("sim")),
            "runner_up": "-",
            "runner_similarity": None,
            "margin": None,
            "semantic_threshold": _parse_similarity(m.group("threshold")),
            "line_no": line_no,
        }

    return None


def extract_timestamp(line: str) -> str:
    m = _TIMESTAMP_RE.search(line)
    return m.group("ts") if m else ""


def _parse_similarity(value: str) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_codex_routing_line(line: str, line_no: int = 0) -> Optional[RoutingEvent]:
    """Parse a Codex routing log line into a RoutingEvent.

    Tolerant by design: unknown/missing fields get defaults, extra fields ignored.
    Returns None if the line is not a Codex routing decision.
    """
    if not is_codex_routing_line(line):
        return None

    marker_idx = line.index(CODEX_ROUTING_MARKER)
    payload = line[marker_idx + len(CODEX_ROUTING_MARKER) :].strip()
    kv = {m.group("key"): m.group("value") for m in _KV_RE.finditer(payload)}

    mode = kv.get("mode", "unknown")
    source = kv.get("source", "unknown")
    model = kv.get("model", "unknown")
    similarity = _parse_similarity(kv.get("similarity", ""))
    request_class = kv.get("class", "unknown")
    reason = kv.get("reason", "-")
    evidence = kv.get("evidence", "-")
    memory = kv.get("memory", "-")
    semantic = kv.get("semantic", "-")

    return RoutingEvent(
        ts=extract_timestamp(line),
        raw=line.rstrip("\n"),
        mode=mode,
        source=source,
        model=model,
        similarity=similarity,
        request_class=request_class,
        reason=reason,
        evidence=evidence,
        memory=memory,
        semantic=semantic,
        line_no=line_no,
    )


def attach_semantic(event: RoutingEvent, semantic: Optional[Dict]) -> RoutingEvent:
    """Attach a parsed ``CodexRouting:`` payload to a routing decision.

    The semantic line is the classifier's raw output; the decision line is what
    was finally routed. Keeping both lets the dashboard show target-vs-final
    mode, margins and threshold rejections.
    """
    if event is None or not semantic:
        return event
    event.semantic_target = semantic.get("semantic_target", "-") or "-"
    event.semantic_similarity = semantic.get("semantic_similarity")
    event.runner_up = semantic.get("runner_up", "-") or "-"
    event.runner_similarity = semantic.get("runner_similarity")
    event.margin = semantic.get("margin")
    event.semantic_threshold = semantic.get("semantic_threshold")
    return event


def attach_memory_skip(event: Optional[RoutingEvent], reason: str) -> Optional[RoutingEvent]:
    """Record on a decision that the memory behind it was not written.

    The refusal is logged on the line *above* the decision and names no request
    of its own, so only whoever buffered it can put it here — in stream order.
    """
    if event is not None and reason:
        event.memory_skip = reason
    return event


def parse_lines(lines: list[str], start_line_no: int = 1) -> list[RoutingEvent]:
    events: list[RoutingEvent] = []
    for i, line in enumerate(lines, start=start_line_no):
        ev = parse_codex_routing_line(line, line_no=i)
        if ev is not None:
            events.append(ev)
    return events
