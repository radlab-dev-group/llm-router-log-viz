import threading
import time
from pathlib import Path

from fastapi.testclient import TestClient

from llm_router_log_viz.server import AppContext, create_app, format_sse
from llm_router_log_viz.state import MAX_EVENTS

ROUTING = (
    "2026-11-26 09:41:10,244 INFO [llm_router_plugins.routing.codex] Codex routing: "
    "mode=plan source=explicit model=qwen/Qwen3.8-Flash-Next similarity=1.000 class=main "
    "reason=explicit_agent_mode evidence=explicit memory=disabled semantic=-"
)
POST = "2026-11-26 09:41:10,221 INFO [llm_router.api] POST /v1/responses model=auto_codex stream=false"
PROVIDER = (
    "2026-11-26 09:41:10,301 INFO [llm_router.lb] Selected provider=lab3-flash-next "
    "model=qwen/Qwen3.8-Flash-Next"
)
RESPONSE = "2026-11-26 09:41:12,887 INFO [llm_router.api] Response 200 /v1/responses duration_ms=2666"


def _client(tmp_path: Path, log_text: str = "") -> TestClient:
    log = tmp_path / "router.log"
    log.write_text(log_text, encoding="utf-8")
    app = create_app(str(log), follow=True, read_from_start=True, poll_interval=0.05)
    return TestClient(app)


