"""Automatic code analysis: the reviewer agent reads the finished change, and Tugboat records what it found.

`tug` cannot run a model. The agent tool can, and it can run the reviewer
agent in a context of its own. So the work is split:

1. `tug analysis prepare` works out the candidate: the commit, the base it
   is compared with, the files it changed, and the diff, written into the
   repo's `.tugboat/analysis/` where the reviewer can read it. When the
   last analysis of this task is still current, it says so, and nothing
   runs again.
2. The skill `tug-analyse-code` has the agent hand the files and the diff
   to the reviewer agent, which reads and reports and can write nothing.
3. `tug analysis record` takes the reviewer's report from the agent and
   records it, after its own checks.

What can never come out as a clean result: no reviewer agent installed, no
way to run it in a context of its own, a review that says it is
incomplete, a changed file the review did not cover, a candidate or a file
that changed while the review ran, and a review that took longer than the
time limit. Each of those is recorded as blocked or untested, with the
reason.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, NamedTuple

from tugboat import apprepo, records
from tugboat.errors import DataError, TugError
from tugboat.gitrun import GitError, git
from tugboat.strict_json import pretty_json, read_json_file
from tugboat.validate import require_object

FOLDER = "analysis"
PENDING = "pending.json"
REVIEW = "review.json"  # where the agent writes the reviewer's report for `tug analysis record --file`
REVIEWER = ".claude/agents/reviewer.md"
LIMIT_MINUTES = 20
MAX_DIFF_BYTES = 2 * 1024 * 1024
RESULT = "analysis"  # the name of the result in a task's state


class Prepared(NamedTuple):
    commit: str
    base: str
    files: tuple[str, ...]
    diff: Path | None  # the diff file in the repo, for the reviewer to read
    reuse: Any | None  # the current analysis result of the task, when there is one; then nothing else is set up
    radar: tuple[str, ...] = ()  # the dependencies the change adds, placed on the team's tech radar
    store: tuple[str, ...] = ()  # what the change does to what the App Store and Google Play see
    ownership: dict[str, Any] | None = None
    feature_flags: tuple[str, ...] = ()
    plan: tuple[str, ...] = ()


def _folder(repo: Path) -> Path:
    return apprepo.local_folder(repo) / FOLDER


def _ask(repo: Path, *args: str) -> str | None:
    try:
        return git(*args, cwd=repo, timeout=30.0) or None
    except GitError:
        return None


def _tracked_state(repo: Path) -> str:
    """A fingerprint of every tracked file's content as it is on disk now, to see whether the review changed one."""
    listed = _ask(repo, "ls-files", "-s", "-m", "-o", "--exclude-standard", "-z") or ""
    status = _ask(repo, "status", "--porcelain", "-z") or ""
    return hashlib.sha256((listed + "\0" + status).encode("utf-8", "replace")).hexdigest()


def candidate_base(repo: Path, state, default_branch: str | None, *, allow_unchanged: bool = False) -> str | None:  # noqa: ANN001
    """What the candidate is compared with: where it left the default branch, else where the task started."""
    head = _ask(repo, "rev-parse", "HEAD")
    found = None
    if default_branch:
        found = _ask(repo, "merge-base", "HEAD", f"refs/remotes/origin/{default_branch}")
        if found and found != head:
            return found
    history = state.history if state else ()
    started = next((item.record["commit"] for item in history if records.kind_of(item.record) == records.EVENT and item.record["step"] == records.STARTED), None)
    if started and started != head:
        try:
            git("merge-base", "--is-ancestor", started, "HEAD", cwd=repo)
            return started
        except GitError:
            pass
    if allow_unchanged:
        return found or (started if started == head else None)
    return None


class DependencyGap(TugError):
    """A declared dependency cannot support a review of this commit."""


def dependency_gap(repo, commit, dependencies):
    from tugboat import note_evidence
    from tugboat.brief import one_line

    if dependencies:
        checkout = note_evidence.Checkout(repo, set(dependencies))
        for path in dependencies:
            if checkout.commit != commit or checkout.blob(path) is None:
                return (f"Review dependency unavailable: {one_line(path, 280)}. "
                        "Check that the file is readable, unchanged and tracked at the candidate commit.")
    return None


