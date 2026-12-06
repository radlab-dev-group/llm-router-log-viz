"""The traceback a router log writes under the line that failed.

The lines of a traceback carry no timestamp, so no line-shaped reader of this
log sees them: they are claimed here, and the frames are told apart by whose
code they are.
"""
from llm_router_log_viz.conversations import PayloadBlockReader
from llm_router_log_viz.diagnostics import DiagnosticsRegistry
from llm_router_log_viz.state import DashboardState
from llm_router_log_viz.tracebacks import (
    MAX_FRAMES,
    TracebackReader,
    parse_traceback,
)

START_FAILED = (
    "2026-12-06 04:49:49,712 ERROR __main__: Failed to start the server"
)
REDIS_CLEAR_FAILED = (
    "2026-12-06 04:49:40,510 ERROR llm_router_api.core.lb.provider_strategy_facade: "
    "Failed to clear Redis buffers: Error -2 connecting to http://10.0.0.5:6379. "
    "Name or service not known."
)
VERBOSE_ON = (
    "2026-12-06 04:53:23,219 WARNING __main__: VERBOSE MODE IS ON: raw, UNMASKED "
    "request parameters are written to the log."
)

# The two chained tracebacks of the 2026-12-06 log, shortened: the first dies on
# the name lookup, the second on the connection that was to follow it.
BLOCK = [
    "Traceback (most recent call last):",
    '  File "/home/pkedzia/.local/lib/python3.10/site-packages/redis/connection.py", '
    "line 1479, in _connect",
    "    for res in socket.getaddrinfo(",
    '  File "/usr/lib/python3.10/socket.py", line 955, in getaddrinfo',
    "    for res in _socket.getaddrinfo(host, port, family, type, proto, flags):",
    "socket.gaierror: [Errno -2] Name or service not known",
    "",
    "During handling of the above exception, another exception occurred:",
    "",
    "Traceback (most recent call last):",
    '  File "/mnt/data2/dev/develop/llm-router/llm_router_api/rest_api.py", line 176, in main',
    "    run_gunicorn_server(",
    '  File "/mnt/data2/dev/develop/llm-router/llm_router_api/core/server.py", '
    "line 195, in run_gunicorn_server",
    "    app = FlaskEngine(",
    '  File "/mnt/data2/dev/develop/llm-router/llm_router_api/core/lb/redis_based_interface.py", '
    "line 511, in _clear_buffers",
    "    self.redis_client.delete(init_flag)",
    '  File "/home/pkedzia/.local/lib/python3.10/site-packages/redis/client.py", '
    "line 716, in execute_command",
    "    return self._execute_command(*args, **options)",
    "redis.exceptions.ConnectionError: Error -2 connecting to http://10.0.0.5:6379. "
    "Name or service not known.",
]

TRIGGER = {
    "ts": "2026-12-06 04:49:49,712",
    "level": "ERROR",
    "logger": "__main__",
    "message": "Failed to start the server",
}


def _boot_lines():
    """The first five lines of the log, exactly as the router wrote them."""
    return [
        "2026-12-06 04:49:25,680 WARNING __main__: VERBOSE MODE IS ON: raw, UNMASKED.",
        "2026-12-06 04:49:28,714 INFO __main__: Starting LLM‑Router API with gunicorn",
        REDIS_CLEAR_FAILED,
        "2026-12-06 04:49:44,268 ERROR llm_router_api.core.lb.provider_strategy_facade: "
        "Error -2 connecting to http://10.0.0.5:6379. Name or service not known.",
        START_FAILED,
    ] + BLOCK + [VERBOSE_ON]


# ------------------------------------------------------------------- the parser
def test_a_chained_block_keeps_the_exception_and_its_cause():
    parsed = parse_traceback(BLOCK, trigger=TRIGGER, line_no=5)
    assert parsed["exception"]["class"] == "redis.exceptions.ConnectionError"
    assert parsed["exception"]["detail"].startswith("Error -2 connecting to")
    assert parsed["causes"] == [
        {"class": "socket.gaierror", "detail": "[Errno -2] Name or service not known"},
    ]
    assert parsed["chain"] == 2
    assert parsed["lines"] == len(BLOCK)


def test_the_record_above_owns_the_block():
    parsed = parse_traceback(BLOCK, trigger=TRIGGER, line_no=5)
    assert parsed["ts"] == TRIGGER["ts"]
    assert parsed["level"] == "ERROR"
    assert parsed["logger"] == "__main__"
    assert parsed["message"] == "Failed to start the server"
    assert parsed["line"] == 5


