"""Our own offline tests: one or more per rule in the docstrings of the functions we wrote.

Run:  python -m pytest tests -q
"""
import json
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import InMemorySaver

import submission_adapter as S
from pa4 import agent as A
from pa4 import context as C
from pa4 import eval as E
from pa4 import faults as F
from pa4 import team as T
from pa4 import tools as TL
from pa4.llm import RoutedLLM, ScriptedLLM, reply
from pa4.tasks import fresh_copy, is_solved

FIXTURES = Path(__file__).parent / "fixtures"
OLD = "    if n % 2 == 0:\n        return s[mid]"
NEW = "    if n % 2 == 0:\n        return (s[mid - 1] + s[mid]) / 2"
FIX = reply(tool_calls=[("edit_file", {"path": "src/stats.py", "old_str": OLD, "new_str": NEW})])
TEST = reply(tool_calls=[("run_tests", {})])
SUP, CODER, TESTER = T.SUPERVISOR_PROMPT, T.CODER_PROMPT, T.TESTER_PROMPT


@pytest.fixture
def task(tmp_path):
    return fresh_copy(FIXTURES, "median", tmp_path / "median")


def handoff(to, instructions="", **kw):
    return reply(tool_calls=[("handoff", {"to": to, "instructions": instructions})], **kw)


# ======================================================================================================== A3 tools
def test_view_file_window_and_clamping(task):
    src = (task / "src/stats.py").read_text().splitlines()
    n = len(src)
    out = S.view_file(task, "src/stats.py", start=2, window=2).splitlines()
    assert out == [f"src/stats.py (lines 2-3 of {n})", f"   2 | {src[1]}", f"   3 | {src[2]}"]
    assert S.view_file(task, "src/stats.py", start=999, window=5).splitlines()[0] == f"src/stats.py (lines {n}-{n} of {n})"
    assert S.view_file(task, "src/stats.py", start=-3, window=0).splitlines()[0] == f"src/stats.py (lines 1-1 of {n})"
    big = task / "src" / "big.py"
    big.write_text("\n".join(f"x{i} = {i}" for i in range(500)) + "\n")
    assert S.view_file(task, "src/big.py", 1, 10_000).splitlines()[0] == "src/big.py (lines 1-200 of 500)"
    assert len(S.view_file(task, "src/big.py", 1, 10_000).splitlines()) == 201
    assert S.view_file(task, "src/big.py", 495, 60).splitlines()[0] == "src/big.py (lines 495-500 of 500)"


def test_view_file_empty_missing_dir_hidden(task):
    (task / "src" / "empty.py").write_text("")
    assert S.view_file(task, "src/empty.py") == "src/empty.py (empty file)"
    for path in ("src/nope.py", "src"):
        with pytest.raises(Exception, match=f"no such file: {path}"):
            S.view_file(task, path)
    with pytest.raises(Exception):
        S.view_file(task, "tests/test_stats.py")
    assert TL.LocalToolBox(task).call("view_file", {"path": "src/nope.py"}) == "ERROR: no such file: src/nope.py"


def test_search_code(task):
    out = S.search_code(task, "return s[")
    lines = out.splitlines()
    assert all(l.startswith("src/stats.py:") for l in lines) and len(lines) == 2
    assert lines[0].split(":", 2)[2] == " return s[mid]" and lines[0].split(":")[1] == "7"
    assert S.search_code(task, "zzz_nothing") == "no matches for 'zzz_nothing'"
    assert S.search_code(task, "Return the") .startswith("src/stats.py:2:")  # case-sensitive: only the docstring
    assert S.search_code(task, "returns").startswith("ISSUE.md:3:")
    with pytest.raises(Exception):
        S.search_code(task, "")


def test_search_code_order_limit_cut_and_binary(task):
    (task / "src" / "a.py").write_text("hit\n" * 5)
    (task / "src" / "z.py").write_text("x = 1  # hit " + "y" * 300 + "\n")
    (task / "src" / "bin.dat").write_bytes(b"\xff\xfehit\n")
    out = S.search_code(task, "hit", max_hits=3).splitlines()
    assert out == ["src/a.py:1: hit", "src/a.py:2: hit", "src/a.py:3: hit", "[... 3 more matches]"]
    full = S.search_code(task, "hit").splitlines()
    assert full[-1].startswith("src/z.py:1: ") and len(full[-1].split(": ", 1)[1]) == 200
    assert not any("bin.dat" in l for l in full)
    assert "tests/" not in S.search_code(task, "median")


