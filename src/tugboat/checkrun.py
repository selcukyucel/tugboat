"""The check runner: run the repo's build, test, and lint, and say what each one found.

`tug checks run` runs the steps of the build and test profile
(`tugboat-checks.json`) from the repo root, one after the other, and gives
each a result:

- passed: it ran and nothing failed. A test step passes only when tests
  ran: a test command that ran no test is untested.
- failed: it ran and something failed: a test, a compile error, a lint.
- blocked: it could not run here: no Xcode, no simulator for the
  destination, a scheme the project does not have, a time limit reached.
  A blocked step is never shown as passed.
- untested: it ran, and whether it tested anything cannot be told.

The output of each step goes to a log file in Tugboat's folder on the
machine, never into the repo. The result is recorded for the task this
machine holds in the repo: a checks report and a "checks-run" event, both
on the machine until they are published. A result is bound to a commit, so
when tracked files have changes that are not committed, the results are
shown and not recorded.

This version runs iOS profiles. Android is the next task.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NamedTuple

from tugboat import checksprofile, paths, records
from tugboat.errors import TugError

PASSED, FAILED, BLOCKED, UNTESTED = records.PASSED, records.FAILED, records.BLOCKED, records.UNTESTED
DEFAULT_MINUTES = {"build": 30, "test": 60, "lint": 15}
KEEP_LOGS_DAYS = 14
SUMMARY_MAX = 900

# What xcodebuild says when the step could not run here, as opposed to running and failing.
_BLOCKED_SIGNS = (
    (re.compile(r"Unable to find a (?:device|destination) matching the provided destination specifier"), "no simulator or device matches the destination"),
    (re.compile(r'does not contain a scheme named "([^"]+)"'), "the project has no scheme named {0}"),
    (re.compile(r"Unable to boot (?:the )?(?:Simulator|device)|Failed to boot|CoreSimulatorService connection became invalid|Simulator device failed to launch"), "the simulator could not be started"),
    (re.compile(r"is not a workspace file|does not exist\. \(This could happen|Could not open file"), "the Xcode project or workspace could not be opened"),
    (re.compile(r"xcode-select: error|requires Xcode, but active developer directory"), "Xcode is not selected"),
)
_ERROR_LINE = re.compile(r"^(?P<path>/[^:\n]+):(?P<line>\d+):(?:\d+:)? error: (?P<text>.+)$", re.M)
_XCODEBUILD_ERROR = re.compile(r"^xcodebuild: error: (.+)$", re.M)


class Outcome(NamedTuple):
    name: str  # build, test, or lint
    status: str
    summary: str | None
    seconds: int | None
    log: Path | None  # the step's full output on this machine


# ------------------------------------------------------------------ helpers


def _log_folder(repo_slug: str) -> Path:
    return paths.tug_home() / "logs" / repo_slug.replace("/", "--")


def _prune_logs(folder: Path) -> None:
    limit = time.time() - KEEP_LOGS_DAYS * 86400
    for item in folder.glob("*.log") if folder.is_dir() else ():
        try:
            if item.stat().st_mtime < limit:
                item.unlink()
        except OSError:
            pass


def _short(text: str, repo: Path) -> str:
    """One finding in words a person reads: paths relative to the repo, one line, not too long."""
    line = " ".join(text.replace(str(repo) + "/", "").split())
    return line if len(line) <= SUMMARY_MAX else line[: SUMMARY_MAX - 3] + "..."


def _xcresult_summary(bundle: Path) -> dict[str, Any] | None:
    """What a result bundle says about the tests. None when it cannot be read."""
    try:
        done = subprocess.run(["xcrun", "xcresulttool", "get", "test-results", "summary", "--path", str(bundle), "--compact"], capture_output=True, text=True, timeout=120, check=False)
        data = json.loads(done.stdout) if done.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("totalTestCount"), int) else None


def _with_bundle(argv: tuple[str, ...], step: str, bundle: Path) -> tuple[str, ...]:
    """An xcodebuild test command gets a result bundle, so that the tests can be counted. A repo's own bundle path is left as it is."""
    if step == "test" and os.path.basename(argv[0]) == "xcodebuild" and "-resultBundlePath" not in argv:
        return (*argv, "-resultBundlePath", str(bundle))
    return argv


