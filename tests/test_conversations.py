"""Agent histories: block recovery, session/run chaining, API-shaped views."""
import json

from pathlib import Path

from llm_router_log_viz.conversations import (
    ConversationIndex,
    PayloadBlockReader,
    collect_log_files,
    find_block,
    iter_log_records,
    normalize_decision,
    read_block_at,
)
from llm_router_log_viz.parser import parse_codex_routing_line as parse_routing_line

TS1 = "2026-12-01 10:00:00,100"
TS2 = "2026-12-01 10:00:04,200"
TS3 = "2026-12-01 10:00:09,300"
TS4 = "2026-12-01 10:00:15,400"

DECISION = (
    "2026-12-01 10:00:01,000 INFO [llm_router_plugins.routing.codex] Codex routing: "
    "mode=implement source=phase model=qwen/Qwen3.8-27B similarity=0.910 class=main "
    "reason=apply patch evidence=command memory=hit semantic=-"
)
AUX_DECISION = (
    "2026-12-01 10:01:00,000 INFO [llm_router_plugins.routing.codex] Codex routing: "
    "mode=aux_title source=phase model=qwen/Qwen3.8-27B similarity=1.000 class=aux_title "
    "reason=title evidence=- memory=- semantic=-"
)


def message(item_id, role, text):
    return {"type": "message", "id": item_id, "role": role,
            "content": [{"type": "input_text", "text": text}]}


def call(item_id, call_id, cmd, name="exec_command"):
    return {"type": "function_call", "id": item_id, "name": name, "call_id": call_id,
            "arguments": json.dumps({"cmd": cmd, "workdir": "/srv/repo"})}


def output(item_id, call_id, exit_code=0, wall=0.5, tokens=10):
    return {"type": "function_call_output", "id": item_id, "call_id": call_id,
            "output": (f"Chunk ID: 1\nWall time: {wall} seconds\n"
                       f"Process exited with code {exit_code}\n"
                       f"Original token count: {tokens}\nOutput:\nok\n")}


def reasoning(item_id, text="Sprawdzam repo."):
    return {"type": "reasoning", "id": item_id, "summary": [],
            "content": [{"type": "reasoning_text", "text": text}]}


ENV = message("msg_env", "user", "<environment_context>\n  <cwd>/srv/repo</cwd>\n</environment_context>")
PROMPT = message("msg_prompt", "user", "napraw testy i pokaż diff")
DEV = message("msg_dev", "developer", "You are a coding agent running in the Codex CLI")


def payload(items, thread="t-1", model="auto_codex", **extra):
    body = {
        "model": model,
        "instructions": "instrukcje",
        "input": items,
        "tools": [{"type": "function", "name": "exec_command"}],
        "prompt_cache_key": thread,
        "client_metadata": {"thread_id": thread, "turn_id": "turn-1", "root_turn_id": "root-1"},
    }
    body.update(extra)
    return body


def turn_metadata(**fields):
    """The escaped JSON the CLI hides in ``x-codex-turn-metadata``.

    The router flattens request headers into ``client_metadata``, so the CLI's
    own description of the turn arrives as a string inside a string.
    """
    base = {
        "installation_id": "inst-1",
        "session_id": "t-1",
        "thread_id": "t-1",
        "turn_id": "turn-1",
        "window_id": "t-1:3",
        "window_number": 3,
        "context_window_id": "ctx-3",
        "request_kind": "turn",
        "history_initialization": "new",
        "sandbox": "none",
        "sandbox_mode": "danger-full-access",
        "turn_started_at_unix_ms": 1796510467259,
    }
    base.update(fields)
    return json.dumps(base, ensure_ascii=False)


GIT_WORKSPACE = {
    "/srv/repo": {
        "associated_remote_urls": {"origin": "https://github.com/radlab-dev-group/llm-router"},
        "latest_git_commit_hash": "72b47a2e055593da3c50fac23232164434c2a43b",
        "has_changes": True,
    }
}


def block(_unused, payload_body, ts):
    """One logged request: the header line ending in ``{``, then the body.

    ``json.dumps`` opens with its own ``{`` line, which the header line already
    carries, so it is dropped here exactly like the router's pretty printer.
    """
    text = json.dumps(payload_body, indent=2, ensure_ascii=False)
    return [f"{ts} INFO llm_router_api.endpoints.endpoint_i: {{"] + text.split("\n")[1:]


BASE_ITEMS = [DEV, ENV, PROMPT]
CHAIN = BASE_ITEMS + [reasoning("rs_1"), call("fc_1", "call_1", "pytest -q"),
                      output("fco_1", "call_1", exit_code=0)]
DEEPER = CHAIN + [message("msg_a1", "assistant", "Jeden test padł."),
                  call("fc_2", "call_2", "git diff"), output("fco_2", "call_2", exit_code=1)]
# A compaction rewrites the history: same thread, a brand new item chain.
COMPACTED = [DEV, ENV, PROMPT, message("msg_summary", "user", "Podsumowanie kontekstu."),
             call("fc_3", "call_3", "ls -la"), output("fco_3", "call_3")]


def history_log():
    lines = []
    lines += block(lines, payload(BASE_ITEMS), TS1)
    lines.append(DECISION)
    lines += block(lines, payload(CHAIN), TS2)
    lines += block(lines, payload(DEEPER), TS3)
    lines += block(lines, payload(COMPACTED, thread="t-1"), TS4)
    lines.append("2026-12-01 10:00:20,000 DEBUG llm_router_api.core.lb: unrelated line")
    return "\n".join(lines) + "\n"


