# llm-router-log-viz

A small, local dashboard that visualises **Codex routing decisions live** from
`llm-router` logs.

It tails a router log file and shows four views, switchable from the tab bar
(`live_monitor` first — `1`–`4` on the keyboard or click; the choice is
remembered):

- **live_monitor** — backend host availability from the provider monitor:
  per-model availability (`MONITORED MODELS`), per-host health cards with
  probe history, incidents and a detail panel (`HOSTS / PROBES`). Hosts are
  identified by their config id / URL, enriched with the engine name from
  `Request model ...` lines, and grouped by model.
- **agentic_codex** — the original view:

  - RAW ROUTER LOG – the full log stream, terminal style
  - CODEX ROUTING (EXTRACTED) – only the `Codex routing: ...` decisions, each enriched
    with the backend host, HTTP status and response time of the request it decided, plus the
    semantic classifier's margin/target from the `CodexRouting: ...` line
  - PHASE TRANSITION DIAGRAM – graph of transitions between consecutive routing decisions
  - TIMELINE / COUNTERS – most recent decisions (mode, source, model, backend host, duration)
    and aggregate counters
  - SESSIONS – a session strip; an idle period longer than `--session-gap` opens a new session
  - REPLAY BAR – bottom bar for step-by-step playback of the decision history (see below)
- **agentic_knowledge** — the `agentic knowledge` layer of
  `llm-router-plugins`: plugin wiring, mining/publish counters, engine search
  stats and the indexing worker.
- **diagnostics** — everything else the log says about trouble: model
  fallbacks, provider retries, LLM services monitor, load-balancer worker
  slots, auth failures, keep-alive probe errors and server startup.

