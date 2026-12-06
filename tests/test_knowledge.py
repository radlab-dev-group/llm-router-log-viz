"""Agentic-knowledge log lines: parsing, aggregation, snapshot shape."""
from llm_router_log_viz.knowledge import (
    KnowledgeRegistry,
    parse_knowledge_line,
)
from llm_router_log_viz.state import DashboardState

WIRED = (
    "2026-12-01 10:00:00,100 INFO llm_router_plugins.utils.knowledge.agentic_knowledge.plugin: "
    "agentic knowledge wired: adapters=[codex], engine=configured, redis=configured, read=True, "
    "retrieval=hybrid:on/rerank:on, write=False, archive=True, docs=auto, escalation=False, "
    "phase_rules=OFF (nothing will be mined), stream=kb:events"
)
REQUEST = (
    "2026-12-01 10:00:05,100 DEBUG ...plugin: agentic knowledge request: adapter=codex "
    "class=main scope=repo/api mode=implement items=4:message,function_call:apply_patch activity=-"
)
MINED = (
    "2026-12-01 10:00:05,200 DEBUG ...plugin: agentic knowledge mined: "
    "events=2 kinds=recipe,deadend loop=3"
)
SEARCH_ASKED = "2026-12-01 10:00:05,300 INFO ...sse: knowledge search asked 'napraw test' categories=recipe"
SEARCH_ANSWERED = (
    "2026-12-01 10:00:05,450 INFO ...sse: knowledge search answered (kb_repo-api): "
    "3 hits in 148 ms, scale=cosine; recipe x2"
)
SEARCH_MEMO = (
    "2026-12-01 10:00:06,100 INFO ...sse: knowledge search answered from memo (kb_repo-api): "
    "3 hits, engine not asked"
)
SEARCH_EMPTY = (
    "2026-12-01 10:00:06,400 INFO ...sse: knowledge search answered (kb_repo-new): "
    "nothing indexed yet"
)
SEARCH_FAILED = (
    "2026-12-01 10:00:07,100 WARNING ...sse: knowledge search failed (kb_repo-api) "
    "after 5002 ms: TimeoutError"
)
# ------------------------------------------------- what the router wired itself
UTILITY_PIPELINE = (
    "2026-12-01 09:57:06,100 DEBUG ep: llm-router utils pipeline: "
    "['agentic_routing_codex', 'agentic_routing_claude_code']"
)
UTILITY_REGISTERED_CODEX = (
    "2026-12-01 09:57:06,200 INFO ep: [utils] Registered utility plugin "
    "'agentic_routing_codex' as instance 'CodexRoutingPlugin'"
)
UTILITY_REGISTERED_CLAUDE = (
    "2026-12-01 09:57:06,300 INFO ep: [utils] Registered utility plugin "
    "'agentic_routing_claude_code' as instance 'ClaudeCodeRoutingPlugin'"
)
SEMANTIC_INDEX = "2026-12-01 09:57:06,400 INFO ep: Index built: 6 targets, 175 total embeddings."
EMBEDDING_MODEL = (
    "2026-12-01 09:57:06,500 INFO ep: Loading embedding model: /models/google/embeddinggemma-300m"
)
EMBEDDING_LOADED = "2026-12-01 09:57:06,600 INFO ep: Embedding model loaded successfully."
EMBEDDING_PROMPTS = (
    "2026-12-01 09:57:06,700 INFO st: Loaded 14 prompts with these keys: "
    "['query', 'document', 'BitextMining']"
)
FAISS_LOADED = "2026-12-01 09:57:06,800 INFO faiss.loader: Loading faiss with AVX2 support."
SEMANTIC_DISABLED = (
    "2026-12-01 09:57:06,900 WARNING ep: Codex semantic routing disabled: ValueError"
)
WORKER_STARTED = (
    "2026-12-01 10:00:08,100 INFO worker: knowledge worker started "
    "(group=kb consumer=host-1 stream=kb:events)"
)
WORKER_IDLE = (
    "2026-12-01 10:00:09,100 INFO worker: knowledge worker idle (indexed=12 dropped=1 pending=4 "
    "oldest_age_s=30 stream=kb:events group=kb)"
)
WORKER_STOPPED = "2026-12-01 10:00:20,100 INFO worker: knowledge worker stopped (42 indexed, 3 dropped)"
BATCH = "2026-12-01 10:00:10,100 INFO worker: knowledge batch: 4 read, 3 indexed, 1 dropped in 0.4s"
ENTRY = (
    "2026-12-01 10:00:10,200 DEBUG worker: knowledge entry 1701-0: kind=recipe scope=repo/api "
    "thread=t-1 fingerprint=abc123"
)
ENTRY_SKIPPED = "2026-12-01 10:00:10,250 DEBUG worker: knowledge entry 1701-1 skipped (version this worker reads is 3)"
INDEX_RETRY = (
    "2026-12-01 10:00:10,300 WARNING worker: knowledge index failed, retrying "
    "(fingerprint=abc123, attempt 1/3, ConnectionError)"
)
INDEX_DROP = "2026-12-01 10:00:10,400 ERROR worker: knowledge index failed, dropping (fingerprint=abc123, TimeoutError)"
UPLOAD_FAILED = (
    "2026-12-01 10:00:10,500 WARNING worker: knowledge upload of 2 document(s) "
    "to kb_repo-api failed: SSEError"
)
SUPERSEDED = "2026-12-01 10:00:11,100 INFO worker: knowledge superseded 2 older recipe(s) of deadbeef in kb_repo-api"
DOCS_RETIRED = (
    "2026-12-01 10:00:11,400 INFO worker: knowledge docs retired 5 superseded "
    "document(s) in kb_repo-api_docs"
)
RETENTION = (
    "2026-12-01 10:00:11,500 INFO worker: knowledge retention deleted 7 archived document(s) older than "
    "2026-01-01T00:00:00 from kb_repo-api_sessions"
)
CACHE_CLEARED = "2026-12-01 10:00:11,600 INFO worker: knowledge cache cleared: 9 key(s) removed (dedup=9)"
PUBLISH_INCOMPLETE = (
    "2026-12-01 10:00:14,100 WARNING ...events: knowledge publish incomplete: "
    "1 published, 0 deduplicated, 2 failed (RedisError)"
)
BUDGET = (
    "2026-12-01 10:00:12,100 WARNING ...plugin: knowledge read budget of 1.0s spent before 2 of 3 "
    "search(es) of repo/api could start (one call is allowed 0.5s): raise READ_TIMEOUT_SECONDS"
)
PARSE_FAILED = "2026-12-01 10:00:13,100 WARNING ...plugin: agentic knowledge parse failed: KeyError"
WRITE_SKIPPED = "2026-12-01 10:00:13,400 DEBUG ...plugin: agentic knowledge write skipped: write disabled"
UNRELATED = "2026-12-01 10:00:15,100 DEBUG llm_router_api.core.server: nothing to see here"