def interrupted_log():
    """A body whose middle is interrupted by another logger: dropped, not guessed."""
    body = json.dumps(payload(BASE_ITEMS), indent=2).split("\n")
    lines = [f"{TS1} INFO llm_router_api.endpoints.endpoint_i: {{"] + body[:5]
    lines.append(f"{TS1} DEBUG urllib3.connectionpool: Starting new HTTP connection (1): host:1")
    lines += body[5:]
    return "\n".join(lines) + "\n"


def test_block_reader_closes_on_a_lone_brace():
    reader = PayloadBlockReader()
    lines = history_log().splitlines()
    closed = [reader.feed(line, line_no=index) for index, line in enumerate(lines, 1)]
    blocks = [block for block in closed if block]
    assert len(blocks) == 4
    assert blocks[0]["line"] == 1
    assert blocks[0]["ts"] == TS1
    assert json.loads(blocks[0]["text"])["model"] == "auto_codex"
    assert reader.dropped == 0 and reader.truncated == 0


def test_block_reader_drops_an_interrupted_body_and_counts_it():
    reader = PayloadBlockReader()
    for index, line in enumerate(interrupted_log().splitlines(), 1):
        reader.feed(line, line_no=index)
    assert reader.blocks == 0
    assert reader.dropped == 1


def test_is_body_line_separates_a_body_from_an_interleaved_logger():
    """Asked after ``feed``, the buffer says which lines were not log lines."""
    reader = PayloadBlockReader()
    lines = [
        f"{TS1} INFO llm_router_api.endpoints.endpoint_i: {{",
        '  "model": "auto_codex",',
        f"{TS1} DEBUG urllib3.connectionpool: Starting new HTTP connection (1): host:1",
        "}",
        f"{TS2} INFO llm_router_plugins.routing.codex Codex routing: mode=implement",
    ]
    kinds = []
    for number, line in enumerate(lines, 1):
        reader.feed(line, line_no=number)
        kinds.append(reader.is_body_line(line))
    # The opener and the body line belong to the block; the interleaved logger
    # dropped it, so its line is a log line again.
    assert kinds == [True, True, False, False, False]
    assert reader.blocks == 0 and reader.dropped == 1


REQUEST_ID = "d8c0d73d8c634ad385455d56389357d9"


def tagged_log():
    """The same history through a router that tags every line it writes.

    The marker lands on the ``}`` the block reader ends on, so a body has to
    close on ``} [request_id=…]`` -- and what comes back still has to be JSON.
    The opener keeps no marker: the pretty printer writes the body, not the
    log formatter that tags the line.
    """
    def tag(line):
        return f"{line} [request_id={REQUEST_ID}]"

    lines = []
    for body, ts in ((payload(BASE_ITEMS), TS1), (payload(CHAIN), TS2)):
        body_lines = block(lines, body, ts)
        lines += body_lines[:-1]
        lines.append(tag(body_lines[-1]))
        lines.append(tag(DECISION))
    return "\n".join(lines) + "\n"


def test_a_tagged_closing_brace_still_closes_the_body():
    reader = PayloadBlockReader()
    blocks = [found for found in
              (reader.feed(line, line_no=number)
               for number, line in enumerate(tagged_log().splitlines(), 1))
              if found]
    assert len(blocks) == 2
    assert reader.dropped == 0 and reader.truncated == 0
    # The marker is router chrome: the body handed back is still parseable.
    assert blocks[1]["text"].endswith("\n}")
    assert json.loads(blocks[1]["text"])["model"] == "auto_codex"
    assert json.loads(blocks[1]["text"])["prompt_cache_key"] == "t-1"


def test_a_tagged_log_yields_payloads_and_an_untouched_decision(tmp_path):
    log = _write_log(tmp_path, tagged_log(), "router.log")
    records = list(iter_log_records(log))
    assert [record["kind"] for record in records] == ["payload", "decision"] * 2
    decision = records[1]["decision"]
    assert decision["mode"] == "implement"
    # Left in place, the marker would be the value of the last field.
    assert decision["semantic"] == "-"


def test_the_live_tail_reads_a_tagged_history(tmp_path):
    index = ConversationIndex(live_source=str(tmp_path / "router.log"))
    for number, line in enumerate(tagged_log().splitlines(), 1):
        index.ingest_line(line, line_no=number)

    snapshot = index.snapshot()
    assert snapshot["totals"]["requests"] == 2
    row = snapshot["sessions"][0]
    assert row["modes"] == {"implement": 2}
    assert [step["seq"] for step in index.conversation("t-1")["steps"]] == [1, 2]


REQ_A = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
REQ_B = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"


def in_flight_log():
    """Two requests received before either is dispatched.

    The router writes the body when it receives a request and the
    ``Codex routing:`` line when it dispatches it, so with two in flight the
    log holds both bodies first and then both decisions -- in the order the
    requests arrived, not the order they were answered in. Every line of a
    request's life carries its id, which is the only thing that says which
    decision belongs to which body.
    """
    def tag(line, request_id):
        return f"{line} [request_id={request_id}]"

    lines = []
    for request_id, body, ts in ((REQ_A, payload(BASE_ITEMS), TS1),
                                 (REQ_B, payload(CHAIN), TS2)):
        body_lines = block(lines, body, ts)
        lines += body_lines[:-1]
        lines.append(tag(body_lines[-1], request_id))
    lines.append(tag(DECISION, REQ_A))
    lines.append(tag(DECISION.replace("mode=implement", "mode=git_review"), REQ_B))
    return "\n".join(lines) + "\n"


