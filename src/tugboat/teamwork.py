"""Cross-platform progress and advisory overlap checks from recent task records."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from tugboat import analysis, brief, records, recordverify, storyreview, taskstate
from tugboat.address import TeamRepoAddress
from tugboat.errors import DataError, TugError
from tugboat.gitrun import GitError, git
from tugboat.validate import validate_relative_path


def _states(address: TeamRepoAddress, profile: dict[str, Any], *, key: str | None = None, repo: str | None = None,
            at: datetime | None = None) -> tuple[list[taskstate.TaskState], list[str]]:
    checked = recordverify.load(address)
    kept, _ = taskstate.within_window(checked.listing.records, at)
    repos = {entry["github"].casefold() for entry in profile["app_repos"]}
    groups = {}
    for item in kept:
        record = item.record
        slug = record["repo"].casefold()
        task = record["task"]
        if slug not in repos or (repo and slug != repo.casefold()) or task["tracker"] != profile["tracker"]["kind"]:
            continue
        if key and task["key"].casefold() != key.casefold():
            continue
        try:
            storyreview.scoped_key(profile, task["key"])
        except DataError:
            continue
        groups.setdefault((slug, task["key"].casefold()), []).append(item)
    states = []
    for (slug, _), history in groups.items():
        task = history[-1].record["task"]
        # GitHub owner and repository spelling may have changed case between machines.
        matching = [item._replace(record={**item.record, "task": task}) for item in history]
        state = taskstate.compute(matching, task, slug, evidence_cutoff=taskstate.cutoff(at))
        if state:
            states.append(state)
    notes = ["Local records from the last six months. Other machines must publish their work before sync can see it."]
    if checked.unverified or checked.listing.unreadable or checked.listing.cut_short:
        notes.append("Partial history. Some records were unreadable, unverified or outside the read limit.")
    return states, notes


def progress(address: TeamRepoAddress, profile: dict[str, Any], key: str, *, at: datetime | None = None,
             checkout: Path | None = None) -> str:
    key = storyreview.scoped_key(profile, key)
    states, notes = _states(address, profile, key=key, at=at)
    by_repo = {state.repo.casefold(): state for state in states}
    lines = [f"Recorded progress for {key}", *notes]
    from tugboat import risks

    for app in profile["app_repos"]:
        slug = app["github"]
        label = f"{app['platform']} — {slug}"
        state = by_repo.get(slug.casefold())
        if state is None:
            lines.append(f"{label}: no recent records. Applicability unknown.")
            continue
        holders = ", ".join(brief.one_line(c.author, 40) for c in state.claims) or "no active claim"
        step = "handed over" if state.handover else state.step or "no step recorded"
        lines.append(f"{label}: {step} ({holders}), last record {state.last_at}")
        if state.commit:
            lines.append(f"  Last event: {brief.one_line(state.branch or 'detached', 120)} at {state.commit[:12]}")
        reports = {item.record["report"]: item.record for item in state.history if "report" in item.record}
        for result in state.results:
            if taskstate.EVIDENCE_OUTSIDE_WINDOW in result.stale:
                lines.append(f"  {brief.one_line(result.name, 80)}: stale ({taskstate.EVIDENCE_OUTSIDE_WINDOW})")
                continue
            freshness = " (different commit)" if state.commit and result.commit != state.commit else ""
            lines.append(f"  {brief.one_line(result.name, 80)}: {result.status}{freshness}")
        for line in risks.lines(address, state.task, slug, state.commit, checkout=checkout):
            lines.append("  " + line)
        pr = reports.get(records.PULL_REQUEST)
        if pr:
            info = pr["pull_request"]
            status = "draft" if info["draft"] and info["state"] == "open" else info["state"]
            lines.append(f"  Pull request #{info['number']}: {status} at {pr['commit'][:12]}. Approval unverified.")
            checks = pr["ci_checks"]
            if pr["checks_error"] or not checks:
                lines.append("  Pull request checks unverified.")
            else:
                passed = sum(check["status"] == records.PASSED for check in checks)
                lines.append(f"  Pull request checks passed: {passed}/{len(checks)}.")
        else:
            lines.append("  No recorded pull request.")
        qa = reports.get(records.QA_PACK)
        if qa:
            lines.append(f"  QA handoff at {qa['commit'][:12]}. QA result unverified.")
        else:
            lines.append("  No recorded QA handoff.")
        if state.commit and any(r["commit"] != state.commit for r in (pr, qa) if r):
            lines.append("  Evidence differs from the last event commit.")
    return "\n".join(lines)


def _paths(repo: Path, state: taskstate.TaskState | None, default: str | None, paths: list[str]) -> tuple[set[str], list[str]]:
    found = {validate_relative_path(path, "planned path") for path in paths}
    notes = []
    try:
        base = analysis.candidate_base(repo, state, default, allow_unchanged=True)
        if base is None:
            notes.append("Comparison base unavailable. Only planned and uncommitted files were checked.")
        changed = git("diff", "--no-ext-diff", "--no-renames", "--name-only", "-z", base or "HEAD", "--", cwd=repo)
        found.update(filter(None, changed.split("\0")))
        untracked = git("ls-files", "--others", "--exclude-standard", "-z", cwd=repo)
        found.update(filter(None, untracked.split("\0")))
    except GitError:
        notes.append("Git could not verify all local paths.")
    return found, notes


def overlap(repo: Path, address: TeamRepoAddress, profile: dict[str, Any], key: str, paths: list[str],
            *, session: str | None = None, at: datetime | None = None) -> str:
    key = storyreview.scoped_key(profile, key)
    now = brief.position(repo, address)
    if not now:
        raise TugError("the current repository is unknown")
    entry = next((r for r in profile["app_repos"] if r["github"].casefold() == now.repo.casefold()), None)
    if not entry:
        raise TugError("the current repository is outside the project profile")
    states, notes = _states(address, profile, repo=now.repo, at=at)
    current = next((s for s in states if s.task["key"].casefold() == key.casefold()), None)
    default = entry.get("default_branch")
    local, warnings = _paths(repo, current, default, paths)
    lines = [f"Possible overlapping work for {key} in {now.repo} (advisory)", *notes, *warnings]
    hits = 0
    for state in states:
        for claim in state.claims:
            local_claim = current is state and brief.this_machine_holds(claim, now)
            if local_claim and not session:
                continue
            touched = set()
            branch = None
            for item in state.history:
                record = item.record
                if (record["author"].casefold() != claim.author.casefold() or record["machine"] != claim.machine
                        or taskstate._moment(record["at"]) < taskstate._moment(claim.at)):
                    continue
                if local_claim and (not record.get("session") or record["session"] == session):
                    continue
                if "branch" in record and records.kind_of(record) in (records.EVENT, records.SUMMARY):
                    branch = record["branch"]
                touched.update(f["path"] for f in record.get("agent", {}).get("files", []))
                touched.update(record.get("files_touched", []))
            reasons = []
            if current is state and not local_claim:
                reasons.append("same story")
            if branch and branch == now.branch and branch != default and not local_claim:
                reasons.append("same branch " + brief.one_line(branch, 120))
            shared = sorted(local & touched)
            if shared:
                reasons.append(f"{len(shared)} shared files: " + ", ".join(brief.one_line(path, 180) for path in shared[:10]))
            if reasons:
                hits += 1
                holder = brief.one_line(f"{claim.author} on {claim.machine}", 160)
                if local_claim:
                    holder += " (another recorded session, activity unverified)"
                lines.append(f"{state.task['key']} — {holder} — " + ", ".join(reasons))
    if not hits:
        lines.append("No overlap found in available claims and recorded paths.")
    lines.append("Unreported changes are invisible. This check never locks a task.")
    return "\n".join(lines)
