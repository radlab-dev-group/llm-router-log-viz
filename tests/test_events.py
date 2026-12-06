from llm_router_log_viz.events import (
    RouterEventLog,
    parse_router_line,
    parse_ts_epoch,
)


def _lines():
    return [
        "2026-11-26 09:41:10,221 INFO  [llm_router.api] POST /v1/responses model=auto_codex stream=true",
        "2026-11-26 09:41:10,244 INFO  [llm_router_plugins.routing.codex] Codex routing: mode=plan source=explicit model=qwen/Qwen3.8-Flash-Next similarity=1.000 class=main reason=explicit_agent_mode evidence=explicit memory=disabled semantic=-",
        "2026-11-26 09:41:10,301 INFO  [llm_router.lb] Selected provider=lab3-flash-next model=qwen/Qwen3.8-Flash-Next",
        "2026-11-26 09:41:12,887 INFO  [llm_router.api] Response 200 /v1/responses duration_ms=2666",
    ]


def test_parse_router_line_kinds():
    assert parse_router_line(_lines()[0])[0] == "post"
    assert parse_router_line(_lines()[2])[0] == "provider"
    assert parse_router_line(_lines()[3])[0] == "response"
    assert parse_router_line("2026-11-26 09:41:10,244 INFO noise line") is None


def test_correlation_full_request():
    log = RouterEventLog()
    kinds = [log.ingest(line)[0] for line in _lines()]
    assert kinds == ["post", "routing", "provider", "response"]
    assert len(log.requests) == 1
    rec = log.requests[0]
    assert rec.mode == "plan"
    assert rec.provider == "lab3-flash-next"
    assert rec.status == 200
    assert rec.duration_ms == 2666.0
    assert rec.stream is True


def test_non_responses_paths_and_missing_path_are_parsed():
    post, post_payload = parse_router_line(
        "2026-11-26 09:41:10,221 INFO [api] POST /v1/chat/completions model=auto_codex stream=true"
    )
    assert post == "post" and post_payload["model"] == "auto_codex"

    kind, payload = parse_router_line("2026-11-26 09:41:12,887 INFO [api] Response 200 /v1/chat/completions duration_ms=412")
    assert kind == "response" and payload["duration_ms"] == 412.0

    kind, payload = parse_router_line("2026-11-26 09:41:12,887 INFO [api] Response 500 duration_ms=99")
    assert kind == "response" and payload["status"] == 500


def test_post_like_prose_is_not_matched():
    assert parse_router_line("2026-11-26 09:41:10,100 INFO [api] POSTURE check ok") is None


def test_routing_without_post_becomes_standalone_request():
    log = RouterEventLog()
    line = "2026-11-26 09:41:10,244 INFO  Codex routing: mode=debug source=phase model=m similarity=0.9 class=main reason=- evidence=- memory=- semantic=-"
    kind, rec = log.ingest(line)
    assert kind == "routing"
    assert len(log.requests) == 1
    assert rec.routing is not None
    assert rec.duration_ms is None


def test_multiple_requests_close_in_order():
    log = RouterEventLog()
    for line in _lines():
        log.ingest(line)
    assert log.open_request is None
    # second request with provider but no response stays open
    log.ingest("2026-11-26 09:42:03,010 INFO  [llm_router.api] POST /v1/responses model=auto_codex stream=false")
    log.ingest("2026-11-26 09:42:03,031 INFO  Codex routing: mode=implement source=phase model=m similarity=1.0 class=main reason=- evidence=- memory=- semantic=-")
    log.ingest("2026-11-26 09:42:03,090 INFO  [llm_router.lb] Selected provider=lab3-flash-next model=m")
    assert len(log.requests) == 2
    assert log.open_request is not None
    assert log.open_request.mode == "implement"


def test_parse_ts_epoch():
    assert parse_ts_epoch("2026-11-26 09:41:10,221") is not None
    assert parse_ts_epoch("2026-11-26T09:41:10.221") is not None
    assert parse_ts_epoch("") is None
    assert parse_ts_epoch("not a timestamp") is None
    a = parse_ts_epoch("2026-11-26 09:41:10,221")
    b = parse_ts_epoch("2026-11-26 09:41:11,221")
    assert b - a == 1.0