def test_a_request_carries_the_router_id_off_the_brace_that_closed_it(tmp_path):
    index = ConversationIndex(live_source=str(tmp_path / "router.log"))
    for number, line in enumerate(tagged_log().splitlines(), 1):
        index.ingest_line(line, line_no=number)
    # Both bodies of that log belong to one request id, because the router
    # wrote it on the ``}`` that closed each of them.
    steps = index.conversation("t-1")["steps"]
    assert [step["request_id"] for step in steps] == [REQUEST_ID, REQUEST_ID]


def test_a_decision_is_claimed_by_the_router_id_not_by_arrival(tmp_path):
    """Both bodies on disk before either decision -- so order is not enough."""
    index = ConversationIndex(live_source=str(tmp_path / "router.log"))
    for number, line in enumerate(in_flight_log().splitlines(), 1):
        index.ingest_line(line, line_no=number)
    steps = index.conversation("t-1")["steps"]
    assert [step["request_id"] for step in steps] == [REQ_A, REQ_B]
    # Arrival order would have handed the first decision to the newest body.
    assert [step["mode"] for step in steps] == ["implement", "git_review"]


def test_the_scanner_names_a_request_and_claims_its_decision_by_id(tmp_path):
    log = _write_log(tmp_path, in_flight_log(), "router.log")
    records = list(iter_log_records(log))
    assert [record["kind"] for record in records] == ["payload"] * 2 + ["decision"] * 2
    assert [record["request_id"] for record in records[:2]] == [REQ_A, REQ_B]
    assert [record["decision"]["request_id"] for record in records[2:]] == [REQ_A, REQ_B]

    index = ConversationIndex()
    index.scan(log)
    steps = index.conversation("t-1")["steps"]
    assert [step["request_id"] for step in steps] == [REQ_A, REQ_B]
    assert [step["mode"] for step in steps] == ["implement", "git_review"]


def test_a_decision_with_no_id_to_go_by_falls_back_to_arrival_order(tmp_path):
    """The same log with the router's ids taken off: order is all there is."""
    lines = [
        line.replace(f" [request_id={REQ_A}]", "").replace(f" [request_id={REQ_B}]", "")
        for line in in_flight_log().splitlines()
    ]
    index = ConversationIndex(live_source=str(tmp_path / "router.log"))
    for number, line in enumerate(lines, 1):
        index.ingest_line(line, line_no=number)
    steps = index.conversation("t-1")["steps"]
    # Nothing names a request, so the first decision lands on the newest body --
    # exactly the swap the id above is there to correct.
    assert [step["request_id"] for step in steps] == ["", ""]
    assert [step["mode"] for step in steps] == ["git_review", "implement"]


def test_iter_log_records_yields_payloads_and_decisions_in_stream_order():
    log = _write_log(Path("/tmp") / "conv_iter", history_log(), "router.log")
    records = list(iter_log_records(log))
    kinds = [record["kind"] for record in records]
    assert kinds.count("payload") == 4
    assert kinds.count("decision") == 1
    # The decision follows the request it belongs to.
    assert kinds.index("decision") == 1
    assert records[0]["offset"] == 0
    assert records[0]["line"] == 1
    assert records[0]["ts"] == TS1


def test_collect_log_files_walks_rotations_oldest_first(tmp_path):
    for name in ("llm-router.log", "llm-router.log.1", "llm-router.log.10", "llm-router.log.2", "other.log"):
        (tmp_path / name).write_text("x\n", encoding="utf-8")
    names = [path.name for path in collect_log_files(tmp_path)]
    assert names == ["llm-router.log.10", "llm-router.log.2", "llm-router.log.1", "llm-router.log", "other.log"]


def test_live_ingest_chains_runs_and_attaches_decisions(tmp_path):
    index = ConversationIndex(live_source=str(tmp_path / "router.log"))
    for number, line in enumerate(history_log().splitlines(), 1):
        index.ingest_line(line, line_no=number)

    snapshot = index.snapshot()
    assert snapshot["totals"]["requests"] == 4
    assert len(snapshot["sessions"]) == 1
    row = snapshot["sessions"][0]
    assert row["thread"] == "t-1"
    assert row["title"] == "napraw testy i pokaż diff"
    assert row["cwd"] == "/srv/repo"
    assert row["commands"] == 3
    assert row["failed"] == 1
    assert row["modes"] == {"implement": 1}
    # The compaction starts a new item chain: 2 runs, 1 turn.
    assert row["runs"] == 2
    assert row["turns"] == 1

    detail = index.conversation("t-1")
    steps = detail["steps"]
    assert [step["seq"] for step in steps] == [1, 2, 3, 4]
    assert [step["n_items"] for step in steps] == [3, 6, 9, 6]
    # delta = items this request introduced to the session (the first one brings
    # the whole starting context, the rest are the agent's own steps).
    assert [step["delta"] for step in steps] == [3, 3, 3, 3]
    assert steps[0]["mode"] == "implement"
    assert steps[0]["run"] == 0 and steps[3]["run"] == 1
    # A prompt is read off the items this request *added*, so the restarted run
    # reports the user message the compaction put in front of the agent.
    assert steps[3]["prompt"] == "Podsumowanie kontekstu."

    entries = detail["entries"]
    by_type = {}
    for entry in entries:
        by_type.setdefault(entry["type"], []).append(entry)
    assert len(by_type["function_call"]) == 3
    # Every result is nested under its call, none is listed twice.
    assert all(entry.get("output") for entry in by_type["function_call"])
    assert "function_call_output" not in by_type
    failed = [entry for entry in by_type["function_call"] if entry["output"]["exit_code"] == 1]
    assert len(failed) == 1
    assert failed[0]["summary"] == "git diff"
    assert failed[0]["category"] == "git"

    charts = detail["charts"]
    assert [point["items"] for point in charts["context"]] == [3, 6, 9, 6]
    assert charts["tools"][0]["name"] == "exec_command"
    assert {row["code"] for row in charts["exits"]} == {"0", "1"}
    assert {"implement"} >= {row["mode"] for row in charts["modes"]}


