"""Record original tracker criteria and resolve each claim for the current commit.

The agent supplies tracker text, explanations and references. Tugboat checks
committed lines or recorded test assertions. The verifier assesses relevance.
Only the developer and QA can grant product acceptance.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NamedTuple

from tugboat import acceptance_evidence as proof
from tugboat import apprepo, records, taskreport, taskstate
from tugboat.errors import DataError, TugError
from tugboat.gitrun import GitError, git
from tugboat.strict_json import canonical_json, pretty_json, read_json_file
from tugboat.validate import canonical_timestamp, require_choice, require_exact_fields, require_int, require_list, require_object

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
    return _CHECK.sub("", line.strip()).strip()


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
    matches = [item for item in titles if _name(item[2]) == wanted]
    if not matches:
        matches = [item for item in titles if _name(item[2]) and
                   (wanted.startswith(_name(item[2])) or _name(item[2]).startswith(wanted))]
    if not matches:
        return None, None
    if len(matches) > 1:
        raise DataError("Multiple headings match the criteria source. Resolve the ambiguity with tug-criteria-source.")
    index, level, title = matches[0]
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
    found = []
    current = None
    for line in block:
        if match := pattern.match(line):
            current = len(found)
            found.append(_clean(match.group(1)))
        elif (_ITEM.match(line) or _HEADING.match(line)
              or re.match(r"^\*\*[^*]+(?::\*\*|\*\*:)(?:\s|$)", line)):
            # A tracker field such as **Depends on:** starts a new block.
            current = None
        elif current is not None and line.strip():
            found[current] += " " + line.strip()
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


def _bounded(criteria: list[str]) -> list[str]:
    if len(criteria) > MAX_CRITERIA:
        raise DataError(f"The story exceeds {MAX_CRITERIA} criteria. Split the story before review.")
    return criteria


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
        return _bounded(_items(lines)), notes  # the agent handed the field's value
    if kind == "task-list" and _name(name) == "body":
        headings = _titles(lines)
        if any(_name(title) == "body" for _, _, title in headings):
            raise DataError("The Body heading conflicts with unheaded tasks. Resolve the source with tug-criteria-source.")
        block, title = lines[:headings[0][0]] if headings else lines, name
    else:
        block, title = _block(lines, name)
    if block is None:
        return [], notes
    if title is not None and _name(title) != _name(name):
        notes.append(f"the criteria were found under \"{title}\", and the project profile names \"{name}\"")
    if kind == "task-list":
        # Discovery treats every heading, including a nested heading, as a new task list.
        headings = _titles(block)
        if headings:
            block = block[:headings[0][0]]
        found = _items(block, tasks_only=True)
        if not found:
            found = _items(block) if any(_ITEM.match(line) for line in block) else []
            if found:
                notes.append("they are a plain list, not check boxes")
        return _bounded(found), notes
    return _bounded(_items(block)), notes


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
    exact = data.get("exact")
    if exact is not None and (not isinstance(exact, str) or not re.fullmatch("[a-f0-9]{64}", exact)):
        raise DataError("invalid exact criteria digest")
    return taskstate.CriteriaRead(canonical_timestamp(data.get("at"), "criteria observation time"), digest, exact)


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


def compare(repo: Path, state: taskstate.TaskState, criteria: list[str], *, source: dict[str, str] | None = None, changes: list[str] | None = None) -> str:
    """Remember the last read in this checkout. Never retain the supplied story text here."""
    try:
        path = _observation_file(repo, state.task)
        prior = require_object(read_json_file(path), "criteria observation") if path.exists() else {}
        previous = _criteria_read(prior) if prior else None
    except DataError:
        previous = None  # A fresh read can repair a damaged local comparison file.
    digest = taskstate.criteria_digest(criteria)
    report = next((item.record for item in reversed(state.history) if item.record.get("report") == records.ACCEPTANCE), None)
    accepted = taskstate.criteria_digest(item["text"] for item in report["criteria"]) if report else None
    at = datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
    exact = proof.source_digest(source, criteria)
    _save_observation(path, {
        "at": at, "digest": digest, "source": source, "exact": exact, "items": [taskstate.criteria_digest([text]) for text in criteria],
    })
    different = previous is not None and (previous.digest != digest or previous.exact not in (None, exact))
    stale = report is not None and (accepted != digest or report.get("source_digest") not in (None, exact))
    if changes is not None and (different or (not previous and stale)):
        changes.append("criteria")
    if different:
        result = "Warning: acceptance criteria changed since the previous read. Review the scope."
    elif previous:
        result = "No change since the previous read."
    else:
        result = "First local comparison. Saved the baseline."
    if stale:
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
    if len(set(criteria)) != len(criteria):
        raise DataError("Duplicate acceptance criterion. Check the original tracker wording.")
    folder = _folder(repo)
    folder.mkdir(parents=True, exist_ok=True)
    pending = {
        "schema": "tug.acceptance-pending/1",
        "task": task,
        "commit": git("rev-parse", "HEAD", cwd=repo),
        "source": source,
        "criteria": criteria,
        "source_digest": proof.source_digest(source, criteria),
        "notes": notes,
        "at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }
    (folder / PENDING).write_text(pretty_json(pending), encoding="utf-8")
    return criteria


class Judged(NamedTuple):
    criteria: list[dict[str, Any]]  # text, status, evidence, as the report holds them
    blocked_reason: str | None
    notes: tuple[str, ...]  # what Tugboat changed in what the agent handed over, and why


def judge(repo: Path, given: object, pending: dict[str, Any] | None, *, context=None) -> Judged:
    """The criteria with their statuses, after Tugboat's own rules."""
    if pending is None:
        raise TugError("the criteria were not taken out first. Run `tug acceptance criteria --file ...` with the story's text.")
    if _ask(repo, "rev-parse", "HEAD") != pending["commit"]:
        raise TugError("the commit changed after the criteria were read. Read them again with `tug acceptance criteria`, then judge them for this commit.")
    if pending["source"] is None:
        return Judged([], "where this project keeps acceptance criteria is not chosen yet; the skill `tug-criteria-source` chooses it", ())
    texts = pending["criteria"]
    if len(set(texts)) != len(texts):
        raise DataError("Duplicate criterion.")
    if context and context[1].task != pending.get("task"):
        context = None
    if "source_digest" in pending and pending["source_digest"] != proof.source_digest(pending["source"], texts):
        raise DataError("The pending criteria changed. Read them again.")
    if not texts:
        where = f"{pending['source']['kind']} \"{pending['source']['name']}\""
        return Judged([], f"the story has no acceptance criteria in its {where}", ())
    report = require_object(given, "the judgement")
    require_exact_fields(report, required=frozenset({"criteria"}), label="the judgement")
    statuses: dict[int, dict[str, Any]] = {}
    for index, raw in enumerate(require_list(report["criteria"], "criteria", maximum=MAX_CRITERIA)):
        item = require_object(raw, f"criterion {index + 1}")
        require_exact_fields(item, required=frozenset({"number", "status", "evidence"}), optional=frozenset({"reference"}), label=f"criterion {index + 1}")
        number = require_int(item["number"], f"criterion {index + 1} number", minimum=1, maximum=len(texts))
        if number in statuses:
            raise DataError(f"criterion {number} is judged twice")
        statuses[number] = item
    criteria, notes = [], []
    for number, text in enumerate(texts, start=1):
        item = statuses.get(number)
        original = require_choice(item["status"], "criterion status", records.CRITERION_STATUSES) if item else records.UNVERIFIED
        status = original
        explanation = item and item["evidence"]
        evidence = explanation if isinstance(explanation, str) and explanation.strip() else None
        gap = ref = None
        if item is None:
            gap = "was not judged, so it is unverified"
            notes.append(f"criterion {number} {gap}")
        elif status in (records.MET, records.NOT_APPLICABLE):
            try:
                if not evidence:
                    raise DataError("it names no evidence" if status == records.MET else "supply an exclusion reason and scope inspection")
                if not item.get("reference") and _ONLY_BUILD.match(evidence):
                    raise DataError("a passing build or a clean analysis does not show the behaviour")
                if not item.get("reference"):
                    raise DataError("supply a scope inspection" if status == records.NOT_APPLICABLE else proof.CAPTURE)
                ref = proof.resolve(repo, item["reference"], text, pending["commit"], status, context)
            except DataError as error:
                gap = str(error).rstrip(".")
                notes.append(f"criterion {number} is unverified, not {original}: {gap}")
                status = records.UNVERIFIED
        criteria.append({"id": taskreport.identity(text), "text": text, "original": original, "status": status,
                         "evidence": evidence, "reference": ref, "gap": gap})
    return Judged(criteria, None, tuple(notes))


