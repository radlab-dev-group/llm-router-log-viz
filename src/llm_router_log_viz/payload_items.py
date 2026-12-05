"""Payload items projected into renderable agent actions.

A Codex request body carries the whole conversation in ``payload.input``: the
developer instructions, the user prompt, reasoning blocks, assistant messages,
tool calls and their outputs. Item ids are stable across requests, so a
session's history is the *union* of the item lists it sent (one measured
278-request session repeats the same 1241 items 97 times over).

This module is the only place that knows the shape of those raw items, so the
live tail and the corpus scan project them identically. Texts are capped at
:data:`ITEM_TEXT_CAP`: a 17 KB instructions blob or a 500 KB pytest dump must
not dominate a session.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

# Cap for one item's rendered text. The largest item measured in the recorded
# corpus is the instructions blob at ~17 KB; capping keeps sessions bounded.
ITEM_TEXT_CAP = 6000
# One-line session title (the first real user prompt).
TITLE_CAP = 160
# Command preview inside a timeline row.
CMD_CAP = 400

_ENV_CWD_RE = re.compile(r"<cwd>\s*(?P<cwd>[^\s<]+)\s*</cwd>")
_EXIT_RE = re.compile(r"Process exited with code\s+(?P<code>-?\d+)")
_WALL_RE = re.compile(r"Wall time:\s*(?P<secs>\d+(?:\.\d+)?)\s*seconds")
_TOKENS_RE = re.compile(r"Original token count:\s*(?P<n>\d+)")
_CHUNK_RE = re.compile(r"Chunk ID:\s*(?P<chunk>\S+)")

# Harness blocks that a user-role message can carry without a human having
# written it: the environment header, the permissions blurb, the AGENTS.md/turn
# context, the skill list, the compaction instruction and the handoff summary it
# produces. All of these were measured in the recorded corpus, and each one would
# otherwise become the "polecenie" of the request that first carried it.
_HARNESS_PREFIXES = (
    "<environment_context>",
    "<permissions",
    "<user_instructions>",
    "<skills_instructions>",
    "<turn_context>",
    "<AGENTS.md>",
    "You are performing a CONTEXT CHECKPOINT COMPACTION",
    "Another language model started to solve this problem",
)

# Command categories, first match wins. A compound command is classified by its
# most specific part, which is why patch/edit is tested before the generic
# runners: ``cat <<'PATCH' | apply_patch`` is an edit, not a shell run.
_COMMAND_RULES: Tuple[Tuple[str, "re.Pattern[str]"], ...] = (
    ("patch", re.compile(r"apply_patch|BEGIN PATCH|\bsed\s+-i\b|\btee\s")),
    (
        "test",
        re.compile(
            r"\bpytest\b|\bunittest\b|\bnose2\b|\bjest\b|\bcargo\s+test\b"
            r"|\bmake\s+test\b|\bnpm\s+(?:run\s+)?test\b|\btox\b|-m\s+pytest\b"
        ),
    ),
    ("git", re.compile(r"(?:^|[;&|(]|\|\|)\s*git\s")),
    ("explore", re.compile(r"(?:^|[;&|(])\s*(?:ls|fd|tree|rg|find|du|wc|stat|file|realpath|readlink)\b")),
    ("read", re.compile(r"(?:^|[;&|(])\s*(?:cat|sed|head|tail|nl|awk|jq|bat|column)\b")),
    (
        "run",
        re.compile(
            r"(?:^|[;&|(])\s*(?:python3?|node|deno|bash|sh|zsh|uv|pip3?|curl|wget"
            r"|npm|yarn|pnpm|cargo|go|docker|ssh|make|cmake|gcc|tsc|eslint|ruff)\b"
        ),
    ),
)
COMMAND_CATEGORIES = ("prompt", "patch", "test", "git", "explore", "read", "run", "other")

# Tool call kinds that deserve a purpose-built summary in the timeline head.
_TOOL_LABELS = {
    "exec_command": "command",
    "write_stdin": "stdin",
    "create_goal": "goal",
    "update_goal": "goal",
    "request_user_input": "question",
    "view_image": "image",
    "multi_agent_v1": "sub-agent",
    "get_goal": "goal",
}


def clip(text: str, cap: int = ITEM_TEXT_CAP) -> Tuple[str, bool]:
    """Cap a text and report whether it was truncated."""
    if text is None:
        return "", False
    text = str(text)
    if len(text) <= cap:
        return text, False
    return text[:cap], True


def is_prompt(text: str) -> bool:
    """True for a message a human actually wrote (not a harness block)."""
    stripped = (text or "").strip()
    if not stripped:
        return False
    return not any(stripped.startswith(prefix) for prefix in _HARNESS_PREFIXES)


def content_text(content: Any) -> str:
    """Join the text blocks of a message/reasoning ``content`` list."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: List[str] = []
    for block in content:
        if isinstance(block, str):
            parts.append(block)
        elif isinstance(block, dict):
            text = block.get("text")
            if isinstance(text, str) and text:
                parts.append(text)
    return "\n".join(part for part in parts if part)