def test_frames_are_told_apart_by_whose_code_they_are():
    parsed = parse_traceback(BLOCK, trigger=TRIGGER)
    counts = parsed["frame_counts"]
    assert counts == {"total": 6, "router": 3, "lib": 3, "local": 0}
    by_file = {frame["path"].rsplit("/", 1)[-1]: frame for frame in parsed["frames"]}
    assert by_file["redis_based_interface.py"]["where"] == "router"
    assert by_file["client.py"]["where"] == "lib"
    assert by_file["socket.py"]["where"] == "lib"
    # The code line under each frame is the reason the stack is readable.
    assert by_file["redis_based_interface.py"]["source"] == "self.redis_client.delete(init_flag)"
    assert by_file["rest_api.py"]["func"] == "main"


def test_a_block_without_a_traceback_is_not_one():
    assert parse_traceback(["    some indented continuation"], trigger=TRIGGER) is None
    assert parse_traceback(["", "   "], trigger=TRIGGER) is None


def test_a_stack_that_needs_no_frames_is_still_a_fact():
    parsed = parse_traceback(
        ["Traceback (most recent call last):", "ValueError: bad input"],
        trigger=TRIGGER, line_no=9,
    )
    assert parsed["frame_counts"]["total"] == 0
    assert parsed["exception"] == {"class": "ValueError", "detail": "bad input"}


def test_a_traceback_printed_inside_another_one_is_still_read():
    """A ``.pth`` file that fails to load is written two columns in."""
    parsed = parse_traceback([
        "Error processing line 1 of protobuf-3.20.3-py3.10-nspkg.pth:",
        "",
        "  Traceback (most recent call last):",
        '    File "/usr/local/lib/python3.10/site.py", line 186, in addpackage',
        "      exec(line)",
        "  AttributeError: 'NoneType' object has no attribute 'loader'",
    ], trigger=TRIGGER)
    assert parsed["exception"]["class"] == "AttributeError"
    assert parsed["frames"][0]["source"] == "exec(line)"
    assert parsed["notes"] == ["Error processing line 1 of protobuf-3.20.3-py3.10-nspkg.pth:"]


def test_the_tail_of_a_long_stack_is_capped():
    lines = ["Traceback (most recent call last):"]
    for index in range(MAX_FRAMES + 12):
        lines.append(f'  File "/tmp/m{index}.py", line {index}, in f')
        lines.append("    pass")
    lines.append("RuntimeError: deep")
    parsed = parse_traceback(lines, trigger=TRIGGER)
    assert parsed["frame_counts"]["total"] == MAX_FRAMES
    assert parsed["dropped_frames"] == 12


# --------------------------------------------------------------------- the reader
def test_the_reader_flushes_on_the_next_record():
    reader = TracebackReader()
    closed = []
    for number, line in enumerate(_boot_lines(), 1):
        found = reader.feed(line, line_no=number)
        if found is not None:
            closed.append((number, found))
    # The block ends on the record below it -- the last line of the boot, which
    # is the only line that says the traceback stopped.
    assert [number for number, _ in closed] == [len(_boot_lines())]
    assert closed[0][1]["lines"] == len(BLOCK)
    assert closed[0][1]["frame_counts"]["router"] == 3
    assert closed[0][1]["message"] == "Failed to start the server"


def test_a_block_with_no_record_above_it_has_no_owner():
    reader = TracebackReader()
    assert reader.feed("Traceback (most recent call last):", line_no=1) is None
    reader.feed("ValueError: bad input", line_no=2)
    reader.feed(START_FAILED, line_no=3)
    assert reader.tracebacks == []
    assert reader.unclaimed == 0


def test_a_continuation_that_says_nothing_is_counted_and_dropped():
    reader = TracebackReader()
    reader.feed(START_FAILED, line_no=1)
    reader.feed("    an indented line that is not a frame", line_no=2)
    reader.feed(VERBOSE_ON, line_no=3)
    assert reader.groups == 1
    assert reader.unclaimed == 1
    assert reader.tracebacks == []


def test_the_caps_keep_one_runaway_block_from_growing():
    reader = TracebackReader(max_lines=8, max_bytes=1024 * 1024)
    reader.feed(START_FAILED, line_no=1)
    for index in range(9):
        reader.feed(f"    noise {index}", line_no=index + 2)
    assert reader.dropped == 1
    assert reader.pending is False


