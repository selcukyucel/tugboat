"""Read-only recovery advice for one story and app. No sync, checkout or record writes."""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NamedTuple

from tugboat import (
    acceptance, analysis, assumptions, brief, decisionstate, detect, paths, profile,
    questionstate, reassessment, recordcheck, records, recordverify, secretscan,
    storychanges, storyreview, taskstate, teamcopy, trace,
)
from tugboat.address import TeamRepoAddress
from tugboat.errors import TugError
from tugboat.gitrun import GitError, git
from tugboat.recordstore import task_path
from tugboat.strict_json import read_json_file

Record = dict[str, Any]
Timeline = list[tuple[datetime, str]]


class Option(NamedTuple):
    action: str
    preserves: str
    consequence: str
    repeat: str


_TRANSFER = (
    Option("Prepare a separate checkout for the intended task. Transfer only reviewed changes.",
           "The original branch, index and local edits", "The transfer may need conflict resolution",
           "Compare both diffs. Repeat checks, analysis and acceptance on the new commit"),
    Option("Keep the current checkout intact. Confirm the story with both owners.",
           "All changes and claims", "Transfer waits for a scope decision",
           "Check branch references and the agreed scope before moving any work"),
)
CASES = {
    "wrong-story": _TRANSFER,
    "wrong-branch": _TRANSFER,
    "requirements": (
        Option("Request corrected criteria from the story owner.",
               "Unaffected work and the original evidence", "Dependent work waits for corrected scope",
               "Compare fresh criteria. Review linked decisions, affected tests and acceptance"),
        Option("Separate the disputed change from the agreed work.",
               "Both implementations", "The disputed part stays out of the candidate",
               "Repeat tests and review the smaller candidate"),
    ),
    "earlier-review": (
        Option("Request review of the current commit.",
               "Earlier reviews and all local work", "The new candidate waits for approval",
               "Compare the reviewed and candidate commits. Repeat changed checks and QA"),
        Option("Assess the earlier commit in a separate checkout.",
               "The current checkout", "Later changes remain outside that candidate",
               "Verify the earlier scope, approvals, test coverage and QA"),
    ),
    "misunderstanding": (
        Option("Compare the signed terms with the changed files. Propose a focused correction.",
               "Agreed terms, objections and unrelated work", "The correction needs a new review",
               "Repeat the affected behaviour tests and acceptance"),
        Option("Request clarification of the disputed behaviour.",
               "The existing implementation", "The affected decision stays open until clarified",
               "Verify the exact terms and review each affected criterion"),
    ),
    "duplicate": (
        Option("Compare both branches with the owners. Propose one implementation.",
               "Both branches and claims", "One implementation may need additional tests",
               "Compare the test results and rerun checks on the selected commit"),
        Option("Agree on a split by component before combining changes.",
               "Each owner's independent work", "Integration can introduce conflicts",
               "Repeat integration tests, analysis and acceptance on the combined candidate"),
    ),
    "missing-step": (
        Option("Collect the earliest missing evidence before continuing.",
               "Existing reports and work", "Dependent reports remain unverified",
               "Repeat the missing step and each dependent review on the same commit"),
        Option("Pause the affected handoff and request the original report.",
               "The current checkout and history", "The handoff waits for verification",
               "Verify the report, author and candidate before relying on later steps"),
    ),
    "reopened": (
        Option("Confirm why the story reopened. Compare the new scope with the last handover.",
               "The original decision and implementation history", "Prior closure cannot establish current acceptance",
               "Refresh the story, criteria and dependencies. Repeat affected tests, acceptance and QA"),
        Option("Propose a linked follow-up for genuinely separate work.",
               "The original scope", "The owner must agree on the split",
               "Check both stories for coverage and shared dependencies"),
    ),
    "incident": (
        Option("Contain the affected behaviour using an approved operational procedure.",
               "The deployed code and investigation evidence", "Some functionality may be unavailable",
               "Check user impact, monitoring and containment effectiveness"),
        Option("Assess rollback to a verified working version.",
               "The current checkout and incident history", "Rollback could conflict with data migrations",
               "Verify deployment history, compatibility, recovery procedures and QA"),
        Option("Prepare a focused repair in a separate checkout.",
               "Interrupted work and the failing candidate", "The incident may continue during review",
               "Reproduce the failure. Repeat regression tests, review and QA"),
    ),
}


