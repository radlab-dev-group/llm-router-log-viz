from llm_router_log_viz.hosts import (
    HostRegistry,
    occupancy_of,
    parse_backend_line,
    parse_host_line,
    parse_keep_alive_line,
    parse_monitored_models_line,
    parse_status_probe_line,
    parse_unavailable_line,
)
from llm_router_log_viz.state import DashboardState

PREFIX = "2026-11-25 22:30:04,985 DEBUG llm_router_api.core.lb.provider_strategy_facade:"


def probe(status: str, host: str = "66", model: str = "qwen/Qwen3.8-27B", reason: str = "ok", minute: int = 30) -> str:
    return (
        f"2026-11-25 22:{minute:02d}:04,{985:03d} DEBUG facade: [provider-monitor.status] "
        f"qwen3.8:27b-UD-Q8_K_XL-{host}:7000 [http://192.168.100.{host}:7000/] "
        f"model={model} status={status} reason={reason}"
    )


# ---------------------------------------------------------------- line parsing
def test_status_probe_line_fields():
    payload = parse_status_probe_line(probe("true"))
    assert payload["config_id"] == "qwen3.8:27b-UD-Q8_K_XL-66:7000"
    assert payload["probe_url"] == "http://192.168.100.66:7000"
    assert payload["model"] == "qwen/Qwen3.8-27B"
    assert payload["raw_status"] == "true"
    assert payload["reason"] == "ok"
    assert payload["transient"] is False


def test_status_probe_line_keeps_multiword_reason_and_transient_flag():
    line = probe("unchanged", reason="unreachable (ConnectionError) (transient, 1/2)")
    payload = parse_status_probe_line(line)
    assert payload["raw_status"] == "unchanged"
    assert payload["transient"] is True
    assert payload["reason"] == "unreachable (ConnectionError)"


def test_status_probe_line_ignores_other_lines():
    assert parse_status_probe_line("2026-11-25 22:30:04,985 DEBUG facade: noise") is None
    assert parse_status_probe_line(probe("true").replace("status=true", "status=?")) is None


def test_unavailable_line_keeps_reason_with_parentheses():
    line = (
        "2026-11-25 22:31:45,269 WARNING facade: [provider-monitor] provider unavailable "
        "model=qwen/Qwen3.8-27B id=qwen3.8:27b-UD-Q8_K_XL-69:7000 "
        "probe_url=http://192.168.100.69:7000/ reason=unreachable (ConnectionError)"
    )
    payload = parse_unavailable_line(line)
    assert payload["kind"] == "unavailable"
    assert payload["config_id"] == "qwen3.8:27b-UD-Q8_K_XL-69:7000"
    assert payload["reason"] == "unreachable (ConnectionError)"
    # The status variant must not be mistaken for a warning.
    assert parse_unavailable_line(probe("false")) is None


def test_keep_alive_and_backend_and_keys_lines():
    keep_alive = parse_keep_alive_line(
        f"{PREFIX} [keep-alive] _is_host_free current_model='qwen/Qwen3.8-27B' "
        "requested_model='qwen/Qwen3.8-27B' host=http://192.168.100.66:7000"
    )
    assert keep_alive["host"] == "http://192.168.100.66:7000"
    assert keep_alive["current_model"] == "qwen/Qwen3.8-27B"
    assert parse_keep_alive_line(f"{PREFIX} [keep-alive-monitor] thread started") is None

    backend = parse_backend_line(
        "2026-11-25 22:30:05,000 INFO api: Request model qwen/Qwen3.8-27B with config id: "
        "cfg-66:7000 [llama.cpp: http://192.168.100.66:7000]"
    )
    assert (backend["config_id"], backend["engine"], backend["host"]) == (
        "cfg-66:7000", "llama.cpp", "http://192.168.100.66:7000",
    )

    keys = parse_monitored_models_line(
        f"{PREFIX} [provider-monitor] keys to check: "
        "['monitor:providers:qwen/Qwen3.8-27B', 'monitor:providers:google/gemma-4-12b-it-playground']"
    )
    assert keys["models"] == ["qwen/Qwen3.8-27B", "google/gemma-4-12b-it-playground"]


def test_parse_host_line_returns_none_for_unrelated_lines():
    assert parse_host_line("2026-11-25 22:30:05,000 INFO api: Masking mappings: {}") is None


# ------------------------------------------------------------------- registry
def test_registry_counts_probes_and_availability():
    reg = HostRegistry()
    for minute in (30, 31, 32, 33):
        status = "false" if minute == 32 else "true"
        reason = "unreachable (ConnectionError)" if minute == 32 else "ok"
        reg.ingest(probe(status, minute=minute, reason=reason))
    snap = reg.snapshot()
    assert snap["totals"]["hosts"] == 1
    host = snap["hosts"][0]
    assert host["probe_count"] == 4
    assert host["ok_count"] == 3
    assert host["failed_count"] == 1
    assert host["availability_pct"] == 75.0
    assert host["history"] == "oofo"
    assert host["effective_status"] == "up"


