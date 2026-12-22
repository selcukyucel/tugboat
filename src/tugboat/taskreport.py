"""Offline task pages derived from checked records and local-only review observations."""

from __future__ import annotations

import hashlib
import os
import re
import sys
import tempfile
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from tugboat import paths, recordcheck, records, recordverify, reportpage, secretscan, sync, taskusage
from tugboat.address import TeamRepoAddress
from tugboat.errors import DataError, TugError
from tugboat.reportpage import Facts, Heading, Table, Text
from tugboat.strict_json import canonical_json, pretty_json, read_json_file

UNKNOWN = "Unavailable"
SCHEMA = "tug.review-observation/1"


def root(address: TeamRepoAddress) -> Path:
    folder = paths.tug_home()
    for component in ("task-reports", address.host, address.owner, address.name):
        folder /= component
        if folder.is_symlink():
            raise TugError("The local report folder contains a symbolic link.")
    return folder


def identity(value: object) -> str:
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


def directory(address, task, app):
    folder = root(address) / identity(task) / identity(app.lower())
    if folder.parent.is_symlink() or folder.is_symlink():
        raise TugError("The local task folder contains a symbolic link.")
    return folder


def save(path, text, *, once=False):
    parent = paths.tug_home()
    for part in path.parent.relative_to(parent).parts:
        parent /= part
        if parent.is_symlink():
            raise TugError("The local report folder contains a symbolic link.")
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=parent, mode="w", encoding="utf-8", delete=False) as temporary:
        try:
            temporary.write(text)
            temporary.close()
            if once:
                try:
                    os.link(temporary.name, path)
                except FileExistsError as error:
                    raise TugError("This run already has usage data.") from error
            else:
                os.replace(temporary.name, path)
        finally:
            Path(temporary.name).unlink(missing_ok=True)
    return path


def clean(value):
    text = str(value) if value is not None else UNKNOWN
    return "[redacted]" if secretscan.find(text) or secretscan.looks_like_transcript(text) else text


def observe(address, report, pending, reviewed):
    """Keep supplied scope separate from coverage claimed in the review."""
    from tugboat.analysis import LIMIT_MINUTES

    if not pending or pending.get("task") != report["task"]:
        return
    files = pending["files"]
    covered = set(reviewed or ())
    claimed = sorted(covered) if reviewed is not None else None
    reason = report.get("reason")
    if not reason and report["findings"]:
        reason = f"{len(report['findings'])} findings"
    elif not reason and report["status"] == records.PASSED:
        reason = "Review checks passed."
    detail = {
        "schema": SCHEMA, "run": report["id"], "base": pending["base"],
        "preparation": pending.get("preparation_id"),
        "inputs": pending.get("review_inputs"),
        "plan": [clean(line) for line in pending.get("review_plan", [])],
        "candidate": pending["commit"], "started": pending["started_at"],
        "host": pending.get("review_surface"), "definition": pending.get("reviewer_digest"),
        "scope": [clean(path) for path in files],
        "reported": [clean(path) for path in claimed] if claimed is not None else None,
        "gaps": [clean(path) for path in files if path not in covered] if claimed is not None else None,
        "rules": [[clean(field) for field in row] for row in pending.get("decisions", [])],
        "previous": pending.get("previous_report"),
        "stale": [clean(reason) for reason in pending.get("stale_reasons", [])],
        "decision": {
            "expected": f"Complete review of every changed file within {LIMIT_MINUTES} minutes, unchanged candidate and no findings.",
            "observed": report["status"], "evidence": report["id"],
            "reason": reason or UNKNOWN,
        },
    }
    folder = directory(address, report["task"], report["repo"])
    if any(clean(text) != text for _, text in records.text_fields(detail)):
        raise DataError("Unsafe observation metadata.")
    save(folder / (report["id"] + ".json"), pretty_json(detail), once=True)


