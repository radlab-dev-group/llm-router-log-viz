"""Backend host availability read from provider-monitor log lines.

The router probes every configured backend on a fixed cadence and logs the
verdict. This module turns that stream into per-host availability state —
grouped by model — for the ``live_monitor`` tab:

.. code-block:: text

    [provider-monitor.status] <config_id> [<probe_url>] model=<model> status=true reason=ok
    [provider-monitor.status] <config_id> [<probe_url>] model=<model> status=false reason=unreachable (ConnectionError)
    [provider-monitor.status] <config_id> [<probe_url>] model=<model> status=unchanged reason=unreachable (ConnectionError) (transient, 1/2)
    [provider-monitor] provider unavailable model=<model> id=<config_id> probe_url=<url> reason=unreachable (ConnectionError)
    [provider-monitor] keys to check: ['monitor:providers:qwen/Qwen3.8-27B', ...]
    [keep-alive] _is_host_free current_model='<m>' requested_model='<m>' host=<http://host:port>
    Resetting dropped connection: <ip>
    Starting new HTTP connection (n): <ip>:<port>
    http://<ip>:<port> "<METHOD> <path> HTTP/1.1" <status> <bytes>

``status=unchanged`` is *not* a verdict: the probe failed but the router did
not change the provider state (transient failure). Those probes are counted
separately and never flip a host.

The ``_is_host_free`` line is not one either — it is the *question* the load
balancer asks a moment before answering it, so the verdict is recomputed here
from the two models it prints (:func:`occupancy_of`).

The last three shapes are urllib3's connection pool, which says how much of the
fleet's traffic rides a connection that survived: a dropped connection is reset
before the call that replaces it names the port, so the two are read together.

Parsing is tolerant: anything unrecognised yields ``None`` and is ignored.
"""
from __future__ import annotations

import re
from collections import Counter, deque
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from .parser import extract_timestamp, strip_request_context

STATUS_MARKER = "[provider-monitor.status]"
MONITOR_MARKER = "[provider-monitor]"
KEEP_ALIVE_MARKER = "[keep-alive]"

# Per-host retention: enough for a sparkline / incident list, small enough to
# keep the SSE payload cheap.
MAX_PROBES_PER_HOST = 80
MAX_INCIDENTS_PER_HOST = 20
# Dropped connections wait for the call that replaces them to name their port,
# so the queue only has to be deeper than one interleaved burst of resets.
MAX_PENDING_RESETS = 32
# A host that has not been probed for this long (measured on the *log* clock,
# so old logs replay faithfully) is reported as stale instead of up/down.
STALE_AFTER_S = 120.0

# Sparkline alphabet for the compact (SSE) host view.
_OUTCOME_CHAR = {"ok": "o", "failed": "f", "unchanged": "u"}

_STATUS_RE = re.compile(r"status=(?P<status>true|false|unchanged)(?:\s+reason=(?P<reason>.*))?$")
_TRANSIENT_RE = re.compile(r"\(transient[^)]*\)")
_KV_RE = re.compile(r"(?P<key>[a-zA-Z_]+)=(?P<value>\S+)")
_UNAVAILABLE_RE = re.compile(r"provider\s+unavailable\b(?P<kv>.*)$", re.IGNORECASE)
_KEEP_ALIVE_RE = re.compile(
    r"_is_host_free\s+current_model='(?P<current>[^']*)'\s+"
    r"requested_model='(?P<requested>[^']*)'\s+host=(?P<host>\S+)"
)
_KEYS_RE = re.compile(r"keys to check:\s*\[(?P<keys>[^\]]*)\]")
_POOL_RESET_RE = re.compile(r"Resetting dropped connection:\s*(?P<host>\S+)")
_POOL_OPEN_RE = re.compile(
    r"Starting new HTTP connection(?:\s*\((?P<attempt>\d+)\))?:\s*"
    r"(?P<host>[^\s:]+)(?::(?P<port>\d+))?"
)
_POOL_CALL_RE = re.compile(
    r"(?P<scheme>https?)://(?P<host>[^\s:/]+)(?::(?P<port>\d+))?\s+"
    r'"(?P<method>[A-Z]+)\s+(?P<path>\S+)\s+HTTP/[^"]*"\s+(?P<status>\d{3})'
)
# The load balancer names the backend it picked (and its engine), which the
# monitor lines never do: keeps the host inventory complete.
_BACKEND_RE = re.compile(
    r"Request model (?P<model>\S+) with config id: (?P<config_id>\S+)\s*"
    r"\[(?P<engine>[^:\]]+):\s*(?P<host>[^\]\s]+)\]"
)
_HEALTH_SUFFIX = "/health"