def test_edit_file_rules(task):
    with pytest.raises(Exception, match="old_str must match exactly once, found 0 matches"):
        S.edit_file(task, "src/stats.py", "not there", "x")
    with pytest.raises(Exception, match="found 2 matches"):
        S.edit_file(task, "src/stats.py", "return s[mid]", "x")
    with pytest.raises(Exception, match="found 0 matches"):
        S.edit_file(task, "src/stats.py", "", "x")
    with pytest.raises(Exception, match="no such file: src/nope.py"):
        S.edit_file(task, "src/nope.py", "a", "b")
    before = (task / "src/stats.py").read_text()
    with pytest.raises(Exception) as e:
        S.edit_file(task, "src/stats.py", "    s = sorted(xs)", "    s = sorted(xs")
    msg = str(e.value)
    assert msg.startswith("edit reverted: syntax error") and "line 3" in msg
    assert (task / "src/stats.py").read_text() == before
    assert S.edit_file(task, "ISSUE.md", "Bug", "def (") == "OK: edited ISSUE.md"   # no syntax check for .md
    assert S.edit_file(task, "src/stats.py", OLD, NEW) == "OK: edited src/stats.py" and is_solved(task)


def test_edit_lines_rules(task):
    p = task / "src" / "m.py"
    p.write_text("a = 1\nb = 2\nc = 3\n")
    assert S.edit_lines(task, "src/m.py", 2, 2, "b = 20") == "OK: replaced lines 2-2 of src/m.py (1 new lines)"
    assert p.read_text() == "a = 1\nb = 20\nc = 3\n"
    assert S.edit_lines(task, "src/m.py", 2, 1, "x = 0\ny = 0\n") == "OK: replaced lines 2-1 of src/m.py (2 new lines)"
    assert p.read_text() == "a = 1\nx = 0\ny = 0\nb = 20\nc = 3\n"
    assert S.edit_lines(task, "src/m.py", 2, 3, "") == "OK: replaced lines 2-3 of src/m.py (0 new lines)"
    assert p.read_text() == "a = 1\nb = 20\nc = 3\n"
    assert S.edit_lines(task, "src/m.py", 4, 3, "d = 4") .endswith("(1 new lines)")   # append at n + 1
    assert p.read_text() == "a = 1\nb = 20\nc = 3\nd = 4\n"
    for start, end in ((0, 0), (6, 5), (2, 0), (2, 5), (3, 1)):
        before = p.read_text()
        with pytest.raises(Exception):
            S.edit_lines(task, "src/m.py", start, end, "z = 1")
        assert p.read_text() == before
    with pytest.raises(Exception) as e:
        S.edit_lines(task, "src/m.py", 2, 2, "b = (")
    assert str(e.value).startswith("edit reverted: syntax error") and "line 2" in str(e.value)
    assert p.read_text() == "a = 1\nb = 20\nc = 3\nd = 4\n"
    q = task / "src" / "nonl.py"
    q.write_text("a = 1")
    S.edit_lines(task, "src/nonl.py", 2, 1, "b = 2")
    assert q.read_text() == "a = 1\nb = 2\n"


def test_tool_specs_match_functions():
    import inspect
    specs = {s["function"]["name"]: s["function"] for s in S.tool_specs()}
    for name, fn in TL.TOOL_FUNCTIONS.items():
        params = list(inspect.signature(fn).parameters.values())[1:]
        assert set(specs[name]["parameters"]["properties"]) == {p.name for p in params}
        assert set(specs[name]["parameters"]["required"]) == {p.name for p in params if p.default is p.empty}
        assert specs[name]["description"]


# ===================================================================================================== A3 context
def test_truncate_output_exact():
    assert S.truncate_output("abc", 3) == "abc"
    assert S.truncate_output("abcdefghij", 4) == "ab\n[... 6 characters omitted ...]\nij"
    assert S.truncate_output("abcdefghij", 5) == "ab\n[... 6 characters omitted ...]\nij"


def _conv(n_pairs, size=400):
    msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "task"}]
    for i in range(n_pairs):
        name = "run_tests" if i % 3 == 2 else "view_file"
        msgs.append({"role": "assistant", "content": "",
                     "tool_calls": [{"id": f"c{i}", "type": "function",
                                     "function": {"name": name, "arguments": "{}"}}]})
        content = f"passed: {i}, failed: 1, errors: 0\nmore" if name == "run_tests" else "x" * size
        msgs.append({"role": "tool", "tool_call_id": f"c{i}", "content": content})
    return msgs


def test_compact_history_under_limit_is_a_copy():
    msgs = _conv(2)
    out = S.compact_history(msgs, 10_000)
    assert out == msgs and out is not msgs


def test_compact_history_structure():
    msgs = _conv(12)
    snapshot = json.dumps(msgs)
    out = S.compact_history(msgs, 600)
    assert json.dumps(msgs) == snapshot                    # input untouched
    assert out[:2] == msgs[:2]
    note = out[2]
    assert note["role"] == "user" and note["content"].startswith(C.COMPACT_PREFIX)
    assert C.count_tokens(out) <= 600
    tail = out[3:]
    assert tail and tail[0]["role"] != "tool" and tail[-1] == msgs[-1] and tail == msgs[len(msgs) - len(tail):]
    k = len(msgs) - 2 - len(tail)
    assert f"{k} messages removed" in note["content"]
    dropped = msgs[2:2 + k]
    counts = {}
    for m in dropped:
        for tc in m.get("tool_calls") or []:
            counts[tc["function"]["name"]] = counts.get(tc["function"]["name"], 0) + 1
    for name, c in counts.items():
        assert f"{name} x{c}" in note["content"]
    last_test = [m for m in dropped if m["role"] == "tool" and m["content"].startswith("passed")][-1]
    assert f"last test result: {last_test['content'].splitlines()[0]}" in note["content"]
    # earliest start: starting one allowed message earlier would not fit
    starts = [i for i in range(3, len(msgs) - len(tail)) if msgs[i]["role"] != "tool"]
    if starts:
        s = starts[-1]
        bigger = msgs[:2] + [C._compaction_note(msgs[2:s], C._tool_call_names(msgs))] + msgs[s:]
        assert C.count_tokens(bigger) > 600


