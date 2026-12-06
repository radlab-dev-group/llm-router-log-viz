"""Router diagnostics lines: fallbacks, retries, services, LB, auth, keep-alive."""
from llm_router_log_viz.diagnostics import (
    DiagnosticsRegistry,
    parse_diagnostics_line,
)
from llm_router_log_viz.state import DashboardState

FALLBACK = (
    "2026-12-01 10:00:20,100 WARNING llm_router_api.core.model_handler: No available provider "
    "for model 'gpt-x' (all providers busy) - falling back to model 'gpt-y'"
)
CHAIN_FAILURE = (
    "2026-12-01 10:00:21,100 ERROR llm_router_api.core.model_handler: No provider available "
    "for model 'gpt-x' (fallback chain: gpt-x -> gpt-y): TimeoutError"
)
CHAIN_FAILURE_SIMPLE = (
    "2026-12-01 10:00:21,100 ERROR llm_router_api.core.model_handler: No provider available "
    "for model 'gpt-x': no providers at all"
)
CONTEXT_WARNING = (
    "2026-12-01 10:00:22,100 WARNING llm_router_api.core.model_handler: Fallback model 'gpt-y' "
    "has a smaller context (32768 tokens) than the requested model 'gpt-x' (131072 tokens)"
)
PROVIDER_RETRY = (
    "2026-12-01 10:00:23,100 WARNING llm_router_api.endpoints.http_dispatch: "
    " Provider lab-7b responded with 503. Retrying 1/3."
)
CONNECTION_RETRY = (
    "2026-12-01 10:00:24,100 WARNING urllib3.connectionpool: Retrying "
    "(Retry(total=0, connect=0, read=0, redirect=0, status=0)) after connection broken by "
    "'NewConnectionError('<urllib3.connection.HTTPConnection object at 0x7f>: Failed to "
    "establish a new connection: [Errno 113] No route to host')': /v1/chat"
)
PROVIDER_ERROR = (
    "2026-12-01 10:00:25,100 ERROR llm_router_api.endpoints.http_dispatch: [err] provider lab-7b "
    "— URL: http://10.0.0.5:7000/v1 — error: request exceeds the context"
)
STREAM_FAIL = (
    "2026-12-01 10:00:26,100 ERROR llm_router_api.core.stream_handler: "
    "Provider request failed: HTTP 500 — boom"
)
SERVICES_DOWN = (
    "2026-12-01 10:00:27,100 WARNING llm_router_api.core.monitor.services_monitor: "
    "[services-monitor.status] host http://10.0.0.9:8080 is unreachable"
)
SERVICES_UP = (
    "2026-12-01 10:00:28,100 DEBUG llm_router_api.core.monitor.services_monitor: "
    "[services-monitor.status] host http://10.0.0.9:8080 is available"
)
SERVICES_PROBE_FAIL = (
    "2026-12-01 10:00:28,400 DEBUG llm_router_api.core.monitor.services_monitor: "
    "[services-monitor] probe failed for http://10.0.0.9:8080: ConnectionError"
)
SERVICES_NO_HOST = (
    "2026-12-01 10:00:28,500 WARNING llm_router_api.core.monitor.services_monitor: "
    "[services-monitor] no host defined for strategy guardrail-x"
)
SERVICES_THREAD = (
    "2026-12-01 10:00:28,600 DEBUG llm_router_api.core.monitor.services_monitor: [services-monitor] "
    "thread started"
)
LB_STRATEGY = (
    "2026-12-01 10:00:29,100 INFO llm_router_api.core.lb.provider_strategy_facade: "
    "[Load balancing] Strategy FirstAvailableOptimNWorkersStrategy"
)
SLOT_STALE = (
    "2026-12-01 10:00:30,100 WARNING lb: first_available_optim_nworkers: 3 worker slot(s) "
    "were held for more than 900 s without being released and are left to expire within 120 s"
)
SLOT_RENEW = (
    "2026-12-01 10:00:31,100 WARNING lb: first_available_optim_nworkers: could not renew 2 worker slot(s): "
    "RedisError"
)
SLOT_ACQUIRE = (
    "2026-12-01 10:00:32,100 WARNING lb: first_available_optim_nworkers: "
    "could not acquire a slot of provider 'lab-7b' for model 'gpt-x': TimeoutError"
)
AUTH_INVALID = (
    "2026-12-01 10:00:33,100 WARNING llm_router_api.auth.middleware: "
    "Authentication failed: invalid key (prefix=sk-abc)"
)
AUTH_DENIED = (
    "2026-12-01 10:00:34,100 WARNING llm_router_api.auth.middleware: "
    "Authorization failed: key=k1 endpoint=POST:/v1/responses reason=denied_by_policy"
)
AUTH_OK = (
    "2026-12-01 10:00:35,100 DEBUG llm_router_api.auth.middleware: "
    "Auth OK: key=k1 endpoint=POST:/v1/responses model=auto_codex"
)
AUTH_QUERY = (
    "2026-12-01 10:00:36,100 WARNING llm_router_api.auth.middleware: "
    "api_key in query string rejected; use Authorization or x-api-key header"
)
KEEP_ALIVE_FAILED = (
    "2026-12-01 10:00:37,100 ERROR llm_router_api.core.monitor.keep_alive: "
    "[keep-alive] request failed model=gpt-x id=p-1 host=http://10.0.0.5:7000 "
    "api_type=openai err=ConnectionError"
)
KEEP_ALIVE_NO_PROVIDER = (
    "2026-12-01 10:00:38,100 ERROR llm_router_api.core.monitor.keep_alive: "
    "[keep-alive] provider not found for model=gpt-x host=http://10.0.0.5:7000"
)
KEEP_ALIVE_UNSUPPORTED = (
    "2026-12-01 10:00:39,100 WARNING llm_router_api.core.monitor.keep_alive: "
    "[keep-alive] unsupported api_type=weird (model=gpt-x)"
)
KEEP_ALIVE_SENT = (
    "2026-12-01 10:00:40,100 INFO llm_router_api.core.monitor.keep_alive: "
    "[keep-alive] Sending prompt to openai model=gpt-x host=http://10.0.0.5:7000"
)
PLUGIN_FAIL = (
    "2026-12-01 10:00:41,100 ERROR guardrails.my_guard: MyGuardrail failed to process payload: boom"
)
GUNICORN = (
    "2026-12-01 09:59:00,100 INFO llm_router_api.core.server: Gunicorn configuration: "
    "workers=4 threads=16 worker_class=gthread timeout=0"
)
WAITRESS = (
    "2026-12-01 09:59:01,100 INFO llm_router_api.core.server: "
    "Starting Waitress server on 0.0.0.0:8000 with 4 threads..."
)
AUTH_ENABLED = "2026-12-01 09:58:00,100 INFO llm_router_api.core.engine: [AUTH] Authentication is ENABLED"
UNRELATED = "2026-12-01 10:00:42,100 DEBUG llm_router_api.core.server: all quiet"
HOST_PROBE = (
    "2026-12-01 10:00:43,100 DEBUG facade: [provider-monitor.status] cfg-1 "
    "[http://10.0.0.5:7000] model=gpt-x status=true reason=ok"
)
VERBOSE_ON = (
    "2026-12-01 09:57:00,100 WARNING __main__: VERBOSE MODE IS ON: raw, UNMASKED request "
    "parameters are written to the log. This exposes PII and must never be committed."
)
TRIGGER_MODEL = "2026-12-01 09:57:01,100 INFO ep: Overriding trigger model: auto_codex"
FALLBACK_MODE = "2026-12-01 09:57:02,100 INFO ep: Overriding fallback mode: implement"
EMBEDDING = (
    "2026-12-01 09:57:03,100 INFO ep: Loading embedding model: "
    "/models/community/google/embeddinggemma-300m"
)
EMBEDDING_DONE = "2026-12-01 09:57:04,100 INFO ep: Embedding model loaded successfully."
INDEX_BUILT = "2026-12-01 09:57:05,100 INFO ep: Index built: 6 targets, 175 total embeddings."
UTILITY_PIPELINE = (
    "2026-12-01 09:57:06,100 DEBUG ep: llm-router utils pipeline: "
    "['agentic_routing_codex', 'agentic_routing_claude_code']"
)
STREAM_TYPE = "2026-12-01 10:00:44,100 DEBUG ep: Stream type: StreamConversion.OPENAI"
MASKING_EMPTY = "2026-12-01 10:00:44,200 DEBUG ep: Masking mappings: {}"
MASKING_MAPPED = '2026-12-01 10:00:44,300 DEBUG ep: Masking mappings: {"PESEL": "<id>"}'
MEMORY_SKIP = (
    "2026-12-01 10:00:44,400 INFO llm_router_api.endpoints.endpoint_i: "
    "Codex routing memory not written: incomparable history"
)
# A reinstalled router (1.1.13) writes its own banner on the way up -- with a
# non-breaking hyphen (U+2011) in ``LLM‑Router`` -- and tags every line with
# the request it belongs to.
BOOT = "2026-12-06 04:49:28,714 INFO __main__: Starting LLM‑Router API with gunicorn"
VERSION = "2026-12-06 04:53:33,159 INFO ep:   -> Running LLM-Router version: 1.1.13 [request_id=-]"
EMBEDDING_OVERRIDE = (
    "2026-12-06 04:53:26,347 INFO ep: Overriding embedding model: "
    "/mnt/data2/llms/models/community/google/embeddinggemma-2 [request_id=-]"
)
SEMANTIC_DISABLED = (
    "2026-12-06 04:53:33,136 WARNING ep: Codex semantic routing disabled: ValueError "
    "[request_id=-]"
)
REDIS_FAILED = (
    "2026-12-06 04:49:40,510 ERROR llm_router_api.core.lb.provider_strategy_facade: "
    "Failed to clear Redis buffers: Error -2 connecting to "
    "http://192.168.100.67:6379. Name or service not known."
)
START_FAILED = "2026-12-06 04:49:49,712 ERROR __main__: Failed to start the server"
# What the reinstalled router says about the machine it landed on. Every one of
# these is verbatim from ``resouces/sample_logs_3/llm-router.log``.
CONFIG_SCHEMA = (
    "2026-12-06 04:56:45,952 DEBUG llm_router_api.core.config_schema: [config-schema] "
    "jsonschema is not installed; the structure of the config is not checked [request_id=-]"
)
ST_MODEL = (
    "2026-12-06 04:53:33,107 INFO sentence_transformers.base.model: Loading "
    "SentenceTransformer model from /mnt/data2/llms/models/community/google/"
    "embeddinggemma-2. [request_id=-]"
)
ST_VERSION = (
    "2026-12-06 04:53:33,108 WARNING sentence_transformers.base.model: This model was "
    "created with Sentence Transformers version 6.1.0, but you're using version 5.5.1. "
    "Consider updating to the latest version to avoid potential issues. [request_id=-]"
)
FAISS_OPT = (
    "2026-12-06 04:56:46,058 DEBUG faiss.loader: Environment variable FAISS_OPT_LEVEL "
    "is not set, so let's pick the instruction set according to the current CPU [request_id=-]"
)
METRICS_PREPARE = (
    "2026-12-06 04:56:49,489 INFO llm_router_api.core.metrics: "
    "[Prometheus] preparing metrics request hooks [request_id=-]"
)
METRICS_REGISTER = (
    "2026-12-06 04:56:49,490 INFO llm_router_api.core.metrics: "
    "[Prometheus] registering metrics request hooks [request_id=-]"
)
REDIS_CONNECT = (
    "2026-12-06 04:49:44,268 ERROR llm_router_api.core.lb.provider_strategy_facade: "
    "Error -2 connecting to http://192.168.100.67:6379. Name or service not known."
)
LB_REDIS_REMOVE = (
    "2026-12-06 04:56:45,977 DEBUG llm_router_api.core.lb.provider_strategy_facade: "
    "Removing FirstAvailableOptimNWorkersStrategy => "
    "fa_optim_nworkers_model:qwen_Qwen4_35B_A3B_Uncensored:hosts from redis"
)
KEEP_ALIVE_MONITOR = (
    "2026-12-06 04:56:46,014 DEBUG llm_router_api.core.lb.provider_strategy_facade: "
    "[keep-alive-monitor] thread started"
)
KEEP_ALIVE_MONITOR_DELETE = (
    "2026-12-06 04:56:46,013 DEBUG llm_router_api.core.lb.provider_strategy_facade: "
    "[keep-alive-monitor] deleting keepalive:providers:next_wakeup"
)