_TS_FORMATS = (
    "%Y-%m-%d %H:%M:%S,%f",
    "%Y-%m-%d %H:%M:%S.%f",
    "%Y-%m-%dT%H:%M:%S,%f",
    "%Y-%m-%dT%H:%M:%S.%f",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S",
)


def parse_ts_epoch(ts: str) -> Optional[float]:
    """Epoch seconds for a log timestamp, or ``None`` when unparseable."""
    if not ts:
        return None
    normalized = ts.strip().replace("T", " ")
    for fmt in _TS_FORMATS:
        try:
            return datetime.strptime(normalized, fmt).timestamp()
        except ValueError:
            continue
    return None


def _kv(payload: str) -> Dict[str, str]:
    return {m.group("key"): m.group("value") for m in _KV_RE.finditer(payload)}


def normalize_url(url: str) -> str:
    """Trim a trailing slash and the ``/health`` probe path for display."""
    url = (url or "").strip().rstrip("/")
    url = url.removesuffix(_HEALTH_SUFFIX)
    return url


def host_label(url: str) -> str:
    """``http://10.0.0.6:7000`` -> ``10.0.0.6:7000``."""
    return normalize_url(url).split("://", 1)[-1]


def _split_endpoint(url: str) -> Tuple[str, str]:
    """``http://10.0.0.6:7000`` -> ``("10.0.0.6", "7000")``; no port -> ``""``."""
    host = (url or "").split("://", 1)[-1]
    ip, sep, port = host.rpartition(":")
    return (ip, port) if sep else (host, "")


def occupancy_of(current_model: str, requested_model: str) -> str:
    """The verdict ``_is_host_free`` reaches, which the log line never prints.

    The strategy logs the question and then returns
    ``(not current_model) or (current_model == requested_model)``, so a host
    holding nothing *and* a host already parked on the requested model are both
    free — the second being the warm case the balancer is looking for. Only a
    host parked on something else sends it to look elsewhere. Reading the two
    models as "busy when equal" inverts the verdict, which is what a fleet where
    every request reuses the same model used to report.
    """
    current = (current_model or "").strip()
    if not current:
        return "empty"
    return "warm" if current == (requested_model or "").strip() else "occupied"


# --------------------------------------------------------------- line parsing
def parse_status_probe_line(line: str, line_no: int = 0) -> Optional[Dict]:
    """Parse a ``[provider-monitor.status]`` probe verdict."""
    if STATUS_MARKER not in line:
        return None
    payload = line[line.index(STATUS_MARKER) + len(STATUS_MARKER):].strip()
    match = _STATUS_RE.search(payload)
    if match is None:
        return None
    fields = _kv(payload)
    raw_status = match.group("status")
    reason = (match.group("reason") or "-").strip()
    transient = bool(_TRANSIENT_RE.search(reason))
    reason = _TRANSIENT_RE.sub("", reason).strip() or "-"
    head = payload.split(None, 1)[0] if payload else ""
    ts = extract_timestamp(line)
    return {
        "kind": "status_probe",
        "config_id": head if not head.startswith("http") else "",
        "probe_url": normalize_url(_bracket_url(payload)),
        "model": fields.get("model", ""),
        "raw_status": raw_status,
        "reason": reason,
        "transient": transient,
        "ts": ts,
        "ts_epoch": parse_ts_epoch(ts),
        "raw": line.rstrip("\n"),
        "line_no": line_no,
    }


def _bracket_url(payload: str) -> str:
    match = re.search(r"\[(?P<url>https?://[^\]]+)\]", payload)
    return match.group("url") if match else ""


def parse_unavailable_line(line: str, line_no: int = 0) -> Optional[Dict]:
    """Parse the ``[provider-monitor] provider unavailable ...`` warning."""
    if MONITOR_MARKER not in line or STATUS_MARKER in line:
        return None
    payload = line[line.index(MONITOR_MARKER) + len(MONITOR_MARKER):].strip()
    match = _UNAVAILABLE_RE.search(payload)
    if match is None:
        return None
    fields = _kv(match.group("kv"))
    # reason is the last field and may contain spaces and parentheses.
    tail = re.search(r"\breason=(?P<reason>.*)$", match.group("kv"))
    reason = tail.group("reason").strip() if tail else fields.get("reason", "-")
    ts = extract_timestamp(line)
    return {
        "kind": "unavailable",
        "config_id": fields.get("id", ""),
        "probe_url": normalize_url(fields.get("probe_url", "")),
        "model": fields.get("model", ""),
        "reason": reason or "-",
        "transient": False,
        "ts": ts,
        "ts_epoch": parse_ts_epoch(ts),
        "raw": line.rstrip("\n"),
        "line_no": line_no,
    }