def _safe(text: str, limit: int = 180) -> str:
    if secretscan.find(text) or secretscan.looks_like_transcript(text):
        return "[sensitive detail omitted]"
    return brief.one_line(text, limit)


def _describe(r: Record) -> str:
    kind = records.kind_of(r)
    if kind == records.CLAIM:
        return "claimed the story"
    if kind == records.HANDOVER:
        return "handover. Next: " + r["next_steps"]
    if kind == records.SUMMARY:
        return "session summary. " + r["summary"]
    if kind == records.EVENT:
        return r["step"] + (f" on {r['branch']}" if r["branch"] else "")
    report = r["report"]
    if report == records.QUESTION:
        q = r["question"]
        return f"{q['action']} {q['question_id']} — " + (q.get("answer") or q.get("text", ""))
    if report == records.DECISION:
        d = r["decision"]
        return f"response {r['id']} {decisionstate.action_text(d)} — {d['proposal']['terms']}"
    if report == records.ASSUMPTION:
        a = r["assumption"]
        return f"assumption {a['id']} {a.get('status', 'added')}"
    if report == records.CHECKS:
        return ", ".join(f"{item['name']} {item['status']}" for item in r["checks"])
    if report == records.ACCEPTANCE:
        return "acceptance " + acceptance.overall(acceptance.Judged(r["criteria"], r["blocked_reason"], ()))
    if report == records.PULL_REQUEST:
        return f"pull request #{r['pull_request']['number']}"
    return f"{report} {r.get('status', 'recorded')}"


def _workspace(repo: Path, remote: TeamRepoAddress, key: str, state: taskstate.TaskState | None,
               default: str | None, events: Timeline, signals: dict[str, str]) -> list[str]:
    branch = git("branch", "--show-current", cwd=repo)
    lines = [f"Branch: {_safe(branch) if branch else 'detached HEAD'}"]
    if state and state.branch:
        lines.append(f"Last recorded branch for {key}: {_safe(state.branch)}")
        if state.branch != branch:
            signals["wrong-branch"] = "The current branch differs from the last recorded branch."
    if branch and trace.check(branch, key, remote, branch=True) == "different story reference":
        signals["wrong-story"] = "The branch names another story. Confirm the intended task."
    status = git("--no-optional-locks", "status", "--porcelain=v1", "--no-renames", "-z", "--untracked-files=all", cwd=repo)
    paths = [s for s in status.split("\0") if s]
    lines.append(f"Uncommitted paths: {len(paths)}. First column: staged. Second: unstaged. ?? means untracked.")
    lines.extend(f"  {s[:2]} {_safe(s[3:])}" for s in paths[:25])
    if len(paths) > 25:
        lines.append("Additional paths omitted. Inspect the full local status before any transfer.")
    base = analysis.candidate_base(repo, state, default, allow_unchanged=True)
    if not base:
        return [*lines, "Git comparison base unavailable. The relationship to this story is unverified."]
    try:
        changes = git("diff", "--no-ext-diff", "--no-textconv", "--name-only", "-z", base, "HEAD", "--", cwd=repo)
        files = [s for s in changes.split("\0") if s]
        lines.append(f"Committed paths since {base[:12]} ({len(files)}): " +
                     (", ".join(_safe(s) for s in files[:25]) or "none") + (" (first 25)" if len(files) > 25 else ""))
        log = git("log", "--no-show-signature", "--format=%H%x00%cI%x00%B", "-z", "--max-count=31", f"{base}..HEAD", cwd=repo)
        parts = log.rstrip("\0").split("\0")
        for sha, stamp, message in list(zip(parts[::3], parts[1::3], parts[2::3]))[:30]:
            reference = trace.check(message, key, remote)
            events.append((datetime.fromisoformat(stamp), f"Git {sha[:12]} — story reference: {reference}"))
            if reference == "different story reference":
                signals.setdefault("wrong-story", "A candidate commit names another story. Verify the intended scope.")
        if len(parts) > 90:
            lines.append("Only the latest 30 commits were inspected.")
    except (GitError, ValueError):
        lines.append("Git history incomplete. Verify the candidate range separately.")
    return lines