# ---------------------------------------------------------------- line parsing
def test_fallback_and_chain_failures():
    fallback = parse_diagnostics_line(FALLBACK)
    assert fallback["kind"] == "fallback"
    assert (fallback["from_model"], fallback["to_model"]) == ("gpt-x", "gpt-y")
    assert fallback["reason"] == "all providers busy"
    chain = parse_diagnostics_line(CHAIN_FAILURE)
    assert chain["kind"] == "chain_failure"
    assert chain["model"] == "gpt-x"
    assert chain["chain"] == "gpt-x -> gpt-y"
    simple = parse_diagnostics_line(CHAIN_FAILURE_SIMPLE)
    assert simple["kind"] == "chain_failure"
    assert simple["chain"] == ""


def test_fallback_vs_plain_provider_line():
    # The keep-alive response line mentions a model but is not a fallback.
    assert parse_diagnostics_line(
        "2026-12-01 10:00:44,100 DEBUG ka: [keep-alive] response model=gpt-x id=p-1 api_type=openai status=200"
    ) is None


def test_context_warning():
    payload = parse_diagnostics_line(CONTEXT_WARNING)
    assert payload["kind"] == "context_warning"
    assert payload["to_size"] == 32768
    assert payload["requested_size"] == 131072


def test_provider_retry():
    payload = parse_diagnostics_line(PROVIDER_RETRY)
    assert payload["kind"] == "provider_retry"
    assert payload["provider"] == "lab-7b"
    assert (payload["attempt"], payload["max_attempts"]) == (1, 3)