def parse_keep_alive_line(line: str, line_no: int = 0) -> Optional[Dict]:
    """Parse ``[keep-alive] _is_host_free ...`` (which host holds which model)."""
    if KEEP_ALIVE_MARKER not in line or "keep-alive-monitor" in line:
        return None
    match = _KEEP_ALIVE_RE.search(line)
    if match is None:
        return None
    ts = extract_timestamp(line)
    return {
        "kind": "keep_alive",
        "current_model": match.group("current"),
        "requested_model": match.group("requested"),
        "host": normalize_url(match.group("host")),
        "ts": ts,
        "ts_epoch": parse_ts_epoch(ts),
        "raw": line.rstrip("\n"),
        "line_no": line_no,
    }


def parse_monitored_models_line(line: str, line_no: int = 0) -> Optional[Dict]:
    """Parse ``[provider-monitor] keys to check: [...]``."""
    if MONITOR_MARKER not in line or STATUS_MARKER in line:
        return None
    match = _KEYS_RE.search(line)
    if match is None:
        return None
    models = [m for m in re.findall(r"'monitor:providers:([^']*)'", match.group("keys"))]
    ts = extract_timestamp(line)
    return {
        "kind": "monitored_models",
        "models": models,
        "ts": ts,
        "ts_epoch": parse_ts_epoch(ts),
        "raw": line.rstrip("\n"),
        "line_no": line_no,
    }


def parse_backend_line(line: str, line_no: int = 0) -> Optional[Dict]:
    """Parse ``Request model ... with config id: ... [engine: http://host]``."""
    match = _BACKEND_RE.search(line)
    if match is None:
        return None
    ts = extract_timestamp(line)
    return {
        "kind": "backend",
        "config_id": match.group("config_id"),
        "engine": match.group("engine").strip(),
        "host": normalize_url(match.group("host")),
        "model": match.group("model"),
        "ts": ts,
        "ts_epoch": parse_ts_epoch(ts),
        "raw": line.rstrip("\n"),
        "line_no": line_no,
    }


def parse_pool_line(line: str, line_no: int = 0) -> Optional[Dict]:
    """Parse urllib3's connection-pool bookkeeping around one call.

    Three shapes, in the order they appear: the pool hands out a connection it
    has already lost (``Resetting dropped connection: <ip>`` — no port), it
    opens a fresh TCP connection when it has nothing left to hand out
    (``Starting new HTTP connection (2): <ip>:<port>``), and the call itself is
    logged with its URL. Only the first carries no port, so the port of a
    dropped connection is read from the call that replaces it.
    """
    kind = "pool_reset"
    match = _POOL_RESET_RE.search(line)
    if match is None:
        kind, match = "pool_open", _POOL_OPEN_RE.search(line)
    if match is None:
        kind, match = "pool_call", _POOL_CALL_RE.search(line)
    if match is None:
        return None
    groups = match.groupdict()
    ts = extract_timestamp(line)
    return {
        "kind": kind,
        "host": groups.get("host") or "",
        "port": groups.get("port") or "",
        "attempt": int(groups["attempt"]) if groups.get("attempt") else None,
        "method": groups.get("method") or "",
        "path": groups.get("path") or "",
        "status": int(groups["status"]) if groups.get("status") else None,
        "ts": ts,
        "ts_epoch": parse_ts_epoch(ts),
        "raw": line.rstrip("\n"),
        "line_no": line_no,
    }


def parse_host_line(line: str, line_no: int = 0) -> Optional[Dict]:
    """Classify one line as host evidence, or ``None``.

    The router's request marker comes off first: a probe reads
    ``status=true reason=ok`` to the end of the line, and the marker would
    become the reason every host reported.
    """
    line = strip_request_context(line)
    for parse in (
        parse_status_probe_line,
        parse_unavailable_line,
        parse_monitored_models_line,
        parse_keep_alive_line,
        parse_backend_line,
        parse_pool_line,
    ):
        payload = parse(line, line_no=line_no)
        if payload is not None:
            return payload
    return None


# ------------------------------------------------------------------- records
@dataclass
class Probe:
    ts: str
    ts_epoch: Optional[float]
    outcome: str  # ok | failed | unchanged
    reason: str = "-"
    transient: bool = False

    def to_dict(self) -> Dict:
        return {
            "ts": self.ts,
            "ts_epoch": self.ts_epoch,
            "outcome": self.outcome,
            "reason": self.reason,
            "transient": self.transient,
        }