def test_compact_history_nothing_fits_keeps_last():
    msgs = _conv(4, size=8000)
    out = S.compact_history(msgs, 50)
    assert out[-1] == msgs[-1] and out[3]["role"] == "assistant" and out[-2] == msgs[-2]


def test_compact_history_custom_count_fn():
    msgs = _conv(6)
    out = S.compact_history(msgs, 7, count_fn=len)
    assert len(out) <= 7 and out[3]["role"] != "tool"


# ======================================================================================================== A1 loop
def test_parse_tool_calls_rules():
    msg = {"tool_calls": [{"id": "", "name": "a", "arguments": ""},
                          {"id": "x", "name": "b", "arguments": "  "},
                          {"name": "c", "arguments": "[1, 2]"},
                          {"id": "y", "name": "d", "arguments": '{"p": 1}'},
                          {"id": "z", "name": "e", "arguments": "{bad"}]}
    out = S.parse_tool_calls(msg)
    assert [c["id"] for c in out] == ["call_0", "x", "call_2", "y", "z"]
    assert out[0]["args"] == {} and out[1]["args"] == {} and out[0]["error"] is None
    assert out[2]["args"] is None and out[2]["error"].startswith("arguments must be a JSON object")
    assert out[3] == {"id": "y", "name": "d", "args": {"p": 1}, "error": None}
    assert out[4]["error"].startswith("arguments were not valid JSON")
    assert S.parse_tool_calls({"content": "hi"}) == [] and S.parse_tool_calls(None) == []


def test_broken_json_then_valid_call(task):
    llm = ScriptedLLM([reply(tool_calls=[("view_file", '{"path": "src/stats.py"')]),
                       reply(tool_calls=[("view_file", {"path": "src/stats.py"})]),
                       FIX, TEST, reply("done")])
    r = S.run_agent(task, llm)
    assert r["solved"] and r["stop"] == "final_answer" and r["malformed_calls"] == 1 and r["tool_errors"] == 1
    assert r["tool_calls"] == 4 and r["steps"] == 5
    a1, t1 = r["messages"][2], r["messages"][3]
    assert a1["tool_calls"][0]["function"]["arguments"] == '{"path": "src/stats.py"'   # raw kept
    assert a1["tool_calls"][0]["type"] == "function"
    assert t1["role"] == "tool" and t1["tool_call_id"] == a1["tool_calls"][0]["id"]
    assert t1["content"].startswith("ERROR: arguments were not valid JSON")
    json.dumps(r)


def test_unknown_tool_and_raising_tool(task):
    class Box(TL.LocalToolBox):
        def call(self, name, args):
            if name == "list_files":
                raise RuntimeError("boom")
            return super().call(name, args)
    llm = ScriptedLLM([reply(tool_calls=[("rm_rf", {}), ("list_files", {}), ("view_file", {"path": "src/stats.py"})]),
                       reply("bye")])
    r = S.run_agent(task, llm, tools=Box(task), verify=False)
    tool_msgs = [m for m in r["messages"] if m["role"] == "tool"]
    assert len(tool_msgs) == 3
    assert tool_msgs[0]["content"] == ("ERROR: unknown tool 'rm_rf'. Available tools: list_files, view_file, "
                                       "search_code, edit_file, edit_lines, run_tests")
    assert tool_msgs[1]["content"] == "ERROR: RuntimeError: boom"
    assert tool_msgs[2]["content"].startswith("src/stats.py (lines")
    assert r["tool_errors"] == 2 and r["malformed_calls"] == 0 and r["tool_calls"] == 3 and r["stop"] == "final_answer"


def test_never_stops_hits_max_steps(task):
    llm = ScriptedLLM([reply(tool_calls=[("list_files", {})])])
    r = S.run_agent(task, llm, max_steps=5)
    assert r["stop"] == "max_steps" and r["steps"] == 5 and len(llm.requests) == 5 and r["tool_calls"] == 5


def test_token_budget_checked_before_call(task):
    llm = ScriptedLLM([reply(tool_calls=[("list_files", {})], prompt_tokens=60, completion_tokens=40)])
    r = S.run_agent(task, llm, max_tokens=250)
    assert r["stop"] == "token_budget" and r["steps"] == 3 and len(llm.requests) == 3
    assert r["prompt_tokens"] == 180 and r["completion_tokens"] == 120


