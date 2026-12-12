"""Rank tracker defects by explicit links, affected files, components and title terms."""

from __future__ import annotations

import re
from typing import Any, NamedTuple

from tugboat import records, stories, storyreview
from tugboat.errors import DataError
from tugboat.refinement import display, sensitive
from tugboat.validate import (
    require_bool, require_choice, require_exact_fields, require_list, require_object, require_unique,
    validate_relative_path, validate_repo_ref,
)

_STOP = frozenset("the and for with from when after before that this into does not should must are has was have will new add fix bug defect error issue android ios app show user screen update support".split())
_OPTIONAL = frozenset({"components", "files", "links"})


class Evidence(NamedTuple):
    key: str
    title: str
    components: set[str]
    files: set[tuple[str, str]]
    linked: set[str]
    terms: set[str]


def _evidence(profile: dict[str, Any], data: object, *, bug: bool) -> Evidence:
    item = require_object(data, "bug" if bug else "story")
    extra = {"state", "issue_type", "labels"} if bug else {"bugs", "complete"}
    require_exact_fields(item, required=frozenset({"key", "title"}), optional=_OPTIONAL | extra, label="bug" if bug else "story")
    key = storyreview.scoped_key(profile, item["key"])
    title = records._line(item["title"], "title", 500)
    terms = set()
    if not sensitive(title):
        terms = {t for t in re.findall(r"[^\W_]{3,}", title.casefold()) if t not in _STOP and not t.isdigit()}
    components = {c.casefold() for c in records._lines(item["components"] if item.get("components") is not None else [], "components", maximum=100, length=200)}
    repos = {r["github"].casefold() for r in profile["app_repos"]}
    files = set()
    for raw in require_list(item["files"] if item.get("files") is not None else [], "files", maximum=300):
        entry = require_object(raw, "affected file")
        require_exact_fields(entry, required=frozenset({"repo", "path"}), label="affected file")
        repo = validate_repo_ref(entry["repo"], "repository").casefold()
        if repo not in repos:
            raise DataError("the affected file is outside the project repositories")
        files.add((repo, validate_relative_path(entry["path"], "affected file")))
    groups = storyreview.relationships(key, profile["tracker"]["kind"], item.get("links"))
    linked = {other.casefold() for pairs in (groups or {}).values() for other, _ in pairs}
    return Evidence(key, title, components, files, linked, terms)


def _match(story: Evidence, bug: Evidence) -> tuple[tuple[int, ...], list[str]]:
    direct = bug.key.casefold() in story.linked or story.key.casefold() in bug.linked
    files = sorted(story.files & bug.files)
    components = sorted(story.components & bug.components)
    terms = sorted(story.terms & bug.terms)
    reasons = []
    if direct:
        reasons.append("direct issue link")
    if files:
        reasons.append("same file " + ", ".join(display(f"{repo}/{path}") for repo, path in files[:3]))
    if components:
        reasons.append("component " + ", ".join(display(name) for name in components[:3]))
    if len(terms) >= 2:
        reasons.append("title terms " + ", ".join(display(term) for term in terms[:5]))
    return (-int(direct), -len(files), -len(components), -len(terms)), reasons


def find(profile: dict[str, Any], key: str, data: object) -> str:
    key = storyreview.scoped_key(profile, key)
    item = require_object(data, "bug search")
    story = _evidence(profile, data, bug=False)
    if key.casefold() != story.key.casefold():
        raise DataError("the bug search is for a different story")
    complete = require_bool(item.get("complete"), "complete")
    keys, matches = [], []
    skipped = 0
    for raw in require_list(item.get("bugs"), "bugs", maximum=stories.MAX_STORIES):
        bug = _evidence(profile, raw, bug=True)
        keys.append(bug.key.casefold())
        labels = records._lines(raw["labels"] if raw.get("labels") is not None else [], "labels", maximum=100, length=200)
        names = {label.casefold() for label in labels}
        if raw.get("issue_type") is not None:
            names.add(records._line(raw["issue_type"], "issue type", 100).casefold())
        state = require_choice(raw.get("state", "unknown"), "bug state", frozenset({"open", "done", "unknown"}))
        if bug.key.casefold() == story.key.casefold():
            continue
        if not names.intersection({"bug", "defect", "regression", "type:bug", "type: bug"}):
            skipped += 1
            continue
        rank, reasons = _match(story, bug)
        if reasons:
            matches.append((rank, bug.key, f"{bug.key} ({state}) — {display(bug.title)}. Evidence: " + ", ".join(reasons)))
    require_unique(keys, "candidate keys")
    lines = [f"Related bugs for {key} (advisory)"]
    missing = [name for name in sorted(_OPTIONAL) if item.get(name) is None]
    if missing:
        lines.append("Story evidence unavailable: " + ", ".join(missing) + ".")
    if not complete:
        lines.append("Partial search. Some tracker results are unavailable.")
    if skipped:
        lines.append(f"Excluded {skipped} candidates without a recognised defect type or label.")
    if not matches:
        lines.append("No supported match in the supplied candidates.")
    else:
        lines.extend(line for _, _, line in sorted(matches)[:20])
        if len(matches) > 20:
            lines.append(f"Showing 20 of {len(matches)} matches.")
        lines.append("Check the original symptoms and regression tests before assuming a common cause.")
    return "\n".join(lines)
