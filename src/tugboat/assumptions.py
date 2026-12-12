"""Append-only assumption history and local, scoped reassessment."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NamedTuple

from tugboat import confirmation, decisionpolicy, questionstate, reassessment, records, recordstore, recordverify, taskstate
from tugboat.address import TeamRepoAddress
from tugboat.errors import DataError, TugError
from tugboat.validate import require_choice, require_exact_fields, require_object

Record = dict[str, Any]
DETAILS = ("statement", "source", "impact", "owner", "verify", "work")
STATUSES = ("unverified", "confirmed", "disproved")


def validate(raw: object, common: Record) -> Record:
    data = require_object(raw, "assumption")
    action = require_choice(data.get("action"), "action", frozenset({"add", "assess"}))
    fields = {"action", "id", "watch", "basis"}
    fields.update((*DETAILS, "confidence") if action == "add" else ("status", "seen", "evidence"))
    require_exact_fields(data, required=frozenset(fields), label="assumption")
    identifier = records._record_id(data["id"], "assumption ID")
    names = reassessment.watch(data["watch"], common["task"])
    basis = reassessment.baseline(data["basis"], names)
    event = dict(action=action, id=identifier, watch=names, basis=basis)
    if action == "add":
        if identifier != common["id"]:
            raise DataError("the opening record must identify the assumption")
        event.update({k: decisionpolicy.line(data[k], k) for k in DETAILS})
        event["confidence"] = require_choice(data["confidence"], "confidence", frozenset({"low", "medium", "high"}))
    else:
        seen = require_object(data["seen"], "reviewed history")
        if identifier not in seen or common["id"] in seen or len(seen) > 500:
            raise DataError("invalid assumption history")
        event["seen"] = {records._record_id(k, "reviewed event"): confirmation._hash(v) for k, v in seen.items()}
        event["status"] = require_choice(data["status"], "assessment", frozenset(STATUSES))
        event["evidence"] = decisionpolicy.line(data["evidence"], "evidence")
        if event["status"] == "confirmed" and (blocked := reassessment.blockers(basis)):
            raise DataError("cannot confirm until these inputs are verified: " + ", ".join(blocked))
    return event


class State(NamedTuple):
    opening: Record | None
    events: list[Record]
    status: str
    reference: str
    shared: bool
    reasons: list[str]
    basis: dict[str, str] | None = None

    def summary(self) -> str:
        event = self.events[0]
        label = f"{event['task']['key']} assumption {event['assumption']['id']} ({self.status})"
        if not self.shared:
            label += " [local]"
        if self.opening:
            d = self.opening["assumption"]
            label += f" Affected work: {d['work']}. Owner: {d['owner']}."
            return " ".join([label, *self.reasons, d["statement"]])
        return " ".join([label, *self.reasons])


def _history(events: list[Record]) -> dict[str, str]:
    return {r["id"]: confirmation.digest(r) for r in events}


def _state(inputs: reassessment.Inputs, events: list[Record]) -> State:
    opening = next((r for r in events if r["assumption"]["action"] == "add"), None)
    history = _history(events)
    shared = all(recordstore.record_path(r) in inputs.published for r in events)
    state = State(opening, events, "unverified", confirmation.digest(history), shared, [])
    if not opening or inputs.partial or len(history) != len(events):
        return state._replace(reasons=["Incomplete history. Run `tug sync`."])
    reviewed = set()
    for r in events:
        d = r["assumption"]
        seen = d.get("seen", {})
        if not seen.items() <= history.items() or d["watch"] != opening["assumption"]["watch"]:
            return state._replace(reasons=["The reviewed history is missing or changed."])
        reviewed.update(seen)
    current = [r["assumption"] for r in events if r["id"] not in reviewed]
    if len(current) != 1:
        return state._replace(reasons=["Concurrent assessments. Review all evidence before assessing again."])
    latest = current[0]
    before = latest["basis"]
    after = inputs.snapshot(latest["watch"], before)
    changed, missing = reassessment.changes(before, after)
    reasons = [*changed]
    status = latest.get("status", "unverified")
    if missing:
        reasons.append("Unverified inputs: " + ", ".join(missing) + ".")
        status = "unverified"
    if changed:
        status = "outdated"
    if reasons and "evidence" in latest:
        reasons.append("Earlier evidence: " + latest["evidence"])
    return state._replace(status=status, reasons=reasons, basis=before)


def states(inputs: reassessment.Inputs) -> dict[str, State]:
    groups = defaultdict(list)
    for r in inputs.records:
        if r.get("report") == records.ASSUMPTION:
            groups[r["assumption"]["id"]].append(r)
    return {key: _state(inputs, sorted(events, key=lambda r: (r["at"], r["id"]))) for key, events in groups.items()}


def summaries(repo, address, now, kept, checked, key=None) -> list[str]:
    tasks = {recordstore.task_path(r["task"]): r["task"] for s in kept if (r := s.record).get("report") == records.ASSUMPTION
             and r["repo"].casefold() == now.repo.casefold() and (not key or key.casefold() == r["task"]["key"].casefold())}
    gaps = questionstate.gaps(checked)
    lines = []
    for path, task in tasks.items():
        partial = checked.listing.cut_short or path.casefold() in gaps
        inputs = reassessment.Inputs(address, repo, task, now.repo, now.commit, kept, checked, partial, now.team_repo_revision)
        for item in states(inputs).values():
            if item.status != "confirmed":
                lines.append(item.summary())
    return lines


def alerts(repo: Path, address: TeamRepoAddress, key: str | None) -> list[str]:
    from tugboat import brief, decisionstate

    if not recordstore.folder(address).is_dir() or not (now := brief.position(repo, address)):
        return []
    checked = recordverify.load(address)
    kept, _ = taskstate.within_window(checked.listing.records)
    if key:
        kept = [s for s in kept if s.record["task"]["key"].casefold() == key.casefold()]
    lines = summaries(repo, address, now, kept, checked, key)
    if any(s.record.get("report") == records.DECISION for s in kept):
        items = questionstate.compute(kept, now.repo, partial=checked.listing.cut_short, incomplete=questionstate.gaps(checked))
        for q in decisionstate.apply(address, items, kept, checked, now.repo, now.commit, repo):
            if q.needs_reassessment and q.decision_lines:
                lines.append(f"{q.key} {q.identifier} " + q.decision_lines[0].replace("\n", " "))
    return lines


def configure(parser) -> None:
    actions = parser.add_subparsers(dest="action", required=True)
    for name in ("add", "list", "show", "assess"):
        command = actions.add_parser(name)
        command.add_argument("key", metavar="KEY")
        if name in ("show", "assess"):
            command.add_argument("identifier", metavar="ID")
        if name in ("add", "assess"):
            command.add_argument("--login")
        if name == "add":
            for field in DETAILS:
                if field != "verify":
                    command.add_argument("--" + field, required=True)
            command.add_argument("--confidence", choices=("low", "medium", "high"), required=True)
            method = command.add_mutually_exclusive_group(required=True)
            method.add_argument("--verify", help="how to test the assumption")
            method.add_argument("--risk-file", help="use a check from an inversion report JSON file")
            command.add_argument("--scenario", type=int, help="risk number in the report, starting at 1")
            command.add_argument("--watch", action="append", default=[], help="description, criteria, criterion:N, evidence:N, dependency:KEY, check:NAME, commit or date:YYYY-MM-DD")
        if name == "assess":
            command.add_argument("--status", choices=STATUSES, required=True)
            command.add_argument("--evidence", required=True)


def run(repo: Path, address: TeamRepoAddress, args) -> str:
    from tugboat import brief, inversion, profile, recordcheck, stories, storyreview, taskstart, teamcopy
    from tugboat.strict_json import read_json_file

    current = profile.load(address, read_only=True).profile
    now = brief.position(repo, address)
    if not now or not current or not (entry := profile.find_repo(current, now.repo)) or current["tracker"]["kind"] == "none":
        raise TugError("assumptions require a configured app repository with Jira or GitHub Projects")
    key = storyreview.scoped_key(current, args.key)
    task = {"tracker": current["tracker"]["kind"], "key": key}
    saved = stories.load(address)
    story = stories.find(saved, key) if saved and saved.tracker == task["tracker"] else None
    if story:
        task = dict(story.task)
    checked = recordverify.load(address, task)
    kept, _ = taskstate.within_window(checked.listing.records)
    partial = checked.listing.cut_short or bool(questionstate.gaps(checked))
    inputs = reassessment.Inputs(address, repo, task, now.repo, now.commit, kept, checked, partial, now.team_repo_revision)
    items = states(inputs)
    if args.action == "list":
        return "\n".join([*(item.summary() for item in items.values()), f"{len(items)} assumptions for {key} in local history."])
    previous = None
    if args.action == "add":
        if not story:
            state = taskstate.compute(kept, task, now.repo)
            if not state or not state.step:
                raise TugError("save the story or start the task before adding an assumption")
        if args.risk_file:
            risks = inversion.validate(read_json_file(Path(args.risk_file))).risks
            if not args.scenario or not 1 <= args.scenario <= len(risks):
                raise TugError("select a listed risk with --scenario NUMBER")
            args.verify = risks[args.scenario - 1].check
        elif args.scenario is not None:
            raise TugError("--scenario requires --risk-file")
        names = reassessment.watch(args.watch, task)
        event = {field: getattr(args, field) for field in (*DETAILS, "confidence")}
    else:
        item = items.get(args.identifier)
        if not item:
            raise TugError("no matching assumption in this story and repository in the last six months")
        if args.action == "show":
            lines = [item.summary()]
            if item.opening:
                d = item.opening["assumption"]
                lines.extend([f"Source: {d['source']} ({d['confidence']} confidence)", f"Impact: {d['impact']}", f"Verify: {d['verify']}",
                              "Watching: " + (", ".join(d["watch"]) or "manual evidence only")])
            for r in item.events:
                d = r["assumption"]
                lines.append(f"{r['at']} {r['author']} {r['id']} {d.get('status', 'added')} {d.get('evidence', '')}".rstrip())
            return "\n".join(lines)
        if not item.opening or partial:
            raise TugError("incomplete assumption history. Run `tug sync` before assessing")
        previous = item.basis
        names = item.opening["assumption"]["watch"]
        event = dict(id=args.identifier, status=args.status, evidence=args.evidence, seen=_history(item.events))
    author = now.login or args.login
    if not author or (args.login and args.login.casefold() != author.casefold()):
        raise TugError("use the signing account or supply --login ACCOUNT when no signing account is configured")
    if not now.commit or not now.team_repo_revision:
        raise TugError("an assumption requires an app commit and a synced team revision")
    contract = teamcopy.contract(repo, address)
    report = taskstart._base_record(records.REPORT, task, now.repo, entry["platform"], author, now.machine,
                                    datetime.now(timezone.utc), contract=contract)
    event.setdefault("id", report["id"])
    event.update(action=args.action, watch=names, basis=inputs.snapshot(names, previous))
    report.update(schema=records.write_schema(records.REPORT, contract, records.ASSUMPTION), report=records.ASSUMPTION,
                  branch=now.branch, commit=now.commit, session=None, surface=None, team_repo_revision=now.team_repo_revision,
                  assumption=event)
    recordcheck.write(address, report)
    return (f"Recorded assumption {event['id']} ({event.get('status', 'unverified')}) on this machine. "
            "No approval was granted. Use `tug records publish` to share it.")
