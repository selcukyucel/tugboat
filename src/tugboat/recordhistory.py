"""Read historical evidence on the fetched, published records branch only."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, NamedTuple

from tugboat import bootstrap_source, paths, records, recordstore, recordverify, taskstate
from tugboat.address import TeamRepoAddress
from tugboat.errors import DataError, TugError
from tugboat.gitrun import GitError, git
from tugboat.strict_json import parse_json, pretty_json
from tugboat.validate import validate_date, validate_repo_ref

MAX_COMMITS = 2000
MAX_FILES = 500
MAX_LISTED = 100


class Entry(NamedTuple):
    record: dict[str, Any]
    commit: str
    removed: bool


class History(NamedTuple):
    records: list[Entry]
    omitted: int
    partial: bool
    revision: str | None


def task_of(address: TeamRepoAddress, key: str) -> dict:
    from tugboat import taskstart

    if "/" in key and "#" not in key:
        return records._task({"tracker": "none", "key": key}, "task", contract=2)
    return taskstart._task_of(key, address)


def _commits(clone: Path, tip: str, scope: str) -> tuple[dict[str, str], bool]:
    raw = bootstrap_source.read(clone, "log", "--full-history", "--format=%x01%H", "--name-only",
                                "--no-renames", "--diff-filter=AM", f"--max-count={MAX_COMMITS + 1}", tip, "--", scope)
    found = {}
    commit = ""
    commits = 0
    for line in raw.decode("utf-8").splitlines():
        if line.startswith("\x01"):
            commit = line[1:]
            commits += 1
            if commits > MAX_COMMITS:
                break
        elif commit and line.endswith(recordstore.SUFFIX):
            found.setdefault(line, commit)
    return found, commits > MAX_COMMITS


def _record(clone: Path, commit: str, path: str, tip_blob: tuple[str, str] | None) -> dict:
    for name, mode, oid, size in bootstrap_source.tree(clone, commit, path):
        if name != path or mode not in {"100644", "100755"} or size > recordstore.MAX_RECORD_BYTES:
            raise DataError("the historical record is not a supported file")
        if tip_blob is not None and tip_blob != (mode, oid):
            raise DataError("the retained record differs from the historical signed version")
        raw = bootstrap_source.read(clone, "cat-file", "blob", oid, limit=recordstore.MAX_RECORD_BYTES)
        record = records.validate_record(parse_json(raw.decode("utf-8")))
        if recordstore.record_path(record) != path:
            raise DataError("the historical record does not match its path")
        return record
    raise DataError("the historical record is unavailable")


def read(address: TeamRepoAddress, task: dict, *, app: str | None = None, before: str | None = None,
         limit: int = 30, show: str | None = None) -> History:
    if not 1 <= limit <= MAX_LISTED:
        raise DataError(f"give a history limit from 1 to {MAX_LISTED}")
    if before is not None:
        before = validate_date(before, "record date").replace("-", "")
    if app is not None:
        app = validate_repo_ref(app, "app repo").lower()
    if show is not None:
        records._record_id(show, "historical record ID")
    clone = paths.team_repo_clone(address)
    if not clone.is_dir():
        return History([], 0, False, None)
    try:
        tip = git("rev-parse", "--verify", "--quiet", f"{recordstore.REMOTE_REF}^{{commit}}", cwd=clone)
    except GitError:
        return History([], 0, False, None)
    folder = recordstore.task_path(task)
    scope = f"{folder}/{show}{recordstore.SUFFIX}" if show else folder
    commits, partial = _commits(clone, tip, scope)
    candidates = {}
    for path in sorted(commits, reverse=True):
        name = path.removeprefix(f"{folder}/").removesuffix(recordstore.SUFFIX)
        try:
            records._record_id(name, "historical record ID")
        except DataError:
            continue
        if show or before is None or name[:8] < before:
            candidates[path] = commits[path]
    if len(candidates) > MAX_FILES:
        partial = True
        candidates = dict(list(candidates.items())[:MAX_FILES])
    tip_files = {path: (mode, oid) for path, mode, oid, _ in bootstrap_source.tree(clone, tip, scope)}
    verdicts = recordverify.signatures(address, clone, list(candidates.values()), read_only=True)
    found, omitted = [], 0
    for path, commit in candidates.items():
        verdict = verdicts.get(commit, ("N", ""))
        if verdict[0] != recordverify.VERIFIED:
            omitted += 1
            continue
        try:
            record = _record(clone, commit, path, tip_files.get(path))
        except (UnicodeError, TugError):
            omitted += 1
            continue
        if app and record["repo"].lower() != app:
            continue
        if before and _record_time(record).strftime("%Y%m%d") >= before:
            continue
        if recordverify.published_problem(record, verdict):
            omitted += 1
            continue
        found.append(Entry(record, commit, path not in tip_files))
    found.sort(key=lambda item: (_record_time(item.record), item.record["id"]), reverse=True)
    return History(found[:limit], omitted, partial or len(found) > limit, tip)


def _record_time(record: dict) -> datetime:
    return datetime.fromisoformat(record["at"].replace("Z", "+00:00"))


def render(history: History, task: dict, *, show: bool = False) -> str:
    if history.revision is None:
        return "No fetched records branch. Run tug sync from a configured app checkout."
    lines = [f"Historical review for {task['key']} at fetched records revision {history.revision[:12]}.",
             "These records are for reference. Active task state is calculated separately."]
    active_cutoff = taskstate.cutoff()
    for entry in history.records:
        record = entry.record
        location = "removed from branch tip" if entry.removed else "on branch tip"
        age = "outside active window" if _record_time(record) < active_cutoff else "inside active window"
        kind = record.get("report") or record.get("step") or records.kind_of(record)
        lines.append(f"- {record['at']} · {record['repo']} · {record['id']} · {kind} · {location} · {age}")
        if show:
            lines += [f"  Signed record commit {entry.commit}.", pretty_json(record).rstrip()]
    if not history.records:
        lines.append("No matching verified published records were found.")
    if history.omitted:
        lines.append(f"Records withheld because their content or signature could not be verified: {history.omitted}.")
    if history.partial:
        lines.append("This is a limited view. Use --before, --limit or --show to narrow the lookup.")
    return "\n".join(lines)