def test_request_payload_is_read_back_from_the_source_file(tmp_path):
    path = _write_log(tmp_path, history_log(), "router.log")
    index = ConversationIndex()
    index.scan(path)
    # The scan knows byte offsets, so the drawer never needs the body cache.
    body = index.request_payload("t-1", 3)
    assert body["origin"] == "offset"
    assert len(body["payload"]["input"]) == 9
    assert body["step"]["mode"] is None
    assert body["tools"] == ["exec_command"]
    assert index.request_payload("t-1", 99) is None


def test_request_payload_falls_back_to_the_cached_body(tmp_path):
    index = ConversationIndex(live_source=str(tmp_path / "router.log"))
    for number, line in enumerate(history_log().splitlines(), 1):
        index.ingest_line(line, line_no=number)
    body = index.request_payload("t-1", 2)
    assert body["origin"] == "cache"
    assert [item["id"] for item in body["payload"]["input"]][:3] == ["msg_dev", "msg_env", "msg_prompt"]


def test_duplicate_requests_are_counted_not_stored_twice(tmp_path):
    text = history_log()
    index = ConversationIndex()
    first = index.scan(_write_log(tmp_path, text, "a.log"))
    # The same file copied into another directory (the corpus ships copies).
    index.scan(_write_log(tmp_path / "copy", text, "b.log"))
    assert index.snapshot()["totals"]["duplicates"] == 4
    assert index.snapshot()["totals"]["requests"] == 4
    assert first["requests"] == 4 and first["sessions"] == 1
    # Every file reports the requests it holds; only the copy added none.
    assert [(row["requests"], row["new"]) for row in index.snapshot()["files"]] == [(4, 4), (4, 0)]


QUOTED = message(
    "msg_quote",
    "assistant",
    "Router zalogował: Codex routing: mode=review source=phase model=qwen/x "
    "similarity=1.000 class=main reason=cytat",
)


def test_a_decision_quoted_inside_a_body_is_not_a_decision(tmp_path):
    """A body quotes whatever the agent read; measured: 48 of 334 such lines."""
    lines = block([], payload(BASE_ITEMS), TS1)
    lines += block([], payload(BASE_ITEMS + [QUOTED]), TS2)
    lines.append(DECISION)
    index = ConversationIndex(live_source=str(tmp_path / "router.log"))
    for number, line in enumerate("\n".join(lines).splitlines(), 1):
        index.ingest_line(line, line_no=number)

    steps = index.conversation("t-1")["steps"]
    # The quote arrives while request #1 is still undecided and would otherwise
    # be attached to it; the decision line below the bodies belongs to request #2.
    assert [step["mode"] for step in steps] == [None, "implement"]
    assert len(steps) == 2


def test_aux_request_gets_its_own_session_and_a_flag(tmp_path):
    lines = block([], payload([DEV, ENV, message("msg_t", "user", "Generate a title")],
                             thread="t-aux", text={"format": {"type": "json_schema"}}), TS1)
    lines.append(AUX_DECISION)
    index = ConversationIndex()
    index.scan(_write_log(tmp_path, "\n".join(lines) + "\n", "aux.log"))
    row = index.snapshot()["sessions"][0]
    assert row["thread"] == "t-aux"
    assert row["aux_only"] is True
    assert row["modes"] == {"aux_title": 1}
    assert row["aux"] == 1


