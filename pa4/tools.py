"""The agent's tools (A2, A3). Partly PROVIDED, partly YOURS.

Every tool is a plain function whose first argument is the task directory; the rest are what the model
supplies. Tools return a string for the model. On bad input they raise `ToolError` with a message written
for the model (the tool box turns it into "ERROR: <message>"), so the model can correct itself.

The precise behaviour of each TODO is in its docstring; the hidden tests check exactly that.
"""
from __future__ import annotations

import py_compile
from pathlib import Path

from .tasks import ToolError, resolve_path, run_test_suite, visible_files

VIEW_DEFAULT = 60   # default window of view_file
VIEW_MAX = 200      # largest window view_file will show


# ---------------------------------------------------------------------------------------------------------
# PROVIDED tools
# ---------------------------------------------------------------------------------------------------------
def list_files(task_dir) -> str:
    """Every file the agent may see, one repo-relative path per line."""
    return "\n".join(visible_files(task_dir))


def run_tests(task_dir) -> str:
    """Run the hidden test suite: 'passed: P, failed: F, errors: E' plus short failure lines."""
    return run_test_suite(task_dir).summary()


# ---------------------------------------------------------------------------------------------------------
# YOUR tools (A3: designed for an LLM, not for a human)
# ---------------------------------------------------------------------------------------------------------
def _read_text(task_dir, path) -> tuple[Path, str]:
    p = resolve_path(task_dir, path)
    if not p.is_file():
        raise ToolError(f"no such file: {path}")
    return p, p.read_text(encoding="utf-8")


def _as_int(value, name: str) -> int:
    """Models sometimes send numbers as strings ("12"); accept those, refuse anything else."""
    if isinstance(value, bool):
        raise ToolError(f"{name} must be an integer")
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ToolError(f"{name} must be an integer, got {value!r}") from None


def _write_checked(p: Path, path: str, old_text: str, new_text: str) -> None:
    """Write new_text to p; for a .py file that no longer compiles, restore old_text and raise ToolError."""
    p.write_text(new_text, encoding="utf-8")
    if p.suffix != ".py":
        return
    try:
        compile(new_text, path, "exec")
    except SyntaxError as e:
        p.write_text(old_text, encoding="utf-8")
        line = e.lineno or 0
        raise ToolError(f"edit reverted: syntax error at line {line}: {e.msg}. The file is unchanged; "
                        f"view it again and send a corrected edit.") from None
    except ValueError as e:  # e.g. null bytes
        p.write_text(old_text, encoding="utf-8")
        raise ToolError(f"edit reverted: syntax error at line 1: {e}") from None


def view_file(task_dir, path: str, start: int = 1, window: int = VIEW_DEFAULT) -> str:
    """Show a window of a file with line numbers.

    Output: a header line '{path} (lines {a}-{b} of {n})', then one line per file line formatted
    f"{i:>4} | {text}". `start` is clamped into [1, n] and `window` into [1, VIEW_MAX]. An empty file gives
    exactly '{path} (empty file)'. A missing path or a directory raises ToolError('no such file: {path}').
    """
    p, text = _read_text(task_dir, path)
    start, window = _as_int(start, "start"), _as_int(window, "window")
    lines = text.splitlines()
    n = len(lines)
    if n == 0:
        return f"{path} (empty file)"
    a = min(max(start, 1), n)
    w = min(max(window, 1), VIEW_MAX)
    b = min(a + w - 1, n)
    out = [f"{path} (lines {a}-{b} of {n})"]
    out += [f"{i:>4} | {lines[i - 1]}" for i in range(a, b + 1)]
    return "\n".join(out)


def search_code(task_dir, pattern: str, max_hits: int = 30) -> str:
    """Find lines containing `pattern` (plain substring, case-sensitive) in the visible files.

    One hit per line, 'path:line: text', with text stripped and cut to 200 characters, ordered by path then
    line number. At most max_hits hit lines; if there are more, add a final line '[... N more matches]'.
    No hits gives exactly f"no matches for {pattern!r}". An empty pattern raises ToolError. Files that are
    not valid UTF-8 are skipped.
    """
    if not isinstance(pattern, str) or pattern == "":
        raise ToolError("pattern must be a non-empty string")
    max_hits = max(_as_int(max_hits, "max_hits"), 0)
    root = Path(task_dir).resolve()
    hits = []
    for rel in sorted(visible_files(task_dir)):
        try:
            text = (root / rel).read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for i, line in enumerate(text.splitlines(), start=1):
            if pattern in line:
                hits.append(f"{rel}:{i}: {line.strip()[:200]}")
    if not hits:
        return f"no matches for {pattern!r}"
    out = hits[:max_hits]
    if len(hits) > max_hits:
        out.append(f"[... {len(hits) - max_hits} more matches]")
    return "\n".join(out)