# ---------------------------------------------------------------- line parsing
def test_wired_line_keeps_summary():
    payload = parse_knowledge_line(WIRED)
    assert payload["kind"] == "wired"
    assert payload["summary"].startswith("adapters=[codex]")
    assert "phase_rules=OFF" in payload["summary"]


def test_request_line_keeps_adapter_scope_mode():
    payload = parse_knowledge_line(REQUEST)
    assert payload["kind"] == "request"
    assert (payload["adapter"], payload["cls"], payload["scope"], payload["mode"]) == (
        "codex", "main", "repo/api", "implement",
    )


def test_mined_line_splits_kinds():
    payload = parse_knowledge_line(MINED)
    assert payload["kind"] == "mined"
    assert payload["events"] == 2
    assert payload["kinds"] == ["recipe", "deadend"]
    assert payload["loop"] == 3


def test_mined_line_without_kinds():
    payload = parse_knowledge_line(MINED.replace("kinds=recipe,deadend", "kinds=-"))
    assert payload["kinds"] == []


def test_search_lines_are_told_apart():
    assert parse_knowledge_line(SEARCH_ANSWERED)["kind"] == "search_answered"
    assert parse_knowledge_line(SEARCH_MEMO)["kind"] == "search_memo"
    assert parse_knowledge_line(SEARCH_EMPTY)["kind"] == "search_empty"
    assert parse_knowledge_line(SEARCH_FAILED)["kind"] == "search_failed"
    assert parse_knowledge_line(SEARCH_ASKED)["kind"] == "search_asked"


