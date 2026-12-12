"""Local question reminders. A date never authorises work or sends a message."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from tugboat import paths, teamcopy
from tugboat.address import TeamRepoAddress
from tugboat.errors import DataError, TugError
from tugboat.gitrun import git
from tugboat.strict_json import MAX_BYTES, parse_json
from tugboat.validate import require_exact_fields, require_int, require_list, require_object, require_text, require_unique, validate_date

if TYPE_CHECKING:
    from tugboat.questionstate import Question

FILE = "permissions/review-calendar.json"
SCHEMA = "tug.review-calendar/1"


def validate(raw: object) -> dict[str, Any]:
    data = require_object(raw, "review calendar")
    require_exact_fields(data, required=frozenset({"schema", "timezone", "working_days", "holidays", "review_after_days"}),
                         label="review calendar")
    if data["schema"] != SCHEMA:
        raise DataError(f"expected {SCHEMA}")
    name = require_text(data["timezone"], "team time zone", 100)
    try:
        zone = ZoneInfo(name)
    except (ValueError, ZoneInfoNotFoundError, OSError) as error:
        raise DataError("unknown team time zone. Use a name such as Europe/London") from error
    days = [require_int(v, "weekday", minimum=1, maximum=7)
            for v in require_list(data["working_days"], "working days", minimum=1, maximum=7)]
    if len(set(days)) != len(days):
        raise DataError("working days must be distinct")
    holidays = [validate_date(v, "holiday") for v in require_list(data["holidays"], "holidays", maximum=500)]
    return {"zone": zone, "days": set(days), "holidays": set(require_unique(holidays, "holidays")),
            "after": require_int(data["review_after_days"], "review_after_days", minimum=1, maximum=365)}


def calendar(address: TeamRepoAddress) -> dict[str, Any] | None:
    clone = paths.team_repo_clone(address)
    rev = teamcopy.approved_revision(clone)
    info = git("ls-tree", "-l", rev, "--", FILE, cwd=clone).split()
    if not info:
        return None
    if len(info) < 4 or info[0] not in {"100644", "100755"} or int(info[3]) > MAX_BYTES:
        raise DataError("the review calendar must be a regular JSON file")
    return validate(parse_json(git("show", f"{rev}:{FILE}", cwd=clone)))


def due(opened: datetime, settings: dict[str, Any]) -> date:
    day = opened.astimezone(settings["zone"]).date()
    left = settings["after"]
    while left:
        day += timedelta(days=1)
        if day.isoweekday() in settings["days"] and day.isoformat() not in settings["holidays"]:
            left -= 1
    return day


def opened_at(question: Question) -> datetime | None:
    return next((datetime.fromisoformat(e["at"]) for e in question.events if e["question"]["action"] == "open"), None)


def schedule(address: TeamRepoAddress, questions: list[Question]) -> list[Question]:
    from tugboat.questionstate import CLOSED

    if not any(q.status not in CLOSED and not q.deferred for q in questions):
        return questions
    try:
        settings = calendar(address)
    except TugError:
        return [q if q.deferred else q._replace(calendar_missing=True) for q in questions]
    if not settings:
        return questions
    result = []
    for q in questions:
        opened = opened_at(q)
        if opened and not q.deferred and q.status not in CLOSED and q.status != "unverified":
            try:
                q = q._replace(review_on=due(opened, settings), review_zone=settings["zone"])
            except (ValueError, OverflowError):
                q = q._replace(calendar_missing=True)
        result.append(q)
    return result


def priority(q: Question, at: datetime) -> date:
    if q.review_on and q.review_on <= at.astimezone(q.review_zone).date():
        return q.review_on
    return date.max


def reminder(q: Question, at: datetime | None = None) -> str:
    from tugboat.questionstate import CLOSED

    if q.status in CLOSED:
        return ""
    now = at or datetime.now(timezone.utc)
    opened = opened_at(q)
    if not opened or opened > now:
        return "Waiting time unknown. Check the original request."
    minutes = int((now - opened).total_seconds() // 60)
    days, rest = divmod(minutes, 1440)
    hours, minutes = divmod(rest, 60)
    text = f"Waiting {days}d {hours}h {minutes}m."
    if q.calendar_missing:
        return text + " Team review calendar unavailable."
    if not q.review_on:
        return text
    delta = (now.astimezone(q.review_zone).date() - q.review_on).days
    label = "Review overdue" if delta > 0 else "Review due today" if delta == 0 else "Review scheduled"
    return f"{text} {label} ({q.review_on} {q.review_zone})."