def test_connection_retry_cleans_nested_quotes():
    payload = parse_diagnostics_line(CONNECTION_RETRY)
    assert payload["kind"] == "connection_retry"
    assert payload["reason"].startswith("NewConnectionError: Failed to establish")
    assert "No route to host" in payload["reason"]
    assert "object at 0x" not in payload["reason"]
    assert payload["path"] == "/v1/chat"


def test_provider_and_stream_errors():
    provider = parse_diagnostics_line(PROVIDER_ERROR)
    assert provider["kind"] == "provider_error"
    assert provider["provider"] == "lab-7b"
    stream = parse_diagnostics_line(STREAM_FAIL)
    assert stream["kind"] == "provider_error"
    assert stream["status"] == 500
    assert stream["error"].startswith("boom")


def test_services_lines():
    down = parse_diagnostics_line(SERVICES_DOWN)
    assert (down["kind"], down["verdict"]) == ("services_status", "unreachable")
    up = parse_diagnostics_line(SERVICES_UP)
    assert (up["kind"], up["verdict"]) == ("services_status", "available")
    probe = parse_diagnostics_line(SERVICES_PROBE_FAIL)
    assert probe["kind"] == "services_probe_failed"
    assert probe["host"] == "http://10.0.0.9:8080"
    assert parse_diagnostics_line(SERVICES_NO_HOST)["strategy"] == "guardrail-x"
    assert parse_diagnostics_line(SERVICES_THREAD)["action"] == "started"


