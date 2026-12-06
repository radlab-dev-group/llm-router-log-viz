from llm_router_log_viz.parser import parse_codex_routing_line
from llm_router_log_viz.state import DashboardState

# The id a reinstalled router appends to every line it writes.
_RID = "d8c0d73d8c634ad385455d56389357d9"


def _ev(line, n=1):
    return parse_codex_routing_line(line, line_no=n)


def test_state_counts_and_transitions():
    state = DashboardState()
    e1 = _ev("Codex routing: mode=plan source=explicit model=m1 similarity=1.0 class=main reason=- evidence=- memory=- semantic=-", 1)
    e2 = _ev("Codex routing: mode=implement source=phase model=m1 similarity=1.0 class=main reason=- evidence=- memory=- semantic=-", 2)
    e3 = _ev("Codex routing: mode=test source=phase model=m2 similarity=1.0 class=main reason=- evidence=- memory=- semantic=-", 3)
    state.add_event(e1)
    state.add_event(e2)
    state.add_event(e3)

    snap = state.snapshot()
    assert snap["total_events"] == 3
    assert snap["counts"]["mode"]["plan"] == 1
    assert snap["counts"]["mode"]["implement"] == 1
    assert snap["counts"]["mode"]["test"] == 1
    assert {"from": "plan", "to": "implement", "count": 1} in snap["edges"]
    assert {"from": "implement", "to": "test", "count": 1} in snap["edges"]
    assert snap["last_event"]["mode"] == "test"


def test_snapshot_contains_known_nodes():
    state = DashboardState()
    snap = state.snapshot()
    ids = {n["id"] for n in snap["nodes"]}
    for mode in ["plan", "implement", "review", "debug", "test", "git_review", "aux_title", "compaction"]:
        assert mode in ids


def test_event_retention_prunes_line_index():
    state = DashboardState(max_events=3)
    for n in range(1, 7):
        ev = _ev(f"Codex routing: mode=plan source=explicit model=m{n} similarity=1.0 class=main reason=- evidence=- memory=- semantic=-", n)
        state.add_event(ev)

    assert state.total_events == 6
    assert len(state.events) == 3
    assert [ev["seq"] for ev in state.events] == [4, 5, 6]
    # The line index must follow the retention window, not the full history.
    assert set(state._event_by_line) == {4, 5, 6}


def test_request_body_lines_are_not_log_lines():
    """The router logs one request over many lines, and a body quotes anything.

    A ``Codex routing:`` line *inside* a body is a quote -- a README, a pasted
    tool output -- not a decision, and neither is a provider or diagnostics
    line. Without this the phase diagram fills up with modes like ``%s``.
    """
    state = DashboardState()
    lines = [
        "2026-12-01 10:00:00,100 INFO llm_router_api.endpoints.endpoint_i: {",
        '  "model": "auto_codex",',
        '  "text": "W logu: Codex routing: mode=review source=phase model=m9'
        ' similarity=1.0 class=main reason=cytat"',
        "}",
        "2026-12-01 10:00:01,000 INFO llm_router_plugins.routing.codex Codex routing: "
        "mode=implement source=phase model=m1 similarity=1.0 class=main reason=- "
        "evidence=- memory=- semantic=-",
    ]
    for number, line in enumerate(lines, 1):
        state.add_request_line(line, line_no=number)

    assert state.total_events == 1
    assert state.last_event["mode"] == "implement"
    assert {row["id"]: row["count"] for row in state.snapshot()["nodes"]}["implement"] == 1
    # The body is still indexed as an agent request.
    assert state.conversations.snapshot()["totals"]["requests"] == 1


def test_a_tagged_log_leaves_no_mark_in_what_is_parsed():
    """The router tags every line it writes with the request it belongs to.

    Measured on the 82 MB / 484 602-line log of a reinstalled router: all 1 336
    log lines carry ``[request_id=…]``, the 48 ``}`` that close a request body
    included, and a line written outside a request carries ``[request_id=-]``.
    Left in place it stops a body from closing -- which empties the agent
    history -- drags the marker into a probe's ``reason=``, and keeps the
    urllib3 reply from matching the pattern that closes a request.
    """
    state = DashboardState()
    lines = [
        "2026-12-01 10:00:00,100 INFO llm_router_api.endpoints.endpoint_i: {",
        '  "model": "auto_codex",',
        '  "input": [],',
        '  "client_metadata": {"thread_id": "t-1"}',
        f"}} [request_id={_RID}]",
        "2026-12-01 10:00:01,000 INFO llm_router_plugins.routing.codex Codex routing: "
        f"mode=implement source=phase model=m1 similarity=1.0 class=main reason=- "
        f"evidence=- memory=- semantic=- [request_id={_RID}]",
        "2026-12-01 10:00:01,400 DEBUG facade: [provider-monitor.status] m1:7000 "
        "[http://10.0.0.1:7000/] model=m1 status=true reason=ok [request_id=-]",
        "2026-12-01 10:00:03,900 DEBUG urllib3.connectionpool: http://10.0.0.1:7000 "
        f'"POST /v1/responses HTTP/1.1" 200 None [request_id={_RID}]',
    ]
    for number, line in enumerate(lines, 1):
        state.add_request_line(line, line_no=number)

    # The marker is not the value of the field above it.
    assert state.last_event["semantic"] == "-"
    # The reply still closes the request the decision opened.
    assert state.last_event["status"] == 200
    assert state.last_event["duration_ms"] == 2900.0
    assert state.snapshot()["hosts"]["hosts"][0]["last_reason"] == "ok"
    # And the body closed, so the history has a request in it.
    assert state.conversations.snapshot()["totals"]["requests"] == 1


