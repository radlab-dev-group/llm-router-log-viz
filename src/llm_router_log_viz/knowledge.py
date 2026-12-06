"""Agentic-knowledge subsystem read from plugin log lines.

The ``agentic knowledge`` layer (llm-router-plugins) mines episodes from agent
traffic, publishes them to a Redis stream and indexes them into an SSE engine
through a separate worker process. Its log lines (all prefixed ``agentic
knowledge`` or ``knowledge``) describe three independent things, and this
module keeps three independent views:

- the **plugin wiring** (one ``agentic knowledge wired: ...`` line per
  process, the only place that says whether write/mining are enabled at all);
- the **request path** (per request: parsed, mined events and their kinds,
  publish/dedup counters, search asks/hits/memos/failures, read-budget
  skips, write skips);
- the **worker** (a separate process: start/stop, idle heartbeats with the
  pending backlog, batch throughput, per-entry indexing decisions,
  supersede/retention/cache maintenance).

None of those lines exist unless the plugin itself is loaded, and a log can
cover a whole run without one. The router still says what it wired on the way
up — the utility pipeline, the concrete plugin registrations, the semantic
index it built and the embedding model behind it — so those shapes are read
too, into :attr:`KnowledgeRegistry.bootstrap`, which is what the wiring panel
falls back to when the plugin never spoke.

One of those boot lines is a negative, and it is the only one that says *why*
the tab is empty:

.. code-block:: text

    Codex semantic routing disabled: ValueError

The classifier that would have built the index never came up, so there is no
index, nothing to search and nothing for the routing memory to learn from. In
`sample_logs_3` it is written by both living boots and the semantic layer of all
129 requests is `-`.

Per-scope (repository) aggregates are derived from the lines that carry a
scope: mined kinds, published/deduplicated events, searches by collection.

Parsing is tolerant: anything unrecognised yields ``None`` and is ignored.
"""
from __future__ import annotations

import re
from collections import Counter, deque
from typing import Any, Dict, List, Optional

from .parser import extract_timestamp, strip_request_context
from .hosts import parse_ts_epoch

# Retention windows: the feed is a recent-line ticker, the counters are
# cumulative and survive the window.
MAX_RECENT = 200
# Lines shipped with every SSE delta: a ticker, not the whole window.
COMPACT_RECENT = 25
MAX_SEARCHES = 100
MAX_ENTRIES = 100
MAX_FAILURES = 50

# Kinds the miner can emit (documents.KNOWLEDGE_KINDS + doc); unknown kinds
# still land in the per-kind counters, this only fixes display order.
KNOWN_KINDS = (
    "recipe", "deadend", "playbook", "task_solution",
    "tool_recipe", "session_archive", "doc",
)

_KV_RE = re.compile(r"(?P<key>[a-zA-Z_]+)=(?P<value>\S+)")
_KINDS_RE = re.compile(r"kinds=(?P<kinds>[^\s]+)")
_INT_RE = re.compile(r"-?\d+")

_WIRED_RE = re.compile(r"agentic knowledge wired:\s*(?P<summary>.+)$")
_REQUEST_RE = re.compile(
    r"agentic knowledge request:\s*adapter=(?P<adapter>\S+)\s+"
    r"class=(?P<cls>\S+)\s+scope=(?P<scope>\S+)\s+mode=(?P<mode>\S+)(?P<rest>.*)$"
)
_MINED_RE = re.compile(
    r"agentic knowledge mined:\s*events=(?P<events>\d+)\s+"
    r"kinds=(?P<kinds>\S+)\s+loop=(?P<loop>\d+)"
)
_WRITE_SKIP_RE = re.compile(r"agentic knowledge write skipped:\s*(?P<reason>.+)$")

_SEARCH_MEMO_RE = re.compile(
    r"knowledge search answered from memo \((?P<collection>[^)]*)\):\s*"
    r"(?P<hits>\d+) hits, engine not asked"
)
_SEARCH_EMPTY_RE = re.compile(
    r"knowledge search answered \((?P<collection>[^)]*)\): nothing indexed yet"
)
_SEARCH_FAILED_RE = re.compile(
    r"knowledge search failed \((?P<collection>[^)]*)\) after (?P<ms>\d+) ms: (?P<reason>.+)$"
)
_SEARCH_ANSWERED_RE = re.compile(
    r"knowledge search answered \((?P<collection>[^)]*)\):\s*"
    r"(?P<hits>\d+) hits in (?P<ms>\d+) ms, scale=(?P<scale>\S+)"
)
_SEARCH_ASKED_RE = re.compile(r"knowledge search asked (?P<subject>.+)$")
_REASK_FAILED_RE = re.compile(
    r"contested knowledge re-ask failed \((?P<collection>[^)]*)\): (?P<reason>.+)$"
)
_REASK_RERANK_RE = re.compile(
    r"knowledge re-ask re-ranked \((?P<collection>[^)]*)\):\s*"
    r"(?P<hits>\d+) hits in (?P<ms>\d+) ms"
)