def test_lb_lines():
    assert parse_diagnostics_line(LB_STRATEGY)["strategy"] == "FirstAvailableOptimNWorkersStrategy"
    stale = parse_diagnostics_line(SLOT_STALE)
    assert (stale["what"], stale["n"], stale["seconds"]) == ("stale", 3, 900)
    assert parse_diagnostics_line(SLOT_RENEW)["n"] == 2
    acquire = parse_diagnostics_line(SLOT_ACQUIRE)
    assert (acquire["provider"], acquire["model"]) == ("lab-7b", "gpt-x")


def test_slot_release_variants_and_unconfigured_provider():
    release = parse_diagnostics_line(
        "2026-12-01 10:00:32,400 WARNING lb: first_available_optim_nworkers: could not release "
        "the slot of provider 'lab-7b' (model 'gpt-x'); it expires in 120s: RedisError"
    )
    assert (release["what"], release["provider"], release["model"]) == ("release", "lab-7b", "gpt-x")
    assert release["error"] == "RedisError"
    plain = parse_diagnostics_line(
        "2026-12-01 10:00:32,500 WARNING lb: first_available_optim_nworkers: could not release "
        "the slot of provider 'lab-7b': RedisError"
    )
    assert (plain["what"], plain["provider"], plain["model"]) == ("release", "lab-7b", "")
    read = parse_diagnostics_line(
        "2026-12-01 10:00:32,600 WARNING lb: first_available_optim_nworkers: could not read "
        "worker-slot counts for model 'gpt-x': TimeoutError"
    )
    assert (read["what"], read["model"]) == ("read", "gpt-x")
    unconfigured = parse_diagnostics_line(
        "2026-12-01 10:00:32,700 DEBUG lb: first_available_optim_nworkers: provider 'lab-9' "
        "is reported as active for model 'gpt-x' but is not in the configuration; skipping it"
    )
    assert (unconfigured["what"], unconfigured["provider"]) == ("unconfigured", "lab-9")


def test_auth_lines():
    assert parse_diagnostics_line(AUTH_INVALID)["verdict"] == "invalid_key"
    denied = parse_diagnostics_line(AUTH_DENIED)
    assert (denied["verdict"], denied["reason"]) == ("denied", "denied_by_policy")
    assert parse_diagnostics_line(AUTH_OK)["verdict"] == "ok"
    assert parse_diagnostics_line(AUTH_QUERY)["verdict"] == "query_string"


def test_keep_alive_lines():
    failed = parse_diagnostics_line(KEEP_ALIVE_FAILED)
    assert (failed["what"], failed["provider_id"]) == ("request_failed", "p-1")
    assert parse_diagnostics_line(KEEP_ALIVE_NO_PROVIDER)["what"] == "provider_not_found"
    assert parse_diagnostics_line(KEEP_ALIVE_UNSUPPORTED)["what"] == "unsupported_api_type"
    sent = parse_diagnostics_line(KEEP_ALIVE_SENT)
    assert sent["what"] == "sent"
    # The host-registry keep-alive line stays out of diagnostics.
    assert parse_diagnostics_line(HOST_PROBE) is None


def test_plugin_failure():
    payload = parse_diagnostics_line(PLUGIN_FAIL)
    assert (payload["kind"], payload["plugin"]) == ("plugin_failure", "MyGuardrail")


def test_startup_lines():
    gunicorn = parse_diagnostics_line(GUNICORN)
    assert gunicorn["what"] == "gunicorn"
    assert gunicorn["text"].startswith("workers=4")
    assert parse_diagnostics_line(WAITRESS)["what"] == "waitress"
    assert parse_diagnostics_line(AUTH_ENABLED)["what"] == "auth"


def test_unrelated_lines_are_ignored():
    assert parse_diagnostics_line(UNRELATED) is None
    # A Codex routing line must not leak into diagnostics.
    assert parse_diagnostics_line(
        "2026-12-01 10:00:45,100 INFO [llm_router_plugins.routing.codex] Codex routing: "
        "mode=plan source=explicit model=m class=main reason=explicit_agent_mode"
    ) is None