Per-tab details: [Tabs](#tabs).

## Host availability view (live_monitor)

The live_monitor tab reads the router's provider monitor and keep-alive lines:

```text
[provider-monitor.status] <config_id> [<probe_url>] model=<model> status=true reason=ok
[provider-monitor.status] <config_id> [<probe_url>] model=<model> status=false reason=unreachable (ConnectionError)
[provider-monitor.status] <config_id> [<probe_url>] model=<model> status=unchanged reason=unreachable (ConnectionError) (transient, 1/2)
[provider-monitor] provider unavailable model=<model> id=<config_id> probe_url=<url> reason=unreachable (ConnectionError)
[provider-monitor] keys to check: ['monitor:providers:qwen/Qwen3.8-27B', ...]
[keep-alive] _is_host_free current_model='<m>' requested_model='<m>' host=<http://host:port>
```

For each host the monitor reports: `up` / `down` / `unknown`, ok/failed/unchanged probe
counts, the rolling availability percentage, the probe cadence, the current streak, a
sparkline of the last probes, the open incident and the recent incident history. A host
that stops being probed is reported as *stale* (measured on the log clock, so finished
log files replay faithfully). Transient failures (`status=unchanged` — the probe failed
but the router kept the previous verdict) are counted separately and never flip a host.

Hosts can also appear from `Request model ... [engine: http://host:port]` lines (e.g. a
backend that serves traffic before any monitor line): they are marked *traffic* and show
as `unknown` until the monitor reports. Everything is grouped by model; groups with a
down host sort first.

Two HTTP endpoints carry this data:

| Endpoint | Description |
| --- | --- |
| `GET /api/hosts` | Full host detail: per-probe history, incident list, engine, keep-alive hints |
| `GET /api/state` | Also carries a compact host view (history as a sparkline string) for the live stream |

The dashboard reads routing **decisions from logs**. It does not expose anything about the
model's internal state.

## Tabs

The tab bar switches between four views (`1`–`4` on the keyboard or click; the
choice is kept in the URL hash and `localStorage`, `#/live_monitor` is the
default):

### agentic_knowledge

The `agentic knowledge` layer of `llm-router-plugins`
(`utils/knowledge/agentic_knowledge`) — mining episodes from agent traffic,
publishing them to a Redis stream and indexing them through a separate worker.
The tab reads its log lines into three independent views:

- **PLUGIN WIRING** — the `agentic knowledge wired: adapters=[...],
  engine=..., write=..., phase_rules=...` line (one per process): whether the
  layer loaded at all and is allowed to write.
- **REQUEST PATH / MINING** — `agentic knowledge request/mined`, `write
  skipped`, `publish incomplete`, `read budget` lines: request count, mined
  events by document kind (`recipe`, `deadend`, `playbook`, `task_solution`,
  `tool_recipe`, `session_archive`, `doc`), publish published/deduplicated/
  failed, parse and read-budget failures.
- **KNOWLEDGE SEARCH** — the SSE read path: `knowledge search
  asked/answered/from memo/failed`; per-collection asked/answered/memo/empty/
  failed counts, hits and average latency.
- **WORKER / INDEXING** — the separate `llm-router-agentic-kb-worker` process:
  `knowledge worker started/stopped/idle` (the idle heartbeat carries the
  pending backlog), `knowledge batch`, per-entry indexing (`knowledge entry
  ...`), index retries/drops, maintenance (superseded/retention/docs retired/
  cache cleared). Worker state also shows in the header chip.
- **SCOPES / COLLECTIONS** — per-repository (scope) request and mined-kind
  counters and per-engine-collection search stats.
- **KNOWLEDGE FEED** — the recent parsed lines (a "only errors" filter keeps
  the failure lines). The full feed is fetched from `GET /api/knowledge` while
  the tab is visible; the SSE snapshot carries compact counters.

### diagnostics

"Everything else the log says about trouble", grouped per subsystem:

- **Fallbacki modeli** — `No available provider for model 'x' ... falling back
  to model 'y'`, `No provider available for model ... (fallback chain: ...)`,
  smaller-context fallback warnings.
- **Provider / retries** — `Provider x responded with 503. Retrying 1/3`,
  urllib3 `Retrying (Retry(...)) after connection broken by ...`, `Provider
  request failed: HTTP 500 — ...`.
- **LLM services monitor** — `[services-monitor.status] host ... is
  available/unreachable` (guardrail/masker health checks) with per-host
  availability.
- **Load balancing / worker slots** — the active strategy (`[Load balancing]
  Strategy ...`) plus `first_available_optim_nworkers` warnings: stale slots,
  failed renewals/acquisitions/releases.
- **Auth** — `Authentication failed: invalid key`, `Authorization failed`,
  `api_key in query string rejected`, `Auth OK` counts.
- **Keep-alive** — probe errors: `request failed`, `provider not found`,
  `unsupported api_type` (the same lines the live monitor consumes, surfaced
  here as incidents).
- **Pluginy** — `<Guardrail> failed to process payload: ...`.
- **Start serwera** — `Gunicorn configuration: ...`, `Starting Waitress
  server ...`, `[AUTH] Authentication is ENABLED`.

The incident feed (newest first, "errors only" filter) is fetched from
`GET /api/diagnostics` while the tab is visible.

## Requirements

- Python 3.10+
- `fastapi`, `uvicorn` (installed by `pip install -e .`)

## Quick start

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
llm-router-log-viz --log ./sample_logs/llm-router.log --host 127.0.0.1 --port 8787
```

Open <http://127.0.0.1:8787>.

## Usage

Point it at a real router log:

```bash
llm-router-log-viz --log /path/to/router.log --host 127.0.0.1 --port 8787
```

The dashboard only **reads** the log file; it never writes to it.

| Option | Default | Description |
| --- | --- | --- |
| `--log PATH` | required | Log file to tail (e.g. `./sample_logs/llm-router.log`) |
| `--host HOST` | `127.0.0.1` | Bind address |
| `--port PORT` | `8787` | Bind port |
| `--session-gap SEC` | `120` | Idle time that starts a new session |
| `--probe-stale-after SEC` | `120` | Seconds without a probe after which a host stops being reported as up/down |
| `--max-events N` | `5000` | Routing decisions kept in memory for replay |
| `--poll-interval SEC` | `0.5` | How often the log file is polled |
| `--no-follow` | off | Read existing content, then stop |
| `--read-from-end` | off | Ignore existing content, follow new lines only |

## Step-by-step replay

The bottom **replay bar** plays back the agent's routing decisions one step at
a time. While replaying, every panel (phase transition diagram, counters,
timeline, sessions) is recomputed from the decisions seen *so far*, and the
current decision is highlighted in the CODEX ROUTING panel — so you can watch
the phase diagram grow step by step.

- Start replay with the **REPLAY OFF** pill in the top bar, with `R`, or with
  `▶` in the bar: it fetches the retained history (`GET /api/events`), jumps to
  the first decision and plays it back at a fixed 1 s/step (speed selector
  `0.5×`–`4×`).
- `⏮ ◀ ▶/⏸ ⏭` and the scrubber move through the history; `● LIVE`, `Esc` or
  `R` exits replay and resynchronises the live view from `GET /api/state`.
- Keyboard (outside form controls): `←`/`→` step, `Space` play/pause,
  `Home`/`End` first/last step, `R` toggle replay, `Esc` back to live.
- While replaying, the live stream keeps accumulating in the background: the
  `● LIVE +N` badge counts new decisions, and the RAW log panel is frozen
  (`FROZEN`) with its incoming lines buffered and repainted on exit.
- Header counters describe the **replay position** (not the live total) while
  replaying; the `● LIVE +N` badge is what tells you how far live has moved.

The server retains the last `--max-events` decisions for replay; when the log
holds more, the readout shows `zachowane ostatnie N z M` (retained window).
When playback reaches the end of the retained window it pauses with a
`KONIEC HISTORII (N)` readout; with an empty log the bar shows `brak decyzji do
odtworzenia` and stays idle.

## Full phase-transition graph (demo fixture)

To see the transition diagram completely filled, generate a log that walks
every one of the 8 known modes so all 64 ordered transitions (including
self-loops) appear, in a single session:

```bash
python3 scripts/make_full_graph_log.py            # writes sample_logs/full-graph.log
llm-router-log-viz --log ./sample_logs/full-graph.log
```

The generator emits a de Bruijn sequence over the 8 modes, so each mode node is
non-empty and every `from -> to` edge is present. Flags: `-o PATH`, `--gap S`
(seconds between decisions), `--sessions N` (split the walk into N sessions).
`tests/test_full_graph_log.py` pins the coverage (all nodes > 0, all 64 edges).

## Supported log format


The parser follows the format emitted by `llm-router-plugins`
(`agentic_routing/codex/plugin.py`) and `llm-router`:

```text
Codex routing: mode=plan source=explicit model=qwen/Qwen3.8-Flash-Next similarity=1.000 class=main reason=explicit_agent_mode evidence=explicit memory=disabled semantic=-
```

Parsing is tolerant: shorter variants work as long as the key fields
(`mode`, `source`, `model`, ...) are present, and unknown fields are ignored.
Values may contain spaces (e.g. `reason=python3 -m pytest`); the next `key=`
token delimits the end of a value.

The semantic classifier's raw output is read too, so each decision carries the
margin between the two closest modes:

```text
CodexRouting: semantic target=review similarity=0.5605 runner_up=debug runner_similarity=0.5286 margin=0.0320
```

and the rejected form:

```text
CodexRouting: semantic match 'review' similarity=0.3627 is below threshold 0.4400
```

## Request correlation and sessions

Besides `Codex routing:` lines, the parser reads the actual `llm-router` request
lines and merges them into a single request record
(`[POST]` → decision → `Request model ...` backend → upstream reply):

- `[POST] v1/responses => ['openai', 'lmstudio', ...]` – client request (opens a record)
- `Request model qwen/... with config id: ... [llama.cpp: http://host:port]` – the backend the load
  balancer picked (engine + host, and the true dispatch instant for latency)
- `http://host:port "POST /v1/... HTTP/1.1" 200 None` – the upstream reply logged by urllib3
  (closes the record; status and duration are derived). Health probes (`GET /`, `GET /health`)
  are ignored.
- `Provider request failed: HTTP 400 — ... provider: {"error": {...}}` – the provider error
  (status, `type`, and `n_prompt_tokens`/`n_ctx` for context-overflow failures)

Concurrent requests are supported: when two requests overlap, the upstream reply is
matched to the record whose backend host it came from. The legacy
`POST /v1/... model=...`, `Selected provider=...` and `Response <status> duration_ms=...`
lines are still recognised, so old-style logs and hand-appended demo lines keep working;
a decision that arrives without an open `POST` starts its own record, so partial logs
and fragments still correlate.

Records are exposed under the `requests` key of `/api/state`, and each extracted
routing line shows its response time inline as `dur=`, the backend as `host=`, and the
HTTP status as `http=` (red when >= 400).

Every decision carries a timestamp, and an idle gap longer than `--session-gap`
(default 120 s) opens a new session. Mode transitions are counted **within a session**:
the first decision of a new session never creates an edge from the last decision of the
previous one.

## HTTP API

| Endpoint | Description |
| --- | --- |
| `GET /` | Dashboard |
| `GET /api/health` | Liveness probe |
| `GET /api/state` | Full snapshot: events, raw lines, requests, sessions, graph and counters, compact host view, plus a cursor |
| `GET /api/hosts` | Full host availability view (per-host detail) |
| `GET /api/events?after=<seq>&limit=<n>` | Retained routing decisions, oldest first (enriched with `host`/`status`/`duration_ms`, `seq`, `session`), for replay; `after` pages forward, `limit` caps page size |
| `GET /api/knowledge` | Full agentic-knowledge view: recent feeds, worker entries, maintenance and failures |
| `GET /api/diagnostics` | Full diagnostics view: the whole incident feed and per-host service detail |
| `GET /api/stream` | Server-Sent Events: one `full` event, then `delta` events carrying only new lines and recomputed aggregates |

The frontend uses `EventSource` and appends only new lines; if `EventSource` is
unavailable it falls back to polling `/api/state`.

`/`, `/style.css` and `/app.js` are answered with `Cache-Control: no-cache`
(revalidated by `ETag`, so an unchanged file is a `304`). Without that
directive browsers apply heuristic freshness and can pair a fresh `index.html`
with a cached `app.js`/`style.css` — the tab bar then renders without its
styles and without its click handlers.

## Project layout

```text
llm-router-log-viz/
  pyproject.toml
  README.md
  sample_logs/
    llm-router.log          # example log for local runs (gitignored, drop any router.log here)
    full-graph.log          # generated by scripts/make_full_graph_log.py (gitignored)
  src/llm_router_log_viz/
    __init__.py
    __main__.py             # `python3 -m llm_router_log_viz`
    parser.py               # parse `Codex routing:` lines
    events.py               # correlate POST / decision / provider / Response
    hosts.py                # provider-monitor -> host availability (live_monitor)
    knowledge.py            # agentic-knowledge lines -> plugin/search/worker views
    diagnostics.py          # fallbacks/retries/services/LB/auth -> diagnostics view
    state.py                # sessions, counters, per-session transitions
    watcher.py              # tail / follow the log file
    server.py               # FastAPI app, HTTP API, SSE, static frontend
  web/
    index.html
    style.css
    app.js
  tests/
    test_parser.py
    test_state.py
    test_watcher.py
    test_events.py
    test_hosts.py           # host availability parsing/aggregation
    test_knowledge.py       # agentic-knowledge parsing/aggregation
    test_diagnostics.py     # diagnostics parsing/aggregation
    test_sessions.py
    test_server_api.py
    test_full_graph_log.py  # pins the full transition-graph fixture coverage
  scripts/
    usage_recipes.md        # ready-to-run commands for common cases
    make_full_graph_log.py  # generate a log that fills the entire transition diagram
```

## Tests

```bash
PYTHONPATH=src pytest -q
```

With the development extra installed (`pip install -e .[dev]`), plain `pytest -q` works too.

## License

MIT — see [LICENSE](LICENSE). Part of the `llm-router` / `llm-router-plugins` ecosystem.