_WORKER_STARTED_RE = re.compile(
    r"knowledge worker started\s*(?:\(group=(?P<group>\S+)"
    r"(?:\s+consumer=(?P<consumer>\S+)(?:\s+stream=(?P<stream>\S+))?)?\))?"
)
_WORKER_STOPPED_RE = re.compile(
    r"knowledge worker stopped\s*(?:\((?P<indexed>\d+) indexed,\s*(?P<dropped>\d+) dropped\))?"
)
_WORKER_IDLE_RE = re.compile(
    r"knowledge worker idle\s*(?:\(indexed=(?P<indexed>\d+)"
    r"\s+dropped=(?P<dropped>\d+)"
    r"(?:\s+pending=(?P<pending>\d+))?"
    r"(?:\s+oldest_age_s=(?P<oldest>\d+))?"
    r"(?:\s+stream=(?P<stream>\S+))?"
    r"(?:\s+group=(?P<group>\S+))?\))?"
)
_BATCH_RE = re.compile(
    r"knowledge batch:\s*(?P<read>\d+) read,\s*(?P<indexed>\d+) indexed,\s*"
    r"(?P<dropped>\d+) dropped in (?P<seconds>\d+\.\d+)s"
)
_READ_RETURNED_RE = re.compile(r"knowledge read returned (?P<n>\d+) entr")
_ENTRY_RE = re.compile(
    r"knowledge entry (?P<id>\S+): kind=(?P<kind>\S+)\s+scope=(?P<scope>\S+)"
    r"(?:\s+thread=(?P<thread>\S+))?(?:\s+fingerprint=(?P<fingerprint>\S+))?$"
)
_ENTRY_SKIPPED_RE = re.compile(
    r"knowledge entry (?P<id>\S+) skipped \(version this worker reads is (?P<version>\d+)\)"
)
_ENTRY_PREP_FAILED_RE = re.compile(
    r"knowledge entry (?P<id>\S+) of scope=(?P<scope>\S+) could not be prepared: (?P<reason>.+)$"
)
_INDEX_RETRY_RE = re.compile(
    r"knowledge index failed, retrying \(fingerprint=(?P<fp>\S+), attempt (?P<attempt>\d+)/(?P<max>\d+),\s*(?P<reason>.+?)\)$"
)
_INDEX_DROP_RE = re.compile(
    r"knowledge index failed, dropping \(fingerprint=(?P<fp>\S+), (?P<reason>.+?)\)?$"
)
_UPLOAD_FAILED_RE = re.compile(
    r"knowledge upload of (?P<n>\d+) document\(s\) to (?P<collection>\S+) failed: (?P<reason>.+)$"
)
_SUPERSEDED_RE = re.compile(
    r"knowledge superseded (?P<n>\d+) older recipe\(s\) of (?P<sig>\S+) in (?P<collection>\S+)$"
)
_DOCS_RETIRED_RE = re.compile(
    r"knowledge docs retired (?P<n>\d+) superseded document\(s\) in (?P<collection>\S+)$"
)
_RETENTION_RE = re.compile(
    r"knowledge retention deleted (?P<n>\d+) archived document\(s\) older than\s+(?P<cutoff>\S+) from (?P<collection>\S+)$"
)
_CACHE_CLEARED_RE = re.compile(
    r"knowledge cache cleared: (?P<n>\d+) key\(s\) removed \((?P<detail>[^)]*)\)$"
)
_PUBLISH_INCOMPLETE_RE = re.compile(
    r"knowledge publish incomplete: (?P<published>\d+) published,\s*"
    r"(?P<dedup>\d+) deduplicated, (?P<failed>\d+) failed \((?P<reason>.+?)\)$"
)
_BUDGET_RE = re.compile(
    r"knowledge read budget of (?P<seconds>\d+\.\d+)s spent before (?P<skipped>\d+) of (?P<total>\d+) search\(es\)"
)
_WORKER_READ_FAILED_RE = re.compile(r"knowledge worker read failed: (?P<reason>.+)$")
_PARSE_FAILED_RE = re.compile(r"agentic knowledge parse failed: (?P<reason>.+)$")