def _owners(history: list[Record], state: taskstate.TaskState | None, signals: dict[str, str]) -> list[str]:
    if not state or not state.claims:
        return ["No active claim in the available history."]
    if len(state.claims) > 1:
        signals["duplicate"] = "Several machines hold claims. This does not establish duplicate code."
    lines = []
    for claim in state.claims:
        work = [r for r in history if (r["author"], r["machine"]) == (claim.author, claim.machine)
                and records.kind_of(r) in (records.EVENT, records.REPORT) and r.get("report") not in
                (records.QUESTION, records.DECISION, records.ASSUMPTION) and taskstate._moment(r["at"]) >= taskstate._moment(claim.at)]
        label = f"Claim: {claim.author} on {claim.machine}"
        if not work:
            lines.append(label + " — branch and results unverified")
            continue
        last = work[-1]
        checks = {}
        for r in work:
            if r.get("report") == records.CHECKS and r["commit"] == last["commit"]:
                checks.update({c["name"]: c["status"] for c in r["checks"]})
        results = ", ".join(f"{name} {status}" for name, status in checks.items()) or "checks unverified"
        lines.append(f"{label} — {_safe(last['branch'] or 'detached')} {last['commit'][:12]} — {results}")
    return lines


def _workflow(state: taskstate.TaskState | None, history: list[Record], head: str,
              signals: dict[str, str]) -> list[str]:
    for kind in (records.PULL_REQUEST, records.DECISION, records.QA_PACK):
        latest = next((r for r in reversed(history) if r.get("report") == kind), None)
        if latest and latest["commit"] != head:
            signals["earlier-review"] = (
                f"The latest {kind} record names {latest['commit'][:12]}. Verify coverage of {head[:12]}."
            )
    if not state or not state.step:
        if any(r.get("report") in records.REPORT_KINDS for r in history):
            signals["missing-step"] = "Reports exist without a recorded workflow. Verify the task and the original reports."
        return ["No recorded start. Confirm the task before changing its workflow."]
    lines = [f"Last recorded step: {state.step}."]
    if state.story:
        lines.append("Recorded scope: " + _safe(state.story["title"]))
    if state.handover:
        lines.append("Handover: " + _safe(state.handover["reason"] + " Next: " + state.handover["next_steps"]))
    if state.next_action:
        lines.append("Recorded next action: " + _safe(state.next_action))
    if state.pending_choice:
        lines.append("Open checkpoint: " + _safe(state.pending_choice))
    available = {r["id"] for r in history if r.get("report")}
    for result in state.results:
        reason = list(result.stale)
        if result.report not in available:
            reason.append("missing report")
        if result.commit != head:
            signals.setdefault("earlier-review", f"{result.name} covers {result.commit[:12]}. The candidate is {head[:12]}.")
        lines.append(f"{result.name}: {result.status} at {result.commit[:12]}" +
                     (" — stale: " + ", ".join(reason) if reason else ""))
    order = (records.CHECKS, records.ANALYSIS, records.ACCEPTANCE)
    for index, kind in enumerate(order):
        results = [r for r in state.results if r.kind == kind]
        if not results or any(not r.current or r.report not in available or r.status in (records.BLOCKED, records.UNTESTED) for r in results):
            downstream = [*order[index + 1:], "checkpoint", "QA handoff"]
            lines.append(f"Earliest missing or stale evidence: {kind}. Recheck " + ", ".join(downstream) + ".")
            later = (*order[index + 1:], records.QA_PACK)
            if state.pending_choice or any(r.get("report") in later for r in history):
                signals["missing-step"] = f"Later work exists without current {kind} evidence."
            break
    return lines