def observation(folder, run):
    file = folder / (run + ".json")
    if file.is_symlink() or not file.is_file():
        return {}
    try:
        data = read_json_file(file)
    except DataError:
        return {}
    if not isinstance(data, dict) or data.get("schema") != SCHEMA or data.get("run") != run:
        return {}
    if any(clean(text) != text for _, text in records.text_fields(data)):
        return {}
    if not {"started", "base", "candidate", "definition"}.issubset(data):
        return {}
    decision = data.get("decision")
    if not isinstance(decision, dict) or not {"expected", "observed", "reason"}.issubset(decision):
        return {}
    for name in ("scope", "reported", "gaps", "stale", "plan"):
        value = data.get(name)
        if value is not None and (not isinstance(value, list) or any(not isinstance(item, str) for item in value)):
            return {}
    rules = data.get("rules", [])
    if not isinstance(rules, list) or any(not isinstance(row, list) or len(row) != 5 or
                                          any(not isinstance(field, str) for field in row) for row in rules):
        return {}
    return data


def _stage(record):
    return record.get("report") or record.get("step") or records.kind_of(record)


def _details(record, detail):
    stage = _stage(record)
    if record.get("report") in (records.ANALYSIS, records.CHECKS, records.ACCEPTANCE, records.QA_PACK):
        yield from reportpage._body(record)
    if stage == records.ANALYSIS:
        if not detail:
            yield Text("Review scope, definition and validation details unavailable for this record.")
        else:
            for line in detail.get("plan") or []:
                yield Text(line)
            if detail.get("previous"):
                yield Text(f"Prior evidence {clean(detail['previous'])}. " + " ".join(detail.get("stale", [])))
            if detail.get("rules"):
                yield Table(("Rule", "Expected", "Observed", "Verdict", "Reason"), tuple(tuple(row) for row in detail["rules"]))
            decision = detail["decision"]
            rows = [("Preparation ID", detail.get("preparation")), ("Prepared at", detail["started"]), ("Base", detail["base"]),
                    ("Prepared candidate", detail["candidate"]), ("Reviewer definition", detail["definition"]),
                    ("Expected", decision["expected"]), ("Observed", decision["observed"]), ("Reason", decision["reason"])]
            for label, name in (("Supplied files", "scope"), ("Self-reported coverage", "reported"), ("Coverage gaps", "gaps")):
                value = detail.get(name)
                rows.append((label, UNKNOWN if value is None else ", ".join(value) or "None"))
            yield Facts(tuple((label, clean(value)) for label, value in rows))
        yield Text("This code analysis alone cannot verify independent execution, file reads, tool calls or security review.")
    if stage == records.CHECKS:
        yield Text("Suite coverage unknown. Only the listed check outcomes are recorded.")
    if record.get("results"):
        yield Table(("Result", "Status", "Evidence"), tuple((r["name"], r["status"], r.get("report") or UNKNOWN) for r in record["results"]))
    if stage == records.CHECKPOINT:
        yield Text(clean(record["state"].get("pending_choice")))
    if stage == records.CHOICE_MADE:
        yield Text("Developer choice — " + clean(record["choice"]["selected"]) + " " + clean(record["choice"].get("detail") or ""))
    from tugboat.configexplain import safe_text

    for field in ("next_action", "next_steps", "reason"):
        if record.get(field) and not record.get("report"):
            yield Text(field.replace("_", " ").capitalize() + " — " + safe_text(record[field]))