def test_registry_opens_and_closes_incidents_on_transitions():
    reg = HostRegistry()
    reg.ingest(probe("true", minute=30))
    reg.ingest(probe("false", minute=31, reason="unreachable (ConnectionError)"))
    down = reg.snapshot()["hosts"][0]
    assert down["status"] == "down"
    assert down["incident_count"] == 1
    assert down["open_incident"]["status"] == "open"
    assert down["effective_status"] == "down"
    assert down["unhealthy_streak"] == 1

    # A second failure in a row must not open a second incident.
    reg.ingest(probe("false", minute=32, reason="unreachable (ConnectionError)"))
    assert reg.snapshot()["hosts"][0]["incident_count"] == 1
    assert reg.snapshot()["hosts"][0]["unhealthy_streak"] == 2

    reg.ingest(probe("true", minute=34))
    host = reg.snapshot()["hosts"][0]
    assert host["status"] == "up"
    assert host["incident_count"] == 1
    assert host["open_incident"] is None
    assert host["incidents"][0]["status"] == "closed"
    assert host["incidents"][0]["duration_ms"] == 180000.0
    assert host["unhealthy_streak"] == 0


def test_unchanged_probe_never_flips_the_host():
    reg = HostRegistry()
    reg.ingest(probe("true", minute=30))
    reg.ingest(probe("unchanged", minute=31, reason="unreachable (ConnectionError) (transient, 1/2)"))
    host = reg.snapshot()["hosts"][0]
    assert host["status"] == "up", "an unchanged probe must not mark a healthy host down"
    assert host["probe_count"] == 2
    assert host["unchanged_count"] == 1
    assert host["ok_count"] == 1
    assert host["failed_count"] == 0
    assert host["incident_count"] == 0
    assert host["unhealthy_streak"] == 1
    assert host["history"] == "ou"


def test_unavailable_warning_marks_down_without_double_counting_probes():
    reg = HostRegistry()
    reg.ingest(probe("false", minute=31, reason="unreachable (ConnectionError)"))
    reg.ingest(
        "2026-11-25 22:31:05,269 WARNING facade: [provider-monitor] provider unavailable "
        "model=qwen/Qwen3.8-27B id=qwen3.8:27b-UD-Q8_K_XL-66:7000 "
        "probe_url=http://192.168.100.66:7000/ reason=unreachable (ConnectionError)"
    )
    host = reg.snapshot()["hosts"][0]
    assert host["probe_count"] == 1, "the warning is evidence, not an extra probe"
    assert host["unavailable_count"] == 1
    assert host["status"] == "down"
    assert host["incident_count"] == 1


def test_keep_alive_line_merges_onto_the_monitored_host():
    reg = HostRegistry()
    reg.ingest(probe("true", minute=30))
    reg.ingest(
        f"{PREFIX} [keep-alive] _is_host_free current_model='qwen/Qwen3.8-27B' "
        "requested_model='qwen/Qwen3.8-27B' host=http://192.168.100.66:7000"
    )
    snap = reg.snapshot()
    assert snap["totals"]["hosts"] == 1, "keep-alive must not create a shadow host"
    host = snap["hosts"][0]
    assert host["keep_alive"]["occupancy"] == "warm"
    assert host["keep_alive"]["current_model"] == "qwen/Qwen3.8-27B"
    assert host["probe_count"] == 1


def test_occupancy_is_the_verdict_is_host_free_reaches():
    """The line logs the question; the verdict is ``not current or current == requested``."""
    assert occupancy_of("", "m/one") == "empty"
    assert occupancy_of("m/one", "m/one") == "warm", "the balancer reuses this host"
    assert occupancy_of("m/other", "m/one") == "occupied", "only this one sends it elsewhere"
    for expected, current in (("empty", ""), ("warm", "m/one"), ("occupied", "m/two")):
        reg = HostRegistry()
        reg.ingest(
            f"{PREFIX} [keep-alive] _is_host_free current_model='{current}' "
            "requested_model='m/one' host=http://192.168.100.66:7000"
        )
        assert reg.snapshot()["hosts"][0]["keep_alive"]["occupancy"] == expected


def test_keep_alive_before_first_probe_is_merged_when_probe_arrives():
    reg = HostRegistry()
    reg.ingest(
        f"{PREFIX} [keep-alive] _is_host_free current_model='m/one' "
        "requested_model='m/one' host=http://192.168.100.66:7000"
    )
    assert reg.snapshot()["totals"]["hosts"] == 1
    reg.ingest(probe("true", minute=31))
    snap = reg.snapshot()
    assert snap["totals"]["hosts"] == 1
    host = snap["hosts"][0]
    assert host["config_id"] == "qwen3.8:27b-UD-Q8_K_XL-66:7000"
    assert host["probe_count"] == 1
    assert host["keep_alive"] is not None