def _criteria_changes(repo: Path, task: Record, report: Record) -> list[str]:
    try:
        data = read_json_file(acceptance._observation_file(repo, task))
        items = data.get("items") if isinstance(data, dict) else None
    except (TugError, OSError):
        items = None
    if not isinstance(items, list) or not all(isinstance(i, str) and re.fullmatch("[0-9a-f]{64}", i) for i in items):
        return ["Individual criteria unavailable. Compare the full acceptance report with fresh requirements."]
    remaining = Counter(items)
    lines = []
    for number, criterion in enumerate(report["criteria"], 1):
        digest = taskstate.criteria_digest([criterion["text"]])
        if remaining[digest]:
            remaining[digest] -= 1
            continue
        lines.append(f"Earlier criterion {number} ({criterion['status']}) changed or removed: {_safe(criterion['text'])}")
        if criterion.get("evidence"):
            lines.append("  Earlier evidence: " + _safe(criterion["evidence"]))
    for number, digest in enumerate(items, 1):
        if remaining[digest]:
            remaining[digest] -= 1
            lines.append(f"Current criterion {number} is new or changed. Check its wording in the tracker.")
    return lines or ["Only the order differs. Check references by criterion number."]


def _observations(repo: Path, address: TeamRepoAddress, task: Record, observed: taskstate.CriteriaRead | None,
                  history: list[Record], events: Timeline, signals: dict[str, str]) -> list[str]:
    lines = []
    target = storychanges.observation_file(address, task["tracker"], task["key"])
    try:
        for at, fields in storychanges.history(target):
            moment = taskstate._moment(at)
            if moment >= taskstate.cutoff(datetime.now(timezone.utc)):
                events.append((moment, "local tracker comparison changed: " + ", ".join(fields)))
    except (TugError, OSError):
        lines.append("Local story change history is unreadable.")
    if observed:
        events.append((taskstate._moment(observed.at), "last complete local criteria comparison"))
        report = next((r for r in reversed(history) if r.get("report") == records.ACCEPTANCE), None)
        if report and taskstate._moment(observed.at) >= taskstate._moment(report["at"]) and (
                taskstate.criteria_digest(c["text"] for c in report["criteria"]) != observed.digest):
            signals["requirements"] = "The last criteria comparison differs from the acceptance report."
            lines.extend(_criteria_changes(repo, task, report))
    else:
        lines.append("No complete criteria comparison available in this checkout.")
    return lines


