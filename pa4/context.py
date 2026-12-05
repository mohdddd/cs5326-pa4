"""Context engineering (A3). YOURS, except count_tokens.

An agent's context grows with every tool result. Two defences:
- truncate_output: keep any single tool result from flooding the context;
- compact_history: when the whole conversation gets too long, replace the middle with a short note.

The hidden tests check the exact rules in the docstrings.
"""
from __future__ import annotations

import json

COMPACT_PREFIX = "[Earlier conversation compacted:"


def count_tokens(messages: list[dict]) -> int:
    """PROVIDED. Rough token count: 4 per message, plus 1 per 4 characters of content and of tool-call names
    and arguments. Deterministic and tokenizer-free; good enough for budgeting."""
    total = 0
    for m in messages:
        total += 4
        if isinstance(m.get("content"), str):
            total += len(m["content"]) // 4
        for tc in m.get("tool_calls") or []:
            fn = tc.get("function", {})
            total += len(fn.get("name", "")) // 4 + len(fn.get("arguments") or "") // 4
    return total


def truncate_output(text: str, max_chars: int = 4000) -> str:
    """Shorten a tool result for the model.

    If len(text) <= max_chars, return it unchanged. Otherwise keep the first max_chars // 2 and the last
    max_chars // 2 characters, joined by the marker f"\\n[... {k} characters omitted ...]\\n", where k is the
    number of characters dropped. (Head and tail both matter: errors are often at the end.)
    """
    if not isinstance(text, str):
        text = str(text)
    if len(text) <= max_chars:
        return text
    half = max(max_chars, 0) // 2
    head = text[:half]
    tail = text[len(text) - half:] if half > 0 else ""
    k = len(text) - len(head) - len(tail)
    return f"{head}\n[... {k} characters omitted ...]\n{tail}"


def compact_history(messages: list[dict], max_tokens: int, count_fn=count_tokens) -> list[dict]:
    """Shrink a conversation to fit max_tokens (as measured by count_fn). Never mutates the input.

    - If count_fn(messages) <= max_tokens, return a new list with the same messages.
    - Otherwise the result is: head + [note] + tail.
      * head: the leading system message(s) plus the first user message (the task). Always kept.
      * tail: the shortest-to-drop suffix of the remaining messages, i.e. start the tail as EARLY as possible
        such that the whole result fits in max_tokens, under one constraint: the tail must not start with a
        'tool' message (a tool result without the assistant message that asked for it is rejected by the
        API). If no start fits, use the latest allowed start, so the last message is always kept.
      * note: one {"role": "user"} message replacing everything dropped. Its content starts with
        COMPACT_PREFIX, says how many messages were removed (f"{k} messages removed"), and lists the tools
        called in them with counts (f"tools used: view_file x3, run_tests x1"). If a run_tests result was
        dropped, it also includes the first line of the latest one (f"last test result: {line}").
    """
    messages = list(messages)
    if count_fn(messages) <= max_tokens:
        return messages

    h = 0
    while h < len(messages) and messages[h].get("role") == "system":
        h += 1
    if h < len(messages) and messages[h].get("role") == "user":
        h += 1
    head, rest = messages[:h], messages[h:]

    # Allowed tail starts: keep at least the last message and never open on a tool result. Start 0 drops nothing;
    # it never fits (the full conversation did not), but it is the only choice when no later start is allowed.
    starts = [s for s in range(len(rest)) if rest[s].get("role") != "tool"]
    if not starts:
        return messages
    call_names = _tool_call_names(messages)
    chosen = starts[-1]
    for s in starts:  # earliest start that fits keeps the most history
        if count_fn(head + [_compaction_note(rest[:s], call_names)] + rest[s:]) <= max_tokens:
            chosen = s
            break
    return head + [_compaction_note(rest[:chosen], call_names)] + rest[chosen:]


def _tool_call_names(messages: list[dict]) -> dict:
    """tool_call_id -> tool name, from every assistant message."""
    names = {}
    for m in messages:
        for tc in m.get("tool_calls") or []:
            names[tc.get("id")] = (tc.get("function") or {}).get("name", "?")
    return names


def _compaction_note(dropped: list[dict], call_names: dict) -> dict:
    """The one user message that stands in for the dropped messages."""
    counts: dict = {}
    edited: list = []
    for m in dropped:
        for tc in m.get("tool_calls") or []:
            fn = tc.get("function") or {}
            name = fn.get("name", "?")
            counts[name] = counts.get(name, 0) + 1
            if name in ("edit_file", "edit_lines", "write_file"):
                try:
                    path = json.loads(fn.get("arguments") or "{}").get("path")
                except (ValueError, AttributeError):
                    path = None
                if isinstance(path, str) and path not in edited:
                    edited.append(path)
    last_test = None
    for m in dropped:
        if m.get("role") == "tool" and call_names.get(m.get("tool_call_id")) == "run_tests":
            last_test = (str(m.get("content") or "").splitlines() or [""])[0]
    tools = ", ".join(f"{n} x{c}" for n, c in counts.items()) or "none"
    parts = [f"{COMPACT_PREFIX} {len(dropped)} messages removed; tools used: {tools}"]
    if edited:
        parts.append(f"files edited: {', '.join(edited)}")
    if last_test is not None:
        parts.append(f"last test result: {last_test}")
    text = "; ".join(parts) + ".]\nThe files on disk reflect every edit made so far: view them again if you need " \
                              "details. Continue the task."
    return {"role": "user", "content": text}
