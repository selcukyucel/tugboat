"""Write-once local evidence bound to the original task event."""

import sys

from tugboat import apprepo, configexplain, layersync, paths, records, taskreport
from tugboat.errors import TugError
from tugboat.strict_json import MAX_BYTES, pretty_json, read_json_file
from tugboat.validate import validate_relative_path


def local_folder(repo, key):
    folder = paths.tug_home() / "local-reports" / taskreport.identity([str(apprepo.worktree_git(repo)), key])
    if folder.parent.is_symlink() or folder.is_symlink():
        raise TugError("Unsafe local report folder.")
    return folder


def _scope(files):
    # Drop the entire scope if any path is unsafe, so a partial match cannot look complete.
    if not isinstance(files, (tuple, list)) or not all(isinstance(p, str) and _safe_fields(p) for p in files):
        return ()
    return tuple(validate_relative_path(path, "change path") for path in files)


def save(folder, event, data, files=()):
    evidence = dict(schema="tug.configuration/1", event=taskreport.identity(event), configuration=data,
                    paths=list(_scope(files)))
    text = pretty_json(dict(evidence=evidence, sha256=taskreport.identity(evidence)))
    if len(text.encode()) > MAX_BYTES:
        raise TugError("Configuration evidence exceeds the local report size limit.")
    taskreport.save(folder / f"{event['id']}.configuration.json", text, once=True)


def _safe_fields(value):
    if isinstance(value, dict):
        return all(_safe_fields(k) and _safe_fields(v) for k, v in value.items())
    if isinstance(value, list):
        return all(_safe_fields(v) for v in value)
    return not isinstance(value, str) or configexplain.safe_text(value) == value


def replay(folder, event):
    """Return public configuration and private matching paths separately. Older runs may lack paths."""
    if not event.get("id"):
        return None, ()
    path = folder / f"{event['id']}.configuration.json"
    if path.is_symlink() or not path.is_file():
        return None, ()
    try:
        saved = read_json_file(path)
        evidence = saved["evidence"]
        data = evidence["configuration"]
        if (evidence["schema"] == "tug.configuration/1" and evidence["event"] == taskreport.identity(event)
                and saved["sha256"] == taskreport.identity(evidence)
                and data["lock"] == event.get("revision", data["lock"])):
            if (not _safe_fields(data) or not {"lock", "snapshot", "core", "repo", "platform", "items"} <= data.keys()
                    or any(key.startswith("knowledge:") for key in data["items"])):
                return None, ()
            configexplain.lines(data, "Recorded configuration")
            return data, _scope(evidence.get("paths", []))
    except (TugError, OSError, KeyError, TypeError, AttributeError, UnicodeError):
        pass
    return None, ()


def handover(address, record, history):
    """Bind the latest matching activation to the release without re-resolving history."""
    try:
        folder = taskreport.directory(address, record["task"], record["repo"])
        for stored in reversed(history):
            event = stored.record
            if event["author"].lower() != record["author"].lower():
                continue
            if records.kind_of(event) == records.HANDOVER:
                break
            if event.get("step") in (records.STARTED, records.RESUMED):
                data, files = replay(folder, event)
                if data:
                    save(folder, record, data, files)
                break
    except (TugError, OSError, UnicodeError, KeyError) as error:
        print(f"Configuration evidence unavailable ({type(error).__name__}).", file=sys.stderr)


def capture(repo, address, record, files=()):
    try:
        if not apprepo.has_layered_config(repo):
            return
        result, plan = layersync.active(repo)
        data = configexplain.snapshot(result, plan, files)
        if ((data["repo"] or "").lower() != record["repo"].lower()
                or data["revisions"].get("team") != record.get("team_repo_revision")):
            return
        save(taskreport.directory(address, record["task"], record["repo"]), record, data, files)
    except (TugError, OSError, UnicodeError, KeyError) as error:
        print(f"Configuration evidence unavailable ({type(error).__name__}).", file=sys.stderr)


def lookup(repo, args):
    from tugboat import layerinit, localtasks, recordcheck, recordhistory, recordverify, taskstart
    from tugboat.address import parse_team_repo_address

    state = None if args.local else layerinit.connected_team(repo, history=True)
    if not state:
        for event in localtasks._events(repo):
            if event["key"] == args.task and event.get("id") == args.run:
                return replay(local_folder(repo, args.task), event)
    else:
        address = parse_team_repo_address(state["team_repo"])
        task = recordhistory.task_of(address, taskstart.full_key(args.task, address, repo))
        checked = recordverify.load(address, task, read_only=True)
        for stored in checked.listing.records:
            record = stored.record
            if record["id"] == args.run and not recordcheck.findings(record):
                return replay(taskreport.directory(address, record["task"], record["repo"]), record)
    raise TugError("No matching run.")