@dataclass
class HostRecord:
    """Availability state for one backend host."""

    key: str
    config_id: str = ""
    host_url: str = ""
    model: str = "-"
    engine: str = "-"
    status: str = "unknown"  # up | down | unknown
    first_seen_ts: str = ""
    last_seen_ts: str = ""
    last_reason: str = "-"
    last_transient: bool = False
    probe_count: int = 0
    ok_count: int = 0
    failed_count: int = 0
    unchanged_count: int = 0
    unavailable_count: int = 0
    healthy_streak: int = 0
    unhealthy_streak: int = 0
    incident_count: int = 0
    #: urllib3 connection pool: how often a connection to this host was found
    #: dead and had to be replaced, and how often a fresh one was opened.
    conn_resets: int = 0
    conn_opens: int = 0
    conn_last_ts: str = ""
    conn_last_epoch: Optional[float] = None
    incidents: List[Dict] = field(default_factory=list)
    probes: deque = field(default_factory=lambda: deque(maxlen=MAX_PROBES_PER_HOST))
    keep_alive: Optional[Dict] = None
    seen_in_traffic: bool = False
    first_seen_epoch: Optional[float] = None
    last_seen_epoch: Optional[float] = None
    last_ok_epoch: Optional[float] = None
    last_failed_epoch: Optional[float] = None

    # -- derived
    @property
    def availability_pct(self) -> Optional[float]:
        verdicts = self.ok_count + self.failed_count
        if not verdicts:
            return None
        return round(100.0 * self.ok_count / verdicts, 1)

    @property
    def open_incident(self) -> Optional[Dict]:
        for incident in reversed(self.incidents):
            if incident.get("status") == "open":
                return incident
        return None

    @property
    def probe_interval_s(self) -> Optional[float]:
        """Mean gap between the probes kept in the window (cadence readout)."""
        stamps = [p.ts_epoch for p in self.probes if p.ts_epoch is not None]
        if len(stamps) < 2:
            return None
        span = stamps[-1] - stamps[0]
        if span <= 0:
            return None
        return round(span / (len(stamps) - 1), 2)

    def history(self) -> str:
        """Probe outcomes as one char per probe: ``o`` ok, ``f`` failed, ``u`` no verdict."""
        return "".join(_OUTCOME_CHAR.get(p.outcome, "?") for p in self.probes)

    def to_dict(self, detailed: bool = True) -> Dict:
        incident = self.open_incident
        data = {
            "key": self.key,
            "config_id": self.config_id,
            "host_url": self.host_url,
            "label": host_label(self.host_url) or self.config_id or self.key,
            "model": self.model,
            "engine": self.engine,
            "status": self.status,
            "first_seen_ts": self.first_seen_ts,
            "last_seen_ts": self.last_seen_ts,
            "last_reason": self.last_reason,
            "last_transient": self.last_transient,
            "probe_count": self.probe_count,
            "ok_count": self.ok_count,
            "failed_count": self.failed_count,
            "unchanged_count": self.unchanged_count,
            "unavailable_count": self.unavailable_count,
            "healthy_streak": self.healthy_streak,
            "unhealthy_streak": self.unhealthy_streak,
            "availability_pct": self.availability_pct,
            "probe_interval_s": self.probe_interval_s,
            "incident_count": self.incident_count,
            "open_incident": dict(incident) if incident else None,
            "keep_alive": self.keep_alive,
            "seen_in_traffic": self.seen_in_traffic,
            "conn_resets": self.conn_resets,
            "conn_opens": self.conn_opens,
            "conn_last_ts": self.conn_last_ts,
            "incidents": [dict(i) for i in self.incidents],
            "history": self.history(),
        }
        if detailed:
            data["probes"] = [probe.to_dict() for probe in self.probes]
        else:
            # SSE payload: the sparkline string plus the tail of the incident
            # list is enough; full detail lives behind GET /api/hosts.
            data["incidents"] = data["incidents"][-2:]
        return data


