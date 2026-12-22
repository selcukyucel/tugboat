"""Unsigned worktree history. Never read or written by the Team publisher."""

import fcntl
from datetime import datetime, timezone

from tugboat import layersync
from tugboat.errors import TugError
from tugboat.gitrun import git
from tugboat.strict_json import MAX_BYTES, pretty_json, read_json_file


def _file(repo):
    return layersync._journal(repo).with_name("tugboat-local-tasks.json")


def _events(repo):
    path = _file(repo)
    if path.is_symlink():
        raise TugError("The local history must not be a symbolic link.")
    events = read_json_file(path) if path.exists() else []
    if not isinstance(events, list) or not all(isinstance(e, dict) and
            all(isinstance(e.get(k), str) for k in ("key", "time", "action", "branch", "revision", "note")) for e in events):
        raise TugError("Invalid local task history. Restore the worktree history file.")
    return events


def show(repo, key=None):
    print("Local task history. Unsigned. Never published.")
    rows = [e for e in _events(repo) if not key or e["key"] == key]
    if not rows:
        print("No matching local tasks.")
    for e in rows:
        print(f"{e['time']} {e['key']} {e['action']} {e['branch']} {e['revision']} {e['note']}")


def run(repo, args):
    if args.action == "report":
        if args.repo or args.run:
            raise TugError("Local history supports tug task report [KEY] without Team filters.")
        show(repo, args.key)
        return 0
    if args.action not in ("start", "resume", "release"):
        raise TugError("This action requires Team setup. Use tug task report for local history.")
    if any(getattr(args, k, None) for k in ("login", "request", "branch", "base", "checkout", "worktree", "session", "surface")):
        raise TugError("Local tasks use this checkout. Omit shared session and branch options.")
    _, plan = layersync.active(repo)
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
        events.append(dict(key=key, action=args.action, time=datetime.now(timezone.utc).isoformat(),
                           branch=git("branch", "--show-current", cwd=repo), revision=plan.revision, note=note))
        raw = pretty_json(events).encode()
        if len(raw) > MAX_BYTES:
            raise TugError("Local history reached its size limit. Existing events were preserved.")
        layersync._replace(_file(repo), raw, 0o600)
    show(repo, key)
    return 0