# ---------------------------------------------------------------- real format
def _real_lines():
    """One request in the actual llm-router log format (no Response line)."""
    return [
        "2026-11-25 23:05:16,423 DEBUG llm_router_api.auth.middleware: Auth OK: key=key-34909890 endpoint=POST:/v1/responses model=auto_codex",
        "2026-11-25 23:05:16,423 DEBUG llm_router_api.endpoints.endpoint_i: [POST] v1/responses => ['openai', 'lmstudio', 'vllm', 'llama.cpp', 'anthropic', 'azure_openai']",
        "2026-11-25 23:05:16,439 INFO llm_router_api.endpoints.endpoint_i: Codex routing: mode=test source=phase model=qwen/Qwen3.8-27B similarity=1.000 class=main reason=python3 -m pytest evidence=command memory=hit semantic=-",
        "2026-11-25 23:05:16,441 DEBUG llm_router_api.core.lb.provider_strategy_facade: [keep-alive] _is_host_free current_model='qwen/Qwen3.8-27B' requested_model='qwen/Qwen3.8-27B' host=http://192.168.100.66:7000",
        "2026-11-25 23:05:16,441 DEBUG llm_router_api.endpoints.endpoint_i: Request model qwen/Qwen3.8-27B with config id: qwen3.8:27b-UD-Q8_K_XL-66:7000 [llama.cpp: http://192.168.100.66:7000]",
        "2026-11-25 23:05:19,001 DEBUG urllib3.connectionpool: http://192.168.100.66:7000 \"POST /v1/responses HTTP/1.1\" 200 None",
    ]


def test_real_format_correlates_one_request():
    log = RouterEventLog()
    kinds = []
    for line in _real_lines():
        result = log.ingest(line)
        if result is not None:
            kinds.append(result[0])
    # Auth OK lines are not correlated into request records.
    assert kinds == ["endpoint", "routing", "backend", "response"]
    rec = log.requests[0]
    assert rec.endpoint == "POST v1/responses"
    assert rec.mode == "test"
    assert rec.host == "http://192.168.100.66:7000"
    assert rec.engine == "llama.cpp"
    assert rec.config_id == "qwen3.8:27b-UD-Q8_K_XL-66:7000"
    assert rec.status == 200
    assert rec.duration_ms == 2560.0
    assert log.open_request is None


def test_urllib3_post_is_not_a_new_request():
    # The upstream reply mentions "POST /v1/responses" too; it must close, not open.
    line = "2026-11-25 23:05:19,001 DEBUG urllib3.connectionpool: http://192.168.100.66:7000 \"POST /v1/responses HTTP/1.1\" 200 None"
    kind, payload = parse_router_line(line)
    assert kind == "response"
    assert payload["status"] == 200
    assert payload["duration_ms"] is None


def test_urllib3_get_health_is_ignored():
    line = "2026-11-25 23:05:19,001 DEBUG urllib3.connectionpool: http://192.168.100.66:7000 \"GET /health HTTP/1.1\" 200 15"
    assert parse_router_line(line) is None


def test_registered_endpoint_is_not_a_request():
    line = "2026-11-25 22:29:33,914 INFO llm_router_api.register.register: Registered endpoint POST /api/rewrite_query (RewriteQuery)"
    assert parse_router_line(line) is None


