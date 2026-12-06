from llm_router_log_viz.conversations import PayloadBlockReader
from llm_router_log_viz.parser import (
    MemorySkipBuffer,
    is_codex_memory_skip_line,
    is_empty_body_line,
    is_codex_routing_line,
    is_semantic_routing_line,
    parse_codex_routing_line,
    parse_codex_memory_skip_line,
    parse_lines,
    parse_semantic_routing_line,
    request_context_id,
    strip_request_context,
)


# ---------------------------------------------------------------- the request marker
def test_strip_request_context_takes_the_router_marker_off():
    """A newer router appends the request it is logging to every line it writes."""
    line = (
        "2026-12-06 04:54:23,638 INFO llm_router_api.endpoints.endpoint_i: Codex routing: "
        "mode=implement source=phase model=qwen/Qwen4-35B-A3B-Uncensored similarity=1.000 "
        "class=main reason=patch 1 file(s) evidence=patch memory=- semantic=- "
        "[request_id=d8c0d73d8c634ad385455d56389357d9]"
    )
    assert strip_request_context(line).endswith("memory=- semantic=-")
    # The ``}`` that closes a request body is tagged like any other line.
    assert strip_request_context("} [request_id=d8c0d73d8c634ad385455d56389357d9]") == "}"
    # A line written outside a request says so with a dash.
    assert strip_request_context('... "GET / HTTP/1.1" 200 1508 [request_id=-]') == '... "GET / HTTP/1.1" 200 1508'
    assert strip_request_context("2026-12-06 04:54:23,638 INFO llm_router_api: noise") == (
        "2026-12-06 04:54:23,638 INFO llm_router_api: noise"
    )


def test_request_context_id_names_the_request_a_line_belongs_to():
    """The same marker read for what it says, not only for what it hides."""
    assert request_context_id("} [request_id=d8c0d73d8c634ad385455d56389357d9]") == (
        "d8c0d73d8c634ad385455d56389357d9"
    )
    assert request_context_id(
        "2026-12-06 04:54:23,638 INFO x: Codex routing: mode=implement semantic=- "
        "[request_id=d8c0d73d8c634ad385455d56389357d9]"
    ) == "d8c0d73d8c634ad385455d56389357d9"
    # A dash means the line was written outside a request, which is the same as
    # no marker at all -- not an id of its own.
    assert request_context_id('... "GET / HTTP/1.1" 200 1508 [request_id=-]') is None
    assert request_context_id("} [request_id=]") is None
    assert request_context_id("2026-12-06 04:54:23,638 INFO llm_router_api: noise") is None


def test_parse_real_codex_routing_line():
    line = (
        "2026-11-26 09:41:10,244 INFO [codex] Codex routing: "
        "mode=plan source=explicit model=qwen/Qwen3.8-Flash-Next similarity=1.000 "
        "class=main reason=explicit_agent_mode evidence=explicit memory=disabled semantic=-"
    )
    ev = parse_codex_routing_line(line, line_no=7)
    assert ev is not None
    assert ev.mode == "plan"
    assert ev.source == "explicit"
    assert ev.model == "qwen/Qwen3.8-Flash-Next"
    assert ev.similarity == 1.0
    assert ev.request_class == "main"
    assert ev.reason == "explicit_agent_mode"
    assert ev.evidence == "explicit"
    assert ev.memory == "disabled"
    assert ev.semantic == "-"
    assert ev.line_no == 7
    assert ev.ts.startswith("2026-11-26")


def test_parse_shorter_line_is_tolerant():
    line = "Codex routing: mode=test source=phase model=qwen/Qwen3.8-27B similarity=0.920 class=main"
    ev = parse_codex_routing_line(line)
    assert ev is not None
    assert ev.mode == "test"
    assert ev.source == "phase"
    assert ev.request_class == "main"
    assert ev.reason == "-"


def test_non_codex_line_returns_none():
    assert parse_codex_routing_line("2026-11-26 INFO server started") is None
    assert is_codex_routing_line("POST /v1/responses") is False


def test_parse_lines_filters_only_routing_events():
    lines = [
        "INFO start",
        "Codex routing: mode=plan source=explicit model=m similarity=1.000 class=main reason=- evidence=- memory=- semantic=-",
        "INFO middle",
        "Codex routing: mode=test source=phase model=m similarity=1.000 class=main reason=- evidence=- memory=- semantic=-",
    ]
    events = parse_lines(lines)
    assert len(events) == 2
    assert [e.mode for e in events] == ["plan", "test"]


def test_multivalue_reason_is_kept_whole():
    line = (
        "2026-11-25 23:05:16,439 INFO x: Codex routing: mode=test source=phase "
        "model=qwen/Qwen3.8-27B similarity=1.000 class=main reason=python3 -m pytest "
        "evidence=command memory=hit semantic=-"
    )
    ev = parse_codex_routing_line(line)
    assert ev.reason == "python3 -m pytest"
    assert ev.evidence == "command"
    assert ev.memory == "hit"