def revalidate(repo, address, state, report, *, handoff=False):
    """Reopen every supporting artifact before using a recorded decision."""
    if "source_digest" not in report:
        raise DataError("Legacy acceptance report lacks typed evidence. Repeat the acceptance report.")
    commit = git("rev-parse", "HEAD", cwd=repo)
    if report["commit"] != commit or report["task"] != state.task or report["repo"] != state.repo:
        raise DataError("Unrelated acceptance report. Repeat it for this task and commit.")
    path = _observation_file(repo, state.task)
    if report["criteria"] or handoff:
        if path.is_symlink() or not path.is_file():
            raise DataError("Missing tracker observation. Read the tracker again.")
        data = require_object(read_json_file(path), "criteria observation")
        texts = [item["text"] for item in report["criteria"]]
        if (_criteria_read(data).digest != taskstate.criteria_digest(texts)
                or data.get("items") != [taskstate.criteria_digest([text]) for text in texts]
                or data.get("source") != report["source"] or data.get("exact") != report["source_digest"]):
            raise DataError("Acceptance criteria changed or unavailable. Read the tracker again.")
        if handoff:
            last = max(taskstate._moment(item.record["at"]) for item in state.history
                       if item.record.get("report") in {records.ACCEPTANCE, records.QA_PACK})
            if not last < taskstate._moment(data["at"]) <= datetime.now(timezone.utc):
                raise DataError("Tracker scope is outdated. Read the story and run `tug acceptance compare --key KEY --file -` before handoff.")
    for item in report["criteria"]:
        ref = item["reference"]
        if not ref:
            continue
        request = {k: v for k, v in ref.items() if k not in {"artifact", "environment", "outcome", "result", "observations"}}
        resolved = proof.resolve(repo, request, item["text"], commit, item["status"], (address, state))
        if resolved != ref:
            raise DataError("Changed acceptance evidence. Repeat the acceptance report.")


