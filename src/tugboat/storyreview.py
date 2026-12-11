"""Read-only review of tracker relationships and repository evidence."""

from __future__ import annotations

from typing import Any

from tugboat import records
from tugboat.errors import DataError
from tugboat.validate import require_choice, require_exact_fields, require_list, require_object, validate_repo_ref

_RELATIONS = {
    "blocked-by": "Blocked by",
    "depends-on": "Depends on",
    "blocks": "Blocks",
    "related": "Related",
    "epic": "Epic",
    "parent": "Parent",
    "subtask": "Subtask",
}


def relationships(key: str, tracker: str, raw: object) -> dict[str, list[tuple[str, str]]] | None:
    if raw is None:
        return None
    groups: dict[str, list[tuple[str, str]]] = {kind: [] for kind in _RELATIONS}
    seen = set()
    for item in require_list(raw, "links", maximum=300):
        link = require_object(item, "linked issue")
        require_exact_fields(link, required=frozenset({"kind", "key", "state"}), label="linked issue")
        kind = require_choice(link["kind"], "relationship", frozenset(_RELATIONS))
        other = records._task({"tracker": tracker, "key": link["key"]}, "linked issue")["key"]
        pair = (kind, other.casefold())
        if other.casefold() == key.casefold() or pair in seen:
            raise DataError("a story cannot link to itself or repeat the same relationship")
        seen.add(pair)
        state = require_choice(link["state"], "linked issue state", frozenset({"open", "done", "unknown"}))
        groups[kind].append((other, state))
    return groups


def _relationships(key: str, tracker: str, raw: object) -> list[str]:
    groups = relationships(key, tracker, raw)
    if groups is None:
        return ["Dependencies and hierarchy: unverified. The tracker did not supply the links."]
    prerequisites = groups["blocked-by"] + groups["depends-on"]
    blockers = [key for key, state in prerequisites if state == "open"]
    unknown = [key for key, state in prerequisites if state == "unknown"]
    lines = []
    if blockers:
        lines.append("Open prerequisites: " + ", ".join(blockers) + ". Review before starting.")
    if unknown:
        lines.append("Unverified prerequisites: " + ", ".join(unknown) + ".")
    if not blockers and not unknown:
        lines.append("No open prerequisites in the supplied links.")
    for kind in ("epic", "parent", "subtask", "blocked-by", "depends-on", "blocks", "related"):
        if groups[kind]:
            lines.append(f"{_RELATIONS[kind]}: " + ", ".join(f"{other} ({state})" for other, state in groups[kind]) + ".")
    if not any(groups[kind] for kind in ("epic", "parent", "subtask")):
        lines.append("No hierarchy in the supplied links.")
    return lines


def _repositories(key: str, repos: list[dict[str, Any]], evidence: dict[str, Any]) -> list[str]:
    """Name only profile repositories. Never equate a generic backend label with a specific repo."""
    known = {repo["github"].casefold(): repo["github"] for repo in repos}
    explicit = set()
    platforms = set()
    for name in records._lines(evidence.get("repos", []), "repos", maximum=50, length=150):
        explicit.add(validate_repo_ref(name, "repo").casefold())
    for field in ("components", "labels", "platforms"):
        for name in records._lines(evidence.get(field, []), field, maximum=100, length=200):
            value = name.casefold().removeprefix("repo:").strip()
            if value in {"ios", "android"}:
                platforms.add(value)
            elif value in known:
                explicit.add(value)
    lines = []
    if "#" in key:
        origin = key.partition("#")[0].casefold()
        lines.append(f"Issue repository: {known[origin]}.")
    for name in sorted(explicit):
        if name in known:
            lines.append(f"Named repository: {known[name]}.")
        else:
            lines.append(f"Outside the project profile: {name}.")
    for platform in sorted(platforms):
        matches = sorted(repo["github"] for repo in repos if repo["platform"] == platform)
        if matches:
            lines.append(f"Candidates for {platform}: {', '.join(matches)}." + (" Confirm which apply." if len(matches) > 1 else ""))
        else:
            lines.append(f"No repository for {platform} in the profile.")
    if not platforms and not explicit:
        lines.append("Affected repositories: unclear. No explicit repository or platform evidence.")
    return lines


def scoped_key(profile: dict[str, Any], key: str) -> str:
    tracker = profile["tracker"]
    task = records._task({"tracker": tracker["kind"], "key": key}, "story")
    key = task["key"]
    if tracker["kind"] == "jira":
        projects = tracker.get("jira_projects", [])
        if projects and key.partition("-")[0] not in projects:
            raise DataError("this story is outside the configured Jira projects")
    elif not any(repo["github"].casefold() == key.partition("#")[0].casefold() for repo in profile["app_repos"]):
        raise DataError("this issue is outside the configured app repositories")
    return key


def inspect(profile: dict[str, Any], key: str, data: object) -> str:
    key = scoped_key(profile, key)
    tracker = profile["tracker"]
    item = require_object(data, "story evidence")
    require_exact_fields(item, required=frozenset({"key", "links"}),
                         optional=frozenset({"repos", "platforms", "components", "labels"}), label="story evidence")
    if not isinstance(item["key"], str) or item["key"].casefold() != key.casefold():
        raise DataError("the evidence is for a different story")
    lines = [f"Readiness of {key} (advisory)"]
    lines.extend(_relationships(key, tracker["kind"], item["links"]))
    lines.extend(_repositories(key, profile["app_repos"], dict(item)))
    return "\n".join(lines)