def test_provider_failure_attaches_error_detail():
    log = RouterEventLog()
    log.ingest("2026-11-25 22:51:08,805 DEBUG llm_router_api.endpoints.endpoint_i: [POST] /v1/chat/completions => ['openai', 'lmstudio', 'vllm', 'llama.cpp', 'anthropic', 'azure_openai']")
    log.ingest("2026-11-25 22:51:08,808 DEBUG llm_router_api.endpoints.endpoint_i: Request model google/gemma-4-12b-it-playground with config id: gemma4_12b-vllm-79-llmrouter_api:7000 [vllm: http://192.168.100.79:7000]")
    log.ingest("2026-11-25 22:51:09,015 DEBUG urllib3.connectionpool: http://192.168.100.79:7000 \"POST /v1/chat/completions HTTP/1.1\" 400 199")
    log.ingest(
        "2026-11-25 22:51:09,017 ERROR llm_router_api.endpoints.endpoint_i: "
        "Provider request failed: HTTP 400 \u2014 400 Bad Request for url \u2014 "
        "provider: {\"error\":{\"code\":400,\"message\":\"request (24090 tokens) exceeds the available "
        "context size (21504 tokens), try increasing it\",\"type\":\"exceed_context_size_error\","
        "\"n_prompt_tokens\":24090,\"n_ctx\":21504}}"
    )
    rec = log.requests[0]
    assert rec.status == 400
    assert rec.error_type == "exceed_context_size_error"
    assert rec.prompt_tokens == 24090
    assert rec.ctx_tokens == 21504
    assert rec.host == "http://192.168.100.79:7000"


def test_semantic_detail_attaches_to_decision():
    log = RouterEventLog()
    lines = [
        "2026-11-25 22:30:04,978 INFO x: CodexRouting: semantic target=review similarity=0.4592 runner_up=test runner_similarity=0.4521 margin=0.0071",
        "2026-11-25 22:30:04,978 INFO x: Codex routing: mode=review source=semantic model=qwen/Qwen3.8-Flash-Next similarity=0.459 class=main reason=- evidence=- memory=miss semantic=accepted",
    ]
    for line in lines:
        log.ingest(line)
    rec = log.requests[0]
    assert rec.routing.semantic_target == "review"
    assert rec.routing.margin == 0.0071
    assert rec.routing.runner_up == "test"


def test_rejected_semantic_merges_both_lines():
    log = RouterEventLog()
    lines = [
        "2026-11-25 22:36:38,565 INFO x: CodexRouting: semantic target=review similarity=0.3789 runner_up=implement runner_similarity=0.3691 margin=0.0098",
        "2026-11-25 22:36:38,565 INFO x: CodexRouting: semantic match 'review' similarity=0.3789 is below threshold 0.4400",
        "2026-11-25 22:36:38,567 INFO x: Codex routing: mode=implement source=fallback model=qwen/Qwen3.8-Flash-Next similarity=0.369 class=main reason=no layer answered evidence=- memory=miss semantic=below threshold",
    ]
    for line in lines:
        log.ingest(line)
    rec = log.requests[0]
    assert rec.routing.semantic_target == "review"
    assert rec.routing.margin == 0.0098
    assert rec.routing.semantic_threshold == 0.44
    assert rec.mode == "implement"


def test_concurrent_requests_correlate_by_completion_order():
    # Two requests overlap; replies come back in completion order.
    lines = [
        "2026-11-25 22:53:06,474 DEBUG x: [POST] v1/responses => ['openai']",
        "2026-11-25 22:53:06,475 INFO x: Codex routing: mode=plan source=collaboration_mode model=qwen/Qwen3.8-Flash-Next similarity=1.000 class=main reason=- evidence=- memory=- semantic=-",
        "2026-11-25 22:53:06,479 DEBUG x: Request model qwen/Qwen3.8-Flash-Next with config id: qwen3.8:flash-next-UD-IQ4_XL-70:7000 [llama.cpp: http://192.168.100.70:7000]",
        "2026-11-25 22:53:06,539 DEBUG x: [POST] v1/responses => ['openai']",
        "2026-11-25 22:53:06,540 INFO x: Codex routing: mode=aux_title source=class model=qwen/Qwen3.8-27B similarity=1.000 class=aux_title reason=- evidence=- memory=- semantic=-",
        "2026-11-25 22:53:06,541 DEBUG x: Request model qwen/Qwen3.8-27B with config id: qwen3.8:27b-UD-Q8_K_XL-66:7000 [llama.cpp: http://192.168.100.66:7000]",
        "2026-11-25 22:53:09,000 DEBUG x: http://192.168.100.70:7000 \"POST /v1/responses HTTP/1.1\" 200 None",
        "2026-11-25 22:53:10,000 DEBUG x: http://192.168.100.66:7000 \"POST /v1/responses HTTP/1.1\" 200 None",
    ]
    log = RouterEventLog()
    for line in lines:
        log.ingest(line)
    assert len(log.requests) == 2
    first, second = log.requests
    assert first.mode == "plan" and first.status == 200
    assert second.mode == "aux_title" and second.status == 200
    assert log.open_request is None