def _run(argv: tuple[str, ...], repo: Path, log: Path, minutes: float) -> tuple[int | None, float]:
    """Run one command, its output into the log. Returns the exit code (None when the time limit stopped it) and the seconds it took."""
    start = time.monotonic()
    with log.open("w", encoding="utf-8", errors="replace") as out:
        out.write(f"$ {checksprofile.shell_line(argv)}\n\n")
        out.flush()
        try:
            process = subprocess.Popen(list(argv), cwd=repo, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
        except OSError as error:
            out.write(f"\ncould not start: {error}\n")
            return 127, time.monotonic() - start
        try:
            return process.wait(timeout=minutes * 60), time.monotonic() - start
        except subprocess.TimeoutExpired:
            # The whole group: xcodebuild starts helpers that must stop too.
            try:
                os.killpg(process.pid, signal.SIGTERM)
                process.wait(timeout=30)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except OSError:
                    pass
            return None, time.monotonic() - start


# ------------------------------------------------------------- what it found


def judge(step: str, code: int | None, output: str, repo: Path, *, tests: dict[str, Any] | None, own: bool, minutes: float) -> tuple[str, str | None]:
    """The result of one step from its exit code, its output, and, for a test step, its result bundle."""
    if code is None:
        return BLOCKED, f"it did not finish within {minutes:g} minutes and was stopped"
    if code == 127 and "could not start" in output:
        return BLOCKED, f"the command could not be started: {_short(output.rsplit('could not start:', 1)[1], repo)}"
    for pattern, words in _BLOCKED_SIGNS:
        found = pattern.search(output)
        if found:
            return BLOCKED, words.format(*found.groups())
    if step == "test" and tests is not None:
        total, failed = tests["totalTestCount"], tests.get("failedTests", 0)
        if failed:
            names = [str(item.get("testName") or item.get("testIdentifierString") or "?") for item in tests.get("testFailures", []) if isinstance(item, dict)]
            first = next((item.get("failureText") for item in tests.get("testFailures", []) if isinstance(item, dict) and item.get("failureText")), None)
            listed = ", ".join(dict.fromkeys(names[:5])) + (f" and {len(names) - 5} more" if len(names) > 5 else "")
            detail = f" First: {_short(str(first), repo)}" if first else ""
            return FAILED, f"{failed} of {total} tests failed: {listed}.{detail}"
        if code != 0:
            # The tests passed, and the step failed all the same: a build error, or the run itself broke.
            return FAILED, _first_error(output, repo) or f"the test command ended with code {code} although no test failed"
        if total == 0:
            return UNTESTED, "the test command ran no test"
        skipped = tests.get("skippedTests", 0)
        return PASSED, f"{tests.get('passedTests', total)} of {total} tests passed" + (f", {skipped} skipped" if skipped else "")
    if code != 0:
        return FAILED, _first_error(output, repo) or f"the command ended with code {code}"
    if step == "test" and not own:
        return UNTESTED, "the tests ran, and the result bundle that counts them could not be read"
    return PASSED, None if step != "test" else "the repo's own test command succeeded; Tugboat cannot count its tests"


def _first_error(output: str, repo: Path) -> str | None:
    found = _ERROR_LINE.search(output)
    if found:
        path = found.group("path").replace(str(repo) + "/", "")
        return _short(f"{path}:{found.group('line')}: {found.group('text')}", repo)
    found = _XCODEBUILD_ERROR.search(output)
    return _short(found.group(1), repo) if found else None


# --------------------------------------------------------------------- run


def preflight(profile: dict[str, Any]) -> str | None:
    """Why no step can run on this machine. None when they can."""
    if profile["platform"] != "ios":
        raise TugError("this version runs the checks of an iOS repo only. The Android check runner comes with the next version.")
    if shutil.which("xcodebuild") is None:
        return "Xcode's `xcodebuild` is not on this machine"
    parts = checksprofile.destination_parts(profile["ios"]["destination"]) or {}
    if parts.get("platform") in checksprofile.SIMULATOR_RUNTIMES:
        try:
            done = subprocess.run(["xcrun", "simctl", "list", "devices", "available", "-j"], capture_output=True, text=True, timeout=60, check=False)
        except (OSError, subprocess.TimeoutExpired):
            return None  # not known: xcodebuild says it, if it is so
        found = checksprofile.simulators(done.stdout) if done.returncode == 0 else None
        if found is not None and checksprofile.matching_simulator(found, parts) is None:
            return f"no available simulator on this Mac matches the destination {profile['ios']['destination']}"
    return None


def run(repo: Path, profile: dict[str, Any], repo_slug: str, *, only: tuple[str, ...] = (), minutes: float | None = None, say=print) -> list[Outcome]:  # noqa: ANN001
    """Run the profile's steps. A step that is not set up for this platform is left out."""
    folder = _log_folder(repo_slug)
    folder.mkdir(parents=True, exist_ok=True)
    _prune_logs(folder)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    reason = preflight(profile)
    outcomes = []
    skip_tests = False
    for step in checksprofile.steps(profile):
        if step.argv is None or (only and step.name not in only):
            continue
        if skip_tests and step.name == "test":
            # The test command builds first and would fail the same way, after minutes. Not run, and not called failed.
            outcomes.append(Outcome(step.name, UNTESTED, "not run, because the build failed", None, None))
            say("test: untested, because the build failed.")
            continue
        if reason is not None:
            outcomes.append(Outcome(step.name, BLOCKED, reason, None, None))
            say(f"{step.name}: blocked, because {reason}.")
            continue
        log = folder / f"{stamp}-{step.name}.log"
        bundle = folder / f"{stamp}-{step.name}.xcresult"
        argv = _with_bundle(step.argv, step.name, bundle)
        limit = minutes if minutes is not None else DEFAULT_MINUTES[step.name]
        say(f"{step.name}: running `{checksprofile.shell_line(step.argv)}`. The output goes to {log}.")
        code, seconds = _run(argv, repo, log, limit)
        output = log.read_text(encoding="utf-8", errors="replace")
        tests = _xcresult_summary(bundle) if step.name == "test" and bundle.exists() else None
        shutil.rmtree(bundle, ignore_errors=True)
        status, summary = judge(step.name, code, output, repo, tests=tests, own=step.own, minutes=limit)
        outcomes.append(Outcome(step.name, status, summary, round(seconds), log))
        say(f"{step.name}: {status}{f'. {summary}' if summary else ''} ({round(seconds)} s)")
        if status == BLOCKED and step.name == "build":
            # A build that cannot run blocks what comes after it, for the same reason.
            reason = summary
        if status == FAILED and step.name == "build":
            skip_tests = True
        if step.name == "build" and status != FAILED:
            skip_tests = False
    return outcomes


# ------------------------------------------------------------------ record


def next_action(outcomes: list[Outcome]) -> str:
    statuses = [outcome.status for outcome in outcomes]
    if FAILED in statuses:
        return "Fix what failed, then run the checks again."
    if BLOCKED in statuses:
        reason = next(outcome.summary for outcome in outcomes if outcome.status == BLOCKED)
        return f"Repair what blocked the checks ({reason}), then run them again."
    if UNTESTED in statuses:
        return "Find out why a check could not tell its result, then run the checks again."
    return "Run the code analysis."


def held_task(repo: Path, address, key: str | None):  # noqa: ANN001, ANN201
    """The task this machine holds in this repo: the one named, or the one the brief shows first. None when there is none."""
    from tugboat import brief, recordverify, recordstore, taskstart, taskstate

    now = brief.position(repo, address)
    if now is None:
        return None
    checked = recordverify.load(address)
    kept, _ = taskstate.within_window(checked.listing.records)
    by_task: dict[str, list] = {}
    for item in kept:
        if item.record["repo"].lower() == now.repo.lower():
            by_task.setdefault(recordstore.task_path(item.record["task"]), []).append(item)
    states = [state for stored in by_task.values() if (state := taskstate.compute(stored, stored[0].record["task"], now.repo)) is not None]
    if key is not None:
        wanted = taskstart._task_of(key, address)
        states = [state for state in states if state.task == wanted]
    mine = [shown for shown in brief.choose(states, now) if shown.mine]
    return (mine[0].state, now) if mine else None


def record(repo: Path, address, outcomes: list[Outcome], *, key: str | None = None, session: str | None = None, surface: str | None = None) -> str:  # noqa: ANN001
    """Record the results for the task this machine holds. Returns one sentence on what was recorded, or why nothing was."""
    from tugboat import recordcheck, teamcopy
    from tugboat.gitrun import GitError, git
    from tugboat.taskstart import _base_record

    if not outcomes:
        return "Nothing ran, so nothing was recorded."
    try:
        changed = git("status", "--porcelain", "--untracked-files=no", cwd=repo)
        commit = git("rev-parse", "HEAD", cwd=repo)
        branch = git("symbolic-ref", "--quiet", "--short", "HEAD", cwd=repo) if git("rev-parse", "--abbrev-ref", "HEAD", cwd=repo) != "HEAD" else None
    except GitError as error:
        return f"Not recorded: Git could not say where the repo stands ({error.reason})."
    if changed:
        return "Not recorded: tracked files have changes that are not committed, and a result must describe a commit. Commit, then run the checks again."
    found = held_task(repo, address, key)
    if found is None:
        return "Not recorded: this machine holds no task in this repo. `tug task start` starts one."
    state, now = found
    app_state = teamcopy.read_state(repo)
    moment = datetime.now(timezone.utc)
    base = {**_base_record(records.REPORT, state.task, now.repo, state.platform, now.login or state.claims[0].author, now.machine, moment)}
    where = {"branch": branch, "commit": commit, "session": session, "surface": surface, "team_repo_revision": app_state["revision"]}

    from tugboat import agentlines

    taken = agentlines.take(repo)
    if taken.agent["produced"] and where["surface"] is None:
        # The lines were written in an agent tool: the event names it, as the format asks.
        where = {**where, "surface": taken.surface, "session": taken.session}

    def write(with_summaries: bool) -> None:
        report = {**base, **where, "report": records.CHECKS, "checks": [
            {"name": item.name, "status": item.status, "summary": item.summary if with_summaries else None, "seconds": item.seconds} for item in outcomes
        ]}
        stored = recordcheck.write(address, report)
        event = {
            **_base_record(records.EVENT, state.task, now.repo, state.platform, base["author"], now.machine, moment),
            **where,
            "step": records.CHECKS_RUN,
            "results": [{"name": item.name, "status": item.status, "summary": (item.summary[:297] + "...") if with_summaries and item.summary and len(item.summary) > 300 else (item.summary if with_summaries else None), "report": stored.record["id"]} for item in outcomes],
            "next_action": next_action(outcomes),
            "agent": taken.agent,
        }
        recordcheck.write(address, event)

    try:
        write(True)
        note = ""
    except recordcheck.Refused:
        write(False)  # the output quoted something that looks like a secret: the results are kept without their words
        note = " The summaries were left out, because one held what looks like a secret; the logs on this machine have them."
    return f"Recorded for {state.task['key']} at commit {commit[:12]}: a checks report and a \"checks-run\" event, on this machine until they are published.{note}"