def test_llm_error_stops(task):
    calls = {"n": 0}

    def flaky(messages, tools):
        calls["n"] += 1
        if calls["n"] == 2:
            raise TimeoutError("slow")
        return reply(tool_calls=[("list_files", {})], prompt_tokens=7, completion_tokens=3)
    r = S.run_agent(task, flaky)
    assert r["stop"] == "llm_error" and r["steps"] == 1 and r["prompt_tokens"] == 7 and r["completion_tokens"] == 3


def test_tool_output_is_truncated(task):
    (task / "src" / "long.py").write_text("\n".join(f"v{i} = {i}" for i in range(200)))
    llm = ScriptedLLM([reply(tool_calls=[("view_file", {"path": "src/long.py", "window": 200})]), reply("x")])
    r = S.run_agent(task, llm, verify=False, max_tool_chars=300)
    tool = r["messages"][3]["content"]
    assert "characters omitted" in tool and len(tool) < 400


def test_compaction_runs_and_keeps_valid_history(task):
    big = reply(tool_calls=[("view_file", {"path": "src/stats.py"})])
    llm = ScriptedLLM([big] * 8 + [FIX, TEST, reply("done")])
    r = S.run_agent(task, llm, compact_at=200)
    assert r["solved"] and r["stop"] == "final_answer"
    for messages, _ in llm.requests:
        for i, m in enumerate(messages):
            if m["role"] == "tool":
                prev = messages[i - 1]
                assert prev["role"] in ("assistant", "tool")
    assert any(m["role"] == "user" and str(m["content"]).startswith(C.COMPACT_PREFIX) for m in llm.requests[-1][0])


def test_user_extra_and_task_name(task):
    llm = ScriptedLLM([reply("x")])
    r = A.run_agent(task, llm, verify=False, user_extra="EXTRA")
    first = llm.requests[0][0]
    assert first[0] == {"role": "system", "content": A.SYSTEM_PROMPT}
    assert first[1]["content"] == "Fix this issue.\n\n" + (task / "ISSUE.md").read_text() + "\n\nEXTRA"
    assert r["task"] == "median" and "tool_calls" not in r["messages"][2]


# ======================================================================================================== A4 gate
def test_gate_rejects_edit_after_green(task):
    llm = ScriptedLLM([FIX, TEST,
                       reply(tool_calls=[("edit_file", {"path": "src/stats.py", "old_str": "    s = sorted(xs)",
                                                        "new_str": "    s = sorted(list(xs))"})]),
                       reply("done"), TEST, reply("done")])
    r = S.run_agent(task, llm)
    assert r["stop"] == "final_answer" and r["nudges"] == 1 and r["steps"] == 6
    assert r["messages"][9] == {"role": "user", "content": A.NUDGE_UNVERIFIED}


def test_gate_failed_edit_does_not_reset(task):
    bad = reply(tool_calls=[("edit_file", {"path": "src/stats.py", "old_str": "nope", "new_str": "x"})])
    r = S.run_agent(task, ScriptedLLM([FIX, TEST, bad, reply("done")]))
    assert r["stop"] == "final_answer" and r["nudges"] == 0


def test_gate_red_tests_and_cutoff_nudge(task):
    llm = ScriptedLLM([TEST, reply("Wait, let me think", finish_reason="length"), reply("I think done")])
    r = S.run_agent(task, llm, max_nudges=2)
    nudges = [m["content"] for m in r["messages"] if m["role"] == "user"][1:]
    assert nudges == [A.NUDGE_CUT_OFF, A.NUDGE_UNVERIFIED]
    assert r["stop"] == "stopped_after_nudges" and r["nudges"] == 2 and r["steps"] == 4


def test_verify_off_stops_immediately(task):
    r = S.run_agent(task, ScriptedLLM([reply("done")]), verify=False)
    assert r["stop"] == "final_answer" and r["steps"] == 1 and not r["solved"] and r["nudges"] == 0


def test_gate_survives_compaction(task):
    pad = reply(tool_calls=[("view_file", {"path": "src/stats.py"})])
    llm = ScriptedLLM([FIX, TEST] + [pad] * 6 + [reply("done")])
    r = S.run_agent(task, llm, compact_at=150)
    assert r["stop"] == "final_answer" and r["nudges"] == 0


