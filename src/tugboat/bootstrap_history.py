"""Optional, review-only team history. Git supplies acceptance, never a field in a draft."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

from tugboat import bootstrap_source as source
from tugboat.errors import DataError
from tugboat.strict_json import parse_json, pretty_json
from tugboat.validate import (
    canonical_timestamp, require_exact_fields, require_int, require_list, require_object,
    validate_repo_ref,
)
from tugboat.version import parse_version

ROOT = "bootstrap-history"
SCHEMA = "tug.bootstrap-history/1"
DEPENDENCY_SCHEMA = "tug.bootstrap-history/2"
INPUT_SCHEMA = "tug.bootstrap-inputs/1"
MAX_BYTES = 512 * 1024
FIELDS = frozenset("schema app run previous commit scope requester tool analyser settings tree team_revision "
                   "history window events eligible analysed carried excluded notes".split())
ID = r"[a-f0-9]{16}"
SHA = r"[a-f0-9]{40}(?:[a-f0-9]{24})?"


def folder(app: str) -> str:
    return f"{ROOT}/{source.digest(app)[:16]}"


def location(app: str, sequence: int) -> str:
    # Concurrent reviews use the same next filename. Git must resolve the conflict.
    return f"{folder(app)}/{sequence:08d}.json"


def check(value: object, name: str) -> dict:
    row = require_object(value, "bootstrap history")
    if row.get("schema") == DEPENDENCY_SCHEMA:
        require_exact_fields(row, required=FIELDS | {"input_schema"}, label="bootstrap history")
        if row["input_schema"] != INPUT_SCHEMA:
            raise DataError("Unsupported bootstrap input schema.")
    elif row.get("schema") == SCHEMA:
        require_exact_fields(row, required=FIELDS, label="bootstrap history")
    else:
        raise DataError("Unsupported bootstrap history schema. Update Tugboat.")
    app = validate_repo_ref(row["app"], "app").lower()
    if app != row["app"] or not re.fullmatch(re.escape(folder(app)) + r"/[0-9]{8}\.json", name):
        raise DataError("Incorrect bootstrap history location.")
    for field, pattern in (("run", ID), ("commit", SHA), ("team_revision", SHA),
                           ("settings", r"[a-f0-9]{64}"), ("tree", r"[a-f0-9]{64}"), ("window", r"[a-f0-9]{64}")):
        if not isinstance(row[field], str) or not re.fullmatch(pattern, row[field]):
            raise DataError(f"Invalid bootstrap {field}.")
    if row["previous"] is not None and (not isinstance(row["previous"], str) or not re.fullmatch(ID, row["previous"])):
        raise DataError("Invalid previous run.")
    if not isinstance(row["scope"], str) or source.scope_path(row["scope"]) != row["scope"]:
        raise DataError("Invalid bootstrap scope.")
    if row["requester"] is not None and (not isinstance(row["requester"], str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}", row["requester"])):
        raise DataError("Invalid bootstrap requester.")
    parse_version(row["tool"])
    require_int(row["analyser"], "analyser", minimum=1, maximum=999999)
    require_int(row["history"], "history", minimum=0, maximum=100)
    for field in ("eligible", "analysed", "carried", "excluded"):
        require_int(row[field], field, minimum=0, maximum=source.MAX_FILES)
    if (not row["analysed"] or row["analysed"] + row["carried"] > row["eligible"]
            or row["eligible"] > row["analysed"] + row["carried"] + row["excluded"]):
        raise DataError("Invalid bootstrap coverage.")
    notes = require_list(row["notes"], "notes", maximum=200)
    if any(not isinstance(n, str) or not re.fullmatch(ID, n) for n in notes) or len(set(notes)) != len(notes):
        raise DataError("Invalid bootstrap note IDs.")
    events = require_list(row["events"], "events", minimum=2, maximum=4096)
    allowed = {"started"}
    previous = None
    for event in events:
        event = require_object(event, "bootstrap event")
        require_exact_fields(event, required=frozenset({"at", "kind"}), label="bootstrap event")
        kind = event["kind"]
        if not isinstance(kind, str) or kind not in allowed:
            raise DataError("Invalid bootstrap event sequence.")
        try:
            instant = datetime.fromisoformat(canonical_timestamp(event["at"], "event time"))
        except OverflowError as error:
            raise DataError("Invalid bootstrap time.") from error
        if not event["at"].endswith("Z") or (previous and instant < previous):
            raise DataError("Bootstrap events must be ordered UTC times.")
        previous = instant
        allowed = ({"paused", "failed", "interrupted", "completed"} if kind in ("started", "resumed")
                   else {"resumed"} if kind != "completed" else set())
    if allowed:
        raise DataError("Only completed runs can enter shared history.")
    return dict(row)


def check_chain(records: list[tuple[str, dict]]) -> None:
    seen = set()
    previous = None
    for index, (name, row) in enumerate(records, 1):
        if name != location(row["app"], index) or row["previous"] != previous or row["run"] in seen:
            raise DataError("Bootstrap history has a gap, duplicate or conflicting previous run.")
        previous = row["run"]
        seen.add(previous)


def settings(plan: dict) -> str:
    values = [plan[k] for k in ("team", "app", "version", "prompt", "model", "history", "tug")]
    if plan.get("layered"):
        values.append("layered")
    return source.digest(values)


def window(repo: Path, plan: dict) -> str:
    if not plan["history"]:
        return source.digest([])
    commits = source.read(repo, "rev-list", "--first-parent", f"--max-count={plan['history']+1}",
                          plan["commit"], limit=16384).decode()
    shallow = source.read(repo, "rev-parse", "--is-shallow-repository").decode()
    return source.digest([commits, shallow])


def records(ctx: dict) -> list[dict]:
    """Read the additions on the first-parent chain, including squash and ordinary merges."""
    if ctx.get("local"):
        return []
    clone, rev, app = ctx["clone"], ctx["revision"], ctx["app"]
    prefix = folder(app)
    log = source.read(clone, "log", "--first-parent", "--diff-merges=first-parent", "--no-renames",
                      "--format=@%H %ct %s", "--name-status", rev, "--", prefix).decode("utf-8", "replace")
    added = {}
    for line in log.split("\n"):
        if line.startswith("@"):
            commit, stamp, subject = line[1:].split(" ", 2)
            matches = re.search(r"(?:^Merge pull request #|\(#)([0-9]{1,12})(?: |\)$)", subject)
            number = matches[1] if matches else None
        elif line:
            if not line.startswith("A\t") or line[2:] in added:
                raise DataError("Team bootstrap history changed or was removed. Check the team repository.")
            added[line[2:]] = (commit, stamp, number)
    entries = []
    for name, mode, blob, size in source.tree(clone, rev, prefix):
        if mode != "100644" or size > MAX_BYTES or name not in added:
            raise DataError("Cannot confirm the merged bootstrap history.")
        try:
            row = check(parse_json(source.read(clone, "cat-file", "blob", blob, limit=MAX_BYTES).decode()), name)
            commit, stamp, number = added.pop(name)
            accepted = datetime.fromtimestamp(int(stamp), UTC).isoformat().replace("+00:00", "Z")
        except DataError:
            raise
        except (UnicodeError, OverflowError, ValueError, OSError) as error:
            raise DataError("Unreadable team bootstrap history.") from error
        if row["app"] != app:
            raise DataError("History belongs to another app.")
        entries.append((name, dict(row, merged=commit, accepted=accepted, pull=number)))
    if added:
        raise DataError("Incomplete bootstrap history.")
    check_chain(entries)
    return [row for _, row in entries]


def show(ctx: dict, rows: list[dict], *, detail: bool = False) -> None:
    if not rows:
        print("Private runs have no shared history." if ctx.get("local") else "No accepted team bootstrap history for this app.")
        return
    latest = {r["scope"]: r for r in rows}
    for row in rows if detail else latest.values():
        print(f"Accepted {row['run']} · {row['scope'] or 'whole app'} · {row['commit']} · {row['accepted']}")
        print(f"  Checked {row['analysed']} · carried forward {row['carried']} · excluded {row['excluded']} · "
              f"{len(row['notes'])} notes · https://{ctx['team']}/commit/{row['merged']}")
        if detail:
            if row["pull"]:
                print(f"  Review referenced by the commit · https://{ctx['team']}/pull/{row['pull']}")
            print(f"  Requester {row['requester'] or 'unregistered'} · tug {row['tool']} · analyser {row['analyser']}")
            for event in row["events"]:
                print(f"  {event['at']} · {event['kind']}")


def proposal(repo: Path, ctx: dict, plan: dict, run: dict, files: list[dict], keys: list[str]) -> tuple[str, bytes]:
    if ctx.get("local") or plan.get("local"):
        raise DataError("Private evidence cannot enter shared history. Create a separate Team plan after setup.")
    rows = records(ctx)
    if plan.get("sequence") != len(rows) + 1:
        raise DataError("The shared baseline changed. Run tug sync and make a new plan.")
    name = location(ctx["app"], len(rows) + 1)
    events = run.get("events")
    if not events:
        raise DataError("This draft predates recorded completion times. Make a new plan for shared history.")
    row = dict(schema=SCHEMA, app=ctx["app"], run=run["id"], previous=rows[-1]["run"] if rows else None,
               commit=plan["commit"], scope=plan["scope"], team_revision=plan["revision"], requester=ctx["account"],
               tool=plan["tug"], analyser=plan["version"], history=plan["history"], settings=settings(plan),
               tree=plan["tree"], window=window(repo, plan), events=events, eligible=len(files),
               analysed=sum(not f["reason"] for f in files), carried=sum(bool(f.get("carried")) for f in files),
               excluded=sum(run["skipped"].values()) + sum(bool(f["reason"]) and not f.get("carried") for f in files),
               notes=keys)
    if plan.get("dependencies"):
        row.update(schema=DEPENDENCY_SCHEMA, input_schema=plan["dependencies"]["schema"])
    check(row, name)
    return name, pretty_json(row).encode()


def private_record(repo: Path, plan: dict, run: dict, files: list[dict], coverage: dict, accepted: str) -> dict:
    """Keep the local comparison independent of the Team acceptance chain."""
    row = dict(run=run["id"], scope=plan["scope"], commit=plan["commit"], accepted=accepted,
               settings=settings(plan), history=plan["history"], tree=plan["tree"], window=window(repo, plan),
               eligible=len(files), analysed=sum(not f["reason"] for f in files),
               carried=sum(bool(f.get("carried")) for f in files), coverage=coverage)
    if plan.get("dependencies"):
        row["input_schema"] = INPUT_SCHEMA
    return row