def test_backend_line_adds_host_with_engine_and_no_probes():
    reg = HostRegistry()
    reg.ingest(
        "2026-11-25 22:30:05,000 INFO api: Request model google/gemma-4-12b-it-playground "
        "with config id: gemma-vllm-79:7000 [vllm: http://192.168.100.79:7000]"
    )
    host = reg.snapshot()["hosts"][0]
    assert host["engine"] == "vllm"
    assert host["model"] == "google/gemma-4-12b-it-playground"
    assert host["seen_in_traffic"] is True
    assert host["effective_status"] == "unknown", "traffic alone says nothing about health"


def test_staleness_uses_the_log_clock_not_wall_clock():
    reg = HostRegistry(stale_after_s=10.0)
    reg.ingest(probe("true", minute=30))
    reg.ingest(probe("true", minute=31))  # log clock advances to 22:31
    assert reg.snapshot()["hosts"][0]["stale"] is False

    # A host that stops reporting while the log moves on goes stale.
    reg.ingest(probe("true", host="70", model="qwen/Qwen3.8-Flash-Next", minute=40))
    by_label = {h["label"]: h for h in reg.snapshot()["hosts"]}
    assert by_label["192.168.100.66:7000"]["stale"] is True
    assert by_label["192.168.100.66:7000"]["effective_status"] == "unknown"
    assert reg.snapshot()["totals"]["stale"] == 1


def test_model_grouping_and_totals():
    reg = HostRegistry()
    reg.ingest(probe("true", host="66", minute=30))
    reg.ingest(probe("false", host="69", minute=30, reason="unreachable (ConnectionError)"))
    reg.ingest(probe("true", host="70", model="qwen/Qwen3.8-Flash-Next", minute=30))
    snap = reg.snapshot()
    groups = {g["model"]: g for g in snap["models"]}
    assert set(groups) == {"qwen/Qwen3.8-27B", "qwen/Qwen3.8-Flash-Next"}
    assert groups["qwen/Qwen3.8-27B"]["host_count"] == 2
    assert groups["qwen/Qwen3.8-27B"]["up"] == 1
    assert groups["qwen/Qwen3.8-27B"]["down"] == 1
    assert groups["qwen/Qwen3.8-27B"]["availability_pct"] == 50.0
    # Models with a down host sort first so problems are on top.
    assert snap["models"][0]["model"] == "qwen/Qwen3.8-27B"
    assert snap["totals"]["down"] == 1
    assert snap["totals"]["open_incidents"] == 1


def test_monitored_models_are_reported_with_the_snapshot():
    reg = HostRegistry()
    reg.ingest(
        f"{PREFIX} [provider-monitor] keys to check: "
        "['monitor:providers:qwen/Qwen3.8-27B', 'monitor:providers:google/gemma-4-12b-it-playground']"
    )
    reg.ingest(probe("true", minute=30))
    snap = reg.snapshot()
    assert snap["monitored_models"] == ["google/gemma-4-12b-it-playground", "qwen/Qwen3.8-27B"]
    assert snap["missing_monitoring"] == ["google/gemma-4-12b-it-playground"]


def test_probe_interval_and_history_window():
    reg = HostRegistry()
    for second in range(0, 30, 5):
        reg.ingest(
            f"2026-11-25 22:30:{second:02d},000 DEBUG facade: [provider-monitor.status] "
            "c-66:7000 [http://192.168.100.66:7000/] model=m/one status=true reason=ok"
        )
    host = reg.snapshot()["hosts"][0]
    assert host["probe_interval_s"] == 5.0


def test_compact_snapshot_drops_probe_detail():
    reg = HostRegistry()
    reg.ingest(probe("true", minute=30))
    compact = reg.snapshot(detailed=False)["hosts"][0]
    detailed = reg.snapshot()["hosts"][0]
    assert "probes" not in compact
    assert compact["history"] == "o"
    assert len(detailed["probes"]) == 1


# ------------------------------------------------------------------- wiring
def test_dashboard_state_tracks_hosts_from_one_ingestion_path():
    state = DashboardState()
    lines = [
        probe("true", minute=30),
        (f"{PREFIX} [keep-alive] _is_host_free current_model='qwen/Qwen3.8-27B' "
         "requested_model='qwen/Qwen3.8-27B' host=http://192.168.100.66:7000"),
        ("2026-11-25 22:31:00,000 INFO api: Request model qwen/Qwen3.8-27B with config id: "
         "qwen3.8:27b-UD-Q8_K_XL-66:7000 [llama.cpp: http://192.168.100.66:7000]"),
    ]
    for i, line in enumerate(lines, 1):
        state.add_request_line(line, line_no=i)
    hosts = state.snapshot()["hosts"]["hosts"]
    assert len(hosts) == 1
    assert hosts[0]["engine"] == "llama.cpp"
    assert hosts[0]["status"] == "up"
