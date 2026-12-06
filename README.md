# llm-router-log-viz

A small, local dashboard that visualises **Codex routing decisions live** from
`llm-router` logs.

It tails a router log file and shows five views, switchable from the tab bar
(`live_monitor` first — `1`–`5` on the keyboard or click; the choice is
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
- **codex_history** — one Codex agent's own work, cut out of the *request bodies*
  the router logs: a rail of agent sessions, and for one session the
  reconstructed history (prompts, reasoning, tool calls with their measured exit
  codes), the routing ribbon above it and the context/activity charts below. See
  [Codex history](#codex-history-codex_history).

Per-tab details: [Tabs](#tabs) and [Codex history](#codex-history-codex_history).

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

The tab bar switches between five views (`1`–`5` on the keyboard or click; the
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

"Everything else the log says about trouble", grouped per subsystem. It opens
with the one panel that is not about trouble:

- **Co z logu odczytano** — what the file is *made of*, and whether anybody read
  it. Four buckets that add up to the size of the file: the log line that opened
  a request body, the lines inside it, the `}` that closed it, and the rest of
  the log. On `resouces/sample_logs_3` that is `114 + 480 892 + 114 + 3 482 =
  484 602` — the file — of which 3 481 log lines are read by one registry or
  another and **1 is read by nobody** (`asyncio: Using selector:
  EpollSelector`, named in the panel rather than only counted). The traceback's
  53 lines are counted among the log lines, not beside them: they are written
  under a record that carries a timestamp of its own.

Then, per subsystem:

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
- **Requesty: strumień i masking** — what the endpoint logs per call:
  `Stream type: StreamConversion.OPENAI` and `Masking mappings: {}` (an empty
  list means the PII layer ran and replaced nothing).
- **Pamięć routingu** — `Codex routing memory not written: <reason>`, counted by
  the reason: the router refused to write what a turn had taught it. Which
  request that was is a matter of ordering, so the pairing is made in
  `parser.py` and shown per session in `codex_history`.
- **Pluginy** — `<Guardrail> failed to process payload: ...`.
- **Start serwera** — `Gunicorn configuration: ...`, `Starting Waitress
  server ...`, `[AUTH] Authentication is ENABLED`.
- **Traceback** — the lines a log writes *under* a record: a block ends on the
  next record, and whether it was a traceback is decided once at the end. Frames
  are split into the router's own tree and the libraries it stands on, and a boot
  row that raised gets the exception next to it.
- **Router surface** — every endpoint the build registered at startup, marked
  with the ones this log's traffic touched.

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
| `--conversations PATH` | – | Agent-history corpus: a router log or a directory of rotated logs whose request bodies are scanned into agent sessions |
| `--payloads-dir PATH` | – | Directory of exported `codex_payload_NNN.json` documents; wins over `--conversations` |

### Tailing a 398 MB log

The watcher reads the file in 1 MB pieces and emits every line as it is
completed, so what the tail costs does not grow with the log. Reading the
remainder with a single `f.read()` — which is what it did — held the whole file
as one string *and* its 2 422 007 lines as a list at the same time: **2 241 MB**
of peak RSS for the tail alone on the 2026-12-06 log, 2 505 MB with the state fed
from it. Chunked, the same pass costs **19 MB** and **300 MB**, and is faster
(36 s against 43 s over the whole file) because nothing is allocated twice.

A line the writer has not finished stays in the watcher's buffer across polls, so
it is neither emitted half nor read twice; a rotation or a truncation drops it.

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

## Codex history (codex_history)

The fifth data source is the **request body** itself. Every request the router
logs under `llm_router_api.endpoints.endpoint_i:` carries the whole conversation
the Codex CLI was about to send — instructions, the user prompt, reasoning
blocks, assistant messages, tool calls and their outputs. So the agent's work
can be replayed from the log alone: no session files, no rollouts, no agent
side-channel.

### What is cut out of the log

A logged request is a **multi-line block**: the header line ends with `{` and the
body is closed by a `}` alone in column 0. `PayloadBlockReader` reassembles those
blocks while the file is tailed; `iter_log_records` walks a whole file and yields
`payload` and `decision` records in stream order, each payload carrying its
**byte offset**, so the drawer can seek the body back out of the file later
instead of keeping every body in memory.

- A block whose middle is interrupted by another logger (a `urllib3` line, a
  health probe) is **dropped and counted**, never guessed at — the same rule
  `llm-router-plugins`' payload extractor applies. The counters are reported
  per file (`dropped`, `truncated`), so a lossy log is visible instead of
  silently short.
- Those same lines are also what keeps the routing parser honest: a body quotes
  whatever the agent had read, so a `Codex routing:` line *inside* one is not a
  decision. See [A request body is not a log line](#a-request-body-is-not-a-log-line).
- Item ids are stable across requests, so a session's history is the *union* of
  the item lists it sent. One measured 278-request session repeats the same 1241
  items ~97 times over; the index stores each item once — 1.2 MB instead of the
  128 MB its requests would add up to — and counts the repeats as `duplicates`.
- `function_call_output` is folded into its `function_call` and parsed for
  `Process exited with code`, `Wall time`, `Original token count` and `Chunk ID`
  — that is where exit codes, per-command durations and token costs come from.
- Commands are categorised (`patch`, `test`, `git`, `explore`, `read`, `run`,
  `other`, first match wins, so `cat <<'PATCH' | apply_patch` is an edit and not
  a shell run), and the harness blocks a user message can carry without a human
  having written them (`<environment_context>`, `<skills_instructions>`, the
  compaction instruction, the handoff summary) are excluded from being a prompt.
- Text is capped per item (6 KB) so a 17 KB instructions blob or a 500 KB pytest
  dump cannot dominate a session; the drawer always shows the whole item.

### Session, request, run, turn

| Level | Definition |
| --- | --- |
| **session** | one `client_metadata.thread_id` (falls back to `session_id`, then `prompt_cache_key`, then `unknown`). Titled by the first prompt a human wrote, with the `cwd` read from its `<environment_context>` block |
| **request** | one logged request body; `seq` is its position inside the session |
| **run** | a stretch of requests whose item list *extends* the previous one. Input restarts after a compaction, so `runs == compactions + 1` |
| **turn** | a change of `root_turn_id`: one human instruction plus everything the agent did about it |

A request's assistant reply is not inside the body it was sent with — it appears
as new items in the *next* request. The timeline therefore renders the items a
request added **above** that request's divider, labelled `↳ reakcja po request
#k-1` (`kontekst startowy` for the first one), which is how the log's ordering
reads like the agent actually worked.

### Corpus sources

| Flag | Reads |
| --- | --- |
| *(none)* | only what the live tail sees in `--log` |
| `--conversations PATH` | a router log file, or a directory of rotated logs (`x.log.5` … `x.log`, walked oldest rotation first) |
| `--payloads-dir PATH` | exported `codex_payload_NNN.json` documents — `llm-router-plugins` `payload_parser` output, which also carries the routing `decision` and `gold_label` per request. Wins over `--conversations` |

The scan runs on its own thread (`conversation-scan`), because a corpus is
hundreds of MB; `/api/conversations` reports its progress (`scanning`) so the tab
paints before the first body is indexed. Rotations are read oldest-first, so the
run chain and the timeline follow the log clock.

```bash
llm-router-log-viz \
  --log  .../agents-conversation/codex/conv-01/update-readme-in-default.log \
  --conversations .../agents-conversation/codex/conv-01 \
  --port 8787
```

Measured on the recorded `conv-01` corpus (5 files, 50 MB): 472 requests → 22
sessions in ~5 s. The whole `codex/` corpus (841 requests, 219 MB) takes ~40 s.

### The tab

- **CODEX HISTORY / SESSION RAIL** — one card per session: title, request
  count, `short_id`, `cwd`, time span, routing modes, command count, failures,
  runs. Sorted newest-first / by requests / by commands; free-text search over
  commands, item texts and session titles.
- **SESJE W CZASIE** — the same corpus on one time axis: one lane per session,
  its bar spanning start → end and coloured by the mode the router picked most
  (title generation and compaction drawn dim, evaluation labels folded in). Hover
  for the session, click to select it; the axis carries five date ticks. The rail
  is a list, this is *when* the agent worked — a corpus of 51 sessions over 35
  days reads as a handful of working days instead of 51 rows.
- **TURN BAR** — one block per turn of the selected session, as wide as the share
  of its requests the turn ate, carrying the prompt it answers plus that turn's
  requests, commands, failures and command wall time. Click jumps to the turn's
  first request; the block under the reader follows the scroll.
- **ROUTING RIBBON** — one badge per request of the selected session, coloured by
  the mode the router picked, with the full decision in its tooltip
  (`mode · similarity · reason · evidence · memory · gold`). A request whose
  memory was refused also carries a `pamięć niezapisana` chip. Click a badge to
  jump to that request in the timeline.
- **TIMELINE** — turn headers (`POLECENIE`), request dividers (`#seq`, timestamp,
  mode badge, item count and `+delta`, tool calls, failures, source
  `file:line`, `run`/`turn`), reasoning, assistant messages, and every tool call
  with its output and exit code. `Esc` closes the drawer.
  A filter narrows the items, never the requests: a request whose whole batch
  empties still happened, so under a filter it collapses into one thin row —
  `⋯ 5 requestów bez trafień (#32–#36)` — instead of a divider with nothing under
  it. Click such a row to open that request in the drawer.
- **CONTEXT / ACTIVITY** — context growth per request (a drop is a compaction or
  a new run), plus bar charts of routing mode, tool mix, command categories and
  command exit codes. **PAMIĘĆ ROUTINGU** adds the router's own learning: how
  often its memory answered `hit` / `conflict` / `miss`, and under it how often
  it refused to write what a turn taught it (`nie zapisano: <reason> ×N`) —
  `conflict 154` beside `nie zapisano 149` means the memory almost never learned
  from a conflict.
  A decision whose line carried no `memory` field at all is counted and named in
  that note (`N requestów bez werdyktu`) instead of being drawn as a verdict —
  which matters on a corpus written by an older router, where every request is one.
- **DRAWER** — deep-dive on one request (its raw payload, fetched from the byte
  offset) or one item (arguments, full text, output).
- **Tiles** — requesty, runy, tury, komendy, błędy, `czas komend` (the sum of the
  wall times the commands reported), `tokeny` (the sum of the `Original token
  count` their outputs carried — what a 500 KB pytest dump costs the context),
  itemy, rozkład and zasięg.
- **Filters** — search, `bez aux` (hide title-generation/compaction-only
  sessions), `tylko tury` (commands only, no reasoning or prose), `tylko
  wiadomości` (the prose only: prompts and assistant messages, without the
  commands, their outputs or the reasoning — it un-toggles `tylko tury`, which
  keeps exactly the other half), `bez reasoning` and `tylko błędy`.

The tab polls `/api/conversations` every 2.5 s and the selected session's detail
every 3 s; the SSE snapshot deliberately does not carry histories (the same split
`/api/hosts` and `/api/knowledge` use). Without `--conversations`/`--payloads-dir`
the rail stays empty and only live-tailed requests appear.

### Known limits

- The routing decision is attached to the request that **preceded** it in stream
  order (looked back up to 64 steps, same source, no later line). A log that
  interleaves two concurrent Codex threads can therefore mis-attach a decision.
- Older logs written before `client_metadata` existed collapse into one `unknown`
  session, because there is no thread id to group by.
- Only requests the router *logged* exist. A request whose body another logger
  interrupted is dropped (and counted), so a session can show a gap.
- **`mode` vs `gold_label`.** `TRYB YROUTERA` and the session card's mode badges
  count only what the router *decided*. An exported document can carry a `gold`
  label for a request the router never routed; those fall back to the label in
  the ribbon, the request divider and the session card — drawn with a **dashed**
  outline so the two never read the same.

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

The routing memory speaks once more, on the line *above* a decision, when the
router consulted it and then refused to write what the turn had taught it:

```text
Codex routing memory not written: incomparable history
```

That line carries a reason and nothing else — no mode, no request id — so
`MemorySkipBuffer` holds it and only the decision on the very next line claims
it. A refusal whose decision never reached the log is dropped rather than
charged to a later, unrelated one.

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

### A request body is not a log line

One request is logged over **many lines**: the router pretty-prints the prepared
body from the `{` on the `endpoint_i:` line down to a `}` alone in column 0, and
a body quotes whatever the agent had read — a README documenting this very
format, a tool output that pasted a log, a source file with `mode= %s` in it.

So `PayloadBlockReader` runs on every line *before* anything else does, and the
lines it is buffering never reach the request correlation, the routing parser,
the host registry or the diagnostics. A line that looks like a log line inside a
buffer means another logger interleaved: the reader drops the block (counted as
`dropped`) and that line is a log line again.

This is not theoretical. On one recorded log of 227 830 lines: 334 lines contain
`Codex routing:`, **48 of them sit inside bodies** — and they were modes like
`%s`, `\\\\S+` and a whole paragraph of the agent's reasoning. Filtering them
out leaves 286 decisions and an empty `unknown` bucket.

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
| `GET /api/conversations` | Codex-agent session rail: one compact row per session, per-file block counters and the corpus-scan progress |
| `GET /api/conversation/{session_id}` | One agent session: its steps, runs, the reconstructed item history and the charts |
| `GET /api/conversation/{session_id}/request/{seq}/payload` | The raw request body behind one step, read back by byte offset (falling back to the body cache, then a rescan) |
| `GET /api/stream` | Server-Sent Events: one `full` event, then `delta` events carrying only new lines and recomputed aggregates |

The frontend uses `EventSource` and appends only new lines; if `EventSource` is
unavailable it falls back to polling `/api/state`.

`/` and every static asset (`/style.css`, `/app.js`, `/codex_history.js`) are
answered with `Cache-Control: no-cache` (revalidated by `ETag`, so an unchanged
file is a `304`). Without that directive browsers apply heuristic freshness and
can pair a fresh `index.html` with a cached `app.js`/`style.css` — the tab bar
then renders without its styles and without its click handlers.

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
    payload_items.py        # project raw payload items -> prompts, commands, outputs
    conversations.py        # request-body blocks -> agent sessions, runs, item history
    state.py                # sessions, counters, per-session transitions
    watcher.py              # tail / follow the log file
    server.py               # FastAPI app, HTTP API, SSE, static frontend
  web/
    index.html
    style.css
    app.js
    codex_history.js        # the codex_history tab
  tests/
    test_parser.py
    test_state.py
    test_watcher.py
    test_events.py
    test_hosts.py           # host availability parsing/aggregation
    test_knowledge.py       # agentic-knowledge parsing/aggregation
    test_diagnostics.py     # diagnostics parsing/aggregation
    test_payload_items.py   # payload item projection: commands, outputs, prompts
    test_conversations.py   # block recovery, session/run chaining, history views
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