def test_search_answered_keeps_hits_ms_scale():
    payload = parse_knowledge_line(SEARCH_ANSWERED)
    assert payload["collection"] == "kb_repo-api"
    assert payload["hits"] == 3
    assert payload["ms"] == 148
    assert payload["scale"] == "cosine;"


def test_search_failed_keeps_duration_and_reason():
    payload = parse_knowledge_line(SEARCH_FAILED)
    assert payload["ms"] == 5002
    assert payload["reason"] == "TimeoutError"


def test_worker_lines():
    assert parse_knowledge_line(WORKER_STARTED)["group"] == "kb"
    assert parse_knowledge_line(WORKER_STARTED)["consumer"] == "host-1"
    idle = parse_knowledge_line(WORKER_IDLE)
    assert (idle["indexed"], idle["dropped"], idle["pending"], idle["oldest_age_s"]) == (12, 1, 4, 30)
    stopped = parse_knowledge_line(WORKER_STOPPED)
    assert (stopped["indexed"], stopped["dropped"]) == (42, 3)
    batch = parse_knowledge_line(BATCH)
    assert (batch["read"], batch["indexed"], batch["dropped"], batch["seconds"]) == (4, 3, 1, 0.4)


def test_entry_lines():
    entry = parse_knowledge_line(ENTRY)
    assert (entry["kind"], entry["kind_name"], entry["scope"], entry["fingerprint"]) == (
        "entry", "recipe", "repo/api", "abc123",
    )
    assert parse_knowledge_line(ENTRY_SKIPPED)["version"] == 3


def test_index_failure_levels_are_distinct():
    assert parse_knowledge_line(INDEX_RETRY)["attempt"] == 1
    assert parse_knowledge_line(INDEX_RETRY)["max_attempts"] == 3
    assert parse_knowledge_line(INDEX_DROP)["reason"] == "TimeoutError"


def test_maintenance_lines_share_a_kind():
    assert parse_knowledge_line(SUPERSEDED)["what"] == "superseded"
    assert parse_knowledge_line(DOCS_RETIRED)["what"] == "docs_retired"
    assert parse_knowledge_line(RETENTION)["what"] == "retention"
    assert parse_knowledge_line(CACHE_CLEARED)["n"] == 9


def test_publish_and_budget_lines():
    publish = parse_knowledge_line(PUBLISH_INCOMPLETE)
    assert (publish["published"], publish["dedup"], publish["failed"]) == (1, 0, 2)
    budget = parse_knowledge_line(BUDGET)
    assert (budget["skipped"], budget["total"]) == (2, 3)


def test_unrelated_lines_are_ignored():
    assert parse_knowledge_line(UNRELATED) is None
    assert parse_knowledge_line("") is None


def test_other_layer_warnings_become_generic_failures():
    payload = parse_knowledge_line(
        "2026-12-01 10:00:30,000 WARNING ...events: knowledge xadd failed: RedisError"
    )
    assert payload["kind"] == "failure"
    assert "xadd failed" in payload["message"]


# --------------------------------------------------------------- aggregation
def registry_with(lines) -> KnowledgeRegistry:
    registry = KnowledgeRegistry()
    for number, line in enumerate(lines, 1):
        registry.ingest(line, line_no=number)
    return registry


def test_plugin_counters():
    registry = registry_with([WIRED, REQUEST, MINED, PARSE_FAILED, WRITE_SKIPPED, BUDGET])
    snap = registry.snapshot()
    plugin = snap["plugin"]
    assert plugin["requests"] == 1
    assert plugin["mined_events"] == 2
    assert plugin["parse_failures"] == 1
    assert plugin["write_skips"] == 1
    assert plugin["budget_skips"] == 1
    assert plugin["kinds"]["recipe"] == 1
    assert plugin["kinds"]["playbook"] == 0
    assert snap["wiring"]["summary"].startswith("adapters=")