def _loads(raw: Any) -> Dict:
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except (ValueError, RecursionError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def parse_output(output: Any) -> Tuple[str, Dict]:
    """Split a ``function_call_output`` into text and its measured metadata.

    The router-side tool wrapper prefixes every result with a small header
    (``Chunk ID`` / ``Wall time`` / ``Process exited with code`` / token count),
    which is what makes per-command success, duration and size visible without
    parsing anything else in the log.
    """
    if isinstance(output, list):
        text = content_text(output)
    elif isinstance(output, str):
        text = output
    elif output is None:
        text = ""
    else:
        text = json.dumps(output, ensure_ascii=False)

    exit_match = _EXIT_RE.search(text)
    wall_match = _WALL_RE.search(text)
    token_match = _TOKENS_RE.search(text)
    chunk_match = _CHUNK_RE.search(text)
    meta = {
        "exit_code": int(exit_match.group("code")) if exit_match else None,
        "wall_s": float(wall_match.group("secs")) if wall_match else None,
        "tokens": int(token_match.group("n")) if token_match else None,
        "chunk": chunk_match.group("chunk") if chunk_match else None,
        "running": bool(re.search(r"Process running with session ID", text)),
        "lines": text.count("\n") + 1 if text else 0,
        "chars": len(text),
    }
    return text, meta


def classify_command(cmd: str) -> str:
    """Category of a shell command, used for the timeline colour and counters."""
    if not cmd:
        return "other"
    for category, pattern in _COMMAND_RULES:
        if pattern.search(cmd):
            return category
    return "other"


def tool_summary(name: str, args: Dict) -> str:
    """One-line description of a tool call for the timeline head."""
    if name == "exec_command":
        cmd = str(args.get("cmd") or "").strip()
        return " ".join(cmd.split())[:CMD_CAP]
    if name == "write_stdin":
        session = args.get("session_id")
        chars = args.get("chars")
        if chars in (None, ""):
            return f"poll sesji {session}"
        return f"stdin -> sesja {session}: {' '.join(str(chars).split())[:80]}"
    if name in ("create_goal", "update_goal"):
        for key in ("objective", "status", "title"):
            value = args.get(key)
            if value:
                return " ".join(str(value).split())[:CMD_CAP]
        return "goal"
    if name == "request_user_input":
        questions = args.get("questions")
        if isinstance(questions, list) and questions:
            headers = [str(q.get("header") or q.get("id") or "?") for q in questions if isinstance(q, dict)]
            return "pytania: " + ", ".join(headers)[:CMD_CAP]
        return "pytanie do użytkownika"
    if name == "view_image":
        return str(args.get("path") or "")[:CMD_CAP]
    parts = [f"{k}={' '.join(str(v).split())[:40]}" for k, v in list(args.items())[:2] if v not in (None, "")]
    return " ".join(parts)[:CMD_CAP]


def compact_call(name: str, arguments: Any) -> Dict:
    """Project a ``function_call`` item into the fields the timeline needs."""
    args = _loads(arguments)
    entry: Dict[str, Any] = {
        "name": name or "?",
        "label": _TOOL_LABELS.get(name, "tool"),
        "cmd": "",
        "cwd": "",
        "category": "other",
        "summary": tool_summary(name, args),
    }
    if name == "exec_command":
        cmd = str(args.get("cmd") or "")
        entry["cmd"] = cmd[:CMD_CAP]
        entry["cwd"] = str(args.get("workdir") or "")
        entry["category"] = classify_command(cmd)
        for key in ("shell", "yield_time_ms", "justification"):
            if args.get(key) not in (None, ""):
                entry[key] = args.get(key)
    else:
        entry["category"] = "tool"
    # Scalars keep their type (the drawer shows them as JSON), strings are capped.
    small = {
        key: (clip(value, 400)[0] if isinstance(value, str) else value)
        for key, value in args.items()
        if isinstance(value, (str, int, float, bool)) and value not in (None, "")
    }
    entry["args"] = dict(list(small.items())[:8])
    return entry


def item_text(item: Dict) -> str:
    """Rendered text of a message or reasoning item (summary first)."""
    kind = item.get("type")
    if kind == "reasoning":
        parts = [content_text(item.get("summary"))]
        body = content_text(item.get("content"))
        if body:
            parts.append(body)
        return "\n".join(part for part in parts if part)
    if kind == "message":
        return content_text(item.get("content"))
    return ""


def compact_item(item: Dict) -> Optional[Dict]:
    """One raw ``payload.input`` item -> the dict the history API serves.

    Returns ``None`` only for an item without an id and without any content,
    which is how a half-written log block shows up.
    """
    if not isinstance(item, dict):
        return None
    kind = item.get("type") or "item"
    out: Dict[str, Any] = {
        "id": str(item.get("id") or ""),
        "type": kind,
        "role": str(item.get("role") or ""),
    }
    if kind == "message":
        text, truncated = clip(item_text(item))
        out["text"] = text
        out["chars"] = len(text)
        out["truncated"] = truncated
        out["is_prompt"] = is_prompt(text) and out["role"] == "user"
        return out
    if kind == "reasoning":
        text, truncated = clip(item_text(item))
        out["text"] = text
        out["chars"] = len(text)
        out["truncated"] = truncated
        out["encrypted"] = bool(item.get("encrypted_content"))
        return out
    if kind == "function_call":
        out.update(compact_call(item.get("name") or "", item.get("arguments")))
        out["call_id"] = str(item.get("call_id") or "")
        out["status"] = str(item.get("status") or "")
        return out
    if kind == "function_call_output":
        raw, meta = parse_output(item.get("output"))
        text, truncated = clip(raw)
        out["call_id"] = str(item.get("call_id") or "")
        out["text"] = text
        out.update(meta)
        out["truncated"] = truncated
        return out
    text, truncated = clip(json.dumps(item, ensure_ascii=False))
    out["text"] = text
    out["truncated"] = truncated
    return out


def session_meta(items: List[Dict]) -> Dict[str, Any]:
    """Title and working directory of a session, taken from its items.

    The title is the first prompt a human wrote; the cwd comes from the
    ``<environment_context>`` header the CLI puts in front of every session.
    Accepts raw payload items as well as the compacted ones the index stores.
    """
    title = ""
    cwd = ""
    for item in items:
        if item.get("type") != "message" or item.get("role") != "user":
            continue
        text = item.get("text")
        if text is None:
            text = item_text(item)
        if not cwd:
            match = _ENV_CWD_RE.search(text or "")
            if match:
                cwd = match.group("cwd")
        prompt = item["is_prompt"] if "is_prompt" in item else is_prompt(text)
        if not title and prompt:
            title = " ".join((text or "").split())[:TITLE_CAP]
        if title and cwd:
            break
    return {"title": title, "cwd": cwd}