def test_get_models_does_not_steal_correlation_slot():
    lines = [
        "2026-11-25 22:50:27,897 DEBUG x: [GET] v1/models => ['openai', 'lmstudio']",
        "2026-11-25 22:50:32,252 DEBUG x: [POST] v1/responses => ['openai']",
        "2026-11-25 22:50:32,300 INFO x: Codex routing: mode=plan source=phase model=m similarity=1.0 class=main reason=- evidence=- memory=- semantic=-",
    ]
    log = RouterEventLog()
    for line in lines:
        log.ingest(line)
    assert len(log.requests) == 2
    assert log.requests[1].mode == "plan"


# ------------------------------------------------------------ memory refusals
MEMORY_LINE = (
    "2026-12-06 00:36:15,713 INFO llm_router_api.endpoints.endpoint_i: "
    "Codex routing memory not written: incomparable history"
)
DECISION_LINE = (
    "2026-12-06 00:36:15,714 INFO llm_router_api.endpoints.endpoint_i: "
    "Codex routing: mode=git_review source=phase model=qwen/Qwen4-35B-A3B-Uncensored "
    "similarity=1.000 class=main reason=git diff evidence=command memory=conflict semantic=-"
)


def test_a_refused_memory_attaches_to_the_decision_below_it():
    log = RouterEventLog()
    kinds = [log.ingest(line)[0] for line in (MEMORY_LINE, DECISION_LINE)]
    assert kinds == ["memory_skip", "routing"]
    rec = log.requests[0]
    assert rec.routing.memory == "conflict"
    assert rec.routing.memory_skip == "incomparable history"
    assert rec.to_dict()["routing"]["memory_skip"] == "incomparable history"


def test_a_written_memory_leaves_the_field_empty():
    log = RouterEventLog()
    log.ingest(DECISION_LINE.replace("memory=conflict", "memory=hit"))
    assert log.requests[0].routing.memory_skip == ""


def test_a_refusal_with_no_decision_after_it_is_dropped():
    log = RouterEventLog()
    log.ingest(MEMORY_LINE)
    log.ingest("2026-12-06 00:36:30,000 INFO x: CodexRouting: semantic target=review similarity=0.4 runner_up=test runner_similarity=0.3 margin=0.1")
    log.ingest(DECISION_LINE)
    # The refusal was never claimed, so it must not follow the reader forward.
    assert log.requests[0].routing.memory_skip == ""


# --------------------------------------------------------- the router's own id
# The router numbers every line it writes about one request with the same id:
# the ``[POST]`` that announced it, the body logged under it, the decision, the
# backend it picked and the urllib3 reply that closed it. Lines written outside
# a request say so with ``[request_id=-]``.
REQ_A = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
REQ_B = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
REQ_C = "cccccccccccccccccccccccccccccccc"


def _post(request_id):
    return (
        "2026-12-06 04:56:53,647 DEBUG llm_router_api.endpoints.endpoint_i: "
        f"[POST] v1/responses => ['openai', 'lmstudio'] [request_id={request_id}]"
    )


def _probe(request_id):
    return (
        "2026-12-06 04:58:12,266 DEBUG llm_router_api.endpoints.endpoint_i: "
        f"[GET] v1/models => ['openai'] [request_id={request_id}]"
    )


