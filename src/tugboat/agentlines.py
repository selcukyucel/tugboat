"""How many lines an agent wrote in each file: counted by the hook, handed to the next event.

The check before each action sees every write an agent tool makes, before it
is made. When the check allows a write, this module counts the lines it
adds, file by file, and keeps the count on the machine, in the app repo's
`.tugboat/agent-lines.json`, with the agent tool and the session.

The next event that a `tug` command writes for the task (checks run, for
example) takes those counts: the event says that an agent produced the
change, in which agent tool, and how many lines it wrote in each file. Then
the count starts again from nothing. Slice 4 reads the events to report,
per repo and month, the share of changed lines an agent wrote.

What the numbers are, and are not:

- An estimate. The count is made before the write: a write that fails
  afterwards is counted all the same. A whole file written again counts
  all its lines. An edit counts the lines of its new text that its old
  text did not have.
- Only what agent tools write through their file tools. A file the agent
  changes with a shell command is not counted, and a developer's own edit
  in their editor never reaches the hook: it is never counted as the
  agent's.
- Only files Git would track: exclude local Tugboat state, and at the event
  nothing that Git ignores.
"""

from __future__ import annotations

import contextlib
import os
from collections import Counter
from pathlib import Path
from typing import Any, NamedTuple

from tugboat import apprepo, pretool
from tugboat.errors import DataError
from tugboat.strict_json import pretty_json, read_json_file

FILE = "agent-lines.json"
SCHEMA = "tug.agent-lines/1"
MAX_FILES = 5000
MAX_LINES = 1_000_000
_CONTENT_KEYS = ("content", "file_text", "new_string", "newString", "new_str", "text", "newText", "new_text")
_OLD_KEYS = ("old_string", "oldString", "old_str", "oldText", "old_text")


class Taken(NamedTuple):
    agent: dict[str, Any]  # the event's `agent` field: produced, and files with their lines
    surface: str | None  # the agent tool that wrote the most lines
    session: str | None


def _file(repo: Path) -> Path:
    return apprepo.local_folder(repo) / FILE


def _lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.strip()]  # blank lines are not code anyone wrote


def _added(new: str, old: str) -> int:
    """Lines of the new text that the old text did not have, each counted as often as it is new."""
    return sum((Counter(_lines(new)) - Counter(_lines(old))).values())


def counts(tool_input: object) -> dict[str, int]:
    """How many lines one write adds to each file, by the path the tool gave."""
    found: Counter[str] = Counter()

    def patch(text: str) -> None:
        current = None
        for line in text.splitlines():
            match = pretool._PATCH_FILE.match(line)
            if match:
                current = match.group(1).strip()
            elif current and line.startswith("+") and not line.startswith("+++") and line[1:].strip():
                found[current] += 1

    if isinstance(tool_input, str):
        patch(tool_input)
        return dict(found)
    if not isinstance(tool_input, dict):
        return {}
    for value in tool_input.values():
        if isinstance(value, str) and "*** Begin Patch" in value:
            patch(value)
    target = next((tool_input[key] for key in pretool._PATH_KEYS if isinstance(tool_input.get(key), str)), None)
    if target is None:
        return dict(found)
    edits = tool_input.get("edits")
    if isinstance(edits, list):  # several edits of one file in one call
        for edit in edits:
            if isinstance(edit, dict):
                new = next((edit[key] for key in _CONTENT_KEYS if isinstance(edit.get(key), str)), "")
                old = next((edit[key] for key in _OLD_KEYS if isinstance(edit.get(key), str)), "")
                found[target] += _added(new, old)
    new = next((tool_input[key] for key in _CONTENT_KEYS if isinstance(tool_input.get(key), str)), None)
    if new is not None:
        old = next((tool_input[key] for key in _OLD_KEYS if isinstance(tool_input.get(key), str)), "")
        found[target] += _added(new, old)
    return {path: number for path, number in found.items() if number > 0}


def _read(repo: Path) -> dict[str, Any]:
    try:
        data = read_json_file(_file(repo))
    except DataError:
        return {}
    if not isinstance(data, dict) or data.get("schema") != SCHEMA or not isinstance(data.get("surfaces"), dict):
        return {}
    return data["surfaces"]


def _write(repo: Path, surfaces: dict[str, Any]) -> None:
    target = _file(repo)
    temporary = target.with_name(f"{FILE}.{os.getpid()}.tmp")
    temporary.write_text(pretty_json({"schema": SCHEMA, "surfaces": surfaces}), encoding="utf-8")
    os.replace(temporary, target)


def note(repo: Path, cwd: str, surface: str, session: object, tool_input: object) -> None:
    """Count one write the check allowed. Never raises: a count that cannot be kept must not stop the agent."""
    with contextlib.suppress(Exception):
        found = {}
        for given, number in counts(tool_input).items():
            path = pretool.repo_relative(repo, cwd, given)
            if path is None:
                continue
            if path in (apprepo.CONFIG, apprepo.LOCK) or path.startswith(apprepo.PROJECT + "/") or path.partition("/")[0] != apprepo.LOCAL_FOLDER:
                found[path] = found.get(path, 0) + number
        if not found:
            return  # nothing of the repo's own code
        from tugboat import sync

        with sync.hold_lock(apprepo.local_folder(repo) / f"{FILE}.lock", 1.0) as held:
            if not held:
                return  # another write is being counted; this one is lost from an estimate
            surfaces = _read(repo)
            entry = surfaces.setdefault(surface, {"session": None, "files": {}})
            if isinstance(session, str) and session.strip():
                entry["session"] = session.strip()[:200]
            files = entry.setdefault("files", {})
            for path, number in found.items():
                if path not in files and len(files) >= MAX_FILES:
                    continue
                files[path] = min(MAX_LINES, int(files.get(path, 0)) + number)
            _write(repo, surfaces)


def _ignored(repo: Path, candidates: list[str]) -> set[str]:
    if not candidates:
        return set()
    try:
        import subprocess

        done = subprocess.run(["git", "check-ignore", "--stdin", "-z"], cwd=repo, input="\0".join(candidates) + "\0", capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return set()
    return {path for path in done.stdout.split("\0") if path}


def take(repo: Path) -> Taken:
    """The counts since the last event, for the next event, and a fresh start. Files that Git ignores are left out."""
    surfaces: dict[str, Any] = {}
    with contextlib.suppress(Exception):
        from tugboat import sync

        with sync.hold_lock(apprepo.local_folder(repo) / f"{FILE}.lock", 5.0) as held:
            surfaces = _read(repo) if held else {}
            if held and surfaces:
                _write(repo, {})
    if not surfaces:
        return Taken({"produced": False, "files": []}, None, None)
    total: Counter[str] = Counter()
    by_surface: Counter[str] = Counter()
    for surface, entry in surfaces.items():
        for path, number in (entry.get("files") or {}).items():
            if isinstance(path, str) and isinstance(number, int) and number > 0:
                total[path] += number
                by_surface[surface] += number
    ignored = _ignored(repo, sorted(total))
    files = [{"path": path, "lines": min(MAX_LINES, number)} for path, number in sorted(total.items()) if path not in ignored]
    if not files:
        return Taken({"produced": False, "files": []}, None, None)
    surface = by_surface.most_common(1)[0][0]
    session = surfaces[surface].get("session") or "unknown"
    return Taken({"produced": True, "files": files[:1000]}, surface, session)


def clear(repo: Path) -> None:
    """Start counting from nothing: a new task, or a task taken up again."""
    with contextlib.suppress(Exception):
        if _file(repo).exists():
            _write(repo, {})

