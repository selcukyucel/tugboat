"""On-demand bootstrap. Only an explicit proposal can send reviewed notes."""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import os
import re
import secrets
import shlex
import tempfile
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from tugboat import apprepo, brief, paths, prompts, teamcopy
from tugboat import bootstrap_coordination as coordination
from tugboat import bootstrap_findings as findings
from tugboat import bootstrap_history as ledger
from tugboat import bootstrap_model as model
from tugboat import bootstrap_refresh as refresh
from tugboat import bootstrap_review as review
from tugboat import bootstrap_source as source
from tugboat.errors import EXIT_OK, DataError, TugError
from tugboat.strict_json import canonical_json, read_json_file
from tugboat.version import installed_version

SCHEMA = "tug.bootstrap/1"
VERSION = 1
MAX_RECORD = 8 * 1024 * 1024


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


def save(path: Path, data: dict) -> None:
    raw = canonical_json(dict(schema=SCHEMA, data=data, digest=source.digest(data)))
    if len(raw) > MAX_RECORD:
        raise DataError("Bootstrap record too large. Plan a narrower path.")
    temp = None
    try:
        fd, temp = tempfile.mkstemp(dir=path.parent)
        with os.fdopen(fd, "w") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    except OSError as error:
        raise DataError("Cannot write the private Bootstrap checkpoint. Check storage permissions and free space, then resume.") from error
    finally:
        if temp is not None:
            Path(temp).unlink(missing_ok=True)


def load(path: Path) -> dict:
    if path.is_symlink() or not path.is_file():
        raise DataError("Unknown local plan or run. Check tug bootstrap status.")
    record = read_json_file(path, max_bytes=MAX_RECORD)
    if (not isinstance(record, dict) or record.get("schema") != SCHEMA or not isinstance(record.get("data"), dict)
            or record.get("digest") != source.digest(record["data"])):
        raise DataError("Damaged bootstrap record. Plan a new run.")
    return record["data"]


def private_folder(repo: Path, ctx: dict, *, create: bool = True) -> Path:
    key = source.digest(["private", ctx["checkout"], ctx["actor"]] if ctx.get("local")
                        else [ctx["team"], ctx["app"], ctx["actor"]])
    base = paths.tug_home()
    for folder in (base / "bootstrap", base / "bootstrap" / key):
        if folder.is_symlink() or folder.resolve().is_relative_to(repo.resolve()):
            raise DataError("Bootstrap needs a private directory outside the checkout.")
        if create:
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        if folder.exists() and (folder.stat().st_uid != os.getuid() or folder.stat().st_mode & 0o077):
            raise DataError("Bootstrap storage must be private to your account.")
    return folder


def identifier(value: str) -> str:
    if not re.fullmatch("[a-f0-9]{16}", value):
        raise DataError("Use the 16-character ID printed by tug bootstrap status.")
    return value


def packets(files: list[dict], ai: bool) -> list[list[dict]]:
    result = []
    for file in files:
        if ai or not result or file["module"] != result[-1][0]["module"] or len(result[-1]) >= 16:
            result.append([])
        result[-1].append(file)
    return result


def prior(folder: Path) -> list[dict]:
    return sorted((load(file) for file in folder.glob("run-*.json")), key=lambda r: r["started"], reverse=True)


def private_records(folder: Path) -> list[dict]:
    return sorted((load(path) for path in folder.glob("accepted-*.json")), key=lambda row: row["accepted"])


def comparison(folder: Path, scope: str, rows: list[dict]) -> tuple[dict | None, dict]:
    baseline = next((row for row in reversed(rows) if row["scope"] == scope), None)
    earlier = {}
    if baseline:
        try:
            run = load(folder / f"run-{identifier(baseline['run'])}.json")
            if run["id"] == baseline["run"] and run["state"] == "previewable":
                candidate = read_plan(folder, run["plan"])
                if candidate["commit"] == baseline["commit"] and candidate["scope"] == scope:
                    earlier = candidate
        except DataError:
            pass  # Another Team checkout might have accepted it.
    return baseline, earlier


def status(folder: Path, ctx: dict, detail: bool = False) -> None:
    print(f"App {ctx['app']} · {'local configuration' if ctx.get('local') else 'fetched team revision'} {ctx['revision'][:12]}.")
    records = ledger.records(ctx)
    accepted = {r["run"] for r in records}
    ledger.show(ctx, records, detail=detail)
    if ctx.get("local"):
        local = private_records(folder)
        latest = {row["scope"]: row for row in local}
        for row in local if detail else latest.values():
            print(f"Accepted privately {row['run']} · {row['scope'] or 'whole app'} · {row['accepted']}")
            print(f"  Recover the comparison with tug bootstrap preview {row['run']}.")
    print("Private attempts on this machine, newest first. Other private attempts are unknown.")
    for path in sorted(folder.glob("plan-*.json")) if not detail else ():
        item = load(path)
        print(f"Plan {item['id']} · {item['commit'][:12]} · {item['scope'] or 'whole app'}")
    for run in prior(folder):
        state = run["state"]
        if state == "running" and not busy(folder):
            state = "interrupted"
        if cancelled(folder, run):
            state = "cancelled"
        print(f"Run {run['id']} · plan {run['plan']} · {run['started']} · {state} · "
              f"{run['done']}/{run['total']} packets · {run['updated']}")
        if detail:
            for event in run.get("events", []):
                print(f"  {event['at']} · {event['kind']}")
        review.status(ctx, run)
        if run["id"] in accepted:
            print("  Scan record merged. Check the individual note comparisons above.")
        elif run["revision"] != ctx["revision"]:
            print("  Configuration changed. Plan again before using this draft.")