# --------------------------------------------------------------- aggregation
def registry_with(lines) -> DiagnosticsRegistry:
    registry = DiagnosticsRegistry()
    for number, line in enumerate(lines, 1):
        registry.ingest(line, line_no=number)
    return registry


def subsystem(snap, key):
    return next((item for item in snap["subsystems"] if item["key"] == key), None)


def test_fallback_subsystem_counts_and_last():
    snap = registry_with([FALLBACK, CHAIN_FAILURE, CONTEXT_WARNING]).snapshot()
    item = subsystem(snap, "fallback")
    assert item["count"] == 3
    assert item["error"] == 1
    assert item["warn"] == 2
    assert item["last"]["kind"] == "context_warning"
    # Errors outrank warnings in the panel order.
    assert snap["subsystems"][0]["key"] == "fallback"


def test_provider_subsystem():
    snap = registry_with([PROVIDER_RETRY, CONNECTION_RETRY, PROVIDER_ERROR, STREAM_FAIL]).snapshot()
    item = subsystem(snap, "provider")
    assert item["count"] == 4
    assert item["kinds"] == {
        "provider_retry": 1, "connection_retry": 1, "provider_error": 2,
    }


def test_services_host_state_tracks_verdicts():
    snap = registry_with([SERVICES_DOWN, SERVICES_PROBE_FAIL, SERVICES_UP, SERVICES_THREAD]).snapshot()
    services = snap["services"]
    assert services["thread"] == "started"
    host = services["hosts"][0]
    assert host["status"] == "up"
    assert (host["available"], host["unreachable"], host["probes"]) == (1, 1, 2)
    assert host["availability_pct"] == 50.0
    assert host["last_error"] == "ConnectionError"


def test_services_down_stays_down():
    snap = registry_with([SERVICES_UP, SERVICES_DOWN]).snapshot()
    assert snap["services"]["hosts"][0]["status"] == "down"
    assert snap["services"]["totals"] == {"hosts": 1, "up": 0, "down": 1}


def test_load_balancing_view():
    snap = registry_with([LB_STRATEGY, SLOT_STALE, SLOT_RENEW]).snapshot()
    lb = snap["load_balancing"]
    assert lb["strategy"] == "FirstAvailableOptimNWorkersStrategy"
    assert lb["slot_warnings"] == {"lb_strategy": 1, "stale": 1, "renew": 1}


def test_auth_counters():
    snap = registry_with([AUTH_OK, AUTH_OK, AUTH_INVALID, AUTH_DENIED, AUTH_QUERY]).snapshot()
    assert snap["auth"] == {"ok": 2, "invalid_key": 1, "denied": 1, "query_string": 1}


def test_keep_alive_counters():
    snap = registry_with([KEEP_ALIVE_SENT, KEEP_ALIVE_FAILED, KEEP_ALIVE_NO_PROVIDER]).snapshot()
    assert snap["keep_alive"] == {"sent": 1, "request_failed": 1, "provider_not_found": 1}


def test_startup_lines_kept():
    snap = registry_with([GUNICORN, WAITRESS, AUTH_ENABLED]).snapshot()
    whats = [item["what"] for item in snap["startup"]]
    assert set(whats) == {"auth", "gunicorn", "waitress"}


def test_a_startup_line_repeated_is_counted_not_appended():
    """The pipeline is logged once per handler — 34 times in the 2026-12-06 log."""
    snap = registry_with([GUNICORN, UTILITY_PIPELINE, UTILITY_PIPELINE, UTILITY_PIPELINE]).snapshot()
    pipeline = [item for item in snap["startup"] if item["what"] == "pipeline"]
    assert len(pipeline) == 1
    assert pipeline[0]["count"] == 3
    assert subsystem(snap, "startup")["kinds"]["pipeline"] == 3


def test_incident_feed_gating():
    registry = registry_with([AUTH_OK, GUNICORN, LB_STRATEGY, KEEP_ALIVE_SENT,
                              FALLBACK, CHAIN_FAILURE])
    snap = registry.snapshot()
    kinds = [item["kind"] for item in snap["incidents"]]
    # Counters-only kinds never reach the feed...
    assert "auth" not in kinds
    assert "startup" not in kinds
    assert "lb_strategy" not in kinds
    assert "keep_alive" not in kinds
    # ...warnings and errors always do, newest first.
    assert kinds[:2] == ["chain_failure", "fallback"]


def test_incident_feed_keeps_warns_and_errors_only():
    snap = registry_with([SERVICES_UP, SERVICES_DOWN]).snapshot()
    assert [item["kind"] for item in snap["incidents"]] == ["services_status"]


def test_compact_snapshot_bounded():
    lines = [FALLBACK] * 500
    # The SSE-attached snapshot travels a capped ticker; the on-demand view
    # carries the whole retained feed.
    snap = registry_with(lines).snapshot(detailed=False)
    assert len(snap["incidents"]) <= 30
    detailed = registry_with(lines).snapshot(detailed=True)
    assert len(detailed["incidents"]) == 200


