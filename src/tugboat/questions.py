"""Local question commands and summaries for checkpoints and handovers."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tugboat import brief, profile, questionstate, recordcheck, records, recordstore, recordverify, stories, storyreview, taskstate, teamcopy
from tugboat.address import TeamRepoAddress
from tugboat.errors import DataError, TugError
from tugboat.taskstart import _base_record


def _write(address: TeamRepoAddress, parent: dict[str, Any], contract: int, event: dict[str, Any]) -> str:
    report = _base_record(records.REPORT, parent["task"], parent["repo"], parent["platform"], parent["author"],
                          parent["machine"], datetime.now(timezone.utc), contract=contract)
    report.update({field: parent[field] for field in ("branch", "commit", "session", "surface", "team_repo_revision")})
    report["schema"] = records.write_schema(records.REPORT, contract, records.QUESTION)
    report["report"] = records.QUESTION
    report["question"] = {"question_id": report["id"], **event}
    return recordcheck.write(address, report).record["question"]["question_id"]


def remember(address: TeamRepoAddress, parent: dict[str, Any], contract: int,
             items: tuple[questionstate.Question, ...] | None = None) -> None:
    """Carry unresolved work forward separately. Never copy an answer as an approval."""
    if items is None:
        items = taskstate.load(address, parent["task"], parent["repo"]).questions
    for item in items:
        if item.status in ("open", "conflict") and item.details:
            _write(address, parent, contract, {**item.details, "action": "summary", "conflict": item.status == "conflict"})


def _show(item: questionstate.Question) -> list[str]:
    lines = [f"{item.key} {item.identifier} ({item.status})"]
    if item.details:
        data = item.details
        lines.extend([data["text"], f"Owner: {data['owner']}", f"Scope: {data['scope']}", f"Reason: {data['reason']}",
                      "Repositories: " + ", ".join(data["repos"])])
        if not any(event["question"]["action"] == "open" for event in item.events):
            lines.append("Only a summary remains. The original opening is unavailable.")
    else:
        lines.append("The original question is unavailable. Its answer cannot establish closure.")
    for event in item.events:
        q = event["question"]
        lines.append(f"{event['at']} {event['author']} {q['action']} {event['id']}" +
                     (f" — {q['answer']}" if "answer" in q else ""))
    lines.append("A reported answer grants no approval.")
    return lines


def run(repo: Path, address: TeamRepoAddress, args: argparse.Namespace, *, draft: object | None = None) -> str:
    current = profile.load(address, read_only=True).profile
    now = brief.position(repo, address)
    entry = profile.find_repo(current, now.repo) if current and now else None
    if not entry or not current or not now:
        raise TugError("questions require a configured app repository")
    tracker = current["tracker"]["kind"]
    if tracker == "none":
        raise TugError("questions require Jira or GitHub Projects")
    key = storyreview.scoped_key(current, args.key) if args.key else None
    task = {"tracker": tracker, "key": key} if key else None
    checked = recordverify.load(address)
    kept, expired = taskstate.within_window(checked.listing.records)
    gaps = questionstate.gaps(checked)
    partial = checked.listing.cut_short or bool(gaps if not task else recordstore.task_path(task).casefold() in gaps)
    items = questionstate.compute(kept, now.repo, task=task, partial=checked.listing.cut_short, incomplete=gaps)
    if not task:
        scoped = []
        for item in items:
            try:
                storyreview.scoped_key(current, item.key)
            except DataError:
                continue
            scoped.append(item)
        items = scoped
    notes = ["Local history only. Other machines must publish before `tug sync` can retrieve their answers."]
    if partial:
        notes.append("Partial history. Some records could not be read or verified. Run `tug sync`.")
    if expired:
        notes.append("Records older than six months were excluded. Missing history cannot establish closure.")
    if questionstate.expiring(items):
        notes.append("Some question history expires within 30 days. Review it before the next handover.")
    if args.action == "list":
        shown = [item for item in items if args.all or item.status != "answered"]
        lines = [f"{len(shown)} {'question' if len(shown) == 1 else 'questions'} shown for {now.repo}."]
        for item in shown:
            info = f"{item.details['owner']} — {item.details['text']}" if item.details else "Missing question"
            lines.append(f"{item.key} {item.identifier} ({item.status}) {info}")
        return "\n".join([*lines, *notes])

    assert task is not None
    if args.action == "open":
        saved = stories.load(address)
        found = stories.find(saved, key) if saved and saved.tracker == tracker else None
        if found:
            task = dict(found.task)
        else:
            state = taskstate.compute(kept, task, now.repo)
            if not state or not state.step:
                raise TugError("open a question for a saved story or an existing task. Refresh the story list with `tug-pick-story`.")
        repos = {now.repo.casefold(): entry["github"]}
        for slug in args.repo:
            other = profile.find_repo(current, slug)
            if not other:
                raise TugError("an affected repository is outside this project")
            repos[slug.casefold()] = other["github"]
        event = {"action": "open", "text": args.text, "owner": args.owner, "reason": args.reason,
                 "scope": args.scope, "repos": sorted(repos.values())}
    else:
        selected = next((item for item in items if item.identifier == args.identifier), None)
        if not selected:
            raise TugError("no matching question in the last six months for this story and repository. Run `tug sync` to check shared history.")
        if args.action == "review":
            from tugboat import decisionpolicy, paths

            preview = decisionpolicy.review(paths.team_repo_clone(address), selected, args.decision_type, draft, partial=partial)
            return "\n".join([preview, *notes])
        if args.action == "show":
            return "\n".join([*_show(selected), *notes])
        if selected.status != "open" or not selected.details:
            raise TugError(f"this question is {selected.status}. Review its history before making another decision.")
        task = selected.events[0]["task"]
        event = {"action": "respond", "question_id": selected.identifier, "repos": selected.details["repos"], "answer": args.answer}

    author = now.login or args.login
    if not author or (now.login and args.login and now.login.casefold() != args.login.casefold()):
        raise TugError("use the signing account for this machine, or pass --login ACCOUNT when no signing account is configured")
    if not now.commit or not now.team_repo_revision:
        raise TugError("a question requires an app commit and a synced team revision")
    parent = {**now._asdict(), "task": task, "author": author, "platform": entry["platform"], "session": None, "surface": None}
    identifier = _write(address, parent, teamcopy.contract(repo, address), event)
    message = "Opened question" if args.action == "open" else "Recorded an answer to"
    return (f"{message} {task['key']} {identifier} on this machine. No approval was granted.\n"
            "Use `tug records publish` to share it." + ("\n" + notes[1] if partial else ""))