def reminders(repo: Path, folder: Path, ctx: dict) -> None:
    rows = private_records(folder) if ctx.get("local") else ledger.records(ctx)
    today = datetime.now(UTC).date().isoformat()
    latest = {row["scope"]: row for row in rows}
    for scope, row in latest.items():
        _, earlier = comparison(folder, scope, rows)
        path = earlier.get("input_file")
        native = ctx.get("native_dependencies")
        if not path and native is None:
            if "input_schema" in row:
                print(f"Dependency records unavailable for {scope or 'whole app'}.")
            continue
        before = earlier.get("dependencies")
        commit = source.revision(repo, "HEAD") if path else None
        declared = refresh.tracked_dependencies(repo, commit, Path(path)) if path else None
        after = refresh.combine_dependencies(declared, native)
        if before != after or refresh.unverified(after, today) or (path and declared is None):
            print(f"Dependency review needed for {scope or 'whole app'}.")
            command = ["tug", "bootstrap", "refresh", "--history", str(row["history"])]
            if scope:
                command.extend(("--path", scope))
            if earlier["model"]:
                command.extend(("--model", earlier["model"]["id"]))
            print(f"  Run {shlex.join(command)}.")


@contextlib.contextmanager
def scan_lock(folder: Path):
    fd = os.open(folder / "scan.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True


def busy(folder: Path) -> bool:
    with scan_lock(folder) as acquired:
        return not acquired


def plan_scan(repo: Path, folder: Path, ctx: dict, args: argparse.Namespace) -> None:
    if not 0 <= args.history <= 100:
        raise DataError("Select between 0 and 100 commits.")
    commit = source.revision(repo, args.commit)
    scope = source.scope_path(args.path)
    files, skipped = source.inventory(repo, commit, scope)
    guide = source.guidance(ctx)
    if args.model and not ctx["account"]:
        raise DataError("Optional models require a registered Team account and model approval. Use the default scan without --model.")
    rows = private_records(folder) if ctx.get("local") else ledger.records(ctx)
    prior_row, earlier = comparison(folder, scope, rows)
    host = None
    if args.model:
        accepted_host = earlier.get("model")
        if (getattr(args, "action", "") == "refresh" and accepted_host
                and accepted_host["id"] == args.model
                and accepted_host["name"] == model.approved_name(guide, args.model)):
            host = accepted_host
        else:
            host = model.resolve(guide, args.model)
    plan = dict(commit=commit, scope=scope, history=args.history, app=ctx["app"], team=ctx["team"], count=len(files),
                revision=ctx["revision"], actor=ctx["actor"], model=host, prompt=model.PROMPT_HASH,
                version=VERSION, tug=str(installed_version()), tree=source.digest([files, skipped]),
                total=len(packets(files, bool(host))))
    if ctx.get("local"):
        plan.update(local=True, checkout=ctx["checkout"], commit_input=args.commit,
                    exclusions=source.exclusions(repo, commit, scope))
    if not ctx.get("local"):
        plan["sequence"] = len(rows) + 1
    chosen = getattr(args, "inputs", None) or earlier.get("input_file")
    native = ctx.get("native_dependencies")
    declared = None
    if chosen:
        input_file = Path(chosen).absolute()
        plan["input_file"] = str(input_file)
        declared = refresh.tracked_dependencies(repo, commit, input_file)
        if declared is None:
            plan["input_unreadable"] = True
    if ctx.get("layered"):
        plan.update(layered=True, declared_dependencies=declared)
    if chosen or native is not None:
        plan["dependencies"] = refresh.combine_dependencies(declared, native)
    delta = plan["refresh"] = refresh.compare(repo, ctx, plan, files, guide, prior_row, earlier.get("dependencies"))
    selected = set(delta["modules"])
    count = sum(f["module"] in selected for f in files)
    key = source.digest(plan)[:16]
    plan["id"] = key
    if not args.preview:
        folder = private_folder(repo, ctx)
        save(folder / f"plan-{key}.json", plan)
    print(f"Plan {key} for {ctx['app']} at {commit} · {'configuration' if ctx.get('local') else 'team'} {ctx['revision'][:12]}")
    print(f"{len(files)} eligible files · {sum(f['size'] for f in files)} bytes · "
          f"{len({f['module'] for f in files})} module groups · {plan['total']} packets · history {args.history}")
    print(f"Excluded by metadata: {sum(skipped.values())} {dict(skipped)}. Content screening happens at start.")
    print(f"Baseline {plan.get('baseline') or 'none'} · {delta['reason']} Check {count} files. Carry forward {len(files)-count}.")
    if count < len(files):
        for name in delta["modules"]:
            print(f"  Reassess {name}")
    show_changes(plan)
    if plan.get("baseline"):
        if (folder / f"run-{plan['baseline']}.json").is_file():
            print(f"Recover the accepted comparison with tug bootstrap preview {plan['baseline']}.")
        else:
            print("This machine has only the shared status. Run tug bootstrap history.")
    if delta.get("blocked"):
        print("Restore or update the dependency inputs before starting this plan.")
    elif not count and not delta["duplicate"]:
        print("Review the changed findings and consumers before requesting a fresh scan.")
    if ctx.get("local"):
        print(f"Private storage: {folder}. Drafts and evidence stay on this machine.")
        print("No network, tracker, signing account, shared claims or publication. Connecting a Team never uploads this draft.")
        print("Optional models require separate Team approval. The default scan uses no model.")
        print("Chat discovery is separate. Use tug-bootstrap in an eligible coding host for a chat guide.")
    else:
        print("No source was sent. Confirmed scans check for remote work. Use --claim to reserve this scope.")
    if host:
        print(f"Optional local Ollama · {host['name']} at {host['digest'][:12]} · up to {count} calls. Cost unknown.")
    else:
        print("Local inspection only. No model calls.")
    for run in prior(folder):
        if run["plan"] == key:
            print(f"Previous attempt {run['id']} · {run['state']}. Check tug bootstrap status.")
    if args.preview:
        mode = "with --save" if args.action == "refresh" else "without --preview"
        print(f"Preview only. No plan or storage was created. Run the same command {mode} to save the plan.")
    elif not delta.get("blocked") and delta["duplicate"]:
        print(f"Use the accepted result. To repeat the entire scope, run tug bootstrap start {key} --repeat.")
    elif not delta.get("blocked"):
        print(f"Run tug bootstrap start {key} in Terminal." if count else
              f"For a fresh scan, run tug bootstrap start {key} --repeat in Terminal.")


def show_changes(plan: dict) -> None:
    delta = plan.get("refresh", {})
    moved = {old for old, new in delta.get("moved", [])}
    for old, new in delta.get("moved", []):
        print(f"  Moved {old} to {new}. Review earlier citations.")
    for path in delta.get("removed", []):
        if path not in moved:
            print(f"  Removed {path}. Review earlier citations.")
    for item in delta.get("impacts", []):
        print(f"  Finding {item['finding']} · {' / '.join(item['reasons'])}")
        for consumer in item["consumers"]:
            print(f"    Review {consumer}")
    if "input_file" in plan and (plan.get("dependencies") is None or plan.get("input_unreadable")):
        print("The private dependency file is missing, unreadable or invalid.")


def cancelled(folder: Path, run: dict) -> bool:
    return (folder / (run["id"] + ".cancel")).exists()


def checkpoint(folder: Path, run: dict, state: str) -> None:
    events = run.get("events")
    if events is not None and state != run["state"]:
        kind = {"running": "resumed", "previewable": "completed"}.get(state, state)
        events.append(dict(kind=kind, at=now().replace("+00:00", "Z")))
    run.update(state=state, updated=now())
    save(folder / f"run-{run['id']}.json", run)


def packet_path(folder: Path, run: dict, i: int) -> Path:
    return folder / f"{run['id']}-{i}.packet"


def verify(ctx: dict, plan: dict, *, completed: bool = False) -> None:
    repo = Path(ctx["checkout"])
    if plan.get("local") or ctx.get("local"):
        if not ctx.get("local") or not plan.get("local"):
            raise DataError("Private and shared runs are separate. Create a new plan.")
        current = source.context(repo, allow_layered=bool(plan.get("layered")))
        if (not current.get("local") or any(plan.get(k) != current.get(k)
                for k in ("checkout", "revision", "actor", "layered"))
                or plan["exclusions"] != source.exclusions(repo, plan["commit"], plan["scope"])
                or plan["version"] != VERSION or plan["prompt"] != model.PROMPT_HASH
                or plan["tug"] != str(installed_version())
                or source.revision(repo, plan["commit_input"]) != plan["commit"]):
            raise DataError("Checkout, revision, configuration or analyser inputs changed. Run tug bootstrap refresh again.")
    elif (plan["revision"] != teamcopy.approved_revision(ctx["clone"]) or plan["version"] != VERSION
            or plan["prompt"] != model.PROMPT_HASH or (not completed and plan["tug"] != str(installed_version()))
            or any(plan[k] != ctx[k] for k in ("team", "app", "actor"))):
        raise DataError("Team, account or analyser inputs changed. Create a new plan.")
    refresh.verify_dependencies(repo, plan)


def inspect_packet(repo: Path, ctx: dict, plan: dict, files: list[dict], guide: dict) -> list[dict]:
    result = []
    for item in files:
        text, reason = source.source(repo, item["blob"])
        row = dict(item, rows=[], reason=reason)
        result.append(row)
        if reason:
            continue
        rows = findings.inspect(item["path"], text)
        if len(rows) > findings.MAX_SIGNALS:
            row["reason"] = "signal limit"
            continue
        row["rows"] = rows
        row["imports"] = findings.dependencies(text)
        if plan["model"]:
            if len(text.encode()) > model.MAX_PACKET:
                row["model_skipped"] = True
                continue
            lines = model.packet(text)
            if not lines or len(canonical_json(lines)) > model.MAX_PACKET:
                row["model_skipped"] = True
                continue
            verify(ctx, plan)
            if (brief.signing_account(ctx["address"]) != ctx["account"]
                    or model.resolve(guide, plan["model"]["id"]) != plan["model"]):
                raise DataError("Account or local model changed. Plan again.")
            extra, row["audit"] = model.review(plan["model"], lines)
            if model.resolve(guide, plan["model"]["id"]) != plan["model"]:
                raise DataError("Local model changed during analysis. Discarding the response.")
            for finding in extra:
                finding["model"] = True
                if not any(r.get("case") == finding.get("case") and r.get("variant") == finding.get("variant")
                           and r["line"] == finding["line"] for r in rows):
                    rows.append(finding)
    return result


def read_packets(folder: Path, run: dict) -> list[dict]:
    files = []
    for i in range(run["done"]):
        packet = load(packet_path(folder, run, i))
        if packet["run"] != run["id"] or packet["index"] != i or packet["plan"] != run["plan"]:
            raise DataError("A local packet belongs to another run.")
        files.extend(packet["files"])
    return files


def previous_markers(folder: Path, plan: dict) -> dict:
    """Retain only private style signals from the accepted run. Never restore choices."""
    if not plan.get("baseline"):
        return {}
    key = identifier(plan["baseline"])
    try:
        old = load(folder / f"run-{key}.json")
        if old["id"] != key or old["state"] != "previewable" or old["actor"] != plan["actor"]:
            return {}
        return {(file["path"], file["blob"]): file.get("markers", [
            (r["case"], r["variant"]) for r in file["rows"] if "variant" in r
        ]) for file in read_packets(folder, old)}
    except DataError:
        return {}


def read_plan(folder: Path, key: str) -> dict:
    plan = load(folder / f"plan-{identifier(key)}.json")
    if plan["id"] != key or source.digest({k:v for k,v in plan.items() if k != "id"})[:16] != key:
        raise DataError("Local plan identity mismatch.")
    return plan


def execute(repo: Path, ctx: dict, folder: Path, args: argparse.Namespace) -> None:
    if ctx.get("local") and args.claim:
        raise DataError("Private scans cannot create shared claims. Run without --claim.")
    if args.limit is not None and args.limit < 1:
        raise DataError("The packet limit must be positive.")
    key = identifier(args.id)
    run = None
    if args.action == "resume":
        run = load(folder / f"run-{key}.json")
        if run["state"] in ("previewable", "cancelled") or cancelled(folder, run):
            raise DataError("This attempt is finished or cancelled. Preview it or plan a separate run.")
        key = identifier(run["plan"])
    plan = read_plan(folder, key)
    verify(ctx, plan)
    delta = plan.get("refresh")
    rows = private_records(folder) if ctx.get("local") else ledger.records(ctx)
    baseline = next((row["run"] for row in reversed(rows) if row["scope"] == plan["scope"]), None)
    if delta and (baseline != plan.get("baseline")
                  or (not ctx.get("local") and plan.get("sequence") != len(rows) + 1)):
        raise DataError("The accepted baseline changed. Run tug bootstrap refresh again.")
    repeat = run.get("repeat", False) if run else args.repeat
    if delta and delta["duplicate"] and not repeat:
        print(f"Accepted run {plan['baseline']} covers these inputs. To repeat, run tug bootstrap start {key} --repeat.")
        return
    if not run:
        for old in prior(folder):
            if old["state"] not in ("previewable", "cancelled") and not cancelled(folder, old):
                raise DataError(f"An unfinished attempt exists. Resume or cancel {old['id']} first.")
            if old["plan"] == key and not args.repeat:
                print(f"Existing attempt {old['id']}. To repeat deliberately, run tug bootstrap start {key} --repeat.")
                return
    files, skipped = source.inventory(repo, plan["commit"], plan["scope"])
    if source.digest([files, skipped]) != plan["tree"]:
        raise DataError("Snapshot inputs changed. Make a new plan.")
    batches = packets(files, bool(plan["model"]))
    guide = source.guidance(ctx)
    if plan.get("window") and ledger.window(repo, plan) != plan["window"]:
        raise DataError("Source history changed. Make a new plan.")
    selected = set(delta["modules"]) if delta and not repeat else set(refresh.modules(files))
    if not selected:
        print("No affected source modules to scan. Review the listed consumers or use --repeat for a fresh scan.")
        return
    print(f"Reassess {sum(f['module'] in selected for f in files)} files across {len(selected)} modules.")
    print(f"Inspect {ctx['app']} · {plan['commit']} · {plan['scope'] or 'whole app'} · "
          f"{len(files)} files · up to {args.limit or len(batches)} packets · {plan['history']} history commits.")
    host = plan["model"]
    if host:
        if model.resolve(guide, host["id"]) != host:
            raise DataError("Local model changed. Plan again.")
        print(f"Screened source goes to local Ollama at 127.0.0.1:11434 · {host['name']} · {host['digest']}.")
        print("Confirm only if this service is trusted, isolated and allowed for this source. Cost unknown.")
    else:
        print("Local Git analysis only. No model calls.")
    if ctx.get("local"):
        print("Evidence stays in private storage. No network or shared claims will be used.")
    else:
        print("Tugboat will check team branch names for concurrent scans and proposals.")
    if args.claim:
        print("This creates a temporary team branch with your Git identity and a scope hash. Tugboat removes it on exit.")
    if not prompts.interactive():
        raise DataError("A maintainer must confirm bootstrap in Terminal.")
    if not prompts.confirm("Are you authorised to analyse this snapshot with these settings?"):
        print("No analysis started.")
        return
    verify(ctx, plan)
    with contextlib.nullcontext() if ctx.get("local") else coordination.coordinate(ctx, plan, args.claim, repeat):
        analyse(repo, folder, ctx, plan, run, batches, guide, skipped, selected, repeat, args.limit)


def analyse(repo: Path, folder: Path, ctx: dict, plan: dict, run: dict | None, batches: list,
            guide: dict, skipped: Counter, selected: set[str], repeat: bool, limit: int | None) -> None:
    key = plan["id"]
    if not run:
        started = now()
        run = dict(id=secrets.token_hex(8), plan=key, revision=ctx["revision"], actor=ctx["actor"],
                   started=started, total=len(batches), done=0, skipped=skipped, state="running", answers={}, attempts=0,
                   repeat=repeat, events=[dict(kind="started", at=started.replace("+00:00", "Z"))])
    elif run["state"] == "running":
        checkpoint(folder, run, "interrupted")
    run["attempts"] += 1
    start = run["done"]
    print(f"Run {run['id']}", flush=True)
    checkpoint(folder, run, "running")
    try:
        read_packets(folder, run)
        reuse = any(batch[0]["module"] not in selected for batch in batches)
        markers = previous_markers(folder, plan) if reuse else {}
        for index in range(start, len(batches)):
            if cancelled(folder, run):
                break
            if limit and index-start >= limit:
                checkpoint(folder, run, "paused")
                print(f"Paused. Run tug bootstrap resume {run['id']}.")
                return
            if ctx.get("local"):
                verify(ctx, plan)
            batch = batches[index]
            path = packet_path(folder, run, index)
            if path.exists():
                saved = load(path)
                if (saved["run"], saved["plan"], saved["index"], saved["input"]) != (run["id"], key, index, source.digest(batch)):
                    raise DataError("Conflicting packet checkpoint.")
            else:
                if batch[0]["module"] in selected:
                    rows = inspect_packet(repo, ctx, plan, batch, guide)
                else:
                    rows = [dict(f, rows=[], reason="carried forward", carried=True,
                                 markers=markers.get((f["path"], f["blob"]), [])) for f in batch]
                verify(ctx, plan)
                if cancelled(folder, run):
                    break
                save(path, dict(run=run["id"], plan=key, index=index, input=source.digest(batch), files=rows))
            run["done"] = index+1
            checkpoint(folder, run, "running")
            print(f"{run['done']}/{len(batches)} · {batch[0]['module']}", flush=True)
        if not cancelled(folder, run):
            history = findings.history(repo, plan, read_packets(folder, run))
            verify(ctx, plan)
            if not cancelled(folder, run):
                save(folder / (run["id"]+".history"), history)
                checkpoint(folder, run, "previewable")
                print(f"Draft only. Run tug bootstrap preview {run['id']}.")
                return
        checkpoint(folder, run, "cancelled")
        print("Cancelled. No guidance changed.")
    except KeyboardInterrupt:
        checkpoint(folder, run, "paused")
        print(f"Paused. Run tug bootstrap resume {run['id']}.")
        raise
    except (TugError, OSError):
        checkpoint(folder, run, "failed")
        print(f"Packet incomplete. Check the problem before running tug bootstrap resume {run['id']}.")
        raise


OPTIONS = [
    ("new", "Use one approach for new work only"),
    ("trigger", "Migrate on a specified trigger"),
    ("both", "Keep both under different conditions"),
    ("pilot", "Experiment only"),
    ("other", "Another approach"),
    ("unknown", "Undecided"),
]


def clarify(folder: Path, run: dict, groups: list[dict]) -> None:
    if not prompts.interactive() or run["state"] != "previewable":
        raise DataError("Clarify a completed local preview in Terminal.")
    for group in groups:
        key = group["key"]
        if (not group["mixed"] or run["answers"].get(key, {}).get("choice", "unknown") != "unknown"
                or group["category"] in ("migration", "new work", "coexistence", "experiment")):
            continue
        print(f"{group['module']} · {group['case']} · {', '.join(group['variants'])} · {group['category']}")
        print("Local draft only. A team decision or required rule still applies.")
        choice = prompts.one("When should each approach apply?", OPTIONS, default="unknown")
        answer = dict(choice=choice, at=now())
        if choice != "unknown":
            if choice in ("new", "trigger", "pilot"):
                answer["target"] = prompts.one("Which approach?", [(v, v) for v in group["variants"]])

            def check(text: str) -> None:
                if not model.wording(text):
                    raise DataError("Use plain wording without code or sensitive details, up to 240 characters.")

            answer["scope"] = prompts.text("State the scope, trigger or exceptions", check=check)
        run["answers"][key] = answer
        checkpoint(folder, run, run["state"])
    print("Local clarification complete. No policy changed.")


def show_group(group: dict, answer: dict | None) -> None:
    choice = answer["choice"] if answer else "unknown"
    local = choice != "unknown"
    category = group["category"]
    if local and category == "unresolved":
        category = "local clarification awaiting review"
    print(f"\n{group['module']} · {group['case']} · {category} · {group['comparison']}")
    print("  Observed markers: " + ", ".join(f"{v} ({n})" for v, n in group["counts"].items()))
    other = sorted(set(group["variants"]) - group["counts"].keys())
    if other:
        print("  Other modules or previous unchanged files · " + ", ".join(other))
    if group["refs"]:
        print("  Team guidance: " + ", ".join(group["refs"]))
    if group["trend"]:
        print(f"  History only: {group['trend']}.")
    first = {}
    for event in group["events"]:
        for variant in event["after"]:
            first.setdefault(variant, event["commit"][:12])
        before = ", ".join(event["before"]) or "first seen in window"
        print(f"  {event['commit'][:12]} {event['path']} · {before} → {', '.join(event['after'])}")
    if len(first) > 1:
        print("  First observed in this window: " + ", ".join(f"{v} at {commit}" for v, commit in first.items()))
    if not group["mixed"]:
        return
    print("  Across scopes: " + ", ".join(group["variants"]))
    print("  Applies here: " + ", ".join(group["paths"]))
    target = group["target"]
    if local:
        print(f"  Proposed locally · {dict(OPTIONS)[choice]} · {answer['scope']}")
    if group["category"] in ("conflicting guidance", "incomplete guidance", "review scope"):
        print("  Hold the recommendation until the team resolves the scope. Local answers cannot override a decision.")
    elif target:
        print(f"  Team direction: {target}. Check the referenced scope before using it for new work.")
    elif choice == "new":
        print(f"  New work: use {answer['target']} within the proposed scope only.")
    elif choice == "trigger":
        print(f"  Convert to {answer['target']} only when the proposed trigger applies.")
    elif choice == "pilot":
        print(f"  Keep {answer['target']} inside the pilot. Do not extend it to other work.")
    elif choice == "both":
        print("  Keep both approaches. Check the stated conditions for each change.")
    else:
        print("  New work: no single default inferred. Check applicable decisions and exceptions.")
    print("  Maintenance: preserve behaviour and interfaces unless the applicable decision requires conversion.")
    print("  Conversion: verify the trigger, callers and regression tests before changing an existing implementation.")
    if len(group["counts"]) > 1:
        print("  Possible trap: mixing variants can change behaviour at their boundary. Test both entry points.")


def preview(folder: Path, ctx: dict, run: dict, ask: bool) -> None:
    plan = read_plan(folder, run["plan"])
    stale = plan["revision"] != ctx["revision"]
    if ctx.get("local") or "input_file" in plan:
        try:
            verify(ctx, plan, completed=True)
            if not ctx.get("local"):
                repo = Path(ctx["checkout"])
                refresh.verify_dependencies(repo, plan, revision=source.revision(repo, "HEAD"))
        except TugError:
            stale = True
    if ask and (stale or cancelled(folder, run)):
        raise DataError("Cannot clarify a cancelled or stale run.")
    files = read_packets(folder, run)
    guide = source.guidance(ctx)
    history = (load(folder / (run["id"]+".history")) if run["state"] == "previewable"
               else dict(events=[], complete=False, commits=0, reason="unfinished"))
    groups = findings.groups(files, history, guide)
    if ask:
        clarify(folder, run, groups)
        return
    reasons = Counter(run["skipped"])
    reasons.update(f["reason"] for f in files if f["reason"] and not f.get("carried"))
    carried = sum(bool(f.get("carried")) for f in files)
    analysed = sum(not f["reason"] for f in files)
    failed = int(run["state"] == "failed" and run["done"] < run["total"])
    partial = (run["state"] != "previewable" or bool(plan["scope"]) or bool(reasons)
               or any(f.get("model_skipped") for f in files))
    print(f"Private {'partial ' if partial else ''}draft {run['id']} · {ctx['app']} · {plan['commit']}")
    print(f"{'Configuration' if ctx.get('local') else 'Team'} {ctx['revision']} · {run['started']} · {run['state']} · private scan")
    if plan.get("baseline"):
        print(f"Compared with {plan['baseline']} · {carried} files carried forward.")
        if carried:
            print("Only reassessed modules have current findings. Check earlier guidance before retiring an approach.")
        for path in plan["refresh"]["removed"]:
            print(f"Removed {path}. Check earlier guidance before retiring the note.")
    if stale:
        print("Stale draft. Inputs changed. Run tug bootstrap plan again before using this evidence.")
    if guide["problems"]:
        print("Some team guidance could not be checked. Resolve team file problems before review.")
    remaining = plan["count"] - len(files)
    print(f"Analysed {analysed} files. Excluded {sum(reasons.values())} {dict(reasons)}.")
    print(f"Files awaiting a result: {remaining}. Failed packets {failed}. Unprocessed packets {run['total']-run['done']-failed}.")
    print(f"History: {history['commits']} commits · {history['reason']}. Dates and frequency do not select policy.")
    show_changes(plan)
    if plan["model"]:
        usage = Counter()
        for file in files:
            usage.update(file.get("audit", {}).get("usage", {}))
        if usage:
            print(f"Recorded model tokens · {usage['prompt_eval_count']} input · {usage['eval_count']} output.")
        print(f"Local model {plan['model']['name']} · {sum('audit' in f for f in files)} reviewed files · "
              f"{sum(bool(f.get('model_skipped')) for f in files)} outside packet limits.")
    print("\nModule map and evidence (directory groups are estimates)")
    modules = {}
    for file in files:
        modules.setdefault(file["module"], set()).update(file.get("imports", []))
    for name, imports in modules.items():
        print(f"  {name} · observed imports: {', '.join(sorted(imports)) or 'none detected'}")
    for file in files:
        path = file["path"]
        print(f"{file['module']} · {path} · {file['reason'] or file['blob']}")
        for note in guide["notes"]:
            if findings.applies(note, path) and note["title"].isprintable() and not source.sensitive(note["title"]):
                print(f"  Existing note: {note['title']} (verified {note['last_verified']}). Compare before review.")
        for decision in guide["decisions"]:
            if findings.applies(decision, path):
                print(f"  Accepted decision: {decision['id']}.")
        for row in file["rows"]:
            last = row.get("end", row["line"])
            tag = source.digest([file["blob"], path, row["line"], last])[:12]
            print(f"  {tag} L{row['line']}-{last} · {row.get('title') or row['case']+' / '+row['variant']}")
            if "risk" in row:
                print(f"    {findings.compare(guide, path, row['title'])} · {row['observation']} · {row['interpretation']}")
                print(f"    Hypothesis: {row['risk']} Safer action: {row['action']} Verify: {row['check']}")
    for group in groups:
        show_group(group, None if stale else run["answers"].get(group["key"]))
    if run["state"] == "previewable" and not stale and any(g["mixed"]
            and run["answers"].get(g["key"], {}).get("choice", "unknown") == "unknown"
            and g["category"] not in ("migration", "new work", "coexistence", "experiment") for g in groups):
        print(f"\nOpen questions remain. Run tug bootstrap clarify {run['id']}.")
    print("Review citations and scope. No team notes, rules or app files were changed.")
    if ctx.get("local"):
        print("Private evidence only. Inspect citations before separate layer authoring. This draft cannot enter Team publication.")
    elif run["state"] == "previewable" and not stale:
        print(f"Run tug bootstrap review {run['id']} --list to see candidate notes.")


def identify(repo: Path, *, allow_layered: bool = False) -> dict:
    """The approved inputs and the account that owns private runs here."""
    ctx = source.context(repo, allow_layered=allow_layered)
    if not ctx.get("local"):
        ctx["account"] = brief.signing_account(ctx["address"])
        ctx["actor"] = ctx["account"] or f"local-{os.getuid()}"
    return ctx


def completed(repo: Path, ctx: dict, folder: Path, key: str) -> tuple[dict, dict, list[dict], dict]:
    """The plan, attempt, files and history of a finished run whose source has not changed."""
    key = identifier(key)
    attempt = load(folder / f"run-{key}.json")
    plan = read_plan(folder, attempt["plan"])
    verify(ctx, plan, completed=True)
    if (attempt["id"] != key or attempt["state"] != "previewable" or cancelled(folder, attempt)
            or attempt["done"] != plan["total"] or attempt["total"] != plan["total"]
            or any(attempt[k] != plan[k] for k in ("actor", "revision"))):
        raise DataError("This needs a completed run for this account and configuration revision.")
    files = read_packets(folder, attempt)
    review.verify_sources(repo, plan, files)
    return plan, attempt, files, load(folder / (key + ".history"))


def accept_private(repo: Path, ctx: dict, folder: Path, key: str) -> None:
    plan, attempt, files, _ = completed(repo, ctx, folder, key)
    current = folder / f"accepted-{attempt['id']}.json"
    if current.is_file():
        print(f"Run {key} is already accepted privately.")
        return
    previous, _ = comparison(folder, plan["scope"], private_records(folder))
    if (previous["run"] if previous else None) != plan.get("baseline"):
        raise DataError("The accepted baseline changed. Make a new refresh plan.")
    if not prompts.interactive() or not prompts.confirm(f"Use {key} as the private comparison for this scope?"):
        raise DataError("Confirm the private baseline in Terminal.")
    verify(ctx, plan, completed=True)
    review.verify_sources(repo, plan, files)
    guide = source.guidance(ctx)
    coverage = {file["path"]: source.digest(refresh.coverage(guide, file["path"])) for file in files}
    save(current, ledger.private_record(repo, plan, attempt, files, coverage, now()))
    print(f"Accepted privately {key}. Run tug bootstrap refresh to check for changes.")


def run(args: argparse.Namespace) -> int:
    action = args.action
    if action == "interview":  # works before there is a checkout
        from tugboat import interview
        return interview.run(args)
    if action == "promote":
        from tugboat import bootstrap_promote
        return bootstrap_promote.run(args)
    if action == "team":
        from tugboat import bootstrap_team
        return bootstrap_team.run(args)
    if action == "organisation":
        from tugboat import organisation_bootstrap
        return organisation_bootstrap.run(args)
    repo = apprepo.find_app_repo(".")
    if action == "import":
        from tugboat import bootstrap_import
        return bootstrap_import.run(repo, args)
    if action == "classify":
        from tugboat import bootstrap_classify
        return bootstrap_classify.run(repo, args)
    if action == "report":
        from tugboat import assessment
        return assessment.run(repo, args)
    if action == "gaps":
        from tugboat import gaps
        return gaps.run(repo, args)
    if action == "apply-review":
        from tugboat import assessment_review
        return assessment_review.run(repo, args)
    ctx = identify(repo, allow_layered=action != "plan")
    if ctx.get("local") and (action in ("review", "propose", "export") or (action == "history" and args.remote)):
        raise DataError("Private drafts cannot use Team review, export, remote history or publication. Inspect them with tug bootstrap preview.")
    if action == "accept" and not ctx.get("local"):
        raise DataError("Use tug bootstrap propose RUN --baseline-only for Team acceptance.")
    folder = private_folder(repo, ctx, create=action not in ("plan", "refresh"))
    if not ctx["current"] and action in ("plan", "refresh", "start", "resume", "clarify", "review", "propose", "export"):
        raise DataError("Run tug sync before analysing against a changed team revision.")
    if action in ("status", "history"):
        status(folder, ctx, action == "history")
        if getattr(args, "reminders", False):
            reminders(repo, folder, ctx)
        if action == "history" and args.remote:
            coordination.show_reviews(ctx)
    elif action in ("plan", "refresh"):
        plan_scan(repo, folder, ctx, args)
        if action == "plan":
            from tugboat import interview
            interview.notice(repo)
    elif action == "export":
        from tugboat import bootstrap_proposals
        bootstrap_proposals.export(repo, ctx, folder, args)
    elif action in ("cancel", "preview"):
        key = identifier(args.id)
        attempt = load(folder / f"run-{key}.json")
        if action == "preview":
            preview(folder, ctx, attempt, False)
        elif attempt["state"] == "previewable":
            raise DataError("This attempt has finished. Use discard to delete its local draft.")
        elif not prompts.interactive():
            raise DataError("Cancel from Terminal.")
        elif prompts.confirm(f"Cancel {key} and refuse further packets?"):
            save(folder / (key+".cancel"), dict(at=now()))
            if not busy(folder):
                checkpoint(folder, attempt, "cancelled")
            print("Cancellation recorded. An active request may finish. Its result will be ignored.")
    else:
        with scan_lock(folder) as locked:
            if not locked:
                raise DataError("A local bootstrap is active. Check tug bootstrap status.")
            if action in ("start", "resume"):
                execute(repo, ctx, folder, args)
            elif action == "accept":
                accept_private(repo, ctx, folder, args.id)
            else:
                key = identifier(args.id)
                path = folder / f"run-{key}.json"
                attempt = load(path)
                if attempt["id"] != key:
                    raise DataError("Local run identity mismatch.")
                if action in ("review", "propose"):
                    plan = read_plan(folder, attempt["plan"])
                    verify(ctx, plan, completed=True)
                    if (attempt["state"] != "previewable" or cancelled(folder, attempt)
                            or attempt["done"] != plan["total"] or attempt["total"] != plan["total"]
                            or any(attempt[k] != plan[k] for k in ("actor", "revision"))):
                        raise DataError("Review requires a completed run for this account and team revision.")
                    review.process(repo, ctx, plan, attempt, read_packets(folder, attempt),
                                   load(folder / (key+".history")), args,
                                   lambda: checkpoint(folder, attempt, "previewable"))
                elif action == "clarify":
                    preview(folder, ctx, attempt, True)
                elif action == "discard" and (folder / f"accepted-{key}.json").exists():
                    raise DataError("Keep this accepted run for future comparisons.")
                elif action == "discard" and prompts.interactive() and prompts.confirm(f"Delete local attempt {key}?"):
                    for packet in folder.glob(key+"-*.packet"):
                        packet.unlink()
                    for suffix in (".cancel", ".history"):
                        (folder / (key+suffix)).unlink(missing_ok=True)
                    path.unlink()
                    print("Local attempt deleted.")
    return EXIT_OK