# ------------------------------------------------------------------ registry
class HostRegistry:
    """Correlates provider-monitor lines into per-host availability records.

    Hosts are keyed by config id when the log provides one; keep-alive lines
    only name a URL, so a URL index folds them onto the same record instead of
    creating a shadow host.
    """

    def __init__(self, stale_after_s: float = STALE_AFTER_S) -> None:
        self.stale_after_s = float(stale_after_s)
        self.hosts: Dict[str, HostRecord] = {}
        self.order: List[str] = []
        self._by_url: Dict[str, str] = {}
        # urllib3 names a dropped connection by address only, and several hosts
        # can share one address, so resets wait for the call that follows.
        self._by_ip: Dict[str, Dict[str, str]] = {}
        self._pending_resets: deque = deque(maxlen=MAX_PENDING_RESETS)
        self.pool_resets: int = 0
        self.pool_opens: int = 0
        self.monitored_models: List[str] = []
        self.last_activity_epoch: Optional[float] = None

    # -------------------------------------------------------------- identity
    def _touch_clock(self, epoch: Optional[float]) -> None:
        if epoch is None:
            return
        if self.last_activity_epoch is None or epoch > self.last_activity_epoch:
            self.last_activity_epoch = epoch

    def _new_record(self, key: str, payload: Dict) -> HostRecord:
        rec = HostRecord(key=key)
        if not key.startswith("http"):
            rec.config_id = key
        self.hosts[key] = rec
        self.order.append(key)
        return rec

    def _resolve(self, config_id: str, url: str, payload: Dict) -> HostRecord:
        """Find or create the record a monitor line belongs to.

        ``unavailable`` warnings and keep-alive lines can arrive before the
        first ``status`` probe, so a URL-keyed record created by them is merged
        into the config-id record as soon as one shows up.
        """
        url_rec = self.hosts.get(self._by_url.get(url, "")) if url else None
        if config_id:
            rec = self.hosts.get(config_id)
            if rec is None:
                rec = self._new_record(config_id, payload)
            if url_rec is not None and url_rec is not rec:
                self._merge(url_rec, rec)
            return rec
        if url_rec is not None:
            return url_rec
        return self._new_record(url, payload)

    def _merge(self, source: HostRecord, target: HostRecord) -> None:
        """Fold a URL-keyed record into its config-id twin.

        Happens when a keep-alive/``unavailable`` line names only a host URL and
        the first ``status`` probe for the same backend shows up later; without
        this the host would appear twice, once with no verdicts.
        """
        for name in (
            "probe_count", "ok_count", "failed_count", "unchanged_count",
            "unavailable_count", "incident_count", "conn_resets", "conn_opens",
        ):
            setattr(target, name, getattr(target, name) + getattr(source, name))
        target.healthy_streak = max(target.healthy_streak, source.healthy_streak)
        target.unhealthy_streak = max(target.unhealthy_streak, source.unhealthy_streak)
        if target.status == "unknown":
            target.status = source.status
        for name in ("host_url", "model", "engine", "last_reason"):
            if target.__dict__[name] in ("", "-") and source.__dict__[name] not in ("", "-"):
                target.__dict__[name] = source.__dict__[name]
        if not target.first_seen_ts or (source.first_seen_ts and source.first_seen_ts < target.first_seen_ts):
            target.first_seen_ts = source.first_seen_ts
        target.last_seen_ts = max(source.last_seen_ts, target.last_seen_ts)
        if source.conn_last_ts > target.conn_last_ts:
            target.conn_last_ts = source.conn_last_ts
        for name in ("last_seen_epoch", "last_ok_epoch", "last_failed_epoch", "conn_last_epoch"):
            pair = [v for v in (source.__dict__[name], target.__dict__[name]) if v is not None]
            target.__dict__[name] = max(pair) if pair else None
        if [v for v in (source.first_seen_epoch, target.first_seen_epoch) if v is not None]:
            target.first_seen_epoch = min(
                v for v in (source.first_seen_epoch, target.first_seen_epoch) if v is not None
            )
        probes = list(source.probes) + list(target.probes)
        probes.sort(key=lambda pr: (pr.ts_epoch if pr.ts_epoch is not None else 0.0, pr.ts))
        target.probes = deque(probes[-MAX_PROBES_PER_HOST:], maxlen=MAX_PROBES_PER_HOST)
        incidents = source.incidents + target.incidents
        incidents.sort(key=lambda i: (i.get("started_epoch") or 0.0, i.get("started_ts") or ""))
        target.incidents = incidents[-MAX_INCIDENTS_PER_HOST:]
        if target.keep_alive is None:
            target.keep_alive = source.keep_alive
        del self.hosts[source.key]
        # Keep the merged host where it was first seen, without duplicating the
        # target when it had already been registered on its own.
        first_position = next((i for i, k in enumerate(self.order) if k == source.key), None)
        self.order = [k for k in self.order if k != source.key]
        if target.key not in self.order and first_position is not None:
            self.order.insert(min(first_position, len(self.order)), target.key)
        self._by_url.pop(source.key, None)
        self._unindex(source.key)
        self._index(target)

    def _index(self, rec: HostRecord) -> None:
        """URL and address indexes: keep-alive and pool lines name a host only."""
        if rec.host_url:
            self._by_url[rec.host_url] = rec.key
            ip, port = _split_endpoint(rec.host_url)
            self._by_ip.setdefault(ip, {})[port] = rec.key

    def _unindex(self, key: str) -> None:
        """Forget every address a record about to be merged away was indexing."""
        for ip, ports in list(self._by_ip.items()):
            for port, owner in list(ports.items()):
                if owner == key:
                    del ports[port]
            if not ports:
                del self._by_ip[ip]

    def _set_url(
        self,
        rec: HostRecord,
        url: str,
        fill: bool = False,
        ts: str = "",
        epoch: Optional[float] = None,
    ) -> None:
        """Point *rec* at *url*, keep the indexes current and settle pending resets.

        ``fill`` is for the lines that only name a host and can arrive before
        the monitor does (``unavailable``, keep-alive): they must not displace a
        URL the monitor already established.
        """
        if not url or (fill and rec.host_url):
            return
        if rec.host_url and rec.host_url != url:
            old_ip, old_port = _split_endpoint(rec.host_url)
            ports = self._by_ip.get(old_ip)
            if ports is not None:
                ports.pop(old_port, None)
                if not ports:
                    del self._by_ip[old_ip]
        rec.host_url = url
        self._index(rec)
        ip, port = _split_endpoint(url)
        self._flush_pool_reset(ip, port, ts, epoch)

    def _flush_pool_reset(
        self,
        ip: str,
        port: str,
        ts: str = "",
        epoch: Optional[float] = None,
    ) -> Optional[HostRecord]:
        """Charge the oldest dropped connection on *ip* to the host it precedes.

        ``Resetting dropped connection`` names an address without a port, and a
        fleet can park several hosts on one address — three of the five in the
        2026-12-06 log live on ``192.168.100.70``. Charging the reset to the host
        the call that follows it names keeps 2905 of those resets from landing on
        all three hosts at once.
        """
        if not ip or not port or not self._pending_resets:
            return None
        rec = self.hosts.get(self._by_ip.get(ip, {}).get(port, ""))
        if rec is None:
            return None
        for index, pending in enumerate(self._pending_resets):
            if pending["ip"] != ip:
                continue
            del self._pending_resets[index]
            rec.conn_resets += 1
            rec.conn_last_ts = ts or rec.conn_last_ts
            if epoch is not None:
                rec.conn_last_epoch = epoch
            self._record_time(rec, ts, epoch)
            return rec
        return None

    # ------------------------------------------------------------- bookkeeping
    def _record_time(self, rec: HostRecord, ts: str, epoch: Optional[float]) -> None:
        if ts and (not rec.first_seen_ts or ts < rec.first_seen_ts):
            rec.first_seen_ts = ts
        if ts and ts > rec.last_seen_ts:
            rec.last_seen_ts = ts
        if epoch is not None:
            if rec.first_seen_epoch is None or epoch < rec.first_seen_epoch:
                rec.first_seen_epoch = epoch
            if rec.last_seen_epoch is None or epoch > rec.last_seen_epoch:
                rec.last_seen_epoch = epoch
        self._touch_clock(epoch)

    def _open_incident(self, rec: HostRecord, ts: str, epoch: Optional[float], reason: str, transient: bool) -> None:
        rec.incident_count += 1
        rec.incidents.append({
            "started_ts": ts,
            "started_epoch": epoch,
            "ended_ts": "",
            "ended_epoch": None,
            "duration_ms": None,
            "reason": reason,
            "transient": transient,
            "status": "open",
        })
        if len(rec.incidents) > MAX_INCIDENTS_PER_HOST:
            rec.incidents.pop(0)

    def _close_incident(self, rec: HostRecord, ts: str, epoch: Optional[float]) -> None:
        incident = rec.open_incident
        if incident is None:
            return
        incident["ended_ts"] = ts
        incident["ended_epoch"] = epoch
        incident["status"] = "closed"
        started = incident.get("started_epoch")
        if started is not None and epoch is not None:
            incident["duration_ms"] = round(max(0.0, (epoch - started) * 1000.0), 1)

    def _set_status(self, rec: HostRecord, up: bool, ts: str, epoch: Optional[float], reason: str, transient: bool) -> None:
        """Apply a verdict, opening/closing incidents on real transitions."""
        new_status = "up" if up else "down"
        if new_status == rec.status:
            return
        if new_status == "down":
            self._open_incident(rec, ts, epoch, reason, transient)
        else:
            self._close_incident(rec, ts, epoch)
        rec.status = new_status

    # ------------------------------------------------------------------ ingest
    def ingest(self, line: str, line_no: int = 0) -> Optional[Dict]:
        """Feed one raw log line. Returns ``{"kind", "host"}`` or ``None``."""
        payload = parse_host_line(line, line_no=line_no)
        if payload is None:
            return None
        kind = payload["kind"]
        if kind == "monitored_models":
            self.monitored_models = payload["models"]
            self._touch_clock(payload["ts_epoch"])
            return {"kind": kind, "host": None}
        if kind == "keep_alive":
            return self._ingest_keep_alive(payload)
        if kind == "status_probe":
            return self._ingest_status_probe(payload)
        if kind == "unavailable":
            return self._ingest_unavailable(payload)
        if kind in ("pool_reset", "pool_open", "pool_call"):
            return self._ingest_pool(payload)
        if kind == "backend":
            rec = self.observe_request(
                config_id=payload["config_id"],
                engine=payload["engine"],
                host=payload["host"],
                model=payload["model"],
                ts=payload["ts"],
                ts_epoch=payload["ts_epoch"],
            )
            return {"kind": "backend", "host": rec.to_dict(detailed=False)}
        return None

    def _ingest_pool(self, payload: Dict) -> Dict:
        """Count urllib3 pool churn against the host the call names."""
        kind = payload["kind"]
        ip, port = payload.get("host") or "", payload.get("port") or ""
        ts, epoch = payload["ts"], payload["ts_epoch"]
        if kind == "pool_reset":
            self.pool_resets += 1
            self._pending_resets.append({"ip": ip, "ts": ts, "epoch": epoch})
            return {"kind": kind, "host": None}
        if kind == "pool_open":
            self.pool_opens += 1
        rec = self.hosts.get(self._by_ip.get(ip, {}).get(port, "")) if ip and port else None
        if rec is None:
            return {"kind": kind, "host": None}
        if kind == "pool_open":
            rec.conn_opens += 1
            rec.conn_last_ts = ts
            rec.conn_last_epoch = epoch
            self._record_time(rec, ts, epoch)
        else:
            self._flush_pool_reset(ip, port, ts, epoch)
        return {"kind": kind, "host": rec.to_dict(detailed=False)}

    def _ingest_status_probe(self, payload: Dict) -> Dict:
        config_id = payload.get("config_id") or ""
        url = payload.get("probe_url") or ""
        rec = self._resolve(config_id, url, payload)
        if config_id:
            rec.config_id = config_id
        if payload.get("model"):
            rec.model = payload["model"]
        self._set_url(rec, url)

        raw_status = payload["raw_status"]
        ts, epoch = payload["ts"], payload["ts_epoch"]
        outcome = {"true": "ok", "false": "failed"}.get(raw_status, "unchanged")
        rec.probe_count += 1
        if outcome == "ok":
            rec.ok_count += 1
            rec.healthy_streak += 1
            rec.unhealthy_streak = 0
            rec.last_ok_epoch = epoch
        elif outcome == "failed":
            rec.failed_count += 1
            rec.unhealthy_streak += 1
            rec.healthy_streak = 0
            rec.last_failed_epoch = epoch
        else:
            # No verdict: the probe itself failed but the router kept the state.
            rec.unchanged_count += 1
            rec.unhealthy_streak += 1
            rec.healthy_streak = 0
        rec.probes.append(Probe(
            ts=ts, ts_epoch=epoch, outcome=outcome,
            reason=payload["reason"], transient=payload["transient"],
        ))
        rec.last_reason = payload["reason"]
        rec.last_transient = payload["transient"]
        self._record_time(rec, ts, epoch)
        if outcome != "unchanged":
            self._set_status(rec, outcome == "ok", ts, epoch, payload["reason"], payload["transient"])
        return {"kind": "status_probe", "host": rec.to_dict()}

    def _ingest_unavailable(self, payload: Dict) -> Dict:
        config_id = payload.get("config_id") or ""
        url = payload.get("probe_url") or ""
        rec = self._resolve(config_id, url, payload)
        if not rec.config_id and config_id:
            rec.config_id = config_id
        if payload.get("model") and rec.model == "-":
            rec.model = payload["model"]
        self._set_url(rec, url, fill=True)
        ts, epoch = payload["ts"], payload["ts_epoch"]
        # Evidence of a real outage. Deliberately *not* counted as a probe: the
        # status line for the same check already is one.
        rec.unavailable_count += 1
        rec.unhealthy_streak += 1
        rec.healthy_streak = 0
        rec.last_reason = payload["reason"]
        self._record_time(rec, ts, epoch)
        self._set_status(rec, False, ts, epoch, payload["reason"], False)
        return {"kind": "unavailable", "host": rec.to_dict()}

    def _ingest_keep_alive(self, payload: Dict) -> Dict:
        url = payload.get("host") or ""
        if not url:
            return {"kind": "keep_alive", "host": None}
        rec = self._resolve("", url, payload)
        self._set_url(rec, url, fill=True)
        if payload.get("requested_model") and rec.model == "-":
            rec.model = payload["requested_model"]
        current = payload.get("current_model") or ""
        requested = payload.get("requested_model") or ""
        rec.keep_alive = {
            "current_model": current,
            "requested_model": requested,
            "occupancy": occupancy_of(current, requested),
            "ts": payload["ts"],
            "ts_epoch": payload["ts_epoch"],
        }
        self._record_time(rec, payload["ts"], payload["ts_epoch"])
        return {"kind": "keep_alive", "host": rec.to_dict()}

    def observe_request(
        self,
        config_id: str = "",
        engine: str = "",
        host: str = "",
        model: str = "",
        ts: str = "",
        ts_epoch: Optional[float] = None,
    ) -> HostRecord:
        """Register a backend that served traffic.

        A host can exist in the fleet before the monitor ever reports on it (or
        without any monitor at all), so request lines keep the host inventory
        complete even when availability stays ``unknown``.
        """
        url = normalize_url(host or "")
        rec = self._resolve(config_id or "", url, {})
        if config_id:
            rec.config_id = config_id
        self._set_url(rec, url, ts=ts, epoch=ts_epoch)
        if model and rec.model == "-":
            rec.model = model
        if engine and rec.engine == "-":
            rec.engine = engine
        rec.seen_in_traffic = True
        self._record_time(rec, ts, ts_epoch)
        return rec

    # ------------------------------------------------------------------- view
    def _records(self) -> List[HostRecord]:
        """Records in registration order, each exactly once."""
        seen = set()
        records = []
        for key in self.order:
            rec = self.hosts.get(key)
            if rec is None or key in seen:
                continue
            seen.add(key)
            records.append(rec)
        return records

    def _now(self, now: Optional[float]) -> float:
        # The log clock, so replaying a finished log still shows live verdicts.
        return self.last_activity_epoch if now is None else float(now)

    def _effective_status(self, rec: HostRecord, now: float) -> str:
        if rec.status in ("up", "down") and not self._is_stale(rec, now):
            return rec.status
        return "unknown"

    def _is_stale(self, rec: HostRecord, now: Optional[float] = None) -> bool:
        if rec.last_seen_epoch is None:
            return False
        now = self._now(now)
        return (now - rec.last_seen_epoch) > self.stale_after_s

    def host_view(self, rec: HostRecord, now: float, detailed: bool = True) -> Dict:
        data = rec.to_dict(detailed=detailed)
        data["stale"] = self._is_stale(rec, now)
        data["effective_status"] = self._effective_status(rec, now)
        if data["open_incident"] and rec.open_incident is not None:
            incident = rec.open_incident
            if incident.get("started_epoch") is not None and now:
                incident["duration_ms"] = round(max(0.0, (now - incident["started_epoch"]) * 1000.0), 1)
        return data

    def model_groups(self, now: Optional[float] = None, detailed: bool = True) -> List[Dict]:
        now = self._now(now)
        groups: Dict[str, Dict] = {}
        for rec in self._records():
            model = rec.model if rec.model and rec.model != "-" else "unknown"
            group = groups.setdefault(model, {
                "model": model, "hosts": [], "up": 0, "down": 0, "unknown": 0,
                "stale": 0, "probes": 0, "ok": 0, "failed": 0, "incidents": 0,
                "host_count": 0,
            })
            group["host_count"] += 1
            data = self.host_view(rec, now, detailed=detailed)
            group[data["effective_status"]] += 1
            if data["stale"]:
                group["stale"] += 1
            group["probes"] += rec.probe_count
            group["ok"] += rec.ok_count
            group["failed"] += rec.failed_count
            group["incidents"] += rec.incident_count
            if detailed:
                group["hosts"].append(data)
        out = []
        for group in groups.values():
            verdicts = group["ok"] + group["failed"]
            group["availability_pct"] = round(100.0 * group["ok"] / verdicts, 1) if verdicts else None
            group["hosts"].sort(key=lambda h: (h["effective_status"] != "down", h["label"]))
            out.append(group)
        out.sort(key=lambda g: (-g["down"], -g["incidents"], g["model"]))
        return out

    def snapshot(self, now: Optional[float] = None, detailed: bool = True) -> Dict:
        """Host availability view. ``detailed=False`` drops per-probe history."""
        now = self._now(now)
        views = [self.host_view(rec, now, detailed=detailed) for rec in self._records()]
        counts = Counter(view["effective_status"] for view in views)
        probes = sum(view["probe_count"] for view in views)
        ok = sum(view["ok_count"] for view in views)
        failed = sum(view["failed_count"] for view in views)
        known = set(self.monitored_models) | {
            view["model"] for view in views if view["model"] != "unknown"
        }
        return {
            "hosts": views,
            "models": self.model_groups(now, detailed=detailed),
            "monitored_models": sorted(set(self.monitored_models)),
            "missing_monitoring": sorted(
                {m for m in known if m not in {v["model"] for v in views} - {"unknown"}}
            ),
            "totals": {
                "hosts": len(views),
                "up": counts.get("up", 0),
                "down": counts.get("down", 0),
                "unknown": counts.get("unknown", 0),
                "stale": sum(1 for view in views if view["stale"]),
                "incidents": sum(view["incident_count"] for view in views),
                "open_incidents": sum(1 for view in views if view["open_incident"]),
                "probes": probes,
                "ok": ok,
                "failed": failed,
                "availability_pct": round(100.0 * ok / (ok + failed), 1) if (ok + failed) else None,
                "connection_resets": self.pool_resets,
                "connection_opens": self.pool_opens,
                # Resets whose replacement call never named a known host: the
                # address is in the pool index but the port is not.
                "connection_unattributed": len(self._pending_resets),
            },
            "stale_after_s": self.stale_after_s,
            "last_activity_epoch": self.last_activity_epoch,
        }