def overall(judged: Judged) -> str:
    """One result for the task's state: blocked, failed (a criterion not met), untested (one unverified or blocked), or passed."""
    if judged.blocked_reason:
        return records.BLOCKED
    statuses = [item["status"] for item in judged.criteria]
    if records.NOT_MET in statuses:
        return records.FAILED
    if records.BLOCKED in statuses:
        return records.BLOCKED
    if records.MET not in statuses or not set(statuses) <= {records.MET, records.NOT_APPLICABLE}:
        return records.UNTESTED
    for item in judged.criteria:
        ref = item.get("reference")
        if not isinstance(ref, dict) or not item.get("evidence") or not item.get("text") or item.get("gap"):
            return records.UNTESTED
        try:
            proof.reference(ref, item["text"], ref.get("revision"), item["status"], resolved=True)
        except DataError:
            return records.UNTESTED
    return records.PASSED


def citation(item):
    """Show the supporting reference or the reason for a changed decision."""
    ref = item.get("reference")
    if not ref:
        return f"Original: {item['original']}. Gap: {item['gap']}." if item.get("gap") else ""
    if ref["kind"] == "static":
        return f"{ref['revision']} {ref['path']}:{ref['start']}-{ref['end']}. {ref['method']}"
    observed = ", ".join(f"{key}={value['actual']}" for key, value in ref["observations"].items())
    return (f"{ref['test']} ({ref['run']}, attempt {ref['attempt']}, {ref['environment']}). "
            f"Assertion {ref['result']}: {ref['outcome']} Observed: {observed}. Artifact SHA-256: {ref['artifact']}")


def summary(judged: Judged) -> str:
    if judged.blocked_reason:
        return judged.blocked_reason
    counts: dict[str, int] = {}
    for item in judged.criteria:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    if set(counts) == {records.NOT_APPLICABLE}:
        return "All criteria excluded. No applicable criterion was verified."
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
    if (observed and taskstate._moment(observed.at) >= taskstate._moment(pending["at"])
            and (observed.digest != taskstate.criteria_digest(pending["criteria"])
                 or observed.exact not in (None, pending.get("source_digest")))):
        raise TugError("acceptance criteria changed during review. Read the criteria again before recording.")
    source = pending.get("source") or {"kind": "section", "name": "not chosen"}
    commit = git("rev-parse", "HEAD", cwd=repo)
    if commit != pending["commit"] or [i["text"] for i in judged.criteria] != pending["criteria"]:
        raise DataError("The candidate or criteria changed during review.")
    branch = _ask(repo, "symbolic-ref", "--quiet", "--short", "HEAD")
    author = now.login or state.claims[0].author
    moment = datetime.now(timezone.utc)
    where = {"branch": branch, "commit": commit, "session": session, "surface": surface, "team_repo_revision": teamcopy.read_state(repo)["revision"]}
    report = {
        **_base_record(records.REPORT, state.task, now.repo, state.platform, author, now.machine, moment, contract=now.contract),
        **where,
        "schema": records.write_schema(records.REPORT, now.contract, records.ACCEPTANCE),
        "report": records.ACCEPTANCE,
        "source_digest": proof.source_digest(source, pending["criteria"]),
        "source": {"kind": source["kind"], "name": source["name"]},
        "criteria": judged.criteria,
        "blocked_reason": judged.blocked_reason,
    }
    report = records.validate_report(report)
    revalidate(repo, address, state, report)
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
    taskreport.refresh(address, report, repo=repo, notes=judged.notes)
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
