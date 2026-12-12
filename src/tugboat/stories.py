"""The developer's assigned stories, as the agent read them from the tracker, kept on this machine.

`tug` has no connection to the tracker. The agent tool has: the Atlassian
connection for Jira, the GitHub connection for GitHub Projects. So the
skill `tug-pick-story` reads the signed-in developer's open stories there
and hands them to `tug stories save`, which checks them, puts them into
one shape for both trackers, and keeps them with the time they were read.

`tug stories list` shows them, filtered by the saved tracker fields, with
their age. When the tracker cannot be reached, that saved list is what the
developer picks from, and its age says how old it is.

A story becomes the same task record whichever tracker it came from:

    {"task": {"tracker": ..., "key": ...},
     "story": {"title": ..., "url": ..., "epic": ..., "milestone": ...}}

which is what the first event of a task holds. Nothing here changes the
tracker, and nothing here is published: the list stays on the machine.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, NamedTuple

from tugboat import formats, paths, profile, records
from tugboat.address import TeamRepoAddress
from tugboat.errors import DataError
from tugboat.strict_json import MAX_BYTES, pretty_json, read_json_file
from tugboat.validate import canonical_timestamp, require_choice, require_exact_fields, require_list, require_object, require_unique, utc_now

SCHEMA = "tug.stories/1"
MAX_STORIES = 300
STALE_HOURS = 24  # a list older than this is called old
TRACKER_NAMES = {"jira": "Jira", "github-projects": "GitHub Projects"}


_COMMON_DETAILS = frozenset({"issue_type", "priority", "category", "phase", "points"})
_JIRA_DETAILS = frozenset({"sprints", "components", "fix_versions"})
CATEGORIES = frozenset({"todo", "in-progress", "done"})
PHASES = frozenset({"backlog", "ready", "development", "review", "qa", "blocked", "done", "unknown"})
_STATUS_PHASE = {
    "backlog": "backlog", "to do": "backlog", "ready for development": "ready",
    "in development": "development", "in progress": "development", "in review": "review",
    "code review": "review", "ready for qa": "qa", "in qa": "qa", "testing": "qa",
    "blocked": "blocked", "on hold": "blocked",
}


def workflow(status: str | None, details: Mapping[str, Any], tracker: str) -> str:
    """Use the tracker category for completion. A project may name a more specific open phase."""
    name = (status or "").casefold()
    category = details.get("category")
    explicit = details.get("phase")
    closed = tracker == "github-projects" and name == "closed"
    if (closed and category not in (None, "done")) or (tracker == "github-projects" and not closed and category == "done"):
        raise DataError("the issue state and workflow category conflict")
    if category == "done" or closed:
        if explicit not in (None, "done"):
            raise DataError("a completed issue cannot have an open phase")
        return "done"
    if explicit == "done":
        raise DataError("completion requires the Done category or a closed GitHub issue")
    if explicit:
        return explicit
    return _STATUS_PHASE.get(name, {"todo": "backlog", "in-progress": "development"}.get(category, "unknown"))


class Story(NamedTuple):
    task: dict[str, str]  # tracker and key
    story: dict[str, Any]  # title, url, epic, milestone: as the first event of a task holds them
    status: str | None  # the tracker's own word for where the story stands
    repo: str | None  # the GitHub repo of an issue. None for Jira.
    details: dict[str, Any]  # Local picker fields. Never copied into shared records.

    @property
    def versions(self) -> list[str]:
        # Older Jira lists have only the first version. GitHub has a single milestone.
        milestone = self.story["milestone"]
        return self.details.get("fix_versions") or ([milestone] if milestone else [])

    @property
    def record(self) -> dict[str, Any]:
        """The task record: the same shape for both trackers."""
        return {"task": dict(self.task), "story": dict(self.story)}


class Saved(NamedTuple):
    tracker: str
    user: str
    retrieved_at: str
    stories: tuple[Story, ...]
    left_out: int = 0
    jira_projects: tuple[str, ...] = ()


class Filters(NamedTuple):
    active_sprint: bool = False
    sprint: str | None = None
    component: str | None = None
    issue_type: str | None = None
    priority: str | None = None
    status: str | None = None
    fix_version: str | None = None

    def checked(self) -> Filters:
        """Apply the same name checks to offline filters and query values."""
        return self._replace(**{
            key: records._line(value, "--" + key.replace("_", "-"), 200)
            for key, value in self._asdict().items() if key != "active_sprint" and value is not None
        })

    def missing_fields(self, saved: Saved) -> list[str]:
        """Missing fields in legacy lists or incomplete tracker responses are unknown."""
        wanted = {
            "sprints": self.active_sprint or self.sprint is not None,
            "components": self.component is not None,
            "issue_type": self.issue_type is not None,
            "priority": self.priority is not None,
            "fix_versions": self.fix_version is not None,
        }
        missing = [key.replace("_", " ") for key, used in wanted.items() if used and any(key not in story.details for story in saved.stories)]
        if self.active_sprint and any(s["state"] is None for story in saved.stories for s in story.details.get("sprints", [])):
            missing.append("sprint state")
        if self.status is not None and any(story.status is None for story in saved.stories):
            missing.append("status")
        return missing

    def matches(self, story: Story) -> bool:
        def same(value: str | None, wanted: str | None) -> bool:
            return wanted is None or (value is not None and value.casefold() == wanted.casefold())

        details = story.details
        if self.active_sprint or self.sprint is not None:
            # An active sprint and a named sprint must refer to the same membership.
            if not any(
                same(sprint["name"], self.sprint) and (not self.active_sprint or sprint["state"] == "active")
                for sprint in details.get("sprints", [])
            ):
                return False
        return (
            same(story.status, self.status)
            and same(details.get("issue_type"), self.issue_type)
            and same(details.get("priority"), self.priority)
            and (self.component is None or any(same(name, self.component) for name in details.get("components", [])))
            and (self.fix_version is None or any(same(name, self.fix_version) for name in story.versions))
        )


def jql(tracker: dict[str, Any], filters: Filters = Filters(), *, report: str | None = None, project: str | None = None) -> str:
    """Query only the configured projects before the tracker limits its results."""
    if tracker["kind"] != "jira":
        raise DataError("this project does not use Jira")
    filters = filters.checked()
    projects = tracker.get("jira_projects", [])
    if project is not None:
        requested = formats.jira_project(project)
        if projects and requested not in projects:
            raise DataError("the requested Jira project is outside the project profile")
        projects = [requested]
    keys = ", ".join(f'"{formats.jira_project(key)}"' for key in projects)
    clauses = [f"project in ({keys})"] if keys else []
    if report == "release" and not filters.fix_version:
        raise DataError("a release report requires --fix-version")
    if report == "sprint":
        filters = filters._replace(active_sprint=True)
    if report != "release":
        clauses.append("assignee = currentUser()")
    if report is None:
        clauses.append("statusCategory != Done")
    if filters.active_sprint:
        clauses.append("sprint in openSprints()")
    for field, value in (
        ("sprint", filters.sprint), ("component", filters.component), ("issuetype", filters.issue_type),
        ("priority", filters.priority), ("status", filters.status), ("fixVersion", filters.fix_version),
    ):
        if value is not None:
            escaped = value.replace("\\", "\\\\").replace('"', '\\"')
            clauses.append(f'{field} = "{escaped}"')
    return " AND ".join(clauses) + " ORDER BY updated DESC"


# ------------------------------------------------------------------ checking


def points(value: object, label: str) -> Decimal:
    """Preserve decimal estimates. Zero is a verified estimate, never a missing value."""
    if type(value) not in (int, float) or not 0 <= value <= 1_000_000:
        raise DataError(f"{label} must be a number from 0 to 1000000")
    return Decimal(str(value))


def _details(item: Mapping[str, Any], label: str) -> dict[str, Any]:
    details: dict[str, Any] = {}
    if item.get("points") is not None:
        points(item["points"], f"{label} points")
        details["points"] = item["points"]
    for key, allowed in (("category", CATEGORIES), ("phase", PHASES)):
        if item.get(key) is not None:
            details[key] = require_choice(item[key], key, allowed)
    for key in ("issue_type", "priority"):
        if item.get(key) is not None:
            details[key] = records._line(item[key], f"{label} {key}", 200)
    for key in ("components", "fix_versions"):
        if item.get(key) is not None:
            names = records._lines(item[key], f"{label} {key}", maximum=100, length=200)
            require_unique([name.casefold() for name in names], f"{label} {key}")
            details[key] = names
    if item.get("sprints") is not None:
        sprints = []
        for raw in require_list(item["sprints"], f"{label} sprints", maximum=100):
            sprint = require_object(raw, f"{label} sprint")
            require_exact_fields(sprint, required=frozenset({"name", "state"}), label=f"{label} sprint")
            name = records._line(sprint["name"], f"{label} sprint name", 200)
            state = sprint["state"]
            if state is not None:
                state = require_choice(records._line(state, "sprint state", 20).lower(), "sprint state", frozenset({"active", "closed", "future"}))
            sprints.append({"name": name, "state": state})
        details["sprints"] = sprints
    return details


def _story(raw: object, tracker: str, label: str) -> Story:
    item = require_object(raw, label)
    optional = _COMMON_DETAILS | _JIRA_DETAILS if tracker == "jira" else _COMMON_DETAILS
    require_exact_fields(item, required=frozenset({"key", "title", "url", "epic", "milestone", "status"}), optional=optional, label=label)
    details = _details(item, label)
    task = records._task({"tracker": tracker, "key": item["key"]}, f"{label} key")
    story = records._story({field: item[field] for field in ("title", "url", "epic", "milestone")}, label)
    status = None if item["status"] is None else records._line(item["status"], f"{label} status", 60)
    workflow(status, details, tracker)
    repo = task["key"].partition("#")[0] if tracker != "jira" else None
    if "fix_versions" in details:
        versions = details["fix_versions"]
        first = versions[0] if versions else None
        if story["milestone"] is not None and story["milestone"] != first:
            raise DataError(f"{label} milestone must match the first fix version")
        story["milestone"] = first
    return Story(task, story, status, repo, details)


def check(data: object, tracker: str, app_repos: list[str] | None = None, *, jira_projects: tuple[str, ...] = ()) -> Saved:
    """What the agent handed over, checked and in one shape. Count and omit stories outside the configured repos or Jira projects."""
    given = require_object(data, "the stories")
    require_exact_fields(given, required=frozenset({"tracker", "user", "stories"}), label="the stories")
    found = require_choice(given["tracker"], "the stories' tracker", frozenset(TRACKER_NAMES))
    if found != tracker:
        raise DataError(f"the stories are from {TRACKER_NAMES[found]}, and this project's tracker is {TRACKER_NAMES[tracker]}")
    user = records._line(given["user"], "the signed-in user", 200)
    raw = require_list(given["stories"], "the stories", maximum=MAX_STORIES)
    stories = [_story(item, tracker, f"story {index + 1}") for index, item in enumerate(raw)]
    require_unique([story.task["key"] for story in stories], "the stories' keys")
    kept = stories
    if app_repos is not None and tracker != "jira":
        wanted = {repo.lower() for repo in app_repos}
        kept = [story for story in stories if (story.repo or "").lower() in wanted]
    if tracker == "jira" and jira_projects:
        kept = [story for story in stories if story.task["key"].partition("-")[0] in jira_projects]
    return Saved(tracker, user, utc_now(), tuple(kept), len(stories) - len(kept), jira_projects)


def _to_json(saved: Saved) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "tracker": saved.tracker,
        **({"jira_projects": list(saved.jira_projects)} if saved.jira_projects else {}),
        "user": saved.user,
        "retrieved_at": saved.retrieved_at,
        "stories": [{**story.record, "status": story.status, **story.details} for story in saved.stories],
    }


def _from_json(data: object) -> Saved:
    found = require_object(data, "the saved stories")
    require_exact_fields(found, required=frozenset({"schema", "tracker", "user", "retrieved_at", "stories"}), optional=frozenset({"jira_projects"}), label="the saved stories")
    if found["schema"] != SCHEMA:
        raise DataError("the saved stories were written by another version of tug")
    tracker = require_choice(found["tracker"], "tracker", frozenset(TRACKER_NAMES))
    stories = []
    for index, raw in enumerate(require_list(found["stories"], "stories", maximum=MAX_STORIES)):
        item = require_object(raw, f"saved story {index + 1}")
        require_exact_fields(item, required=frozenset({"task", "story", "status"}), optional=_COMMON_DETAILS | _JIRA_DETAILS, label=f"saved story {index + 1}")
        task = records._task(item["task"], "saved task")
        if task["tracker"] != tracker:
            raise DataError("saved task belongs to another tracker")
        flat = {"key": task["key"], **records._story(item["story"], "saved story"), "status": item["status"]}
        flat.update({key: item[key] for key in _COMMON_DETAILS | _JIRA_DETAILS if key in item})
        stories.append(_story(flat, tracker, f"saved story {index + 1}"))
    projects = tuple(formats.jira_project(key) for key in require_list(found.get("jira_projects", []), "jira_projects", maximum=100))
    return Saved(tracker, records._line(found["user"], "user", 200), canonical_timestamp(found["retrieved_at"], "retrieved_at"), tuple(stories), jira_projects=projects)


# ------------------------------------------------------------------- storing


def file(address: TeamRepoAddress) -> Path:
    return paths.stories_file(address)


def save(address: TeamRepoAddress, saved: Saved) -> Path:
    target = file(address)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".tmp")
    data = pretty_json(_to_json(saved)).encode("utf-8")
    if len(data) > MAX_BYTES:
        raise DataError("the story list is too large to read back. Keep fewer stories.")
    temporary.write_bytes(data)
    os.replace(temporary, target)
    return target


def load(address: TeamRepoAddress) -> Saved | None:
    """The saved list. None when there is none, or it cannot be read."""
    if not file(address).is_file():
        return None
    current = profile.load(address).profile
    return for_profile(address, current) if current else None


def for_profile(address: TeamRepoAddress, current: dict[str, Any]) -> Saved | None:
    """Discard obsolete assignments, including when init or sync changes the scope."""
    target = file(address)
    if not target.is_file():
        return None
    try:
        saved = _from_json(read_json_file(target))
    except DataError:
        return None
    tracker = current["tracker"]
    projects = tuple(tracker.get("jira_projects", []))
    if saved.tracker != tracker["kind"] or saved.jira_projects != projects:
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass  # Even a read-only cache must never supply a story from the old tracker.
        return None
    if projects and any(story.task["key"].partition("-")[0] not in projects for story in saved.stories):
        return None
    return saved


# ----------------------------------------------------------------- showing


def age(retrieved_at: str, now: datetime | None = None) -> str:
    moment = datetime.fromisoformat(retrieved_at.replace("Z", "+00:00"))
    minutes = int(((now or datetime.now(timezone.utc)) - moment).total_seconds() // 60)
    if minutes < 2:
        return "just now"
    for size, word in ((24 * 60, "day"), (60, "hour"), (1, "minute")):
        if minutes >= size:
            count = minutes // size
            return f"{count} {word}{'' if count == 1 else 's'} ago"
    return "just now"


def _matches(value: str | None, wanted: str | None) -> bool:
    return wanted is None or (value is not None and wanted.casefold() in value.casefold())


def choose(saved: Saved, *, epic: str | None = None, milestone: str | None = None, repo: str | None = None, project: str | None = None, filters: Filters = Filters(), phase: str | None = None) -> list[Story]:
    """Apply all filters together. Epic, milestone and repo retain their partial matches."""
    filters = filters.checked()
    if saved.tracker != "jira" and (filters.active_sprint or any(value is not None for value in (filters.sprint, filters.component, filters.fix_version))):
        raise DataError("sprint, component and fix version filters require Jira. Use --milestone for GitHub.")
    if project is not None:
        if saved.tracker != "jira":
            raise DataError("--project is for Jira. Use --repo for GitHub.")
        project = formats.jira_project(project)
    if repo is not None and saved.tracker == "jira":
        raise DataError("--repo is for GitHub. Use --project for Jira.")
    return [
        story
        for story in saved.stories
        if project is None or story.task["key"].startswith(project + "-")
        if _matches(story.story["epic"], epic) and _matches(story.repo, repo)
        if milestone is None or any(_matches(version, milestone) for version in story.versions)
        if phase is None or workflow(story.status, story.details, saved.tracker) == phase
        if filters.matches(story)
    ]


def find(saved: Saved, key: str) -> Story | None:
    return next((story for story in saved.stories if story.task["key"].lower() == key.strip().lower()), None)


def render(saved: Saved, shown: list[Story], now: datetime | None = None) -> str:
    from tugboat.brief import one_line, when

    hours = (((now or datetime.now(timezone.utc)) - datetime.fromisoformat(saved.retrieved_at.replace("Z", "+00:00"))).total_seconds()) / 3600
    old = f" It is older than {STALE_HOURS} hours: ask the agent to read the tracker again." if hours > STALE_HOURS else ""
    lines = [
        f"Assigned stories of {one_line(saved.user, 100)} in {TRACKER_NAMES[saved.tracker]}, read {age(saved.retrieved_at, now)} ({when(saved.retrieved_at)}).{old}",
        f"{len(shown)} of {len(saved.stories)} shown." if len(shown) != len(saved.stories) else f"{len(shown)} {'story' if len(shown) == 1 else 'stories'}.",
    ]
    for number, story in enumerate(shown, start=1):
        parts = [f"{number}. {story.task['key']} - {one_line(story.story['title'], 120)}"]
        details = story.details
        for label, value in (
            ("epic", story.story["epic"]), ("milestone", story.story["milestone"] if "fix_versions" not in details else None),
            ("type", details.get("issue_type")), ("priority", details.get("priority")), ("status", story.status),
        ):
            if value:
                parts.append(f"[{label}: {one_line(value, 60)}]")
        if "points" in details:
            parts.append(f"[points: {details['points']}]")
        if "category" in details or "phase" in details:
            parts.append(f"[phase: {workflow(story.status, details, saved.tracker)}]")
        sprints = [s["name"] + " (" + (s["state"] or "unknown") + ")" for s in details.get("sprints", [])]
        for label, values in (("sprints", sprints), ("components", details.get("components")), ("fix versions", details.get("fix_versions"))):
            if values:
                parts.append(f"[{label}: {one_line(', '.join(values), 200)}]")
        lines.append(" ".join(parts))
    if not shown:
        lines.append("No story matches.")
    return "\n".join(lines)


def epics_and_milestones(saved: Saved) -> tuple[list[str], list[str]]:
    """The epics and milestones in the list, for the developer's filter."""
    epics = sorted({story.story["epic"] for story in saved.stories if story.story["epic"]}, key=str.casefold)
    milestones = sorted({version for story in saved.stories for version in story.versions}, key=str.casefold)
    return epics, milestones