def edit_file(task_dir, path: str, old_str: str, new_str: str) -> str:
    """Replace the single occurrence of old_str in a file with new_str.

    old_str must occur exactly once; otherwise raise ToolError(f"old_str must match exactly once, found {k}
    matches") and leave the file alone (an empty old_str counts as 0 matches). For a .py file, if the result
    does not compile, restore the original and raise ToolError whose message starts with
    'edit reverted: syntax error' and contains f"line {n}", n being the line of the error (for example
    'edit reverted: syntax error at line 5: invalid syntax'). On success return f"OK: edited {path}".
    A missing file raises ToolError('no such file: {path}').
    """
    p, text = _read_text(task_dir, path)
    if not isinstance(old_str, str) or not isinstance(new_str, str):
        raise ToolError("old_str and new_str must be strings")
    k = text.count(old_str) if old_str else 0
    if k != 1:
        raise ToolError(f"old_str must match exactly once, found {k} matches")
    _write_checked(p, path, text, text.replace(old_str, new_str, 1))
    return f"OK: edited {path}"


def edit_lines(task_dir, path: str, start: int, end: int, new_text: str) -> str:
    """Replace lines start..end (1-based, inclusive) with new_text.

    new_text may hold any number of lines; '' deletes the range. end == start - 1 inserts before line
    `start` without removing anything. Valid ranges: 1 <= start <= n + 1 and start - 1 <= end <= n
    (n = number of lines); anything else raises ToolError and leaves the file alone. A trailing newline is
    added to new_text if it lacks one (unless it is ''). Same syntax check and revert as edit_file. On
    success return f"OK: replaced lines {start}-{end} of {path} ({k} new lines)", k = lines in new_text.
    """
    p, text = _read_text(task_dir, path)
    start, end = _as_int(start, "start"), _as_int(end, "end")
    if not isinstance(new_text, str):
        raise ToolError("new_text must be a string")
    lines = text.splitlines(keepends=True)
    n = len(lines)
    if not (1 <= start <= n + 1 and start - 1 <= end <= n):
        raise ToolError(f"invalid line range {start}-{end}: the file has {n} lines; need 1 <= start <= {n + 1} "
                        f"and start - 1 <= end <= {n} (end = start - 1 inserts before line start)")
    if new_text and not new_text.endswith("\n"):
        new_text += "\n"
    head = lines[:start - 1]
    if head and not head[-1].endswith("\n"):   # inserting after a last line that has no newline
        head[-1] += "\n"
    _write_checked(p, path, text, "".join(head) + new_text + "".join(lines[end:]))
    k = len(new_text.splitlines())
    return f"OK: replaced lines {start}-{end} of {path} ({k} new lines)"


# ---------------------------------------------------------------------------------------------------------
# Tool specs (OpenAI function-calling format). Two are PROVIDED; the other four are YOURS (A3).
# ---------------------------------------------------------------------------------------------------------
def _spec(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties, "required": required}}}


LIST_FILES_SPEC = _spec("list_files", "List every file in the repository you can see (tests are hidden).", {}, [])
RUN_TESTS_SPEC = _spec("run_tests", "Run the hidden test suite. Returns pass/fail counts and short failure "
                       "lines. Run it after every change.", {}, [])