# ---------------------------------------------------------------- the request record
def _announce(request_id):
    return (
        f"2026-12-06 04:56:53,647 DEBUG llm_router_api.endpoints.endpoint_i: "
        f"[POST] v1/responses => ['openai'] [request_id={request_id}]"
    )


def _body(request_id, stream):
    """One logged request, pretty printed the way the router writes it."""
    return [
        "2026-12-06 04:56:53,700 INFO llm_router_api.endpoints.endpoint_i: {",
        '  "model": "auto_codex",',
        f'  "stream": {str(stream).lower()},',
        '  "input": []',
        f"}} [request_id={request_id}]",
    ]


def test_the_body_says_whether_the_request_was_streamed():
    """``[POST] v1/responses => [...]`` carries no ``stream=``; the body does.

    The record reads ``stream`` off the older ``POST /v1/... stream=true`` line,
    so on the build that logs bodies every request was recorded as unstreamed --
    all 114 of them in ``sample_logs_3`` say ``"stream": true``.
    """
    state = DashboardState()
    lines = [_announce(_RID)] + _body(_RID, True)
    for number, line in enumerate(lines, 1):
        state.add_request_line(line, line_no=number)
    records = state.requests.requests
    assert len(records) == 1
    assert records[0].request_id == _RID
    assert records[0].stream is True
    # A client is told about the change, because the row was announced before
    # the body that filled it in.
    assert [row.seq for row in state.requests.changed(records[0].revision - 1)] == [1]


def test_a_request_whose_body_says_nothing_stays_as_it_was_announced():
    state = DashboardState()
    lines = [
        "2026-12-06 04:56:53,647 DEBUG llm_router_api.endpoints.endpoint_i: "
        f"[POST] v1/responses => ['openai'] [request_id={_RID}]",
        "2026-12-06 04:56:53,700 INFO llm_router_api.endpoints.endpoint_i: {",
        '  "model": "auto_codex",',
        '  "input": []',
        f"}} [request_id={_RID}]",
    ]
    for number, line in enumerate(lines, 1):
        state.add_request_line(line, line_no=number)
    assert state.requests.requests[0].stream is False


def test_a_body_without_an_id_names_no_request():
    """The id is lifted off the ``}`` that closed the body; without it there is
    nothing to join, and the record keeps whatever the announcement said."""
    state = DashboardState()
    lines = [
        "2026-12-06 04:56:53,647 DEBUG llm_router_api.endpoints.endpoint_i: "
        "[POST] v1/responses => ['openai']",
        "2026-12-06 04:56:53,700 INFO llm_router_api.endpoints.endpoint_i: {",
        '  "model": "auto_codex",',
        '  "stream": true,',
        '  "input": []',
        "}",
    ]
    for number, line in enumerate(lines, 1):
        state.add_request_line(line, line_no=number)
    record = state.requests.requests[0]
    assert record.request_id == ""
    assert record.stream is False


# ------------------------------------------------- a request the router logged as {}
def _get(request_id):
    return (
        "2026-12-06 04:58:12,266 DEBUG llm_router_api.endpoints.endpoint_i: "
        f"[GET] v1/models => ['openai', 'lmstudio'] [request_id={request_id}]"
    )


def _empty_body(request_id):
    return (
        "2026-12-06 04:58:12,266 INFO llm_router_api.endpoints.endpoint_i: {} "
        f"[request_id={request_id}]"
    )