def _reviews(address, record):
    from tugboat import checkpoint, delegation

    try:
        reviews = delegation.historical_reviews(address, record)
    except (TugError, OSError, KeyError, TypeError):
        yield Text("Security receipt unavailable or invalid. Independent acceptance verification is also unverified.")
        return
    if not reviews:
        return
    yield Heading(3, "Original review runs")
    for line in reviews.lines:
        yield Text(clean(line))
    yield Heading(3, "Independent acceptance verification")
    for line in reviews.acceptance.lines:
        yield Text(clean(line))
    result = reviews.security
    if not result:
        return
    yield Heading(3, "Independent security review")
    for line in result.lines:
        yield Text(clean(line))
    for number, finding in enumerate(result.findings, 1):
        location = finding["path"] + (f":{finding['line']}" if finding["line"] else "")
        yield Heading(4, f"Security finding {number} · {finding['severity']} · {clean(finding['title'])}")
        yield Facts((("Finding ID", checkpoint.finding_id(finding)), ("Rule", clean(finding["rule"])), ("Location", clean(location)),
                     ("Detail", clean(finding["detail"])), ("Evidence", clean(finding["evidence"]))))


def page(folder, items, run=None, *, address=None, current=None):
    from tugboat import configevidence, configexplain

    title = f"{items[0]['task']['key']} · {items[0]['repo']}"
    attempts = Counter()
    blocks = []
    stages = set()
    costs = taskusage.Costs()
    for item in items:
        stage = _stage(item)
        attempts[stage] += 1
        if run and item["id"] != run:
            continue
        stages.add(stage)
        detail = observation(folder, item["id"]) if stage == records.ANALYSIS else {}
        blocks.append(Heading(2, f"{stage} · {attempts[stage]} · {item['at']}"))
        recorded, scope = configevidence.replay(folder, item)
        blocks.extend(configexplain.blocks(recorded))
        restrictions = current(scope) if current else None
        if restrictions and (restrictions["repo"] or "").lower() != item["repo"].lower():
            restrictions = None
        blocks.extend(configexplain.blocks(restrictions, "Current restrictions"))
        rows = [("Record ID", item["id"]), ("Candidate", item.get("commit")), ("Team revision", item.get("team_repo_revision")),
                ("Author", item.get("author")), ("Host", item.get("surface") or detail.get("host")),
                ("Session", item.get("session")), ("Tugboat", item.get("tool_version"))]
        blocks.append(Facts(tuple((label, clean(value)) for label, value in rows)))
        if stage in (records.STARTED, records.RESUMED, records.CHECKS, records.ANALYSIS, records.ACCEPTANCE, records.QA_PACK, records.CHECKPOINT, records.CHOICE_MADE):
            from tugboat import prompthistory

            snapshot = prompthistory.replay(folder, item)
            if snapshot is None:
                blocks.append(Text("Prompt manifest unavailable or invalid. Historical versions unknown."))
            else:
                sizes = snapshot.get("instructions")
                if sizes:
                    blocks.append(Text(f"Installed instructions: {sizes['words']} words, {sizes['bytes']} bytes. "
                                       "Host token counts appear separately in usage."))
                prompts = snapshot["prompts"]
                matched = sum(entry["status"] == "matched" for entry in prompts.values())
                blocks.append(Text(f"Prompt manifest {identity(snapshot)} · {matched}/{len(prompts)} installed files matched. "
                                   "This observation does not establish use or grant approval."))
                if run:
                    blocks.append(Facts((("Prompt host", clean(snapshot.get("surface"))),)))
                    rows = []
                    for name, entry in sorted(prompts.items()):
                        contract = entry.get("contract") or {}
                        rows.append(tuple(clean(v) for v in (name, entry.get("origin"), entry.get("source"),
                                                            entry.get("path"), contract.get("version"), contract.get("sha256"),
                                                            entry.get("source_sha256"), entry.get("rendered_sha256"), entry["status"])))
                    blocks.append(Table(("Prompt", "Origin", "Source", "Installed path", "Version", "Contract digest", "Source digest",
                                         "Installed digest", "Comparison"), tuple(rows)))
        entries = taskusage.read(folder, item["id"])
        if entries:
            blocks.append(costs.add(stage, entries))
        elif item.get("report"):
            blocks.append(Text("Usage and cost unavailable."))
        blocks.extend(_details(item, detail))
        if address and stage == records.ACCEPTANCE:
            blocks.extend(_reviews(address, item))
        for path in sorted(folder.glob(item["id"] + ".*.note.json")):
            if path.is_symlink():
                continue
            try:
                note = read_json_file(path)
            except DataError:
                continue
            if isinstance(note, dict) and note.get("schema") == "tug.task-note/1" and note.get("evidence") == item["id"]:
                blocks.append(Text(clean(note.get("text"))))
    if not blocks:
        raise TugError("No matching run in this task and repository.")
    missing = [kind for kind in (records.CHECKS, records.ANALYSIS, records.ACCEPTANCE, records.CHECKPOINT, records.CHOICE_MADE) if kind not in stages]
    last = next((item for item in reversed(items) if not run or item["id"] == run), None)
    summary = [Heading(1, title), Text("Historical evidence only. A recorded report does not grant product approval."),
               Facts((("Last record", last["at"]), ("Stage", _stage(last)), ("Commit", clean(last.get("commit"))))),
               *costs.summary()]
    if not run:
        latest = next((item for item in reversed(items) if item.get("next_action")), None)
        if latest:
            summary.append(Text("Last recorded next action — " + clean(latest["next_action"])))
    if missing and not run:
        summary.append(Text("No record for these stages in this view — " + ", ".join(missing)))
    return reportpage.to_html(summary + blocks, title)