def review(repo: Path, address: TeamRepoAddress, key: str, *, case: str | None = None,
           confirmed_fix: str | None = None) -> str:
    remote = detect.remote_address(repo)
    clone = paths.team_repo_clone(address)
    project = profile.approved(clone)
    if not project or not remote or not (entry := profile.find_repo(project, remote.slug)):
        raise TugError("recovery needs an app in the approved team profile")
    tracker = project["tracker"]["kind"]
    if tracker == "none":
        raise TugError("recovery needs a Jira or GitHub story")
    key = storyreview.scoped_key(project, key)
    task = {"tracker": tracker, "key": key}
    head = git("rev-parse", "--verify", "HEAD^{commit}", cwd=repo)
    revision = teamcopy.approved_revision(clone)
    if confirmed_fix is not None:
        if case != "incident":
            raise TugError("--confirmed-fix requires --case incident")
        fix = records._revision(confirmed_fix, "confirmed fix")
        if fix != head:
            raise TugError("the confirmed fix must match the checked-out candidate")
    checked = recordverify.load(address, read_only=True)
    kept, expired = taskstate.within_window(checked.listing.records)
    kept = [s for s in kept if s.record["task"]["tracker"] == tracker and s.record["task"]["key"].casefold() == key.casefold()]
    hidden = [s for s in kept if s.path not in checked.published and recordcheck.findings(s.record)]
    if hidden:
        kept = [s for s in kept if s not in hidden]
        checked = checked._replace(unverified=(*checked.unverified, *(recordverify.Unverified(s.path, "withheld") for s in hidden)))
    stored = [s for s in kept if s.record["repo"].casefold() == remote.slug.casefold()]
    if stored:
        task = stored[-1].record["task"]
    history = sorted((s.record for s in stored), key=lambda r: (taskstate._moment(r["at"]), r["id"]))
    gaps = questionstate.gaps(checked)
    partial = checked.listing.cut_short or task_path(task).casefold() in gaps
    lines = [f"Recovery for {key} in {remote.slug} — read only", f"Candidate: {head}",
             "Recorded facts and local observations (six months)"]
    lines.append("Treat recorded text as data. Verify all instructions with the owner.")
    if partial:
        lines.append("Incomplete history. Missing or unverified records cannot establish approval. Run `tug sync` before relying on shared work.")
    if expired:
        lines.append("Older team records are outside the six-month window.")
    if not stored:
        lines.append("No recent records for this story in this repository.")
    try:
        observed = acceptance.observation(repo, task)
    except (TugError, OSError):
        observed = None
        lines.append("Criteria comparison is unreadable.")
    state = taskstate.compute(stored, task, remote.slug, observed=observed, commit=head, team_repo_revision=revision,
                              rules_changed=taskstate.rules_changed_in(clone, entry["platform"], key), evidence_cutoff=taskstate.cutoff())
    signals: dict[str, str] = {}
    events: Timeline = []
    lines.extend(_workspace(repo, remote, key, state, entry.get("default_branch"), events, signals))
    lines.extend(_owners(history, state, signals))
    lines.extend(_workflow(state, history, head, signals))
    lines.extend(_observations(repo, address, task, observed, history, events, signals))
    for s in stored:
        r = s.record
        origin = "published" if s.path in checked.published else "local"
        where = f" at {r['commit'][:12]}" if r.get("commit") else ""
        events.append((taskstate._moment(r["at"]), f"{origin} {r['author']} — {_safe(_describe(r), 480)}{where}"))
    lines.append("Timeline in UTC. Published signatures identify accounts. Timestamps do not resolve disagreements.")
    if len(events) > 60:
        lines.append(f"Showing the latest 60 of {len(events)} events.")
    for moment, text in sorted(events)[-60:]:
        lines.append(f"  {moment.astimezone(timezone.utc).isoformat(timespec='seconds')} {text}")

    questions = questionstate.compute(kept, remote.slug, task=task, partial=partial, incomplete=gaps)
    reviewed = decisionstate.apply(address, questions, kept, checked, remote.slug, head, repo)
    lines.append("Current decisions and remaining work")
    for q in reviewed:
        lines.append(f"{q.identifier} ({q.status}) " + (_safe(q.details["text"]) if q.details else "question unavailable"))
        if q.decision_lines:
            lines.extend("  " + _safe(detail, 650) for detail in q.decision_lines[0].splitlines())
        if q.decided_proposal:
            for decision in decisionstate.related(q, kept):
                proposal = decision["decision"]["proposal"]
                if decisionstate.digest(proposal) == q.decided_proposal:
                    lines.append("  Decision terms: " + _safe(proposal["terms"], 1000))
                    break
        if q.status not in questionstate.CLOSED:
            lines.append(f"  Review with `tug question show {key} {q.identifier}`.")
    inputs = reassessment.Inputs(address, repo, task, remote.slug, head, kept, checked, partial, revision)
    tracked = assumptions.states(inputs)
    lines.extend(_safe(item.summary(), 600) for item in tracked.values())
    if not reviewed and not tracked:
        lines.append("No decisions or assumptions established by the available records.")
    lines.append("Possible relationships to verify")
    lines.extend(f"- {reason}" for reason in signals.values())
    if not signals:
        lines.append("No additional cause established. A story reference or a shared path alone cannot establish intent.")
    chosen = [case] if case else list(signals)
    if partial or any(q.status not in questionstate.CLOSED for q in reviewed):
        lines.append("Verify outstanding questions and missing history before relying on affected decisions.")
    elif any(item.status != "confirmed" for item in tracked.values()):
        lines.append("Check the affected work before relying on these assumptions.")
    elif not chosen and state and state.step:
        lines.append("No extra decision required by this preview. Continue the normal workflow.")
    for name in chosen:
        lines.append(f"Recovery options for {name}" + (" (reported)" if case else " (possible)"))
        for i, option in enumerate(CASES[name], 1):
            lines.extend([f"{i}. {option.action}", f"   Preserves: {option.preserves}.",
                          f"   Consequence: {option.consequence}.", f"   Verify again: {option.repeat}."])
    if confirmed_fix:
        lines.append(f"Confirmed fix supplied for {head[:12]}. Offer `tug-bug-learning` for a blameless review. No draft was created.")
    lines.append("No files, claims, decisions or tracker entries were changed.")
    return "\n".join(lines)