def test_an_empty_body_says_why_a_get_is_never_answered():
    """``endpoint_i: {}`` is a request with no body -- a GET, which the router
    serves itself. 15 of the 18 such lines of ``sample_logs_3`` name one."""
    state = DashboardState()
    for number, line in enumerate([_get(_RID), _empty_body(_RID)], 1):
        state.add_request_line(line, line_no=number)
    records = state.requests.requests
    assert len(records) == 1
    assert records[0].endpoint == "GET v1/models"
    assert records[0].no_body is True
    # Told apart from a request that is genuinely still in flight, so the row
    # reads "brak reply" instead of "otwarty".
    assert state.snapshot()["requests"][0]["no_body"] is True


def test_an_empty_body_that_names_nothing_still_names_a_request():
    """Three of the eighteen name no other line in the whole log. Dropping the
    line would drop the only trace the router left of those requests."""
    state = DashboardState()
    orphan = "ffffffffffffffffffffffffffffffff"
    state.add_request_line(_empty_body(orphan), line_no=1)
    records = state.requests.requests
    assert len(records) == 1
    assert records[0].request_id == orphan
    assert records[0].no_body is True
    assert records[0].endpoint == "-"
    assert records[0].status is None


def test_an_empty_body_does_not_take_the_correlation_slot():
    """A ``{}`` says nothing about which request is in flight. If it took the
    slot, the request it displaced would never be parked when the next POST
    arrived, and its decision would be charged to the wrong record."""
    state = DashboardState()
    post = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    other = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    orphan = "ffffffffffffffffffffffffffffffff"
    lines = [
        "2026-12-06 04:58:13,000 INFO llm_router_api.endpoints.endpoint_i: "
        f"[POST] v1/responses => ['openai'] [request_id={post}]",
        _empty_body(orphan),
        "2026-12-06 04:58:13,400 INFO llm_router_api.endpoints.endpoint_i: "
        f"[POST] v1/responses => ['openai'] [request_id={other}]",
    ]
    for number, line in enumerate(lines, 1):
        state.add_request_line(line, line_no=number)
    records = state.requests.requests
    assert [record.request_id for record in records] == [post, orphan, other]
    by_id = {record.request_id: record for record in records}
    assert by_id[orphan].no_body is True and by_id[orphan].status is None
    # The POST that was in flight is the one parked, not the empty body.
    assert [record.request_id for record in state.requests.pending_decisions] == [post]


# ------------------------------------------------------- what the file is made of
def _feed(state, lines):
    for number, line in enumerate(lines, 1):
        state.add_request_line(line, line_no=number)
    return state.line_view()


def test_the_buckets_add_up_to_the_file_and_name_what_nobody_read():
    """Four numbers, and their sum is the size of the file -- which is the only
    reason to believe any of them."""
    state = DashboardState()
    view = _feed(state, [
        "2026-12-06 04:56:49,645 DEBUG asyncio: Using selector: EpollSelector [request_id=-]",
        _announce(_RID),
        "2026-12-06 04:56:53,700 INFO llm_router_api.endpoints.endpoint_i: {",
        '  "model": "auto_codex",',
        '  "stream": true,',
        f"}} [request_id={_RID}]",
    ])
    assert view["total"] == 6
    assert view["open"] + view["body"] + view["close"] + view["log"] == view["total"]
    assert (view["open"], view["body"], view["close"], view["log"]) == (1, 2, 1, 2)
    assert view["bodies"] == 1 and view["dropped"] == 0 and view["truncated"] == 0
    # The `[POST]` was read by the routing model. asyncio was read by nobody, and
    # the panel names it instead of only counting it.
    assert (view["claimed"], view["unclaimed"]) == (1, 1)
    assert "asyncio: Using selector" in view["unclaimed_samples"][0]
    # Measured over `sample_logs_3`, the same four numbers are 114 + 480 892 +
    # 114 + 3 482 = 484 602 -- the size of the file -- with 1 line unclaimed.


def test_a_line_of_a_traceback_is_read_by_the_reader_that_owns_it():
    """The record above a traceback is a log line with a timestamp, so it belongs
    to the log; the lines under it belong to the traceback."""
    state = DashboardState()
    view = _feed(state, [
        "2026-12-06 04:49:49,712 ERROR __main__: Failed to start the server",
        "Traceback (most recent call last):",
        '  File "/x/y.py", line 1, in main',
        "    run()",
        "socket.gaierror: [Errno -2] Name or service not known",
    ])
    assert view["total"] == 5
    assert view["log"] == 5 and view["traceback"] == 4
    assert (view["claimed"], view["unclaimed"]) == (5, 0)


def test_an_empty_body_line_is_read_by_somebody():
    """``endpoint_i: {}`` matched no parser, so before it was recognised it was
    one of the lines this panel would have called nobody's."""
    state = DashboardState()
    view = _feed(state, [_get(_RID), _empty_body(_RID)])
    assert view["log"] == 2
    assert (view["claimed"], view["unclaimed"]) == (2, 0)
    assert state.requests.requests[0].no_body is True