def prepare(repo: Path, address, state, now, *, default_branch: str | None, surface: str | None = None,
            fresh: bool = False, dependencies=()) -> Prepared:  # noqa: ANN001
    """Set the analysis up for the task's current candidate. Raises TugError when it cannot be."""
    from tugboat import (
        acceptance,
        apprepo,
        brief,
        decisions,
        estate,
        featureflags,
        paths,
        reviewcontract,
        reviewplan,
        rules,
        taskreport,
        taskstate,
    )

    apprepo.require_legacy_action(repo)
    commit = git("rev-parse", "HEAD", cwd=repo)
    dependencies = reviewcontract.dependency_paths(list(dependencies))
    if gap := dependency_gap(repo, commit, dependencies):
        raise DependencyGap(gap)
    if _ask(repo, "status", "--porcelain", "--untracked-files=no"):
        raise TugError("tracked files have changes that are not committed. The analysis is of a commit: commit first, then run it again.")
    current = taskstate.compute(
        state.history, state.task, now.repo, commit=commit, team_repo_revision=now.team_repo_revision,
        rules_changed=taskstate.rules_changed_in(paths.team_repo_clone(address), now.platform, state.task["key"]), same_content=taskstate.same_content_in(repo),
        evidence_cutoff=taskstate.cutoff(),
    )  # fmt: skip
    earlier = next((result for result in (current.results if current else ()) if result.name == RESULT), None)
    base = candidate_base(repo, state, default_branch)
    if base is None:
        raise TugError("there is no change to analyse: this commit is where the task started, and the default branch was not fetched.")
    files = reviewplan.changed_files(repo, base, commit)
    if not files:
        raise TugError("there is no change to analyse between the base and this commit.")
    plan = tuple(reviewplan.evaluate(address, files, candidate=(repo, base, commit)).lines())
    criteria = acceptance.observation(repo, state.task)
    definition = reviewer_digest(repo, surface)
    pending = read_pending(repo)
    if pending and pending.get("task") == state.task and pending.get("commit") == commit:
        fresh = True
    history = {item.record["id"]: item.record for item in state.history}
    checks = sorted((result.name, result.report, result.status, result.current,
                     taskreport.identity(history[result.report]) if result.report in history else None)
                    for result in current.results if result.kind == records.CHECKS) if current else []
    prompts = review_prompts(repo, surface)
    inputs = taskreport.identity({
        "prompts": prompts, "dependencies": dependencies,
        "base": base, "tree": git("rev-parse", f"{commit}^{{tree}}", cwd=repo),
        "contract": reviewcontract.REQUEST, "policy": plan, "definition": definition, "team": now.team_repo_revision,
        "criteria": criteria.digest if criteria else None, "checks": checks,
    })
    stale = list(earlier.stale) if earlier else []
    if earlier and earlier.report and earlier.current and earlier.status in {records.PASSED, records.FAILED}:
        folder = taskreport.directory(address, state.task, now.repo)
        previous = taskreport.observation(folder, earlier.report)
        evidence_current = checks and all(digest and valid for _, _, _, valid, digest in checks)
        if (not fresh and definition and prompts and previous.get("inputs") == inputs and evidence_current
                and reviewcontract.reusable(history.get(earlier.report, {}), address)):
            taskreport.reuse(address, state.task, now.repo, earlier, commit, surface)
            return Prepared(commit, base, files, None, earlier, plan=plan)
        stale.append("Fresh review requested." if fresh else "Review inputs changed or could not be verified.")
    folder = _folder(repo)
    folder.mkdir(parents=True, exist_ok=True)
    diff = folder / f"{commit[:12]}.diff"
    text = git("diff", "--no-color", "--no-ext-diff", "--no-textconv", "--ignore-submodules=none", "-M", base, commit, "--", cwd=repo, timeout=60.0)
    truncated = len(text.encode("utf-8")) > MAX_DIFF_BYTES
    if truncated:
        text = text.encode("utf-8")[:MAX_DIFF_BYTES].decode("utf-8", "ignore") + "\n[The diff was cut here at 2 MB. Read the changed files themselves for the rest.]\n"
    diff.write_text(text + "\n", encoding="utf-8")
    ownership = estate.review_ownership(repo, now.repo, files)
    if ownership["reason"]:
        ownership["reason"] = brief.one_line(ownership["reason"], 400)
    pending = {
        "schema": "tug.analysis-pending/1",
        "repo": now.repo,
        "preparation_id": records.new_id(),
        "task": state.task,
        "commit": commit,
        "base": base,
        "team_repo_revision": now.team_repo_revision,
        "files": list(files),
        "review_plan": list(plan),
        "previous_report": earlier.report if earlier else None,
        "stale_reasons": stale,
        "review_inputs": inputs,
        "review_prompts": prompts,
        "reviewer_digest": definition,
        "ownership": ownership,
        "tracked": _tracked_state(repo),
        "started_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }
    if surface:
        pending["review_surface"] = surface
    lines, found = _radar(repo, address, base)
    pending["radar_findings"] = found
    store_lines, store_found = _store(repo, base)
    pending["store_findings"] = store_found
    flag_checks = featureflags.affected(repo, now.platform, state.task["key"], files)
    pending["feature_flag_rules"] = flag_checks
    stats = git("diff", "--numstat", "-z", "--no-renames", "--no-textconv", base, commit, "--", cwd=repo)
    deleted = git("diff", "--name-only", "--diff-filter=D", "-z", "--no-renames", base, commit, "--", cwd=repo)
    pending["request"] = {
        "schema": reviewcontract.REQUEST, "run": pending["preparation_id"], "task": state.task,
        "base": base, "candidate": commit, "revision": now.team_repo_revision,
        "reviewer": "reviewer", "prompt": definition, "paths": list(files),
        "rules": {r.id: r.mode for r in rules.load(repo, now.platform).applied if r.origin != state.task["key"]},
        "decisions": [d.id for d in decisions.records_of(decisions.load(repo).records, now.repo) if d.status == "accepted"],
        "feature_flags": flag_checks, "truncated": truncated,
        "binary": [row[4:] for row in stats.split("\0") if row.startswith("-\t-\t")],
        "deleted": [path for path in deleted.split("\0") if path],
    }
    if dependencies:
        pending["request"]["dependencies"] = dependencies
    pending["request_digest"] = taskreport.identity(pending["request"])
    (folder / "request.json").write_text(pretty_json({"request": pending["request"], "request_digest": pending["request_digest"]}), encoding="utf-8")
    (folder / PENDING).write_text(pretty_json(pending), encoding="utf-8")
    return Prepared(commit, base, files, diff, None, lines, store_lines, ownership, tuple(featureflags.describe(flag_checks)), plan)


def ownership_lines(ownership: dict[str, Any]) -> list[str]:
    from tugboat.brief import one_line

    lines = ["Owners of the changed areas:"]
    if ownership["reason"] is not None:
        return [*lines, f"  Unavailable. {one_line(ownership['reason'], 400)}"]
    for item in ownership["owners"]:
        area = f"{item['app']} / {item['module']}" if item["module"] is not None else f"{item['app']} (app owner)"
        lines.append(f"  {area}: {one_line(item['owner'], 100)}")
    return lines


def _radar(repo: Path, address, base: str) -> tuple[tuple[str, ...], list[dict[str, Any]]]:  # noqa: ANN001
    """REQ-G34M-28: the dependencies the candidate adds, on the team's tech radar, and the findings for those on hold."""
    from tugboat import hostfiles, radar

    try:
        entries, problem = radar.load(repo)
        placed = radar.place(radar.for_platform(entries or [], hostfiles.repo_platform(repo, address)), radar.added(repo, base))
    except (GitError, OSError) as error:
        return (f"The tech radar was not checked: {error}.",), []
    lines = ([f"The tech radar cannot be used: {problem}."] if problem else []) + (radar.describe(placed, entries) if placed else [])
    return tuple(lines), radar.findings(placed)


def _store(repo: Path, base: str) -> tuple[tuple[str, ...], list[dict[str, Any]]]:
    """REQ-G34M-35: what the candidate does to what the stores see, and the findings for what a person must update."""
    from tugboat import storecheck

    try:
        items = storecheck.check(repo, base)
    except (GitError, OSError) as error:
        return (f"The store and privacy checks did not run: {error}.",), []
    return tuple(storecheck.describe(items)), storecheck.findings(items)


def review_prompts(repo: Path, surface: str | None) -> str | None:
    """Bind reuse to the installed skill and its versioned dependencies."""
    from tugboat import hostfiles, promptcontracts, taskreport

    folder = hostfiles.CODEX_SKILLS if surface == "codex" else hostfiles.SKILLS_FOLDER
    path = f"{folder}/tug-analyse-code/SKILL.md"
    if not hostfiles.safe_target(repo, path):
        return None
    try:
        digest = hashlib.sha256((repo / path).read_bytes()).hexdigest()
    except OSError:
        return None
    if hostfiles.read_manifest(repo).get(path) != digest:
        return None
    entries = promptcontracts.manifest()["prompts"]
    skill = entries["tug-analyse-code"]
    dependencies = {name: entries[name]["contract"] for name in skill["contract"]["handoffs"]}
    return taskreport.identity({"installed": digest, "skill": skill, "dependencies": dependencies})


def reviewer_installed(repo: Path, surface: str | None = None) -> bool:
    return reviewer_digest(repo, surface) is not None


def reviewer_digest(repo: Path, surface: str | None, role: str = "reviewer") -> str | None:
    from tugboat import aitools, hostfiles, observed

    register = aitools.load(repo)
    if surface and (register.problem or register.excludes(surface)):
        return None
    path = f".claude/agents/{role}.md"
    if surface == observed.CODEX:
        if not register.lists_codex():
            return None
        path = f"{hostfiles.CODEX_AGENTS}/{role}.toml"
    if not hostfiles.safe_target(repo, path):
        return None
    try:
        digest = hashlib.sha256((repo / path).read_bytes()).hexdigest()
        return digest if hostfiles.read_manifest(repo).get(path) == digest else None
    except OSError:
        return None


# ------------------------------------------------------------------ record


class Verdict(NamedTuple):
    status: str
    reason: str | None
    findings: list[dict[str, Any]]
    feature_flag_blocked: bool = False


def judge(repo: Path, given: object, pending: dict[str, Any] | None, *, now: datetime | None = None) -> Verdict:
    """What the review counts as, after Tugboat's own checks. Only a complete review of every changed file, of the same candidate, in time, can be passed."""
    from tugboat import featureflags, reviewcontract
    from tugboat.brief import one_line

    if pending is None:
        return Verdict(records.UNTESTED, "the analysis was not set up with `tug analysis prepare`, so what it reviewed is not known", [])
    pending.pop("review", None)
    decisions = []
    pending["decisions"] = decisions

    def check(rule, expected, actual, passed, reason):
        decisions.append([rule, str(expected), str(actual), "passed" if passed else "failed", reason])
        return passed

    digest = reviewer_digest(repo, pending.get("review_surface"))
    if not check("Reviewer definition", pending.get("reviewer_digest"), digest,
                 bool(digest and pending.get("reviewer_digest") == digest), "The approved definition must stay unchanged."):
        return blocked("the approved reviewer is missing or changed since preparation", pending)
    report = require_object(given, "the review")
    proof = None
    if "proof" in report:
        if set(report) != {"proof", "response"}:
            raise DataError("Expected a review response and its host confirmation.")
        proof = require_object(report["proof"], "review confirmation")
        report = require_object(report["response"], "review response")

    request = pending.get("request")
    if not request or pending.get("request_digest") != reviewcontract.identity(request):
        raise DataError("Missing or changed request. Prepare a fresh review.")
    reviewcontract.validate_request(request, pending["task"], pending["commit"], pending["team_repo_revision"])
    if (request["run"] != pending["preparation_id"] or request["base"] != pending["base"]
            or request["prompt"] != digest or request["paths"] != pending["files"]
            or request["feature_flags"] != pending["feature_flag_rules"]):
        raise DataError("Review scope changed since preparation.")
    reviewed = set(reviewcontract.validate_response(request, report))
    complete = report["complete"]
    findings = list(report["findings"])
    reason = one_line(report["reason"], 400) if report["reason"] else None
    flag_checks = pending.get("feature_flag_rules", [])

    def incomplete(problem: str) -> Verdict:
        verdict = blocked(problem, pending)
        return verdict._replace(findings=findings) if verdict.feature_flag_blocked else Verdict(records.UNTESTED, problem, findings)

    check("Report structure", "Required fields and types", "Accepted", True, "A valid report can still contain findings.")
    head = _ask(repo, "rev-parse", "HEAD")
    started = datetime.fromisoformat(pending["started_at"].replace("Z", "+00:00"))
    if not check("Candidate", pending["commit"], head, head == pending["commit"], "Evidence applies to the prepared commit."):
        return Verdict(records.UNTESTED, "the candidate changed while it was reviewed: a new commit was made", [])
    evidence = reviewcontract.capture(request, report)
    if proof is not None:
        from tugboat import teamcopy
        from tugboat.address import parse_team_repo_address

        evidence["proof"] = proof
        team = teamcopy.read_state(repo)
        if not team:
            raise DataError("Missing team state. Run `tug sync` before verification.")
        address = parse_team_repo_address(team["team_repo"])
        reviewcontract.verify(evidence, address, pending["repo"], pending.get("review_surface", "claude-code"))
    pending["review"] = evidence
    prompts = review_prompts(repo, pending.get("review_surface"))
    if not check("Review prompts", pending.get("review_prompts"), prompts,
                 bool(prompts and prompts == pending.get("review_prompts")), "The skill and contracts must stay unchanged."):
        return incomplete("review prompts changed or are unavailable. Run tug sync and prepare a fresh review")
    if gap := dependency_gap(repo, head, request.get("dependencies")):
        return incomplete(gap)
    tracked = _tracked_state(repo)
    if not check("Tracked files", pending["tracked"], tracked, tracked == pending["tracked"], "Files must stay unchanged during review."):
        return incomplete("files in the repo changed while the review ran")
    elapsed = (now or datetime.now(timezone.utc)) - started
    if not check("Timeout", f"At most {LIMIT_MINUTES} minutes", f"{elapsed.total_seconds():.3f} seconds",
                 elapsed <= timedelta(minutes=LIMIT_MINUTES), "Late reviews cannot pass."):
        return incomplete(f"the review took longer than {LIMIT_MINUTES} minutes")
    if not check("Completeness", True, complete, complete, "The reviewer must confirm completion."):
        return incomplete(f"the reviewer called its review incomplete: {reason or 'no reason given'}")
    missed = [path for path in pending["files"] if path not in reviewed]
    if not check("Reported coverage", len(pending["files"]), len(pending["files"]) - len(missed), not missed,
                 "The reviewer must list every changed file. Actual reads are unverified."):
        listed = ", ".join(missed[:5]) + (f" and {len(missed) - 5} more" if len(missed) > 5 else "")
        return incomplete(f"the review did not cover every changed file: {listed}")
    warnings, blockers = featureflags.evaluate(repo, pending["commit"], flag_checks, report.get("feature_flags", []))
    if flag_checks:
        check("Feature flags", "No blockers", len(blockers), not blockers, "Required remote flags need evidence.")
    if blockers:
        return Verdict(records.BLOCKED, one_line("Required remote feature flags were not verified. " + ". ".join(blockers), 500), findings, True)
    findings.extend(warnings)
    # Tugboat's own findings: an added dependency that the tech radar holds, and what the stores will see.
    for key in ("radar_findings", "store_findings"):
        findings = findings + [finding for finding in pending.get(key, []) if isinstance(finding, dict)]
    if not check("Host confirmation", "Signed response", "Verified" if proof else "Unavailable", proof is not None,
                 "Only a confirmed response can complete a review."):
        return Verdict(records.UNTESTED, "The host did not confirm the reviewer response. Findings are unverified.", findings)
    check("Review outcome", "No findings", len(findings), not findings, "Any finding fails the review.")
    return Verdict(records.FAILED if findings else records.PASSED, None, findings)


def read_pending(repo: Path) -> dict[str, Any] | None:
    try:
        data = read_json_file(_folder(repo) / PENDING)
    except DataError:
        return None
    return data if isinstance(data, dict) and data.get("schema") == "tug.analysis-pending/1" else None


MANUAL_REVIEW = "Ask another reviewer for a manual review of this commit. Keep automated verification blocked."


def next_action(status: str, reason: str | None) -> str:
    if status == records.FAILED:
        return "Show the findings to the developer, and let them choose what happens next."
    if status == records.PASSED:
        return "Write the acceptance report."
    if status == records.BLOCKED:
        return MANUAL_REVIEW
    return f"Run the code analysis again: {reason}."[:500]


def record(
    repo: Path,
    address,  # noqa: ANN001
    verdict: Verdict,
    *,
    key: str | None = None,
    session: str | None = None,
    surface: str | None = None,
    pending: dict[str, Any] | None = None,
    reviewed: list[str] | None = None,
) -> str:
    """Write the analysis report and an "analysis-done" event for the task this machine holds."""
    from tugboat import checkrun, featureflags, recordcheck, teamcopy
    from tugboat.brief import one_line
    from tugboat.taskstart import _base_record

    found = checkrun.held_task(repo, address, key)
    if found is None:
        raise TugError("this machine holds no task in this repo, so the analysis has nothing to belong to. `tug task start` starts one.")
    state, now = found
    commit = git("rev-parse", "HEAD", cwd=repo)
    if pending and (verdict.findings or pending.get("review") or verdict.status in {records.PASSED, records.FAILED}) and pending["commit"] != commit:
        raise TugError("the candidate changed after review. Run `tug analysis prepare` again.")
    branch = _ask(repo, "symbolic-ref", "--quiet", "--short", "HEAD")
    revision = teamcopy.read_state(repo)["revision"]
    if pending and pending.get("review"):
        active = read_pending(repo)
        if not active or active["preparation_id"] != pending["preparation_id"] or any(
            item.record.get("review", {}).get("request", {}).get("run") == pending["preparation_id"]
            for item in state.history
        ):
            raise TugError("This review run was replaced or already recorded.")
        if revision != pending["team_repo_revision"]:
            raise TugError("Team revision changed. Prepare a fresh review.")
    ownership = None
    if pending and "ownership" in pending and pending["commit"] == commit:
        if pending["task"] != state.task:
            raise TugError("the pending review belongs to another task. Run `tug analysis prepare` for this task first.")
        ownership = pending["ownership"]
        revision = pending["team_repo_revision"]
    author = now.login or state.claims[0].author
    moment = datetime.now(timezone.utc)
    where = {"branch": branch, "commit": commit, "session": session, "surface": surface, "team_repo_revision": revision}
    report = {
        **_base_record(records.REPORT, state.task, now.repo, state.platform, author, now.machine, moment, contract=now.contract),
        **where,
        "report": records.ANALYSIS,
        "status": verdict.status,
        "reason": verdict.reason,
        "findings": verdict.findings,
    }
    if ownership is not None:
        report["schema"] = records.schema_name(records.REPORT, records.OWNERSHIP_REPORT_VERSION[now.contract])
        report["ownership"] = ownership
    if pending and pending.get("review"):
        report["schema"] = records.schema_name(records.REPORT, records.REVIEW_VERSION[now.contract])
        report["review"] = pending["review"]
        if "proof" in report["review"]:
            from tugboat import reviewcontract

            reviewcontract.verify(report["review"], address, now.repo, pending.get("review_surface", "claude-code"))
        reviewed = [row["path"] for row in report["review"]["response"]["coverage"] if row["status"] == "inspected"]
    stored = recordcheck.write(address, report)
    count = len(report["findings"])
    summary = {records.FAILED: f"{count} finding{'' if count == 1 else 's'}", records.PASSED: "no findings in the reviewed change"}.get(verdict.status, verdict.reason)
    event = {
        **_base_record(records.EVENT, state.task, now.repo, state.platform, author, now.machine, moment, contract=now.contract),
        **where,
        "step": records.ANALYSIS_DONE,
        "results": [{"name": RESULT, "status": verdict.status, "summary": (summary or "")[:300] or None, "report": stored.record["id"]}],
        "next_action": (
            "Verify the remote flag and its owner. Then run the code analysis again."
            if verdict.feature_flag_blocked else next_action(verdict.status, verdict.reason)
        ),
        "agent": {"produced": False, "files": []},
    }
    recordcheck.write(address, event)
    from tugboat import taskreport

    taskreport.refresh(address, report, repo=repo, pending=pending, reviewed=reviewed)
    folder = _folder(repo)
    for item in (folder / PENDING, folder / "request.json", folder / REVIEW, *folder.glob("*.diff")):
        try:
            item.unlink()
        except OSError:
            pass
    saved = f"Recorded the analysis of {state.task['key']} at commit {commit[:12]}: {verdict.status}{f', {summary}' if summary else ''}. On this machine until it is published."
    lines = [saved]
    if verdict.status == records.BLOCKED and not verdict.feature_flag_blocked:
        lines.append(event["next_action"])
    if "review" in report:
        from tugboat.reviewcontract import provenance

        lines.append(provenance(report["review"]))
        if count and verdict.status in {records.BLOCKED, records.UNTESTED}:
            lines.append(f"Findings retained from the incomplete review: {count}.")
    if ownership is not None:
        lines.extend(ownership_lines(ownership))
    lines.extend(f"Warning ({item['rule']}). {one_line(item['detail'], 500)}" for item in report["findings"] if item["title"] == featureflags.TITLE)
    return "\n".join(lines)


def blocked(reason: str, pending: dict[str, Any] | None = None) -> Verdict:
    from tugboat import featureflags
    from tugboat.brief import one_line

    required = featureflags.required_rules(pending.get("feature_flag_rules", [])) if pending else []
    if required:
        message = f"Required feature flag rules were not verified ({', '.join(required)}). {reason}"
        return Verdict(records.BLOCKED, one_line(message, 500), [], True)
    return Verdict(records.BLOCKED, reason, [])

