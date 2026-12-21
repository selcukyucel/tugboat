"""The QA handoff pack: what a tester needs to test one story at one commit.

The pack lists what changed, each acceptance criterion with its status and
evidence, the risk areas, suggested exploratory tests, the build to
install, and the state of the feature flags the change uses.

Who writes what:

- Tugboat gives the facts it holds and does not let them be changed: the
  commit, the criteria with their statuses and evidence from the
  acceptance report recorded for this commit, and the results of the
  checks and the analysis. A result that is not passed, or that no longer
  counts for this commit, becomes a risk line by itself, so a pack never
  reads better than the task stands.
- The agent writes what only it can: what changed in a tester's words, the
  risk areas, the exploratory tests, the build, and the feature flags. It
  names a build or a flag only when one exists.

The pack is a report record, bound to the commit, kept with the task's
other records and published with them. A readable page is written beside
it in the repo's local folder. The developer can use the page as a manual
comment draft through the skill `tug-post-comment`.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NamedTuple

from tugboat import apprepo, records
from tugboat.errors import DataError, TugError
from tugboat.gitrun import GitError, git
from tugboat.validate import require_exact_fields, require_list, require_object

PAGES = "reports"
FIELDS = frozenset({"changes", "risks", "exploratory_tests", "build", "feature_flags"})
MAX_RISKS = 30
_STATUS_WORDS = {records.FAILED: "failed", records.BLOCKED: "blocked", records.UNTESTED: "untested"}


class Facts(NamedTuple):
    """What Tugboat knows about the task's candidate. Worked out from the machine alone."""

    state: Any  # the task's state at this commit
    now: Any  # where this machine stands
    commit: str
    base: str | None  # what the change is compared with; None when it cannot be told
    files: tuple[str, ...]  # the files changed since the base
    acceptance: dict[str, Any]  # the acceptance report recorded for this commit
    results: tuple[Any, ...]  # the newest result of each check, with what makes one stale
    verification: dict[str, str]
    reviews: tuple[str, ...] = ()


def _ask(repo: Path, *args: str) -> str | None:
    try:
        return git(*args, cwd=repo, timeout=30.0) or None
    except GitError:
        return None


def facts(repo: Path, address, key: str | None, default_branch: str | None) -> Facts:  # noqa: ANN001
    """The candidate's facts. Raises TugError when no pack can be made for it."""
    from tugboat import analysis, checkrun, checkpoint

    found = checkrun.held_task(repo, address, key)
    if found is None:
        raise TugError("this machine holds no task in this repo. `tug task start` starts one.")
    held, now = found
    if git("status", "--porcelain", "--untracked-files=no", cwd=repo):
        raise TugError("tracked files have changes that are not committed. A pack describes a commit: commit first, then make it.")
    view = checkpoint.build(repo, address, held, now)
    state, commit = view.state, view.commit
    accepted = view.reports["acceptance"]
    if accepted is None:
        raise TugError("there is no acceptance report for this task yet. The pack takes each criterion's status and evidence from it: run the skill `tug-acceptance-report` first.")
    if not accepted.current:
        raise TugError(f"the acceptance report no longer counts for this commit ({' and '.join(accepted.stale)}). Run the skill `tug-acceptance-report` again first.")
    report = next((item.record for item in state.history if item.record["id"] == accepted.report), None)
    if report is None:
        raise TugError("the acceptance report's record is not on this machine. Run the skill `tug-acceptance-report` again first.")
    base = analysis.candidate_base(repo, state, default_branch)
    listed = _ask(repo, "diff", "--name-only", "--no-renames", base, "HEAD") if base else None
    files = tuple(path for path in (listed or "").splitlines() if path)
    from tugboat import assumptions

    reviews = [f"Independent acceptance verification: {view.verification or 'unavailable'}.",
               f"Acceptance report {report['id']}.", *view.exceptions]
    if view.missing:
        reviews.append(view.reason)
    reviews.extend(assumptions.alerts(repo, address, held.task["key"]))
    reviews.extend(f"{checkpoint.finding_id(item)} {item['severity']} — {item['title']}" for item in view.findings)
    reviews.extend(view.review_plan)
    return Facts(state, now, commit, base, files, report, tuple(state.results), view.verification_by_id, tuple(reviews))


def render_facts(found: Facts) -> str:
    """What `tug qa-pack prepare` prints for the agent."""
    from tugboat import acceptance

    task = found.state.task["key"]
    lines = [f"QA pack for {task}, commit {found.commit[:12]}" + (f", compared with {found.base[:12]}." if found.base else ".")]
    if found.files:
        lines.append(f"Changed files ({len(found.files)}):")
        lines += [f"  {path}" for path in found.files[:200]]
        if len(found.files) > 200:
            lines.append(f"  and {len(found.files) - 200} more")
    else:
        lines.append("Changed files: not known (no base to compare with). Read the commits of the task yourself.")
    report = found.acceptance
    if report["blocked_reason"]:
        lines.append(f"Acceptance criteria: none, because {report['blocked_reason']}.")
    else:
        lines.append("Acceptance criteria after independent verification:")
        for number, item in enumerate(report["criteria"], start=1):
            evidence = f" Evidence: {item['evidence']}" if item["evidence"] else ""
            status = records.qa_status(item, found.verification)
            lines.append(f"  {number}. [{status}] {item['text']}{evidence}")
            lines.append(f"     ID {item['id']} · Author {item['status']} · Verifier {found.verification[item['id']]}")
            if detail := acceptance.citation(item):
                lines.append(f"     {detail}")
    lines.extend(found.reviews)
    lines.append("Results at this commit:")
    for result in found.results:
        state = f"stale, because {' and '.join(result.stale)}" if result.stale else result.status
        lines.append(f"  {result.name}: {state}" + (f". {result.summary}" if result.summary else ""))
    lines.append("Tugboat adds a risk line for each result that is not passed. Write the rest, then run `tug qa-pack record` with the JSON on standard input.")
    return "\n".join(lines)