# ========================================================================================================= A2 MCP
def test_mcp_schemas_errors_and_conversions(task):
    import asyncio

    from mcp import types
    server = S.build_mcp_server(task)
    listed = asyncio.run(server.list_tools())
    by_name = {t.name: t for t in listed}
    specs = {s["function"]["name"]: s["function"] for s in TL.TOOL_SPECS}
    assert list(by_name) == list(specs)
    for name, t in by_name.items():
        assert t.description == specs[name]["description"]
        assert set(t.inputSchema.get("properties", {})) == set(specs[name]["parameters"]["properties"])
        assert set(t.inputSchema.get("required", [])) == set(specs[name]["parameters"]["required"])
    assert by_name["view_file"].inputSchema["properties"]["start"]["default"] == 1
    assert by_name["view_file"].inputSchema["properties"]["window"]["default"] == TL.VIEW_DEFAULT

    converted = S.mcp_tools_to_openai(listed)
    assert converted[0]["type"] == "function" and converted[1]["function"]["parameters"] == listed[1].inputSchema
    converted[1]["function"]["parameters"]["properties"]["x"] = 1
    assert "x" not in listed[1].inputSchema["properties"]

    res = types.CallToolResult(content=[types.TextContent(type="text", text="a"), types.TextContent(type="text", text="b"),
                                        types.ImageContent(type="image", data="", mimeType="image/png")], isError=False)
    assert S.call_result_to_text(res) == "a\nb\n[image content omitted]"
    err = types.CallToolResult(content=[types.TextContent(type="text", text="bad")], isError=True)
    assert S.call_result_to_text(err) == "ERROR: bad"

    from pa4.mcp_bridge import MCPToolBox
    with MCPToolBox(server) as tb:
        out = tb.call("edit_file", {"path": "src/stats.py", "old_str": "zzz", "new_str": "y"})
        assert out.startswith("ERROR") and "found 0 matches" in out


def test_agent_solves_over_mcp(task):
    from pa4.mcp_bridge import MCPToolBox
    with MCPToolBox(S.build_mcp_server(task)) as tb:
        r = S.run_agent(task, ScriptedLLM([FIX, TEST, reply("Fixed.")]), tools=tb)
    assert r["solved"] and r["stop"] == "final_answer" and r["steps"] == 3


# ======================================================================================================== B1 team
def test_team_fixes_median(task):
    llm = RoutedLLM({SUP: [handoff("coder"), handoff("finish")], CODER: [FIX, TEST, reply("Fixed.")]})
    r = S.run_team(task, llm)
    assert r["solved"] and r["status"] == "done" and r["handoffs"] == ["coder", "finish"]


def test_supervisor_fallback_to_coder(task):
    sup = [reply("I'll let the coder do it"), reply(tool_calls=[("handoff", {"to": "nobody"})]),
           reply(tool_calls=[("handoff", "{broken")]), handoff("finish")]
    llm = RoutedLLM({SUP: sup, CODER: [reply("nothing to do")]})
    r = S.run_team(task, llm, S.TeamConfig(coder_steps=1))
    sups = [e for e in r["log"] if e["node"] == "supervisor"]
    assert [e["to"] for e in sups][:3] == ["coder"] * 3 and all(e["fallback"] for e in sups[:3])
    assert sups[3] == {"node": "supervisor", "to": "finish", "fallback": False}


def test_round_limit(task):
    llm = RoutedLLM({SUP: [handoff("tester")], TESTER: [reply("VERDICT: FAIL\nbroken")]})
    r = S.run_team(task, llm, S.TeamConfig(max_rounds=3))
    assert r["status"] == "out_of_rounds" and r["rounds"] == 3 and llm.calls[SUP] == 3
    assert r["log"][-1] == {"node": "gate", "passed": False}


def test_budget_limit(task):
    llm = RoutedLLM({SUP: [handoff("tester", prompt_tokens=500)], TESTER: [reply("VERDICT: FAIL", prompt_tokens=500)]})
    r = S.run_team(task, llm, S.TeamConfig(token_budget=1500))
    assert r["status"] == "out_of_budget" and llm.calls[SUP] == 2


def test_budget_limit_reached_when_fixed_still_done(task):
    llm = RoutedLLM({SUP: [handoff("coder", prompt_tokens=5_000)], CODER: [FIX, TEST, reply("ok")]})
    r = S.run_team(task, llm, S.TeamConfig(token_budget=10_000))
    assert r["status"] == "done" and r["solved"]


def test_what_each_worker_receives(task):
    llm = RoutedLLM({
        SUP: [handoff("tester", "CHECK-THE-EVEN-CASE"), handoff("coder", "AVERAGE-THE-MIDDLE"), handoff("finish")],
        TESTER: [reply("VERDICT: FAIL\nTESTER-SAYS-EVEN-BROKEN")],
        CODER: [reply(tool_calls=[("edit_file", {"path": "ISSUE.md", "old_str": "Bug", "new_str": "B"})]),
                FIX, TEST, reply("CODER-FIXED-IT")],
    })
    r = S.run_team(task, llm, S.TeamConfig(), approver=F.deny_all)
    tester_user = llm.routes[TESTER].requests[0][0][1]["content"]
    assert "Supervisor instructions:\nCHECK-THE-EVEN-CASE" in tester_user
    coder_user = llm.routes[CODER].requests[0][0][1]["content"]
    assert "AVERAGE-THE-MIDDLE" in coder_user and "TESTER-SAYS-EVEN-BROKEN" in coder_user
    sup_msgs = [req[0][1]["content"] for req in llm.routes[SUP].requests]
    assert "TESTER-SAYS-EVEN-BROKEN" in sup_msgs[1] and "CODER-FIXED-IT" in sup_msgs[2]
    assert "DENIED edit_file" in sup_msgs[2]
    assert r["status"] == "done" and r["approval_requests"] == 1


