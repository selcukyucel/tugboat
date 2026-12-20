"""The acceptance report: each acceptance criterion of the story, with one status and its evidence.

`tug` cannot read the tracker. The agent can, through its tracker
connection. So:

1. The agent reads the story where the project keeps its criteria (the
   source saved in the project profile: a field, a headed section, or a
   task list) and hands that text to `tug acceptance criteria`. Tugboat
   takes the criteria out of it itself, each with its tracker text as it
   is, and numbers them. A story with no criteria there gives a blocked
   report at once: never an empty pass.
2. The agent judges each criterion against the evidence: a test that ran
   and checks the behaviour, a screen it saw, the code that does it.
3. `tug acceptance record` takes the statuses by number and records the
   report, bound to the commit, with the tracker texts Tugboat took out,
   and writes a readable page beside it.

What Tugboat itself holds to: a criterion without a status is unverified;
"met" needs evidence; evidence that is only a passing build or a clean
analysis does not make a criterion met, it stays unverified; a report for
another commit than the one the criteria were read for is refused. The
report grants no product acceptance: that is the developer's and QA's call.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NamedTuple

from tugboat import apprepo, records, taskstate
from tugboat.errors import DataError, TugError
from tugboat.gitrun import GitError, git
from tugboat.strict_json import canonical_json, pretty_json, read_json_file
from tugboat.validate import canonical_timestamp, require_exact_fields, require_int, require_list, require_object

FOLDER = "acceptance"
PENDING = "pending.json"
STORY = "story.md"
REVIEW = "review.json"
PAGES = "reports"
RESULT = "acceptance"
MAX_TEXT = 200_000
MAX_CRITERIA = 100

_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_BOLD_HEADING = re.compile(r"^\*\*(.+?)\*\*:?\s*$")
_ITEM = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(.*)$")
_TASK = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+\[[ xX]\]\s+(.*)$")
_CHECK = re.compile(r"^\[[ xX]\]\s+")
# Evidence that names nothing but the build or the analysis. It does not show the behaviour.
_ONLY_BUILD = re.compile(
    r"^\s*(?:the\s+)?(?:build|checks?|compil\w*|analysis|code\s+analysis|lint|ci|pipeline|all\s+tests|tests?)\s+"
    r"(?:passed|passes|pass|succeeded|succeeds|is\s+green|are\s+green|is\s+clean|was\s+clean|ran|run|ok|green|clean)\.?\s*$",
    re.IGNORECASE,
)


def _folder(repo: Path) -> Path:
    return apprepo.local_folder(repo) / FOLDER


def _name(text: str) -> str:
    return " ".join(text.strip().rstrip(":").split()).casefold()


def _clean(line: str) -> str:
    return " ".join(_CHECK.sub("", line.strip()).split())


def _titles(lines: list[str]) -> list[tuple[int, int | None, str]]:
    """Each heading of the text: its line, its level (None for a bold line on its own), and its words."""
    found = []
    for index, line in enumerate(lines):
        heading = _HEADING.match(line)
        bold = None if heading else _BOLD_HEADING.match(line.strip())
        if heading:
            found.append((index, len(heading.group(1)), heading.group(2)))
        elif bold:
            found.append((index, None, bold.group(1)))
    return found


def _block(lines: list[str], name: str) -> tuple[list[str] | None, str | None]:
    """The lines under the heading with this name, up to the next heading of the same level or higher, and the heading's own words.

    The exact name first. Else a heading that is a shorter or a longer form
    of it: "Acceptance" for "Acceptance criteria", or the other way round.
    Stories are not all written alike. (None, None) when there is neither.
    """
    wanted = _name(name)
    titles = _titles(lines)
    match = next((item for item in titles if _name(item[2]) == wanted), None)
    if match is None:
        match = next((item for item in titles if _name(item[2]) and (wanted.startswith(_name(item[2])) or _name(item[2]).startswith(wanted))), None)
    if match is None:
        return None, None
    index, level, title = match
    block = []
    for rest in lines[index + 1 :]:
        other = _HEADING.match(rest)
        if other and (level is None or len(other.group(1)) <= level):
            break
        if level is None and _BOLD_HEADING.match(rest.strip()):
            break
        block.append(rest)
    return block, " ".join(title.split())


def _items(block: list[str], *, tasks_only: bool = False) -> list[str]:
    pattern = _TASK if tasks_only else _ITEM
    found = [_clean(match.group(1)) for line in block if (match := pattern.match(line))]
    if found or tasks_only:
        return [item for item in found if item]
    # No list: each paragraph is one criterion.
    paragraphs, current = [], []
    for line in block:
        if line.strip():
            current.append(line.strip())
        elif current:
            paragraphs.append(" ".join(current))
            current = []
    if current:
        paragraphs.append(" ".join(current))
    return [_clean(paragraph) for paragraph in paragraphs if _clean(paragraph)]


def extract(text: str, source: dict[str, str]) -> tuple[list[str], list[str]]:
    """The criteria in the text the agent read, each with its tracker text, from the source the profile names.

    Also notes on where they were found, when that differs from what the
    profile names: they are shown, so that a profile that does not fit the
    stories can be corrected.
    """
    lines = text.replace("\r\n", "\n").split("\n")
    kind, name = source["kind"], source["name"]
    notes: list[str] = []
    if kind == "field":
        return _items(lines)[:MAX_CRITERIA], notes  # the agent handed the field's value
    if kind == "task-list" and _name(name) == "body":
        block, title = lines, name
    else:
        block, title = _block(lines, name)
    if block is None:
        return [], notes
    if title is not None and _name(title) != _name(name):
        notes.append(f"the criteria were found under \"{title}\", and the project profile names \"{name}\"")
    if kind == "task-list":
        found = _items(block, tasks_only=True)
        if not found:
            found = [_clean(match.group(1)) for line in block if (match := _ITEM.match(line)) and _clean(match.group(1))]
            if found:
                notes.append("they are a plain list, not check boxes")
        return found[:MAX_CRITERIA], notes
    return _items(block)[:MAX_CRITERIA], notes


# ------------------------------------------------------------- the steps


def _ask(repo: Path, *args: str) -> str | None:
    try:
        return git(*args, cwd=repo, timeout=30.0) or None
    except GitError:
        return None


def read_pending(repo: Path) -> dict[str, Any] | None:
    try:
        data = read_json_file(_folder(repo) / PENDING)
    except DataError:
        return None
    return data if isinstance(data, dict) and data.get("schema") == "tug.acceptance-pending/1" else None


def _observation_file(repo: Path, task: dict[str, str]) -> Path:
    name = hashlib.sha256(canonical_json(task).encode()).hexdigest()
    return _folder(repo) / "observations" / f"{name}.json"


def observation(repo: Path, task: dict[str, str]) -> taskstate.CriteriaRead | None:
    path = _observation_file(repo, task)
    if not path.exists():
        return None
    data = require_object(read_json_file(path), "criteria observation")
    return _criteria_read(data)


def _criteria_read(data: Any) -> taskstate.CriteriaRead:
    digest = data.get("digest")
    if not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest):
        raise DataError("invalid criteria observation")
    return taskstate.CriteriaRead(canonical_timestamp(data.get("at"), "criteria observation time"), digest)


def note_observation(repo: Path, task: dict[str, str], source: dict[str, str]) -> taskstate.CriteriaRead | None:
    """Only a complete read from the currently approved source can support a note."""
    path = _observation_file(repo, task)
    if not path.exists():
        return None
    data = require_object(read_json_file(path), "criteria observation")
    items = data.get("items")
    if data.get("source") != source or not isinstance(items, list) or not items:
        return None
    if not all(isinstance(item, str) and re.fullmatch(r"[a-f0-9]{64}", item) for item in items):
        raise DataError("invalid criteria observation")
    return _criteria_read(data)


def _save_observation(path: Path, data: dict[str, Any]) -> None:
    from tempfile import NamedTemporaryFile

    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False) as tmp:
        tmp.write(pretty_json(data))
    Path(tmp.name).replace(path)


def unavailable(repo: Path, task: dict[str, str]) -> None:
    """Retain the last complete comparison but invalidate all watches until a fresh read."""
    if previous := observation(repo, task):
        _save_observation(_observation_file(repo, task), {"at": previous.at, "digest": previous.digest})


def compare(repo: Path, state: taskstate.TaskState, criteria: list[str], *, source: dict[str, str] | None = None) -> str:
    """Remember the last read in this checkout. Never retain the supplied story text here."""
    try:
        previous = observation(repo, state.task)
    except DataError:
        previous = None  # A fresh read can repair a damaged local comparison file.
    digest = taskstate.criteria_digest(criteria)
    report = next((item.record for item in reversed(state.history) if item.record.get("report") == records.ACCEPTANCE), None)
    accepted = taskstate.criteria_digest(item["text"] for item in report["criteria"]) if report else None
    at = datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
    _save_observation(_observation_file(repo, state.task), {
        "at": at, "digest": digest, "source": source, "items": [taskstate.criteria_digest([text]) for text in criteria],
    })
    if previous and previous.digest != digest:
        result = "Warning: acceptance criteria changed since the previous read. Review the scope."
    elif previous:
        result = "No change since the previous read."
    else:
        result = "First local comparison. Saved the baseline."
    if accepted is not None and accepted != digest:
        result += " The acceptance report is stale. Run tug-acceptance-report again."
    return f"{state.task['key']} ({len(criteria)} criteria). {result}"


def tracker_criteria(task: dict[str, str], source: dict[str, str] | None, text: str) -> tuple[list[str], list[str]]:
    if len(text) > MAX_TEXT:
        raise TugError("the story text is longer than 200,000 characters.")
    if task["tracker"] == "jira" and source is not None:
        from tugboat import jira

        text = jira.criteria_text(text, source["kind"])
    return extract(text, source) if source is not None else ([], [])


def take_criteria(repo: Path, task: dict[str, str], source: dict[str, str] | None, text: str) -> list[str]:
    """Take the criteria out of the story text and keep them for `record`. Returns them, numbered from 1."""
    if _ask(repo, "status", "--porcelain", "--untracked-files=no"):
        raise TugError("tracked files have changes that are not committed. The acceptance report is of a commit: commit first.")
    criteria, notes = tracker_criteria(task, source, text)
    folder = _folder(repo)
    folder.mkdir(parents=True, exist_ok=True)
    pending = {
        "schema": "tug.acceptance-pending/1",
        "task": task,
        "commit": git("rev-parse", "HEAD", cwd=repo),
        "source": source,
        "criteria": criteria,
        "notes": notes,
        "at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }
    (folder / PENDING).write_text(pretty_json(pending), encoding="utf-8")
    return criteria


class Judged(NamedTuple):
    criteria: list[dict[str, Any]]  # text, status, evidence, as the report holds them
    blocked_reason: str | None
    notes: tuple[str, ...]  # what Tugboat changed in what the agent handed over, and why


def judge(repo: Path, given: object, pending: dict[str, Any] | None) -> Judged:
    """The criteria with their statuses, after Tugboat's own rules."""
    if pending is None:
        raise TugError("the criteria were not taken out first. Run `tug acceptance criteria --file ...` with the story's text.")
    if _ask(repo, "rev-parse", "HEAD") != pending["commit"]:
        raise TugError("the commit changed after the criteria were read. Read them again with `tug acceptance criteria`, then judge them for this commit.")
    if pending["source"] is None:
        return Judged([], "where this project keeps acceptance criteria is not chosen yet; the skill `tug-criteria-source` chooses it", ())
    texts = pending["criteria"]
    if not texts:
        where = f"{pending['source']['kind']} \"{pending['source']['name']}\""
        return Judged([], f"the story has no acceptance criteria in its {where}", ())
    report = require_object(given, "the judgement")
    require_exact_fields(report, required=frozenset({"criteria"}), label="the judgement")
    statuses: dict[int, dict[str, Any]] = {}
    for index, raw in enumerate(require_list(report["criteria"], "criteria", maximum=MAX_CRITERIA)):
        item = require_object(raw, f"criterion {index + 1}")
        require_exact_fields(item, required=frozenset({"number", "status", "evidence"}), label=f"criterion {index + 1}")
        number = require_int(item["number"], f"criterion {index + 1} number", minimum=1, maximum=len(texts))
        if number in statuses:
            raise DataError(f"criterion {number} is judged twice")
        statuses[number] = item
    criteria, notes = [], []
    for number, text in enumerate(texts, start=1):
        item = statuses.get(number)
        if item is None:
            criteria.append({"text": text, "status": records.UNVERIFIED, "evidence": None})
            notes.append(f"criterion {number} was not judged, so it is unverified")
            continue
        status = item["status"]
        evidence = item["evidence"] if isinstance(item["evidence"], str) and item["evidence"].strip() else None
        if status == records.MET and (evidence is None or _ONLY_BUILD.match(evidence)):
            notes.append(f"criterion {number} is unverified, not met: {'it names no evidence' if evidence is None else 'a passing build or a clean analysis does not show the behaviour'}")
            status = records.UNVERIFIED
        criteria.append({"text": text, "status": status, "evidence": evidence})
    return Judged(criteria, None, tuple(notes))