def test_scan_payloads_dir_reads_exported_documents(tmp_path):
    doc = {
        "id": 7,
        "source": "agents-conversation/codex/conv-01/full-session.log",
        "line": 4211,
        "logged_at": "2026-10-09 03:51:10,604",
        "trigger": "auto_codex",
        "routed": True,
        "decision": {"mode": "git_review", "model": "qwen/Qwen3.8-27B", "layer": "phase",
                     "similarity": 1.0, "class": "main", "reason": "git log",
                     "evidence": "command", "gold_label": "git_review"},
        "recorded": {"mode": "implement", "source": "fallback"},
        "payload": payload(BASE_ITEMS + [reasoning("rs_x")], thread="t-doc"),
    }
    (tmp_path / "codex_payload_007.json").write_text(json.dumps(doc), encoding="utf-8")
    index = ConversationIndex()
    # The gold export routes nothing: the router never decided, only the
    # evaluation labelled the request. That decision must still be attached.
    unrouted = dict(doc, id=8, line=4212, routed=False, recorded=None,
                    decision={"mode": None, "model": "qwen/Qwen3.8-27B", "layer": None,
                              "similarity": None, "class": None, "reason": None,
                              "evidence": None, "gold_label": "implement"})
    unrouted["payload"] = payload(BASE_ITEMS + [reasoning("rs_y")], thread="t-doc")
    (tmp_path / "codex_payload_008.json").write_text(json.dumps(unrouted), encoding="utf-8")
    # A gold-only *title* session: the rail must still know it is aux, or the
    # "bez aux" toggle would leave every title generator in the list.
    title_doc = dict(doc, id=9, line=4213, routed=False, recorded=None,
                     decision={"mode": None, "model": "qwen/Qwen3.8-27B", "layer": None,
                               "similarity": None, "class": None, "reason": None,
                               "evidence": None, "gold_label": "aux_title"})
    title_doc["payload"] = payload(BASE_ITEMS + [reasoning("rs_z")], thread="t-gold-aux")
    (tmp_path / "codex_payload_009.json").write_text(json.dumps(title_doc), encoding="utf-8")
    result = index.scan_payloads_dir(tmp_path)
    assert result["files"] == 3 and result["requests"] == 3
    assert [(row["requests"], row["new"])
            for row in index.snapshot()["files"]] == [(1, 1), (1, 1), (1, 1)]
    rows = {row["thread"]: row for row in index.snapshot()["sessions"]}
    row = rows["t-doc"]
    assert row["thread"] == "t-doc"
    assert row["routed"] == 1
    assert row["modes"] == {"git_review": 1}
    assert row["gold_modes"] == {"implement": 1}
    assert row["aux_only"] is False
    assert rows["t-gold-aux"]["gold_modes"] == {"aux_title": 1}
    assert rows["t-gold-aux"]["aux"] == 1
    assert rows["t-gold-aux"]["aux_only"] is True
    detail = index.conversation("t-doc")
    step = detail["steps"][0]
    assert step["mode"] == "git_review"
    assert step["gold_label"] == "git_review"
    assert step["recorded_mode"] == "implement"
    second = detail["steps"][1]
    assert second["mode"] is None and second["routed"] is False
    assert second["gold_label"] == "implement"
    body = index.request_payload("t-doc", 1)
    assert body["origin"] == "export"
    assert len(body["payload"]["input"]) == 4


def test_normalize_decision_accepts_both_shapes():
    event = parse_routing_line(DECISION, line_no=10).to_dict()
    normalized = normalize_decision(event)
    assert normalized["mode"] == "implement"
    assert normalized["class"] == "main"
    assert normalized["reason"] == "apply patch"
    assert normalized["line_no"] == 10
    assert normalize_decision({"request_class": "main", "reason": "x"})["class"] == "main"
    assert normalize_decision(None) is None
    assert normalize_decision({"mode": None, "layer": None, "reason": None}) is None
    # The gold export labels requests the router never routed: no mode, no
    # layer, no reason -- but the evaluation label has to survive.
    gold_only = normalize_decision({"mode": None, "layer": None, "model": "qwen/x",
                                    "gold_label": "aux_title"})
    assert gold_only is not None
    assert gold_only["mode"] is None and gold_only["gold_label"] == "aux_title"
    assert normalize_decision({"model": "qwen/x"}) is None


def _write_log(path, text, name=None):
    """Write a router log; ``name`` places it inside the ``path`` directory."""
    target = Path(path) if name is None else Path(path) / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return target


# ------------------------------------------------------- what the CLI said itself
def test_turn_metadata_is_read_out_of_client_metadata():
    index = ConversationIndex()
    body = payload(BASE_ITEMS, client_metadata={
        "thread_id": "t-1",
        "turn_id": "turn-1",
        "x-codex-turn-metadata": turn_metadata(workspaces=GIT_WORKSPACE),
    })
    step = index.add_payload("a.log", 10, TS1, body, offset=0)
    assert step["request_kind"] == "turn"
    assert step["window"] == 3
    assert step["window_id"] == "ctx-3"
    assert step["installation"] == "inst-1"
    assert step["repo"] == "/srv/repo"
    assert step["repo_remote"] == "https://github.com/radlab-dev-group/llm-router"
    assert step["repo_commit"] == "72b47a2e0555"
    assert step["repo_dirty"] is True
    assert step["history_init"] == "new"
    assert step["turn_start_epoch"] == 1796510467.259


def test_the_request_says_how_much_thinking_it_asked_for():
    """``reasoning.effort`` on the request, counted per session."""
    index = ConversationIndex()
    hard = payload(BASE_ITEMS, reasoning={"effort": "xhigh", "summary": "auto"})
    soft = payload(BASE_ITEMS + [PROMPT], reasoning={"effort": "high", "summary": "auto"})
    index.add_payload("a.log", 10, TS1, hard, offset=0)
    index.add_payload("a.log", 20, TS2, soft, offset=0)

    detail = index.conversation("t-1")
    assert [step["effort"] for step in detail["steps"]] == ["xhigh", "high"]
    assert detail["charts"]["effort"] == [
        {"effort": "xhigh", "count": 1, "pct": 50.0},
        {"effort": "high", "count": 1, "pct": 50.0},
    ]


def test_the_turn_metadata_answers_when_the_request_does_not():
    """The CLI says the effort twice; a request without one still gets one."""
    index = ConversationIndex()
    body = payload(BASE_ITEMS, client_metadata={
        "thread_id": "t-1",
        "x-codex-turn-metadata": turn_metadata(reasoning_effort="xhigh"),
    })
    step = index.add_payload("a.log", 10, TS1, body, offset=0)
    assert step["effort"] == "xhigh"
    # Measured: the compaction call is the one request whose two answers differ.
    plain = payload(BASE_ITEMS, reasoning={"effort": "xhigh"})
    plain["client_metadata"] = {"thread_id": "t-1",
                                "x-codex-turn-metadata": turn_metadata()}
    assert index.add_payload("a.log", 20, TS2, plain, offset=0)["effort"] == "xhigh"
    assert index.add_payload("a.log", 30, TS3, payload(BASE_ITEMS), offset=0)["effort"] == ""