def _decision(request_id, mode):
    return (
        "2026-12-06 04:56:53,648 DEBUG llm_router_api.endpoints.endpoint_i: "
        "Codex routing: mode=" + mode + " source=phase model=qwen/Qwen4-35B-A3B-Uncensored "
        "similarity=1.000 class=main reason=- evidence=- memory=- semantic=- "
        f"[request_id={request_id}]"
    )


def _reply(request_id, status):
    return (
        "2026-12-06 04:56:54,207 DEBUG urllib3.connectionpool: "
        'http://192.168.100.66:7000 "POST /v1/responses HTTP/1.1" '
        f"{status} None [request_id={request_id}]"
    )


def test_the_router_id_names_the_request_and_the_decision_below_it():
    log = RouterEventLog()
    log.ingest(_post(REQ_A))
    log.ingest(_decision(REQ_A, "implement"))
    record = log.requests[0]
    assert record.request_id == REQ_A
    assert record.routing.request_id == REQ_A
    # Both shapes reach the API: the record and the decision it carries.
    assert record.to_dict()["request_id"] == REQ_A
    assert record.to_dict()["routing"]["request_id"] == REQ_A


def test_a_probe_is_named_too_but_does_not_take_the_slot():
    log = RouterEventLog()
    log.ingest(_probe(REQ_C))
    assert log.open_request is None
    log.ingest(_post(REQ_A))
    log.ingest(_decision(REQ_A, "implement"))
    assert [record.request_id for record in log.requests] == [REQ_C, REQ_A]


def test_a_reply_is_matched_to_its_request_by_id_not_by_order():
    """Three requests in flight, and the replies come back out of order.

    The reply names the request it answers. Matching by arrival order instead
    hands each reply to whichever request was opened last, which here rotates
    the verdicts: 500 onto the newest request and 200 onto the two older ones.
    """
    log = RouterEventLog()
    lines = []
    for request_id, mode in ((REQ_A, "implement"), (REQ_B, "git_review"), (REQ_C, "test")):
        lines += [_post(request_id), _decision(request_id, mode)]
    lines += [_reply(REQ_A, 500), _reply(REQ_B, 200), _reply(REQ_C, 200)]
    for line in lines:
        log.ingest(line)
    by_id = {record.request_id: record for record in log.requests}
    assert by_id[REQ_A].status == 500 and by_id[REQ_A].mode == "implement"
    assert by_id[REQ_B].status == 200 and by_id[REQ_B].mode == "git_review"
    assert by_id[REQ_C].status == 200


def test_a_line_written_outside_a_request_names_no_request():
    """A dash is the router saying the line was written outside a request."""
    log = RouterEventLog()
    log.ingest(_post(REQ_A))
    log.ingest(_decision(REQ_A, "implement"))
    log.ingest(
        "2026-12-06 04:56:54,900 DEBUG urllib3.connectionpool: "
        'http://192.168.100.66:7000 "POST /v1/responses HTTP/1.1" 200 None [request_id=-]'
    )
    record = log.requests[0]
    # No id to go by, so the reply is matched the old way -- and the request
    # keeps the id it was announced under.
    assert record.request_id == REQ_A
    assert record.status == 200


def test_a_change_is_remembered_so_a_delta_can_repeat_the_row():
    """A record is created empty and filled in, so "created" is not "known"."""
    log = RouterEventLog()
    log.ingest(_post(REQ_A))
    assert list(log.changes) == []
    assert log.requests[0].revision == 0

    log.ingest(_decision(REQ_A, "implement"))
    assert [(rev, seq) for rev, seq in log.changes] == [(1, 1)]
    assert log.requests[0].revision == 1

    before = log.revision
    log.ingest(_reply(REQ_A, 200))
    assert [row.seq for row in log.changed(before)] == [1]
    assert log.changed(log.revision) == []
    assert log.requests[0].revision == before + 1


def _backend(request_id, host="http://192.168.100.70:7000"):
    return (
        "2026-12-06 05:02:02,316 DEBUG llm_router_api.endpoints.endpoint_i: "
        "Request model qwen/Qwen4-35B-A3B-Uncensored with config id: "
        "qwen3.4:35b-a3b-atomicchat-uncensored-70:7000 "
        f"[llama.cpp: {host}] [request_id={request_id}]"
    )