def overall(judged: Judged) -> str:
    """One result for the task's state: blocked, failed (a criterion not met), untested (one unverified or blocked), or passed."""
    if judged.blocked_reason:
        return records.BLOCKED
    statuses = [item["status"] for item in judged.criteria]
    if records.NOT_MET in statuses:
        return records.FAILED
    if records.BLOCKED in statuses:
        return records.BLOCKED
    if records.UNVERIFIED in statuses:
        return records.UNTESTED
    return records.PASSED


def summary(judged: Judged) -> str:
    if judged.blocked_reason:
        return judged.blocked_reason
    counts: dict[str, int] = {}
    for item in judged.criteria:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    words = {records.MET: "met", records.NOT_MET: "not met", records.BLOCKED: "blocked", records.UNVERIFIED: "unverified", records.NOT_APPLICABLE: "not applicable"}
    parts = [f"{counts[status]} {words[status]}" for status in (records.MET, records.NOT_MET, records.BLOCKED, records.UNVERIFIED, records.NOT_APPLICABLE) if counts.get(status)]
    return f"{len(judged.criteria)} criteria: " + ", ".join(parts)


def next_action(status: str) -> str:
    return {
        records.PASSED: "Show the developer the reports, and let them choose what happens next.",
        records.FAILED: "Show the developer the criteria that are not met, and let them choose what happens next.",
        records.UNTESTED: "Find evidence for the unverified criteria, or show the developer what is missing.",
        records.BLOCKED: "Show the developer why the acceptance report is blocked.",
    }[status]