def test_a_tool_declaration_without_a_name_is_named_by_its_type():
    """The web-search tool arrives as ``{"type": "web_search", ...}``."""
    index = ConversationIndex()
    body = payload(BASE_ITEMS, tools=[
        {"type": "function", "name": "exec_command"},
        {"type": "web_search", "external_web_access": True},
    ])
    step = index.add_payload("a.log", 10, TS1, body, offset=0)
    assert step["tools"] == ["exec_command", "web_search"]


def test_a_compaction_request_names_why_the_history_was_rewritten():
    index = ConversationIndex()
    turn = turn_metadata(
        request_kind="compaction",
        compaction={"trigger": "auto", "reason": "context_limit",
                    "implementation": "responses", "phase": "mid_turn",
                    "strategy": "memento"},
    )
    body = payload(BASE_ITEMS, client_metadata={
        "thread_id": "t-1", "x-codex-turn-metadata": turn,
    })
    step = index.add_payload("a.log", 10, TS1, body, offset=0)
    assert step["compaction"] == {
        "trigger": "auto", "reason": "context_limit", "implementation": "responses",
        "phase": "mid_turn", "strategy": "memento",
    }
    assert index.conversation("t-1")["steps"][0]["compaction"]["strategy"] == "memento"
    # Every other request carries nothing to explain.
    assert index.add_payload("a.log", 20, TS2, payload(BASE_ITEMS), offset=0)["compaction"] is None


def test_a_projectless_turn_names_no_workspace_but_says_why():
    index = ConversationIndex()
    body = payload(BASE_ITEMS, client_metadata={
        "thread_id": "t-1",
        "x-codex-turn-metadata": turn_metadata(workspace_kind="projectless"),
    })
    step = index.add_payload("a.log", 10, TS1, body, offset=0)
    assert step["repo"] == ""
    assert step["repo_dirty"] is None
    assert step["workspace_kind"] == "projectless"
    session = index.snapshot()["sessions"][0]
    assert session["repos"] == []
    assert session["workspace_kinds"] == {"projectless": 1}


def test_a_broken_turn_metadata_is_ignored_not_raised():
    index = ConversationIndex()
    body = payload(BASE_ITEMS, client_metadata={
        "thread_id": "t-1",
        "x-codex-turn-metadata": "{ nie json",
    })
    step = index.add_payload("a.log", 10, TS1, body, offset=0)
    assert step is not None
    assert step["request_kind"] == ""
    assert step["window"] is None
    assert step["repo"] == ""


def test_a_session_reports_its_windows_and_repos():
    index = ConversationIndex()
    for number, (ts, meta) in enumerate([
        (TS1, turn_metadata(window_number=0, context_window_id="ctx-a",
                            workspaces=GIT_WORKSPACE)),
        (TS2, turn_metadata(window_number=1, context_window_id="ctx-a",
                            workspaces=GIT_WORKSPACE)),
        (TS3, turn_metadata(request_kind="compaction", window_number=2,
                            context_window_id="ctx-b", workspace_kind="projectless")),
    ], 1):
        index.add_payload("a.log", 10 + number, ts, payload(
            BASE_ITEMS, client_metadata={"thread_id": "t-1", "x-codex-turn-metadata": meta},
        ), offset=0)
    session = index.snapshot()["sessions"][0]
    assert session["windows"] == 2
    assert session["request_kinds"] == {"turn": 2, "compaction": 1}
    assert session["workspace_kinds"] == {"projectless": 1}
    assert len(session["repos"]) == 1
    repo = session["repos"][0]
    assert (repo["name"], repo["requests"], repo["dirty"]) == ("repo", 2, 2)
    assert repo["commits"] == ["72b47a2e0555"]


# ------------------------------------------------------- what the memory refused
MEMORY_SKIP = (
    "2026-12-01 10:00:00,900 INFO llm_router_api.endpoints.endpoint_i: "
    "Codex routing memory not written: incomparable history"
)
CONFLICT_DECISION = (
    "2026-12-01 10:00:01,000 INFO llm_router_api.endpoints.endpoint_i: "
    "Codex routing: mode=implement source=phase model=qwen/Qwen3.8-27B "
    "similarity=0.910 class=main reason=apply patch evidence=command "
    "memory=conflict semantic=-"
)


def test_a_refusal_is_charged_to_the_decision_on_the_next_line(tmp_path):
    lines = block([], payload(BASE_ITEMS), TS1)
    lines.append(MEMORY_SKIP)
    lines.append(CONFLICT_DECISION)
    index = ConversationIndex(live_source=str(tmp_path / "router.log"))
    for number, line in enumerate(lines, 1):
        index.ingest_line(line, line_no=number)

    step = index.conversation("t-1")["steps"][0]
    assert step["memory"] == "conflict"
    assert step["memory_skip"] == "incomparable history"
    session = index.snapshot()["sessions"][0]
    assert session["memory"] == {"conflict": 1}
    assert session["memory_skips"] == {"incomparable history": 1}
    assert index.conversation("t-1")["charts"]["memory"] == [
        {"memory": "conflict", "count": 1, "pct": 100.0},
    ]