# ------------------------------------------------------- requests in flight at once
# The router runs four gunicorn workers, so one request's body is still being
# logged when another request's reply lands. Three of the 129 requests in
# ``sample_logs_3`` were split across two records that way: the ``[POST]`` made
# one, and because a reply for a *different* request closed the open slot in
# between, the decision had nowhere to go and made a second one -- same id, one
# record announced and one decided.
def test_a_reply_for_another_request_does_not_close_the_slot():
    log = RouterEventLog()
    log.ingest(_post(REQ_B))
    log.ingest(_decision(REQ_B, "test"))
    # REQ_A announces itself, and while its body is being written the router
    # answers the request that was already in flight.
    log.ingest(_post(REQ_A))
    log.ingest(_reply(REQ_B, 200))
    log.ingest(_decision(REQ_A, "implement"))
    assert len(log.requests) == 2
    by_id = {record.request_id: record for record in log.requests}
    assert by_id[REQ_A].endpoint == "POST v1/responses"
    assert by_id[REQ_A].mode == "implement"
    assert by_id[REQ_A].status is None
    assert by_id[REQ_B].status == 200


def test_a_whole_request_survives_an_interleaved_reply():
    """The announcement, the decision, the backend and the reply are one row."""
    log = RouterEventLog()
    log.ingest(_post(REQ_B))
    log.ingest(_decision(REQ_B, "test"))
    log.ingest(_post(REQ_A))
    log.ingest(_reply(REQ_B, 200))
    log.ingest(_decision(REQ_A, "implement"))
    log.ingest(_backend(REQ_A))
    log.ingest(_reply(REQ_A, 200))
    assert len(log.requests) == 2
    by_id = {record.request_id: record for record in log.requests}
    record = by_id[REQ_A]
    assert record.endpoint == "POST v1/responses"
    assert record.mode == "implement"
    assert record.host == "http://192.168.100.70:7000"
    assert record.status == 200
    assert by_id[REQ_B].status == 200


def test_the_decision_goes_to_the_request_its_id_names():
    """Not to whatever slot is open: the id is on both lines."""
    log = RouterEventLog()
    log.ingest(_post(REQ_A))
    log.ingest(_post(REQ_B))
    # Two announcements, one decision each -- and B decided first.
    log.ingest(_decision(REQ_B, "git_review"))
    log.ingest(_decision(REQ_A, "implement"))
    assert len(log.requests) == 2
    by_id = {record.request_id: record for record in log.requests}
    assert by_id[REQ_A].mode == "implement"
    assert by_id[REQ_B].mode == "git_review"


def test_the_router_side_of_a_request_is_reachable_by_its_id():
    """The join codex_history needs: the record, keyed by the id it is written under."""
    log = RouterEventLog()
    log.ingest(_post(REQ_A))
    log.ingest(_decision(REQ_A, "implement"))
    log.ingest(_backend(REQ_A, host="http://192.168.100.69:7000"))
    log.ingest(_reply(REQ_A, 200))
    log.ingest(_probe(REQ_C))
    outcomes = log.by_request_id()
    assert set(outcomes) == {REQ_A, REQ_C}
    assert outcomes[REQ_A]["host"] == "http://192.168.100.69:7000"
    assert outcomes[REQ_A]["endpoint"] == "POST v1/responses"
    assert outcomes[REQ_A]["status"] == 200
    assert outcomes[REQ_A]["duration_ms"] is not None
    assert outcomes[REQ_A]["candidates"] == ["openai", "lmstudio"]
    # A probe is a request too: announced, never answered, no host.
    assert outcomes[REQ_C] == {
        "endpoint": "GET v1/models", "model": "-", "provider": "-", "host": "-",
        "config_id": "-", "engine": "-", "status": None, "duration_ms": None,
        "candidates": ["openai"],
    }
