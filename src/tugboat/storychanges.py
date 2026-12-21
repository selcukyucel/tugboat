"""Compare fresh, partial tracker reads without saving descriptions or user identities."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from tugboat import jira, records, stories, storyreview
from tugboat.address import TeamRepoAddress
from tugboat.errors import DataError
from tugboat.strict_json import canonical_json, pretty_json, read_json_file
from tugboat.validate import canonical_timestamp, require_bool, require_choice, require_exact_fields, require_list, require_object, utc_now

FIELDS = ("description", "priority", "assignees", "links", "status")


def _digest(value: object) -> str:
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


LinkStates = dict[str, str | None]
Digests = dict[str, str | LinkStates]


def observation_file(address: TeamRepoAddress, tracker: str, key: str) -> Path:
    return stories.file(address).with_suffix(".observations") / (_digest([tracker, key.casefold()]) + ".json")


def _previous(target: Path, *, latest: bool = False) -> Digests:
    if not target.is_file():
        return {}
    saved = require_object(read_json_file(target), "story observation")
    previous = dict(require_object(saved.get("digests"), "story observation digests"))
    fresh = previous.pop("latest", {})
    if latest:
        previous = require_object(fresh, "latest story fields")
    require_exact_fields(previous, required=frozenset(), optional=frozenset(FIELDS), label="story observation")
    for field, value in previous.items():
        if field == "links" and isinstance(value, dict):
            values = [*value, *(state for state in value.values() if state is not None)]
        else:
            values = [value]
        if any(not isinstance(v, str) or not re.fullmatch("[0-9a-f]{64}", v) for v in values):
            raise DataError("invalid story observation digest")
    return dict(previous)


def _current(key: str, tracker: str, data: object, previous: Digests) -> tuple[Digests, bool]:
    item = require_object(data, "story changes")
    require_exact_fields(item, required=frozenset({"key"}), optional=frozenset(FIELDS), label="story changes")
    if not isinstance(item["key"], str) or item["key"].casefold() != key.casefold():
        raise DataError("the evidence is for a different story")
    current: Digests = {}
    unknown_states = False
    for field in FIELDS:
        value = item.get(field)
        if value is None:
            continue
        if field == "description":
            if tracker == "jira" and isinstance(value, dict):
                value = jira.document_text(value)
            if not isinstance(value, str) or len(value) > 200_000:
                raise DataError("supply the description as text up to 200,000 characters or a Jira document")
            value = value.replace("\r\n", "\n").strip()
        elif field == "assignees":
            names = records._lines(value, field, maximum=100, length=200)
            value = sorted(set(name.casefold() if tracker == "github-projects" else name for name in names))
        elif field == "links":
            groups = storyreview.relationships(key, tracker, value)
            links = [(kind, other.casefold(), state) for kind, pairs in groups.items() for other, state in pairs]
            unknown_states = any(state == "unknown" for _, _, state in links)
            prior = previous.get("links", {})
            if isinstance(prior, str):
                # An older baseline has one digest for all links. Upgrade on a complete read.
                if unknown_states:
                    continue
                if prior == _digest(sorted(links)):
                    previous["links"] = {_digest((kind, other)): _digest(state) for kind, other, state in links}
                prior = {}
            states: LinkStates = {}
            for kind, other, state in links:
                identity = _digest((kind, other))
                states[identity] = prior.get(identity) if state == "unknown" else _digest(state)
            current[field] = states
            continue
        elif field != "priority" or value != "":
            value = records._line(value, field, 200)
        current[field] = _digest(value)
    return current, unknown_states


def _changed(before: str | LinkStates, after: str | LinkStates) -> bool:
    if isinstance(before, dict) and isinstance(after, dict):
        # A first verified state is a baseline, not evidence of a transition.
        return before.keys() != after.keys() or any(
            state is not None and after[key] != state for key, state in before.items()
        )
    return before != after


def history(target: Path) -> list[tuple[str, list[str]]]:
    """Bounded local history. Keep field names and times, never tracker values."""
    path = target.with_suffix(".changes")
    if not path.is_file():
        return []
    changes = []
    for raw in require_list(read_json_file(path), "story changes", maximum=30):
        item = require_object(raw, "change")
        fields = [require_choice(field, "changed field", frozenset(FIELDS))
                  for field in require_list(item.get("fields"), "fields", minimum=1, maximum=len(FIELDS))]
        changes.append((canonical_timestamp(item.get("at"), "change time"), fields))
    return changes


def _remember(target: Path, at: str, fields: list[str]) -> None:
    try:
        previous = history(target)
    except DataError:
        previous = []
    rows = [{"at": stamp, "fields": names} for stamp, names in previous[-29:]]
    rows.append({"at": at, "fields": fields})
    with NamedTemporaryFile(mode="w", dir=target.parent, delete=False, encoding="utf-8") as tmp:
        tmp.write(pretty_json(rows))
    Path(tmp.name).replace(target.with_suffix(".changes"))


def compare(address: TeamRepoAddress, profile: dict[str, Any], key: str, data: object, *, changes: list[str] | None = None) -> str:
    key = storyreview.scoped_key(profile, key)
    tracker = profile["tracker"]["kind"]
    target = observation_file(address, tracker, key)
    previous = _previous(target)
    fields = dict(require_object(data, "story changes"))
    complete = require_bool(fields.pop("complete", True), "complete")
    current, unknown_states = _current(key, tracker, fields, previous)
    latest = {name: current[name] for name in ("description", "links") if name in current}
    if unknown_states:
        latest["links"] = _current(key, tracker, {"key": key, "links": fields["links"]}, {})[0]["links"]
    if not complete:
        latest = {}
        current = {}
    changed = [name for name in current if name in previous and _changed(previous[name], current[name])]
    added = [name for name in current if name not in previous]
    missing = [name for name in FIELDS if name not in current]
    lines = [f"Story changes for {key} since each field's last verified read"]
    if changed:
        if changes is not None:
            changes.extend(changed)
        lines.append("Changed: " + ", ".join(changed) + ". Review before continuing.")
    elif len(current) > len(added):
        lines.append("No changes in comparable fields.")
    if added:
        lines.append("Baseline saved: " + ", ".join(added) + ".")
    if unknown_states:
        missing.append("some linked issue states")
    if missing:
        lines.append("Unverified: " + ", ".join(missing) + ".")
    if current or previous:
        target.parent.mkdir(parents=True, exist_ok=True)
        at = utc_now()
        with NamedTemporaryFile(mode="w", dir=target.parent, delete=False, encoding="utf-8") as tmp:
            tmp.write(pretty_json({"at": at, "digests": {**previous, **current, "latest": latest}}))
        Path(tmp.name).replace(target)
        if changed:
            _remember(target, at, changed)
    return "\n".join(lines)


def discussion(address: TeamRepoAddress, profile: dict[str, Any], key: str, data: object, *, changes: list[str] | None = None) -> str:
    """Compare complete comment metadata. Never persist comment IDs, authors or text."""
    key = storyreview.scoped_key(profile, key)
    tracker = profile["tracker"]["kind"]
    item = require_object(data, "discussion")
    require_exact_fields(item, required=frozenset({"key", "complete", "comments"}), label="discussion")
    if not isinstance(item["key"], str) or item["key"].casefold() != key.casefold():
        raise DataError("the discussion is for a different story")
    complete = require_bool(item["complete"], "complete")
    target = stories.file(address).with_suffix(".discussions") / (_digest([tracker, key.casefold()]) + ".json")
    previous = None
    if target.is_file():
        saved = require_object(read_json_file(target), "discussion baseline")
        previous = require_object(saved.get("comments"), "comment hashes")
        if any(not re.fullmatch("[0-9a-f]{64}", name) or not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value)
               for name, value in previous.items()):
            raise DataError("invalid comment hashes")
    current, updates = {}, []
    for raw in require_list(item["comments"], "comments", maximum=3000):
        comment = require_object(raw, "comment")
        require_exact_fields(comment, required=frozenset({"id", "updated"}), optional=frozenset({"kind"}), label="comment")
        identifier = records._line(comment["id"], "comment ID", 150)
        if not re.fullmatch(r"[A-Za-z0-9_.:-]+", identifier):
            raise DataError("invalid comment ID")
        identity = _digest(identifier)
        if identity in current:
            raise DataError("duplicate comment ID")
        kind = require_choice(comment.get("kind", "comment"), "comment kind", frozenset({"comment", "decision", "clarification"}))
        when = canonical_timestamp(comment["updated"], "comment update time")
        current[identity] = _digest(when)
        if previous is not None and previous.get(identity) != current[identity]:
            action = "Edited" if identity in previous else "New"
            updates.append((when, f"{action} {kind} {identifier} ({when})"))
    if changes is not None and previous is not None and (updates or (complete and previous.keys() - current.keys())):
        changes.append("discussion")
    lines = [f"Discussion for {key} ({len(current)} visible comments)"]
    if previous is None:
        lines.append("First complete read establishes the baseline." if not complete else "Baseline saved. No earlier comparison.")
    elif updates:
        lines.extend(line for _, line in sorted(updates))
    elif complete:
        lines.append("No new or edited comments.")
    if not complete:
        lines.append("Partial discussion. The baseline did not change.")
    else:
        if previous is not None and (missing := previous.keys() - current.keys()):
            lines.append(f"{len(missing)} earlier comments are no longer visible. The reason is unknown.")
        target.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode="w", dir=target.parent, delete=False, encoding="utf-8") as tmp:
            tmp.write(pretty_json({"at": utc_now(), "comments": current}))
        Path(tmp.name).replace(target)
    return "\n".join(lines)