def test_the_scanner_pairs_a_refusal_the_same_way(tmp_path):
    lines = block([], payload(BASE_ITEMS), TS1)
    lines.append(MEMORY_SKIP)
    lines.append(CONFLICT_DECISION)
    path = _write_log(tmp_path, "\n".join(lines) + "\n", "router.log")
    decisions = [record["decision"] for record in iter_log_records(path)
                 if record["kind"] == "decision"]
    assert len(decisions) == 1
    assert decisions[0]["memory"] == "conflict"
    assert decisions[0]["memory_skip"] == "incomparable history"


def test_a_refusal_whose_decision_never_arrived_is_not_reused(tmp_path):
    """Measured: all 149 refusals sit one line above a decision, so the rule is
    tight enough to say when that decision is missing instead."""
    lines = block([], payload(BASE_ITEMS), TS1)
    lines.append(MEMORY_SKIP)
    lines += block([], payload(CHAIN), TS2)
    lines.append(CONFLICT_DECISION)
    index = ConversationIndex(live_source=str(tmp_path / "router.log"))
    for number, line in enumerate(lines, 1):
        index.ingest_line(line, line_no=number)

    steps = index.conversation("t-1")["steps"]
    assert [step["memory"] for step in steps] == [None, "conflict"]
    assert [step["memory_skip"] for step in steps] == [None, None]
    assert index.snapshot()["sessions"][0]["memory_skips"] == {}


def test_a_memory_verdict_of_dash_is_counted_but_not_drawn(tmp_path):
    """An older router logs `memory=-`: the absence of a verdict, not a fourth."""
    lines = block([], payload(BASE_ITEMS), TS1)
    lines.append(MEMORY_SKIP)
    lines.append(CONFLICT_DECISION)
    lines += block([], payload(CHAIN), TS2)
    lines.append(DECISION.replace("memory=hit", "memory=-"))
    index = ConversationIndex(live_source=str(tmp_path / "router.log"))
    for number, line in enumerate(lines, 1):
        index.ingest_line(line, line_no=number)

    row = index.snapshot()["sessions"][0]
    assert row["memory"] == {"conflict": 1, "-": 1}
    assert row["memory_unreported"] == 1
    assert index.conversation("t-1")["charts"]["memory"] == [
        {"memory": "conflict", "count": 1, "pct": 100.0},
    ]


def test_a_session_with_no_memory_verdict_at_all_draws_nothing():
    index = ConversationIndex()
    for number, ts in enumerate([TS1, TS2], 1):
        index.add_payload("a.log", 10 + number, ts, payload(BASE_ITEMS), offset=0)
    index.add_decision({"mode": "test", "memory": "-"}, source="a.log")
    row = index.snapshot()["sessions"][0]
    assert row["memory_unreported"] == 1
    assert index.conversation("t-1")["charts"]["memory"] == []


# ------------------------------------------------- what the router did with it
def test_a_step_carries_the_request_the_router_answered(tmp_path):
    """The payload says what the agent asked for; the outcome says where it went.

    The two halves are joined by the id the router writes on every line of a
    request's life, which is why the index takes the outcomes from its caller
    instead of looking them up: the records live in the routing model.
    """
    index = ConversationIndex(live_source=str(tmp_path / "router.log"))
    for number, line in enumerate(in_flight_log().splitlines(), 1):
        index.ingest_line(line, line_no=number)
    assert [step["router"] for step in index.conversation("t-1")["steps"]] == [{}, {}]
    outcomes = {
        REQ_A: {
            "endpoint": "POST v1/responses",
            "host": "http://10.0.0.5:7000",
            "config_id": "qwen3.8:27b-66:7000",
            "engine": "llama.cpp",
            "status": 200,
            "duration_ms": 476.0,
            "candidates": ["openai", "lmstudio"],
        },
    }
    steps = index.conversation("t-1", outcomes=outcomes)["steps"]
    assert steps[0]["router"]["host"] == "http://10.0.0.5:7000"
    assert steps[0]["router"]["duration_ms"] == 476.0
    assert steps[0]["router"]["endpoint"] == "POST v1/responses"
    # The second request announced itself and was never answered in this log.
    assert steps[1]["router"] == {}


def test_an_outcome_for_a_request_that_is_not_a_step_is_dropped(tmp_path):
    index = ConversationIndex(live_source=str(tmp_path / "router.log"))
    for number, line in enumerate(in_flight_log().splitlines(), 1):
        index.ingest_line(line, line_no=number)
    steps = index.conversation("t-1", outcomes={"zz" * 16: {"host": "http://x:1"}})["steps"]
    assert [step["router"] for step in steps] == [{}, {}]


# ------------------------------------------------------------- reading a body back
def _deep_log(tmp_path):
    """A log whose first body starts past the 20 000th line."""
    filler = [
        f"2026-12-01 10:00:00,000 INFO llm_router_api.endpoints.endpoint_i: filler {i}"
        for i in range(20_010)
    ]
    body = block([], payload(BASE_ITEMS), TS1)
    opener = len(filler) + 1
    path = _write_log(tmp_path, "\n".join(filler + body) + "\n", "router.log")
    return path, opener


