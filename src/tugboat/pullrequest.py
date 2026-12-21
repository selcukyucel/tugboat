"""Pull request and check visibility: the developer's own app repo pull request, linked to the task.

The developer opens the pull request themselves. Tugboat opens none, and
makes no commit and no push in an app repo. The agent reads the pull
request and the results of its checks through its GitHub connection and
hands them to `tug pr record`, which:

- checks that the pull request is in this app repo, and takes its head
  commit as the commit the results are for;
- turns GitHub's words for each check into the four results Tugboat uses
  everywhere: a success is passed, a failure or a time-out is failed, a
  check that was cancelled, needs an action, or could not start is
  blocked, and one that is still running, was skipped, or is neutral is
  untested. GitHub's own word is kept beside it;
- records it for the task this machine holds, as a report bound to the
  pull request's head commit. The brief shows it.

The first record links the pull request to the task. A later one, for the
same pull request or another, replaces what the brief shows.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tugboat import records
from tugboat.errors import DataError, TugError
from tugboat.gitrun import GitError, git
from tugboat.validate import canonical_timestamp, require_exact_fields, require_int, require_list, require_object

_SHA = re.compile(r"^[0-9a-f]{40}$")
# GitHub's words, for a check run (its conclusion, or its status while it runs) and for a commit status (its state).
_WORDS = {
    "success": records.PASSED,
    "failure": records.FAILED,
    "timed_out": records.FAILED,
    "error": records.BLOCKED,
    "cancelled": records.BLOCKED,
    "action_required": records.BLOCKED,
    "startup_failure": records.BLOCKED,
    "stale": records.BLOCKED,
    "neutral": records.UNTESTED,
    "skipped": records.UNTESTED,
    "pending": records.UNTESTED,
    "queued": records.UNTESTED,
    "in_progress": records.UNTESTED,
    "waiting": records.UNTESTED,
    "requested": records.UNTESTED,
    "expected": records.UNTESTED,
}
_GIVEN = frozenset({"number", "url", "title", "state", "merged", "draft", "head_sha", "head_branch", "base_branch", "checks"})
_GIVEN_OPTIONAL = frozenset({"checks_error", "observed_at"})
_GIVEN_CHECK_REQUIRED = frozenset({"name", "head_sha", "attempt"})
_GIVEN_CHECK_OPTIONAL = frozenset({"status", "conclusion", "state", "url"})
MAX_NAMES = 5


def status_of(check: dict[str, Any]) -> tuple[str, str]:
    """Tugboat's result for one check, and GitHub's own word for it."""
    words = [str(check.get(key) or "").strip().lower() for key in ("conclusion", "state", "status")]
    conclusion, state, status = words
    if status and status != "completed":
        word = status
    elif conclusion:
        word = conclusion
    elif state:
        word = state
    else:
        word = "unknown"
    return _WORDS.get(word, records.UNTESTED), word[:40]


def _checks(given: object, head: str) -> list[dict[str, Any]]:
    """Take the latest attempt per source and name, independent of page order."""
    latest = {}
    for index, raw in enumerate(require_list(given, "checks", maximum=200)):
        item = require_object(raw, f"checks[{index}]")
        require_exact_fields(item, required=_GIVEN_CHECK_REQUIRED, optional=_GIVEN_CHECK_OPTIONAL, label=f"checks[{index}]")
        if item["head_sha"] != head:
            raise DataError("check head_sha differs from the pull request head. Refresh both check sources.")
        name = records._line(item["name"], "check name", 200)
        attempt = require_int(item["attempt"], "check attempt", minimum=1, maximum=2**63 - 1)
        source = "status" if "state" in item else "run"
        if (source == "run" and "status" not in item) or (source == "status" and ("status" in item or "conclusion" in item)):
            raise DataError("supply a check run status or a commit state separately")
        if source == "run" and item["status"] not in ("completed", "queued", "in_progress", "waiting", "requested", "pending", "expected"):
            raise DataError("a check run needs its current status")
        status, word = status_of(item)
        check = {"name": name, "source": source, "attempt": attempt,
                 "status": status, "conclusion": word, "url": item.get("url") or None}
        previous = latest.get((source, name))
        if previous and previous["attempt"] == attempt and previous != check:
            raise DataError("conflicting results for the same check attempt")
        if not previous or previous["attempt"] < attempt:
            latest[source, name] = check
    return list(latest.values())


def build_report(given: object, *, state, now, team_repo_revision: str, session: str | None, surface: str | None) -> dict[str, Any]:  # noqa: ANN001
    """The report from what the agent read. Raises DataError for what it gave."""
    from tugboat.taskstart import _base_record

    pr = require_object(given, "the pull request")
    require_exact_fields(pr, required=_GIVEN, optional=_GIVEN_OPTIONAL, label="the pull request")
    head = pr["head_sha"]
    if not isinstance(head, str) or not _SHA.fullmatch(head):
        raise DataError("head_sha must be the full commit ID of the pull request's head")
    if pr["state"] not in {"open", "closed"} or not isinstance(pr["merged"], bool):
        raise DataError('state must be "open" or "closed", and merged true or false, as GitHub gives them')
    moment = datetime.now(timezone.utc)
    if "observed_at" in pr:
        observed = datetime.fromisoformat(canonical_timestamp(pr["observed_at"], "observed_at"))
        if observed > moment:
            raise DataError("observed_at cannot be in the future")
        moment = observed
    author = now.login or state.claims[0].author
    report = {
        **_base_record(records.REPORT, state.task, now.repo, state.platform, author, now.machine, moment, contract=now.contract),
        "schema": records.write_schema(records.REPORT, now.contract, records.PULL_REQUEST),
        "branch": pr["head_branch"],
        "commit": head,
        "session": session,
        "surface": surface,
        "team_repo_revision": team_repo_revision,
        "report": records.PULL_REQUEST,
        "pull_request": {
            "number": pr["number"],
            "url": pr["url"],
            "title": pr["title"],
            "state": "merged" if pr["merged"] else pr["state"],
            "draft": pr["draft"],
            "head_branch": pr["head_branch"],
            "base_branch": pr["base_branch"],
        },
        "ci_checks": _checks(pr["checks"], head),
        "checks_error": pr.get("checks_error") or None,
    }
    return records.validate_record(report)


def latest(state) -> dict[str, Any] | None:  # noqa: ANN001
    """The newest pull request record of the task: what the brief shows."""
    found = [item.record for item in state.history if records.kind_of(item.record) == records.REPORT and item.record["report"] == records.PULL_REQUEST]
    return found[-1] if found else None


def lines(report: dict[str, Any] | None, here: str | None, *, when=None, attempts: bool = False) -> list[str]:  # noqa: ANN001
    """The pull request part of the brief. `here` is the commit checked out now."""
    if report is None:
        return []
    pr = report["pull_request"]
    state = pr["state"] + (", draft" if pr["draft"] and pr["state"] == "open" else "")
    title = f" {pr['title']}" if pr["title"] else ""
    head = report["commit"][:12]
    where = ""
    if here:
        where = " This checkout is at that commit." if here == report["commit"] else " This checkout is at another commit, so these results are not for the code here."
    out = [f"Pull request: #{pr['number']}{title} ({state}), {pr['url']}. Its head is {head}" + (f" on {pr['head_branch']}" if pr["head_branch"] else "") + f".{where}"]
    checks = report["ci_checks"]
    observed = when(report["at"]) if when else report["at"]
    read = f", read {observed}"
    if report["checks_error"]:
        out.append(f"Its checks for {head} could not be read{read}: {report['checks_error']}. They are not known: blocked, not passed.")
        return out
    if not checks:
        out.append(f"Its checks{read}: none reported for {head}.")
        return out
    counts: dict[str, list[str]] = {}
    for check in checks:
        counts.setdefault(check["status"], []).append(check["name"] if check["status"] == records.PASSED else f"{check['name']} ({check['conclusion']})")
    parts = []
    for status in (records.FAILED, records.BLOCKED, records.UNTESTED, records.PASSED):
        names = counts.get(status, [])
        if not names:
            continue
        if status == records.PASSED:
            parts.append(f"{len(names)} passed")
        else:
            shown = ", ".join(names[:MAX_NAMES]) + (f" and {len(names) - MAX_NAMES} more" if len(names) > MAX_NAMES else "")
            parts.append(f"{len(names)} {status}: {shown}")
    out.append(f"Its checks for {head}{read}: " + "; ".join(parts) + ".")
    for check in checks:
        if attempts and "attempt" in check:
            out.append(f"  {check['source']} {check['name']} attempt {check['attempt']}: {check['conclusion']}")
    return out


def _check_freshness(state, report: dict[str, Any]) -> None:  # noqa: ANN001
    """An observation can advance a run, but cannot restore a superseded attempt."""
    prior = latest(state)
    if prior and datetime.fromisoformat(prior["at"]) >= datetime.fromisoformat(report["at"]):
        raise TugError("Refresh the pull request. Its recorded observation is at least as recent.")
    attempts = {(c["source"], c["name"]): c["attempt"] for c in report["ci_checks"]}
    if not attempts:
        return
    # History is scoped to this task and repository. A failed read can hide an earlier rerun.
    for item in reversed(state.history):
        old = item.record
        if (old.get("report") != records.PULL_REQUEST or old["commit"] != report["commit"]
                or old["pull_request"]["number"] != report["pull_request"]["number"]):
            continue
        for check in old["ci_checks"]:
            if "attempt" not in check:
                continue
            attempt = attempts.get((check["source"], check["name"]))
            if attempt is not None and attempt < check["attempt"]:
                raise TugError(f"Stale check attempt for {check['name']}. Refresh both check sources.")


def record(repo: Path, address, given: object, *, key: str | None = None, session: str | None = None, surface: str | None = None) -> str:  # noqa: ANN001
    """Record the pull request and its checks for the task this machine holds. Returns one sentence."""
    from tugboat import checkrun, recordcheck, teamcopy

    found = checkrun.held_task(repo, address, key)
    if found is None:
        raise TugError("this machine holds no task in this repo. `tug task start` starts one.")
    state, now = found
    try:
        report = build_report(given, state=state, now=now, team_repo_revision=teamcopy.read_state(repo)["revision"], session=session, surface=surface)
    except DataError as error:
        raise TugError(f"the pull request was not recorded: {error}") from error
    _check_freshness(state, report)
    recordcheck.write(address, report)
    pr = report["pull_request"]
    statuses = [check["status"] for check in report["ci_checks"]]
    overall = "blocked, because they could not be read" if report["checks_error"] else records.overall(statuses) if statuses else "none reported"
    return f"Recorded pull request #{pr['number']} ({pr['state']}) for {state.task['key']}, at its head {report['commit'][:12]}: checks {overall}. Tugboat opened, changed, and pushed nothing."


def here(repo: Path) -> str | None:
    try:
        return git("rev-parse", "HEAD", cwd=repo)
    except GitError:
        return None