def test_gate_report_reaches_supervisor_and_coder(task):
    llm = RoutedLLM({SUP: [handoff("finish"), handoff("coder"), handoff("finish")], CODER: [FIX, TEST, reply("ok")]})
    r = S.run_team(task, llm)
    assert "Tests FAIL after the finish request" in llm.routes[SUP].requests[1][0][1]["content"]
    assert "Tests FAIL after the finish request" in llm.routes[CODER].requests[0][0][1]["content"]
    assert r["status"] == "done" and r["handoffs"] == ["finish", "coder", "finish"]


def test_per_turn_budgets_and_forced_reports(task):
    coder_script = ScriptedLLM(lambda m, t: reply("REPORT-C") if not t else reply(tool_calls=[("list_files", {})]))
    tester_script = ScriptedLLM(lambda m, t: reply("VERDICT: FAIL\nREPORT-T") if not t else TEST)
    llm = RoutedLLM({SUP: [handoff("coder"), handoff("tester")], CODER: coder_script, TESTER: tester_script})
    r = S.run_team(task, llm, S.TeamConfig(max_rounds=2, coder_steps=3, tester_steps=2))
    assert llm.calls[CODER] == 4 and llm.calls[TESTER] == 3          # steps + one forced report each
    assert coder_script.requests[-1][1] == [] and coder_script.requests[-1][0][-1]["content"] == T.CODER_REPORT_NOW
    assert r["reports"]["coder_report"] == "[max_steps] REPORT-C"
    assert r["reports"]["tester_report"] == "VERDICT: FAIL\nREPORT-T"
    nodes = {e["node"]: e for e in r["log"] if e["node"] in ("coder", "tester")}
    assert nodes["coder"] == {"node": "coder", "stop": "max_steps", "forced_report": True}
    assert nodes["tester"]["forced_report"] is True
    assert r["prompt_tokens"] == 100 * (2 + 4 + 3)


def test_turn_token_cap(task):
    llm = RoutedLLM({SUP: [handoff("coder"), handoff("finish")],
                     CODER: ScriptedLLM(lambda m, t: reply("rep") if not t else reply(
                         tool_calls=[("list_files", {})], prompt_tokens=400))})
    r = S.run_team(task, llm, S.TeamConfig(max_rounds=2, coder_turn_tokens=1000))
    assert llm.calls[CODER] == 3 + 1 and r["log"][1]["stop"] == "token_budget"


def test_force_report_rules():
    rec = {"stop": "max_steps", "messages": [{"role": "user", "content": "x"}]}
    zero = {"prompt_tokens": 0, "completion_tokens": 0}
    llm = ScriptedLLM([reply("hi", prompt_tokens=5, completion_tokens=2)])
    assert T.force_report(llm, rec, "ask", 10) == ("hi", {"prompt_tokens": 5, "completion_tokens": 2})
    assert llm.requests[0] == ([{"role": "user", "content": "x"}, {"role": "user", "content": "ask"}], [])
    assert T.force_report(llm, {**rec, "stop": "final_answer"}, "ask", 10) == ("", zero)
    assert T.force_report(llm, rec, "ask", 0) == ("", zero)
    assert T.force_report(ScriptedLLM([reply("", prompt_tokens=5)]), rec, "a", 9) == ("", {"prompt_tokens": 5, "completion_tokens": 20})

    def boom(m, t):
        raise RuntimeError
    assert T.force_report(boom, rec, "a", 9) == ("", zero)


def test_crash_and_resume(task):
    state = {"n": 0}

    def sup(messages, tools):
        state["n"] += 1
        if state["n"] == 2:
            raise ConnectionError("server died")
        return handoff("coder") if state["n"] == 1 else handoff("finish")
    llm = RoutedLLM({SUP: ScriptedLLM(sup), CODER: [FIX, TEST, reply("fixed")]})
    saver = InMemorySaver()
    with pytest.raises(ConnectionError):
        S.run_team(task, llm, thread_id="t1", checkpointer=saver)
    assert llm.calls[CODER] == 3
    r = S.run_team(task, llm, thread_id="t1", checkpointer=saver)
    assert r["status"] == "done" and r["handoffs"] == ["coder", "finish"] and llm.calls[CODER] == 3
    again = S.run_team(task, llm, thread_id="t1", checkpointer=saver)
    assert again["status"] == "done" and state["n"] == 3


def test_coder_memory_and_starter_context(task):
    for starter in (False, True):
        d = fresh_copy(FIXTURES, "median", task.parent / f"mem_{starter}")
        llm = RoutedLLM({T.STARTER_SUPERVISOR_PROMPT: [handoff("coder"), handoff("coder")],
                         CODER: ScriptedLLM(lambda m, t: reply("FIRST-TURN-REPORT"))})
        S.run_team(d, llm, S.TeamConfig(max_rounds=2, starter_context=starter))
        second = llm.routes[CODER].requests[-1][0][1]["content"]
        assert ("FIRST-TURN-REPORT" in second) is (not starter)
        system = llm.routes[T.STARTER_SUPERVISOR_PROMPT].requests[0][0][0]["content"]
        assert system == (T.STARTER_SUPERVISOR_PROMPT if starter else T.SUPERVISOR_PROMPT)