# ---------------------------------------------------- what the router wired up
_UTILITY_PIPELINE_RE = re.compile(r"utils pipeline:\s*\[(?P<plugins>[^\]]*)\]")
_UTILITY_REGISTERED_RE = re.compile(
    r"\[utils\] Registered utility plugin '(?P<name>[^']*)'\s+as instance '(?P<instance>[^']*)'"
)
_SEMANTIC_INDEX_RE = re.compile(
    r"Index built:\s*(?P<targets>\d+) targets,\s*(?P<embeddings>\d+) total embeddings\."
)
_EMBEDDING_MODEL_RE = re.compile(r"Loading embedding model:\s*(?P<path>\S+)")
_EMBEDDING_LOADED_RE = re.compile(r"Embedding model loaded successfully\.")
_EMBEDDING_PROMPTS_RE = re.compile(
    r"Loaded (?P<count>\d+) prompts with these keys:\s*\[(?P<keys>[^\]]*)\]"
)
_FAISS_RE = re.compile(r"(?:Loading|Successfully loaded) faiss with (?P<isa>\S+) support\.")
# The classifier the routing memory learns from, and the one thing the semantic
# layer says about itself when it never came up. Read here as well as by the
# diagnostics registry -- each keeps its own view of the same boot line, the way
# `Loading embedding model:` and `Index built:` are already read by both.
_SEMANTIC_DISABLED_RE = re.compile(r"Codex semantic routing disabled:\s*(?P<error>.+?)\s*$")

# The kinds that describe the router's own start-up rather than the knowledge
# layer, and the ones that repeat verbatim: the router logs the pipeline once
# per registered handler, so the feed keeps the first and the counter the rest.
BOOTSTRAP_KINDS = frozenset({
    "utility_pipeline", "utility_registered", "semantic_index",
    "embedding_model", "embedding_loaded", "embedding_prompts", "faiss",
    "semantic_disabled",
})


def _bootstrap_view() -> Dict[str, Any]:
    return {
        "lines": 0,
        "pipeline": [],
        "pipeline_ts": "",
        "pipeline_lines": 0,
        "registered": [],
        "index": None,
        "embedding_model": "",
        "embedding_model_ts": "",
        "embedding_loaded": False,
        "embedding_prompts": 0,
        "embedding_keys": [],
        "faiss": "",
        "semantic_disabled": "",
        "semantic_disabled_ts": "",
    }

def _payload(ts: str, line: str, line_no: int, **fields) -> Dict:
    return {
        "ts": ts,
        "ts_epoch": parse_ts_epoch(ts),
        "raw": line.rstrip("\n"),
        "line_no": line_no,
        **fields,
    }


def _parse_bootstrap_line(line: str, ts: str, line_no: int) -> Optional[Dict]:
    """The lines the *router* writes about what it wired, not the plugin's own.

    They answer "is the knowledge/semantic layer even here" for a log that
    contains no ``agentic knowledge`` line at all.
    """
    match = _UTILITY_PIPELINE_RE.search(line)
    if match:
        plugins = [item.strip().strip("'\"") for item in match.group("plugins").split(",") if item.strip()]
        return _payload(ts, line, line_no, kind="utility_pipeline", plugins=plugins,
                        message=f"potok: {', '.join(plugins)}")

    match = _UTILITY_REGISTERED_RE.search(line)
    if match:
        name, instance = match.group("name"), match.group("instance")
        return _payload(ts, line, line_no, kind="utility_registered",
                        name=name, instance=instance,
                        message=f"{name} → {instance}")

    match = _SEMANTIC_INDEX_RE.search(line)
    if match:
        targets, embeddings = match.group("targets"), match.group("embeddings")
        return _payload(ts, line, line_no, kind="semantic_index",
                        targets=int(targets), embeddings=int(embeddings),
                        message=f"indeks: {targets} cel, {embeddings} embeddingów")

    match = _EMBEDDING_MODEL_RE.search(line)
    if match:
        return _payload(ts, line, line_no, kind="embedding_model",
                        path=match.group("path"), message=match.group("path"))

    if _EMBEDDING_LOADED_RE.search(line):
        return _payload(ts, line, line_no, kind="embedding_loaded",
                        message="model embeddingów wczytany")

    match = _EMBEDDING_PROMPTS_RE.search(line)
    if match:
        keys = _kind_list(match.group("keys"))
        return _payload(ts, line, line_no, kind="embedding_prompts",
                        count=int(match.group("count")), keys=keys,
                        message=f"{match.group('count')} promptów: {', '.join(keys[:8])}")

    match = _FAISS_RE.search(line)
    if match:
        return _payload(ts, line, line_no, kind="faiss", isa=match.group("isa"),
                        message=f"faiss z wsparciem {match.group('isa')}")

    match = _SEMANTIC_DISABLED_RE.search(line)
    if match:
        error = match.group("error")
        return _payload(ts, line, line_no, kind="semantic_disabled", error=error,
                        message=f"semantyczny routing wyłączony: {error}")

    return None


def _kind_list(value: str) -> List[str]:
    value = (value or "").strip().strip("[]()")
    if not value or value == "-":
        return []
    return [k.strip().strip("'\"") for k in (part.strip() for part in value.split(",")) if k.strip()]