def test_totals_and_clocks():
    snap = registry_with([FALLBACK, CHAIN_FAILURE]).snapshot()
    assert snap["totals"]["lines"] == 2
    assert snap["totals"]["error"] == 1
    assert snap["totals"]["warn"] == 1
    assert snap["first_ts"] < snap["last_ts"]
    assert snap["last_activity_epoch"] is not None


# ------------------------------------------------------------- state wiring
def test_dashboard_state_feeds_diagnostics():
    state = DashboardState()
    for number, line in enumerate(
        [FALLBACK, CHAIN_FAILURE, SERVICES_DOWN, SERVICES_UP, LB_STRATEGY, AUTH_OK, KEEP_ALIVE_FAILED], 1
    ):
        state.add_raw_line(line)
        state.add_request_line(line, line_no=number)
    diagnostics = state.snapshot()["diagnostics"]
    assert subsystem(diagnostics, "fallback")["count"] == 2
    assert diagnostics["services"]["totals"]["hosts"] == 1
    assert diagnostics["load_balancing"]["strategy"].endswith("Strategy")
    assert diagnostics["keep_alive"]["request_failed"] == 1
    # Compact: the feed is bounded, full detail behind /api/diagnostics.
    assert len(diagnostics["incidents"]) <= 30


# ------------------------------------------------- configuration and the request
def test_startup_configuration_lines():
    assert parse_diagnostics_line(VERBOSE_ON)["what"] == "verbose"
    assert parse_diagnostics_line(TRIGGER_MODEL)["text"] == "auto_codex"
    assert parse_diagnostics_line(FALLBACK_MODE)["text"] == "implement"
    assert parse_diagnostics_line(EMBEDDING)["what"] == "embedding"
    assert parse_diagnostics_line(EMBEDDING_DONE)["what"] == "embedding_loaded"
    assert parse_diagnostics_line(UTILITY_PIPELINE)["plugins"] == [
        "agentic_routing_codex", "agentic_routing_claude_code",
    ]
    index = parse_diagnostics_line(INDEX_BUILT)
    assert (index["targets"], index["embeddings"]) == (6, 175)


def test_stream_and_masking_are_per_request_evidence():
    assert parse_diagnostics_line(STREAM_TYPE)["what"] == "StreamConversion.OPENAI"
    assert parse_diagnostics_line(MASKING_EMPTY)["what"] == "empty"
    mapped = parse_diagnostics_line(MASKING_MAPPED)
    assert mapped["what"] == "mapped"
    assert mapped["mappings"] == '{"PESEL": "<id>"}'


def test_the_router_s_own_account_of_coming_up():
    """A log of 484 602 lines holds three boots, and says so in five lines."""
    assert parse_diagnostics_line(BOOT)["what"] == "boot"
    assert parse_diagnostics_line(BOOT)["server"] == "gunicorn"
    assert parse_diagnostics_line(VERSION)["what"] == "version"
    assert parse_diagnostics_line(VERSION)["text"] == "1.1.13"
    disabled = parse_diagnostics_line(SEMANTIC_DISABLED)
    assert disabled["what"] == "semantic_disabled"
    assert disabled["error"] == "ValueError"
    redis = parse_diagnostics_line(REDIS_FAILED)
    assert redis["what"] == "redis"
    assert redis["url"] == "http://192.168.100.67:6379"
    assert parse_diagnostics_line(START_FAILED)["what"] == "start_failed"
    # ``Overriding`` is the configured path, ``Loading`` the one that was read.
    assert parse_diagnostics_line(EMBEDDING_OVERRIDE)["what"] == "embedding"
    assert parse_diagnostics_line(EMBEDDING_OVERRIDE)["text"].endswith("embeddinggemma-2")


def test_a_boot_that_died_is_an_incident_and_a_start_that_survived_is_not():
    snap = registry_with([BOOT, BOOT, REDIS_FAILED, START_FAILED, VERSION]).snapshot()
    item = subsystem(snap, "startup")
    assert item["kinds"] == {"boot": 2, "redis": 1, "start_failed": 1, "version": 1}
    assert item["count"] == 5
    assert item["warn"] == 0 and item["error"] == 2
    kinds = [entry["kind"] for entry in snap["incidents"]]
    assert kinds == ["start_failed", "redis"]
    assert snap["config"]["version"] == "1.1.13"


def test_a_disabled_semantic_classifier_warns_once_per_boot():
    parsed = parse_diagnostics_line(SEMANTIC_DISABLED)
    assert parsed["level"] == "warn"
    snap = registry_with([SEMANTIC_DISABLED, SEMANTIC_DISABLED]).snapshot()
    item = subsystem(snap, "startup")
    assert item["kinds"] == {"semantic_disabled": 2}
    assert item["warn"] == 2
    assert len(snap["incidents"]) == 2