def test_flush_closes_the_block_at_end_of_file():
    reader = TracebackReader()
    for number, line in enumerate([START_FAILED] + BLOCK, 1):
        reader.feed(line, line_no=number)
    assert reader.tracebacks == []
    assert reader.flush() is not None
    assert reader.claimed_lines == len(BLOCK)


def test_the_frames_travel_only_with_the_detailed_snapshot():
    reader = TracebackReader()
    for number, line in enumerate(_boot_lines(), 1):
        reader.feed(line, line_no=number)
    reader.feed("2026-12-06 05:00:00,000 INFO __main__: another record", line_no=99)
    compact = reader.snapshot(detailed=False)
    detailed = reader.snapshot(detailed=True)
    assert "frames" not in compact["items"][0]
    assert len(detailed["items"][0]["frames"]) == 6
    assert compact["totals"] == {
        "tracebacks": 1, "lines": len(BLOCK), "frames": 6, "router_frames": 3,
        "groups": 1, "unclaimed": 0, "dropped": 0,
    }


# ------------------------------------------------------------- the line that closes
def test_the_line_that_closes_a_body_belongs_to_the_body():
    """The bare ``}`` is the last line of a body, not a log line of its own."""
    reader = PayloadBlockReader()
    body = [
        '2026-12-06 04:54:23,592 INFO llm_router_api.endpoints.endpoint_i: {',
        '  "model": "auto_codex",',
        "} [request_id=d8c0d73d8c634ad385455d56389357d9]",
        "2026-12-06 04:54:23,600 INFO llm_router_api.endpoints.endpoint_i: next record",
    ]
    kinds = []
    for number, line in enumerate(body, 1):
        block = reader.feed(line, line_no=number, request_id="d8c0d73d8c634ad385455d56389357d9")
        kinds.append("block" if block is not None else reader.is_body_line(line))
    assert kinds == [True, True, "block", False]


# --------------------------------------------------------- the registry and the state
def test_the_registry_claims_the_lines_nobody_else_does():
    registry = DiagnosticsRegistry()
    for number, line in enumerate(_boot_lines(), 1):
        registry.ingest(line, line_no=number)
    registry.ingest(VERBOSE_ON, line_no=len(_boot_lines()) + 1)
    snap = registry.snapshot()
    assert snap["tracebacks"]["totals"]["tracebacks"] == 1
    assert snap["tracebacks"]["items"][0]["exception"]["class"] == "redis.exceptions.ConnectionError"
    assert len(snap["tracebacks"]["items"][0]["frames"]) == 6
    # The traceback is not a diagnostics line of its own: the counters above it
    # are what the boot lines claimed.
    assert snap["totals"]["lines"] >= 2


def test_dashboard_state_reads_the_boot_that_died():
    state = DashboardState()
    for number, line in enumerate(_boot_lines(), 1):
        state.add_raw_line(line)
        state.add_request_line(line, line_no=number)
    state.add_request_line(VERBOSE_ON, line_no=len(_boot_lines()) + 1)
    block = state.snapshot()["diagnostics"]["tracebacks"]
    assert block["totals"] == {
        "tracebacks": 1, "lines": len(BLOCK), "frames": 6, "router_frames": 3,
        "groups": 1, "unclaimed": 0, "dropped": 0,
    }
    item = block["items"][0]
    assert item["message"] == "Failed to start the server"
    assert item["frame_counts"]["router"] == 3


def test_a_body_quoting_a_traceback_is_a_quote_and_not_a_crash():
    """The agent's tool outputs are full of tracebacks; the gate keeps them out."""
    state = DashboardState()
    lines = [
        '2026-12-06 04:54:23,592 INFO llm_router_api.endpoints.endpoint_i: {',
        '  "output": "Traceback (most recent call last):\\n  File \\"x.py\\", line 1, in f\\n'
        'KeyError: \'session_id\'\\n",',
        "} [request_id=d8c0d73d8c634ad385455d56389357d9]",
        START_FAILED,
        "Traceback (most recent call last):",
        '  File "/mnt/data2/dev/develop/llm-router/llm_router_api/rest_api.py", line 176, in main',
        "    run_gunicorn_server(",
        "redis.exceptions.ConnectionError: Error -2 connecting to http://10.0.0.5:6379.",
        VERBOSE_ON,
    ]
    for number, line in enumerate(lines, 1):
        state.add_raw_line(line)
        state.add_request_line(line, line_no=number)
    block = state.snapshot()["diagnostics"]["tracebacks"]
    assert block["totals"]["tracebacks"] == 1
    assert block["totals"]["lines"] == 4
    assert block["totals"]["router_frames"] == 1