def parse_knowledge_line(line: str, line_no: int = 0) -> Optional[Dict]:
    """Classify one line as agentic-knowledge evidence, or ``None``.

    ``kind`` values: ``wired`` (plugin), ``request``/``mined``/``search``/
    ``write_skipped``/``publish_incomplete`` (request path), ``worker``/
    ``entry``/``maintenance`` (worker process), ``failure`` (any other
    warning/error from the layer), and the :data:`BOOTSTRAP_KINDS` the router
    writes about its own start-up.
    """
    # The reason a knowledge line reports is read to the end of it, and the
    # router's request marker is the last thing on the line.
    line = strip_request_context(line)
    ts = extract_timestamp(line)

    match = _WIRED_RE.search(line)
    if match:
        return _payload(ts, line, line_no, kind="wired",
                        summary=match.group("summary").strip())

    payload = _parse_bootstrap_line(line, ts, line_no)
    if payload is not None:
        return payload

    match = _REQUEST_RE.search(line)
    if match:
        shape = {
            key: value
            for key, value in _KV_RE.findall(match.group("rest") or "")
        }
        return _payload(ts, line, line_no, kind="request",
                        adapter=match.group("adapter"),
                        cls=match.group("cls"),
                        scope=match.group("scope"),
                        mode=match.group("mode"),
                        shape=shape)

    match = _MINED_RE.search(line)
    if match:
        return _payload(ts, line, line_no, kind="mined",
                        events=int(match.group("events")),
                        kinds=_kind_list(match.group("kinds")),
                        loop=int(match.group("loop")))

    match = _WRITE_SKIP_RE.search(line)
    if match:
        return _payload(ts, line, line_no, kind="write_skipped",
                        reason=match.group("reason").strip())

    match = _SEARCH_MEMO_RE.search(line)
    if match:
        return _payload(ts, line, line_no, kind="search_memo",
                        collection=match.group("collection"),
                        hits=int(match.group("hits")))

    match = _SEARCH_FAILED_RE.search(line)
    if match:
        return _payload(ts, line, line_no, kind="search_failed",
                        collection=match.group("collection"),
                        ms=int(match.group("ms")),
                        reason=match.group("reason").strip())

    match = _SEARCH_EMPTY_RE.search(line)
    if match:
        return _payload(ts, line, line_no, kind="search_empty",
                        collection=match.group("collection"))

    match = _SEARCH_ANSWERED_RE.search(line)
    if match:
        return _payload(ts, line, line_no, kind="search_answered",
                        collection=match.group("collection"),
                        hits=int(match.group("hits")),
                        ms=int(match.group("ms")),
                        scale=match.group("scale"))

    match = _SEARCH_ASKED_RE.search(line)
    if match:
        return _payload(ts, line, line_no, kind="search_asked",
                        subject=match.group("subject").strip())

    match = _REASK_FAILED_RE.search(line)
    if match:
        return _payload(ts, line, line_no, kind="reask_failed",
                        collection=match.group("collection"),
                        reason=match.group("reason").strip())

    match = _REASK_RERANK_RE.search(line)
    if match:
        return _payload(ts, line, line_no, kind="reask_rerank",
                        collection=match.group("collection"),
                        hits=int(match.group("hits")),
                        ms=int(match.group("ms")))

    match = _WORKER_STARTED_RE.search(line)
    if match:
        return _payload(ts, line, line_no, kind="worker_started",
                        group=match.group("group") or "",
                        consumer=match.group("consumer") or "",
                        stream=match.group("stream") or "")

    match = _WORKER_STOPPED_RE.search(line)
    if match:
        return _payload(ts, line, line_no, kind="worker_stopped",
                        indexed=int(match.group("indexed") or 0),
                        dropped=int(match.group("dropped") or 0))

    match = _WORKER_IDLE_RE.search(line)
    if match:
        return _payload(ts, line, line_no, kind="worker_idle",
                        indexed=int(match.group("indexed") or 0),
                        dropped=int(match.group("dropped") or 0),
                        pending=int(match.group("pending") or 0),
                        oldest_age_s=int(match.group("oldest") or 0),
                        stream=match.group("stream") or "",
                        group=match.group("group") or "")

    match = _BATCH_RE.search(line)
    if match:
        return _payload(ts, line, line_no, kind="batch",
                        read=int(match.group("read")),
                        indexed=int(match.group("indexed")),
                        dropped=int(match.group("dropped")),
                        seconds=float(match.group("seconds")))

    match = _READ_RETURNED_RE.search(line)
    if match:
        return _payload(ts, line, line_no, kind="read_returned",
                        n=int(match.group("n")))

    match = _ENTRY_RE.search(line)
    if match:
        return _payload(ts, line, line_no, kind="entry",
                        id=match.group("id"),
                        kind_name=match.group("kind"),
                        scope=match.group("scope"),
                        thread=match.group("thread") or "",
                        fingerprint=match.group("fingerprint") or "")

    match = _ENTRY_SKIPPED_RE.search(line)
    if match:
        return _payload(ts, line, line_no, kind="entry_skipped",
                        id=match.group("id"),
                        version=int(match.group("version")))

    match = _ENTRY_PREP_FAILED_RE.search(line)
    if match:
        return _payload(ts, line, line_no, kind="entry_failed",
                        id=match.group("id"),
                        scope=match.group("scope"),
                        reason=match.group("reason").strip())

    match = _INDEX_RETRY_RE.search(line)
    if match:
        return _payload(ts, line, line_no, kind="index_retry",
                        fingerprint=match.group("fp"),
                        attempt=int(match.group("attempt")),
                        max_attempts=int(match.group("max")),
                        reason=match.group("reason").strip())

    match = _INDEX_DROP_RE.search(line)
    if match:
        return _payload(ts, line, line_no, kind="index_drop",
                        fingerprint=match.group("fp"),
                        reason=match.group("reason").strip())

    match = _UPLOAD_FAILED_RE.search(line)
    if match:
        return _payload(ts, line, line_no, kind="upload_failed",
                        n=int(match.group("n")),
                        collection=match.group("collection"),
                        reason=match.group("reason").strip())

    match = _SUPERSEDED_RE.search(line)
    if match:
        return _payload(ts, line, line_no, kind="maintenance",
                        what="superseded", n=int(match.group("n")),
                        detail=match.group("sig"),
                        collection=match.group("collection"))

    match = _DOCS_RETIRED_RE.search(line)
    if match:
        return _payload(ts, line, line_no, kind="maintenance",
                        what="docs_retired", n=int(match.group("n")),
                        detail="",
                        collection=match.group("collection"))

    match = _RETENTION_RE.search(line)
    if match:
        return _payload(ts, line, line_no, kind="maintenance",
                        what="retention", n=int(match.group("n")),
                        detail=match.group("cutoff"),
                        collection=match.group("collection"))

    match = _CACHE_CLEARED_RE.search(line)
    if match:
        return _payload(ts, line, line_no, kind="maintenance",
                        what="cache_cleared", n=int(match.group("n")),
                        detail=match.group("detail"),
                        collection="")

    match = _PUBLISH_INCOMPLETE_RE.search(line)
    if match:
        return _payload(ts, line, line_no, kind="publish_incomplete",
                        published=int(match.group("published")),
                        dedup=int(match.group("dedup")),
                        failed=int(match.group("failed")),
                        reason=match.group("reason").strip())

    match = _BUDGET_RE.search(line)
    if match:
        return _payload(ts, line, line_no, kind="budget",
                        seconds=float(match.group("seconds")),
                        skipped=int(match.group("skipped")),
                        total=int(match.group("total")))

    match = _WORKER_READ_FAILED_RE.search(line)
    if match:
        return _payload(ts, line, line_no, kind="worker_read_failed",
                        reason=match.group("reason").strip())

    match = _PARSE_FAILED_RE.search(line)
    if match:
        return _payload(ts, line, line_no, kind="parse_failed",
                        message=match.group("reason").strip())

    # Any remaining warning/error line of the layer: a failure worth counting.
    if re.search(r"\b(?:WARNING|ERROR|CRITICAL)\b", line[:160]) and (
        "knowledge" in line or "agentic knowledge" in line
    ):
        message = line
        for marker in ("knowledge ", "agentic knowledge "):
            idx = line.find(marker)
            if idx != -1:
                message = line[idx + len(marker):]
                break
        return _payload(ts, line, line_no, kind="failure",
                        message=message.strip()[:300])
    return None