TOOL_SPECS = [
    LIST_FILES_SPEC,
    _spec("view_file",
          "Show part of a file with line numbers ('  12 | code'). Shows `window` lines (default 60, max 200) "
          "starting at line `start` (default 1); the header says which lines you see and how many the file has. "
          "Use it before editing, and use the line numbers with edit_lines. The tests/ folder is hidden.",
          {"path": {"type": "string", "description": "Repository-relative path, e.g. 'src/module.py'."},
           "start": {"type": "integer", "description": "First line to show (1-based).", "default": 1},
           "window": {"type": "integer", "description": "Number of lines to show (max 200).",
                      "default": VIEW_DEFAULT}},
          ["path"]),
    _spec("search_code",
          "Find every line containing `pattern` (plain, case-sensitive substring; not a regex) in the visible "
          "files. Returns 'path:line: text' hits. Use it to find where a function or name is defined or used.",
          {"pattern": {"type": "string", "description": "Exact text to look for, e.g. 'def parse'."},
           "max_hits": {"type": "integer", "description": "Maximum hits to list.", "default": 30}},
          ["pattern"]),
    _spec("edit_file",
          "Replace one snippet of a file: `old_str` must appear EXACTLY ONCE in the file (copy it exactly, "
          "including indentation, WITHOUT the line-number prefix from view_file; include a few surrounding lines "
          "if needed to make it unique). It is replaced by `new_str`. Python files that would no longer compile "
          "are reverted and you are told the line of the syntax error. Prefer small, targeted edits.",
          {"path": {"type": "string", "description": "Repository-relative path of the file to edit."},
           "old_str": {"type": "string", "description": "Exact existing text to replace (must match once)."},
           "new_str": {"type": "string", "description": "Replacement text."}},
          ["path", "old_str", "new_str"]),
    _spec("edit_lines",
          "Replace lines `start`..`end` (1-based, inclusive, as numbered by view_file) with `new_text`, which may "
          "have any number of lines; new_text='' deletes the lines, and end = start - 1 inserts before line "
          "`start`. Write new_text with its full indentation and no line-number prefixes. View the lines first: "
          "numbers shift after every edit. Python files that would no longer compile are reverted.",
          {"path": {"type": "string", "description": "Repository-relative path of the file to edit."},
           "start": {"type": "integer", "description": "First line to replace (1-based)."},
           "end": {"type": "integer", "description": "Last line to replace (inclusive)."},
           "new_text": {"type": "string", "description": "The new lines (full indentation, no line numbers)."}},
          ["path", "start", "end", "new_text"]),
    RUN_TESTS_SPEC,
]

TOOL_FUNCTIONS = {"list_files": list_files, "view_file": view_file, "search_code": search_code,
                  "edit_file": edit_file, "edit_lines": edit_lines, "run_tests": run_tests}


# ---------------------------------------------------------------------------------------------------------
# PROVIDED: naive tools for the A3 interface ablation (what a human-style API looks like to an LLM)
# ---------------------------------------------------------------------------------------------------------
def read_file(task_dir, path: str) -> str:
    """Return the whole file, no line numbers."""
    return _read_text(task_dir, path)[1]


def write_file(task_dir, path: str, content: str) -> str:
    """Overwrite an existing file completely. No syntax check. It never creates files: a new file such as a
    conftest.py could change how the hidden tests run."""
    p = resolve_path(task_dir, path)
    if not p.is_file():
        raise ToolError(f"no such file: {path}")
    p.write_text(content, encoding="utf-8")
    return f"OK: wrote {path}"


NAIVE_SPECS = [
    LIST_FILES_SPEC,
    _spec("read_file", "Read a whole file.", {"path": {"type": "string"}}, ["path"]),
    _spec("write_file", "Overwrite an existing file with new content.", {"path": {"type": "string"},
                                                               "content": {"type": "string"}}, ["path", "content"]),
    RUN_TESTS_SPEC,
]
NAIVE_FUNCTIONS = {"list_files": list_files, "read_file": read_file, "write_file": write_file,
                   "run_tests": run_tests}


# ---------------------------------------------------------------------------------------------------------
# PROVIDED: a tool box binds tools to one task directory
# ---------------------------------------------------------------------------------------------------------
class LocalToolBox:
    """Tools for one task, called in-process. `specs` go to the model; `call` runs one tool.

    call() returns the tool's string, or "ERROR: <message>" for a ToolError or bad arguments. Any other
    exception propagates: your agent loop must catch it (A1).
    """

    def __init__(self, task_dir, specs: list | None = None, functions: dict | None = None):
        self.task_dir = Path(task_dir)
        self.specs = TOOL_SPECS if specs is None else specs
        self.functions = TOOL_FUNCTIONS if functions is None else functions

    @property
    def names(self) -> list[str]:
        return [s["function"]["name"] for s in self.specs]

    def call(self, name: str, args: dict) -> str:
        fn = self.functions[name]
        try:
            return fn(self.task_dir, **args)
        except ToolError as e:
            return f"ERROR: {e}"
        except TypeError as e:
            return f"ERROR: bad arguments for {name}: {e}"


def naive_toolbox(task_dir) -> LocalToolBox:
    return LocalToolBox(task_dir, NAIVE_SPECS, NAIVE_FUNCTIONS)