def _wait_for(tmp_path=None, client=None, timeout: float = 3.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        state = client.get("/api/state").json()
        if state["total_events"] > 0:
            return state
        time.sleep(0.05)
    raise AssertionError("state did not populate in time")


def test_state_endpoint(tmp_path):
    text = "\n".join([POST, ROUTING, PROVIDER, RESPONSE]) + "\n"
    with _client(tmp_path, text) as client:
        assert client.get("/api/health").json() == {"status": "ok"}
        state = _wait_for(client=client)
        assert len(state["requests"]) == 1
        assert state["requests"][0]["duration_ms"] == 2666.0
        assert state["requests"][0]["status"] == 200
        assert state["cursor"]["events"] == 1
        assert state["cursor"]["requests"] == 1


def test_index_and_static_are_served(tmp_path):
    with _client(tmp_path, "") as client:
        response = client.get("/")
        assert response.status_code == 200
        assert "LLM Router Log Viz" in response.text


def test_ui_assets_are_revalidated(tmp_path):
    """A cached app.js/style.css under a fresh index.html breaks the tab bar."""
    with _client(tmp_path, "") as client:
        index = client.get("/")
        assert index.headers["cache-control"] == "no-cache"
        for asset in ("/style.css", "/app.js", "/style.css?v=ui-tabs"):
            assert client.get(asset).headers["cache-control"] == "no-cache", asset
        # The links carry a cache-buster so already-cached copies are bypassed.
        assert 'href="/style.css?v=' in index.text
        assert 'src="/app.js?v=' in index.text


def test_format_sse_envelope():
    payload = format_sse("delta", {"a": 1})
    assert payload.startswith("event: delta\n")
    assert '"a": 1' in payload
    assert payload.endswith("\n\n")


def _context(tmp_path: Path) -> AppContext:
    log = tmp_path / "router.log"
    log.write_text("", encoding="utf-8")
    ctx = AppContext(str(log), follow=True, read_from_start=True, poll_interval=0.05)
    ctx.start()
    return ctx


def test_wait_for_update_returns_delta_with_new_records(tmp_path):
    ctx = _context(tmp_path)
    try:
        cursor = ctx.cursor()
        assert cursor["version"] == 0

        for line in (POST, ROUTING, PROVIDER, RESPONSE):
            ctx.handle_line(line, line_no=1)

        delta = ctx.wait_for_update(cursor, timeout=2.0)
        assert delta is not None
        assert delta["kind"] == "delta"
        assert [ev["mode"] for ev in delta["events"]] == ["plan"]
        assert [r["mode"] for r in delta["requests"]] == ["plan"]
        assert delta["requests"][0]["duration_ms"] == 2666.0
        assert delta["cursor"]["events"] == 1

        # A cursor already at HEAD times out instead of replaying old data.
        assert ctx.wait_for_update(delta["cursor"], timeout=0.2) is None
    finally:
        ctx.stop()


def test_delta_only_carries_new_raw_lines(tmp_path):
    ctx = _context(tmp_path)
    try:
        ctx.handle_line(POST, line_no=1)
        cursor = ctx.cursor()
        ctx.handle_line(ROUTING, line_no=2)
        delta = ctx.wait_for_update(cursor, timeout=2.0)
        assert delta["raw_lines"] == [ROUTING]
        assert len(delta["nodes"]) >= 8
    finally:
        ctx.stop()


# ------------------------------------------------- a request outlives its delta
def test_the_deltas_rebuild_a_finished_request(tmp_path):
    """A request is opened by its POST and finished by its reply.

    The delta that announces it carries none of what happened in between, so
    the decision, the provider and the reply each have to say so again: what a
    client holds is the row, not a pointer to it.
    """
    ctx = _context(tmp_path)
    try:
        records = {}
        events = {}
        cursor = ctx.cursor()
        for number, line in enumerate((POST, ROUTING, PROVIDER, RESPONSE), 1):
            ctx.handle_line(line, line_no=number)
            delta = ctx._delta_locked(cursor)
            cursor = delta["cursor"]
            for row in delta["requests"]:
                records[row["seq"]] = row
            for ev in delta["events"]:
                events[ev["seq"]] = ev
        snapshot = ctx.state.snapshot()
        assert records == {row["seq"]: row for row in snapshot["requests"]}
        assert events == {ev["seq"]: ev for ev in snapshot["events"]}
        assert records[1]["mode"] == "plan"
        assert records[1]["status"] == 200 and records[1]["duration_ms"] == 2666.0
        assert events[1]["status"] == 200 and events[1]["duration_ms"] == 2666.0
    finally:
        ctx.stop()


def test_nothing_is_repeated_while_nothing_changes(tmp_path):
    """The decision line repeats its own row; the provider line repeats only the record."""
    ctx = _context(tmp_path)
    try:
        cursor = ctx.cursor()
        ctx.handle_line(POST, line_no=1)
        cursor = ctx._delta_locked(cursor)["cursor"]

        ctx.handle_line(ROUTING, line_no=2)
        delta = ctx._delta_locked(cursor)
        cursor = delta["cursor"]
        assert [row["seq"] for row in delta["requests"]] == [1]
        assert [ev["seq"] for ev in delta["events"]] == [1]

        ctx.handle_line(PROVIDER, line_no=3)
        delta = ctx._delta_locked(cursor)
        cursor = delta["cursor"]
        # The provider landed on the record; the decision was not answered yet,
        # so repeating the decision would be saying the same thing twice.
        assert delta["events"] == []
        assert [row["provider"] for row in delta["requests"]] == ["lab3-flash-next"]

        ctx.handle_line(RESPONSE, line_no=4)
        delta = ctx._delta_locked(cursor)
        assert [ev["status"] for ev in delta["events"]] == [200]
        assert [row["status"] for row in delta["requests"]] == [200]
    finally:
        ctx.stop()


def test_watcher_stops_itself_when_not_following(tmp_path):
    log = tmp_path / "router.log"
    log.write_text(f"{POST}\n{ROUTING}\n{PROVIDER}\n{RESPONSE}\n", encoding="utf-8")
    ctx = AppContext(str(log), follow=False, read_from_start=True, poll_interval=0.05)
    ctx.start()
    assert ctx.watcher.initial_read_done.wait(timeout=3.0)
    # The follow=False watcher terminates on its own; no guessed sleep needed.
    ctx.watcher._thread.join(timeout=2.0)
    assert not ctx.watcher._thread.is_alive()
    assert ctx.state.total_events == 1
    ctx.stop()


# ---------------------------------------------------------------------- replay
ROUTING_IMPL = (
    "2026-11-26 09:41:15,102 INFO [llm_router_plugins.routing.codex] Codex routing: "
    "mode=implement source=phase model=qwen/Qwen3.8-Flash-Next similarity=0.97 class=main "
    "reason=phase_transition evidence=plan_done memory=miss semantic=-"
)
BACKEND = (
    "2026-11-26 09:41:15,120 INFO [llm_router_api.endpoints] Request model "
    "qwen/Qwen3.8-Flash-Next with config id: qwen3.8:27b-UD-66:7000 [llama.cpp: http://192.168.100.66:7000]"
)
UPSTREAM = (
    "2026-11-26 09:41:17,660 DEBUG urllib3.connectionpool: "
    "http://192.168.100.66:7000 \"POST /v1/responses HTTP/1.1\" 200 None"
)


def _replay_log() -> str:
    return "\n".join(
        [POST, ROUTING, PROVIDER, BACKEND, UPSTREAM, ROUTING_IMPL, UPSTREAM]
    ) + "\n"


def _wait_events(client, count: int, timeout: float = 3.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        body = client.get("/api/events").json()
        if body["total"] >= count:
            return body
        time.sleep(0.05)
    raise AssertionError("events did not populate in time")


def test_events_endpoint_returns_enriched_history(tmp_path):
    log = tmp_path / "router.log"
    log.write_text(_replay_log(), encoding="utf-8")
    app = create_app(str(log), follow=False, read_from_start=True, poll_interval=0.05)
    with TestClient(app) as client:
        body = _wait_events(client, 2)

        assert body["total"] == 2
        assert body["retained"] == 2
        assert body["first_seq"] == 1
        assert body["max_events"] == MAX_EVENTS
        assert [ev["seq"] for ev in body["events"]] == [1, 2]
        assert [ev["mode"] for ev in body["events"]] == ["plan", "implement"]
        first = body["events"][0]
        assert first["host"] == "http://192.168.100.66:7000"
        assert first["status"] == 200
        assert "session" in first and "ts_epoch" in first

        # Paging: the replay client walks forward by seq without refetching.
        assert [ev["seq"] for ev in client.get("/api/events", params={"limit": 1}).json()["events"]] == [1]
        assert [ev["seq"] for ev in client.get("/api/events", params={"after": 1}).json()["events"]] == [2]
        assert client.get("/api/events", params={"after": 99}).json()["events"] == []

# ---------------------------------------------------------------- host view
HOST_PROBE = (
    "2026-11-25 22:30:04,985 DEBUG llm_router_api.core.lb.provider_strategy_facade: "
    "[provider-monitor.status] qwen3.8:27b-UD-Q8_K_XL-66:7000 "
    "[http://192.168.100.66:7000/] model=qwen/Qwen3.8-27B status=true reason=ok"
)
HOST_DOWN = (
    "2026-11-25 22:31:05,269 DEBUG llm_router_api.core.lb.provider_strategy_facade: "
    "[provider-monitor.status] qwen3.8:27b-UD-Q8_K_XL-66:7000 "
    "[http://192.168.100.66:7000/] model=qwen/Qwen3.8-27B "
    "status=false reason=unreachable (ConnectionError)"
)


def _wait_hosts(client, timeout: float = 3.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        body = client.get("/api/state").json()
        if body.get("hosts") and body["hosts"].get("totals", {}).get("hosts"):
            return body
        time.sleep(0.05)
    raise AssertionError("host view did not populate in time")


def test_state_endpoint_includes_compact_host_view(tmp_path):
    log = tmp_path / "router.log"
    log.write_text("\n".join([HOST_PROBE, HOST_DOWN]) + "\n", encoding="utf-8")
    app = create_app(str(log), follow=False, read_from_start=True, poll_interval=0.05)
    with TestClient(app) as client:
        state = _wait_hosts(client)
        hosts = state["hosts"]
        assert hosts["totals"]["hosts"] == 1
        assert hosts["totals"]["probes"] == 2
        assert hosts["totals"]["down"] == 1
        host = hosts["hosts"][0]
        assert host["status"] == "down"
        assert host["effective_status"] == "down"
        assert host["history"] == "of"
        assert "probes" not in host, "SSE/snapshot payload stays compact"
        assert hosts["models"][0]["model"] == "qwen/Qwen3.8-27B"
        assert hosts["models"][0]["down"] == 1


def test_hosts_endpoint_returns_full_probe_detail(tmp_path):
    log = tmp_path / "router.log"
    log.write_text("\n".join([HOST_PROBE, HOST_DOWN]) + "\n", encoding="utf-8")
    app = create_app(str(log), follow=False, read_from_start=True, poll_interval=0.05)
    with TestClient(app) as client:
        _wait_hosts(client)
        body = client.get("/api/hosts").json()
        assert body["totals"]["hosts"] == 1
        host = body["hosts"][0]
        assert len(host["probes"]) == 2
        assert host["probes"][0]["outcome"] == "ok"
        assert host["probes"][1]["outcome"] == "failed"
        assert host["incident_count"] == 1
        assert host["open_incident"]["status"] == "open"
        assert host["incidents"][0]["reason"] == "unreachable (ConnectionError)"

KNOWLEDGE_WIRED = (
    "2026-12-01 10:00:00,100 INFO llm_router_plugins.utils.knowledge.agentic_knowledge.plugin: "
    "agentic knowledge wired: adapters=[codex], engine=configured, redis=configured, read=True, "
    "write=True, phase_rules=on, stream=kb:events"
)
KNOWLEDGE_MINED = (
    "2026-12-01 10:00:05,200 DEBUG ...plugin: agentic knowledge mined: "
    "events=2 kinds=recipe,deadend loop=1"
)
KNOWLEDGE_SEARCH = (
    "2026-12-01 10:00:05,450 INFO ...sse: knowledge search answered (kb_repo-api): "
    "3 hits in 148 ms, scale=cosine"
)
KNOWLEDGE_WORKER_IDLE = (
    "2026-12-01 10:00:09,100 INFO worker: knowledge worker idle (indexed=12 dropped=1 pending=0 "
    "oldest_age_s=0 stream=kb:events group=kb)"
)
KNOWLEDGE_ENTRY = (
    "2026-12-01 10:00:10,200 DEBUG worker: knowledge entry 1701-0: kind=recipe scope=repo/api "
    "thread=t-1 fingerprint=abc123"
)
DIAG_FALLBACK = (
    "2026-12-01 10:00:20,100 WARNING llm_router_api.core.model_handler: No available provider "
    "for model 'gpt-x' (all providers busy) - falling back to model 'gpt-y'"
)
DIAG_SERVICES_DOWN = (
    "2026-12-01 10:00:27,100 WARNING llm_router_api.core.monitor.services_monitor: "
    "[services-monitor.status] host http://10.0.0.9:8080 is unreachable"
)


def _wait_both(client, timeout: float = 3.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        state = client.get("/api/state").json()
        knowledge_lines = (state.get("knowledge") or {}).get("totals", {}).get("lines", 0)
        diagnostics_lines = (state.get("diagnostics") or {}).get("totals", {}).get("lines", 0)
        if knowledge_lines and diagnostics_lines:
            return state
        time.sleep(0.05)
    raise AssertionError("knowledge/diagnostics did not populate in time")


def test_state_snapshot_carries_compact_knowledge_and_diagnostics(tmp_path):
    text = "\n".join(
        [KNOWLEDGE_WIRED, KNOWLEDGE_MINED, KNOWLEDGE_SEARCH, KNOWLEDGE_WORKER_IDLE,
         KNOWLEDGE_ENTRY, DIAG_FALLBACK, DIAG_SERVICES_DOWN]
    ) + "\n"
    with _client(tmp_path, text) as client:
        state = _wait_both(client)
        knowledge = state["knowledge"]
        assert knowledge["plugin"]["mined_events"] == 2
        assert knowledge["searches"]["answered"] == 1
        assert knowledge["worker"]["state"] == "running"
        assert knowledge["worker"]["indexed"] == 12
        assert knowledge["scopes"][0]["scope"] == "repo/api"
        # Compact: the recent feed is capped, the full feeds stay server-side.
        assert len(knowledge["recent"]) <= 25
        assert "entries" not in knowledge
        assert "failures" not in knowledge
        diagnostics = state["diagnostics"]
        assert diagnostics["subsystems"][0]["key"] in ("fallback", "services")
        assert diagnostics["services"]["hosts"][0]["status"] == "down"
        assert len(diagnostics["incidents"]) <= 30


def test_knowledge_endpoint_returns_full_detail(tmp_path):
    text = "\n".join([KNOWLEDGE_WIRED, KNOWLEDGE_MINED, KNOWLEDGE_SEARCH,
                      KNOWLEDGE_WORKER_IDLE, KNOWLEDGE_ENTRY]) + "\n"
    log = tmp_path / "router.log"
    log.write_text(text, encoding="utf-8")
    app = create_app(str(log), follow=False, read_from_start=True, poll_interval=0.05)
    with TestClient(app) as client:
        deadline = time.time() + 3.0
        while time.time() < deadline:
            if (client.get("/api/knowledge").json().get("totals") or {}).get("lines"):
                break
            time.sleep(0.05)
        body = client.get("/api/knowledge").json()
    assert body["totals"]["lines"] == 5
    assert body["wiring"]["summary"].startswith("adapters=")
    assert body["entries"][0]["kind"] == "recipe"
    assert body["search_feed"][0]["collection"] == "kb_repo-api"
    assert body["log_path"].endswith("router.log")


def test_diagnostics_endpoint_returns_full_detail(tmp_path):
    text = "\n".join([DIAG_FALLBACK, DIAG_SERVICES_DOWN]) + "\n"
    log = tmp_path / "router.log"
    log.write_text(text, encoding="utf-8")
    app = create_app(str(log), follow=False, read_from_start=True, poll_interval=0.05)
    with TestClient(app) as client:
        deadline = time.time() + 3.0
        while time.time() < deadline:
            if (client.get("/api/diagnostics").json().get("totals") or {}).get("lines"):
                break
            time.sleep(0.05)
        body = client.get("/api/diagnostics").json()
    assert body["totals"]["lines"] == 2
    assert body["totals"]["warn"] == 2
    assert [item["kind"] for item in body["incidents"]] == ["services_status", "fallback"]


# ------------------------------------------------ the router's half of a session
CX_ID = "d8c0d73d8c634ad385455d56389357d9"


def _cx(line):
    return f"{line} [request_id={CX_ID}]"


CX_LOG = "\n".join([
    _cx("2026-12-06 04:56:53,647 DEBUG llm_router_api.endpoints.endpoint_i: "
        "[POST] v1/responses => ['openai', 'lmstudio']"),
    _cx("2026-12-06 04:56:53,647 INFO llm_router_api.endpoints.endpoint_i: {"),
    '  "model": "auto_codex",',
    '  "stream": true,',
    '  "input": []',
    "}",
    _cx("2026-12-06 04:56:53,648 INFO llm_router_api.endpoints.endpoint_i: "
        "Codex routing: mode=implement source=phase model=qwen/Qwen4-35B-A3B-Uncensored "
        "similarity=1.000 class=main reason=- evidence=- memory=- semantic=-"),
    _cx("2026-12-06 04:56:53,700 DEBUG llm_router_api.endpoints.endpoint_i: "
        "Request model qwen/Qwen4-35B-A3B-Uncensored with config id: "
        "qwen3.4:35b-a3b-atomicchat-uncensored-66:7000 [llama.cpp: http://192.168.100.66:7000]"),
    '2026-12-06 04:56:54,207 DEBUG urllib3.connectionpool: '
    'http://192.168.100.66:7000 "POST /v1/responses HTTP/1.1" 200 None',
]) + "\n"


def test_a_session_step_carries_the_request_the_router_answered(tmp_path):
    """The tab reads payloads; this is the other half, joined by the router's id."""
    with _client(tmp_path, CX_LOG) as client:
        _wait_for(client=client)
        sessions = client.get("/api/conversations").json()["sessions"]
        assert sessions
        detail = client.get(f"/api/conversation/{sessions[0]['id']}").json()
        step = detail["steps"][0]
        assert step["request_id"] == CX_ID
        router = step["router"]
        assert router["endpoint"] == "POST v1/responses"
        assert router["host"] == "http://192.168.100.66:7000"
        assert router["engine"] == "llama.cpp"
        assert router["status"] == 200
        assert router["duration_ms"] is not None
        assert router["candidates"] == ["openai", "lmstudio"]


def test_the_line_accounting_travels_with_both_views(tmp_path):
    """The panel reads it from the state stream, and `/api/diagnostics` carries
    the same numbers for the tab that refreshes its own detail."""
    text = "\n".join([
        POST,
        ROUTING,
        PROVIDER,
        RESPONSE,
        "2026-11-26 09:41:12,900 DEBUG asyncio: Using selector: EpollSelector",
    ]) + "\n"
    with _client(tmp_path, text) as client:
        state = _wait_for(client=client)
        view = state["lines"]
        assert view["total"] == 5
        assert view["open"] + view["body"] + view["close"] + view["log"] == view["total"]
        assert view["unclaimed"] == 1
        assert "asyncio" in view["unclaimed_samples"][0]
        assert client.get("/api/diagnostics").json()["lines"] == view


def test_a_log_that_ends_inside_a_traceback_still_has_it_read(tmp_path):
    """A block ends on the record *below* it, so a log that ends with a traceback
    would never have had it read -- the watcher now says the file is finished."""
    log = tmp_path / "router.log"
    log.write_text("\n".join([
        "2026-12-06 04:49:49,712 ERROR __main__: Failed to start the server",
        "Traceback (most recent call last):",
        '  File "/x/y.py", line 1, in main',
        "    run()",
        "socket.gaierror: [Errno -2] Name or service not known",
    ]) + "\n", encoding="utf-8")
    app = create_app(str(log), follow=False, read_from_start=True, poll_interval=0.05)
    with TestClient(app) as client:
        deadline = time.time() + 3.0
        while time.time() < deadline:
            totals = client.get("/api/diagnostics").json()["tracebacks"]["totals"]
            if totals["tracebacks"]:
                break
            time.sleep(0.05)
        assert totals["tracebacks"] == 1
        assert totals["lines"] == 4
        assert totals["unclaimed"] == 0
