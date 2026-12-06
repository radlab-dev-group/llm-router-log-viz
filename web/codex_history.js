/*
 * codex_history.js — the codex_history tab.
 *
 * The router logs every prepared request as an indented JSON body, so the
 * conversation the Codex CLI sent is already in the log: the prompt, the
 * reasoning, the assistant messages, the tool calls and their outputs. The
 * server turns those bodies into sessions (one per `client_metadata.thread_id`),
 * chains them into runs (a request whose input extends the previous one) and
 * de-duplicates the items by their stable id — this file renders that.
 *
 * Layout: the whole corpus on one time axis at the top, a rail of sessions on
 * the left, the reconstructed history in the middle (a bar of turns, the routing
 * ribbon, then the timeline itself: turn headers, request dividers, tool calls
 * with their measured exit code) and the context/activity charts below. The
 * drawer on the right deep-dives one request (raw payload) or one item.
 *
 * It owns its own polling of /api/conversations: the SSE stream deliberately
 * does not carry histories, the same split /api/hosts and /api/knowledge use.
 */
(() => {
  "use strict";

  const LRV = window.LRV || {};
  const esc = (value) => LRV.esc ? LRV.esc(value) : String(value == null ? "" : value);
  const modeClass = (mode) => (LRV.modeClass ? LRV.modeClass(mode) : `mode-${mode || "unknown"}`);
  const fmtDuration = (ms) => (LRV.fmtDuration ? LRV.fmtDuration(ms) : `${Math.round((ms || 0) / 1000)}s`);
  const fmtMs = (ms) => (LRV.fmtMs ? LRV.fmtMs(ms) : `${Math.round(ms || 0)}ms`);
  // A request the router sat on for longer than this is worth a colour.
  const ROUTER_SLOW_MS = 2000;

  const INDEX_FETCH_MS = 2500;
  const DETAIL_FETCH_MS = 3000;
  const MAX_RAIL_CARDS = 250;
  const RIBBON_MAX = 400;
  // Text caps for the timeline itself; the drawer always shows the whole item.
  const OUT_PREVIEW_CHARS = 2400;
  const TEXT_PREVIEW_CHARS = 1200;
  const PROMPT_CHARS = 1200;

  const MODE_ABBR = {
    plan: "pla", implement: "imp", review: "rev", debug: "dbg", test: "tst",
    git_review: "git", aux_title: "aux", compaction: "cmp",
  };
  const CATEGORY_ICON = {
    patch: "✎", test: "✓", git: "", explore: "⌕", read: "▤", run: "▶",
    other: "·", tool: "⚙",
  };

  const els = {
    rail: document.getElementById("cx-rail"),
    session: document.getElementById("cx-session"),
    turnbar: document.getElementById("cx-turnbar"),
    map: document.getElementById("cx-map"),
    mapAxis: document.getElementById("cx-map-axis"),
    mapNote: document.getElementById("cx-map-note"),
    ribbon: document.getElementById("cx-ribbon"),
    timeline: document.getElementById("cx-timeline"),
    charts: document.getElementById("cx-charts"),
    chartsNote: document.getElementById("cx-charts-note"),
    note: document.getElementById("cx-note"),
    search: document.getElementById("cx-search"),
    sort: document.getElementById("cx-sort"),
    noAux: document.getElementById("cx-no-aux"),
    turnsOnly: document.getElementById("cx-turns-only"),
    messagesOnly: document.getElementById("cx-messages-only"),
    noReasoning: document.getElementById("cx-no-reasoning"),
    failedOnly: document.getElementById("cx-failed-only"),
    drawer: document.getElementById("cx-drawer"),
    drawerTitle: document.getElementById("cx-drawer-title"),
    drawerBody: document.getElementById("cx-drawer-body"),
    drawerClose: document.getElementById("cx-drawer-close"),
    count: document.getElementById("codex-history-count"),
  };

  const state = {
    visible: false,
    index: null,
    detail: null,
    detailKey: "",
    sessionId: null,
    drawer: null,
    payloads: {},        // seq -> raw request body already fetched
    seenPrompts: new Set(),
    textIndex: new Map(),
    lastIndexFetch: 0,
    lastDetailFetch: 0,
    sort: "recent",
    query: "",
    flags: {
      noAux: false, turnsOnly: false, messagesOnly: false,
      noReasoning: false, failedOnly: false,
    },
  };

  // ------------------------------------------------------------------ helpers
  function clipText(text, cap) {
    const value = String(text == null ? "" : text);
    return value.length > cap ? `${value.slice(0, cap)}…` : value;
  }

  function fmtCount(value) {
    const number = Number(value) || 0;
    if (number >= 1e6) return `${(number / 1e6).toFixed(1)}M`;
    if (number >= 1e3) return `${(number / 1e3).toFixed(1)}k`;
    return String(number);
  }

  // Wall time of the commands themselves: a turn of `git log` and `cat` adds up
  // to fractions of a second, a turn of pytest to minutes.
  function fmtWall(seconds) {
    if (!seconds) return "";
    return seconds < 60 ? `${Number(seconds).toFixed(1)}s` : fmtDuration(seconds * 1000);
  }

  function requestsWord(count) {
    const tens = count % 10;
    const hundreds = count % 100;
    if (count === 1) return "request";
    if (tens >= 2 && tens <= 4 && (hundreds < 12 || hundreds > 14)) return "requesty";
    return "requestów";
  }

  // A command's own report: exit code, wall time and the "Original token count"
  // of its output — the last is what a 500 KB pytest dump costs the context.
  // A nested output is folded into its call, an orphan one stands alone.
  function commandSpend(detail) {
    const sum = { wall: 0, tokens: 0 };
    for (const entry of (detail || {}).entries || []) {
      const output = entry.output || entry;
      sum.wall += output.wall_s || 0;
      sum.tokens += output.tokens || 0;
    }
    return sum;
  }

  function shortCwd(cwd) {
    if (!cwd) return "";
    const parts = String(cwd).split("/").filter(Boolean);
    return parts.slice(-2).join("/");
  }

  function clockOf(ts) {
    if (!ts) return "—";
    const parts = String(ts).split(" ");
    return (parts[1] || parts[0] || "—").slice(0, 8);
  }

  function chip(label, cls) {
    return `<span class="cx-chip${cls ? ` ${cls}` : ""}">${esc(label)}</span>`;
  }

  // The CLI names the workspace it ran in by absolute path; the timeline only
  // has room for the directory.
  function repoName(path) {
    const text = String(path || "");
    return text ? text.split("/").filter(Boolean).pop() || text : "";
  }

  // `*` is the CLI's own `has_changes`: the tree was dirty when the request went out.
  function repoLabel(step) {
    if (!step.repo) return "";
    return `${repoName(step.repo)}${step.repo_dirty ? "*" : ""}`;
  }

  // A turn that runs outside a checkout names no workspace; the CLI says
  // `projectless` instead, which is the reason a session can have no repository.
  function workspaceLabel(step) {
    return repoLabel(step) || step.workspace_kind || "";
  }

  function barList(rows, key, cls) {
    if (!rows || !rows.length) return '<div class="muted">brak danych</div>';
    const max = Math.max(...rows.map((row) => row.count || 0), 1);
    return rows.map((row) => {
      const width = Math.max(2, Math.round(100 * (row.count || 0) / max));
      const label = row[key] == null ? "?" : row[key];
      return `<div class="cx-bar${cls ? ` ${cls}` : ""}">
        <span class="cx-bar-label mono">${esc(label)}</span>
        <span class="cx-bar-track"><i style="width:${width}%"></i></span>
        <span class="cx-bar-count mono">${row.count}${row.pct != null ? ` · ${row.pct}%` : ""}</span>
      </div>`;
    }).join("");
  }

  // The router's own learning: `memory` says what it found, and a refusal says
  // it wrote nothing back — so `conflict 154` beside `nie zapisano 149` means
  // the memory almost never learned from a conflict.
  function memoryNote(row) {
    // `memory=-` is a decision whose line carried no memory field, so it is
    // counted and named here rather than drawn as a verdict of its own.
    const skips = Object.entries(row.memory_skips || {})
      .map(([reason, n]) => `nie zapisano: ${esc(reason)} ×${n}`);
    if (row.memory_unreported) {
      skips.push(`${row.memory_unreported} ${requestsWord(row.memory_unreported)} bez werdyktu`);
    }
    if (!skips.length) return "";
    return `<div class="cx-ctx-legend muted">${skips.join(" · ")}</div>`;
  }

  function kvRows(pairs) {
    return `<div class="cx-kv">` + pairs.filter((pair) => pair[1] != null && pair[1] !== "").map(
      ([key, value]) => `<div class="cx-kv-row"><span class="cx-kv-key">${esc(key)}</span><span class="cx-kv-val">${value}</span></div>`
    ).join("") + `</div>`;
  }

  // -------------------------------------------------------------- corpus map
  // The rail is a list sorted by recency; this is the same corpus on one time
  // axis, so "kiedy agent pracował" is one glance instead of 51 rows to scan.
  function fmtTick(epoch, span) {
    const date = new Date(epoch * 1000);
    const pad = (value) => String(value).padStart(2, "0");
    const day = `${pad(date.getDate())}.${pad(date.getMonth() + 1)}`;
    if (span > 3 * 86400) return day;
    if (span > 6 * 3600) return `${day} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
    return `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
  }

  function renderMap() {
    if (!els.map) return;
    const rows = ((state.index || {}).sessions || []).filter(
      (row) => row.start_epoch != null && row.end_epoch != null
    );
    if (!rows.length) {
      els.map.innerHTML = '<span class="muted">brak sesji z czasem</span>';
      if (els.mapAxis) els.mapAxis.innerHTML = "";
      if (els.mapNote) els.mapNote.textContent = "";
      return;
    }
    const first = Math.min(...rows.map((row) => row.start_epoch));
    const last = Math.max(...rows.map((row) => row.end_epoch));
    const span = Math.max(last - first, 1);
    const lo = first - span * 0.02;
    const hi = last + span * 0.02;
    const at = (epoch) => ((epoch - lo) / (hi - lo)) * 100;
    const ordered = rows.slice().sort((a, b) => a.start_epoch - b.start_epoch);
    els.map.innerHTML = ordered.map((row) => {
      const left = at(row.start_epoch);
      const width = Math.max(at(row.end_epoch) - left, 0.35);
      // Coloured by the mode the router picked most, with the evaluation labels
      // folded in, so a session that was only ever labelled still reads as one.
      const modes = Object.assign({}, row.modes || {});
      for (const [mode, count] of Object.entries(row.gold_modes || {})) {
        modes[mode] = (modes[mode] || 0) + count;
      }
      const dominant = Object.entries(modes).sort((a, b) => b[1] - a[1])[0];
      const title = [
        row.title || row.short_id,
        `${row.requests} req · ${row.commands} cmd`,
        row.failed ? `${row.failed} ✗` : "",
        dominant ? dominant[0] : "brak decyzji",
        row.short_id,
      ].filter(Boolean).join(" · ");
      const active = row.id === state.sessionId;
      const bar = ["cx-map-bar", modeClass(dominant ? dominant[0] : "")];
      if (row.aux_only) bar.push("is-aux");
      if (active) bar.push("is-active");
      return `<div class="cx-map-lane${active ? " is-active" : ""}" data-session="${esc(row.id)}">
        <span class="${bar.join(" ")}" style="left:${left.toFixed(3)}%;width:${width.toFixed(3)}%"
          title="${esc(title)}"></span>
      </div>`;
    }).join("");
    if (els.mapAxis) {
      const ticks = 5;
      els.mapAxis.innerHTML = Array.from({ length: ticks }, (_, index) => {
        const share = index / (ticks - 1);
        const shift = index === 0 ? "none" : (index === ticks - 1 ? "translateX(-100%)" : "translateX(-50%)");
        const label = fmtTick(lo + (hi - lo) * share, span);
        return `<span class="cx-map-tick mono" style="left:${(share * 100).toFixed(1)}%;`
          + `transform:${shift}">${esc(label)}</span>`;
      }).join("");
    }
    if (els.mapNote) {
      const days = span / 86400;
      const requests = rows.reduce((sum, row) => sum + (row.requests || 0), 0);
      els.mapNote.textContent = ` · ${rows.length} sesji · ${requests} req · ${
        days >= 2 ? `${Math.round(days)} dni` : fmtDuration(span * 1000)}`;
    }
  }

  // ---------------------------------------------------------------------- rail
  function visibleSessions() {
    const rows = ((state.index || {}).sessions || []).filter((row) => {
      if (state.flags.noAux && row.aux_only) return false;
      if (!state.query) return true;
      const haystack = [row.title, row.cwd, row.thread, (row.sources || []).join(" ")]
        .join(" ").toLowerCase();
      return haystack.includes(state.query);
    });
    const sorters = {
      recent: (a, b) => (b.end_epoch || 0) - (a.end_epoch || 0),
      requests: (a, b) => b.requests - a.requests,
      tools: (a, b) => (b.commands || 0) - (a.commands || 0),
    };
    return rows.sort(sorters[state.sort] || sorters.recent).slice(0, MAX_RAIL_CARDS);
  }

  function sparkHtml(values) {
    const series = (values || []).slice(-70);
    if (!series.length) return "";
    const max = Math.max(...series, 1);
    return series.map((value) =>
      `<i style="height:${Math.max(8, Math.round(100 * (value || 0) / max))}%"></i>`).join("");
  }

  function railCard(row) {
    const active = row.id === state.sessionId ? " active" : "";
    // A session built from the gold export has no mode the router picked, only
    // the evaluation's label -- drawn dashed so the two never read the same.
    const decided = Object.entries(row.modes || {});
    const goldOnly = !decided.length && Object.keys(row.gold_modes || {}).length > 0;
    const modes = (decided.length ? decided : Object.entries(row.gold_modes || {}))
      .sort((a, b) => b[1] - a[1])
      .slice(0, 4)
      .map(([mode, count]) => `<span class="badge ${modeClass(mode)}">${esc(mode)} ${count}</span>`)
      .join("");
    const span = row.span_s != null ? ` · ${fmtDuration(row.span_s * 1000)}` : "";
    return `<button type="button" class="cx-card${active}" data-session="${esc(row.id)}">
      <div class="cx-card-head">
        <span class="cx-card-title">${esc(row.title || row.cwd_name || "sesja bez polecenia")}</span>
        <span class="cx-card-req mono">${row.requests} req</span>
      </div>
      <div class="cx-card-sub mono">${esc(row.short_id)}${row.cwd_name ? ` · ${esc(row.cwd_name)}` : ""} · ${esc(clockOf(row.start_ts))}→${esc(clockOf(row.end_ts))}${span}</div>
      <div class="cx-spark" title="kontekst: max ${row.peak_items} itemów">${sparkHtml(row.context)}</div>
      <div class="cx-card-modes${goldOnly ? " is-gold" : ""}"
        title="${goldOnly ? "etykieta gold — router tego nie route'ował" : ""}">${
        modes || '<span class="muted">brak decyzji routera</span>'}</div>
      <div class="cx-card-foot">
        ${chip(`${row.commands} cmd`)}
        ${row.failed ? chip(`${row.failed} ✗`, "bad") : ""}
        ${chip(`${row.runs} run`)}
        ${chip(`${row.turns} tur`)}
        ${row.windows > 1 ? chip(`${row.windows} okna`, "muted") : ""}
        ${(row.repos || []).length > 1 ? chip(`${row.repos.length} repo`, "muted") : ""}
        ${chip(`${(row.sources || []).length} plików`, "muted")}
      </div>
    </button>`;
  }

  function renderRail() {
    if (!els.rail) return;
    const rows = visibleSessions();
    if (!rows.length) {
      const index = state.index || {};
      const scanning = index.scanning;
      els.rail.innerHTML = `<div class="cx-empty muted">${
        (index.files || []).length
          ? "brak sesji dla filtra"
          : (scanning && !scanning.done
            ? `skanowanie korpusu: ${scanning.files_done}/${scanning.files_total} plików…`
            : "brak sesji — uruchom z <span class='mono'>--conversations &lt;katalog&gt;</span>")
      }</div>`;
      return;
    }
    els.rail.innerHTML = rows.map(railCard).join("");
  }

  function renderNote() {
    if (!els.note) return;
    const index = state.index || {};
    const parts = [];
    if (index.conversations_path) parts.push(`korpus: ${index.conversations_path}`);
    if (index.payloads_dir) parts.push(`payloady: ${index.payloads_dir}`);
    if (index.log_path) parts.push(`live: ${String(index.log_path).split("/").pop()}`);
    parts.push(`${(index.files || []).length} plików`);
    const reader = index.reader || {};
    if (reader.blocks || reader.dropped || reader.truncated) {
      parts.push(`bloki: ${reader.blocks} (${reader.dropped} przerwane, ${reader.truncated} ucięte)`);
    }
    els.note.textContent = parts.join(" · ");
  }

  function renderHeaderChip() {
    if (!els.count) return;
    const index = state.index || {};
    const totals = index.totals || {};
    const scanning = index.scanning;
    if (scanning && !scanning.done) {
      els.count.textContent = `skan ${scanning.files_done}/${scanning.files_total}`;
      return;
    }
    els.count.textContent = `${totals.sessions || 0} sesji / ${totals.requests || 0} req`;
  }

  // ------------------------------------------------------------ session head
  function renderSessionHead() {
    if (!els.session) return;
    const detail = state.detail;
    if (!detail) {
      els.session.innerHTML = '<div class="cx-empty muted">wybierz sesję z listy po lewej</div>';
      return;
    }
    const row = detail.session || {};
    const spend = commandSpend(detail);
    const tiles = [
      ["requesty", row.requests],
      ["runy", row.runs],
      ["tury", row.turns],
      ["komendy", row.commands],
      ["błędy", row.failed],
      ["czas komend", spend.wall ? fmtWall(spend.wall) : "—"],
      ["tokeny", spend.tokens ? fmtCount(spend.tokens) : "—"],
      ["itemy", row.items],
      ["rozkład", `${row.kb_total} KB`],
      ["zasięg", row.span_s != null ? fmtDuration(row.span_s * 1000) : "—"],
    ];
    if (row.windows) tiles.splice(3, 0, ["okna kontekstu", row.windows]);
    const models = Object.entries(row.models || {}).map(([model, count]) => `${model} ×${count}`).join(", ");
    // Every request the CLI sent names the checkout it ran in, so a session is
    // really "these repos, at these commits, sometimes dirty".
    const repos = (row.repos || []).map((repo) => `
      <span class="cx-chip" title="${esc(repo.path)}${repo.remote ? `\n${esc(repo.remote)}` : ""}">
        ${esc(repo.name || repo.path)}${repo.commits && repo.commits.length ? ` @${esc(repo.commits.join(" · "))}` : ""}
        ${repo.dirty ? ` · ${repo.dirty}/${repo.requests} dirty` : ""}
      </span>`).join("");
    const kinds = Object.entries(row.workspace_kinds || {}).map(([kind, count]) =>
      `<span class="cx-chip muted" title="tury uruchomione poza checkoutem — ${esc(kind)}">${esc(kind)} ${count}</span>`).join("");
    els.session.innerHTML = `
      <div class="cx-session-head">
        <div class="cx-session-title">${esc(row.title || "sesja bez polecenia")}</div>
        <div class="cx-session-sub mono">
          <span>${esc(row.thread)}</span>${row.cwd ? ` · <span>${esc(row.cwd)}</span>` : ""}
          ${row.start_ts ? ` · <span>${esc(row.start_ts)} → ${esc(row.end_ts)}</span>` : ""}
          ${models ? ` · <span class="muted">${esc(models)}</span>` : ""}
        </div>
      </div>
      <div class="stat-row cx-session-stats">
        ${tiles.map(([label, value]) => `<div class="stat-tile"><div class="stat-value">${esc(value == null ? "—" : value)}</div><div class="stat-label">${esc(label)}</div></div>`).join("")}
      </div>
      ${(repos || kinds) ? `<div class="cx-sources" title="workspace, w którym agent pracował — remote, commit i czy drzewo było brudne">${repos}${kinds}</div>` : ""}
      <div class="cx-sources">${(row.sources || []).map((name) => `<span class="cx-chip muted">${esc(name)}</span>`).join("")}</div>`;
  }

  // -------------------------------------------------------------------- turns
  // A turn is the stretch of requests between two human instructions, which is
  // how the agent's history is actually structured. The timeline below is one
  // long list; this bar is its table of contents.
  function epochOf(ts) {
    const text = String(ts || "");
    if (!text) return null;
    const value = Date.parse(text.replace(" ", "T").replace(",", "."));
    return Number.isNaN(value) ? null : value;
  }

  function stepSpend(detail) {
    const map = new Map();
    for (const entry of (detail || {}).entries || []) {
      const output = entry.output || entry;
      if (output.wall_s == null && output.tokens == null) continue;
      const bucket = map.get(entry.step) || { wall: 0, tokens: 0 };
      bucket.wall += output.wall_s || 0;
      bucket.tokens += output.tokens || 0;
      map.set(entry.step, bucket);
    }
    return map;
  }

  function turnGroups() {
    const detail = state.detail || {};
    const spend = stepSpend(detail);
    const groups = [];
    for (const step of detail.steps || []) {
      // The server numbers a turn by a change of root_turn_id, so equal indices
      // are consecutive requests and never merge across an intervening turn.
      let group = groups[groups.length - 1];
      if (!group || group.turn !== step.turn) {
        group = {
          turn: step.turn, first: step.seq, last: step.seq, requests: 0, commands: 0,
          failed: 0, wall: 0, tokens: 0, modes: {}, prompt: "", start: step.ts, end: step.ts,
        };
        groups.push(group);
      }
      group.last = step.seq;
      group.end = step.ts || group.end;
      group.requests += 1;
      group.commands += (step.tool_calls || {}).exec_command || 0;
      for (const [code, count] of Object.entries(step.exits || {})) {
        if (code !== "0" && code !== "none") group.failed += count;
      }
      const mode = step.mode || step.gold_label;
      if (mode) group.modes[mode] = (group.modes[mode] || 0) + 1;
      if (!group.prompt && step.prompt) group.prompt = step.prompt;
      const bucket = spend.get(step.seq);
      if (bucket) {
        group.wall += bucket.wall;
        group.tokens += bucket.tokens;
      }
    }
    return groups;
  }

  function turnStats(group) {
    const failed = group.failed ? ` · ${group.failed} ✗` : "";
    const wall = fmtWall(group.wall);
    return `${group.requests} req · ${group.commands} cmd${failed}${wall ? ` · ${wall}` : ""}`;
  }

  function renderTurns() {
    if (!els.turnbar) return;
    const groups = turnGroups();
    if (!groups.length) {
      els.turnbar.innerHTML = '<span class="muted">brak tur</span>';
      return;
    }
    const busiest = Math.max(...groups.map((group) => group.requests), 1);
    els.turnbar.innerHTML = groups.map((group, index) => {
      // Width is the share of the session's requests, so a turn that ate the
      // hour reads as a wide block and a one-request turn as a sliver.
      const share = Math.max(12, Math.round((100 * group.requests) / busiest));
      const from = epochOf(group.start);
      const to = epochOf(group.end);
      const span = from != null && to != null && to > from ? fmtDuration(to - from) : "";
      const modes = Object.entries(group.modes).sort((a, b) => b[1] - a[1])
        .map(([mode, count]) => `${mode} ${count}`).join(", ");
      const title = [
        `T${group.turn} · request #${group.first}–#${group.last}`,
        span,
        turnStats(group),
        group.tokens ? `${fmtCount(group.tokens)} tok z wyników` : "",
        modes,
        group.prompt,
      ].filter(Boolean).join(" · ");
      return `<button type="button" class="cx-turnbar-seg${index ? "" : " is-active"}"
          data-turn="${group.turn}" data-step="${group.first}" style="flex-grow:${share}"
          title="${esc(title)}">
        <span class="cx-turnbar-n mono">T${group.turn}</span>
        <span class="cx-turnbar-text">${esc(clipText(group.prompt || "tura bez polecenia", 96))}</span>
        <span class="cx-turnbar-stats mono">${esc(turnStats(group))}</span>
      </button>`;
    }).join("");
  }

  // Which turn owns the request under the reader's eye, so a session that
  // scrolls for a minute keeps saying where in it we are.
  function markActiveTurn() {
    if (!els.turnbar || !els.timeline) return;
    const nodes = els.timeline.querySelectorAll(".cx-step[data-step]");
    if (!nodes.length) return;
    const edge = els.timeline.getBoundingClientRect().top + 48;
    let seq = parseInt(nodes[0].dataset.step, 10);
    for (const node of nodes) {
      if (node.getBoundingClientRect().top > edge) break;
      seq = parseInt(node.dataset.step, 10);
    }
    const step = ((state.detail || {}).steps || []).find((candidate) => candidate.seq === seq);
    for (const segment of els.turnbar.querySelectorAll(".cx-turnbar-seg")) {
      const active = step != null && parseInt(segment.dataset.turn, 10) === step.turn;
      segment.classList.toggle("is-active", active);
    }
  }

  // ------------------------------------------------------------------- ribbon
  function renderRibbon() {
    if (!els.ribbon) return;
    const steps = (state.detail || {}).steps || [];
    if (!steps.length) {
      els.ribbon.innerHTML = '<span class="muted">brak decyzji</span>';
      return;
    }
    const stride = Math.max(1, Math.ceil(steps.length / RIBBON_MAX));
    els.ribbon.innerHTML = steps
      .filter((_, index) => index % stride === 0)
      .map((step) => {
        const mode = step.mode || "";
        // The gold export labels requests the router never routed, so the badge
        // falls back to the evaluation label (drawn dashed, not as a verdict).
        const gold = mode ? "" : (step.gold_label || "");
        const shown = mode || gold;
        // The parser writes "-" for a field the decision did not carry.
        const val = (value) => (value == null || value === "" || value === "-" ? "" : value);
        const title = [
          `#${step.seq}`, step.short_ts,
          shown || "brak decyzji",
          val(step.layer) && `warstwa ${val(step.layer)}`,
          step.similarity != null && `sim ${step.similarity}`,
          val(step.reason) && `powód ${val(step.reason)}`,
          val(step.evidence) && `dowód ${val(step.evidence)}`,
          val(step.memory) && `memory ${val(step.memory)}`,
          val(step.memory_skip) && `pamięć niezapisana (${val(step.memory_skip)})`,
          val(step.gold_label) && `gold ${val(step.gold_label)}`,
          val(step.recorded_mode) && `zapisano ${val(step.recorded_mode)}`,
        ].filter(Boolean).join(" · ");
        const abbr = MODE_ABBR[shown] || (shown ? shown.slice(0, 3) : "·");
        const cls = [modeClass(shown), gold ? "is-gold" : "",
          mode === "compaction" ? "is-compaction" : "",
          step.routed ? "" : "undecided"].join(" ");
        return `<button type="button" class="cx-rib ${cls}" data-step="${step.seq}" title="${esc(title)}">${esc(abbr)}</button>`;
      }).join("");
  }

  // ---------------------------------------------------------------- timeline
  function keepEntry(entry) {
    const flags = state.flags;
    if (entry.type === "message" && entry.is_prompt) {
      // A compaction re-sends the whole prompt history; the reader has already
      // seen those turns, so only the first occurrence heads a turn block.
      const key = `prompt:${(entry.text || "").slice(0, 120)}`;
      if (state.seenPrompts.has(key)) return false;
      state.seenPrompts.add(key);
    }
    if (entry.type === "message" && entry.role === "developer") return false;
    // `tylko wiadomości`: the prose a request exchanged. A `function_call` carries
    // its output, so this drops the commands, their results and the reasoning.
    if (flags.messagesOnly && entry.type !== "message") return false;
    if (entry.type === "reasoning" && (flags.noReasoning || flags.turnsOnly)) return false;
    if (entry.type === "message" && entry.role === "assistant" && flags.turnsOnly) return false;
    if (entry.type === "function_call_output" || entry.type === "output") {
      if (flags.failedOnly && !(entry.exit_code != null && entry.exit_code !== 0)) return false;
    }
    if (entry.type === "function_call" && flags.failedOnly) {
      const exit = (entry.output || {}).exit_code;
      if (!(exit != null && exit !== 0)) return false;
    }
    if (state.query) {
      const haystack = [entry.text, entry.summary, entry.cmd, entry.name, entry.cwd]
        .join(" ").toLowerCase();
      if (!haystack.includes(state.query)) return false;
    }
    return true;
  }

  // A filter narrows the *items*, never the requests: a request whose whole
  // batch was filtered out still happened, and the reader deserves to know it
  // passed. Under a filter such a request collapses into one thin row instead
  // of a divider with nothing under it.
  function narrowing() {
    const flags = state.flags;
    return Boolean(state.query) || flags.turnsOnly || flags.messagesOnly
      || flags.noReasoning || flags.failedOnly;
  }

  function gapHtml(from, to) {
    const count = to - from + 1;
    const span = from === to ? `#${from}` : `#${from}–#${to}`;
    const title = count === 1
      ? `request ${span} nie niesł nic, co przeszło przez filtr — klik otwiera go w szufladzie`
      : `requesty ${span} nie niosły nic, co przeszło przez filtr — klik otwiera #${from}`;
    return `<div class="cx-gap" data-kind="step" data-step="${from}" title="${esc(title)}">`
      + `⋯ ${count} ${requestsWord(count)} bez trafień (${span})</div>`;
  }

  function entryHtml(entry) {
    if (entry.type === "message" && entry.role === "developer") {
      return `<details class="cx-item dev" data-kind="item" data-key="${esc(entry.key)}" data-step="${entry.step}">
        <summary><span class="cx-icon">▤</span> developer instructions
          <span class="cx-chip muted">${entry.chars || (entry.text || "").length} znaków</span></summary>
        <pre class="mono">${esc(clipText(entry.text, TEXT_PREVIEW_CHARS))}</pre>
      </details>`;
    }
    if (entry.type === "message" && entry.role === "user") {
      const text = clipText(entry.text, PROMPT_CHARS);
      if (entry.is_prompt) {
        return `<div class="cx-turn" data-kind="item" data-key="${esc(entry.key)}" data-step="${entry.step}">
          <div class="cx-turn-head">
            <span class="cx-turn-n">POLECENIE</span>
            <span class="mono muted">request #${entry.step}</span>
          </div>
          <div class="cx-turn-text">${esc(text)}</div>
        </div>`;
      }
      return `<div class="cx-item user" data-kind="item" data-key="${esc(entry.key)}" data-step="${entry.step}">
        <div class="cx-item-head"><span class="cx-icon">👤</span><span class="cx-cmd">${esc(text)}</span></div>
      </div>`;
    }
    if (entry.type === "message") {
      return `<div class="cx-item assistant" data-kind="item" data-key="${esc(entry.key)}" data-step="${entry.step}">
        <div class="cx-item-head"><span class="cx-icon">💬</span>
          <span class="cx-text">${esc(clipText(entry.text, TEXT_PREVIEW_CHARS))}</span></div>
      </div>`;
    }
    if (entry.type === "reasoning") {
      return `<div class="cx-item reasoning" data-kind="item" data-key="${esc(entry.key)}" data-step="${entry.step}">
        <div class="cx-item-head"><span class="cx-icon">🧠</span>
          <span class="cx-text">${esc(clipText(entry.text, TEXT_PREVIEW_CHARS))}</span>
          ${entry.encrypted ? chip("szyfrowane", "muted") : ""}</div>
      </div>`;
    }
    if (entry.type === "function_call") return toolHtml(entry);
    if (entry.type === "function_call_output" || entry.type === "output") return outputHtml(entry);
    return `<div class="cx-item other"><span class="mono muted">${esc(entry.type)}</span></div>`;
  }

  function toolHtml(entry) {
    const out = entry.output || {};
    const exit = out.exit_code;
    const failed = exit != null && exit !== 0;
    const chips = [];
    if (exit != null) chips.push(chip(`⏎ ${exit}`, failed ? "bad" : "ok"));
    if (out.running) chips.push(chip("biegnie", "warn"));
    if (out.wall_s != null) chips.push(chip(`${out.wall_s}s`));
    if (out.tokens != null) chips.push(chip(`${out.tokens} tok`));
    chips.push(chip(`#${entry.step}`, "muted"));
    const text = out.text || "";
    const body = text
      ? `<div class="cx-out"><pre class="mono">${esc(clipText(text, OUT_PREVIEW_CHARS))}</pre>
           ${text.length > OUT_PREVIEW_CHARS ? '<span class="cx-more muted">pełny wynik w szuflzie</span>' : ""}</div>`
      : "";
    const icon = CATEGORY_ICON[entry.category] || "⚙";
    return `<div class="cx-item tool cat-${esc(entry.category || "other")}${failed ? " bad" : ""}"
        data-kind="item" data-key="${esc(entry.key)}" data-step="${entry.step}">
      <div class="cx-item-head">
        <span class="cx-icon">${icon}</span>
        <span class="cx-name mono">${esc(entry.name || entry.label || "tool")}</span>
        <span class="cx-cmd mono">${esc(entry.summary || entry.cmd || "")}</span>
        ${entry.cwd ? chip(shortCwd(entry.cwd), "muted") : ""}
        <span class="cx-chips">${chips.join("")}</span>
      </div>
      ${body}
    </div>`;
  }

  function outputHtml(entry) {
    const exit = entry.exit_code;
    const failed = exit != null && exit !== 0;
    const chips = [];
    if (exit != null) chips.push(chip(`⏎ ${exit}`, failed ? "bad" : "ok"));
    if (entry.tokens != null) chips.push(chip(`${entry.tokens} tok`));
    if (entry.lines != null) chips.push(chip(`${entry.lines} linii`, "muted"));
    chips.push(chip(`#${entry.step}`, "muted"));
    return `<div class="cx-item tool cat-other${failed ? " bad" : ""}"
        data-kind="item" data-key="${esc(entry.key)}" data-step="${entry.step}">
      <div class="cx-item-head">
        <span class="cx-icon">⤷</span>
        <span class="cx-name mono">wynik</span>
        <span class="cx-chips">${chips.join("")}</span>
      </div>
      <div class="cx-out"><pre class="mono">${esc(clipText(entry.text || "", OUT_PREVIEW_CHARS))}</pre></div>
    </div>`;
  }

  function stepHtml(step) {
    const mode = step.mode || "";
    // Same fallback as the ribbon: the gold export labels requests the router
    // never routed, so the badge shows the evaluation label instead.
    const gold = mode ? "" : (step.gold_label || "");
    const calls = Object.values(step.tool_calls || {}).reduce((sum, n) => sum + n, 0);
    const failed = Object.entries(step.exits || {})
      .filter(([code]) => code !== "0" && code !== "none")
      .reduce((sum, [, n]) => sum + n, 0);
    const chips = [
      chip(step.layer || step.reason || "-", "muted"),
    ];
    if (step.similarity != null) chips.push(chip(`sim ${step.similarity}`));
    chips.push(chip(`${step.n_items} item`));
    chips.push(chip(`+${step.delta}`, step.delta ? "warn" : "muted"));
    if (calls) chips.push(chip(`${calls} wywołań`));
    if (failed) chips.push(chip(`${failed} ✗`, "bad"));
    if (step.has_text) chips.push(chip("json schema", "muted"));
    // The router consulted its routing memory and refused to write what this
    // turn taught it; the reason is in the drawer and in the tooltip.
    if (step.memory_skip) chips.push(chip("pamięć niezapisana", "warn"));
    // What the CLI said about the request, next to what the router decided.
    if (step.window != null) chips.push(chip(`okno ${step.window}`, "muted"));
    // The effort the request was sent with: a session that moves from `high`
    // to `xhigh` is a session where the turns got harder.
    if (step.effort) chips.push(chip(`effort ${step.effort}`, "muted"));
    if (workspaceLabel(step)) chips.push(chip(workspaceLabel(step), "muted"));
    if (step.request_kind && step.request_kind !== "turn") {
      chips.push(chip(step.request_kind, "warn"));
    }
    // What the router made of it: the host the load balancer picked and how
    // long the request took on the router's side -- which is not the agent's
    // wall time, and the two together say whether a slow turn was the model's
    // or the fleet's.
    const rt = step.router || {};
    if (rt.host && rt.host !== "-") {
      const host = String(rt.host).replace(/^https?:\/\//, "");
      const slow = (rt.duration_ms || 0) >= ROUTER_SLOW_MS;
      chips.push(chip(
        rt.duration_ms != null ? `${host} · ${fmtMs(rt.duration_ms)}` : host,
        slow ? "warn" : "muted",
      ));
    }
    if (rt.status != null && rt.status >= 400) chips.push(chip(`http ${rt.status}`, "bad"));
    const badge = mode || gold
      ? `<span class="badge ${modeClass(mode || gold)}${gold ? " is-gold" : ""}"`
        + `${gold ? ' title="etykieta gold — router tego requestu nie route\'ował"' : ""}>${esc(mode || gold)}</span>`
      : '<span class="badge mode-unknown">brak decyzji</span>';
    return `<div class="cx-step" data-kind="step" data-step="${step.seq}">
      <span class="cx-step-n mono">#${step.seq}</span>
      <span class="cx-step-ts mono">${esc(step.short_ts)}</span>
      ${badge}
      ${chips.join("")}
      <span class="cx-step-src mono muted">${esc(step.source_name)}:${step.line}</span>
      <span class="cx-step-run muted">run ${step.run} · turn ${step.turn}</span>
    </div>`;
  }

  function batchLabel(step) {
    if (step.seq === 1) return '<div class="cx-batch">kontekst startowy</div>';
    return `<div class="cx-batch">↳ reakcja po request #${step.seq - 1}</div>`;
  }

  function renderTimeline() {
    if (!els.timeline) return;
    const detail = state.detail;
    state.textIndex = new Map();
    if (!detail || !(detail.steps || []).length) {
      els.timeline.innerHTML = '<div class="cx-empty muted">wybierz sesję z listy po lewej</div>';
      return;
    }
    state.seenPrompts = new Set();
    const byStep = new Map();
    (detail.entries || []).forEach((entry, index) => {
      entry.key = entry.id || `anon:${entry.step}:${index}`;
      state.textIndex.set(entry.key, entry);
      if (!byStep.has(entry.step)) byStep.set(entry.step, []);
      byStep.get(entry.step).push(entry);
    });
    const scrollTop = els.timeline.scrollTop;
    const atBottom = els.timeline.scrollTop + els.timeline.clientHeight >= els.timeline.scrollHeight - 24;
    const out = [];
    const narrow = narrowing();
    let kept = 0;
    let gapFrom = 0;
    let gapTo = 0;
    for (const step of detail.steps) {
      const batch = (byStep.get(step.seq) || []).filter(keepEntry);
      if (batch.length) {
        if (gapFrom) {
          out.push(gapHtml(gapFrom, gapTo));
          gapFrom = 0;
          gapTo = 0;
        }
        out.push(batchLabel(step));
        out.push(batch.map(entryHtml).join(""));
        out.push(stepHtml(step));
        kept += batch.length;
      } else if (narrow) {
        if (!gapFrom) gapFrom = step.seq;
        gapTo = step.seq;
      } else {
        out.push(stepHtml(step));
      }
    }
    if (gapFrom) out.push(gapHtml(gapFrom, gapTo));
    els.timeline.innerHTML = (narrow && !kept)
      ? '<div class="cx-empty muted">brak trafień dla filtra</div>'
      : out.join("");
    // A growing session must not yank the reader back to the top.
    els.timeline.scrollTop = atBottom ? els.timeline.scrollHeight : scrollTop;
  }

  // ------------------------------------------------------------------ charts
  function renderCharts() {
    if (!els.charts) return;
    const detail = state.detail;
    const charts = (detail || {}).charts;
    if (!charts) {
      els.charts.innerHTML = '<div class="cx-empty muted">brak wybranej sesji</div>';
      if (els.chartsNote) els.chartsNote.textContent = "";
      return;
    }
    const context = charts.context || [];
    const max = Math.max(...context.map((point) => point.items || 0), 1);
    const bars = context.map((point) => {
      const height = Math.max(3, Math.round(100 * (point.items || 0) / max));
      const title = `#${point.seq} ${point.short_ts} · ${point.items} itemów · +${point.delta}`
        + ` · ${point.mode || "brak decyzji"} · turn ${point.turn}`;
      return `<i class="ctx-bar ${modeClass(point.mode)}${point.compaction ? " compaction" : ""}"
        style="height:${height}%" data-step="${point.seq}" title="${esc(title)}"></i>`;
    }).join("");
    // The router's own measure of one request: from the moment the load
    // balancer picked a host to the reply. The payload knows what was asked and
    // this knows how long sitting on it took, which is the two halves of a slow
    // turn.
    const latency = (detail.steps || []).filter((step) => step.router && step.router.duration_ms != null);
    const latMax = latency.reduce((max, step) => Math.max(max, step.router.duration_ms || 0), 0);
    const latBars = latency.map((step) => {
      const ms = step.router.duration_ms || 0;
      const height = latMax > 0 ? Math.max(3, Math.round(100 * ms / latMax)) : 3;
      const host = String(step.router.host || "-").replace(/^https?:\/\//, "");
      const title = `#${step.seq} ${step.short_ts} · ${fmtMs(ms)} po stronie routera`
        + ` · ${host} · http ${step.router.status == null ? "-" : step.router.status}`
        + ` · ${step.mode || "brak decyzji"}`;
      return `<i class="ctx-bar ${modeClass(step.mode)}${ms >= ROUTER_SLOW_MS ? " slow" : ""}"`
        + ` style="height:${height}%" data-step="${step.seq}" title="${esc(title)}"></i>`;
    }).join("");
    // Where the wall clock went. A step is one request, so the distance between
    // two of them is a whole turn -- the agent reading the reply, running the
    // tools it asked for, writing the next prompt -- and the router's number
    // covers only the slice *inside* one of them. So each column is one request
    // and its two halves: a bright foot for the router, the faded body above it
    // for the agent, and the sum of the columns is the session.
    const time = charts.time || {};
    const timePoints = time.points || [];
    const timePeak = timePoints.reduce(
      (peak, point) => Math.max(peak, (point.router_ms || 0) + (point.agent_ms || 0)), 0);
    const timeCols = timePoints.map((point) => {
      const routerMs = point.router_ms || 0;
      const agentMs = point.agent_ms || 0;
      const total = routerMs + agentMs;
      const height = timePeak > 0 ? Math.max(2, Math.round((100 * total) / timePeak)) : 2;
      const foot = total > 0 ? Math.round((100 * routerMs) / total) : 0;
      const title = `#${point.seq} ${point.short_ts} · ${fmtDuration(total)} od requesta`
        + (point.router_ms == null ? " · brak reply w logu" : ` · ${fmtMs(routerMs)} routera`)
        + ` · ${point.agent_ms == null ? "ostatni request w sesji" : `${fmtDuration(point.agent_ms)} agenta`}`
        + ` · ${point.mode || "brak decyzji"}`;
      return `<i class="cx-time-col" data-step="${point.seq}" title="${esc(title)}">`
        + `<b class="cx-time-ag" style="height:${((height * (100 - foot)) / 100).toFixed(1)}%"></b>`
        // A request the router never answered has no slice, so it gets no foot
        // rather than a foot of zero: the CSS keeps a real one visible, because
        // next to a two minute turn a three second request is a hairline.
        + (routerMs > 0
          ? `<b class="cx-time-rt" style="height:${((height * foot) / 100).toFixed(1)}%"></b>`
          : "")
        + `</i>`;
    }).join("");
    const timeLegend = [
      "jasna stopka = czas routera (od wyboru hosta do reply)",
      "wyblakły słupek = praca agenta po requestcie",
    ];
    if (time.median_ms != null) timeLegend.push(`mediana przerwy ${fmtDuration(time.median_ms)}`);
    if (time.longest) {
      timeLegend.push(`najdłuższa ${fmtDuration(time.longest.agent_ms)} po #${time.longest.seq}`);
    }
    if (time.unmeasured) {
      // A request the log never answered has no duration, so its slice is
      // missing: the router's share is a lower bound and the agent's an upper.
      timeLegend.push(
        `${time.unmeasured} z ${timePoints.length} bez reply w logu — czas routera jest dolną granicą`);
    }
    timeLegend.push("klik = skok do requesta");
    const row = detail.session || {};
    els.charts.innerHTML = `
      <div class="cx-chart cx-chart-wide">
        <div class="section-label">KONTEKST NA REQUEST (itemy)${
          charts.context_stride > 1 ? ` · co ${charts.context_stride}. request` : ""}</div>
        <div class="cx-ctx">${bars}</div>
        <div class="cx-ctx-legend muted">wysokość = liczba itemów w requestcie · klik = skok do requesta · jasny słupek = compaction</div>
      </div>
      <div class="cx-chart cx-chart-wide">
        <div class="section-label">GDIE POSZEDŁ CZAS${
          time.span_ms != null
            ? ` · ${fmtDuration(time.span_ms)} razem · router ${fmtMs(time.router_ms)}`
              + (time.router_pct != null ? ` (${time.router_pct}%)` : "") : ""}</div>
        <div class="cx-ctx cx-time">${
          timeCols || '<div class="cx-ctx-legend muted">sesja z jednym requestem — nie ma odległości między requestami</div>'
        }</div>
        <div class="cx-ctx-legend muted">${timeLegend.join(" · ")}</div>
      </div>
      <div class="cx-chart cx-chart-wide">
        <div class="section-label">CZAS PO STRONIE ROUTERA${
          latMax > 0 ? ` · peak ${fmtMs(latMax)} · ${latency.length} z reply` : ""}</div>
        <div class="cx-ctx">${latBars
          || '<div class="cx-ctx-legend muted">żaden request z tego logu nie miał reply w logu</div>'}</div>
        <div class="cx-ctx-legend muted">wysokość = czas od wyboru hosta do reply · jaskrawszy = powyżej ${ROUTER_SLOW_MS / 1000} s · klik = skok do requesta</div>
      </div>
      <div class="cx-chart">
        <div class="section-label">TRYB YROUTERA</div>
        ${barList(charts.modes, "mode", "mode")}
      </div>
      <div class="cx-chart">
        <div class="section-label">PAMIĘĆ ROUTINGU</div>
        ${barList(charts.memory, "memory")}
        ${memoryNote(row)}
      </div>
      <div class="cx-chart">
        <div class="section-label">NAKŁAD MYŚLENIA</div>
        ${barList(charts.effort, "effort")}
        <div class="cx-ctx-legend muted">reasoning.effort, z którym CLI wysłało request</div>
      </div>
      <div class="cx-chart">
        <div class="section-label">NARZĘDZIA</div>
        ${barList(charts.tools, "name")}
      </div>
      <div class="cx-chart">
        <div class="section-label">TYP KOMEND</div>
        ${barList(charts.categories, "category")}
      </div>
      <div class="cx-chart">
        <div class="section-label">KODY WYJŚCIA KOMEND</div>
        ${barList(charts.exits, "code")}
      </div>`;
    if (els.chartsNote) {
      els.chartsNote.textContent = `${context.length} próbek · ${row.requests || 0} requestów · peak ${row.peak_items || 0} itemów`;
    }
  }

  // ------------------------------------------------------------------ drawer
  function openDrawer(title, body, kind, ref) {
    if (!els.drawer) return;
    state.drawer = { kind, ref };
    els.drawer.hidden = false;
    els.drawerTitle.textContent = title;
    els.drawerBody.innerHTML = body;
  }

  function closeDrawer() {
    state.drawer = null;
    if (els.drawer) els.drawer.hidden = true;
  }

  function stepPairs(step) {
    return [
      ["timestamp", esc(step.ts)],
      ["tryb", step.mode ? `<span class="badge ${modeClass(step.mode)}">${esc(step.mode)}</span>` : "—"],
      ["warstwa", esc(step.layer || "-")],
      ["similarity", step.similarity != null ? step.similarity : "—"],
      ["klasa", esc(step.class || "-")],
      ["powód", esc(step.reason || "-")],
      ["dowód", esc(step.evidence || "-")],
      ["memory", esc(step.memory || "-")],
      ...(step.memory_skip ? [[
        "pamięć zapisana",
        `<span class="warn">nie</span> · ${esc(step.memory_skip)}`,
      ]] : []),
      ["semantic", esc(step.semantic || "-")],
      ["gold label", esc(step.gold_label || "-")],
      ["zapisano w logu", esc(step.recorded_mode || "-") + (step.recorded_source ? ` (${esc(step.recorded_source)})` : "")],
      ["model requestu", esc(step.model)],
      ["itemy / delta", `${step.n_items} / +${step.delta}`],
      ...(step.effort ? [["effort", esc(step.effort)]] : []),
      // The CLI rewrites its own history when the window fills up; this says
      // why, and which strategy it reached for.
      ...(step.compaction ? [[
        "skompaktowanie",
        esc(Object.entries(step.compaction).map(([key, value]) => `${key}=${value}`).join(" · ")),
      ]] : []),
      ["narzędzia w requestcie", esc((step.tools || []).join(", "))],
      ["instrukcje", `${step.instructions_chars} znaków · ${esc(step.instructions_hash || "-")}`],
      ["źródło", `<span class="mono">${esc(step.source_name)}:${step.line}</span>`],
      ["run / turn / request", `${step.run} / ${step.turn} / #${step.seq}`],
      ["thread", `<span class="mono">${esc(step.thread)}</span>`],
      // The router's own number for this request, on every line it wrote about
      // it -- so the request can be grepped for in the log by this id.
      ...(step.request_id ? [[
        "request routera",
        `<span class="mono">${esc(step.request_id)}</span>`,
      ]] : []),
      // The other half of the same id: what the router did with the request the
      // payload says the agent sent.
      ...(step.router && step.router.endpoint && step.router.endpoint !== "-"
        ? [["ogłoszony", `<span class="mono">${esc(step.router.endpoint)}</span>`]] : []),
      ...(step.router && step.router.host && step.router.host !== "-" ? [[
        "obsłużone przez",
        `<span class="mono" title="${esc(step.router.host)}">${esc(String(step.router.host).replace(/^https?:\/\//, ""))}</span>`
        + (step.router.engine ? ` <span class="muted">${esc(step.router.engine)}</span>` : ""),
      ]] : []),
      ...(step.router && step.router.config_id && step.router.config_id !== "-"
        ? [[
          "config",
          `<span class="mono" title="${esc(step.router.config_id)}">${esc(step.router.config_id)}</span>`,
        ]] : []),
      ...(step.router && step.router.status != null ? [[
        "odpowiedź routera",
        `<span class="${step.router.status >= 400 ? "bad" : ""}">${esc(step.router.status)}</span>`
        + (step.router.duration_ms != null
          ? ` <span class="muted">· ${esc(fmtMs(step.router.duration_ms))} po stronie routera</span>`
          : ""),
      ]] : []),
      ...(step.router && (step.router.candidates || []).length
        ? [[
          "kandydatów",
          esc((step.router.candidates || []).join(", ")),
        ]] : []),
      ...(step.request_kind ? [["typ requestu", esc(step.request_kind)]] : []),
      ...(step.window != null ? [[
        "okno kontekstu",
        `#${step.window}${step.window_id ? ` · <span class="mono">${esc(step.window_id)}</span>` : ""}`,
      ]] : []),
      ...((step.repo || step.workspace_kind) ? [[
        "workspace",
        (step.repo
          ? `<span class="mono" title="${esc(step.repo)}">${esc(repoName(step.repo))}`
          : `<span class="mono">${esc(step.workspace_kind)}</span>`)
        + `${step.repo_commit ? `@${esc(step.repo_commit)}` : ""}${step.repo_dirty ? " *" : ""}</span>`
        + (step.repo_remote ? ` <span class="muted">${esc(step.repo_remote)}</span>` : ""),
      ]] : []),
      ...(step.history_init ? [["historia", esc(step.history_init)]] : []),
      ...(step.turn_start_epoch ? [[
        "start tury",
        esc(new Date(step.turn_start_epoch * 1000).toISOString().replace("T", " ").slice(0, 19)),
      ]] : []),
    ];
  }

  function openStep(seq) {
    const detail = state.detail || {};
    const step = (detail.steps || []).find((candidate) => candidate.seq === seq);
    if (!step) return;
    const cached = state.payloads[seq];
    openDrawer(
      `REQUEST #${seq} · ${step.short_ts}`,
      kvRows(stepPairs(step))
        + (step.prompt ? `<div class="cx-block"><div class="section-label">polecenie</div><div class="cx-block-text">${esc(clipText(step.prompt, 1200))}</div></div>` : "")
        + `<button type="button" class="cx-btn" data-act="payload" data-step="${seq}">`
        + `${cached ? "ukryj surowy payload" : "pobierz surowy payload"}</button>`
        + `<div class="cx-payload" data-payload="${seq}">${cached ? payloadHtml(cached) : ""}</div>`,
      "step",
      seq,
    );
    if (cached) togglePayload(seq);
  }

  function payloadHtml(body) {
    const payload = body.payload || {};
    const instructions = body.instructions || payload.instructions || "";
    const shown = Object.assign({}, payload);
    shown.instructions = instructions.length > 400
      ? `${instructions.slice(0, 400)} … (${instructions.length} znaków)`
      : instructions;
    return kvRows([
      ["pochodzenie", esc(body.origin || "-")],
      ["model", esc(payload.model || "-")],
      ["itemy input", String((payload.input || []).length)],
      ["narzędzia", esc((body.tools || []).join(", "))],
    ])
      + `<details class="cx-block"><summary>instrukcje (${instructions.length} znaków)</summary>`
      + `<pre class="mono">${esc(instructions)}</pre></details>`
      + `<details class="cx-block"><summary>payload JSON</summary>`
      + `<pre class="mono cx-json">${esc(JSON.stringify(shown, null, 1))}</pre></details>`;
  }

  function togglePayload(seq) {
    const holder = els.drawerBody.querySelector(`.cx-payload[data-payload="${seq}"]`);
    if (!holder) return;
    const cached = state.payloads[seq];
    if (cached) {
      holder.innerHTML = "";
      delete state.payloads[seq];
      return;
    }
    holder.innerHTML = '<div class="muted">czytanie payloadu…</div>';
    fetch(`/api/conversation/${encodeURIComponent(state.sessionId)}/request/${seq}/payload`, { cache: "no-store" })
      .then((response) => (response.ok ? response.json() : null))
      .then((body) => {
        if (!body || !body.payload) {
          holder.innerHTML = '<div class="muted">payload niedostępny (plik źródłowy usunięty?)</div>';
          return;
        }
        state.payloads[seq] = body;
        holder.innerHTML = payloadHtml(body);
      })
      .catch(() => { holder.innerHTML = '<div class="muted">błąd odczytu</div>'; });
  }

  function openItem(key) {
    const entry = state.textIndex.get(key);
    if (!entry) return;
    const out = entry.output || {};
    const title = entry.type === "function_call"
      ? `${entry.name || "tool"} · request #${entry.step}`
      : `${entry.type} · request #${entry.step}`;
    const pairs = [
      ["typ", esc(entry.type)],
      ["rola", esc(entry.role || "-")],
      ["narzędzie", esc(entry.name || "-")],
      ["kategoria", esc(entry.category || "-")],
      ["katalog", entry.cwd ? `<span class="mono">${esc(entry.cwd)}</span>` : "—"],
      ["exit code", out.exit_code != null ? out.exit_code : "—"],
      ["czas", out.wall_s != null ? `${out.wall_s}s` : "—"],
      ["tokeny", out.tokens != null ? out.tokens : "—"],
      ["wynik", out.lines != null ? `${out.lines} linii / ${out.chars || 0} znaków` : "—"],
      ["call_id", `<span class="mono">${esc(entry.call_id || "-")}</span>`],
      ["item id", `<span class="mono">${esc(entry.id || "-")}</span>`],
    ];
    const args = entry.args && Object.keys(entry.args).length
      ? `<div class="cx-block"><div class="section-label">argumenty</div>`
        + `<pre class="mono">${esc(JSON.stringify(entry.args, null, 1))}</pre></div>`
      : "";
    const text = out.text || entry.text || "";
    openDrawer(
      title,
      kvRows(pairs) + args
        + (text
          ? `<div class="cx-block"><div class="section-label">pełen tekst / wynik</div>`
            + `<pre class="mono">${esc(text)}</pre></div>`
          : ""),
      "item",
      key,
    );
  }

  // ------------------------------------------------------------------- data
  function detailKey(detail) {
    const row = (detail || {}).session || {};
    return `${row.requests}:${row.kb_total}:${((detail || {}).entries || []).length}:${row.end_ts}`;
  }

  function renderDetail() {
    renderSessionHead();
    renderTurns();
    renderRibbon();
    renderTimeline();
    renderCharts();
  }

  function refreshIndex(force) {
    const now = Date.now();
    if (!force && now - state.lastIndexFetch < INDEX_FETCH_MS) return;
    state.lastIndexFetch = now;
    fetch("/api/conversations", { cache: "no-store" })
      .then((response) => (response.ok ? response.json() : null))
      .then((body) => {
        if (!body) return;
        state.index = body;
        renderRail();
        renderMap();
        renderNote();
        renderHeaderChip();
      })
      .catch(() => { /* keep the previous list */ });
  }

  function refreshDetail(force) {
    if (!state.sessionId) return;
    const now = Date.now();
    if (!force && now - state.lastDetailFetch < DETAIL_FETCH_MS) return;
    state.lastDetailFetch = now;
    const wanted = state.sessionId;
    fetch(`/api/conversation/${encodeURIComponent(wanted)}`, { cache: "no-store" })
      .then((response) => (response.ok ? response.json() : null))
      .then((body) => {
        if (!body || state.sessionId !== wanted) return;
        const key = detailKey(body);
        state.detail = body;
        if (key !== state.detailKey) {
          state.detailKey = key;
          renderDetail();
        } else {
          // Same data: refresh only the cheap parts so the reader keeps their
          // place in a session that is still growing.
          renderSessionHead();
        }
      })
      .catch(() => { /* keep the previous detail */ });
  }

  function select(sessionId) {
    state.sessionId = sessionId;
    state.detail = null;
    state.detailKey = "";
    state.payloads = {};
    closeDrawer();
    renderRail();
    renderMap();
    renderDetail();
    refreshDetail(true);
  }

  function scrollToStep(seq) {
    if (!els.timeline) return null;
    const target = els.timeline.querySelector(`.cx-step[data-step="${seq}"]`);
    if (!target) return null;
    target.scrollIntoView({ block: "center", behavior: "smooth" });
    target.classList.add("flash");
    window.setTimeout(() => target.classList.remove("flash"), 1400);
    return target;
  }

  function jumpToStep(seq) {
    scrollToStep(seq);
    openStep(seq);
  }

  // ------------------------------------------------------------------ events
  if (els.rail) {
    els.rail.addEventListener("click", (event) => {
      const card = event.target.closest(".cx-card");
      if (card && card.dataset.session) select(card.dataset.session);
    });
  }

  if (els.map) {
    els.map.addEventListener("click", (event) => {
      const lane = event.target.closest(".cx-map-lane");
      if (lane && lane.dataset.session) select(lane.dataset.session);
    });
  }

  function onTimelineClick(event) {
    const node = event.target.closest("[data-kind]");
    if (!node) return;
    if (node.dataset.kind === "step") openStep(parseInt(node.dataset.step, 10));
    else if (node.dataset.kind === "item") openItem(node.dataset.key);
  }

  if (els.timeline) els.timeline.addEventListener("click", onTimelineClick);

  if (els.ribbon) {
    els.ribbon.addEventListener("click", (event) => {
      const rib = event.target.closest(".cx-rib");
      if (rib) jumpToStep(parseInt(rib.dataset.step, 10));
    });
  }

  if (els.charts) {
    els.charts.addEventListener("click", (event) => {
      const bar = event.target.closest(".ctx-bar, .cx-time-col");
      if (bar) jumpToStep(parseInt(bar.dataset.step, 10));
    });
  }

  if (els.turnbar) {
    els.turnbar.addEventListener("click", (event) => {
      const segment = event.target.closest(".cx-turnbar-seg");
      if (!segment) return;
      // Marked at once: a jump that lands inside the fold never fires a scroll.
      for (const other of els.turnbar.querySelectorAll(".cx-turnbar-seg")) {
        other.classList.toggle("is-active", other === segment);
      }
      scrollToStep(parseInt(segment.dataset.step, 10));
    });
  }

  let turnTick = false;
  if (els.timeline) {
    els.timeline.addEventListener("scroll", () => {
      if (turnTick) return;
      turnTick = true;
      window.requestAnimationFrame(() => { turnTick = false; markActiveTurn(); });
    });
  }

  if (els.drawerClose) els.drawerClose.addEventListener("click", closeDrawer);
  if (els.drawerBody) {
    els.drawerBody.addEventListener("click", (event) => {
      const button = event.target.closest('[data-act="payload"]');
      if (button) togglePayload(parseInt(button.dataset.step, 10));
    });
  }

  let searchTimer = 0;
  if (els.search) {
    els.search.addEventListener("input", () => {
      window.clearTimeout(searchTimer);
      searchTimer = window.setTimeout(() => {
        state.query = els.search.value.trim().toLowerCase();
        renderRail();
        renderTimeline();
      }, 160);
    });
  }
  if (els.sort) {
    els.sort.addEventListener("change", () => { state.sort = els.sort.value; renderRail(); });
  }
  const flagBindings = [
    [els.noAux, "noAux"], [els.turnsOnly, "turnsOnly"],
    [els.messagesOnly, "messagesOnly"],
    [els.noReasoning, "noReasoning"], [els.failedOnly, "failedOnly"],
  ];
  // `tylko tury` keeps prompts and commands, `tylko wiadomości` keeps prompts and
  // prose, so both checked at once empties the timeline: they un-toggle each other.
  const EXCLUSIVE_FLAGS = { turnsOnly: "messagesOnly", messagesOnly: "turnsOnly" };
  for (const [element, flag] of flagBindings) {
    if (!element) continue;
    element.addEventListener("change", () => {
      state.flags[flag] = element.checked;
      const rival = element.checked ? EXCLUSIVE_FLAGS[flag] : null;
      if (rival && els[rival]) {
        state.flags[rival] = false;
        els[rival].checked = false;
      }
      renderRail();
      renderTimeline();
    });
  }

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && state.drawer) closeDrawer();
  });

  window.setInterval(() => {
    if (!state.visible || document.hidden) return;
    refreshIndex(false);
    refreshDetail(false);
  }, INDEX_FETCH_MS);

  // -------------------------------------------------------------- public API
  function show() {
    state.visible = true;
    refreshIndex(true);
    if (state.sessionId) refreshDetail(true);
  }

  function hide() {
    state.visible = false;
  }

  window.LRV_CODEX_HISTORY = { show, hide, select, jumpToStep, openStep };

  // The tab bar may already be on this view (a stored hash) before this module
  // loaded, so take the first paint on our own.
  if (LRV.isActive && LRV.isActive("codex_history")) show();
})();