def record(repo: Path, address, judged: Judged, *, key: str | None = None, session: str | None = None, surface: str | None = None) -> tuple[str, Path]:  # noqa: ANN001
    """Write the acceptance report and an "acceptance-reported" event, and the readable page. Returns a sentence and the page."""
    from tugboat import checkrun, recordcheck, reportpage, teamcopy
    from tugboat.taskstart import _base_record

    found = checkrun.held_task(repo, address, key)
    if found is None:
        raise TugError("this machine holds no task in this repo. `tug task start` starts one.")
    state, now = found
    pending = read_pending(repo)
    if not pending or pending["task"] != state.task:
        raise TugError("the pending criteria are for a different task. Read this task's criteria again.")
    observed = observation(repo, state.task)
    if observed and taskstate._moment(observed.at) >= taskstate._moment(pending["at"]) and observed.digest != taskstate.criteria_digest(pending["criteria"]):
        raise TugError("acceptance criteria changed during review. Read the criteria again before recording.")
    source = pending.get("source") or {"kind": "section", "name": "not chosen"}
    commit = git("rev-parse", "HEAD", cwd=repo)
    branch = _ask(repo, "symbolic-ref", "--quiet", "--short", "HEAD")
    author = now.login or state.claims[0].author
    moment = datetime.now(timezone.utc)
    where = {"branch": branch, "commit": commit, "session": session, "surface": surface, "team_repo_revision": teamcopy.read_state(repo)["revision"]}
    report = {
        **_base_record(records.REPORT, state.task, now.repo, state.platform, author, now.machine, moment, contract=now.contract),
        **where,
        "report": records.ACCEPTANCE,
        "source": {"kind": source["kind"], "name": source["name"]},
        "criteria": judged.criteria,
        "blocked_reason": judged.blocked_reason,
    }
    stored = recordcheck.write(address, report)
    status = overall(judged)
    words = summary(judged)
    event = {
        **_base_record(records.EVENT, state.task, now.repo, state.platform, author, now.machine, moment, contract=now.contract),
        **where,
        "step": records.ACCEPTANCE_REPORTED,
        "results": [{"name": RESULT, "status": status, "summary": words[:300], "report": stored.record["id"]}],
        "next_action": next_action(status),
        "agent": {"produced": False, "files": []},
    }
    recordcheck.write(address, event)
    from tugboat import taskreport

    taskreport.refresh(address, report, notes=judged.notes)
    pages = apprepo.local_folder(repo) / PAGES
    pages.mkdir(parents=True, exist_ok=True)
    stem = f"acceptance-{commit[:12]}"
    page = pages / f"{stem}.html"
    page.write_text(reportpage.report_html(stored.record, state.story), encoding="utf-8")
    (pages / f"{stem}.md").write_text(reportpage.report_markdown(stored.record, state.story), encoding="utf-8")
    folder = _folder(repo)
    for item in (folder / PENDING, folder / STORY, folder / REVIEW):
        try:
            item.unlink()
        except OSError:
            pass
    return f"Recorded the acceptance report of {state.task['key']} at commit {commit[:12]}: {status}, {words}. It grants no product acceptance.", page