def test_search_counters_and_collection_rollup():
    registry = registry_with([SEARCH_ASKED, SEARCH_ANSWERED, SEARCH_MEMO, SEARCH_EMPTY, SEARCH_FAILED])
    snap = registry.snapshot()
    assert snap["searches"] == {"asked": 1, "answered": 1, "memo": 1, "empty": 1, "failed": 1}
    assert snap["search_hits_total"] == 6
    collection = next(c for c in snap["collections"] if c["collection"] == "kb_repo-api")
    assert collection["asked"] == 3
    assert collection["failed"] == 1
    assert collection["hits"] == 6
    # Only measured calls (answered + failed) feed the average.
    assert collection["avg_ms"] == round((148 + 5002) / 2, 1)


def test_worker_lifecycle_and_counters():
    registry = registry_with([WORKER_STARTED, WORKER_IDLE, BATCH, ENTRY, ENTRY_SKIPPED,
                              INDEX_RETRY, INDEX_DROP, UPLOAD_FAILED])
    worker = registry.snapshot()["worker"]
    assert worker["state"] == "running"
    assert (worker["group"], worker["consumer"], worker["stream"]) == ("kb", "host-1", "kb:events")
    assert (worker["indexed"], worker["dropped"], worker["pending"]) == (12, 1, 4)
    assert worker["batches"] == 1
    assert worker["avg_batch_s"] == 0.4
    assert worker["entry_seen"] == 1
    assert worker["entry_skipped"] == 1
    assert worker["index_retries"] == 1
    assert worker["index_drops"] == 1
    assert worker["uploads_failed"] == 1


def test_worker_stop_overrides_running():
    registry = registry_with([WORKER_STARTED, WORKER_IDLE, WORKER_STOPPED])
    worker = registry.snapshot()["worker"]
    assert worker["state"] == "stopped"
    assert worker["indexed"] == 42


def test_worker_absent_stays_unknown():
    assert registry_with([WIRED]).snapshot()["worker"]["state"] == "unknown"


def test_scopes_collect_requests_and_kinds():
    registry = registry_with([REQUEST, MINED, ENTRY])
    scopes = registry.snapshot()["scopes"]
    assert len(scopes) == 1
    assert scopes[0]["scope"] == "repo/api"
    assert scopes[0]["requests"] == 1
    # Per-scope kinds come from the worker's entry lines, the only ones naming a kind.
    assert scopes[0]["kinds"] == {"recipe": 1}


def test_scope_placeholder_is_not_a_scope():
    registry = registry_with([REQUEST.replace("scope=repo/api", "scope=-")])
    assert registry.snapshot()["scopes"] == []


def test_maintenance_feed_and_failures():
    registry = registry_with([SUPERSEDED, RETENTION, CACHE_CLEARED, INDEX_DROP, PARSE_FAILED])
    snap = registry.snapshot(detailed=True)
    assert {item["what"] for item in snap["maintenance"]} == {"superseded", "retention", "cache_cleared"}
    assert snap["totals"]["failures"] == 2
    assert {item["what"] for item in snap["failures"]} == {"index_drop", "parse"}


def test_recent_feed_newest_first_and_compact():
    registry = registry_with([WIRED, REQUEST, MINED])
    detailed = registry.snapshot(detailed=True)["recent"]
    assert detailed[0]["kind"] == "mined"
    assert detailed[-1]["kind"] == "wired"
    compact = registry.snapshot(detailed=False)
    assert "search_feed" not in compact
    assert len(compact["recent"]) <= 25


def test_ingest_returns_none_for_other_layers():
    registry = KnowledgeRegistry()
    assert registry.ingest(UNRELATED) is None
    assert registry.total_lines == 0


# ------------------------------------------------------------- state wiring
def test_dashboard_state_feeds_knowledge():
    state = DashboardState()
    for number, line in enumerate([WIRED, REQUEST, MINED, SEARCH_ANSWERED, BATCH, ENTRY], 1):
        state.add_raw_line(line)
        state.add_request_line(line, line_no=number)
    snapshot = state.snapshot()
    assert snapshot["knowledge"]["plugin"]["requests"] == 1
    assert snapshot["knowledge"]["plugin"]["mined_events"] == 2
    assert snapshot["knowledge"]["worker"]["batches"] == 1
    # Snapshot payloads stay compact: full feeds live behind /api/knowledge.
    assert "entries" not in snapshot["knowledge"]