def test_a_body_logged_past_the_twenty_thousandth_line_is_found(tmp_path):
    """The rescan cap counted *lines*, not blocks, and a body is 5 000 lines long.

    Of the 114 requests `sample_logs_3` logs, the drawer could reassemble the
    first one and answered ``payload niedostępny`` for the other 113.
    """
    path, opener = _deep_log(tmp_path)
    found = find_block(path, opener)
    assert found is not None
    assert found["line"] == opener
    assert len(json.loads(found["text"])["input"]) == 3
    # A line inside the body is not the start of one.
    assert find_block(path, opener + 2) is None
    # ... and neither is a line the file does not have.
    assert find_block(path, 10_000_000) is None


def test_read_block_at_is_not_stopped_by_the_line_number_it_is_given(tmp_path):
    """It seeks, so the line it is told about must not end the walk."""
    path, opener = _deep_log(tmp_path)
    with open(path, "rb") as handle:
        for _ in range(opener - 1):
            handle.readline()
        offset = handle.tell()
    found = read_block_at(path, offset, line_no=opener)
    assert found is not None
    assert found["line"] == opener
    assert len(json.loads(found["text"])["input"]) == 3


# ------------------------------------------------------------ where time went
REQ_C = "cccccccccccccccccccccccccccccccc"
REQ_D = "dddddddddddddddddddddddddddddddd"


def time_split_log():
    """Four requests at known moments, tagged the way the router tags a body.

    The distance between two of them is a whole turn -- the agent reading the
    reply, running the tools, writing the next prompt -- and the router's number
    is the slice inside one of them. Two of the four have no reply in the log,
    so no duration for them and a router share that is a lower bound.
    """
    lines: list = []
    for request_id, body, ts in ((REQ_A, payload(BASE_ITEMS), TS1),
                                 (REQ_B, payload(CHAIN), TS2),
                                 (REQ_C, payload(DEEPER), TS3),
                                 (REQ_D, payload(COMPACTED), TS4)):
        body_lines = block(lines, body, ts)
        lines += body_lines[:-1]
        lines.append(f"{body_lines[-1]} [request_id={request_id}]")
    return "\n".join(lines) + "\n"


TIME_OUTCOMES = {
    REQ_A: {"duration_ms": 1200, "host": "192.168.100.70:7001", "status": 200},
    REQ_B: {"duration_ms": 800, "host": "192.168.100.69:7000", "status": 200},
}


def _time_split(tmp_path):
    index = ConversationIndex(live_source=str(tmp_path / "router.log"))
    for number, line in enumerate(time_split_log().splitlines(), 1):
        index.ingest_line(line, line_no=number)
    return index.conversation("t-1", outcomes=TIME_OUTCOMES)["charts"]["time"]


def test_the_time_of_a_session_is_split_between_the_router_and_the_agent(tmp_path):
    """TS1..TS4 are 4.1 s, 5.1 s and 6.1 s apart; two requests took 1.2 s and 0.8 s."""
    time = _time_split(tmp_path)
    assert time["span_ms"] == 15300.0
    assert time["router_ms"] == 2000.0
    assert time["agent_ms"] == 13300.0
    assert time["router_pct"] == 13.1
    assert time["answered"] == 2 and time["unmeasured"] == 2
    points = time["points"]
    assert [point["seq"] for point in points] == [1, 2, 3, 4]
    # The gap to the next request, less the router's slice of this one.
    assert [point["agent_ms"] for point in points] == [2900.0, 4300.0, 6100.0, None]
    assert [point["router_ms"] for point in points] == [1200.0, 800.0, None, None]
    # The last request is followed by nothing the log can see.
    assert points[-1]["agent_ms"] is None


def test_the_longest_gap_says_which_request_the_agent_worked_after(tmp_path):
    time = _time_split(tmp_path)
    longest = time["longest"]
    assert longest["seq"] == 3
    assert longest["agent_ms"] == 6100.0
    assert longest["short_ts"] == TS3.split(" ")[-1][:12]
    assert time["median_ms"] == 4300.0


def test_a_session_with_no_reply_at_all_still_reports_its_span(tmp_path):
    """No ``[POST]`` line, no reply: the whole span is the agent's, by absence."""
    index = ConversationIndex(live_source=str(tmp_path / "router.log"))
    for number, line in enumerate(time_split_log().splitlines(), 1):
        index.ingest_line(line, line_no=number)
    time = index.conversation("t-1")["charts"]["time"]
    assert time["span_ms"] == 15300.0
    assert time["router_ms"] == 0.0
    assert time["agent_ms"] == 15300.0
    assert time["router_pct"] == 0.0
    assert time["answered"] == 0 and time["unmeasured"] == 4
    # Every gap is charged to the agent, because nothing was measured inside it.
    assert [point["agent_ms"] for point in time["points"]] == [4100.0, 5100.0, 6100.0, None]


def test_two_requests_at_the_same_moment_do_not_give_the_agent_negative_time(tmp_path):
    """The router writes a body when it receives a request and answers when it
    dispatches it, so two can be in flight and their bodies can share a second."""
    index = ConversationIndex(live_source=str(tmp_path / "router.log"))
    first = block([], payload(BASE_ITEMS), TS1)
    second = block([], payload(CHAIN), TS1)
    lines = first + second
    for number, line in enumerate(lines, 1):
        index.ingest_line(line, line_no=number)
    steps = index.conversation("t-1")["steps"]
    assert len(steps) == 2
    time = index.conversation("t-1", outcomes={steps[0]["request_id"]: {"duration_ms": 9000}})[
        "charts"
    ]["time"]
    assert time["points"][0]["agent_ms"] == 0.0
    assert time["points"][1]["agent_ms"] is None