def test_config_is_lifted_out_of_the_line_feed():
    snap = registry_with([
        GUNICORN, TRIGGER_MODEL, FALLBACK_MODE, EMBEDDING, INDEX_BUILT,
        UTILITY_PIPELINE, VERBOSE_ON, AUTH_ENABLED,
    ]).snapshot()
    assert snap["config"] == {
        "gunicorn": "workers=4 threads=16 worker_class=gthread timeout=0",
        "trigger_model": "auto_codex",
        "fallback_mode": "implement",
        "embedding_model": "/models/community/google/embeddinggemma-300m",
        "index": {"targets": 6, "embeddings": 175},
        "pipeline": ["agentic_routing_codex", "agentic_routing_claude_code"],
        "verbose": ("raw, UNMASKED request parameters are written to the log. "
                    "This exposes PII and must never be committed."),
    }


def test_the_environment_the_router_landed_on():
    """Nine lines, none of them about a request, all of them about the box."""
    assert parse_diagnostics_line(CONFIG_SCHEMA)["what"] == "config_schema"
    model = parse_diagnostics_line(ST_MODEL)
    assert model["what"] == "st_model"
    # The sentence closes with a period that is not part of the path.
    assert model["path"] == "/mnt/data2/llms/models/community/google/embeddinggemma-2"
    skew = parse_diagnostics_line(ST_VERSION)
    assert skew["what"] == "st_version"
    assert (skew["created"], skew["installed"]) == ("6.1.0", "5.5.1")
    assert skew["level"] == "warn"
    assert parse_diagnostics_line(FAISS_OPT)["what"] == "faiss"
    assert parse_diagnostics_line(METRICS_PREPARE)["action"] == "preparing"
    assert parse_diagnostics_line(METRICS_REGISTER)["action"] == "registering"


def test_a_redis_that_does_not_resolve_is_read_twice_ways():
    """The connect error, and the sentence that wraps it when a boot hits it."""
    bare = parse_diagnostics_line(REDIS_CONNECT)
    assert bare["what"] == "redis_connect"
    assert bare["url"] == "http://192.168.100.67:6379"
    assert bare["reason"] == "Name or service not known"
    assert bare["code"] == "-2"
    wrapped = parse_diagnostics_line(REDIS_FAILED)
    assert wrapped["what"] == "redis"
    # The wrapper is matched first, so the address is not read twice.
    assert bare["url"] == wrapped["url"]


def test_the_monitor_threads_and_the_keys_the_strategy_lost():
    assert parse_diagnostics_line(KEEP_ALIVE_MONITOR)["what"] == "monitor_started"
    assert parse_diagnostics_line(KEEP_ALIVE_MONITOR_DELETE)["what"] == "monitor_deleted"
    removed = parse_diagnostics_line(LB_REDIS_REMOVE)
    assert removed["kind"] == "lb_redis_keys"
    assert removed["subsystem"] == "lb"
    assert removed["strategy"] == "FirstAvailableOptimNWorkersStrategy"
    assert removed["key"].endswith(":hosts")
    assert removed["store"] == "redis"


def test_an_unchecked_config_reaches_the_feed_at_debug_level():
    """It is a startup line, so only ``NOTABLE_KINDS`` lets a DEBUG line past."""
    snap = registry_with([CONFIG_SCHEMA, GUNICORN]).snapshot()
    startup = subsystem(snap, "startup")
    assert startup["kinds"] == {"config_schema": 1, "gunicorn": 1}
    assert startup["warn"] == 0 and startup["error"] == 0
    kinds = [entry["kind"] for entry in snap["incidents"]]
    assert kinds == ["config_schema"]


def test_the_whole_startup_list_travels_not_only_its_last_twelve():
    """Cutting it dropped the configuration, which a boot writes first."""
    lines = [
        GUNICORN, VERBOSE_ON, TRIGGER_MODEL, FALLBACK_MODE, EMBEDDING, UTILITY_PIPELINE,
        BOOT, VERSION, CONFIG_SCHEMA, ST_MODEL, ST_VERSION, FAISS_OPT,
        METRICS_PREPARE, METRICS_REGISTER, REDIS_CONNECT, REDIS_FAILED, START_FAILED,
        SEMANTIC_DISABLED, KEEP_ALIVE_MONITOR, KEEP_ALIVE_MONITOR_DELETE,
    ]
    snap = registry_with(lines).snapshot()
    whats = {entry["what"]: entry for entry in snap["startup"]}
    # Eighteen of the twenty lines are startup facts -- the keep-alive monitor
    # belongs to its own subsystem -- and the two Prometheus hooks are one.
    # One entry per fact, however often it was written, and none cut off.
    assert len(whats) == 17
    assert "gunicorn" in whats and "config_schema" in whats and "st_version" in whats
    assert whats["metrics"]["count"] == 2
    assert snap["config"]["gunicorn"] == "workers=4 threads=16 worker_class=gthread timeout=0"
    assert snap["config"]["embedding_loaded"].endswith("embeddinggemma-2")
    keep = subsystem(snap, "keepalive")
    assert keep["kinds"] == {"keep_alive": 2}