def _risks_from_results(found: Facts) -> list[str]:
    """A line for each result that does not count as passed now, and for each criterion that is not met."""
    lines = []
    for result in found.results:
        if result.stale:
            lines.append(f"The {result.name} result does not count for this commit: {' and '.join(result.stale)}.")
        elif result.status != records.PASSED:
            summary = f" {result.summary}" if result.summary else ""
            lines.append(f"The {result.name} result is {_STATUS_WORDS.get(result.status, result.status)} at this commit.{summary}")
    report = found.acceptance
    if report["blocked_reason"]:
        lines.append(f"The story has no acceptance criteria to test against: {report['blocked_reason']}.")
    for number, item in enumerate(report["criteria"], start=1):
        status = records.qa_status(item, found.verification)
        if status in {records.NOT_MET, records.BLOCKED, records.UNVERIFIED}:
            lines.append(f"Criterion {number} is {status.replace('-', ' ')}: {item['text']}")
    lines.extend(found.reviews)
    from tugboat.brief import one_line

    return [one_line(line, 300) for line in lines]


def build_report(found: Facts, given: object, *, branch: str | None, session: str | None, surface: str | None, team_repo_revision: str) -> dict[str, Any]:
    """The pack as a report record: Tugboat's facts and the agent's part. Raises DataError for what the agent gave."""
    from tugboat.taskstart import _base_record

    written = require_object(given, "the pack")
    require_exact_fields(written, required=FIELDS, label="the pack")
    theirs = require_list(written["risks"], "the pack risks", maximum=MAX_RISKS)
    # Tugboat's lines first: when there are too many, the agent's are cut, never the facts.
    facts = _risks_from_results(found)
    if len(facts) > MAX_RISKS:
        facts = facts[:MAX_RISKS - 1] + ["Additional limitations omitted. Inspect the criteria and checkpoint before handoff."]
    risks = (facts + list(theirs))[:MAX_RISKS]
    state, now = found.state, found.now
    author = now.login or state.claims[0].author
    report = {
        **_base_record(records.REPORT, state.task, now.repo, state.platform, author, now.machine, datetime.now(timezone.utc), contract=now.contract),
        "branch": branch,
        "commit": found.commit,
        "session": session,
        "surface": surface,
        "team_repo_revision": team_repo_revision,
        "schema": records.write_schema(records.REPORT, now.contract, records.QA_PACK),
        "report": records.QA_PACK,
        "verification": found.verification,
        "acceptance_id": found.acceptance["id"],
        "changes": written["changes"],
        **{key: found.acceptance[key] for key in ("source", "source_digest", "criteria", "blocked_reason")},
        "risks": risks,
        "exploratory_tests": written["exploratory_tests"],
        "build": written["build"],
        "feature_flags": written["feature_flags"],
    }
    return records.validate_record(report)


def record(repo: Path, address, found: Facts, given: object, *, session: str | None = None, surface: str | None = None) -> tuple[str, Path]:  # noqa: ANN001
    """Record the pack and write its pages. Returns a sentence and the Markdown page, which is what would be posted."""
    from tugboat import acceptance, recordcheck, reportpage, taskreport, teamcopy

    acceptance.revalidate(repo, address, found.state, found.acceptance, handoff=True)
    if git("status", "--porcelain", "--untracked-files=no", cwd=repo):
        raise TugError("Tracked files changed. Commit the changes before preparing the handoff.")

    try:
        report = build_report(found, given, branch=_ask(repo, "symbolic-ref", "--quiet", "--short", "HEAD"), session=session, surface=surface, team_repo_revision=teamcopy.read_state(repo)["revision"])
    except DataError as error:
        raise TugError(f"the pack was not recorded: {error}") from error
    stored = recordcheck.write(address, report)
    taskreport.refresh(address, stored.record, repo=repo)
    pages = apprepo.local_folder(repo) / PAGES
    pages.mkdir(parents=True, exist_ok=True)
    stem = f"qa-pack-{found.commit[:12]}"
    markdown = pages / f"{stem}.md"
    markdown.write_text(reportpage.report_markdown(stored.record, found.state.story), encoding="utf-8")
    (pages / f"{stem}.html").write_text(reportpage.report_html(stored.record, found.state.story), encoding="utf-8")
    counts = f"{len(report['criteria'])} criteria, {len(report['risks'])} risk areas, {len(report['exploratory_tests'])} exploratory tests"
    return (
        f"Recorded the QA pack of {found.state.task['key']} at commit {found.commit[:12]}: {counts}. "
        "It is on this machine; `tug records publish` publishes it with the task's other records, and only the developer can post the reviewed draft manually."
    ), markdown