class KnowledgeRegistry:
    """Aggregates agentic-knowledge lines into plugin / request / worker views."""

    def __init__(self) -> None:
        self.wiring: Optional[Dict] = None
        #: What the router said it wired on the way up — the wiring panel's
        #: fallback for a log with no ``agentic knowledge`` line in it.
        self.bootstrap: Dict[str, Any] = _bootstrap_view()
        self.plugin_requests = 0
        self.parse_failures = 0
        self.mined_events = 0
        self.mined_lines = 0
        self.kind_counts: Counter = Counter()
        self.write_skips = 0
        self.publish_counts = {"published": 0, "deduplicated": 0, "failed": 0}
        self.searches = Counter()
        self.search_hits_total = 0
        self.search_ms_total = 0
        self.budget_skips = 0
        self.scopes: Dict[str, Dict] = {}
        self.collections: Dict[str, Dict] = {}
        self.worker = {
            "state": "unknown",
            "group": "",
            "consumer": "",
            "stream": "",
            "indexed": 0,
            "dropped": 0,
            "pending": None,
            "oldest_age_s": None,
            "batches": 0,
            "read_total": 0,
            "indexed_total": 0,
            "dropped_total": 0,
            "seconds_total": 0.0,
            "entry_seen": 0,
            "entry_skipped": 0,
            "index_retries": 0,
            "index_drops": 0,
            "uploads_failed": 0,
            "last_idle_ts": "",
        }
        self.entries: List[Dict] = []
        self.maintenance: List[Dict] = []
        self.search_feed: List[Dict] = []
        self.failures: List[Dict] = []
        self.recent: deque = deque(maxlen=MAX_RECENT)
        self.total_lines = 0
        self.last_activity_epoch: Optional[float] = None
        self.first_ts = ""
        self.last_ts = ""

    # ------------------------------------------------------------- helpers
    def _touch(self, ts: str, epoch: Optional[float]) -> None:
        if ts:
            if not self.first_ts or ts < self.first_ts:
                self.first_ts = ts
            if ts > self.last_ts:
                self.last_ts = ts
        if epoch is not None:
            if self.last_activity_epoch is None or epoch > self.last_activity_epoch:
                self.last_activity_epoch = epoch

    def _scope(self, name: str) -> Dict:
        if name == "-" or not name:
            return {}
        return self.scopes.setdefault(name, {
            "scope": name,
            "requests": 0,
            "mined_events": 0,
            "kinds": Counter(),
        })

    def _collection(self, name: str) -> Dict:
        if not name:
            return {}
        return self.collections.setdefault(name, {
            "collection": name,
            "asked": 0,
            "answered": 0,
            "memo": 0,
            "empty": 0,
            "failed": 0,
            "hits": 0,
            "ms_total": 0,
            "ms_calls": 0,
            "reask_rerank": 0,
        })

    def _ingest_bootstrap(self, payload: Dict) -> bool:
        """Fold one router start-up line into :attr:`bootstrap`.

        Returns ``True`` when the line repeated something already recorded, so
        the caller keeps it out of the feed: the pipeline is logged once per
        registered handler and 34 identical lines are one fact, not 34.
        """
        kind = payload["kind"]
        book = self.bootstrap
        book["lines"] += 1
        if kind == "utility_pipeline":
            plugins = payload.get("plugins") or []
            if plugins and plugins != book["pipeline"]:
                book["pipeline"] = list(plugins)
                book["pipeline_ts"] = payload["ts"]
                book["pipeline_lines"] = 1
                return False
            book["pipeline_lines"] += 1
            return True
        if kind == "utility_registered":
            entry = {"name": payload["name"], "instance": payload["instance"], "ts": payload["ts"]}
            if any(item["name"] == entry["name"] for item in book["registered"]):
                return True
            book["registered"].append(entry)
            return False
        if kind == "semantic_index":
            book["index"] = {
                "targets": payload["targets"],
                "embeddings": payload["embeddings"],
                "ts": payload["ts"],
            }
            return False
        if kind == "embedding_model":
            book["embedding_model"] = payload.get("path") or ""
            book["embedding_model_ts"] = payload["ts"]
            return False
        if kind == "embedding_loaded":
            book["embedding_loaded"] = True
            return False
        if kind == "embedding_prompts":
            book["embedding_prompts"] = payload["count"]
            book["embedding_keys"] = list(payload.get("keys") or [])
            return False
        if kind == "faiss":
            isa = payload.get("isa") or ""
            if not isa or isa == book["faiss"]:
                # "Loading faiss with …" and "Successfully loaded faiss with …"
                # say the same thing; the second belongs in the counter only.
                return True
            book["faiss"] = isa
            return False
        if kind == "semantic_disabled":
            error = payload.get("error") or ""
            if error == book["semantic_disabled"]:
                # Every boot that failed to load it says the same word.
                return True
            book["semantic_disabled"] = error
            book["semantic_disabled_ts"] = payload["ts"]
            return False
        return False

    # -------------------------------------------------------------- ingest
    def ingest(self, line: str, line_no: int = 0) -> Optional[Dict]:
        payload = parse_knowledge_line(line, line_no=line_no)
        if payload is None:
            return None
        self.total_lines += 1
        self._touch(payload["ts"], payload["ts_epoch"])
        kind = payload["kind"]
        if kind in BOOTSTRAP_KINDS and self._ingest_bootstrap(payload):
            return payload
        self.recent.appendleft({
            "ts": payload["ts"],
            "kind": kind,
            "message": self._feed_message(payload),
            "level": self._level(line),
        })
        if len(self.recent) > MAX_RECENT:
            self.recent.pop()

        if kind == "wired":
            self.wiring = payload
        elif kind == "request":
            self.plugin_requests += 1
            scope = self._scope(payload["scope"])
            if scope:
                scope["requests"] += 1
        elif kind == "mined":
            self.mined_lines += 1
            self.mined_events += payload["events"]
            for k in payload["kinds"]:
                self.kind_counts[k] += 1
        elif kind == "write_skipped":
            self.write_skips += 1
        elif kind == "publish_incomplete":
            self.publish_counts["published"] += payload["published"]
            self.publish_counts["deduplicated"] += payload["dedup"]
            self.publish_counts["failed"] += payload["failed"]
        elif kind in ("search_asked", "search_answered", "search_memo",
                      "search_empty", "search_failed", "reask_rerank"):
            self._ingest_search(payload)
        elif kind == "budget":
            self.budget_skips += 1
        elif kind == "worker_started":
            self.worker["state"] = "running"
            for field in ("group", "consumer", "stream"):
                if payload.get(field):
                    self.worker[field] = payload[field]
        elif kind == "worker_stopped":
            self.worker["state"] = "stopped"
            self.worker["indexed"] = payload["indexed"]
            self.worker["dropped"] = payload["dropped"]
        elif kind == "worker_idle":
            self.worker["state"] = "running"
            self.worker["indexed"] = payload["indexed"]
            self.worker["dropped"] = payload["dropped"]
            self.worker["pending"] = payload["pending"]
            self.worker["oldest_age_s"] = payload["oldest_age_s"]
            if payload.get("stream"):
                self.worker["stream"] = payload["stream"]
            if payload.get("group"):
                self.worker["group"] = payload["group"]
            self.worker["last_idle_ts"] = payload["ts"]
        elif kind == "batch":
            self.worker["batches"] += 1
            self.worker["read_total"] += payload["read"]
            self.worker["indexed_total"] += payload["indexed"]
            self.worker["dropped_total"] += payload["dropped"]
            self.worker["seconds_total"] += payload["seconds"]
        elif kind == "read_returned":
            pass
        elif kind == "entry":
            self.worker["entry_seen"] += 1
            scope = self._scope(payload["scope"])
            if scope:
                scope["mined_events"] += 1
                scope["kinds"][payload["kind_name"]] += 1
            self.entries.insert(0, {
                "ts": payload["ts"],
                "id": payload["id"],
                "kind": payload["kind_name"],
                "scope": payload["scope"],
                "thread": payload["thread"],
                "fingerprint": payload["fingerprint"],
            })
            del self.entries[MAX_ENTRIES:]
        elif kind == "entry_skipped":
            self.worker["entry_skipped"] += 1
        elif kind == "entry_failed":
            self._failure(payload, what="entry")
        elif kind == "index_retry":
            self.worker["index_retries"] += 1
        elif kind == "index_drop":
            self.worker["index_drops"] += 1
            self._failure(payload, what="index_drop")
        elif kind == "upload_failed":
            self.worker["uploads_failed"] += 1
            self._failure(payload, what="upload")
        elif kind == "maintenance":
            self.maintenance.insert(0, {
                "ts": payload["ts"],
                "what": payload["what"],
                "n": payload["n"],
                "detail": payload["detail"],
                "collection": payload["collection"],
            })
            del self.maintenance[MAX_FAILURES:]
        elif kind == "worker_read_failed":
            self._failure(payload, what="worker_read")
        elif kind == "parse_failed":
            self.parse_failures += 1
            self._failure(payload, what="parse")
        elif kind == "failure":
            self._failure(payload, what="other")
        return payload

    def _failure(self, payload: Dict, what: str) -> None:
        self.failures.insert(0, {
            "ts": payload["ts"],
            "what": what,
            "message": payload.get("message")
            or payload.get("reason")
            or payload.get("raw", ""),
        })
        del self.failures[MAX_FAILURES:]

    def _ingest_search(self, payload: Dict) -> None:
        kind = payload["kind"]
        if kind == "search_asked":
            # The subject is "query (collection)"-free: it names the query and
            # its filters, not the collection, so it only counts globally.
            self.searches["asked"] += 1
            return
        collection = self._collection(payload["collection"])
        if not collection:
            return
        if kind == "search_answered":
            self.searches["answered"] += 1
            collection["asked"] += 1
            collection["answered"] += 1
            collection["hits"] += payload["hits"]
            collection["ms_total"] += payload["ms"]
            collection["ms_calls"] += 1
            self.search_hits_total += payload["hits"]
            self.search_ms_total += payload["ms"]
        elif kind == "search_memo":
            self.searches["memo"] += 1
            collection["asked"] += 1
            collection["memo"] += 1
            collection["hits"] += payload["hits"]
            self.search_hits_total += payload["hits"]
        elif kind == "search_empty":
            self.searches["empty"] += 1
            collection["asked"] += 1
            collection["empty"] += 1
        elif kind == "search_failed":
            self.searches["failed"] += 1
            collection["asked"] += 1
            collection["failed"] += 1
            collection["ms_total"] += payload["ms"]
            collection["ms_calls"] += 1
        elif kind == "reask_rerank":
            self.searches["reask_rerank"] += 1
            collection["reask_rerank"] += 1
            collection["hits"] += payload["hits"]
        if kind in ("search_answered", "search_memo", "search_empty",
                    "search_failed"):
            self.search_feed.insert(0, {
                "ts": payload["ts"],
                "kind": kind,
                "collection": payload["collection"],
                "hits": payload.get("hits"),
                "ms": payload.get("ms"),
                "reason": payload.get("reason", ""),
            })
            del self.search_feed[MAX_SEARCHES:]

    @staticmethod
    def _level(line: str) -> str:
        head = line[:80]
        for level in ("ERROR", "CRITICAL", "WARNING", "INFO", "DEBUG"):
            if level in head:
                return level.lower()
        return "info"

    @staticmethod
    def _feed_message(payload: Dict) -> str:
        kind = payload["kind"]
        if kind == "wired":
            return payload["summary"][:200]
        if kind == "request":
            return (f"request adapter={payload['adapter']} class={payload['cls']} "
                    f"scope={payload['scope']} mode={payload['mode']}")
        if kind == "mined":
            return f"mined events={payload['events']} kinds={','.join(payload['kinds']) or '-'}"
        if kind == "search_asked":
            return f"search asked {payload['subject'][:160]}"
        if kind.startswith("search_"):
            return f"{kind} {payload['collection']} hits={payload.get('hits', '-')} ms={payload.get('ms', '-')}"
        if kind in ("entry",):
            return f"entry {payload['id']} kind={payload['kind_name']} scope={payload['scope']}"
        if kind == "maintenance":
            return f"{payload['what']} n={payload['n']} {payload['collection']}"
        return payload.get("message") or payload.get("reason") or payload["raw"][:200]

    # ----------------------------------------------------------------- view
    def snapshot(self, detailed: bool = True) -> Dict:
        kinds = {k: int(self.kind_counts.get(k, 0)) for k in KNOWN_KINDS}
        for k, count in self.kind_counts.items():
            if k not in kinds:
                kinds[k] = int(count)
        worker = dict(self.worker)
        worker["avg_batch_s"] = (
            round(self.worker["seconds_total"] / self.worker["batches"], 3)
            if self.worker["batches"] else None
        )
        scope_view = []
        for name, scope in sorted(self.scopes.items()):
            view = {
                "scope": name,
                "requests": scope["requests"],
                "mined_events": scope["mined_events"],
                "kinds": dict(scope["kinds"]),
            }
            scope_view.append(view)
        collection_view = []
        for name, col in sorted(self.collections.items()):
            view = {
                "collection": name,
                "asked": col["asked"],
                "answered": col["answered"],
                "memo": col["memo"],
                "empty": col["empty"],
                "failed": col["failed"],
                "hits": col["hits"],
                "ms_total": col["ms_total"],
                "ms_calls": col["ms_calls"],
                "reask_rerank": col["reask_rerank"],
            }
            if col["asked"]:
                # Multiple hits per search are normal: report the average, not a rate.
                view["avg_hits"] = round(col["hits"] / col["asked"], 2)
            if col["ms_calls"]:
                view["avg_ms"] = round(col["ms_total"] / col["ms_calls"], 1)
            collection_view.append(view)
        snapshot = {
            "wiring": self.wiring,
            "bootstrap": dict(self.bootstrap),
            "plugin": {
                "requests": self.plugin_requests,
                "parse_failures": self.parse_failures,
                "mined_lines": self.mined_lines,
                "mined_events": self.mined_events,
                "kinds": kinds,
                "write_skips": self.write_skips,
                "publish": dict(self.publish_counts),
                "budget_skips": self.budget_skips,
            },
            "searches": dict(self.searches),
            "search_hits_total": self.search_hits_total,
            "search_ms_total": self.search_ms_total,
            "worker": worker,
            "scopes": scope_view,
            "collections": collection_view,
            "totals": {
                "lines": self.total_lines,
                "entries": self.worker["entry_seen"],
                "failures": len(self.failures),
                "scopes": len(self.scopes),
            },
            "first_ts": self.first_ts,
            "last_ts": self.last_ts,
            "last_activity_epoch": self.last_activity_epoch,
        }
        snapshot["recent"] = [dict(item) for item in list(self.recent)[:COMPACT_RECENT]]
        if detailed:
            snapshot["recent"] = [dict(item) for item in self.recent]
            snapshot["search_feed"] = [dict(item) for item in self.search_feed]
            snapshot["entries"] = [dict(item) for item in self.entries]
            snapshot["maintenance"] = [dict(item) for item in self.maintenance]
            snapshot["failures"] = [dict(item) for item in self.failures]
        return snapshot