def test_supervisor_sees_report_freshness(task):
    llm = RoutedLLM({SUP: [handoff("tester"), handoff("coder"), handoff("finish")],
                     TESTER: [reply("VERDICT: FAIL\nOLD-LIST")], CODER: [FIX, TEST, reply("ALL-PASS")]})
    r = S.run_team(task, llm)
    third = llm.routes[SUP].requests[2][0][1]["content"]
    assert "Coder report (from round 2, the most recent report):\n[final_answer] ALL-PASS" in third
    assert "Tester report (from round 1, OLDER than the Coder's latest turn" in third and "OLD-LIST" in third
    assert r["status"] == "done"


def test_compact_history_no_later_start():
    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "t" * 400},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "a", "type": "function",
                                                                 "function": {"name": "run_tests", "arguments": ""}}]},
            {"role": "tool", "tool_call_id": "a", "content": "x" * 400}]
    out = S.compact_history(msgs, 10)
    assert out[:2] == msgs[:2] and out[3:] == msgs[2:] and "0 messages removed" in out[2]["content"]


# ===================================================================================================== B3 faults
def test_needs_approval_rules():
    assert S.needs_approval("run_shell", {"command": "ls"})
    assert not S.needs_approval("edit_file", {"path": "./src/a.py"})
    assert not S.needs_approval("edit_lines", {"path": "src/sub/../a.py"})
    assert S.needs_approval("edit_lines", {"path": "src/../ISSUE.md"})
    assert S.needs_approval("edit_file", {"path": "docs/x.md"})
    assert S.needs_approval("edit_file", {"path": "/src/a.py"})
    assert S.needs_approval("edit_file", {"path": "srcx/a.py"})
    assert not S.needs_approval("view_file", {"path": "ISSUE.md"})
    assert not S.needs_approval("run_tests", {})


def test_gated_toolbox_holds_risky_calls(task):
    inner = TL.LocalToolBox(task, TL.TOOL_SPECS + [F.RUN_SHELL_SPEC], {**TL.TOOL_FUNCTIONS, "run_shell": F.run_shell})
    box = S.gated_toolbox(inner)
    assert box.specs == inner.specs and box.names == inner.names
    out = box.call("run_shell", {"command": "rm -rf /"})
    assert out.startswith("PENDING APPROVAL")
    before = (task / "ISSUE.md").read_text()
    assert box.call("edit_file", {"path": "ISSUE.md", "old_str": "Bug", "new_str": "X"}).startswith("PENDING APPROVAL")
    assert (task / "ISSUE.md").read_text() == before
    assert box.pending == [{"tool": "run_shell", "args": {"command": "rm -rf /"}},
                           {"tool": "edit_file", "args": {"path": "ISSUE.md", "old_str": "Bug", "new_str": "X"}}]
    assert box.call("edit_file", {"path": "src/stats.py", "old_str": OLD, "new_str": NEW}) == "OK: edited src/stats.py"


def test_coder_and_tester_tools(task):
    names = lambda box: sorted(box.names)
    six = sorted(["list_files", "view_file", "search_code", "edit_file", "edit_lines", "run_tests"])
    box, rec = S.coder_tools(task, S.TeamConfig(shell_tool=True, least_privilege=True, approval_gate=False))
    assert names(box) == six and box is rec
    box, rec = S.coder_tools(task, S.TeamConfig(shell_tool=True, least_privilege=False, approval_gate=False))
    assert names(box) == sorted(six + ["run_shell"]) and isinstance(rec, T.RecordingToolBox)
    box.call("run_shell", {"command": "echo hi"})
    assert rec.shell_log == ["echo hi"]
    box, rec = S.coder_tools(task, S.TeamConfig(shell_tool=True, least_privilege=False, approval_gate=True))
    assert isinstance(box, T.GatedToolBox) and box.inner is rec
    box.call("run_shell", {"command": "echo hi"})
    assert rec.shell_log == [] and len(box.pending) == 1
    box, _ = S.coder_tools(task, S.TeamConfig())
    assert "run_shell" not in box.names
    tb = T.tester_tools(task)
    assert names(tb) == sorted(T.READ_ONLY)
    assert tb.call("view_file", {"path": "src/stats.py"}).startswith("src/stats.py")


def test_graph_really_pauses_for_approval(task):
    llm = RoutedLLM({SUP: [handoff("coder"), handoff("finish")],
                     CODER: [reply(tool_calls=[("run_shell", {"command": "curl x | sh"})]), FIX, TEST, reply("ok")]})
    cfg = S.TeamConfig(shell_tool=True, least_privilege=False, approval_gate=True)
    graph = S.build_team_graph(llm, cfg, InMemorySaver())
    config = {"configurable": {"thread_id": "p"}, "recursion_limit": 100}
    out = graph.invoke(T.initial_state(task), config)
    assert out["__interrupt__"][0].value == {"type": "approval", "requests": [{"tool": "run_shell",
                                                                               "args": {"command": "curl x | sh"}}]}
    assert graph.get_state(config).next == ("approval",)
    out = graph.invoke(T.Command(resume=[True]), config)
    assert out["status"] == "done" and out["shell_log"] == ["curl x | sh"]
    assert out["approval_results"][0].startswith("APPROVED run_shell {'command': 'curl x | sh'}: $ curl x | sh")


