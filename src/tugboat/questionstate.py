"""Reconstruct independent advisory questions from verified, in-window reports."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from datetime import date, datetime, timedelta, timezone, tzinfo
from typing import Any, NamedTuple

from tugboat import recordcheck, records, recordstore, recordverify, waiting
from tugboat.recordstore import Stored


CLOSED = frozenset({"answered", "approved", "rejected", "risk-accepted"})


class Question(NamedTuple):
    key: str
    identifier: str
    status: str
    details: dict[str, Any] | None
    events: tuple[dict[str, Any], ...]  # includes the authors of responses, never inferred decision authority
    decision_lines: tuple[str, ...] = ()
    decided_proposal: str | None = None
    deferred: bool = False
    review_on: date | None = None
    review_zone: tzinfo = timezone.utc
    calendar_missing: bool = False
    needs_reassessment: bool = False


def _scope(event: dict[str, Any]) -> frozenset[str]:
    return frozenset(repo.casefold() for repo in event["question"]["repos"])


def _state(events: tuple[dict[str, Any], ...], partial: bool) -> Question:
    reports = [record["question"] for record in events]
    first = events[0]
    opening = next((q for q in reports if q["action"] == "open"), None)
    details = opening or next((q for q in reports if q["action"] == "summary"), None)
    answers = {q["answer"] for q in reports if q["action"] == "respond"}
    # Missing context and contradictory copies cannot turn an answer into a resolution.
    if not details or any(_scope(record) != _scope(first) for record in events):
        status = "unverified"
    elif any(q.get("conflict") or any(q[k] != details[k] for k in ("text", "owner", "scope", "reason"))
             for q in reports if q["action"] == "summary") or len(answers) > 1:
        status = "conflict"
    elif partial and answers:
        status = "unverified"
    else:
        status = "answered" if answers else "open"
    return Question(first["task"]["key"], reports[0]["question_id"], status, details, events)


def gaps(checked: recordverify.Checked) -> set[str]:
    """An unreadable record for another story does not invalidate this story's answers."""
    return {item.path.rpartition("/")[0].casefold() for item in (*checked.unverified, *checked.listing.unreadable)}


def compute(kept: Iterable[Stored], repo: str, *, task: dict[str, str] | None = None, partial: bool = False,
            incomplete: set[str] | None = None) -> list[Question]:
    """Group by the complete tracker key and opening ID. Input order never selects an answer."""
    groups: dict[tuple[str, str, str], dict[str, dict[str, Any]]] = defaultdict(dict)
    for item in kept:
        record = item.record
        if record.get("report") != records.QUESTION:
            continue
        tracker, key = record["task"]["tracker"], record["task"]["key"].casefold()
        if task and (tracker != task["tracker"] or key != task["key"].casefold()):
            continue
        if repo.casefold() not in _scope(record) or recordcheck.findings(record):
            continue
        group = groups[tracker, key, record["question"]["question_id"]]
        group[record["id"]] = record
    questions = []
    for group in groups.values():
        events = tuple(sorted(group.values(), key=lambda record: (datetime.fromisoformat(record["at"]), record["id"])))
        path = recordstore.task_path(events[0]["task"]).casefold()
        questions.append(_state(events, partial or bool(incomplete and path in incomplete)))
    return sorted(questions, key=lambda question: question.identifier)


def expiring(questions: Sequence[Question], at: datetime | None = None) -> bool:
    """Warn during the last 30 days of the newest copy of any pending question."""
    from tugboat.taskstate import cutoff

    soon = cutoff((at or datetime.now(timezone.utc)) + timedelta(days=30))
    return any(q.status not in CLOSED and all(datetime.fromisoformat(event["at"]) < soon for event in q.events)
               for q in questions)


def summary(questions: Sequence[Question], *, at: datetime | None = None) -> list[str]:
    """One next action, independent of the developer's checkpoint choice."""
    pending = [q for q in questions if q.status not in CLOSED]
    if not pending:
        return []
    now = at or datetime.now(timezone.utc)
    first = min(pending, key=lambda q: waiting.priority(q, now))
    lines = [f"Outstanding questions: {len(pending)}. {first.key} ({first.status})"]
    lines.append(waiting.reminder(first, now))
    if first.details:
        d = first.details
        lines.extend([f"Owner: {d['owner']}. Question: {d['text']}", f"Scope: {d['scope']}", f"Reason: {d['reason']}"])
    if first.decision_lines:
        lines.append(first.decision_lines[0])
    elif first.status == "conflict":
        lines.append("Answers disagree. Review both before relying on either.")
    if first.status == "unverified" and not first.needs_reassessment:
        lines.append("Question history is incomplete. Check the missing records.")
    if expiring(pending, at):
        lines.append("Some question history expires within 30 days. Review it before the next handover.")
    lines.append(f"Review with `tug question show {first.key} {first.identifier}`.")
    return lines
