from __future__ import annotations

import argparse
import json
import threading
import time
from pathlib import Path
from typing import Dict, Optional

import anyio
import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.responses import Response
from starlette.types import Scope

from .hosts import STALE_AFTER_S
from .state import MAX_EVENTS, DashboardState
from .watcher import LogWatcher

SSE_KEEPALIVE_S = 15.0

# The UI is edited in place and served straight from disk. Without an explicit
# directive browsers apply *heuristic* freshness, so a freshly served
# ``index.html`` can be paired with a cached ``app.js`` / ``style.css`` — which
# silently breaks the tab bar (markup without its behaviour or styling).
# ``no-cache`` means "always revalidate"; the ETag/Last-Modified already emitted
# by ``FileResponse`` makes the revalidation a cheap 304.
UI_CACHE_CONTROL = "no-cache"


class RevalidatingStaticFiles(StaticFiles):
    """Static UI files the browser always revalidates (304 when unchanged)."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        response.headers.setdefault("Cache-Control", UI_CACHE_CONTROL)
        return response


def find_web_dir() -> Path:
    here = Path(__file__).resolve()
    candidates = [
        here.parents[2] / "web",  # repo_root/web when src layout
        here.parents[1] / "web",
        Path.cwd() / "web",
    ]
    for c in candidates:
        if c.exists() and (c / "index.html").exists():
            return c
    raise FileNotFoundError(
        "Could not locate web/ directory. Run from repo root or install package properly."
    )


class AppContext:
    """Owns the watched log, the aggregate state and the update notifications.

    Deltas are addressed by a monotonically growing ``version``; every connected
    SSE client keeps its own cursor on the server side, so a browser tab that
    lags behind simply receives the window of lines it missed (or a full
    snapshot when it fell behind the retention window).
    """

    def __init__(
        self,
        log_path: str,
        follow: bool = True,
        read_from_start: bool = True,
        session_gap_s: float = 120.0,
        poll_interval: float = 0.5,
        max_events: int = MAX_EVENTS,
        stale_after_s: float = STALE_AFTER_S,
        conversations: Optional[str] = None,
        payloads_dir: Optional[str] = None,
    ) -> None:
        self.log_path = str(Path(log_path).resolve())
        # The codex-agent corpus: a log file (or a directory of rotated logs)
        # to scan for request bodies, and/or a directory of exported
        # codex_payload_NNN.json documents. Both are optional; the tail alone
        # still fills the index with whatever this log carries.
        self.conversations_path = str(Path(conversations).resolve()) if conversations else None
        self.payloads_dir_path = str(Path(payloads_dir).resolve()) if payloads_dir else None
        self.follow = follow
        self.read_from_start = read_from_start
        self.session_gap_s = session_gap_s
        self.poll_interval = poll_interval
        self.state = DashboardState(
            session_gap_s=session_gap_s,
            max_events=max_events,
            stale_after_s=stale_after_s,
        )
        self.lock = threading.Lock()
        self.condition = threading.Condition(self.lock)
        self.version = 0
        self.raw_total = 0
        self.watcher: Optional[LogWatcher] = None
        self.state.conversations.live_source = self.log_path

    # ------------------------------------------------------------ ingestion
    def handle_line(self, line: str, line_no: int) -> None:
        with self.condition:
            self.state.add_raw_line(line)
            self.raw_total += 1
            self.state.add_request_line(line, line_no=line_no)
            self.version += 1
            self.condition.notify_all()

    # -------------------------------------------------------------- cursors
    def cursor(self) -> Dict:
        with self.lock:
            return self._cursor_locked()

    def _cursor_locked(self) -> Dict:
        return {
            "version": self.version,
            "raw": self.raw_total,
            "events": self.state.total_events,
            "requests": self.state.requests.created_total,
            # A request is opened by its ``[POST]`` and finished by its reply,
            # so "how many arrived" is not enough to say what a client is owed:
            # the revision says what changed since it last looked.
            "rev": self.state.requests.revision,
        }

    def _delta_locked(self, since: Dict) -> Dict:
        raw_lines = list(self.state.raw_lines)
        events = self.state.events
        requests = self.state.requests.requests

        new_raw_count = self.raw_total - since.get("raw", 0)
        new_event_count = self.state.total_events - since.get("events", 0)
        new_request_count = self.state.requests.created_total - since.get("requests", 0)
        revision = int(since.get("rev", 0) or 0)

        def window(items, count):
            if count <= 0:
                return []
            if count >= len(items):
                return list(items)
            return list(items[-count:])

        # Everything created since the cursor, plus everything it was already
        # told about but has not seen finished: the decision, the backend and
        # the reply all land after the request that announces them.
        by_seq = {record.seq: record for record in requests}
        picked = {record.seq for record in self.state.requests.changed(revision)}
        picked.update(record.seq for record in window(requests, new_request_count))
        changed_requests = [by_seq[seq] for seq in sorted(picked) if seq in by_seq]

        announced = window(events, new_event_count)
        seen = {ev.get("seq") for ev in announced}
        answered = [
            ev for ev in self.state.changed_events(revision) if ev.get("seq") not in seen
        ]

        delta = self.state.aggregates()
        delta.update(
            {
                "kind": "delta",
                "cursor": self._cursor_locked(),
                "raw_lines": window(raw_lines, new_raw_count),
                "events": list(announced) + answered,
                "requests": [r.to_dict() for r in changed_requests],
            }
        )
        return delta

    def wait_for_update(self, since: Dict, timeout: float = SSE_KEEPALIVE_S):
        deadline = time.monotonic() + timeout
        with self.condition:
            while self.version == since.get("version", -1):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self.condition.wait(remaining)
            return self._delta_locked(since)

    def events(self, after: int = 0, limit: Optional[int] = None) -> Dict:
        """Retained routing decisions, oldest first, for step-by-step replay.

        The SSE snapshot only carries what a live view needs; the replay UI
        walks the whole retained window, so it pages through here instead.
        ``after`` keeps events with a higher ``seq`` (forward paging) and
        ``limit`` caps how many are returned per page.
        """
        with self.lock:
            retained = list(self.state.events)
            window = [ev for ev in retained if int(ev.get("seq", 0)) > int(after)]
            if limit is not None:
                window = window[: int(limit)]
            payload = {
                "events": window,
                "total": self.state.total_events,
                "retained": len(retained),
                "first_seq": int(retained[0]["seq"]) if retained else 0,
                "max_events": self.state.max_events,
                "session_gap_s": self.state.session_gap_s,
                "cursor": self._cursor_locked(),
            }
        return payload

    def hosts(self) -> Dict:
        """Full host availability detail (per-probe history, all incidents).

        ``/api/state`` and the SSE stream carry the compact host view; this is
        the on-demand deep view used by the live monitor's detail panel.
        """
        with self.lock:
            snap = self.state.hosts.snapshot()
        snap["log_path"] = self.log_path
        return snap

    def knowledge(self) -> Dict:
        """Full agentic-knowledge detail (feeds, entries, failures).

        Mirrors :meth:`hosts`: the SSE payload keeps the compact counters, this
        endpoint carries the recent-line feeds the knowledge tab renders.
        """
        with self.lock:
            snap = self.state.knowledge.snapshot()
        snap["log_path"] = self.log_path
        return snap

    def diagnostics(self) -> Dict:
        """Full diagnostics view (incident feed, services detail)."""
        with self.lock:
            snap = self.state.diagnostics.snapshot()
        snap["log_path"] = self.log_path
        snap["lines"] = self.state.line_view()
        return snap

    def conversations(self) -> Dict:
        """Session rail: one compact row per agent session, plus scan progress.

        Deliberately *not* part of the SSE snapshot: the index can hold thousands
        of requests and the tab polls it while it is visible, the same split
        ``/api/hosts`` and ``/api/knowledge`` use.
        """
        snap = self.state.conversations.snapshot()
        snap["log_path"] = self.log_path
        snap["conversations_path"] = self.conversations_path
        snap["payloads_dir"] = self.payloads_dir_path
        return snap

    def conversation(self, session_id: str) -> Optional[Dict]:
        """One session: steps, runs, the reconstructed item history, charts.

        The steps are rebuilt from the payloads and the request records from the
        routing model; the id both were written under is what ties a step to the
        request the router announced, chose a host for and answered.
        """
        snap = self.state.conversations.conversation(
            session_id, outcomes=self.state.requests.by_request_id()
        )
        if snap is None:
            return None
        snap["log_path"] = self.log_path
        return snap

    def conversation_request(self, session_id: str, seq: int) -> Optional[Dict]:
        """The raw request body behind one step (drawer deep-dive)."""
        snap = self.state.conversations.request_payload(session_id, seq)
        if snap is None:
            return None
        snap["log_path"] = self.log_path
        return snap

    def snapshot(self) -> Dict:
        with self.lock:
            snap = self.state.snapshot()
            snap["cursor"] = self._cursor_locked()
        snap["log_path"] = self.log_path
        snap["follow"] = self.follow
        snap["session_gap_s"] = self.session_gap_s
        return snap

    # ------------------------------------------------------------- lifecycle
    def start(self) -> None:
        self.watcher = LogWatcher(
            self.log_path,
            on_line=self.handle_line,
            poll_interval=self.poll_interval,
            read_from_start=self.read_from_start,
            follow=self.follow,
            on_done=self.end_of_log,
        )
        self.watcher.start()
        self.start_scan()

    def start_scan(self) -> None:
        """Index the configured corpus off the request path.

        A corpus is hundreds of MB of request bodies, so it is walked on its own
        thread; the tab shows the progress from ``/api/conversations`` instead of
        blocking the first paint.
        """
        index = self.state.conversations
        if not (self.payloads_dir_path or self.conversations_path):
            return

        def run() -> None:
            if self.payloads_dir_path:
                index.scan_payloads_dir(self.payloads_dir_path, progress=True)
            elif self.conversations_path:
                index.scan(self.conversations_path, progress=True)

        threading.Thread(target=run, name="conversation-scan", daemon=True).start()

    def end_of_log(self) -> None:
        """Close the block a finished log ended inside.

        A traceback is only parsed once the record above it is followed by the
        *next* record -- that is what ends the block -- so a log that ends with
        one would never have it read. With ``--no-follow`` the file is finished,
        so the block can be closed here instead of waiting for a line that will
        not come. A log that is still being followed waits: a block closed on a
        poll boundary would be split by the lines that arrive after it.
        """
        with self.condition:
            self.state.diagnostics.tracebacks.flush()
            self.version += 1
            self.condition.notify_all()

    def stop(self) -> None:
        if self.watcher:
            self.watcher.stop()
        with self.condition:
            self.condition.notify_all()


def format_sse(event: str, data: Dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def create_app(
    log_path: str,
    follow: bool = True,
    read_from_start: bool = True,
    session_gap_s: float = 120.0,
    poll_interval: float = 0.5,
    max_events: int = MAX_EVENTS,
    stale_after_s: float = STALE_AFTER_S,
    conversations: Optional[str] = None,
    payloads_dir: Optional[str] = None,
) -> FastAPI:
    web_dir = find_web_dir()
    ctx = AppContext(
        log_path=log_path,
        follow=follow,
        read_from_start=read_from_start,
        session_gap_s=session_gap_s,
        poll_interval=poll_interval,
        max_events=max_events,
        stale_after_s=stale_after_s,
        conversations=conversations,
        payloads_dir=payloads_dir,
    )
    app = FastAPI(title="LLM Router Log Viz")
    app.state.ctx = ctx

    @app.on_event("startup")
    async def _startup() -> None:
        ctx.start()

    @app.on_event("shutdown")
    async def _shutdown() -> None:
        ctx.stop()

    @app.get("/api/health")
    async def health():
        return {"status": "ok"}

    @app.get("/api/state")
    async def state():
        return ctx.snapshot()

    @app.get("/api/hosts")
    async def hosts():
        return ctx.hosts()

    @app.get("/api/knowledge")
    async def knowledge():
        return ctx.knowledge()

    @app.get("/api/diagnostics")
    async def diagnostics():
        return ctx.diagnostics()

    @app.get("/api/conversations")
    async def conversations():
        return ctx.conversations()

    @app.get("/api/conversation/{session_id}")
    async def conversation(session_id: str):
        detail = ctx.conversation(session_id)
        if detail is None:
            raise HTTPException(status_code=404, detail=f"unknown session {session_id}")
        return detail

    @app.get("/api/conversation/{session_id}/request/{seq}/payload")
    async def conversation_request(session_id: str, seq: int):
        detail = ctx.conversation_request(session_id, seq)
        if detail is None:
            raise HTTPException(status_code=404, detail=f"unknown request {session_id}#{seq}")
        return detail

    @app.get("/api/events")
    async def events(
        after: int = Query(0, ge=0, description="Only return decisions with a higher seq"),
        limit: Optional[int] = Query(None, ge=1, description="Max decisions per page"),
    ):
        return ctx.events(after=after, limit=limit)

    @app.get("/api/stream")
    async def stream(request: Request):
        async def generate():
            cursor = ctx.cursor()
            yield format_sse("full", ctx.snapshot())
            while True:
                if await request.is_disconnected():
                    break
                delta = await anyio.to_thread.run_sync(ctx.wait_for_update, cursor, SSE_KEEPALIVE_S)
                if delta is None:
                    yield ": keepalive\n\n"
                    continue
                yield format_sse("delta", delta)
                cursor = delta["cursor"]

        return StreamingResponse(
            generate(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/")
    async def index():
        return FileResponse(
            web_dir / "index.html",
            headers={"Cache-Control": UI_CACHE_CONTROL},
        )

    app.mount("/", RevalidatingStaticFiles(directory=str(web_dir), html=True), name="web")
    return app


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Live dashboard for LLM Router Codex routing logs")
    p.add_argument("--log", required=True, help="Path to router log file to watch")
    p.add_argument("--host", default="127.0.0.1", help="Host to bind (default: 127.0.0.1)")
    p.add_argument("--port", type=int, default=8787, help="Port to bind (default: 8787)")
    p.add_argument("--no-follow", action="store_true", help="Read existing log content but do not follow")
    p.add_argument("--read-from-end", action="store_true", help="Start reading only new lines")
    p.add_argument(
        "--session-gap",
        type=float,
        default=120.0,
        help="Idle time (seconds) that starts a new session (default: 120)",
    )
    p.add_argument(
        "--max-events",
        type=int,
        default=MAX_EVENTS,
        help=f"Routing decisions kept in memory for replay (default: {MAX_EVENTS})",
    )
    p.add_argument(
        "--probe-stale-after",
        type=float,
        default=STALE_AFTER_S,
        help=(
            "Seconds without a provider-monitor probe after which a host stops "
            f"being reported as up/down (default: {STALE_AFTER_S})"
        ),
    )
    p.add_argument(
        "--poll-interval",
        type=float,
        default=0.5,
        help="Log poll interval in seconds (default: 0.5)",
    )
    p.add_argument(
        "--conversations",
        default=None,
        help=(
            "Agent-history corpus: a router log file or a directory of rotated "
            "logs whose request bodies are scanned for agent sessions"
        ),
    )
    p.add_argument(
        "--payloads-dir",
        default=None,
        help=(
            "Directory of exported codex_payload_NNN.json documents "
            "(llm-router-plugins payload_parser output); wins over --conversations"
        ),
    )
    return p


def main(argv: Optional[list[str]] = None) -> None:
    args = build_arg_parser().parse_args(argv)
    app = create_app(
        log_path=args.log,
        follow=not args.no_follow,
        read_from_start=not args.read_from_end,
        session_gap_s=args.session_gap,
        poll_interval=args.poll_interval,
        max_events=args.max_events,
        stale_after_s=args.probe_stale_after,
        conversations=args.conversations,
        payloads_dir=args.payloads_dir,
    )
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
