"""The human checkpoint: after the reports, the developer chooses what happens next.

`tug checkpoint show` puts the three reports of the current commit side by
side (the checks, the code analysis, the acceptance report), with one
recommendation and the other choices, the records waiting to be published,
and the notes and decision records the agent drafted. It saves the
question in a checkpoint record, so that a later session, or another
machine, still knows that the developer owes an answer.

`tug checkpoint choose` records the developer's choice. Only an explicit
choice counts: silence, a greeting, or a timeout selects nothing, and the
question stays open. The five choices:

- inspect-findings: go through the findings and the blockers in detail.
- fix-findings: one correction, of one finding or one named problem. Then
  the checks, the analysis, and the acceptance report run again, before
  the next checkpoint.
- leave-unchanged: the code stays as it is; the findings stay visible.
- pause: stop here; the task stays held.
- switch-task: go to another task.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import re
from typing import Any, NamedTuple

from tugboat import records
from tugboat.errors import TugError

STEPS = (("checks", "checks"), ("analysis", "code analysis"), ("acceptance", "acceptance report"))
WORDS = {
    "inspect-findings": "inspect the findings",
    "fix-findings": "fix one finding",
    "leave-unchanged": "leave the code unchanged",
    "pause": "pause",
    "switch-task": "switch task",
}


class View(NamedTuple):
    task: dict[str, str]
    reports: dict[str, Any]  # name -> Result or None, for the current commit
    missing: tuple[str, ...]  # reports that are not there, or stale, for the current commit
    recommended: str | None  # one of the choices, or None when a report must run first
    reason: str
    alternatives: tuple[str, ...]
    findings: tuple[dict[str, Any], ...]  # the analysis findings, numbered from 1 in this order
    unmet: tuple[str, ...]  # acceptance criteria that are not met, blocked, or unverified
    unpublished: int
    drafts: tuple[str, ...]  # notes and decision records waiting to be proposed
    commit: str
    exceptions: tuple[str, ...] = ()
    review_plan: tuple[str, ...] = ()
    delegation_snapshot: dict | None = None
    delegation_lines: tuple[str, ...] = ()
    criteria: tuple[dict, ...] = ()
    review: dict | None = None
    state: Any = None
    verification: str | None = None
    fingerprint: str = ""
    outcomes: tuple[str, ...] = ()

    @property
    def verification_by_id(self) -> dict[str, str]:
        outcomes = self.outcomes or (records.UNTESTED,) * len(self.criteria)
        return {item["id"]: status for item, status in zip(self.criteria, outcomes, strict=True)}


def finding_id(finding):
    from tugboat.taskreport import identity

    return "F-" + identity(finding)[:16]


def pending(view):
    """The stored question identifies both the evidence and this particular decision."""
    if view.state.pending_choice != question(view):
        return None
    return next((item.record["id"] for item in reversed(view.state.history)
                 if item.record.get("step") == records.CHECKPOINT), None)


def _report(state, result) -> dict[str, Any] | None:  # noqa: ANN001
    if result is None or result.report is None:
        return None
    return next((item.record for item in state.history if item.record.get("id") == result.report), None)


def _untracked(repo: Path):
    """Hash untracked files without following links or retaining file contents."""
    from hashlib import file_digest
    from tugboat.gitrun import git

    files = []
    for name in git("ls-files", "--others", "--exclude-standard", "-z", cwd=repo).split("\0"):
        if not name:
            continue
        path = repo / name
        try:
            if path.is_symlink():
                value = str(path.readlink())
            elif path.is_file():
                with path.open("rb") as stream:
                    value = file_digest(stream, "sha256").hexdigest()
            else:
                raise TugError("Cannot verify an untracked special file or repository. Review git status first.")
            files.append((name, path.lstat().st_mode, value))
        except OSError as error:
            raise TugError("An untracked file changed or is unreadable. Check git status and reopen the checkpoint.") from error
    return files


def build(repo: Path, address, state, now) -> View:  # noqa: ANN001
    """The checkpoint of the task this machine holds, for the commit that is checked out."""
    from tugboat import acceptance, capture, decisions, delegation, detect, paths, recordstore, risks, taskstate
    from tugboat.gitrun import git

    commit = git("rev-parse", "HEAD", cwd=repo)
    current = taskstate.compute(
        state.history, state.task, now.repo, observed=acceptance.observation(repo, state.task), commit=commit, team_repo_revision=now.team_repo_revision,
        rules_changed=taskstate.rules_changed_in(paths.team_repo_clone(address), now.platform, state.task["key"]), same_content=taskstate.same_content_in(repo),
        evidence_cutoff=taskstate.cutoff(),
    )  # fmt: skip
    if current is None:
        raise TugError("The task history is unavailable. Resume the task before checking the candidate.")
    results = {}
    for result in current.results:
        if result.current and (result.kind == records.CHECKS or result.name in {"build", "test", "lint", "analysis", "acceptance"}):
            try:
                delegation.validate_result(_report(current, result), result, current.task, now.repo, commit)
            except TugError as error:
                result = result._replace(stale=(str(error),))
        results[result.name] = result
    reports: dict[str, Any] = {}
    missing = []
    checks = [result for result in results.values() if result.kind == records.CHECKS or result.name in {"build", "test", "lint"}]
    reports["checks"] = checks or None
    if not checks or any(not result.current for result in checks):
        missing.append("checks")
    for name in ("analysis", "acceptance"):
        result = results.get(name)
        reports[name] = result
        if result is None or not result.current:
            missing.append(name)
    analysis_report = _report(current, reports["analysis"]) if reports["analysis"] is not None else None
    findings = tuple(analysis_report["findings"]) if analysis_report and reports["analysis"].current else ()
    acceptance_report = _report(current, reports["acceptance"]) if reports["acceptance"] is not None else None
    if acceptance_report and reports["acceptance"].current:
        try:
            acceptance.revalidate(repo, address, current, acceptance_report)
        except TugError as error:
            reports["acceptance"] = reports["acceptance"]._replace(stale=(str(error),))
            missing.append("acceptance")
    if reports["acceptance"]:
        results["acceptance"] = reports["acceptance"]
    current = current._replace(results=tuple(results.values()))
    unmet = tuple(f"{item['status']}: {item['text']} {item.get('gap') or ''}".strip() for item in (acceptance_report or {}).get("criteria", []) if item["status"] in {records.NOT_MET, records.BLOCKED, records.UNVERIFIED}) if acceptance_report and reports["acceptance"].current else ()

    statuses = [result.status for result in checks if result.current] + [reports[name].status for name in ("analysis", "acceptance") if reports[name] is not None and reports[name].current]
    review_plan = ()
    snapshot = None
    proof = []
    security = verification = None
    criteria = tuple((acceptance_report or {}).get("criteria", []))
    if not missing:
        from tugboat import acceptanceverify, analysis, hostfiles, reviewplan, securityreview
        from tugboat.gitrun import GitError

        entry = hostfiles.repo_entry(repo, address)
        base = analysis.candidate_base(repo, state, entry.get("default_branch") if entry else None)
        try:
            files = reviewplan.changed_files(repo, base, commit) if base else ()
        except GitError:
            files = ()
        plan = reviewplan.evaluate(address, files, candidate=(repo, base, commit) if files else None)
        try:
            snapshot = delegation.snapshot(repo, address, state, now, commit, base, plan, reports, files)
            proof, security, verification = delegation.status(repo, address, snapshot, criteria)
        except TugError as error:
            proof = [f"Delegation unverified. {error}"]
        if not proof:
            proof = [f"{role}: delegation unverified." for role in plan.roles]
        if verification is None or (securityreview.ROLE in plan.roles and security is None):
            proof = [*proof, analysis.MANUAL_REVIEW]
        for module, label in ((analysis, "code analysis"), (acceptance, "acceptance report")):
            pending = module.read_pending(repo)
            if pending and pending.get("task") == state.task and pending.get("commit") == commit:
                snapshot = None
                statuses.append(records.BLOCKED)
                if verification:
                    # A pending replacement invalidates positive claims, never earlier failures.
                    outcomes = tuple(records.UNTESTED if value == records.PASSED else value
                                     for value in verification.outcomes)
                    verification = verification._replace(
                        status=records.UNTESTED if verification.status == records.PASSED else verification.status,
                        outcomes=outcomes,
                        lines=("Previous independent assessment (replacement pending):", *verification.lines),
                    )
                proof = [f"A new {label} is pending. Finish it before verifying delegation.",
                         "Previous results remain visible for inspection.", *proof]
        if securityreview.ROLE in plan.roles:
            security = security or securityreview.missing()
            statuses.append(security.status)
            findings += security.findings
        verification = verification or acceptanceverify.evaluate(None, None, None, criteria)
        review_plan = (
            *plan.lines(), *proof, *(security.lines if security else ()), *verification.lines,
            "Inspect the original criteria and test evidence. Request missing tests through tug checks run.",
        )
    if missing:
        recommended, reason = None, f"the {', the '.join(dict(STEPS)[name] for name in missing)} {'is' if len(missing) == 1 else 'are'} not there or not current for this commit: run {'it' if len(missing) == 1 else 'them'} first"
    elif security and security.status == records.FAILED:
        recommended, reason = "fix-findings", "the security review found a problem"
    elif verification and verification.status == records.FAILED:
        recommended, reason = "fix-findings", "the independent verifier found an unmet criterion"
    elif records.FAILED in statuses:
        recommended, reason = "fix-findings", "something failed: a check, a finding of the analysis, or a criterion that is not met"
    elif records.BLOCKED in statuses or records.UNTESTED in statuses:
        recommended, reason = "inspect-findings", "a result is blocked or untested, so nothing shows that the change works yet"
    elif verification and verification.status == records.PASSED and all(status == records.PASSED for status in statuses):
        recommended, reason = "leave-unchanged", "the current checks, required reviews and independent criterion verification passed"
    else:
        recommended, reason = "inspect-findings", "the reports do not establish independent review and acceptance verification"
    alternatives = tuple(choice for choice in WORDS if choice != recommended)

    github = detect.remote_address(repo)
    drafts = tuple(
        [f"note: {draft.title or draft.name}" for draft in capture.scan(repo, github.slug if github else None) if draft.status in {capture.NEW, capture.ACCEPTED, capture.CHANGED}]
        + [f"decision record: {draft.name}" for draft in decisions.scan(repo, github.slug if github else None) if draft.status == decisions.NEW]
    )
    unpublished = len(recordstore.unpublished(address))
    exceptions = risks.lines(address, state.task, now.repo, commit, checkout=repo)
    from tugboat.taskreport import identity

    changes = git("diff", "--no-ext-diff", "--no-textconv", "--full-index", "HEAD", "--", cwd=repo)
    fingerprint = identity([now.repo, state.task, commit, identity(changes), _untracked(repo), now.team_repo_revision, reports,
                            findings, criteria, review_plan, snapshot, exceptions, drafts])
    return View(state.task, reports, tuple(missing), recommended, reason, alternatives, findings, unmet, unpublished, drafts, commit,
                tuple(exceptions), review_plan, snapshot, tuple(proof), criteria,
                analysis_report.get("review") if analysis_report and reports["analysis"].current else None,
                current, verification.status if verification else None, fingerprint,
                verification.outcomes if verification else ())


def question(view: View) -> str:
    """The question the developer owes an answer to, as the checkpoint record keeps it."""
    if view.recommended is None:
        prompt = f"Run the missing reports first: {view.reason}. Inspect or name one repair."
    else:
        others = ", ".join(WORDS[choice] for choice in view.alternatives)
        prompt = f"Recommended: {WORDS[view.recommended]}, because {view.reason}. Or: {others}."
    return f"{prompt[:420]} [evidence {view.fingerprint}]"


def render(view: View) -> list[str]:
    from tugboat.brief import one_line

    lines = [f"Checkpoint of {view.task['key']} at commit {view.commit[:12]}:"]
    checks = view.reports["checks"]
    if checks:
        lines.append("  Checks: " + ", ".join(f"{result.name} {'stale' if not result.current else result.status}" for result in checks))
    else:
        lines.append("  Checks: not run for this task")
    for name, label in STEPS[1:]:
        result = view.reports[name]
        if result is None:
            lines.append(f"  {label.capitalize()}: not done")
        else:
            lines.append(f"  {label.capitalize()}: {'stale' if not result.current else result.status}{f'. {one_line(result.summary, 200)}' if result.summary else ''}")
            if result.stale:
                lines.append("  Reason: " + " and ".join(result.stale))
    for result in [*(checks or []), view.reports["analysis"], view.reports["acceptance"]]:
        if result:
            reason = " and ".join(result.stale) or f"current for {result.commit[:12]} under policy {result.team_repo_revision[:12]}"
            lines.append(f"  {result.name} evidence {result.report or 'unavailable'} — {reason}")
    if pending(view):
        lines.append("  The previous question still awaits your choice.")
    elif view.state.pending_choice:
        lines.append("  Evidence changed. The previous question has expired.")
    lines.extend("  " + line for line in view.review_plan)
    lines.extend("  " + line for line in view.exceptions)
    if view.review:
        from tugboat.reviewcontract import provenance

        lines.append("  " + provenance(view.review))
        for row in view.review["response"]["coverage"]:
            if row["status"] != "inspected":
                lines.append(f"  {row['status']} {row['path']}: {one_line(row['reason'], 500)}")
        for item in view.review["response"].get("questions", []):
            lines.append(f"  Open question ({item['path']}): {one_line(item['question'], 500)}")
            lines.append(f"  Next check: {one_line(item['next_check'], 500)}")
        for flag in view.review["response"]["feature_flags"]:
            lines.append(f"  Flag {flag['name']} (remote={flag['remote']}), {flag['owner']}, {flag['gate']}: {', '.join(flag['paths'])}")
    for number, finding in enumerate(view.findings, start=1):
        line = f":{finding['line']}" if finding["line"] else ""
        where = f" ({finding['path']}{line})" if finding["path"] else ""
        lines.append(f"  Finding {number}, {finding['severity']}: {one_line(finding['title'], 160)}{where}")
        lines.append(f"    ID {finding_id(finding)}")
        if "next_check" in finding:
            from tugboat.reviewcontract import EXTRA

            for key in (*EXTRA, "rule", "detail"):
                if finding[key] is not None:
                    lines.append(f"    {key.replace('_', ' ').capitalize()}: {one_line(finding[key], 2000)}")
        elif "evidence" in finding:
            lines.append(f"    Security rule {finding['rule']}: {finding['detail']}")
            lines.append(f"    Evidence: {finding['evidence']}")
    for item in view.unmet:
        lines.append(f"  Criterion {one_line(item, 200)}")
    if view.recommended is None:
        lines.append(f"Before other choices: {view.reason}.")
        lines.append("You can still inspect the findings or fix one named problem.")
    else:
        lines.append(f"Recommended: {WORDS[view.recommended]}, because {view.reason}.")
        lines.append("Or: " + "; ".join(WORDS[choice] for choice in view.alternatives) + ".")
    if view.missing:
        lines.append(f"Earlier findings remain in `tug task report {view.task['key']}`.")
        steps = {"checks": "tug checks run", "analysis": "tug-analyse-code", "acceptance": "tug-acceptance-report"}
        lines.append(f"Next: {steps[view.missing[0]]}. Reopen the checkpoint before repeating another step.")
    if view.recommended != "leave-unchanged" or view.findings or view.exceptions:
        lines.append("Residual risk: findings, exceptions and gaps listed above remain open. A choice cannot clear them.")
    else:
        lines.append("Residual risk: behaviour outside the tested scope remains unknown.")
    if view.unpublished:
        lines.append(f"Records waiting to be published: {view.unpublished}. `tug records publish` publishes them after the developer says yes.")
    for draft in view.drafts:
        lines.append(f"Drafted, not yet proposed: {one_line(draft, 160)}. `tug capture propose` or `tug decision propose` opens the pull request.")
    lines.append("Nothing is chosen until the developer says which. Silence or a greeting chooses nothing.")
    return lines


def save_question(address, state, now, view: View, repo: Path) -> str:  # noqa: ANN001
    """Keep the open question in a checkpoint record, so that the brief shows it in later sessions too."""
    from tugboat import recordcheck, taskstate, teamcopy
    from tugboat.taskstart import _base_record

    if previous := pending(view):
        return previous
    if state.step is None:
        raise TugError("Start or resume this task before choosing.")
    saved = taskstate.checkpoint_state(state)
    saved["pending_choice"] = question(view)
    event = {
        **_base_record(records.EVENT, state.task, now.repo, state.platform, now.login or state.claims[0].author, now.machine, datetime.now(timezone.utc), contract=now.contract),
        "branch": _branch(repo),
        "commit": view.commit,
        "session": None,
        "surface": None,
        "team_repo_revision": teamcopy.read_state(repo)["revision"],
        "step": records.CHECKPOINT,
        "results": [],
        "next_action": "Wait for the developer's choice.",
        "agent": {"produced": False, "files": []},
        "state": saved,
    }
    from tugboat import questions

    recordcheck.write(address, event, keep=True)
    from tugboat import taskreport

    taskreport.refresh(address, event, repo=repo, notes=(*view.exceptions, *view.delegation_lines))
    questions.remember(address, event, now.contract)
    return event["id"]


def _branch(repo: Path) -> str | None:
    from tugboat.gitrun import GitError, git

    try:
        return git("symbolic-ref", "--quiet", "--short", "HEAD", cwd=repo) or None
    except GitError:
        return None


def is_a_choice(said: str) -> bool:
    """False for words that choose nothing: nothing at all, a greeting, a thank-you, a bare yes or ok."""
    return records.explicit_answer(said) and not re.fullmatch(
        r"(?:[\W_]*(?:ok(?:ay)?|yes|sure|thanks?|thank you|hello|hi|hey|please|go ahead|sounds good))+[\W_]*",
        said, re.IGNORECASE,
    )


def _words(text: str) -> str:
    return " ".join(text.casefold().split()).strip(" .!,")


def _matches_choice(view, choice, said, finding, detail):
    """Accept one direct instruction. Never infer an action from an acknowledgement."""
    text = _words(said)
    text = re.sub(r"^(?:please |let us |let's )", "", text)
    text = re.sub(r",? please$", "", text)
    if choice != "fix-findings":
        alternatives = {
            "inspect-findings": r"inspect(?: (?:the )?(?:findings|blockers|results))?",
            "leave-unchanged": r"(?:leave|keep)(?: it| the code)? (?:unchanged|as (?:it )?is)(?: for now)?",
            "pause": r"pause(?: here| the work| the task| for now)?",
            "switch-task": r"switch(?: to another task| tasks?| to a different task)?",
        }
        return text == choice or bool(re.fullmatch(alternatives[choice], text))

    match = re.fullmatch(r"(?:fix|repair|fix-findings) (.+)", text)
    if not match:
        return False
    target = match[1]
    if finding is None:
        # Named problems cannot bypass the displayed finding lookup.
        if re.fullmatch(r"(?:the )?(?:finding[s]? )?(?:number )?#?(?:[0-9]+|f-[0-9a-f]+)", target):
            return False
        if target in {"it", "that", "this", "everything", "all", "that finding", "the finding", "this finding"}:
            return False
        problem = re.sub(r"^(?:fix|repair) ", "", _words(detail))
        return target == problem and not re.search(r"[;!?]|\b(?:and|or|then|also)\b", target)
    if len(view.findings) == 1 and target in {"that finding", "the finding", "this finding"}:
        return True
    target = re.sub(r"^(?:the )?finding (?:number )?#?|^#", "", target)
    if target.isdecimal() or target.startswith("f-"):
        return target in {str(finding), finding_id(view.findings[finding - 1]).casefold()}
    # A description must uniquely identify a title. Reject unrelated or multiple targets.
    if re.search(r"[;!?]|\b(?:and|or|then|also|not|never|except)\b", target):
        return False
    terms = set(re.findall(r"\w+", target)) - {"the", "of", "a", "in"}
    matches = [n for n, item in enumerate(view.findings, 1)
               if terms <= set(re.findall(r"\w+", _words(item["title"])))]
    return matches == [finding] and (len(terms) >= 2 or target == _words(view.findings[finding - 1]["title"]))


def choose(repo: Path, address, state, now, view: View, choice: str, *, said: str, snapshot: str, finding: str | int | None = None, detail: str | None = None, session: str | None = None, surface: str | None = None) -> str:  # noqa: ANN001
    """Record the developer's choice. Raises TugError when what was said chooses nothing, or the choice is not complete."""
    from tugboat import recordcheck, teamcopy
    from tugboat.taskstart import _base_record

    if choice not in WORDS:
        raise TugError(f"'{choice}' is not a choice. The choices: {', '.join(WORDS)}.")
    if not is_a_choice(said):
        raise TugError("what the developer said chooses nothing: silence, a greeting, or a bare yes is no choice. Ask again, and wait.")
    if view.recommended is None and choice not in {"inspect-findings", "fix-findings"}:
        raise TugError(f"the reports are not all current for this commit ({view.reason}). Run them, then the checkpoint again.")
    if not snapshot or snapshot != pending(view):
        raise TugError("The displayed checkpoint is missing, changed or already answered. Run `tug checkpoint show` again.")
    if choice != "fix-findings" and finding is not None:
        raise TugError("Only a repair can select a finding.")
    note = detail.strip() if detail else None
    binding = f"Checkpoint {snapshot}"
    if choice == "fix-findings":
        if (finding is not None) == bool(note):
            raise TugError("a repair covers one correction: name the finding with --finding N, or the one problem with --detail.")
        if finding is not None:
            matches = [n for n, item in enumerate(view.findings, 1)
                       if str(finding) in {str(n), finding_id(item)}]
            if len(matches) != 1:
                raise TugError(f"there is no finding {finding}. The checkpoint lists {len(view.findings)}.")
            finding = matches[0]
            picked = view.findings[finding - 1]
            binding += f" {finding_id(picked)}"
            note = f"finding {finding}: {picked['title']}"
        next_action = f"Fix {note}, and nothing else. Commit it, then run the checks, the code analysis, and the acceptance report again. Repeat all required independent reviews before the next checkpoint."
    else:
        next_action = {
            "inspect-findings": "Go through the findings and the blockers with the developer, in detail.",
            "leave-unchanged": "The code stays as it is. The findings and the open criteria stay visible.",
            "pause": "Paused by the developer. Take the task up again when they say so.",
            "switch-task": "The developer switched to another task. `tug task release` hands this one over, when they want that.",
        }[choice]
    if not _matches_choice(view, choice, said, finding, detail):
        raise TugError("The reply must explicitly match one action and its target. Ask for a direct choice, such as 'Pause' or 'Fix finding 1'.")
    event = {
        **_base_record(records.EVENT, state.task, now.repo, state.platform, now.login or state.claims[0].author, now.machine, datetime.now(timezone.utc), contract=now.contract),
        "branch": _branch(repo),
        "commit": view.commit,
        "session": session,
        "surface": surface,
        "team_repo_revision": teamcopy.read_state(repo)["revision"],
        "step": records.CHOICE_MADE,
        "results": [],
        "next_action": next_action[:500],
        "agent": {"produced": False, "files": []},
        "choice": {"selected": choice, "detail": (binding + (f" — {note}" if note else ""))[:500]},
    }
    recordcheck.write(address, event)
    from tugboat import taskreport

    taskreport.refresh(address, event, repo=repo)
    return f"Recorded the developer's choice for {state.task['key']}: {WORDS[choice]}{f' ({note})' if note else ''}. Next: {next_action}"