# --------------------------------------------------------------- bootstrap view
def test_router_startup_lines_are_knowledge_evidence():
    assert parse_knowledge_line(UTILITY_PIPELINE)["plugins"] == [
        "agentic_routing_codex", "agentic_routing_claude_code",
    ]
    assert parse_knowledge_line(UTILITY_REGISTERED_CODEX)["instance"] == "CodexRoutingPlugin"
    assert parse_knowledge_line(SEMANTIC_INDEX)["embeddings"] == 175
    assert parse_knowledge_line(EMBEDDING_MODEL)["path"].endswith("embeddinggemma-300m")
    assert parse_knowledge_line(EMBEDDING_LOADED)["kind"] == "embedding_loaded"
    assert parse_knowledge_line(EMBEDDING_PROMPTS)["keys"] == ["query", "document", "BitextMining"]
    assert parse_knowledge_line(FAISS_LOADED)["isa"] == "AVX2"
    assert parse_knowledge_line(SEMANTIC_DISABLED)["kind"] == "semantic_disabled"
    assert parse_knowledge_line(SEMANTIC_DISABLED)["error"] == "ValueError"


def test_bootstrap_fills_what_the_plugin_never_said():
    snap = registry_with([
        UTILITY_PIPELINE, UTILITY_PIPELINE, UTILITY_REGISTERED_CODEX,
        UTILITY_REGISTERED_CLAUDE, SEMANTIC_INDEX, EMBEDDING_MODEL,
        EMBEDDING_LOADED, EMBEDDING_PROMPTS, FAISS_LOADED,
    ]).snapshot()
    boot = snap["bootstrap"]
    assert boot["pipeline"] == ["agentic_routing_codex", "agentic_routing_claude_code"]
    assert [item["name"] for item in boot["registered"]] == [
        "agentic_routing_codex", "agentic_routing_claude_code",
    ]
    assert (boot["index"]["targets"], boot["index"]["embeddings"]) == (6, 175)
    assert boot["embedding_loaded"] is True
    assert boot["embedding_prompts"] == 14
    assert boot["faiss"] == "AVX2"
    # The pipeline is logged once per handler; the feed keeps one of the nine.
    assert boot["pipeline_lines"] == 2
    assert boot["lines"] == 9


def test_a_repeated_pipeline_line_does_not_flood_the_feed():
    registry = registry_with([UTILITY_PIPELINE] * 5 + [REQUEST])
    kinds = [item["kind"] for item in registry.snapshot(detailed=True)["recent"]]
    assert kinds.count("utility_pipeline") == 1
    assert "request" in kinds


def test_bootstrap_is_empty_until_the_router_says_something():
    boot = registry_with([WIRED, REQUEST]).snapshot()["bootstrap"]
    assert boot == {
        "lines": 0, "pipeline": [], "pipeline_ts": "", "pipeline_lines": 0,
        "registered": [], "index": None, "embedding_model": "",
        "embedding_model_ts": "", "embedding_loaded": False,
        "embedding_prompts": 0, "embedding_keys": [], "faiss": "",
        "semantic_disabled": "", "semantic_disabled_ts": "",
    }


# ------------------------------------------- why the tab is empty at all
def test_the_one_boot_line_that_says_the_semantic_layer_never_came_up():
    """Both living boots of `sample_logs_3` write it, and neither loads the model."""
    registry = registry_with([SEMANTIC_DISABLED, EMBEDDING_MODEL, FAISS_LOADED, SEMANTIC_DISABLED])
    snap = registry.snapshot()
    boot = snap["bootstrap"]
    assert boot["semantic_disabled"] == "ValueError"
    assert boot["semantic_disabled_ts"] == "2026-12-01 09:57:06,900"
    assert boot["embedding_loaded"] is False
    assert boot["index"] is None
    # The repeat is counted, not fed twice.
    assert boot["lines"] == 4
    kinds = [item["kind"] for item in snap["recent"]]
    assert kinds.count("semantic_disabled") == 1


def test_a_log_where_the_plugin_spoke_has_nothing_to_explain():
    registry = registry_with([WIRED, REQUEST, MINED, SEMANTIC_DISABLED])
    snap = registry.snapshot()
    assert snap["wiring"] is not None
    assert snap["plugin"]["requests"] == 1
    assert snap["plugin"]["mined_events"] == 2
