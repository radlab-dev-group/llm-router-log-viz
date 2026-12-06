"""Router health evidence that is neither routing nor host probing.

The ``live_monitor`` tab answers "is a backend answering probes"; this module
answers the adjacent questions the same log file contains — for the
``diagnostics`` tab:

.. code-block:: text

    No available provider for model 'a' (no free slot) - falling back to model 'b'
    No provider available for model 'a' (fallback chain: a -> b): TimeoutError
    Fallback model 'b' has a smaller context (32768 tokens) than the requested model 'a' (131072 tokens)
     Provider lab-7b responded with 503. Retrying 1/3.
    Retrying (Retry(total=0, ...)) after connection broken by 'NewConnectionError(...)': /v1/chat
    [services-monitor.status] host http://10.0.0.5:8080 is available
    [services-monitor.status] host http://10.0.0.5:8080 is unreachable
    [services-monitor] probe failed for http://10.0.0.5:8080: ConnectionError(...)
    [Load balancing] Strategy FirstAvailableOptimNWorkersStrategy
    first_available_optim_nworkers: 3 worker slot(s) were held for more than 900 s without being released...
    Authentication failed: invalid key (prefix=sk-abc)
    Authorization failed: key=k1 endpoint=POST:/v1/responses reason=denied_by_policy
    Auth OK: key=k1 endpoint=POST:/v1/responses model=auto_codex
    [keep-alive] request failed model=m id=p-1 host=http://h:7000 api_type=openai err=ConnectionError
    Gunicorn configuration: workers=4 threads=16 worker_class=gthread timeout=0 ...
    Overriding trigger model: auto_codex
    Overriding fallback mode: implement
    Loading embedding model: /models/google/embeddinggemma-300m
    Embedding model loaded successfully.
    Index built: 6 targets, 175 total embeddings.
    llm-router utils pipeline: ['agentic_routing_codex', 'agentic_routing_claude_code']
    VERBOSE MODE IS ON: raw, UNMASKED request parameters are written to the log. ...
    Stream type: StreamConversion.OPENAI
    Masking mappings: {}
    Codex routing memory not written: incomparable history
    Starting LLM‑Router API with gunicorn
      -> Running LLM-Router version: 1.1.13
    Codex semantic routing disabled: ValueError
    Failed to clear Redis buffers: Error -2 connecting to http://10.0.0.5:6379. ...
    Failed to start the server

Everything is folded into per-subsystem counters plus a recent incident feed;
``snapshot()`` returns the shape the UI renders directly. Parsing is tolerant:
unrecognised lines yield ``None``.

The last five shapes are not incidents: they are what the router *started as*
and how it took each request in. The configuration is lifted out of the line
feed into :attr:`DiagnosticsRegistry.config`, because a log of 398 MB answers
the question "why is this file so big" with a single WARNING line.

The last five are the router's own account of coming up, and they are the only
place that says how many times it did: a log holding three boots, one of which
died on an unreachable Redis, reads ``boot ×3`` next to one ``start_failed``
and one ``redis`` -- and the ``Codex semantic routing disabled`` WARNING is
what explains a whole file of decisions reading ``semantic=-``.
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Any, Dict, List, Optional

from .parser import extract_timestamp, strip_request_context
from .hosts import parse_ts_epoch

MAX_INCIDENTS = 200
# How many feed lines travel with the SSE snapshot (the full 200 stay behind
# GET /api/diagnostics, which the tab polls while visible).
COMPACT_INCIDENTS = 30
# Startup lines are kept whole: the router writes a dozen of them before the
# first request and they are the only record of how it was configured.
MAX_STARTUP = 40

# Kinds that always belong in the incident feed. The rest only when the log
# level itself is a warning or an error: Auth OK, keep-alive sends and startup
# chatter stay counters-only.
NOTABLE_KINDS = {
    "fallback", "chain_failure", "context_warning", "provider_retry",
    "connection_retry", "provider_error", "services_probe_failed",
    "services_config", "slot_warning", "plugin_failure",
}

# Kinds counted by what they report rather than by family: one entry per slot
# problem, one per startup line, one per stream conversion, one per masking
# shape. It is also what the feed shows, so a VERBOSE banner reads as
# ``startup/verbose`` rather than as one more anonymous startup line.
COUNT_BY_WHAT = {"slot_warning", "startup", "stream", "masking", "memory_skip"}

# Display order / Polish labels for the subsystem panels.
SUBSYSTEMS = (
    ("fallback", "Fallbacki modeli"),
    ("provider", "Provider / retries"),
    ("keepalive", "Keep-alive"),
    ("services", "LLM services monitor"),
    ("lb", "Load balancing / sloty"),
    ("auth", "Auth"),
    ("request", "Requesty: strumień i masking"),
    ("memory", "Pamięć routingu"),
    ("plugin", "Pluginy / guardrails"),
    ("startup", "Start serwera"),
)

_FALLBACK_RE = re.compile(
    r"No available provider for model '(?P<from>[^']*)'\s*\((?P<reason>.*?)\)\s*-\s*"
    r"falling back to model '(?P<to>[^']*)'"
)
_CHAIN_RE = re.compile(
    r"No provider available for model\s*(?P<models>[^:]*?(?:\([^)]*\))?):\s*(?P<reason>.+)$"
)
_CHAIN_DETAIL_RE = re.compile(r"fallback chain:\s*(?P<chain>[^)]*)")
_CONTEXT_RE = re.compile(
    r"Fallback model '(?P<from>[^']*)' has a smaller context \((?P<to_size>\d+) tokens\)"
    r" than the requested model '(?P<to>[^']*)' \((?P<requested_size>\d+) tokens\)"
)
_PROVIDER_RETRY_RE = re.compile(
    r"Provider (?P<provider>\S+) responded with (?P<reason>.*?)\.\s*Retrying (?P<attempt>\d+)/(?P<max>\d+)\."
)
_URLLIB_RETRY_RE = re.compile(
    r"Retrying \(Retry\([^)]*\)\) after connection broken by\s*(?P<detail>.*)$"
)
_PROVIDER_ERROR_RE = re.compile(
    r"provider (?P<provider>\S+) — URL: (?P<url>\S+) — error: (?P<error>.+)$"
)
_STREAM_FAIL_RE = re.compile(
    r"Provider request failed:\s*(?:HTTP (?P<status>\d+))?\s*—?\s*(?P<error>.+)$"
)
_SERVICES_STATUS_RE = re.compile(
    r"\[services-monitor\.status\]\s*host\s+(?P<host>\S+)\s+is\s+(?P<verdict>available|unreachable)"
)
_SERVICES_PROBE_FAIL_RE = re.compile(
    r"\[services-monitor\] probe failed for (?P<host>\S+):\s*(?P<error>.+)$"
)
_SERVICES_NO_HOST_RE = re.compile(
    r"\[services-monitor\] no host defined for strategy (?P<strategy>\S+)"
)
_SERVICES_THREAD_RE = re.compile(
    r"\[services-monitor\] thread\s+(?P<action>started|stopped)"
)
_SERVICES_NONE_RE = re.compile(r"\[services-monitor\] There are no strategies")
_LB_STRATEGY_RE = re.compile(r"\[Load balancing\] Strategy\s*(?P<strategy>.+?)\s*$")
_SLOT_READ_RE = re.compile(
    r"could not read worker-slot counts for model '(?P<model>[^']*)':\s*(?P<error>.+)$"
)
_QUOTED = r"(?P<provider>'[^']*'|\"[^\"]*\")"
_SLOT_ACQUIRE_RE = re.compile(
    r"could not acquire a slot of provider " + _QUOTED
    + r"\s+for model '(?P<model>[^']*)':\s*(?P<error>.+)$"
)
_SLOT_RELEASE_RE = re.compile(
    r"could not release the slot of provider " + _QUOTED
    + r"\s*\(model '(?P<model>[^']*)'\);\s*it expires in (?P<ttl>\d+)s:?\s*(?P<error>.*)$"
)
_SLOT_RELEASE_PLAIN_RE = re.compile(
    r"could not release the slot of provider " + _QUOTED + r":\s*(?P<error>.+)$"
)
_SLOT_STALE_RE = re.compile(
    r"(?P<n>\d+) worker slot\(s\) were held for more than (?P<seconds>\d+) s without being released"
)
_SLOT_RENEW_RE = re.compile(r"could not renew (?P<n>\d+) worker slot\(s\):\s*(?P<error>.+?)\s*$")
_PROVIDER_NOT_CONFIGURED_RE = re.compile(
    r"provider " + _QUOTED
    + r" is reported as active for model '(?P<model>[^']*)' but is not in the configuration"
)
_AUTH_INVALID_RE = re.compile(
    r"Authentication failed: invalid key \(prefix=(?P<prefix>[^)]*)\)"
)
_AUTH_DENIED_RE = re.compile(
    r"Authorization failed: key=(?P<key>\S+) endpoint=(?P<endpoint>\S+) reason=(?P<reason>\S+)"
)
_AUTH_OK_RE = re.compile(
    r"Auth OK: key=(?P<key>\S+) endpoint=(?P<endpoint>\S+) model=(?P<model>\S+)"
)
_AUTH_QUERY_RE = re.compile(r"api_key in query string rejected")
_KEEP_ALIVE_NO_PROVIDER_RE = re.compile(
    r"\[keep-alive\] provider not found for model=(?P<model>\S+) host=(?P<host>\S+)"
)
_KEEP_ALIVE_UNSUPPORTED_RE = re.compile(
    r"\[keep-alive\] unsupported api_type=(?P<api_type>\S+) \(model=(?P<model>[^)]*)\)"
)
_KEEP_ALIVE_FAILED_RE = re.compile(
    r"\[keep-alive\] request failed model=(?P<model>\S+) id=(?P<id>\S+) host=(?P<host>\S+)\s*"
    r"api_type=(?P<api_type>\S+) err=(?P<error>.*)$"
)
_KEEP_ALIVE_SENT_RE = re.compile(
    r"\[keep-alive\] Sending prompt to (?P<api_type>\S+) model=(?P<model>\S+) host=(?P<host>\S+)"
)
_PLUGIN_FAIL_RE = re.compile(
    r"(?P<plugin>[A-Za-z0-9_.\-]+) failed to process payload:\s*(?P<error>.+)$"
)
_GUNICORN_RE = re.compile(r"Gunicorn configuration:\s*(?P<config>.+?)\s*$")
_WAITRESS_RE = re.compile(r"Starting Waitress server on\s*(?P<bind>[^\s]+)\s+with [^\s]+ threads")
_AUTH_ENABLED_RE = re.compile(r"\[AUTH\]\s*(?P<line>Authentication is ENABLED.*)$")
_AUTH_INIT_RE = re.compile(r"\[AUTH\]\s*(?P<line>Auth system initialized.*)$")
_VERBOSE_RE = re.compile(r"VERBOSE MODE IS ON:\s*(?P<text>.+)$")
_TRIGGER_MODEL_RE = re.compile(r"Overriding trigger model:\s*(?P<model>\S+)")
_FALLBACK_MODE_RE = re.compile(r"Overriding fallback mode:\s*(?P<mode>\S+)")
# ``Overriding`` is the configured path and ``Loading`` the one that was read;
# a router told by an environment variable which model to use prints both.
_EMBEDDING_RE = re.compile(r"(?:Loading|Overriding) embedding model:\s*(?P<path>\S+)")
_EMBEDDING_DONE_RE = re.compile(r"Embedding model loaded successfully\.")
_INDEX_BUILT_RE = re.compile(
    r"Index built:\s*(?P<targets>\d+) targets,\s*(?P<embeddings>\d+) total embeddings\."
)
_UTILITY_PIPELINE_RE = re.compile(r"utils pipeline:\s*\[(?P<plugins>[^\]]*)\]")
# The banner a boot prints, and the version it prints under it. ``LLM‑Router``
# is spelled with a non-breaking hyphen (U+2011), which is why this is a dot.
_BOOT_RE = re.compile(r"Starting LLM.Router API with (?P<server>gunicorn|waitress)")
_VERSION_RE = re.compile(r"Running LLM-Router version:\s*(?P<version>\S+)")
# The semantic classifier is what the routing memory learns from: when it does
# not load, every decision reads ``semantic=-`` and the memory stays empty.
_SEMANTIC_DISABLED_RE = re.compile(r"Codex semantic routing disabled:\s*(?P<error>.+?)\s*$")
_REDIS_FAILED_RE = re.compile(r"Failed to clear Redis buffers:\s*(?P<error>.+?)\s*$")
# ``Error -2 connecting to http://10.0.0.5:6379. Name or service not known.``
# -- the sentence ends with the address, dot included.
_REDIS_URL_RE = re.compile(r"(?P<url>https?://[^\s]+)")
_START_FAILED_RE = re.compile(r"\bFailed to start the server\b")
_STREAM_TYPE_RE = re.compile(r"Stream type:\s*(?P<kind>[A-Za-z0-9_.]+)")
_MASKING_RE = re.compile(r"Masking mappings:\s*(?P<mappings>.+?)\s*$")
_MEMORY_SKIP_RE = re.compile(r"Codex routing memory not written:\s*(?P<reason>.+?)\s*$")

# An empty mapping list is the normal case: the PII layer ran and replaced
# nothing. Anything else is worth reading, so it is kept as text.
_EMPTY_MAPPINGS = {"{}", "[]", "-", "none", "''", '""'}


def _level(line: str) -> str:
    head = line[:180]
    for level in ("CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"):
        if level in head:
            return {"CRITICAL": "error", "ERROR": "error", "WARNING": "warn",
                    "INFO": "info", "DEBUG": "debug"}[level]
    return "info"


def _unquote(value: str) -> str:
    value = (value or "").strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        return value[1:-1]
    return value


def _split_connection_error(detail: str):
    """Split urllib3's nested-quote reason into ``(reason, path)``.

    The line reads ``'NewConnectionError('<object at 0x..>: Failed to establish
    a new connection: [Errno 113] No route to host')': /v1/x``. The object
    address says nothing; the errno sentence is the whole point, so it is kept
    with the exception class name and the request path.
    """
    tail = (detail or "").strip()
    path = ""
    if "': " in tail:
        tail, _, path = tail.rpartition("': ")
    reason = tail.strip().strip("'").strip()
    match = re.match(r"^(?P<cls>[A-Za-z_]+Error)\((?P<inner>.*)\)$", reason)
    if match:
        inner = match.group("inner").strip().strip("')").strip()
        parts = [part for part in inner.split(": ") if part and not part.startswith("<")]
        reason = ": ".join([match.group("cls")] + parts)
    return reason.strip("'").strip(), path.strip("'").strip()


def parse_diagnostics_line(line: str, line_no: int = 0) -> Optional[Dict]:
    """Classify one line as router diagnostics evidence, or ``None``.

    ``kind`` values: ``fallback`` / ``chain_failure`` / ``context_warning`` /
    ``provider_retry`` / ``connection_retry`` / ``provider_error`` /
    ``services_status`` / ``services_probe_failed`` / ``services_config`` /
    ``services_thread`` / ``lb_strategy`` / ``slot_warning`` / ``auth`` /
    ``keep_alive`` / ``plugin_failure`` / ``startup``.
    """
    # The startup configuration, every retry reason and every masking mapping is
    # read to the end of the line, and the router's request marker is the last
    # thing on it.
    line = strip_request_context(line)
    ts = extract_timestamp(line)

    def result(**fields) -> Dict:
        return {
            "ts": ts,
            "ts_epoch": parse_ts_epoch(ts),
            "level": _level(line),
            "raw": line.rstrip("\n"),
            "line_no": line_no,
            **fields,
        }

    match = _FALLBACK_RE.search(line)
    if match:
        return result(kind="fallback", subsystem="fallback",
                      from_model=match.group("from"),
                      to_model=match.group("to"),
                      reason=match.group("reason").strip(),
                      message=f"{match.group('from')} → {match.group('to')} "
                              f"({match.group('reason').strip()})")

    match = _CONTEXT_RE.search(line)
    if match:
        return result(kind="context_warning", subsystem="fallback",
                      from_model=match.group("from"),
                      to_model=match.group("to"),
                      to_size=int(match.group("to_size")),
                      requested_size=int(match.group("requested_size")),
                      message=f"mniejszy kontekst: {match.group('from')} "
                              f"({match.group('to_size')}) zamiast "
                              f"{match.group('to')} ({match.group('requested_size')})")

    if "No provider available for model" in line:
        match = _CHAIN_RE.search(line)
        if match:
            models = match.group("models")
            detail = _CHAIN_DETAIL_RE.search(models)
            chain = detail.group("chain").strip() if detail else ""
            head = models.split("(")[0].strip().strip("\'").strip()
            return result(kind="chain_failure", subsystem="fallback",
                          model=head, chain=chain,
                          reason=match.group("reason").strip(),
                          message=f"brak providera: {head}"
                                  + (f" (chain: {chain})" if chain else "")
                                  + f" — {match.group('reason').strip()}")

    match = _PROVIDER_RETRY_RE.search(line)
    if match:
        return result(kind="provider_retry", subsystem="provider",
                      provider=match.group("provider"),
                      reason=match.group("reason").strip(),
                      attempt=int(match.group("attempt")),
                      max_attempts=int(match.group("max")),
                      message=f"{match.group('provider')} → "
                              f"{match.group('reason').strip()} "
                              f"({match.group('attempt')}/{match.group('max')})")

    match = _URLLIB_RETRY_RE.search(line)
    if match:
        reason, path = _split_connection_error(match.group("detail"))
        return result(kind="connection_retry", subsystem="provider",
                      reason=reason, path=path,
                      message=reason + (f" {path}" if path else ""))

    match = _PROVIDER_ERROR_RE.search(line)
    if match:
        return result(kind="provider_error", subsystem="provider",
                      provider=match.group("provider"),
                      url=match.group("url"),
                      error=match.group("error").strip(),
                      message=f"{match.group('provider')}: {match.group('error').strip()[:160]}")

    if "Provider request failed" in line:
        match = _STREAM_FAIL_RE.search(line)
        if match:
            status = match.group("status")
            return result(kind="provider_error", subsystem="provider",
                          provider="", status=int(status) if status else None,
                          error=match.group("error").strip(),
                          message=("HTTP " + status + " — " if status else "")
                                  + match.group("error").strip()[:160])

    match = _SERVICES_STATUS_RE.search(line)
    if match:
        return result(kind="services_status", subsystem="services",
                      host=match.group("host"),
                      verdict=match.group("verdict"),
                      message=f"{match.group('host')} is {match.group('verdict')}")

    match = _SERVICES_PROBE_FAIL_RE.search(line)
    if match:
        return result(kind="services_probe_failed", subsystem="services",
                      host=match.group("host"),
                      error=match.group("error").strip(),
                      message=f"{match.group('host')}: {match.group('error').strip()[:140]}")

    match = _SERVICES_NO_HOST_RE.search(line)
    if match:
        return result(kind="services_config", subsystem="services",
                      strategy=match.group("strategy"),
                      message=f"brak hosta dla strategii {match.group('strategy')}")

    if _SERVICES_NONE_RE.search(line):
        return result(kind="services_config", subsystem="services",
                      strategy="", message="brak strategii do sprawdzania (monitor wyłączony)")

    match = _SERVICES_THREAD_RE.search(line)
    if match:
        return result(kind="services_thread", subsystem="services",
                      action=match.group("action"),
                      message=f"wątek monitora {match.group('action')}")

    match = _LB_STRATEGY_RE.search(line)
    if match:
        return result(kind="lb_strategy", subsystem="lb",
                      strategy=match.group("strategy"),
                      message=f"strategia: {match.group('strategy')}")

    match = _SLOT_STALE_RE.search(line)
    if match:
        return result(kind="slot_warning", subsystem="lb", what="stale",
                      n=int(match.group("n")), seconds=int(match.group("seconds")),
                      message=f"{match.group('n')} slot(y) trzymane > {match.group('seconds')} s")

    match = _SLOT_RENEW_RE.search(line)
    if match:
        return result(kind="slot_warning", subsystem="lb", what="renew",
                      n=int(match.group("n")),
                      error=match.group("error").strip(),
                      message=f"nie udało się odnowić {match.group('n')} slotów")

    match = _SLOT_READ_RE.search(line)
    if match:
        return result(kind="slot_warning", subsystem="lb", what="read",
                      model=match.group("model"),
                      error=match.group("error").strip(),
                      message=f"worker-slot counts dla '{match.group('model')}': "
                              f"{match.group('error').strip()[:120]}")

    match = _SLOT_ACQUIRE_RE.search(line)
    if match:
        return result(kind="slot_warning", subsystem="lb", what="acquire",
                      provider=_unquote(match.group("provider")),
                      model=match.group("model"),
                      error=match.group("error").strip(),
                      message=f"slot providera {_unquote(match.group('provider'))}"
                              f" ({match.group('model')}): "
                              f"{match.group('error').strip()[:120]}")

    match = _SLOT_RELEASE_RE.search(line) or _SLOT_RELEASE_PLAIN_RE.search(line)
    if match:
        provider = _unquote(match.group("provider"))
        error = (match.group("error") or "").strip()
        return result(kind="slot_warning", subsystem="lb", what="release",
                      provider=provider,
                      model=match.groupdict().get("model") or "",
                      error=error,
                      message=f"nie udało się zwolnić slotu {provider}: {error[:120]}")

    match = _PROVIDER_NOT_CONFIGURED_RE.search(line)
    if match:
        return result(kind="slot_warning", subsystem="lb", what="unconfigured",
                      provider=_unquote(match.group("provider")),
                      model=match.group("model"),
                      message=f"{_unquote(match.group('provider'))} aktywny dla "
                              f"'{match.group('model')}', ale brak w konfiguracji")

    match = _AUTH_INVALID_RE.search(line)
    if match:
        return result(kind="auth", subsystem="auth", verdict="invalid_key",
                      key_prefix=match.group("prefix"),
                      message=f"błędny klucz (prefix={match.group('prefix')})")

    match = _AUTH_DENIED_RE.search(line)
    if match:
        return result(kind="auth", subsystem="auth", verdict="denied",
                      key=match.group("key"), endpoint=match.group("endpoint"),
                      reason=match.group("reason"),
                      message=f"odmowa: key={match.group('key')} "
                              f"endpoint={match.group('endpoint')} "
                              f"({match.group('reason')})")

    if _AUTH_QUERY_RE.search(line):
        return result(kind="auth", subsystem="auth", verdict="query_string",
                      message="api_key w query string odrzucony")

    match = _AUTH_OK_RE.search(line)
    if match:
        return result(kind="auth", subsystem="auth", verdict="ok",
                      key=match.group("key"), endpoint=match.group("endpoint"),
                      model=match.group("model"),
                      message=f"OK key={match.group('key')} "
                              f"model={match.group('model')}")

    match = _KEEP_ALIVE_NO_PROVIDER_RE.search(line)
    if match:
        return result(kind="keep_alive", subsystem="keepalive", what="provider_not_found",
                      model=match.group("model"), host=match.group("host"),
                      message=f"brak providera model={match.group('model')} "
                              f"host={match.group('host')}")

    match = _KEEP_ALIVE_UNSUPPORTED_RE.search(line)
    if match:
        return result(kind="keep_alive", subsystem="keepalive", what="unsupported_api_type",
                      api_type=match.group("api_type"), model=match.group("model"),
                      message=f"nieobsługiwany api_type={match.group('api_type')} "
                              f"(model={match.group('model')})")

    match = _KEEP_ALIVE_FAILED_RE.search(line)
    if match:
        return result(kind="keep_alive", subsystem="keepalive", what="request_failed",
                      model=match.group("model"), provider_id=match.group("id"),
                      host=match.group("host"), api_type=match.group("api_type"),
                      error=match.group("error").strip(),
                      message=f"request failed model={match.group('model')} "
                              f"host={match.group('host')} "
                              f"err={match.group('error').strip()[:120]}")

    match = _KEEP_ALIVE_SENT_RE.search(line)
    if match:
        return result(kind="keep_alive", subsystem="keepalive", what="sent",
                      api_type=match.group("api_type"), model=match.group("model"),
                      host=match.group("host"),
                      message=f"prompt → {match.group('api_type')} "
                              f"model={match.group('model')}")

    match = _PLUGIN_FAIL_RE.search(line)
    if match:
        return result(kind="plugin_failure", subsystem="plugin",
                      plugin=match.group("plugin"),
                      error=match.group("error").strip(),
                      message=f"{match.group('plugin')}: {match.group('error').strip()[:160]}")

    match = _GUNICORN_RE.search(line)
    if match:
        return result(kind="startup", subsystem="startup", what="gunicorn",
                      text=match.group("config"),
                      message=f"Gunicorn: {match.group('config')}")

    match = _WAITRESS_RE.search(line)
    if match:
        return result(kind="startup", subsystem="startup", what="waitress",
                      text=match.group("bind"),
                      message=f"Waitress na {match.group('bind')}")

    match = _AUTH_ENABLED_RE.search(line) or _AUTH_INIT_RE.search(line)
    if match:
        return result(kind="startup", subsystem="startup", what="auth",
                      text=match.group("line"), message=match.group("line"))

    match = _VERBOSE_RE.search(line)
    if match:
        text = match.group("text").strip()
        return result(kind="startup", subsystem="startup", what="verbose", text=text,
                      message=f"VERBOSE: {text[:160]}")

    match = _TRIGGER_MODEL_RE.search(line)
    if match:
        return result(kind="startup", subsystem="startup", what="trigger_model",
                      text=match.group("model"),
                      message=f"trigger model: {match.group('model')}")

    match = _FALLBACK_MODE_RE.search(line)
    if match:
        return result(kind="startup", subsystem="startup", what="fallback_mode",
                      text=match.group("mode"),
                      message=f"tryb fallback: {match.group('mode')}")

    match = _EMBEDDING_RE.search(line)
    if match:
        return result(kind="startup", subsystem="startup", what="embedding",
                      text=match.group("path"),
                      message=f"embedding: {match.group('path')}")

    if _EMBEDDING_DONE_RE.search(line):
        return result(kind="startup", subsystem="startup", what="embedding_loaded",
                      text="model embeddingów wczytany", message="model embeddingów wczytany")

    match = _INDEX_BUILT_RE.search(line)
    if match:
        targets, embeddings = match.group("targets"), match.group("embeddings")
        return result(kind="startup", subsystem="startup", what="index",
                      targets=int(targets), embeddings=int(embeddings),
                      text=f"{targets} targets, {embeddings} total embeddings",
                      message=f"indeks: {targets} celów, {embeddings} embeddingów")

    match = _UTILITY_PIPELINE_RE.search(line)
    if match:
        plugins = [_unquote(item) for item in match.group("plugins").split(",") if item.strip()]
        return result(kind="startup", subsystem="startup", what="pipeline",
                      plugins=plugins, text=", ".join(plugins),
                      message=f"potok: {', '.join(plugins)}")

    match = _VERSION_RE.search(line)
    if match:
        return result(kind="startup", subsystem="startup", what="version",
                      version=match.group("version"), text=match.group("version"),
                      message=f"wersja {match.group('version')}")

    match = _BOOT_RE.search(line)
    if match:
        return result(kind="startup", subsystem="startup", what="boot",
                      server=match.group("server"), text=match.group("server"),
                      message=f"rozruch: {match.group('server')}")

    match = _SEMANTIC_DISABLED_RE.search(line)
    if match:
        error = match.group("error").strip()
        return result(kind="startup", subsystem="startup", what="semantic_disabled",
                      error=error, text=error,
                      message=f"semantyczny routing Codex wyłączony: {error}")

    match = _REDIS_FAILED_RE.search(line)
    if match:
        error = match.group("error").strip()
        url = _REDIS_URL_RE.search(error)
        return result(kind="startup", subsystem="startup", what="redis",
                      error=error,
                      url=url.group("url").rstrip(".") if url else "",
                      text=error,
                      message=f"bufory Redis: {error[:160]}")

    if _START_FAILED_RE.search(line):
        return result(kind="startup", subsystem="startup", what="start_failed",
                      text="Failed to start the server",
                      message="serwer nie wystartował")

    match = _STREAM_TYPE_RE.search(line)
    if match:
        return result(kind="stream", subsystem="request", what=match.group("kind"),
                      stream=match.group("kind"),
                      message=f"strumień {match.group('kind')}")

    match = _MASKING_RE.search(line)
    if match:
        mappings = match.group("mappings").strip()
        empty = mappings.lower() in _EMPTY_MAPPINGS
        return result(kind="masking", subsystem="request",
                      what="empty" if empty else "mapped",
                      mappings=mappings,
                      message=("masking: brak mapowań" if empty
                               else f"masking: {mappings[:120]}"))

    match = _MEMORY_SKIP_RE.search(line)
    if match:
        # The router refused to write the memory behind one routing decision.
        # The line names the reason and nothing else -- which request it was
        # belongs to the decision on the next line, so that pairing is made by
        # :func:`~llm_router_log_viz.parser.attach_memory_skip`.
        reason = match.group("reason").strip()
        return result(kind="memory_skip", subsystem="memory", what=reason,
                      reason=reason,
                      message=f"pamięć routingu niezapisana: {reason}")

    return None


class DiagnosticsRegistry:
    """Folds diagnostics lines into per-subsystem counters and a feed."""

    #: Startup line -> the config key it answers. ``verbose`` and ``index`` are
    #: handled by shape rather than by name, so they are not listed here.
    CONFIG_KEYS = {
        "trigger_model": "trigger_model",
        "fallback_mode": "fallback_mode",
        "embedding": "embedding_model",
        "pipeline": "pipeline",
        "gunicorn": "gunicorn",
        "waitress": "waitress",
        "version": "version",
    }

    def __init__(self) -> None:
        self.counters: Dict[str, Counter] = {key: Counter() for key, _ in SUBSYSTEMS}
        self.levels: Dict[str, Counter] = {
            key: Counter({"warn": 0, "error": 0}) for key, _ in SUBSYSTEMS
        }
        self.last_incident: Dict[str, Dict] = {}
        self.services: Dict[str, Dict] = {}
        self.services_thread = "unknown"
        self.lb_strategy = ""
        self.auth = Counter()
        self.keep_alive = Counter()
        self.startup: List[Dict] = []
        self.config: Dict[str, Any] = {}
        self.incidents: List[Dict] = []
        self.total_lines = 0
        self.first_ts = ""
        self.last_ts = ""
        self.last_activity_epoch: Optional[float] = None

    # ------------------------------------------------------------- bookkeeping
    def _touch(self, payload: Dict) -> None:
        ts, epoch = payload["ts"], payload["ts_epoch"]
        if ts:
            if not self.first_ts or ts < self.first_ts:
                self.first_ts = ts
            if ts > self.last_ts:
                self.last_ts = ts
        if epoch is not None:
            if self.last_activity_epoch is None or epoch > self.last_activity_epoch:
                self.last_activity_epoch = epoch

    def _record(self, payload: Dict) -> None:
        subsystem = payload["subsystem"]
        kind = payload["kind"]
        if kind in COUNT_BY_WHAT:
            kind = payload["what"]
        self.counters[subsystem][kind] += 1
        if payload["level"] in ("warn", "error"):
            self.levels[subsystem][payload["level"]] += 1
        if kind in NOTABLE_KINDS or payload["level"] in ("warn", "error"):
            self.incidents.insert(0, {
                "ts": payload["ts"],
                "subsystem": subsystem,
                "kind": kind,
                "level": payload["level"],
                "message": payload["message"],
            })
            del self.incidents[MAX_INCIDENTS:]
        self.last_incident[subsystem] = {
            "ts": payload["ts"],
            "kind": kind,
            "level": payload["level"],
            "message": payload["message"],
        }

    def _remember_config(self, payload: Dict) -> None:
        """Lift the configuration out of the startup lines.

        The feed shows the last dozen lines and is capped; the configuration is
        what a reader actually comes for, so it is kept by name instead.
        """
        what = payload.get("what") or ""
        if what == "verbose":
            self.config["verbose"] = payload.get("text") or ""
            return
        if what == "index":
            self.config["index"] = {
                "targets": payload.get("targets"),
                "embeddings": payload.get("embeddings"),
            }
            return
        key = self.CONFIG_KEYS.get(what)
        if key is None:
            return
        if what == "pipeline":
            self.config[key] = list(payload.get("plugins") or [])
        else:
            self.config[key] = payload.get("text") or ""

    def _remember_startup(self, payload: Dict) -> None:
        """Keep one line per startup fact, with however many times it repeated.

        The router writes the utility pipeline once per registered handler — 34
        times in the 2026-12-06 log — so a plain append fills the feed with
        copies of the same line and pushes the configuration out of sight.
        """
        what = payload.get("what") or ""
        for entry in self.startup:
            if entry["what"] == what:
                entry["count"] += 1
                return
        self.startup.append({
            "ts": payload["ts"],
            "what": what,
            "text": payload.get("text") or "",
            "count": 1,
        })
        del self.startup[:-MAX_STARTUP]

    # ------------------------------------------------------------------ ingest
    def ingest(self, line: str, line_no: int = 0) -> Optional[Dict]:
        payload = parse_diagnostics_line(line, line_no=line_no)
        if payload is None:
            return None
        self.total_lines += 1
        self._touch(payload)
        kind = payload["kind"]

        if kind == "services_status":
            host = self.services.setdefault(payload["host"], {
                "host": payload["host"], "status": "unknown", "available": 0,
                "unreachable": 0, "probes": 0, "last_ts": "", "last_error": "",
                "last_verdict_epoch": None,
            })
            host["probes"] += 1
            host["last_ts"] = payload["ts"]
            host["last_verdict_epoch"] = payload["ts_epoch"]
            if payload["verdict"] == "available":
                host["available"] += 1
                host["status"] = "up"
            else:
                host["unreachable"] += 1
                host["status"] = "down"
        elif kind == "services_probe_failed":
            host = self.services.setdefault(payload["host"], {
                "host": payload["host"], "status": "unknown", "available": 0,
                "unreachable": 0, "probes": 0, "last_ts": "", "last_error": "",
                "last_verdict_epoch": None,
            })
            host["last_error"] = payload["error"]
            host["last_ts"] = payload["ts"]
        elif kind == "services_thread":
            self.services_thread = payload["action"]
        elif kind == "lb_strategy":
            self.lb_strategy = payload["strategy"]
        elif kind == "auth":
            self.auth[payload["verdict"]] += 1
        elif kind == "keep_alive":
            self.keep_alive[payload["what"]] += 1
        elif kind == "startup":
            self._remember_startup(payload)
            self._remember_config(payload)
        self._record(payload)
        return payload

    # -------------------------------------------------------------------- view
    def subsystem_view(self) -> List[Dict]:
        out = []
        for key, title in SUBSYSTEMS:
            counters = self.counters[key]
            total = sum(counters.values())
            if not total:
                continue
            out.append({
                "key": key,
                "title": title,
                "count": total,
                "warn": self.levels[key]["warn"],
                "error": self.levels[key]["error"],
                "kinds": dict(counters),
                "last": dict(self.last_incident.get(key, {})),
            })
        out.sort(key=lambda item: (-item["error"], -item["warn"], -item["count"]))
        return out

    def services_view(self) -> List[Dict]:
        hosts = sorted(
            self.services.values(),
            key=lambda h: (h["status"] != "down", h["host"]),
        )
        out = []
        for host in hosts:
            view = dict(host)
            verdicts = host["available"] + host["unreachable"]
            view["availability_pct"] = (
                round(100.0 * host["available"] / verdicts, 1) if verdicts else None
            )
            out.append(view)
        return out

    def snapshot(self, detailed: bool = True) -> Dict:
        warn_total = sum(self.levels[key]["warn"] for key, _ in SUBSYSTEMS)
        error_total = sum(self.levels[key]["error"] for key, _ in SUBSYSTEMS)
        data = {
            "subsystems": self.subsystem_view(),
            "services": {
                "hosts": self.services_view(),
                "thread": self.services_thread,
                "totals": {
                    "hosts": len(self.services),
                    "up": sum(1 for h in self.services.values() if h["status"] == "up"),
                    "down": sum(1 for h in self.services.values() if h["status"] == "down"),
                },
            },
            "load_balancing": {
                "strategy": self.lb_strategy,
                "slot_warnings": dict(self.counters["lb"]),
            },
            "auth": dict(self.auth),
            "keep_alive": dict(self.keep_alive),
            "config": dict(self.config),
            "startup": self.startup[-12:],
            "totals": {
                "lines": self.total_lines,
                "warn": warn_total,
                "error": error_total,
                "incidents": len(self.incidents),
            },
            "first_ts": self.first_ts,
            "last_ts": self.last_ts,
            "last_activity_epoch": self.last_activity_epoch,
        }
        window = self.incidents if detailed else self.incidents[:COMPACT_INCIDENTS]
        data["incidents"] = [dict(item) for item in window]
        return data