def index(address):
    base = root(address)
    links = []
    for file in base.glob("*/*/label.json"):
        if any(path.is_symlink() for path in (file, file.parent, file.parent.parent)):
            continue
        page_file = file.with_name("report.html")
        if page_file.is_symlink() or not page_file.is_file():
            continue
        try:
            label = read_json_file(file, max_bytes=4096)
        except DataError:
            continue
        if isinstance(label, str):
            links.append((page_file.relative_to(base).as_posix(), clean(label)))
    title = "Local task reports"
    html = reportpage.to_html([Heading(1, title)], title, local_pages=sorted(links, key=lambda pair: pair[1]))
    return save(base / "index.html", html)


def generate(address, task=None, app=None, run=None, usage=None, *, repo=None):
    with sync.hold_lock(paths.records_lock_file(address).with_suffix(".reports.lock"), 5) as held:
        if not held:
            raise TugError("Another task report is updating. Try again.")
        return _generate(address, task, app, run, usage, repo)


def _generate(address, task, app, run, usage, repo=None):
    from tugboat import configexplain

    current = configexplain.current_reader(repo)
    checked = recordverify.load(address, task, read_only=True)
    groups = defaultdict(list)
    withheld = len(checked.unverified) + len(checked.listing.unreadable)
    for stored in checked.listing.records:
        item = stored.record
        if app and item["repo"].lower() != app.lower():
            continue
        if recordcheck.findings(item) or any(secretscan.looks_like_transcript(t) for _, t in records.text_fields(item)):
            withheld += 1
            continue
        groups[(item["task"]["key"], item["repo"].lower())].append(item)
    if task and not groups:
        raise TugError("No readable records for this task and repository.")
    if task and len(groups) > 1:
        raise TugError("Select --repo OWNER/REPO from " + ", ".join(sorted(repo for _, repo in groups)))
    output = []
    for (key, slug), items in sorted(groups.items()):
        items.sort(key=lambda item: datetime.fromisoformat(item["at"].replace("Z", "+00:00")))
        folder = directory(address, items[0]["task"], slug)
        if usage is not None:
            if not any(item["id"] == run and item.get("report") in (records.CHECKS, records.ANALYSIS, records.ACCEPTANCE) for item in items):
                raise TugError("Select an existing checks, analysis or acceptance report ID.")
            taskusage.validate(usage)
            save(folder / f"{run}.usage.json", pretty_json(usage), once=True)
            run = None
        text = page(folder, items, run, address=address, current=current)
        path = save(folder / ("report.html" if not run else "selected.html"), text)
        label = f"{key} · {slug} · {items[-1]['at']}"
        if not run:
            save(folder / "label.json", pretty_json(label))
        output.append(f"{label} · {path}")
    if not run:
        location = index(address)
        if not task:
            output.insert(0, f"Offline index: {location}")
    if withheld or checked.listing.cut_short:
        output.append(f"Partial history. Withheld {withheld} records. Read limit reached: {checked.listing.cut_short}.")
    return "\n".join(output) or "No task reports available."