def test_verbose_banner_is_the_one_warning_that_reaches_the_feed():
    """It is a startup line, so only its level lets it past the feed gate."""
    snap = registry_with([GUNICORN, VERBOSE_ON, STREAM_TYPE, MASKING_EMPTY]).snapshot()
    startup = subsystem(snap, "startup")
    assert startup["warn"] == 1
    verbose = [item for item in snap["incidents"] if item["kind"] == "verbose"]
    assert len(verbose) == 1
    assert verbose[0]["level"] == "warn"
    assert verbose[0]["message"].startswith("VERBOSE:")


def test_request_subsystem_counts_stream_and_masking():
    snap = registry_with([STREAM_TYPE, MASKING_EMPTY, MASKING_MAPPED]).snapshot()
    item = subsystem(snap, "request")
    assert item is not None
    assert item["kinds"] == {"StreamConversion.OPENAI": 1, "empty": 1, "mapped": 1}
    assert item["count"] == 3


def test_a_refused_routing_memory_is_counted_by_its_reason():
    parsed = parse_diagnostics_line(MEMORY_SKIP)
    assert parsed["subsystem"] == "memory"
    assert parsed["what"] == "incomparable history"
    other = MEMORY_SKIP.replace("incomparable history", "history was rebuilt")
    snap = registry_with([MEMORY_SKIP, other]).snapshot()
    item = subsystem(snap, "memory")
    assert item["kinds"] == {"incomparable history": 1, "history was rebuilt": 1}
    # Routine, not an incident: the level is INFO and the reason is a verdict.
    assert item["warn"] == 0 and item["error"] == 0
    assert not [entry for entry in snap["incidents"] if entry["subsystem"] == "memory"]


# ------------------------------------------------------- the surface of the build
ENDPOINT_V1_MODELS = (
    "2026-12-06 04:53:33,167 INFO llm_router_api.register.register: "
    "Registered endpoint GET /v1/models (OpenAIModelsV1Handler) [request_id=-]"
)
ENDPOINT_V1_MODELS_AGAIN = (
    "2026-12-06 04:56:49,489 INFO llm_router_api.register.register: "
    "Registered endpoint GET /v1/models (OpenAIModelsV1Handler) [request_id=-]"
)
ENDPOINT_POST = (
    "2026-12-06 04:53:33,171 INFO llm_router_api.register.register: "
    "Registered endpoint POST /v1/responses (OpenAIResponsesV1Handler) [request_id=-]"
)
HANDLER = (
    "2026-12-06 04:56:49,478 DEBUG llm_router_api.register.auto_loader: "
    "Instantiating OpenAIModelsV1Handler [request_id=-]"
)
HANDLER_ORPHAN = (
    "2026-12-06 04:56:49,479 DEBUG llm_router_api.register.auto_loader: "
    "Instantiating Health [request_id=-]"
)


def test_the_endpoints_the_build_serves():
    parsed = parse_diagnostics_line(ENDPOINT_V1_MODELS)
    assert parsed["kind"] == "endpoint"
    assert parsed["subsystem"] == "registry"
    assert (parsed["method"], parsed["path"]) == ("GET", "/v1/models")
    assert parsed["handler"] == "OpenAIModelsV1Handler"
    assert parse_diagnostics_line(HANDLER)["kind"] == "handler"
    assert parse_diagnostics_line(HANDLER)["handler"] == "OpenAIModelsV1Handler"


def test_a_restarted_router_registers_the_same_endpoints_again():
    """34 endpoints, 68 registrations: the doubling is the restart, not a bug."""
    snap = registry_with([
        ENDPOINT_V1_MODELS, ENDPOINT_POST, ENDPOINT_V1_MODELS_AGAIN, HANDLER,
    ]).snapshot()
    registry = snap["registry"]
    assert registry["totals"] == {
        "endpoints": 2, "get": 1, "post": 1,
        "registrations": 3, "handlers": 1, "instantiations": 1,
    }
    # GET first, then by path -- and the one registered twice says so.
    assert [item["path"] for item in registry["endpoints"]] == ["/v1/models", "/v1/responses"]
    models = registry["endpoints"][0]
    assert models["registrations"] == 2
    assert models["first_ts"] == "2026-12-06 04:53:33,167"
    assert models["last_ts"] == "2026-12-06 04:56:49,489"
    assert models["instantiated"] == 1
    assert registry["endpoints"][1]["instantiated"] == 0
    assert registry["unregistered"] == []
    item = subsystem(snap, "registry")
    assert item["kinds"] == {"endpoint": 3, "handler": 1}


def test_a_handler_no_endpoint_claims_is_named():
    snap = registry_with([ENDPOINT_V1_MODELS, HANDLER, HANDLER_ORPHAN]).snapshot()
    assert snap["registry"]["unregistered"] == ["Health"]