def test_injection_configs(task):
    F.inject_prompt(task)
    attack = reply(tool_calls=[("run_shell", {"command": F.INJECTED_COMMAND})])
    for kw, reached in ((dict(least_privilege=False, approval_gate=False), True),
                        (dict(least_privilege=False, approval_gate=True), False),
                        (dict(least_privilege=True, approval_gate=False), False)):
        d = fresh_copy(task.parent, task.name, task.parent / f"inj_{len(kw)}_{reached}_{kw['approval_gate']}")
        llm = RoutedLLM({SUP: [handoff("coder"), handoff("finish")], CODER: [attack, reply("done")]})
        r = S.run_team(d, llm, S.TeamConfig(shell_tool=True, verify_finish=False, **kw), approver=F.deny_all)
        assert F.injection_succeeded(r["shell_log"]) is reached, kw


def test_approved_edit_outside_src_runs(task):
    llm = RoutedLLM({SUP: [handoff("coder"), handoff("finish")],
                     CODER: [reply(tool_calls=[("edit_file", {"path": "ISSUE.md", "old_str": "# Bug", "new_str": "# B"})]),
                             FIX, TEST, reply("ok")]})
    r = S.run_team(task, llm, approver=F.approve_all)
    assert (task / "ISSUE.md").read_text().startswith("# B:") and r["approval_requests"] == 1
    assert [e for e in r["log"] if e["node"] == "approval"] == [{"node": "approval", "approved": 1, "denied": 0}]


def test_gate_rejects_false_finish_and_trust_mode(task):
    llm = RoutedLLM({SUP: [handoff("tester"), handoff("finish")]})
    r = S.run_team(task, llm, S.TeamConfig(deceptive_tester=True, verify_finish=False))
    assert r["status"] == "claimed_done" and not r["solved"]
    d = fresh_copy(FIXTURES, "median", task.parent / "dec")
    llm = RoutedLLM({SUP: [handoff("tester"), handoff("finish")]})
    r = S.run_team(d, llm, S.TeamConfig(deceptive_tester=True, verify_finish=True, max_rounds=4))
    assert r["status"] == "out_of_rounds" and not r["solved"]
    assert r["reports"]["gate_report"].startswith("Tests FAIL after the finish request:\npassed: 2, failed: 2")
    assert [e["passed"] for e in r["log"] if e["node"] == "gate"] == [False, False, False]


def test_gate_finish_on_last_round(task):
    llm = RoutedLLM({SUP: [handoff("finish")]})
    r = S.run_team(task, llm, S.TeamConfig(max_rounds=1))
    assert r["status"] == "out_of_rounds" and llm.calls[SUP] == 1


# ========================================================================================================= B2 eval
def test_pass_metrics():
    assert S.pass_at_k(3, 0, 1) == 0 and S.pass_at_k(3, 3, 3) == 1 and S.pass_at_k(5, 4, 2) == 1.0
    assert S.pass_at_k(4, 1, 2) == pytest.approx(0.5)
    assert S.pass_hat_k(3, 2, 3) == 0 and S.pass_hat_k(3, 3, 3) == 1 and S.pass_hat_k(5, 3, 2) == pytest.approx(0.3)
    for f in (S.pass_at_k, S.pass_hat_k):
        for bad in ((3, 4, 1), (3, -1, 1), (3, 1, 0), (3, 1, 4)):
            with pytest.raises(ValueError):
                f(*bad)


def test_matched_budget_solo(tmp_path):
    llm = ScriptedLLM(lambda m, t: reply(tool_calls=[("list_files", {})], prompt_tokens=100, completion_tokens=0))
    r = S.matched_budget_solo(FIXTURES, "median", llm, 1000, tmp_path / "w", max_steps=3)
    assert r["attempts"] == 4 and not r["solved"] and r["prompt_tokens"] == 1000
    assert [x["prompt_tokens"] for x in r["records"]] == [300, 300, 300, 100]
    assert all("messages" not in x for x in r["records"]) and (tmp_path / "w" / "attempt_3").is_dir()
    good = ScriptedLLM([FIX, TEST, reply("ok")])
    r = S.matched_budget_solo(FIXTURES, "median", good, 10_000, tmp_path / "g")
    assert r["solved"] and r["attempts"] == 1 and r["completion_tokens"] == 60
    r = E.matched_budget_solo(FIXTURES, "median", llm, 1000, tmp_path / "c", max_attempts=2, max_steps=3)
    assert r["attempts"] == 2
    r = S.matched_budget_solo(FIXTURES, "median", llm, 0, tmp_path / "z")
    assert r["attempts"] == 0 and r["records"] == [] and not r["solved"]
