"""Unsigned worktree history. Never read or written by the Team publisher."""

import fcntl
import re
import uuid
from datetime import datetime, timezone

from tugboat import configevidence, configexplain, layersync, reportpage, taskreport
from tugboat.errors import TugError
from tugboat.gitrun import git
from tugboat.strict_json import MAX_BYTES, pretty_json, read_json_file
from tugboat.validate import validate_relative_path


def _file(repo):
    return layersync._journal(repo).with_name("tugboat-local-tasks.json")


def _events(repo):
    path = _file(repo)
    if path.is_symlink():
        raise TugError("The local history must not be a symbolic link.")
    events = read_json_file(path) if path.exists() else []
    if not isinstance(events, list) or not all(isinstance(e, dict) and e.get("action") in ("start", "resume", "release") and
            ("id" not in e or isinstance(e["id"], str) and re.fullmatch("[a-f0-9]{32}", e["id"])) and
            all(isinstance(e.get(k), str) for k in ("key", "time", "action", "branch", "revision", "note")) for e in events):
        raise TugError("Invalid local task history. Restore the worktree history file.")
    return events


def example_key(repo) -> str:
    used = {event["key"] for event in _events(repo)}
    number = 1
    while f"LOCAL-{number}" in used:
        number += 1
    return f"LOCAL-{number}"


def show(repo, key=None, run=None):
    print("Local task history. Unsigned. Never published.")
    rows = [e for e in _events(repo) if (not key or e["key"] == key) and (not run or e.get("id") == run)]
    if not rows:
        print("No matching local tasks.")
    for e in rows:
        fields = [configexplain.safe_text(e[k]) for k in ("time", "key", "action", "branch", "revision", "note")]
        print(*fields, e.get("id", "unknown"))
    return rows


def run(repo, args):
    if args.action == "report":
        if args.repo or (args.run and not args.key):
            raise TugError("Local history supports tug task report [KEY] without Team filters.")
        rows = show(repo, args.key, args.run)
        if args.run and not rows:
            raise TugError("No matching local run.")
        if rows and args.key:
            folder = configevidence.local_folder(repo, args.key)
            current = configexplain.current_reader(repo)
            title = "Unsigned local task history"
            blocks = [reportpage.Heading(1, title)]
            for event in rows:
                blocks.append(reportpage.Heading(2, f"{event['action']} · {event.get('id', 'unknown')}"))
                recorded, scope = configevidence.replay(folder, event)
                blocks.extend(configexplain.blocks(recorded))
                blocks.extend(configexplain.blocks(current(scope), "Current restrictions"))
            name = "selected.html" if args.run else "report.html"
            print(taskreport.save(folder / name, reportpage.to_html(blocks, title)))
        return 0
    if args.action not in ("start", "resume", "release"):
        raise TugError("This action requires Team setup. Use tug task report for local history.")
    if any(getattr(args, k, None) for k in ("login", "request", "branch", "base", "checkout", "worktree", "session", "surface")):
        raise TugError("Local tasks use this checkout. Omit shared session and branch options.")
    result, plan = layersync.active(repo)
    files = tuple(validate_relative_path(p, "path") for p in getattr(args, "path", ()))
    key = args.key
    if not key.strip() or not key.isprintable() or len(key) > 200:
        raise TugError("Supply a short printable task key.")
    with _file(repo).with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        events = _events(repo)
        last = next((row for row in reversed(events) if row["key"] == key), None)
        if (args.action == "start") != (last is None):
            raise TugError("Use start for a new key and resume for an existing key.")
        if args.action == "release" and last and last["action"] == "release":
            raise TugError("This local task is already released.")
        note = f"{args.reason}. Next step — {args.next_steps}" if args.action == "release" else ""
        events.append(dict(id=uuid.uuid4().hex, key=key, action=args.action, time=datetime.now(timezone.utc).isoformat(),
                           branch=git("branch", "--show-current", cwd=repo), revision=plan.revision, note=configexplain.safe_text(note)))
        raw = pretty_json(events).encode()
        if len(raw) > MAX_BYTES:
            raise TugError("Local history reached its size limit. Existing events were preserved.")
        folder = configevidence.local_folder(repo, key)
        # Keep the selected decisions when closing the same locked run.
        previous = None
        if args.action == "release" and last:
            previous, files = configevidence.replay(folder, last)
            if last["revision"] != plan.revision:
                previous = None
        configevidence.save(folder, events[-1], previous or configexplain.snapshot(result, plan, files), files)
        layersync._replace(_file(repo), raw, 0o600)
    show(repo, key)
    return 0