def note_file(address, task, app, evidence, text):
    records._record_id(evidence, "evidence ID")
    folder = directory(address, task, app)
    note = {"schema": "tug.task-note/1", "evidence": evidence, "text": clean(text)}
    save(folder / f"{evidence}.{identity(note)}.note.json", pretty_json(note), once=True)


def prepared(address, app, evidence, pending):
    """A preparation survives a restart even when the session never returns a result."""
    if not pending:
        return
    try:
        plan = " ".join(clean(line) for line in pending.get("review_plan", []))
        text = (f"{pending['started_at']} · Review prepared · {pending['preparation_id']} · "
                f"{pending.get('review_surface') or UNKNOWN} · {pending['base']} to {pending['commit']}. "
                f"{plan} "
                "Preparation alone does not establish execution. Match the preparation ID to a review result.")
        note_file(address, pending["task"], app, evidence, text)
        generate(address, pending["task"], app)
    except (OSError, TugError, KeyError) as error:
        print(f"Could not update local preparation history ({type(error).__name__}).", file=sys.stderr)


def reuse(address, task, app, earlier, commit, host):
    if not earlier.report:
        return
    try:
        text = (f"{datetime.now(timezone.utc).isoformat()} · {host or UNKNOWN} reused {earlier.report} for {commit}. "
                f"The tree, base, policy, reviewer definition, criteria and check evidence matched. The original result was {earlier.status}. No new review ran.")
        note_file(address, task, app, earlier.report, text)
        generate(address, task, app)
    except (OSError, TugError) as error:
        print(f"Could not update local reuse history ({type(error).__name__}).", file=sys.stderr)


def refresh(address, record, *, repo=None, pending=None, reviewed=None, notes=()):
    """Failure to update a local view must never invalidate a saved task event."""
    try:
        if repo is not None and records.kind_of(record) != records.HANDOVER:
            from tugboat import configevidence, prompthistory

            configevidence.capture(repo, address, record)
            prompthistory.capture(repo, address, record, pending.get("review_surface") if pending else None)
        if pending:
            observe(address, record, pending, reviewed)
        if notes:
            note_file(address, record["task"], record["repo"], record["id"], "\n".join(notes))
        generate(address, record["task"], record["repo"], repo=repo)
    except (OSError, TugError, ValueError, TypeError, KeyError) as error:
        print(f"Task record saved. Local report refresh failed ({type(error).__name__}). Run tug task report KEY.", file=sys.stderr)


def forget(address, task, ids):
    """Drop derived pages and only the observations whose records left the store."""
    with sync.hold_lock(paths.records_lock_file(address).with_suffix(".reports.lock"), 5) as held:
        if not held:
            raise OSError("Report cleanup lock unavailable.")
        _forget(address, task, ids)


def _forget(address, task, ids):
    base = root(address) / identity(task)
    if not base.is_dir() or base.is_symlink():
        return
    for folder in base.iterdir():
        if folder.is_symlink() or not folder.is_dir():
            continue
        for file in folder.iterdir():
            run_id = file.name.split(".")[0]
            if file.name in ("report.html", "selected.html", "label.json") or (
                re.fullmatch(r"[0-9]{8}T[0-9]{6}Z-[a-f0-9]{12}(?:\.configuration|\.prompts|\.usage|\.tests|\.delegation|\.[a-f0-9]{64}\.note)?\.json", file.name) and run_id in ids
            ):
                file.unlink(missing_ok=True)
    index(address)
