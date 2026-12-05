"""Payload item projection: commands, outputs, prompts, session metadata."""
from llm_router_log_viz.payload_items import (
    classify_command,
    compact_item,
    content_text,
    is_prompt,
    parse_output,
    session_meta,
    tool_summary,
)

ENV_MESSAGE = {
    "type": "message",
    "id": "msg_env",
    "role": "user",
    "content": [{"type": "input_text", "text": "<environment_context>\n  <cwd>/srv/repo</cwd>\n</environment_context>"}],
}
PROMPT_MESSAGE = {
    "type": "message",
    "id": "msg_prompt",
    "role": "user",
    "content": [{"type": "input_text", "text": "napraw testy i pokaż diff"}],
}
REASONING = {
    "type": "reasoning",
    "id": "rs_1",
    "summary": [{"type": "summary_text", "text": "Sprawdzam strukturę repo."}],
    "content": [{"type": "reasoning_text", "text": "Zacznę od ls."}],
    "encrypted_content": "AAA",
}
CALL = {
    "type": "function_call",
    "id": "fc_1",
    "name": "exec_command",
    "arguments": '{"cmd": "pytest -q", "workdir": "/srv/repo", "yield_time_ms": 30000}',
    "call_id": "call_1",
}
OUTPUT = {
    "type": "function_call_output",
    "id": "fco_1",
    "call_id": "call_1",
    "output": "Chunk ID: 42\nWall time: 1.2500 seconds\nProcess exited with code 1\nOriginal token count: 186\nOutput:\n1 failed",
}


def test_classify_command_first_match_wins():
    assert classify_command("ls -la && pytest -q") == "test"
    assert classify_command("cat <<'PATCH' | apply_patch") == "patch"
    assert classify_command("git log --oneline | head") == "git"
    assert classify_command("rg -n TODO src") == "explore"
    assert classify_command("sed -n 1,20p README.md") == "read"
    assert classify_command("python3 -c 'print(1)'") == "run"
    assert classify_command("") == "other"


def test_parse_output_reads_the_wrapper_header():
    text, meta = parse_output(OUTPUT["output"])
    assert meta["exit_code"] == 1
    assert meta["wall_s"] == 1.25
    assert meta["tokens"] == 186
    assert meta["chunk"] == "42"
    assert meta["running"] is False
    assert text.startswith("Chunk ID: 42")


def test_parse_output_handles_a_running_and_a_listed_result():
    _, running = parse_output("Chunk ID: 7\nProcess running with session ID 7\n")
    assert running["running"] is True
    assert running["exit_code"] is None
    _, listed = parse_output([{"type": "output_text", "text": "hello"}, {"type": "output_text", "text": "world"}])
    assert listed["chars"] == len("hello\nworld")


def test_is_prompt_rejects_harness_blocks():
    assert is_prompt("napraw testy") is True
    assert is_prompt("<environment_context>\n  <cwd>/x</cwd>") is False
    assert is_prompt("<permissions instructions>\nfs: ro") is False
    assert is_prompt("<skills_instructions>\n## Skills") is False
    assert is_prompt("   ") is False
    # The two harness sentences the router corpus actually records: the compaction
    # instruction, and the handoff summary a resumed session is started with.
    assert is_prompt("You are performing a CONTEXT CHECKPOINT COMPACTION. Create a "
                     "handoff summary for another LLM") is False
    assert is_prompt("Another language model started to solve this problem and produced "
                     "a summary of its thinking process.") is False


def test_compact_item_message_reasoning_call_and_output():
    message = compact_item(PROMPT_MESSAGE)
    assert message["is_prompt"] is True
    assert message["text"] == "napraw testy i pokaż diff"

    reasoning = compact_item(REASONING)
    assert "Sprawdzam strukturę repo." in reasoning["text"]
    assert reasoning["encrypted"] is True

    call = compact_item(CALL)
    assert call["name"] == "exec_command"
    assert call["category"] == "test"
    assert call["cmd"] == "pytest -q"
    assert call["cwd"] == "/srv/repo"
    assert call["args"]["yield_time_ms"] == 30000
    assert call["call_id"] == "call_1"

    output = compact_item(OUTPUT)
    assert output["exit_code"] == 1
    assert output["tokens"] == 186
    assert output["call_id"] == "call_1"


def test_compact_item_caps_long_text_and_survives_junk():
    long_item = {
        "type": "message",
        "id": "msg_long",
        "role": "assistant",
        "content": [{"type": "output_text", "text": "x" * 20000}],
    }
    compacted = compact_item(long_item)
    assert len(compacted["text"]) == 6000
    assert compacted["truncated"] is True
    assert compact_item({"type": "message"}) is not None
    assert compact_item("not a dict") is None


def test_tool_summary_for_the_known_tools():
    assert tool_summary("exec_command", {"cmd": "ls\n  -la"}) == "ls -la"
    assert tool_summary("write_stdin", {"session_id": 3, "chars": ""}) == "poll sesji 3"
    assert tool_summary("write_stdin", {"session_id": 3, "chars": "y"}).startswith("stdin -> sesja 3")
    assert tool_summary("create_goal", {"objective": "uruchomić testy"}) == "uruchomić testy"
    assert tool_summary("request_user_input", {"questions": [{"header": "Zakres"}]}) == "pytania: Zakres"


def test_content_text_joins_blocks():
    assert content_text([{"type": "input_text", "text": "a"}, {"type": "input_text", "text": "b"}]) == "a\nb"
    assert content_text("plain") == "plain"
    assert content_text(None) == ""


def test_session_meta_reads_title_and_cwd_from_compacted_items():
    meta = session_meta([compact_item(ENV_MESSAGE), compact_item(PROMPT_MESSAGE)])
    assert meta["cwd"] == "/srv/repo"
    assert meta["title"] == "napraw testy i pokaż diff"


def test_session_meta_reads_raw_payload_items_too():
    meta = session_meta([ENV_MESSAGE, PROMPT_MESSAGE])
    assert meta["cwd"] == "/srv/repo"
    assert meta["title"] == "napraw testy i pokaż diff"
