(() => {
  const KNOWN_MODES = ["plan", "implement", "review", "debug", "test", "git_review", "aux_title", "compaction"];
  const NODE_POS = {
    plan:        { x: 110, y: 95 },
    implement:   { x: 330, y: 95 },
    test:        { x: 550, y: 95 },
    git_review:  { x: 770, y: 95 },
    aux_title:   { x: 110, y: 260 },
    debug:       { x: 330, y: 260 },
    review:      { x: 550, y: 260 },
    compaction:  { x: 770, y: 260 },
  };
  const NODE_W = 150;
  const NODE_H = 56;
  const EXTRA_ROW_Y = 410;
  const EXTRA_PER_ROW = 4;
  // Keep in sync with the viewBox shipped in index.html: when the computed
  // height matches it, the SVG attribute is never touched and nothing moves.
  const GRAPH_BASE_HEIGHT = 360;
  const GRAPH_PADDING = 24;
  const GRAPH_KNOWN_BOTTOM = 260;
  const MAX_DOM_LINES = 500;
  const MAX_CLIENT_EVENTS = 5000;
  const MAX_REQUEST_ROWS = 200;

  const rawLogEl = document.getElementById("raw-log");
  const codexLogEl = document.getElementById("codex-log");
  const timelineBodyEl = document.getElementById("timeline-body");
  const countersEl = document.getElementById("counters");
  const graphEl = document.getElementById("phase-graph");
  const livePill = document.getElementById("live-pill");
  const liveText = document.getElementById("live-text");
  const logPathEl = document.getElementById("log-path");
  const eventCountEl = document.getElementById("event-count");
  const lastModeEl = document.getElementById("last-mode");
  const reqCountEl = document.getElementById("req-count");
  const rawAuto = document.getElementById("raw-autoscroll");
  const codexAuto = document.getElementById("codex-autoscroll");
  const sessionStripEl = document.getElementById("session-strip");
  const replayBarEl = document.getElementById("replay-bar");
  const replayPill = document.getElementById("replay-pill");
  const replayPillText = document.getElementById("replay-text");
  const rpFirst = document.getElementById("rp-first");
  const rpPrev = document.getElementById("rp-prev");
  const rpPlay = document.getElementById("rp-play");
  const rpNext = document.getElementById("rp-next");
  const rpLast = document.getElementById("rp-last");
  const rpSpeed = document.getElementById("rp-speed");
  const rpRange = document.getElementById("rp-range");
  const rpStep = document.getElementById("rp-step");
  const rpNote = document.getElementById("rp-note");
  const rpCurrent = document.getElementById("rp-current");
  const rpExit = document.getElementById("rp-exit");
  const rpExitBadge = document.getElementById("rp-exit-badge");
  const rawPanelEl = document.querySelector(".panel-raw");
  const tabsEl = document.getElementById("tabs");
  const brandSubEl = document.getElementById("brand-sub");
  // View containers toggled by the tab bar. Their display is also written
  // inline (see setTab): an author rule in a stale cached style.css would
  // otherwise keep both views on screen, inline styles beat it.
  const viewEls = {
    live_monitor: document.getElementById("view-live_monitor"),
    agentic_codex: document.getElementById("view-agentic_codex"),
    agentic_knowledge: document.getElementById("view-agentic_knowledge"),
    diagnostics: document.getElementById("view-diagnostics"),
    codex_history: document.getElementById("view-codex_history"),
  };
  const VIEW_DISPLAY = {
    live_monitor: "grid",
    agentic_codex: "block",
    agentic_knowledge: "grid",
    diagnostics: "grid",
    codex_history: "grid",
  };
  const modelGridEl = document.getElementById("model-grid");
  const hostGridEl = document.getElementById("host-grid");
  const hostDetailEl = document.getElementById("host-detail");
  const monitorNoteEl = document.getElementById("monitor-note");
  const monitorDetailToggle = document.getElementById("monitor-detail");
  const hostCountEl = document.getElementById("host-count");
  const poolCountEl = document.getElementById("pool-count");
  const downCountEl = document.getElementById("down-count");
  // The router's own request ledger
  const reqChipsEl = document.getElementById("req-chips");
  const reqLedgerEl = document.getElementById("req-ledger");
  const reqLedgerNoteEl = document.getElementById("req-ledger-note");
  // agentic_knowledge view
  const knWiringEl = document.getElementById("kn-wiring");
  const knMiningEl = document.getElementById("kn-mining");
  const knSearchEl = document.getElementById("kn-search");
  const knWorkerEl = document.getElementById("kn-worker");
  const knScopesEl = document.getElementById("kn-scopes");
  const knFeedEl = document.getElementById("kn-feed");
  const knFeedNoteEl = document.getElementById("kn-feed-note");
  const knFailuresOnly = document.getElementById("kn-failures-only");
  const knowledgeCountEl = document.getElementById("knowledge-count");
  const knowledgeWorkerEl = document.getElementById("knowledge-worker");
  // diagnostics view
  const diagLinesEl = document.getElementById("diag-lines");
  const diagLinesNoteEl = document.getElementById("diag-lines-note");
  const diagSubsystemsEl = document.getElementById("diag-subsystems");
  const diagServicesEl = document.getElementById("diag-services");
  const diagStartupEl = document.getElementById("diag-startup");
  const diagFeedEl = document.getElementById("diag-feed");
  const diagTracebacksEl = document.getElementById("diag-tracebacks");
  const diagTraceNoteEl = document.getElementById("diag-trace-note");
  const diagSurfaceEl = document.getElementById("diag-surface");
  const diagSurfaceNoteEl = document.getElementById("diag-surface-note");
  const diagFeedNoteEl = document.getElementById("diag-feed-note");
  const diagErrorsOnly = document.getElementById("diag-errors-only");
  const diagCountEl = document.getElementById("diag-count");

  // Client-side mirror of routing events: keeps deltas cheap (append, no refetch).
  let clientEvents = [];
  // ... and of requests, by seq: a request is announced empty and filled in by
  // the lines after it, so the map holds the row the deltas last described.
  let clientRequests = new Map();
  let layout = Object.assign({}, NODE_POS);
  let appliedGraphHeight = (() => {
    const parts = (graphEl.getAttribute("viewBox") || "").split(/\s+/);
    const h = parseInt(parts[3], 10);
    return Number.isFinite(h) ? h : GRAPH_BASE_HEIGHT;
  })();

  function applyViewBox(height) {
    if (height === appliedGraphHeight) return;
    appliedGraphHeight = height;
    graphEl.setAttribute("viewBox", `0 0 920 ${height}`);
  }

  function esc(s) {
    return String(s)
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  function modeClass(mode) {
    const m = KNOWN_MODES.includes(mode) ? mode : "unknown";
    return `mode-${m}`;
  }

  function fmtMs(ms) {
    if (ms == null) return "—";
    if (ms >= 1000) return `${(ms / 1000).toFixed(2)}s`;
    return `${Math.round(ms)}ms`;
  }

  function shortTs(ts) {
    if (!ts) return "—";
    const idx = ts.indexOf(" ");
    return idx > 0 ? ts.slice(idx + 1) : ts;
  }

  function fmtPct(value) {
    return value == null ? "—" : `${Number(value).toFixed(1)}%`;
  }

  function fmtDuration(ms) {
    if (ms == null) return "—";
    const total = Math.round(ms / 1000);
    if (total < 60) return `${total}s`;
    const minutes = Math.floor(total / 60);
    const seconds = total % 60;
    if (minutes < 60) return `${minutes}m ${seconds}s`;
    const hours = Math.floor(minutes / 60);
    if (hours < 24) return `${hours}h ${minutes % 60}m`;
    return `${Math.floor(hours / 24)}d ${hours % 24}h`;
  }

  function fmtInterval(seconds) {
    return seconds == null ? "—" : `${Number(seconds).toFixed(1)}s`;
  }

  function fmtCount(value) {
    if (value == null) return "—";
    return Number(value).toLocaleString("pl-PL");
  }

  // urllib3 counts how much of the fleet's traffic rides a connection that
  // survived: a dropped one is reset before the call that replaces it, a fresh
  // one is opened when the pool has nothing left to hand out.
  function poolText(counts) {
    const resets = counts && counts.connection_resets;
    const opens = counts && counts.connection_opens;
    if (!resets && !opens) return "";
    return `${fmtCount(resets || 0)} martwych · ${fmtCount(opens || 0)} nowych`;
  }

  // The keep-alive line is the question the balancer asks a moment before
  // answering it, so the card names the verdict, not the two models: an empty
  // host and a host already parked on the requested model are both free.
  const OCCUPANCY = {
    empty: ["wolny", "host nie trzyma żadnego modelu — _is_host_free zwraca free"],
    warm: ["ciepły", "host już trzyma żądany model — _is_host_free zwraca free, LB od razu go wykorzysta"],
    occupied: ["zajęty", "host trzyma inny model — _is_host_free zwraca busy, LB musi szukać dalej"],
  };

  function occupancyOf(host) {
    const ka = host && host.keep_alive;
    if (!ka || !ka.occupancy) return null;
    return OCCUPANCY[ka.occupancy] || [ka.occupancy, `${ka.current_model || "-"} → ${ka.requested_model || "-"}`];
  }

  // ------------------------------------------------------------------ layout
  // Extra (unknown) modes are appended in arrival order and never re-sorted,
  // so placing a new mode cannot re-flow the nodes that are already placed.
  let extraSlots = 0;

  function computeLayout(nodes) {
    for (const node of nodes || []) {
      if (layout[node.id]) continue;
      const row = Math.floor(extraSlots / EXTRA_PER_ROW);
      const col = extraSlots % EXTRA_PER_ROW;
      extraSlots += 1;
      layout[node.id] = { x: 110 + col * 220, y: EXTRA_ROW_Y + row * 120 };
    }
    return layout;
  }

  function graphViewHeight() {
    let maxY = GRAPH_KNOWN_BOTTOM;
    for (const id of Object.keys(layout)) maxY = Math.max(maxY, layout[id].y);
    return Math.max(GRAPH_BASE_HEIGHT, maxY + NODE_H / 2 + GRAPH_PADDING);
  }

  function nodeCenter(mode) {
    const p = layout[mode];
    return p ? { x: p.x, y: p.y } : { x: 460, y: 170 };
  }

  function edgePath(from, to) {
    const a = nodeCenter(from);
    const b = nodeCenter(to);
    if (from === to) {
      const isBottom = a.y > 180;
      const x = a.x;
      if (isBottom) {
        const y = a.y + NODE_H / 2;
        return `M ${x + 18} ${y} C ${x + 50} ${y + 48}, ${x - 50} ${y + 48}, ${x - 18} ${y}`;
      }
      const y = a.y - NODE_H / 2;
      return `M ${x - 18} ${y} C ${x - 50} ${y - 48}, ${x + 50} ${y - 48}, ${x + 18} ${y}`;
    }
    const dx = b.x - a.x;
    const dy = b.y - a.y;
    const mx = (a.x + b.x) / 2;
    const my = (a.y + b.y) / 2;
    const len = Math.sqrt(dx * dx + dy * dy) || 1;
    const nx = -dy / len;
    const ny = dx / len;

    let bend = Math.min(50, Math.max(22, len * 0.12));
    let flipNormal = false;
    if (Math.abs(dx) > 300 && Math.abs(dy) < 60) {
      // Long horizontal returns across columns: curve smoothly through the middle gap
      bend = 80;
      if (dx < 0) flipNormal = true; // curve downward into the spacious middle corridor
    }
    const effNy = flipNormal ? -ny : ny;
    const effNx = flipNormal ? -nx : nx;
    const cx = mx + effNx * bend;
    const cy = my + effNy * bend;

    const trim = 75;
    const ux = dx / len, uy = dy / len;
    const sx = a.x + ux * trim;
    const sy = a.y + uy * 35;
    const ex = b.x - ux * trim;
    const ey = b.y - uy * 35;
    return `M ${sx} ${sy} Q ${cx} ${cy} ${ex} ${ey}`;
  }

  function edgeLabelPos(from, to) {
    const a = nodeCenter(from);
    const b = nodeCenter(to);
    if (from === to) {
      const isBottom = a.y > 180;
      return { x: a.x, y: isBottom ? a.y + NODE_H / 2 + 34 : a.y - NODE_H / 2 - 28 };
    }
    const dx = b.x - a.x;
    const dy = b.y - a.y;
    const mx = (a.x + b.x) / 2;
    const my = (a.y + b.y) / 2;
    const len = Math.sqrt(dx * dx + dy * dy) || 1;
    const nx = -dy / len;
    const ny = dx / len;

    let bend = Math.min(50, Math.max(22, len * 0.12));
    let flipNormal = false;
    if (Math.abs(dx) > 300 && Math.abs(dy) < 60) {
      bend = 80;
      if (dx < 0) flipNormal = true;
    }
    const effNy = flipNormal ? -ny : ny;
    const effNx = flipNormal ? -nx : nx;
    return { x: mx + effNx * (bend * 0.65), y: my + effNy * (bend * 0.65) - 2 };
  }

  // ------------------------------------------------------------------- lines
  function rawLineHtml(line) {
    const isCodex = line.includes("Codex routing:");
    return `<div class="log-line ${isCodex ? "codex" : ""}">${esc(line)}</div>`;
  }

  function eventLineHtml(ev) {
    const ts = ev.ts ? `<span class="ts">${esc(ev.ts)}</span> ` : "";
    const mode = `<span class="badge ${modeClass(ev.mode)}">${esc(ev.mode)}</span>`;
    const session = ev.session ? `<span class="session-tag">S${esc(ev.session)}</span> ` : "";
    const latency = ev.duration_ms != null
      ? ` <span class="kv"><span class="k">dur</span>=<span class="v">${fmtMs(ev.duration_ms)}</span></span>`
      : "";
    const status = ev.status != null
      ? ` <span class="kv"><span class="k">http</span>=<span class="v ${ev.status >= 400 ? "err" : ""}">${ev.status}</span></span>`
      : "";
    const host = ev.host
      ? ` <span class="kv"><span class="k">host</span>=<span class="v">${esc(ev.host.replace(/^https?:\/\//, ""))}</span></span>`
      : "";
    // The router numbers every line of one request's life with the same id --
    // the ``[POST]`` that opened it, its body, this decision, the backend and
    // the reply that closed it -- so host=/http=/dur= below belong to this id
    // and not to whatever line came next.
    const reqId = ev.request_id
      ? ` <span class="kv" title="request routera ${esc(ev.request_id)}"><span class="k">req</span>=<span class="v">${esc(ev.request_id.slice(0, 8))}</span></span>`
      : "";
    const rest = [
      `<span class="kv"><span class="k">source</span>=<span class="v src">${esc(ev.source)}</span></span>`,
      `<span class="kv"><span class="k">class</span>=<span class="v cls">${esc(ev.class || ev.request_class || "-")}</span></span>`,
      `<span class="kv"><span class="k">model</span>=<span class="v model">${esc(ev.model)}</span></span>`,
      `<span class="kv"><span class="k">sim</span>=<span class="v">${ev.similarity == null ? "-" : Number(ev.similarity).toFixed(3)}</span></span>`,
    ].join(" ");
    return `<div class="log-line codex" data-seq="${ev.seq || 0}">${session}${ts}${mode} ${rest}${reqId}${host}${status}${latency}</div>`;
  }

  function trimDom(el) {
    while (el.childElementCount > MAX_DOM_LINES) el.removeChild(el.firstElementChild);
  }

  function replaceCodexLine(ev) {
    const line = codexLogEl.querySelector(`.log-line[data-seq="${ev.seq}"]`);
    if (!line) return;
    const holder = document.createElement("div");
    holder.innerHTML = eventLineHtml(ev);
    line.replaceWith(holder.firstElementChild);
  }

  /**
   * Fold a delta's decisions into the ones the client already holds.
   *
   * A decision is logged when it is made and answered seconds later, so the
   * stream carries the same ``seq`` twice -- once bare, once with the host,
   * status and duration of the reply. The later one wins and a row already on
   * screen is rewritten in place; only the seqs nobody had are new lines.
   */
  function mergeEvents(incoming) {
    const known = new Map(clientEvents.map((ev) => [ev.seq, ev]));
    const fresh = [];
    const updated = [];
    for (const ev of incoming || []) {
      const held = known.get(ev.seq);
      if (held) {
        Object.assign(held, ev);
        updated.push(held);
      } else {
        known.set(ev.seq, ev);
        fresh.push(ev);
      }
    }
    clientEvents = [...known.values()].slice(-MAX_CLIENT_EVENTS);
    return { fresh, updated };
  }

  function appendRaw(lines) {
    if (!lines.length) return;
    rawLogEl.insertAdjacentHTML("beforeend", lines.map(rawLineHtml).join(""));
    trimDom(rawLogEl);
    if (rawAuto.checked) rawLogEl.scrollTop = rawLogEl.scrollHeight;
  }

  function appendCodex(events) {
    if (!events.length) return;
    codexLogEl.insertAdjacentHTML("beforeend", events.map(eventLineHtml).join(""));
    trimDom(codexLogEl);
    if (codexAuto.checked) codexLogEl.scrollTop = codexLogEl.scrollHeight;
  }

  function resetContainers() {
    rawLogEl.innerHTML = "";
    codexLogEl.innerHTML = "";
  }

  // --------------------------------------------------------------- renderers
  function renderCounters(state) {
    const counts = (state.counts && state.counts.mode) || {};
    const order = [...KNOWN_MODES, ...Object.keys(counts).filter(k => !KNOWN_MODES.includes(k))];
    countersEl.innerHTML = order.map(mode => {
      const n = counts[mode] || 0;
      return `<div class="counter"><strong>${esc(mode)}</strong><span class="n">${n}</span></div>`;
    }).join("") + `<div class="counter"><strong>total</strong><span class="n">${state.total_events || 0}</span></div>`;
  }

  function renderTimeline(events) {
    const source = events && events.length ? events : clientEvents;
    const rows = source.slice(-30).reverse();
    timelineBodyEl.innerHTML = rows.map(ev => `
      <tr${ev.request_id ? ` title="request routera ${esc(ev.request_id)}"` : ""}>
        <td>${esc(shortTs(ev.ts))}</td>
        <td><span class="badge ${modeClass(ev.mode)}">${esc(ev.mode)}</span></td>
        <td>${esc(ev.source || "-")}</td>
        <td class="model-cell" title="${esc(ev.model || "-")}">${esc(ev.model || "-")}</td>
        <td class="host-cell" title="${esc(ev.host || "-")}">${esc((ev.host || "-").replace(/^https?:\/\//, ""))}</td>
        <td class="${ev.duration_ms != null ? "" : "muted"}">${ev.duration_ms != null ? fmtMs(ev.duration_ms) : "—"}</td>
      </tr>
    `).join("");
  }

  function renderGraph(state) {
    const nodes = state.nodes || [];
    const edges = state.edges || [];
    computeLayout(nodes);
    applyViewBox(graphViewHeight());

    const last = state.last_event;
    const lastMode = last ? last.mode : null;
    const prevMode = clientEvents.length >= 2 ? clientEvents[clientEvents.length - 2].mode : null;
    const maxCount = edges.length ? edges[0].count : 1;

    let svg = `
      <defs>
        <marker id="arrow" markerWidth="10" markerHeight="10" refX="9" refY="3" orient="auto" markerUnits="strokeWidth">
          <path d="M0,0 L0,6 L9,3 z" fill="#35506a" />
        </marker>
        <marker id="arrow-active" markerWidth="10" markerHeight="10" refX="9" refY="3" orient="auto" markerUnits="strokeWidth">
          <path d="M0,0 L0,6 L9,3 z" fill="#00e59b" />
        </marker>
      </defs>
    `;

    for (const e of edges) {
      const active = prevMode && lastMode && e.from === prevMode && e.to === lastMode;
      const width = (0.9 + 2.6 * (e.count / maxCount)).toFixed(2);
      const path = edgePath(e.from, e.to);
      const lp = edgeLabelPos(e.from, e.to);
      svg += `<path class="graph-edge ${active ? "active" : ""}" style="stroke-width:${width}" d="${path}" marker-end="url(#${active ? "arrow-active" : "arrow"})"></path>`;
      svg += `<text class="edge-label ${active ? "active" : ""}" x="${lp.x}" y="${lp.y}" text-anchor="middle">${e.count}</text>`;
    }

    for (const n of nodes) {
      const pos = layout[n.id] || { x: 460, y: 170 };
      const active = lastMode === n.id;
      const count = n.count || 0;
      const x = pos.x - NODE_W / 2;
      const y = pos.y - NODE_H / 2;
      svg += `
        <g class="graph-node mode-${esc(n.id)} ${active ? "active" : ""} ${count === 0 ? "empty" : ""}">
          <rect x="${x}" y="${y}" rx="8" ry="8" width="${NODE_W}" height="${NODE_H}"></rect>
          <text class="node-title" x="${pos.x}" y="${pos.y - 4}" text-anchor="middle">${esc(n.id)}</text>
          <text class="count" x="${pos.x}" y="${pos.y + 16}" text-anchor="middle">${count} events</text>
        </g>
      `;
    }

    graphEl.innerHTML = svg;
  }

  function renderSessions(state) {
    const sessions = state.sessions || [];
    if (!sessions.length) return;
    const activeId = sessions.length ? sessions[sessions.length - 1].id : null;
    const chips = sessions.slice(-12).map(s => {
      const modes = Object.entries(s.modes || {})
        .sort((a, b) => b[1] - a[1])
        .slice(0, 3)
        .map(([m, n]) => `${m}:${n}`)
        .join(" ");
      return `<button class="session-chip ${s.id === activeId ? "active" : ""}" title="${esc(s.start_ts)} → ${esc(s.end_ts)}">
        <span class="sid">S${s.id}</span>
        <span class="sreq">${s.requests} req</span>
        <span class="smodes">${esc(modes)}</span>
      </button>`;
    });
    sessionStripEl.innerHTML = `<span class="session-strip-label">SESSIONS</span>${chips.join("")}` +
      (sessions.length > 12 ? `<span class="muted">+${sessions.length - 12}</span>` : "");
  }

  // ------------------------------------------------------------------ render
  let lastState = null;

  function applyHeader(state) {
    logPathEl.textContent = state.log_path || logPathEl.textContent || "—";
    if (state.hosts) renderMonitorHeader(state.hosts);
    eventCountEl.textContent = String(state.total_events || 0);
    lastModeEl.textContent = state.last_event ? state.last_event.mode : "—";
    const cursor = state.cursor || {};
    reqCountEl.textContent = String(cursor.requests != null ? cursor.requests : (state.requests || []).length);
    applyKnowledgeHeader(state.knowledge);
    applyDiagnosticsHeader(state.diagnostics);
  }

  function applyKnowledgeHeader(knowledge) {
    if (!knowledgeCountEl) return;
    const plugin = (knowledge && knowledge.plugin) || {};
    knowledgeCountEl.textContent = plugin.requests
      ? `${plugin.requests} req / ${plugin.mined_events || 0} min`
      : "—";
    if (knowledgeWorkerEl) {
      const worker = (knowledge && knowledge.worker) || {};
      const state = worker.state || "unknown";
      knowledgeWorkerEl.textContent = state === "unknown" ? "—" : state;
      knowledgeWorkerEl.style.color = state === "running"
        ? "var(--mint)"
        : (state === "stopped" ? "var(--red)" : "var(--fg)");
    }
  }

  function applyDiagnosticsHeader(diagnostics) {
    if (!diagCountEl) return;
    const totals = (diagnostics && diagnostics.totals) || {};
    const errors = totals.error || 0;
    const warns = totals.warn || 0;
    diagCountEl.textContent = `${errors} err / ${warns} warn`;
    diagCountEl.style.color = errors ? "var(--red)" : (warns ? "var(--amber)" : "var(--fg)");
  }

  function updateLiveView() {
    if (activeTab === "live_monitor") {
      renderLiveMonitor();
      liveViewDirty = false;
    } else {
      liveViewDirty = true;
    }
  }

  // The knowledge and diagnostics panels only need repainting while visible;
  // while hidden they stay dirty and catch up on the next tab switch.
  function updateKnowledgeView() {
    if (activeTab !== "agentic_knowledge") {
      knowledgeViewDirty = true;
      return;
    }
    renderKnowledgeView();
    refreshKnowledgeDetail(false);
  }

  function updateDiagnosticsView() {
    if (activeTab !== "diagnostics") {
      diagnosticsViewDirty = true;
      return;
    }
    renderDiagnosticsView();
    refreshDiagnosticsDetail(false);
  }

  function renderFull(state) {
    lastState = state;
    clientEvents = (state.events || []).slice(-MAX_CLIENT_EVENTS);
    clientRequests = new Map();
    mergeRequests(state.requests);
    replay.pendingRaw = [];
    resetContainers();
    applyHeader(state);
    appendRaw(state.raw_lines || []);
    appendCodex(clientEvents);
    renderCounters(state);
    renderTimeline();
    renderGraph(state);
    renderSessions(state);
    updateLiveView();
    updateKnowledgeView();
    updateDiagnosticsView();
  }

  function renderDelta(delta) {
    lastState = Object.assign({}, lastState || {}, delta);
    mergeRequests(delta.requests);
    if (replay.active) {
      // Stay frozen: accumulate history for the replay, buffer the raw stream,
      // and surface how much has piled up behind the scrubber.
      absorbIntoReplay(delta.events);
      if (delta.raw_lines && delta.raw_lines.length) replay.pendingRaw.push(...delta.raw_lines);
      updateLiveView();
      updateKnowledgeView();
      updateDiagnosticsView();
      return;
    }
    const { fresh, updated } = mergeEvents(delta.events);
    applyHeader(lastState);
    appendRaw(delta.raw_lines || []);
    appendCodex(fresh);
    updated.forEach(replaceCodexLine);
    renderCounters(lastState);
    renderTimeline();
    renderGraph(lastState);
    renderSessions(lastState);
    updateLiveView();
    updateKnowledgeView();
    updateDiagnosticsView();
  }

  // ------------------------------------------------------------------ replay
  // Step-by-step playback of routing decisions. The live stream keeps feeding
  // clientEvents in the background; replay renders any prefix of a *dedicated*
  // history list (fetched from /api/events) so it can cover the whole retained
  // window even when the live DOM mirror has already been trimmed.
  const REPLAY_BASE_INTERVAL_MS = 1000;

  const replay = {
    active: false,
    playing: false,
    speed: 1,
    index: -1,
    events: [],
    total: 0,
    pendingRaw: [],
    pendingSinceReplay: 0,
    timer: null,
  };

  function replayStepCount() {
    return replay.events.length;
  }

  // Recompute the dashboard views (graph, counters, sessions) for a prefix of
  // the history. The shape mirrors what the server's aggregates() produces so
  // the existing renderers can be reused unchanged.
  function derivePrefix(slice) {
    const counts = { mode: {}, source: {}, class: {}, model: {} };
    const sessions = [];
    const sessionById = {};

    for (const ev of slice) {
      counts.mode[ev.mode] = (counts.mode[ev.mode] || 0) + 1;
      if (ev.source) counts.source[ev.source] = (counts.source[ev.source] || 0) + 1;
      const cls = ev.class || ev.request_class || "-";
      counts.class[cls] = (counts.class[cls] || 0) + 1;
      if (ev.model) counts.model[ev.model] = (counts.model[ev.model] || 0) + 1;

      let sess = sessionById[ev.session];
      if (!sess) {
        sess = { id: ev.session, requests: 0, modes: {}, start_ts: "", end_ts: "" };
        sessionById[ev.session] = sess;
        sessions.push(sess);
      }
      sess.requests += 1;
      sess.modes[ev.mode] = (sess.modes[ev.mode] || 0) + 1;
      if (ev.ts && !sess.start_ts) sess.start_ts = ev.ts;
      if (ev.ts) sess.end_ts = ev.ts;
    }

    // Transitions: consecutive decisions within the same session only; the
    // first decision of a session never produces an edge (mirrors the server).
    const matrix = {};
    let prev = null;
    for (const ev of slice) {
      if (prev && prev.session === ev.session) {
        const row = matrix[prev.mode] || (matrix[prev.mode] = {});
        row[ev.mode] = (row[ev.mode] || 0) + 1;
      }
      prev = ev;
    }
    const edges = [];
    for (const from of Object.keys(matrix)) {
      for (const to of Object.keys(matrix[from])) {
        edges.push({ from, to, count: matrix[from][to] });
      }
    }
    edges.sort((a, b) => (b.count - a.count) || (a.from < b.from ? -1 : a.from > b.from ? 1 : (a.to < b.to ? -1 : a.to > b.to ? 1 : 0)));

    const nodes = [];
    const seen = new Set();
    for (const mode of KNOWN_MODES) {
      nodes.push({ id: mode, count: counts.mode[mode] || 0 });
      seen.add(mode);
    }
    for (const mode of Object.keys(counts.mode)) {
      if (!seen.has(mode)) nodes.push({ id: mode, count: counts.mode[mode] });
    }

    const last_event = slice.length ? slice[slice.length - 1] : null;
    return {
      nodes,
      edges,
      counts,
      total_events: slice.length,
      last_event,
      sessions: sessions.map((s) => ({
        id: s.id, requests: s.requests, modes: s.modes,
        start_ts: s.start_ts, end_ts: s.end_ts,
      })),
    };
  }

  function replayCurrentSummary(ev) {
    if (!ev) return "";
    const ts = ev.ts ? `<span class="ts">${esc(shortTs(ev.ts))}</span>` : "";
    const mode = `<span class="badge ${modeClass(ev.mode)}">${esc(ev.mode)}</span>`;
    const kv = (k, v) => `<span class="kv"><span class="k">${k}</span>=${esc(v)}</span>`;
    return ts + " " + mode + " " +
      kv("source", ev.source || "-") + " " +
      kv("model", (ev.model || "-").replace(/^.*\//, "")) +
      (ev.host ? " " + kv("host", String(ev.host).replace(/^https?:\/\//, "")) : "");
  }

  function renderReplayStep(fullRebuild) {
    const n = replayStepCount();
    if (!n) return;
    replay.index = Math.max(0, Math.min(n - 1, replay.index));
    const slice = replay.events.slice(0, replay.index + 1);
    const derived = derivePrefix(slice);

    if (fullRebuild) {
      renderCodexPrefix(replay.index);
    } else {
      // Advance by exactly one: append the new line and drop the highlight.
      const ev = replay.events[replay.index];
      appendCodex([ev]);
      const cur = codexLogEl.querySelector(".log-line.replay-current");
      if (cur) cur.classList.remove("replay-current");
    }
    const lastLine = codexLogEl.querySelector(".log-line:last-child");
    if (lastLine) {
      lastLine.classList.add("replay-current");
      lastLine.scrollIntoView({ block: "nearest" });
    }

    renderCounters(derived);
    renderTimeline(slice);
    renderGraph(derived);
    renderSessions(derived);
    applyHeader(derived);

    rpRange.max = String(n);
    rpRange.value = String(replay.index + 1);
    rpStep.textContent = `KROK ${replay.index + 1}/${n}`;
    const trimmed = replay.total > replay.events.length;
    rpNote.textContent = trimmed ? `zachowane ostatnie ${replay.events.length} z ${replay.total}` : "";
    rpCurrent.innerHTML = replayCurrentSummary(replay.events[replay.index]);

    rpFirst.disabled = replay.index <= 0;
    rpPrev.disabled = replay.index <= 0;
    rpNext.disabled = replay.index >= n - 1;
    rpLast.disabled = replay.index >= n - 1;
  }

  function renderCodexPrefix(index) {
    const slice = replay.events.slice(0, index + 1).slice(-MAX_DOM_LINES);
    codexLogEl.innerHTML = slice.map(eventLineHtml).join("");
    if (codexAuto.checked) codexLogEl.scrollTop = codexLogEl.scrollHeight;
  }

  function setReplayPill(on) {
    replayPill.classList.toggle("replay-on", on);
    replayPillText.textContent = on ? "REPLAY" : "REPLAY OFF";
  }

  const rpStepControls = [rpFirst, rpPrev, rpNext, rpLast, rpRange];

  function setReplayControlsEnabled(enabled) {
    for (const el of rpStepControls) el.disabled = !enabled;
  }

  function setPlaying(playing) {
    replay.playing = playing;
    rpPlay.classList.toggle("playing", playing);
    rpPlay.innerHTML = playing ? "&#9646;&#9646;" : "&#9654;";
    if (replay.timer) { clearTimeout(replay.timer); replay.timer = null; }
    if (playing) scheduleNextReplayStep();
  }

  function scheduleNextReplayStep() {
    const n = replayStepCount();
    if (replay.index >= n - 1) {
      // Reached the end of the retained history: pause, but keep the timer
      // slot clear so new live events (which extend replay.events) can resume.
      setPlaying(false);
      rpStep.textContent = `KONIEC HISTORII (${n})`;
      return;
    }
    const delay = REPLAY_BASE_INTERVAL_MS / replay.speed;
    replay.timer = setTimeout(() => {
      if (!replay.playing) return;
      replay.index += 1;
      renderReplayStep(false);
      if (replay.playing) scheduleNextReplayStep();
    }, delay);
  }

  function startReplay() {
    if (replay.active) return;
    fetch("/api/events", { cache: "no-store" })
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(`HTTP ${r.status}`))))
      .then((body) => {
        const events = body.events || [];
        if (!events.length) {
          rpNote.textContent = "brak decyzji do odtworzenia";
          return;
        }
        replay.active = true;
        replay.events = events;
        replay.total = body.total || 0;
        replay.index = 0;
        replay.pendingRaw = [];
        replay.pendingSinceReplay = 0;
        replay.speed = parseFloat(rpSpeed.value) || 1;
        replayBarEl.classList.add("active");
        setReplayPill(true);
        setReplayControlsEnabled(true);
        rawPanelEl.classList.add("frozen");
        rpExitBadge.textContent = "";
        renderReplayStep(true);
        setPlaying(replay.events.length > 1);
      })
      .catch(() => { /* keep the live view; user can retry */ });
  }

  function stopReplay() {
    if (!replay.active) return;
    const bufferedRaw = replay.pendingRaw;
    replay.active = false;
    setPlaying(false);
    replay.events = [];
    replay.total = 0;
    replay.index = -1;
    replay.pendingRaw = [];
    replay.pendingSinceReplay = 0;
    replayBarEl.classList.remove("active");
    setReplayPill(false);
    setReplayControlsEnabled(false);
    rawPanelEl.classList.remove("frozen");
    rpCurrent.innerHTML = "";
    rpStep.textContent = "brak kroków";
    rpNote.textContent = "";
    rpRange.max = "1";
    rpRange.value = "1";
    rpExitBadge.textContent = "";
    const cur = codexLogEl.querySelector(".log-line.replay-current");
    if (cur) cur.classList.remove("replay-current");
    if (bufferedRaw.length) appendRaw(bufferedRaw);
    // Resynchronise everything from the server instead of stitching partial state.
    fetch("/api/state", { cache: "no-store" })
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(`HTTP ${r.status}`))))
      .then(renderFull)
      .catch(() => {});
  }

  function toggleReplay() {
    if (replay.active) stopReplay();
    else startReplay();
  }

  function stepReplay(delta) {
    if (!replay.active) return;
    const n = replayStepCount();
    replay.index = Math.max(0, Math.min(n - 1, replay.index + delta));
    renderReplayStep(delta === 1);
  }

  function jumpReplay(to) {
    if (!replay.active) return;
    const n = replayStepCount();
    replay.index = Math.max(0, Math.min(n - 1, to));
    renderReplayStep(true);
  }

  function updateExitBadge() {
    rpExitBadge.textContent = replay.pendingSinceReplay > 0 ? `+${replay.pendingSinceReplay}` : "";
  }

  // Fold newly arrived decisions into the replay without repainting the view:
  // the scrubber window grows, the held step stays put, and the exit badge
  // counts what came in. Used by both the SSE delta path and the poll fallback.
  function absorbIntoReplay(events) {
    if (!events || !events.length) return 0;
    const known = new Map(replay.events.map((ev) => [ev.seq, ev]));
    let arrived = 0;
    for (const ev of events) {
      const held = known.get(ev.seq);
      if (held) {
        // The same decision again, now with the answer that landed after it was
        // logged: the later copy is the finished one, so it fills the step in
        // instead of counting as a step of its own.
        Object.assign(held, ev);
        continue;
      }
      known.set(ev.seq, ev);
      replay.events.push(ev);
      arrived += 1;
    }
    if (!arrived) return 0;
    replay.events.sort((a, b) => (a.seq || 0) - (b.seq || 0));
    const lastSeq = replay.events[replay.events.length - 1].seq || 0;
    replay.total = Math.max(replay.total, lastSeq);
    rpRange.max = String(replay.events.length);
    rpStep.textContent = `KROK ${replay.index + 1}/${replay.events.length}`;
    rpNote.textContent = replay.total > replay.events.length
      ? `zachowane ostatnie ${replay.events.length} z ${replay.total}`
      : "";
    replay.pendingSinceReplay += arrived;
    updateExitBadge();
    return arrived;
  }

  rpFirst.addEventListener("click", () => jumpReplay(0));
  rpPrev.addEventListener("click", () => stepReplay(-1));
  rpNext.addEventListener("click", () => stepReplay(1));
  rpLast.addEventListener("click", () => jumpReplay(replayStepCount() - 1));
  rpPlay.addEventListener("click", () => {
    if (!replay.active) startReplay();
    else setPlaying(!replay.playing);
  });
  rpExit.addEventListener("click", stopReplay);
  replayPill.addEventListener("click", toggleReplay);
  rpSpeed.addEventListener("change", () => {
    replay.speed = parseFloat(rpSpeed.value) || 1;
    if (replay.playing) scheduleNextReplayStep();
  });
  rpRange.addEventListener("input", () => jumpReplay(parseInt(rpRange.value, 10) - 1));
  setReplayControlsEnabled(false);

  document.addEventListener("keydown", (e) => {
    // The target is an element for normal focus, but can be the document itself
    // (no focus / programmatic dispatch), and Document has no closest().
    const target = e.target;
    const inField = target && typeof target.closest === "function"
      && target.closest("input, select, textarea");
    if (inField) return;
    if (/^[1-9]$/.test(e.key)) {
      const target = TABS[parseInt(e.key, 10) - 1];
      if (target) {
        setTab(target);
        e.preventDefault();
      }
      return;
    }
    if (target && typeof target.closest === "function" && target.closest("button")) return;
    if (!replay.active) {
      // Replay belongs to the routing view; ignore it from the live monitor.
      if ((e.key === "r" || e.key === "R") && activeTab === "agentic_codex") {
        startReplay();
        e.preventDefault();
      }
      return;
    }
    if (e.key === "r" || e.key === "R") { stopReplay(); e.preventDefault(); }
    if (e.key === "ArrowLeft") { stepReplay(-1); e.preventDefault(); }
    else if (e.key === "ArrowRight") { stepReplay(1); e.preventDefault(); }
    else if (e.key === " ") { setPlaying(!replay.playing); e.preventDefault(); }
    else if (e.key === "Home") { jumpReplay(0); e.preventDefault(); }
    else if (e.key === "End") { jumpReplay(replayStepCount() - 1); e.preventDefault(); }
    else if (e.key === "Escape") { stopReplay(); }
  });


  // ================================================================== tabs
  const TABS = ["live_monitor", "agentic_codex", "agentic_knowledge", "diagnostics", "codex_history"];
  const TAB_SUBS = {
    live_monitor: "live monitor",
    agentic_codex: "codex routing live view",
    agentic_knowledge: "agentic knowledge / worker",
    diagnostics: "router diagnostics",
    codex_history: "codex history from request payloads",
  };
  // Header chips belong to one tab each; the class is the only coupling, so a
  // new tab needs one element in index.html and one entry here.
  const TAB_SCOPED = {
    "codex-only": "agentic_codex",
    "knowledge-only": "agentic_knowledge",
    "diagnostics-only": "diagnostics",
    "codex-history-only": "codex_history",
    "pool-only": "live_monitor",
  };

  let activeTab = "live_monitor";
  let liveViewDirty = false;

  function readStoredTab() {
    const hash = (window.location.hash || "").replace(/^#\/?/, "");
    if (TABS.includes(hash)) return hash;
    const stored = window.localStorage.getItem("lrlviz.tab");
    if (stored && TABS.includes(stored)) return stored;
    return "live_monitor";
  }

  // View gating lives in the stylesheet (body[data-tab=…]); the inline styles
  // are a second, cache-proof source so a stale style.css can never leave both
  // views on screen or make the tab bar look dead.
  function applyViewVisibility(tab) {
    for (const name of TABS) {
      const viewEl = viewEls[name];
      if (!viewEl) continue;
      viewEl.style.display = name === tab ? (VIEW_DISPLAY[name] || "") : "none";
    }
    for (const [cls, owner] of Object.entries(TAB_SCOPED)) {
      const display = owner === tab ? "" : "none";
      for (const el of document.querySelectorAll(`.${cls}`)) el.style.display = display;
    }
    // Replay drives the routing view only.
    const replayDisplay = tab === "agentic_codex" ? "" : "none";
    if (replayPill) replayPill.style.display = replayDisplay;
    if (replayBarEl) replayBarEl.style.display = replayDisplay;
  }

  function setTab(tab, options) {
    if (!TABS.includes(tab)) return;
    const previousTab = activeTab;
    activeTab = tab;
    document.body.dataset.tab = tab;
    applyViewVisibility(tab);
    for (const el of tabsEl.querySelectorAll(".tab")) {
      el.classList.toggle("active", el.dataset.tab === tab);
    }
    if (brandSubEl) brandSubEl.textContent = TAB_SUBS[tab] || "";
    try { window.localStorage.setItem("lrlviz.tab", tab); } catch (err) { /* private mode */ }
    const pushHash = !options || options.pushHash !== false;
    if (pushHash && window.location.hash !== `#/${tab}`) {
      history.replaceState(null, "", `#/${tab}`);
    }
    if (tab === "live_monitor") {
      renderLiveMonitor();
      liveViewDirty = false;
    }
    if (tab === "agentic_knowledge") {
      renderKnowledgeView();
      knowledgeViewDirty = false;
      refreshKnowledgeDetail(true);
    }
    if (tab === "diagnostics") {
      renderDiagnosticsView();
      diagnosticsViewDirty = false;
      refreshDiagnosticsDetail(true);
    }
    // The history tab is its own module (codex_history.js) with its own
    // endpoints and poller; the tab bar only tells it when it is on screen.
    if (window.LRV_CODEX_HISTORY) {
      if (tab === "codex_history") window.LRV_CODEX_HISTORY.show();
      else window.LRV_CODEX_HISTORY.hide();
    }
    if (previousTab === "agentic_codex" && tab !== "agentic_codex" && replay.active) {
      // Replay drives the routing view only; leaving it returns to live.
      stopReplay();
    }
  }

  tabsEl.addEventListener("click", (e) => {
    const tab = e.target.closest(".tab");
    if (tab) setTab(tab.dataset.tab);
  });
  window.addEventListener("hashchange", () => {
    const tab = readStoredTab();
    if (tab !== activeTab) setTab(tab, { pushHash: false });
  });

  // ========================================================== live monitor
  // Compact host view (model / streaks / availability / sparkline) from
  // SSE state; per-host detail (incidents, recent probes) is fetched from
  // GET /api/hosts on demand.

  let lastHostsState = null;
  let lastDetailFetch = 0;
  let selectedHostKey = null;
  let hostDetail = null;   // full payload for the selected host
  let hostDetailKey = null;

  function currentHostsPayload() {
    return (lastState && lastState.hosts) || null;
  }

  function statusPill(status, stale) {
    if (stale) {
      return `<span class="status-pill st-unknown">stale</span>`;
    }
    if (status === "up") return `<span class="status-pill st-up">up</span>`;
    if (status === "down") return `<span class="status-pill st-down">down</span>`;
    return `<span class="status-pill st-unknown">—</span>`;
  }

  function sparkHtml(history, title) {
    const chars = (history || "").split("");
    if (!chars.length) {
      return `<div class="spark" title="brak próbek"><span class="muted" style="font-size:10px">brak próbek</span></div>`;
    }
    const ticks = chars.map((ch) => `<span class="tick ${ch === "o" ? "o" : ch === "f" ? "f" : "u"}"></span>`).join("");
    return `<div class="spark" title="${esc(title || "")}">${ticks}</div>`;
  }

  function renderModelCards(models, totals) {
    if (!models.length) {
      modelGridEl.innerHTML = `<div class="muted" style="padding:4px 2px">brak modeli — logi nie zawierają monitorowanych backendów</div>`;
      return;
    }
    modelGridEl.innerHTML = models.map((group) => {
      const verdicts = (group.ok || 0) + (group.failed || 0);
      const pct = group.availability_pct;
      const total = group.host_count || 0;
      const up = group.up || 0, down = group.down || 0, unknown = group.unknown || 0;
      const seg = (n, cls) => total ? `<div class="avail-seg ${cls}" style="width:${(100 * n / total).toFixed(1)}%"></div>` : "";
      const cls = down > 0 ? "down" : (unknown === total && total ? "unknown" : "");
      return `
        <article class="model-card ${down > 0 ? "has-down" : ""}">
          <div class="model-card-head">
            <div class="model-name" title="${esc(group.model)}">${esc(group.model)}</div>
            <div class="model-avail ${cls}">${fmtPct(pct)}</div>
          </div>
          <div class="avail-bar" role="img" aria-label="udostępnienie ${esc(fmtPct(pct))}">
            ${seg(up, "up")}${seg(down, "down")}${seg(unknown, "unknown")}
          </div>
          <div class="model-stats">
            <span>hosty <b>${total}</b></span>
            <span class="stat-up">up <b>${up}</b></span>
            <span class="stat-down">down <b>${down}</b></span>
            ${unknown ? `<span>unknown <b>${unknown}</b></span>` : ""}
            ${group.stale ? `<span>stale <b>${group.stale}</b></span>` : ""}
            <span>probes <b>${group.probes || 0}</b></span>
            ${group.incidents ? `<span>awarii <b>${group.incidents}</b></span>` : ""}
          </div>
        </article>
      `;
    }).join("");
  }

  function renderHostCards(hosts) {
    if (!hosts.length) {
      hostGridEl.innerHTML = `<div class="muted" style="padding:4px 2px">brak hostów w logach</div>`;
      return;
    }
    hostGridEl.innerHTML = hosts.map((h) => {
      const status = h.effective_status || h.status;
      const title = h.config_id ? `config id: ${h.config_id}` : h.label;
      const openInc = h.open_incident;
      const incNote = openInc
        ? `<span class="host-reason err">awaria od ${esc(shortTs(openInc.started_ts))} — ${esc(fmtDuration(openInc.duration_ms))}</span>`
        : (h.last_reason && h.last_reason !== "-" ? `<span class="host-reason ${status === "down" ? "err" : ""}">${esc(h.last_reason)}</span>` : "");
      const occ = occupancyOf(h);
      const pool = h.conn_resets || h.conn_opens
        ? `${fmtCount(h.conn_resets)} martwych · ${fmtCount(h.conn_opens)} nowych`
        : "";
      return `
        <article class="host-card st-${status} ${selectedHostKey === h.key ? "selected" : ""}" data-host-key="${esc(h.key)}" title="${esc(title)}">
          <div class="host-card-head">
            <div class="host-label">${esc(h.label)}</div>
            ${statusPill(status, h.stale)}
          </div>
          <div class="host-model" title="${esc(h.engine || "")}">${esc(h.model || "unknown")}${h.engine && h.engine !== "-" ? ` · ${esc(h.engine)}` : ""}</div>
          ${sparkHtml(h.history, `${h.ok_count} ok / ${h.failed_count} fail / ${h.unchanged_count} unchanged`)}
          <div class="host-meta-row">
            <span><span class="k">dostępność</span> <b>${fmtPct(h.availability_pct)}</b></span>
            <span><span class="k">probe</span> ${fmtInterval(h.probe_interval_s)}</span>
            <span><span class="k">ok</span> ${h.ok_count} · <span class="k">fail</span> ${h.failed_count} · <span class="k">unch</span> ${h.unchanged_count}</span>
            ${h.unavailable_count ? `<span><span class="k">warn</span> ${h.unavailable_count}</span>` : ""}
          </div>
          ${pool ? `<div class="host-meta-row" title="Pula urllib3 do tego hosta: ${esc(pool)}. Martwy connection jest zerwany i zastępowany nowym, zanim router wyśle na niego zapytanie."><span><span class="k">pula</span> <b>${esc(pool)}</b></span></div>` : ""}
          ${occ ? `<div class="host-meta-row" title="${esc(occ[1])}"><span><span class="k">keep-alive</span> <b>${esc(occ[0])}</b></span></div>` : ""}
          ${incNote}
        </article>
      `;
    }).join("");
  }

  function renderMonitorHeader(payload) {
    if (!payload) return;
    const totals = payload.totals || {};
    const hosts = payload.hosts || [];
    hostCountEl.textContent = String(totals.hosts != null ? totals.hosts : hosts.length);
    const down = totals.down || 0;
    downCountEl.textContent = String(down);
    downCountEl.style.color = down > 0 ? "var(--red)" : "var(--fg)";
    if (poolCountEl) {
      const text = poolText(totals);
      const pending = totals.connection_unattributed || 0;
      poolCountEl.textContent = text || "—";
      poolCountEl.parentElement.title = pending
        ? `${text} — ${pending} zerwań czeka na zapytanie, które nazwałoby port hosta`
        : "Zerwane i otwierane połączenia urllib3 do hostów w tym logu.";
    }
    if (monitorNoteEl) {
      const stale = totals.stale || 0;
      monitorNoteEl.textContent = stale ? `${stale} stale` : "";
    }
  }

  // ------------------------------------------------- per-host detail panel
  function detailFor(hostKey) {
    return hostDetail && hostDetailKey === hostKey ? hostDetail : null;
  }

  function renderHostDetail() {
    if (!hostDetailEl) return;
    if (!selectedHostKey) {
      hostDetailEl.innerHTML = `<div class="host-detail-empty muted">wybierz host, aby zobaczyć szczegóły</div>`;
      return;
    }
    const detail = detailFor(selectedHostKey);
    const payload = currentHostsPayload();
    const host = detail || (payload && payload.hosts.find((h) => h.key === selectedHostKey));
    if (!host) {
      hostDetailEl.innerHTML = `<div class="host-detail-empty muted">host zniknął z logów</div>`;
      return;
    }
    const incidents = (detail && detail.incidents) || host.incidents || [];
    const occ = occupancyOf(host);
    // The full probe list comes from GET /api/hosts; the compact view has none.
    const probes = (detail && detail.probes) || null;
    const incRows = incidents.length
      ? incidents.slice(-12).reverse().map((inc) => {
        const open = inc.status === "open";
        return `<div class="inc ${open ? "open" : ""}">
          <div><b>${open ? "AWARIA" : "zakończona"}</b> — ${esc(shortTs(inc.started_ts))} → ${open ? "teraz" : esc(shortTs(inc.ended_ts))}</div>
          <div>${inc.duration_ms != null ? esc(fmtDuration(inc.duration_ms)) : ""} · ${esc(inc.reason || "-")}</div>
        </div>`;
      }).join("")
      : `<div class="muted">brak awarii</div>`;
    let probeRows = `<div class="muted">brak próbek — monitor jeszcze nie zgłosił wyniku dla tego hosta</div>`;
    if (probes && probes.length) {
      probeRows = probes.slice(-15).reverse().map((pr) => {
        const cls = pr.outcome === "failed" ? "f" : (pr.outcome === "unchanged" ? "u" : "");
        const label = pr.outcome === "ok" ? "ok" : pr.outcome === "failed" ? "FAIL" : "unch";
        return `<div class="probe-line ${cls}"><span class="ts">${esc(shortTs(pr.ts))}</span><span>${esc(label)}</span><span>${esc(pr.reason || "")}</span></div>`;
      }).join("");
    }
    hostDetailEl.innerHTML = `
      <h3>${esc(host.label)}</h3>
      <div class="kv-row"><span class="k">status</span><span>${statusPill(host.effective_status || host.status, host.stale)}</span></div>
      <div class="kv-row"><span class="k">model</span><span>${esc(host.model || "-")}</span></div>
      <div class="kv-row"><span class="k">engine</span><span>${esc(host.engine || "-")}</span></div>
      <div class="kv-row"><span class="k">config id</span><span>${esc(host.config_id || "-")}</span></div>
      <div class="kv-row"><span class="k">host</span><span>${esc(host.host_url || "-")}</span></div>
      <div class="kv-row"><span class="k">dostępność</span><span>${fmtPct(host.availability_pct)}</span></div>
      <div class="kv-row"><span class="k">ok / fail</span><span>${host.ok_count} / ${host.failed_count}</span></div>
      <div class="kv-row"><span class="k">unch / warn</span><span>${host.unchanged_count} / ${host.unavailable_count}</span></div>
      <div class="kv-row"><span class="k">cadencja</span><span>${fmtInterval(host.probe_interval_s)}</span></div>
      ${host.conn_resets || host.conn_opens ? `<div class="kv-row" title="urllib3 trzyma pulę połączeń do tego hosta. Martwe bywają zerwane i zastępowane, zanim router wyśle na nie zapytanie — więc tyle razy pool musiał się przebudować."><span class="k">pula</span><span>${fmtCount(host.conn_resets)} martwych · ${fmtCount(host.conn_opens)} nowych${host.conn_last_ts ? ` · ostatnio ${esc(shortTs(host.conn_last_ts))}` : ""}</span></div>` : ""}
      <div class="kv-row"><span class="k">first seen</span><span>${esc(shortTs(host.first_seen_ts))}</span></div>
      <div class="kv-row"><span class="k">last seen</span><span>${esc(shortTs(host.last_seen_ts))}</span></div>
      ${occ ? `<div class="kv-row" title="${esc(occ[1])}"><span class="k">keep-alive</span><span>${esc(occ[0])} — ${esc(host.keep_alive.requested_model || "")}</span></div>` : ""}
      <div class="section"><h3>awarie (${incidents.length})</h3>${incRows}</div>
      <div class="section"><h3>ostatnie próbki</h3>${probeRows}</div>
    `;
  }

  function refreshHostDetail(force) {
    if (!selectedHostKey) return;
    const now = Date.now();
    if (!force && now - lastDetailFetch < 2000) return;
    lastDetailFetch = now;
    fetch("/api/hosts", { cache: "no-store" })
      .then((r) => (r.ok ? r.json() : null))
      .then((body) => {
        if (!body) { renderHostDetail(); return; }
        const found = (body.hosts || []).find((h) => h.key === selectedHostKey);
        hostDetailKey = found ? selectedHostKey : null;
        hostDetail = found || null;
        renderHostDetail();
      })
      .catch(() => renderHostDetail());
  }

  // ------------------------------------------------------- the request ledger
  // One row per request the router announced. A request is opened by its
  // ``[POST]`` and closed by its reply, and the decision, the backend and the
  // status all land in between -- so the stream carries the same seq more than
  // once and the map holds whatever was said about it last.
  const REQ_SLOW_MS = 1000;

  function mergeRequests(incoming) {
    for (const row of incoming || []) {
      const held = clientRequests.get(row.seq);
      if (held) Object.assign(held, row);
      else clientRequests.set(row.seq, row);
    }
  }

  function dashIf(value) {
    return value && value !== "-" ? esc(value) : `<span class="muted">—</span>`;
  }

  // A GET is answered by the router itself, so no upstream ever replies to it:
  // it stays "open" forever unless it is told apart from a request that is
  // genuinely still in flight.
  function isGet(row) {
    return String(row.endpoint || "").startsWith("GET");
  }

  // And the router says so itself: `endpoint_i: {}` is a request logged with no
  // body at all, which is what a GET looks like from in there. It is the reason
  // such a row has no host, no stream and no reply -- not an unfinished request.
  function isUnansweredByDesign(row) {
    return isGet(row) || !!row.no_body;
  }

  function requestRowHtml(row, peak) {
    const quiet = isUnansweredByDesign(row);
    const tip = [
      `request routera ${row.request_id || "-"}`,
      row.endpoint && row.endpoint !== "-" ? row.endpoint : "",
      row.model && row.model !== "-" ? `model ${row.model}` : "",
      row.stream ? "strumień" : "",
      row.no_body ? "pusty body — router zalogował `{}`" : "",
      row.config_id && row.config_id !== "-" ? `config ${row.config_id}` : "",
      row.engine && row.engine !== "-" ? `engine ${row.engine}` : "",
      row.error_type && row.error_type !== "-" ? `${row.error_type}: ${row.error_message}` : "",
    ].filter(Boolean).join(" · ");
    const announced = row.endpoint && row.endpoint !== "-"
      ? esc(row.endpoint)
      : `<span class="muted">bez ogłoszenia</span>`;
    const mode = row.mode
      ? `<span class="badge ${modeClass(row.mode)}">${esc(row.mode)}</span>`
      : `<span class="muted">—</span>`;
    // The config id reads ``family:variant:port``. The host column already
    // carries the port, so the row shows the variant -- the part that says
    // which config actually served the request -- and the tooltip the whole id.
    const parts = String(row.config_id || "").split(":");
    const config = parts.length >= 2 && parts[0] !== ""
      ? esc(parts.slice(1).join(":").replace(/:\d+$/, ""))
      : dashIf(row.config_id);
    const status = row.status != null
      ? `<span class="kv"><span class="v ${row.status >= 400 ? "err" : ""}">${esc(row.status)}</span></span>`
      : quiet
        // The router serves a GET itself, so there is no upstream to log a reply
        // for and nothing will ever close this row.
        ? `<span class="muted" title="${
            isGet(row)
              ? "GET serwuje router sam — żaden upstream nie odpowiada, więc nie ma reply"
              : "router zalogował pusty body `{}` — nic więcej o tym requeście nie napisał"
          }">brak reply</span>`
        : `<span class="muted">otwarty</span>`;
    let dur = `<span class="muted">—</span>`;
    if (row.duration_ms != null) {
      const width = peak > 0 ? Math.max(3, Math.round((row.duration_ms / peak) * 100)) : 3;
      const bar = row.status != null && row.status >= 400
        ? "bad"
        : (row.duration_ms >= REQ_SLOW_MS ? "slow" : "");
      dur = `<span class="req-dur"><span class="req-dur-bar ${bar}">`
        + `<i style="width:${width}%"></i></span><span>${fmtMs(row.duration_ms)}</span></span>`;
    }
    const reqId = row.request_id
      ? `<span class="mono">${esc(row.request_id.slice(0, 8))}</span>`
      : `<span class="muted">—</span>`;
    return `<tr class="${row.status == null && !quiet ? "open" : ""}" title="${esc(tip)}">`
      + `<td class="seq">${esc(row.seq)}</td>`
      + `<td>${esc(shortTs(row.ts))}</td>`
      + `<td>${announced}</td>`
      + `<td>${mode}</td>`
      + `<td class="host-cell">${dashIf(String(row.host || "-").replace(/^https?:\/\//, ""))}</td>`
      + `<td class="mono">${config}</td>`
      + `<td>${status}</td>`
      + `<td class="dur-cell">${dur}</td>`
      + `<td class="req-cell">${reqId}</td>`
      + `</tr>`;
  }

  function renderRequestLedger() {
    if (!reqLedgerEl) return;
    const rows = [...clientRequests.values()].sort((a, b) => a.seq - b.seq);
    // Newest on top: the panel is read while the router is still working.
    const shown = rows.slice(-MAX_REQUEST_ROWS).reverse();
    const peak = rows.reduce((max, row) => Math.max(max, row.duration_ms || 0), 0);
    const routed = rows.filter((row) => row.host && row.host !== "-");
    const answered = rows.filter((row) => row.status != null);
    const errors = answered.filter((row) => row.status >= 400);
    const gets = rows.filter(isGet);
    // "bez reply" counts the rows that could have been closed and were not. A row
    // the router answers itself cannot be: it either is a GET or was logged as an
    // empty body, and both are counted apart instead of reading as thirty-one
    // requests still in flight.
    const silent = rows.filter((row) => row.status == null && !isUnansweredByDesign(row)).length;
    const streamed = rows.filter((row) => row.stream).length;
    const bodyless = rows.filter((row) => row.no_body).length;
    const chips = [
      ["ogłoszone", rows.length, ""],
      ["skierowane", routed.length, ""],
      ["z reply", answered.length, ""],
      ["bez reply", silent, silent ? "warn" : ""],
      ["błędy", errors.length, errors.length ? "bad" : ""],
      ["GET", gets.length, ""],
      ["strumień", streamed, ""],
      ["puste body", bodyless, ""],
    ];
    reqChipsEl.innerHTML = chips.map(([label, value, cls]) =>
      `<span class="req-chip ${cls}"><b>${esc(String(value))}</b> ${esc(label)}</span>`).join("");
    reqLedgerNoteEl.textContent = shown.length < rows.length
      ? `ostatnie ${shown.length} z ${rows.length}`
      : `${rows.length} requestów`;
    reqLedgerEl.innerHTML = shown.length
      ? shown.map((row) => requestRowHtml(row, peak)).join("")
      : `<tr><td colspan="9" class="muted">czekam na requesty…</td></tr>`;
  }

  function renderLiveMonitor() {
    renderRequestLedger();
    const payload = currentHostsPayload();
    if (payload && payload.hosts) renderMonitorHeader(payload);
    if (!payload) {
      modelGridEl.innerHTML = `<div class="muted" style="padding:4px 2px">czekam na dane…</div>`;
      hostGridEl.innerHTML = `<div class="muted" style="padding:4px 2px">czekam na dane…</div>`;
      return;
    }
    renderModelCards(payload.models || [], payload.totals || {});
    renderHostCards(payload.hosts || []);
    renderHostDetail();
    if (selectedHostKey && !hostDetail) refreshHostDetail(true);
  }

  hostGridEl.addEventListener("click", (e) => {
    const card = e.target.closest(".host-card");
    if (!card) return;
    const key = card.dataset.hostKey;
    const toggle = selectedHostKey === key;
    selectedHostKey = toggle ? null : key;
    hostDetail = null; hostDetailKey = null;
    hostGridEl.querySelectorAll(".host-card").forEach((el) => {
      el.classList.toggle("selected", el.dataset.hostKey === selectedHostKey);
    });
    if (selectedHostKey) refreshHostDetail(true);
    renderHostDetail();
  });

  if (monitorDetailToggle) {
    monitorDetailToggle.addEventListener("change", () => {
      hostDetailEl.style.display = monitorDetailToggle.checked ? "" : "none";
    });
  }

  // ================================================================= knowledge
  // agentic_knowledge tab. Compact counters arrive with every snapshot/delta;
  // the recent-line feeds (knowledge events, failures, maintenance) are pulled
  // from GET /api/knowledge only while the tab is on screen.
  const KNOWLEDGE_FETCH_MS = 2500;
  let knowledgeViewDirty = false;
  let knowledgeDetail = null;
  let lastKnowledgeFetch = 0;

  const KN_FAILURE_KINDS = new Set([
    "failure", "parse_failed", "search_failed", "reask_failed", "index_drop",
    "upload_failed", "entry_failed", "worker_read_failed", "publish_incomplete",
  ]);
  const KN_LEVEL_ORDER = { error: 0, warn: 1, info: 2, debug: 3 };

  function statTile(label, value, cls) {
    return `<div class="stat-tile ${cls || ""}"><div class="stat-value">${esc(String(value))}</div>`
      + `<div class="stat-label">${esc(label)}</div></div>`;
  }

  function chipRow(pairs) {
    const items = pairs.filter((item) => item && item[1] !== null && item[1] !== undefined && item[1] !== "");
    if (!items.length) return `<div class="muted" style="font-size:11px">—</div>`;
    return `<div class="chip-row">` + items.map(([label, value, cls]) =>
      `<span class="chip ${cls || ""}"><b>${esc(String(value))}</b> ${esc(label)}</span>`).join("") + `</div>`;
  }

  function wiringChips(summary) {
    const parts = String(summary || "").split(/,\s(?=\w+=)/).filter(Boolean);
    if (!parts.length) return "";
    return `<div class="chip-row">` + parts.map((part) => {
      const idx = part.indexOf("=");
      const key = idx > 0 ? part.slice(0, idx) : part;
      const value = idx > 0 ? part.slice(idx + 1) : "";
      const bad = /OFF|NOT configured|False/i.test(value);
      const good = /True|configured|on\b/i.test(value) && !bad;
      return `<span class="chip ${bad ? "chip-bad" : good ? "chip-good" : ""}" title="${esc(part)}">`
        + `<span class="chip-k">${esc(key)}</span> ${esc(value)}</span>`;
    }).join("") + `</div>`;
  }

  function renderKnowledgeWiring(knowledge) {
    if (!knWiringEl) return;
    const wiring = knowledge && knowledge.wiring;
    if (wiring) {
      knWiringEl.innerHTML = wiringChips(wiring.summary)
        + `<div class="muted" style="font-size:11px;margin-top:6px">${esc(shortTs(wiring.ts))}</div>`;
      return;
    }
    // The plugin never spoke: a log can cover a whole run without one line from
    // it. The router still says what it wired on the way up, and that is worth
    // more than "brak linii".
    const boot = (knowledge && knowledge.bootstrap) || {};
    const chips = [];
    for (const plugin of boot.pipeline || []) {
      chips.push(["potok", plugin, "chip-good"]);
    }
    for (const item of boot.registered || []) {
      chips.push([item.name, item.instance, ""]);
    }
    if (boot.index) {
      chips.push(["indeks", `${boot.index.targets} celu / ${boot.index.embeddings} embeddingów`, ""]);
    }
    if (boot.embedding_model) {
      chips.push(["embedding", boot.embedding_model.split("/").pop(),
        boot.embedding_loaded ? "chip-good" : "chip-warn"]);
    }
    if (boot.embedding_prompts) {
      chips.push(["prompty", boot.embedding_prompts, ""]);
    }
    if (boot.faiss) {
      chips.push(["faiss", boot.faiss, ""]);
    }
    if (boot.semantic_disabled) {
      chips.push(["semantyka", `off — ${boot.semantic_disabled}`, "chip-warn"]);
    }
    if (!chips.length) {
      knWiringEl.innerHTML = `<div class="muted" style="padding:4px 2px">brak linii `
        + `<span class="mono">agentic knowledge wired</span> — plugin nie byl zaladowany `
        + `lub log nie obejmuje startu procesu</div>`;
      return;
    }
    const when = boot.pipeline_ts || (boot.registered[0] || {}).ts || (boot.index || {}).ts || "";
    const repeats = boot.pipeline_lines > 1
      ? `<div class="muted" style="font-size:11px;margin-top:6px">linie potoku router powtarza ${esc(boot.pipeline_lines)}× — raz na rejestrowany handler</div>`
      : "";
    knWiringEl.innerHTML = `<div class="muted" style="font-size:11px;margin-bottom:6px">plugin agentic knowledge nie zalogował niczego — poniżej to, co router sam podpiął przy starcie</div>`
      + `<div class="chip-row">` + chips.map(([key, value, cls]) =>
        `<span class="chip ${cls}" title="${esc(key)}"><span class="chip-k">${esc(key)}</span> ${esc(value)}</span>`,
      ).join("") + `</div>`
      + (when ? `<div class="muted" style="font-size:11px;margin-top:6px">${esc(shortTs(when))}</div>` : "")
      + repeats;
  }

  // Why the tab reads zero. The plugin logs nothing at all in a log that covers
  // a whole run without it, so those zeros are not a measurement -- but the
  // router does say what it wired on the way up, and one of those lines is a
  // classifier that never came up. Without it there is no index, nothing to
  // search and nothing for the routing memory to learn from.
  function knowledgeSilence(knowledge) {
    const boot = (knowledge && knowledge.bootstrap) || {};
    const plugin = (knowledge && knowledge.plugin) || {};
    const spoke = (knowledge && knowledge.wiring)
      || plugin.requests || plugin.mined_events || plugin.mined_lines;
    if (spoke) return "";
    const mono = (text) => `<span class="mono">${esc(text)}</span>`;
    const bits = [];
    if (boot.semantic_disabled) {
      bits.push(`klasyfikator semantyczny wyłączony: ${mono(boot.semantic_disabled)}`);
    }
    if (!boot.index) bits.push(`żadnego ${mono("Index built:")} w logu`);
    if (!boot.embedding_loaded) {
      bits.push(`${mono("Embedding model loaded successfully.")} nic nie potwierdziło`);
    }
    return bits.join(" · ");
  }

  function renderKnowledgeMining(knowledge) {
    if (!knMiningEl) return;
    const plugin = (knowledge && knowledge.plugin) || {};
    const kinds = plugin.kinds || {};
    const silence = knowledgeSilence(knowledge);
    const kindPairs = Object.entries(kinds).filter(([, n]) => n > 0);
    const publish = plugin.publish || {};
    knMiningEl.innerHTML = `
      <div class="stat-row">
        ${statTile("requesty", plugin.requests || 0)}
        ${statTile("wydobyte", plugin.mined_events || 0, plugin.mined_events ? "ok" : "")}
        ${statTile("linie mining", plugin.mined_lines || 0)}
        ${statTile("parse fail", plugin.parse_failures || 0, plugin.parse_failures ? "bad" : "")}
      </div>
      ${silence ? `<div class="kn-silence">${silence}</div>` : ""}
      <div class="section-label">rodzaje dokumentow</div>
      ${kindPairs.length ? `<div class="chip-row">` + kindPairs.map(([kind, n]) =>
        `<span class="chip chip-good"><b>${n}</b> ${esc(kind)}</span>`).join("") + `</div>`
        : `<div class="muted" style="font-size:11px">nic nie wydobedo (mining nie zwrocil zaden dokument)</div>`}
      <div class="section-label">publikacja / zapis</div>
      ${chipRow([
        ["published", publish.published, publish.published ? "chip-good" : ""],
        ["dedup", publish.deduplicated, ""],
        ["failed", publish.failed, publish.failed ? "chip-bad" : ""],
        ["write skipped", plugin.write_skips, plugin.write_skips ? "chip-warn" : ""],
        ["budget skips", plugin.budget_skips, plugin.budget_skips ? "chip-warn" : ""],
      ])}
    `;
  }

  function renderKnowledgeSearch(knowledge) {
    if (!knSearchEl) return;
    const searches = (knowledge && knowledge.searches) || {};
    const asked = searches.asked || 0;
    const answered = searches.answered || 0;
    const failed = searches.failed || 0;
    const measured = answered + failed;
    const msTotal = knowledge ? knowledge.search_ms_total || 0 : 0;
    knSearchEl.innerHTML = `
      <div class="stat-row">
        ${statTile("answered", answered, answered ? "ok" : "")}
        ${statTile("memo", searches.memo || 0)}
        ${statTile("puste", searches.empty || 0)}
        ${statTile("failed", failed, failed ? "bad" : "")}
      </div>
      ${chipRow([
        ["asked", asked, ""],
        ["hits lacznie", knowledge ? knowledge.search_hits_total || 0 : 0, ""],
        ["sredni czas", measured ? `${(msTotal / measured).toFixed(0)} ms` : "—", ""],
        ["re-ask rerank", searches.reask_rerank || 0, ""],
      ])}
      <div class="muted" style="font-size:11px;margin-top:6px">
        memo = odpowiedz z pamieci procesu (silnik nie pytany); puste = kolekcja jeszcze pusta
      </div>
    `;
  }

  function renderKnowledgeWorker(knowledge) {
    if (!knWorkerEl) return;
    const worker = (knowledge && knowledge.worker) || {};
    const state = worker.state || "unknown";
    const pending = worker.pending;
    knWorkerEl.innerHTML = `
      <div class="kv-row"><span class="k">stan</span>
        <span>${statusPill(state === "running" ? "up" : state === "stopped" ? "down" : "unknown", false)}
        <span class="muted" style="font-size:11px">${esc(worker.last_idle_ts ? shortTs(worker.last_idle_ts) : "")}</span></span></div>
      <div class="kv-row"><span class="k">group</span><span class="mono">${esc(worker.group || "—")}</span></div>
      <div class="kv-row"><span class="k">consumer</span><span class="mono">${esc(worker.consumer || "—")}</span></div>
      <div class="kv-row"><span class="k">stream</span><span class="mono">${esc(worker.stream || "—")}</span></div>
      <div class="stat-row">
        ${statTile("indexed", worker.indexed || 0, worker.indexed ? "ok" : "")}
        ${statTile("dropped", worker.dropped || 0, worker.dropped ? "bad" : "")}
        ${statTile("pending", pending == null ? "—" : pending, pending ? "warn" : "")}
        ${statTile("batches", worker.batches || 0)}
      </div>
      ${chipRow([
        ["najstarszy (s)", worker.oldest_age_s == null ? "—" : worker.oldest_age_s, ""],
        ["sredni batch", worker.avg_batch_s == null ? "—" : `${worker.avg_batch_s}s`, ""],
        ["wejscia", worker.entry_seen || 0, ""],
        ["pominiete (wersja)", worker.entry_skipped || 0, ""],
        ["index retry", worker.index_retries || 0, worker.index_retries ? "chip-warn" : ""],
        ["index dropped", worker.index_drops || 0, worker.index_drops ? "chip-bad" : ""],
        ["upload failed", worker.uploads_failed || 0, worker.uploads_failed ? "chip-bad" : ""],
      ])}
      <div class="muted" style="font-size:11px;margin-top:6px">
        worker = osobny proces (llm-router-agentic-kb-worker); "unknown" = jego logi nie trafia do tego pliku
      </div>
    `;
  }

  function renderKnowledgeScopes(knowledge) {
    if (!knScopesEl) return;
    const scopes = (knowledge && knowledge.scopes) || [];
    const collections = (knowledge && knowledge.collections) || [];
    if (!scopes.length && !collections.length) {
      knScopesEl.innerHTML = `<div class="muted" style="padding:4px 2px">brak scope'ow ani kolekcji w logach</div>`;
      return;
    }
    const scopeRows = scopes.map((scope) => `
      <tr>
        <td class="mono" title="${esc(scope.scope)}">${esc(scope.scope)}</td>
        <td class="num">${scope.requests}</td>
        <td class="num">${scope.mined_events}</td>
        <td>${esc(Object.entries(scope.kinds || {}).map(([k, n]) => `${k}:${n}`).join(" ") || "—")}</td>
      </tr>`).join("");
    const colRows = collections.map((col) => `
      <tr>
        <td class="mono" title="${esc(col.collection)}">${esc(col.collection)}</td>
        <td class="num">${col.asked}</td>
        <td class="num">${col.answered}</td>
        <td class="num">${col.memo}</td>
        <td class="num ${col.failed ? "txt-bad" : ""}">${col.failed}</td>
        <td class="num">${col.hits}</td>
        <td class="num">${col.avg_ms == null ? "—" : `${col.avg_ms} ms`}</td>
      </tr>`).join("");
    knScopesEl.innerHTML = `
      ${scopeRows ? `<div class="section-label">repozytoria (scope)</div>
      <table class="mini-table"><thead><tr><th>scope</th><th>req</th><th>mined</th><th>rodzaje</th></tr></thead>
      <tbody>${scopeRows}</tbody></table>` : ""}
      ${colRows ? `<div class="section-label">kolekcje silnika</div>
      <table class="mini-table"><thead><tr><th>kolekcja</th><th>asked</th><th>ans</th><th>memo</th><th>fail</th><th>hits</th><th>sredni</th></tr></thead>
      <tbody>${colRows}</tbody></table>` : ""}
    `;
  }

  function knowledgeFeedItems(knowledge) {
    const detail = knowledgeDetail || {};
    const source = (detail.recent && detail.recent.length ? detail.recent
      : (knowledge && knowledge.recent) || []).slice();
    const failuresOnly = knFailuresOnly ? knFailuresOnly.checked : false;
    const items = failuresOnly
      ? source.filter((item) => KN_FAILURE_KINDS.has(item.kind) || item.level === "error" || item.level === "warn")
      : source;
    return items.sort((a, b) => (a.ts < b.ts ? 1 : a.ts > b.ts ? -1 : 0));
  }

  function renderKnowledgeFeed(knowledge) {
    if (!knFeedEl) return;
    const items = knowledgeFeedItems(knowledge);
    if (!items.length) {
      knFeedEl.innerHTML = `<div class="muted" style="padding:4px 2px">brak linii warstwy wiedzy w tym logu</div>`;
      if (knFeedNoteEl) knFeedNoteEl.textContent = "";
      return;
    }
    knFeedEl.innerHTML = items.slice(0, 300).map((item) => `
      <div class="feed-row lv-${esc(item.level || "info")}">
        <span class="feed-ts">${esc(shortTs(item.ts))}</span>
        <span class="feed-kind">${esc(item.kind)}</span>
        <span class="feed-msg">${esc(item.message || "")}</span>
      </div>`).join("");
    if (knFeedNoteEl) {
      const totals = (knowledge && knowledge.totals) || {};
      knFeedNoteEl.textContent = `${items.length} linii`
        + (totals.failures ? ` · ${totals.failures} bledow` : "")
        + (knowledgeDetail ? "" : " (podsumowanie)");
    }
  }

  function renderKnowledgeView() {
    const knowledge = (lastState && lastState.knowledge) || null;
    renderKnowledgeWiring(knowledge);
    renderKnowledgeMining(knowledge);
    renderKnowledgeSearch(knowledge);
    renderKnowledgeWorker(knowledge);
    renderKnowledgeScopes(knowledge);
    renderKnowledgeFeed(knowledge);
  }

  function refreshKnowledgeDetail(force) {
    if (activeTab !== "agentic_knowledge") return;
    const now = Date.now();
    if (!force && now - lastKnowledgeFetch < KNOWLEDGE_FETCH_MS) return;
    lastKnowledgeFetch = now;
    fetch("/api/knowledge", { cache: "no-store" })
      .then((r) => (r.ok ? r.json() : null))
      .then((body) => {
        if (!body) return;
        knowledgeDetail = body;
        renderKnowledgeFeed((lastState && lastState.knowledge) || body);
      })
      .catch(() => { /* keep the compact view */ });
  }

  if (knFailuresOnly) knFailuresOnly.addEventListener("change", () => renderKnowledgeFeed((lastState && lastState.knowledge) || null));

  // =============================================================== diagnostics
  // diagnostics tab: everything the router logs about itself going wrong.
  const DIAG_FETCH_MS = 2500;
  // What the router says about the machine it landed on, as `what` -> label and
  // chip colour. None of these lines is about a request, and every one of them
  // is written once per boot -- which is exactly why a feed of incidents misses
  // them: the config is accepted without being checked, the embedding model was
  // built by a newer library than the one loading it, the vector index has no
  // instruction set, and the Redis the load balancer keeps its slots in does
  // not resolve.
  const DIAG_ENV_FACTS = [
    ["config_schema", "schema configu", "chip-warn"],
    ["st_version", "sentence-transformers", "chip-warn"],
    ["st_model", "model embeddingów", ""],
    ["faiss", "faiss", ""],
    ["metrics", "metryki", ""],
    ["redis_connect", "redis", "chip-bad"],
  ];
  let diagnosticsViewDirty = false;
  let diagnosticsDetail = null;
  let lastDiagnosticsFetch = 0;

  function levelPill(level) {
    const cls = level === "error" ? "st-down" : level === "warn" ? "st-warn" : "st-unknown";
    const label = level === "warn" ? "warn" : (level || "info");
    return `<span class="status-pill ${cls}">${esc(label)}</span>`;
  }

  function renderDiagSubsystems(diagnostics) {
    if (!diagSubsystemsEl) return;
    const items = (diagnostics && diagnostics.subsystems) || [];
    if (!items.length) {
      diagSubsystemsEl.innerHTML = `<div class="muted" style="padding:4px 2px">brak zdarzen diagnostycznych w tym logu</div>`;
      return;
    }
    diagSubsystemsEl.innerHTML = items.map((item) => {
      const last = item.last || {};
      const kinds = Object.entries(item.kinds || {}).sort((a, b) => b[1] - a[1]);
      return `
        <article class="diag-card ${item.error ? "has-error" : item.warn ? "has-warn" : ""}">
          <div class="diag-card-head">
            <div class="diag-title">${esc(item.title)}</div>
            <div class="diag-count">${item.count}</div>
          </div>
          <div class="chip-row">
            ${item.error ? `<span class="chip chip-bad"><b>${item.error}</b> error</span>` : ""}
            ${item.warn ? `<span class="chip chip-warn"><b>${item.warn}</b> warn</span>` : ""}
            ${kinds.map(([kind, n]) => `<span class="chip"><b>${n}</b> ${esc(kind)}</span>`).join("")}
          </div>
          ${last.message ? `<div class="diag-last" title="${esc(last.message)}">
            <span class="muted">${esc(shortTs(last.ts))}</span> ${esc(last.message)}</div>` : ""}
        </article>`;
    }).join("");
  }

  function renderDiagServices(diagnostics) {
    if (!diagServicesEl) return;
    const services = (diagnostics && diagnostics.services) || {};
    const hosts = services.hosts || [];
    const thread = services.thread || "unknown";
    const threadNote = thread === "started" ? "monitor wlaczony"
      : thread === "stopped" ? "monitor zatrzymany" : "brak linii startu monitora";
    if (!hosts.length) {
      diagServicesEl.innerHTML = `<div class="muted" style="padding:4px 2px">
        ${threadNote} — hosty guardraili/maskerow nie byly sondowane (lub log nie ma linii <span class="mono">services-monitor.status</span>)</div>`;
      return;
    }
    diagServicesEl.innerHTML = `<div class="muted" style="font-size:11px;margin-bottom:6px">${esc(threadNote)}</div>`
      + hosts.map((host) => `
        <div class="diag-host">
          <div class="diag-host-head">
            <span class="mono diag-host-name" title="${esc(host.host)}">${esc(host.host)}</span>
            ${statusPill(host.status, false)}
          </div>
          ${chipRow([
            ["dostepnosc", fmtPct(host.availability_pct), ""],
            ["ok", host.available, host.available ? "chip-good" : ""],
            ["unreachable", host.unreachable, host.unreachable ? "chip-bad" : ""],
            ["sondy", host.probes, ""],
          ])}
          ${host.last_error ? `<div class="diag-last txt-bad" title="${esc(host.last_error)}">${esc(host.last_error)}</div>` : ""}
        </div>`).join("");
  }

  function renderDiagStartup(diagnostics) {
    if (!diagStartupEl) return;
    const lb = (diagnostics && diagnostics.load_balancing) || {};
    const auth = (diagnostics && diagnostics.auth) || {};
    const keepAlive = (diagnostics && diagnostics.keep_alive) || {};
    const config = (diagnostics && diagnostics.config) || {};
    const startup = (diagnostics && diagnostics.startup) || [];
    // The router's own account of coming up: how many times it started, whether
    // one of those starts died, and whether the semantic classifier -- the one
    // the routing memory learns from -- ever loaded.
    const byWhat = {};
    for (const item of startup) byWhat[item.what] = item;
    // The line that says a boot failed and the lines that say where: they carry
    // the same timestamp, so the row can name the exception and point down.
    const tracebacks = ((diagnostics && diagnostics.tracebacks) || {}).items || [];
    const tracebackByTs = {};
    for (const tb of tracebacks) if (tb.ts) tracebackByTs[tb.ts] = tb;
    const bootChips = [
      byWhat.boot ? ["rozruchy", byWhat.boot.count, ""] : null,
      byWhat.start_failed ? ["nie wystartował", byWhat.start_failed.count, "chip-bad"] : null,
      byWhat.redis ? ["bufory Redis", byWhat.redis.count, "chip-bad"] : null,
      byWhat.redis_connect ? ["redis connect", byWhat.redis_connect.count, "chip-bad"] : null,
      byWhat.semantic_disabled
        ? ["semantyka", byWhat.semantic_disabled.text || "off", "chip-warn"]
        : null,
    ].filter(Boolean);
    const envRows = DIAG_ENV_FACTS
      .filter(([what]) => byWhat[what])
      .map(([what, label, cls]) => {
        const item = byWhat[what];
        return `<div class="kv-row"><span class="k">${esc(label)}</span>`
          + `<span class="chip ${cls}" title="${esc(item.text)}">${esc(item.text)}`
          + `${item.count > 1 ? ` ×${item.count}` : ""}</span></div>`;
      });
    diagStartupEl.innerHTML = `
      <div class="section-label">konfiguracja</div>
      ${config.version ? `<div class="kv-row"><span class="k">wersja</span><span class="mono">${esc(config.version)}</span></div>` : ""}
      <div class="kv-row"><span class="k">trigger</span><span class="mono">${esc(config.trigger_model || "—")}</span></div>
      <div class="kv-row"><span class="k">tryb fallback</span><span class="mono">${esc(config.fallback_mode || "—")}</span></div>
      ${config.pipeline && config.pipeline.length
        ? `<div class="kv-row"><span class="k">potok</span><span class="mono">${config.pipeline.map((name) => esc(name)).join(", ")}</span></div>`
        : ""}
      ${config.index ? `<div class="kv-row"><span class="k">indeks</span><span>${esc(config.index.targets)} cel / ${esc(config.index.embeddings)} embeddingów</span></div>` : ""}
      ${config.embedding_model ? `<div class="kv-row"><span class="k">embedding</span><span class="mono" title="${esc(config.embedding_model)}">${esc(config.embedding_model.split("/").pop())}</span></div>` : ""}
      ${config.gunicorn ? `<div class="kv-row"><span class="k">gunicorn</span><span class="mono">${esc(config.gunicorn)}</span></div>` : ""}
      ${config.verbose ? `<div class="kv-row" title="${esc(config.verbose)}"><span class="k">verbose</span><span class="chip chip-warn">ON — surowe parametry requestów lądują w logu</span></div>` : ""}
      <div class="kv-row"><span class="k">strategia LB</span><span class="mono">${esc(lb.strategy || "—")}</span></div>
      ${chipRow(Object.entries(lb.slot_warnings || {}).map(([kind, n]) =>
        [kind, n, kind === "lb_strategy" || kind === "lb_redis_keys" ? "" : "chip-warn"]))}
      <div class="section-label">środowisko</div>
      ${envRows.length ? envRows.join("")
        : `<div class="muted" style="font-size:11px">log nie mówi nic o środowisku — zaczyna się później niż start routera</div>`}
      <div class="section-label">auth</div>
      ${chipRow([
        ["ok", auth.ok, ""],
        ["invalid key", auth.invalid_key, auth.invalid_key ? "chip-bad" : ""],
        ["denied", auth.denied, auth.denied ? "chip-bad" : ""],
        ["query string", auth.query_string, auth.query_string ? "chip-warn" : ""],
      ])}
      <div class="section-label">keep-alive</div>
      ${chipRow([
        ["sent", keepAlive.sent, ""],
        ["request failed", keepAlive.request_failed, keepAlive.request_failed ? "chip-bad" : ""],
        ["brak providera", keepAlive.provider_not_found, keepAlive.provider_not_found ? "chip-bad" : ""],
        ["zly api_type", keepAlive.unsupported_api_type, keepAlive.unsupported_api_type ? "chip-warn" : ""],
        ["monitor", keepAlive.monitor_started, ""],
      ])}
      <div class="section-label">start serwera</div>
      ${bootChips.length ? chipRow(bootChips) : ""}
      ${startup.length ? startup.map((item) => {
        const tb = tracebackByTs[item.ts];
        const raised = tb ? ((tb.exception || {}).class || (tb.exception || {}).detail || "") : "";
        return `
        <div class="feed-row lv-info">
          <span class="feed-ts">${esc(shortTs(item.ts))}</span>
          <span class="feed-kind">${esc(item.what)}${item.count > 1 ? ` ×${item.count}` : ""}</span>
          <span class="feed-msg">${esc(item.text)}</span>
          ${raised ? `<span class="chip chip-bad" title="traceback poniżej">→ ${esc(raised)}</span>` : ""}
        </div>`;
      }).join("")
        : `<div class="muted" style="font-size:11px">brak linii startu (log zaczyna sie pozniej)</div>`}
    `;
  }

  // The traceback of a record that raised. The counters above say a boot
  // failed; these lines are the only ones that say where -- which method of the
  // router, against which host, and whether the router's own code is in the
  // stack at all or only the libraries it walked through on the way down.
  const TB_WHERE = { router: "router", lib: "biblioteka", local: "lokalny" };

  function tbWord(count) {
    if (count === 1) return "traceback";
    return count < 5 ? "tracebacks" : "tracebacków";
  }

  function tbFileName(path) {
    const text = String(path || "");
    const cut = text.lastIndexOf("/");
    return cut < 0 ? text : text.slice(cut + 1);
  }

  function tbFrameHtml(frame, index) {
    const where = frame.where || "local";
    return `<div class="tb-frame ${where === "router" ? "own" : ""}">`
      + `<span class="tb-frame-n">${index + 1}</span>`
      + `<span class="tb-frame-where">${esc(TB_WHERE[where] || where)}</span>`
      + `<span class="tb-frame-loc" title="${esc(frame.path)}">`
      + `${esc(tbFileName(frame.path))}:${esc(frame.line)}`
      + (frame.func ? ` <span class="tb-frame-func">${esc(frame.func)}</span>` : "")
      + `</span>`
      + (frame.source ? `<span class="tb-frame-src">${esc(frame.source)}</span>` : "")
      + `</div>`;
  }

  function tbCardHtml(item) {
    const counts = item.frame_counts || {};
    const exception = item.exception || {};
    const causes = item.causes || [];
    const frames = item.frames || [];
    const level = String(item.level || "").toLowerCase();
    return `<article class="tb-card">
      <div class="tb-head">
        <span class="feed-ts">${esc(shortTs(item.ts))}</span>
        ${levelPill(level === "error" ? "error" : level === "warn" ? "warn" : "info")}
        <span class="tb-logger mono">${esc(item.logger || "—")}:${esc(item.line || "—")}</span>
        <span class="tb-msg">${esc(item.message || "")}</span>
      </div>
      <div class="tb-exc ${exception.class ? "" : "plain"}">
        ${exception.class ? `<span class="tb-exc-cls">${esc(exception.class)}</span> ` : ""}${esc(exception.detail || "")}
      </div>
      <div class="chip-row">
        <span class="chip chip-bad"><b>${counts.router || 0}</b> ramek w routerze</span>
        <span class="chip"><b>${counts.total || 0}</b> ramek razem</span>
        ${counts.lib ? `<span class="chip"><b>${counts.lib}</b> w bibliotekach</span>` : ""}
        ${item.chain > 1 ? `<span class="chip chip-warn"><b>${item.chain}</b> łańcuchy</span>` : ""}
        ${causes.length ? `<span class="chip chip-warn" title="${esc((causes[0] || {}).detail || "")}">przyczyna ${esc((causes[0] || {}).class || "?")}</span>` : ""}
        <span class="chip" title="linie logu, które na nie składają"><b>${item.lines || 0}</b> linii</span>
      </div>
      ${frames.length ? `<details class="tb-frames"${counts.router ? " open" : ""}>
        <summary>${counts.total} ramek — ${counts.router} w kodzie routera${item.dropped_frames ? `, ${item.dropped_frames} uciętych` : ""}</summary>
        ${frames.map(tbFrameHtml).join("")}
      </details>` : ""}
      ${(item.notes || []).length ? `<div class="tb-notes">${item.notes.map((note) => esc(note)).join("<br/>")}</div>` : ""}
    </article>`;
  }

  function renderDiagTracebacks(diagnostics) {
    if (!diagTracebacksEl) return;
    // The frames ride with the detailed snapshot only: the delta that arrives
    // twice a second carries the summary, and the tab fetches the rest.
    const source = (diagnosticsDetail && diagnosticsDetail.tracebacks)
      || (diagnostics && diagnostics.tracebacks) || {};
    const items = source.items || [];
    const totals = source.totals || {};
    if (!items.length) {
      diagTracebacksEl.innerHTML = `<div class="muted" style="font-size:11px">żaden record nie zostawił po sobie tracebacku —`
        + ` albo log nie obejmuje startu, albo routing tylko udawał</div>`;
      if (diagTraceNoteEl) diagTraceNoteEl.textContent = "";
      return;
    }
    diagTracebacksEl.innerHTML = items.map(tbCardHtml).join("");
    if (diagTraceNoteEl) {
      diagTraceNoteEl.textContent = `${totals.tracebacks || 0} ${tbWord(totals.tracebacks || 0)}`
        + ` · ${totals.lines || 0} linii logu`
        + ` · ${totals.router_frames || 0}/${totals.frames || 0} ramek w kodzie routera`;
    }
  }

  // The request ledger says which endpoints this log's traffic touched; the
  // registry says which ones the build serves at all. Between them they answer
  // "34 endpoints and two of them were used".
  function trafficEndpoints() {
    const seen = new Set();
    for (const row of clientRequests.values()) {
      const endpoint = String(row.endpoint || "");
      if (!endpoint || endpoint === "-") continue;
      const space = endpoint.indexOf(" ");
      seen.add((space > 0 ? endpoint.slice(space + 1) : endpoint).replace(/^\/+/, ""));
    }
    return seen;
  }

  function renderDiagSurface(diagnostics) {
    if (!diagSurfaceEl) return;
    const registry = (diagnostics && diagnostics.registry) || {};
    const totals = registry.totals || {};
    const endpoints = registry.endpoints || [];
    if (!endpoints.length) {
      diagSurfaceEl.innerHTML = `<div class="muted" style="font-size:11px">brak linii
        <span class="mono">Registered endpoint</span> — log zaczyna się po rejestracji
        albo ten router jej nie loguje</div>`;
      if (diagSurfaceNoteEl) diagSurfaceNoteEl.textContent = "";
      return;
    }
    const seen = trafficEndpoints();
    const used = endpoints.filter((item) => seen.has(String(item.path).replace(/^\/+/, "")));
    diagSurfaceEl.innerHTML = endpoints.map((item) => {
      const path = String(item.path || "");
      const hit = seen.has(path.replace(/^\/+/, ""));
      // A handler that was never instantiated is registered but not built.
      const made = item.instantiated ? "" : " unmade";
      return `<div class="surface-item ${hit ? "seen" : ""}${made}"`
        + ` title="${esc(item.method)} ${esc(path)} · ${esc(item.handler)}`
        + ` · zarejestrowany ×${esc(item.registrations)}`
        + `${item.instantiated ? ` · instancjonowany ×${esc(item.instantiated)}` : " · nie instancjonowany"}">`
        + `<span class="surface-method ${String(item.method).toLowerCase() === "get" ? "get" : ""}">`
        + `${esc(item.method)}</span>`
        + `<span class="surface-path">${esc(path)}</span>`
        + (hit ? `<span class="surface-seen">użity</span>` : "")
        + `<span class="surface-handler" title="${esc(item.handler)}">${esc(item.handler)}</span>`
        + `</div>`;
    }).join("")
      + ((registry.unregistered || []).length
        ? `<div class="surface-item unmade"><span class="surface-method">—</span>`
          + `<span class="surface-path">—</span>`
          + `<span class="surface-handler" title="handler bez endpointu">${esc(registry.unregistered.join(", "))}</span></div>`
        : "");
    if (diagSurfaceNoteEl) {
      // A log holding two living boots registers the same 34 endpoints twice,
      // and that number is the only place the doubling is visible.
      const twice = totals.registrations && totals.registrations !== totals.endpoints
        ? ` · ${totals.registrations} rejestracji`
        : "";
      diagSurfaceNoteEl.textContent = `${totals.endpoints || 0} endpointów`
        + ` · ${totals.get || 0} GET / ${totals.post || 0} POST`
        + ` · ${used.length} widziane w ruchu`
        + twice;
    }
  }

  function renderDiagFeed(diagnostics) {
    if (!diagFeedEl) return;
    const source = diagnosticsDetail && diagnosticsDetail.incidents
      ? diagnosticsDetail.incidents : (diagnostics && diagnostics.incidents) || [];
    const errorsOnly = diagErrorsOnly ? diagErrorsOnly.checked : false;
    const items = errorsOnly ? source.filter((item) => item.level === "error") : source;
    if (!items.length) {
      diagFeedEl.innerHTML = `<div class="muted" style="padding:4px 2px">brak incydentow — log czysty</div>`;
      if (diagFeedNoteEl) diagFeedNoteEl.textContent = "";
      return;
    }
    diagFeedEl.innerHTML = items.slice(0, 300).map((item) => `
      <div class="feed-row lv-${esc(item.level || "info")}">
        <span class="feed-ts">${esc(shortTs(item.ts))}</span>
        ${levelPill(item.level)}
        <span class="feed-kind">${esc(item.subsystem)}/${esc(item.kind)}</span>
        <span class="feed-msg">${esc(item.message || "")}</span>
      </div>`).join("");
    if (diagFeedNoteEl) {
      const totals = (diagnostics && diagnostics.totals) || {};
      diagFeedNoteEl.textContent = `${items.length} shown`
        + ` · ${totals.warn || 0} warn · ${totals.error || 0} error`;
    }
  }

  function renderDiagLines(lines) {
    if (!diagLinesEl) return;
    const view = lines || {};
    const total = view.total || 0;
    if (!total) {
      diagLinesEl.innerHTML = `<div class="muted" style="font-size:11px">jeszcze nic nie wczytano…</div>`;
      if (diagLinesNoteEl) diagLinesNoteEl.textContent = "";
      return;
    }
    // Each bucket says what it is a share *of*: the file for the four parts of
    // it, the log for the two that are counted inside it.
    const ofTotal = (n) => (total ? `${((100 * (n || 0)) / total).toFixed(2)}% pliku` : "");
    const ofLog = (n) => (view.log ? `${((100 * (n || 0)) / view.log).toFixed(2)}% logu` : "");
    const rows = [
      [total, "linii w pliku",
        `= ${fmtCount(view.open)} + ${fmtCount(view.body)} + ${fmtCount(view.close)} + ${fmtCount(view.log)}`,
        " head"],
      [view.open, "linii otwierających ciało requestu",
        `${fmtCount(view.bodies)} ciał · ${ofTotal(view.open)}`, ""],
      [view.body, "linie w środkach requestów",
        `${fmtCount(view.dropped)} porzuconych · ${fmtCount(view.truncated)} uciętych · ${ofTotal(view.body)}`,
        ""],
      [view.close, "zamknięć `}`", "jedno na ciało", ""],
      [view.log, "reszta logu",
        view.traceback ? `w tym ${fmtCount(view.traceback)} linii tracebacku` : "", ""],
      [view.claimed, "z nich przeczytanych", ofLog(view.claimed) || "—", ""],
    ];
    diagLinesEl.innerHTML = rows.map(([n, label, note, cls]) =>
      `<div class="line-row${cls}"><span class="line-n mono">${fmtCount(n)}</span>`
      + `<span class="line-label">${esc(label)}</span>`
      + `<span class="line-note muted">${esc(note)}</span></div>`).join("")
      + (view.unclaimed
        // The lines nobody read, named rather than counted: that is the whole
        // point of the panel -- "niczyje" is either nothing or it is a clue.
        ? `<div class="line-row"><span class="line-n mono warn">${fmtCount(view.unclaimed)}</span>`
          + `<span class="line-label">niczyich</span>`
          + `<span class="line-note muted">${ofLog(view.unclaimed) || "—"}</span></div>`
          + (view.unclaimed_samples || []).map((sample) =>
            `<div class="line-sample mono" title="${esc(sample)}">${esc(sample)}</div>`).join("")
        : `<div class="line-row"><span class="line-n mono">0</span>`
          + `<span class="line-label">niczyich</span>`
          + `<span class="line-note muted">każda linia logu jest czytana przez któryś rejestr</span></div>`);
    if (diagLinesNoteEl) {
      diagLinesNoteEl.textContent = `${fmtCount(total)} linii · ${fmtCount(view.log)} logu`
        + ` · ${fmtCount(view.unclaimed)} niczyich`;
    }
  }

  function renderDiagnosticsView() {
    const diagnostics = (lastState && lastState.diagnostics) || null;
    renderDiagLines(lastState && lastState.lines);
    renderDiagSubsystems(diagnostics);
    renderDiagServices(diagnostics);
    renderDiagStartup(diagnostics);
    renderDiagTracebacks(diagnostics);
    renderDiagSurface(diagnostics);
    renderDiagFeed(diagnostics);
  }

  function refreshDiagnosticsDetail(force) {
    if (activeTab !== "diagnostics") return;
    const now = Date.now();
    if (!force && now - lastDiagnosticsFetch < DIAG_FETCH_MS) return;
    lastDiagnosticsFetch = now;
    fetch("/api/diagnostics", { cache: "no-store" })
      .then((r) => (r.ok ? r.json() : null))
      .then((body) => {
        if (!body) return;
        diagnosticsDetail = body;
        renderDiagLines((lastState && lastState.lines) || body.lines);
        renderDiagFeed((lastState && lastState.diagnostics) || body);
        renderDiagTracebacks((lastState && lastState.diagnostics) || body);
      })
      .catch(() => { /* keep the compact view */ });
  }

  if (diagErrorsOnly) diagErrorsOnly.addEventListener("change", () => renderDiagFeed((lastState && lastState.diagnostics) || null));

  // ---------------------------------------------------------------- streaming
  function setLive(ok) {
    livePill.classList.toggle("offline", !ok);
    liveText.textContent = ok ? "LIVE" : "OFFLINE";
  }

  function connect() {
    if (typeof EventSource === "undefined") {
      legacyPoll();
      return;
    }
    const source = new EventSource("/api/stream");
    source.addEventListener("full", (e) => { setLive(true); renderFull(JSON.parse(e.data)); });
    source.addEventListener("delta", (e) => { setLive(true); renderDelta(JSON.parse(e.data)); });
    source.onerror = () => setLive(false);
  }

  async function legacyPoll() {
    try {
      const res = await fetch("/api/state", { cache: "no-store" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      setLive(true);
      const state = await res.json();
      // Without EventSource the fallback polls the whole snapshot; while
      // replaying that must only grow the replay window, never repaint it.
      if (replay.active) absorbIntoReplay(state.events);
      else renderFull(state);
    } catch (err) {
      setLive(false);
    }
    // Reschedule unconditionally: an early `return` inside the try used to kill
    // the poll loop for the rest of the session.
    setTimeout(legacyPoll, 1000);
  }

  // Helpers the history module (and any later tab) reuses instead of
  // forking them: it loads after this file, so it reads them from here.
  window.LRV = {
    KNOWN_MODES,
    esc,
    modeClass,
    fmtMs,
    fmtDuration,
    fmtInterval,
    shortTs,
    isActive: (name) => activeTab === name,
    setTab,
  };

  setTab(readStoredTab(), { pushHash: false });
  connect();
})();