def test_semantic_target_line_parses():
    line = (
        "2026-11-25 22:54:48,854 INFO x: CodexRouting: semantic target=review "
        "similarity=0.5605 runner_up=debug runner_similarity=0.5286 margin=0.0320"
    )
    sem = parse_semantic_routing_line(line)
    assert sem["semantic_target"] == "review"
    assert sem["semantic_similarity"] == 0.5605
    assert sem["runner_up"] == "debug"
    assert sem["runner_similarity"] == 0.5286
    assert sem["margin"] == 0.0320
    assert sem["semantic_threshold"] is None


def test_semantic_below_threshold_line_parses():
    line = "2026-11-25 22:55:23,765 INFO x: CodexRouting: semantic match 'review' similarity=0.3627 is below threshold 0.4400"
    sem = parse_semantic_routing_line(line)
    assert sem["semantic_target"] == "review"
    assert sem["semantic_similarity"] == 0.3627
    assert sem["semantic_threshold"] == 0.44
    assert sem["margin"] is None


def test_semantic_line_is_not_a_decision():
    line = "CodexRouting: semantic target=review similarity=0.5 runner_up=debug runner_similarity=0.4 margin=0.1"
    assert parse_codex_routing_line(line) is None
    assert is_codex_routing_line(line) is False
    assert is_semantic_routing_line(line) is True


# ------------------------------------------------------------ memory refusals
MEMORY_LINE = (
    "2026-12-06 00:36:15,713 INFO llm_router_api.endpoints.endpoint_i: "
    "Codex routing memory not written: incomparable history"
)


def test_a_refused_memory_is_parsed_from_its_own_line():
    parsed = parse_codex_memory_skip_line(MEMORY_LINE, line_no=982893)
    assert parsed is not None
    assert parsed["memory_skip"] == "incomparable history"
    assert parsed["ts"].startswith("2026-12-06")
    assert parsed["line_no"] == 982893


def test_a_refusal_is_not_a_routing_decision():
    # Same logger, same "Codex routing" words, no decision in it.
    assert is_codex_routing_line(MEMORY_LINE) is False
    assert parse_codex_routing_line(MEMORY_LINE) is None
    assert is_codex_memory_skip_line(MEMORY_LINE) is True
    assert parse_codex_memory_skip_line("Codex routing: mode=plan memory=hit") is None


def test_a_refusal_with_no_reason_still_counts():
    parsed = parse_codex_memory_skip_line("Codex routing memory not written:")
    assert parsed["memory_skip"] == "-"


DECISION = (
    "2026-12-06 00:36:15,714 INFO llm_router_api.endpoints.endpoint_i: "
    "Codex routing: mode=git_review source=phase model=m similarity=1.000 "
    "class=main reason=git diff evidence=command memory=conflict semantic=-"
)


def test_the_buffer_claims_a_refusal_only_on_the_next_line():
    buffer = MemorySkipBuffer()
    assert buffer.feed(DECISION) is False
    assert buffer.take() == ""
    assert buffer.feed(MEMORY_LINE) is True
    assert buffer.feed(DECISION) is False
    assert buffer.take() == "incomparable history"
    # Claimed once: a later, unrelated decision must not inherit it.
    assert buffer.take() == ""


def test_a_refusal_no_decision_follows_is_not_carried_forward():
    buffer = MemorySkipBuffer()
    buffer.feed(MEMORY_LINE)
    buffer.feed("2026-12-06 00:36:16,000 INFO x: Masking mappings: {}")
    buffer.feed(DECISION)
    assert buffer.take() == ""


# ------------------------------------------------------------ a request with no body
def test_a_request_logged_with_no_body_is_recognised():
    """``endpoint_i: {}`` is one line ending in ``}``, so it is not a body."""
    tagged = (
        "2026-12-06 04:58:12,266 INFO llm_router_api.endpoints.endpoint_i: {} "
        "[request_id=eae732e5031c4f86b2f6c6808d250]"
    )
    assert is_empty_body_line(tagged)
    assert is_empty_body_line("2026-12-06 04:58:12,266 INFO llm_router_api.endpoints.endpoint_i: {}")
    # Not a body line: the block reader must not open on it.
    assert not PayloadBlockReader().is_body_line(tagged)
    # Not every ``{}`` is a request: a registration and a decision are not.
    assert not is_empty_body_line(
        "2026-12-06 04:56:42,100 INFO llm_router_api.register.register: "
        "Registered endpoint GET /v1/models (OpenAIModelsV1Handler)"
    )
    assert not is_empty_body_line(
        "2026-12-06 04:54:23,638 INFO llm_router_api.endpoints.endpoint_i: Codex routing: "
        "mode=implement source=phase model=m1 similarity=1.000 class=main"
    )
