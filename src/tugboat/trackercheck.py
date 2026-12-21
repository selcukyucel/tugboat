"""Read-only field discovery and access diagnostics from agent-supplied metadata."""

from __future__ import annotations

import re
from typing import Any, NamedTuple

from tugboat import formats, records, stories
from tugboat.brief import one_line
from tugboat.errors import DataError
from tugboat.validate import (
    require_bool, require_choice, require_exact_fields, require_list, require_object, require_unique, validate_repo_ref,
)

_ROLES = {
    "Acceptance criteria": {"acceptance criteria", "acceptance criterion", "ac", "conditions of acceptance"},
    "Sprint": {"sprint", "iteration", "current sprint"},
    "Story points": {"story points", "story point estimate", "story point estimation", "points", "estimate"},
    "Priority": {"priority"},
    "Release": {"fix version", "fix versions", "fix version s", "milestone", "release"},
}
_STATUS = frozenset({"ok", "denied", "failed", "unknown"})


class Field(NamedTuple):
    name: str
    identifier: str
    schema: str

    @property
    def label(self) -> str:
        return one_line(f"{self.name} ({self.identifier})", 310)


def _scopes(profile: dict[str, Any], tracker: object) -> list[str]:
    if tracker != profile["tracker"]["kind"] or tracker not in stories.TRACKER_NAMES:
        raise DataError("the metadata must use the project's tracker")
    if tracker == "jira":
        return profile["tracker"].get("jira_projects", [])
    return [app["github"] for app in profile["app_repos"]]


def _scope(raw: object, tracker: str, expected: list[str]) -> str:
    name = formats.jira_project(raw) if tracker == "jira" else validate_repo_ref(raw, "issue repository")
    if (expected or tracker != "jira") and name.casefold() not in {s.casefold() for s in expected}:
        raise DataError("the project or repository is outside the configured tracker scope")
    return name


def _fields(raw: object) -> list[Field]:
    fields = []
    for entry in require_list(raw, "fields", maximum=3000):
        item = require_object(entry, "field")
        require_exact_fields(item, required=frozenset({"id", "name"}), optional=frozenset({"schema"}), label="field")
        identifier = records._line(item["id"], "field ID", 100)
        if not re.fullmatch(r"[A-Za-z0-9_.:-]+", identifier):
            raise DataError("invalid field ID")
        schema = records._line(item["schema"], "field schema", 200) if item.get("schema") is not None else ""
        fields.append(Field(records._line(item["name"], "field name", 200), identifier, schema))
    require_unique([field.identifier for field in fields], "field IDs")
    return fields


def _matches(field: Field, role: str) -> bool:
    name = re.sub(r"[\W_]+", " ", field.name.casefold()).strip()
    if role == "Sprint" and field.schema.casefold().split(":")[-1] in {"sprint", "gh-sprint", "iteration"}:
        return True
    if role == "Release" and field.identifier == "fixVersions":
        return True
    return name in _ROLES[role]


def _configured(source: dict[str, str] | None, fields: list[Field], complete: bool) -> tuple[bool, str]:
    if not source or source["kind"] != "field":
        return True, "No dedicated acceptance field configured."
    name = source["name"]
    specific = re.search(r"\s+\(([A-Za-z0-9_.:-]+)\)$", name)
    if specific:
        found = [f for f in fields if f.identifier == specific[1]]
    else:
        found = [f for f in fields if f.name.casefold() == name.casefold()]
    if len(found) == 1 and (specific or complete):
        return True, "Configured acceptance field found: " + found[0].label
    if len(found) > 1:
        return False, "Configured acceptance field is ambiguous. Confirm its ID with tug-criteria-source."
    if not complete:
        return False, "Configured acceptance field unverified. Read the complete field list."
    return False, "Configured acceptance field missing. Check its ID and field visibility."


def discover(profile: dict[str, Any], data: object) -> str:
    item = require_object(data, "field discovery")
    require_exact_fields(item, required=frozenset({"tracker", "scope", "complete", "fields"}), label="field discovery")
    expected = _scopes(profile, item["tracker"])
    scope = _scope(item["scope"], item["tracker"], expected)
    complete = require_bool(item["complete"], "complete")
    fields = _fields(item["fields"])
    lines = [f"Field suggestions for {scope}. No settings changed."]
    if not complete:
        lines.append("Partial field list. Other matches may exist.")
    for role in _ROLES:
        found = sorted(f.label for f in fields if _matches(f, role))
        if not found:
            lines.append(f"{role}: " + ("no recognised field" if complete else "unverified"))
        else:
            lines.append(f"{role}: " + ", ".join(found[:10]))
            if len(found) > 1:
                lines.append(f"Ambiguous: {len(found)} candidates. Confirm the field ID before use.")
    lines.append(_configured(profile["tracker"].get("criteria_source"), fields, complete)[1])
    return "\n".join(lines)


def diagnose(profile: dict[str, Any], data: object) -> tuple[bool, str]:
    item = require_object(data, "tracker diagnostics")
    require_exact_fields(item, required=frozenset({"tracker", "connection", "scopes"}), label="tracker diagnostics")
    tracker = item["tracker"]
    expected = _scopes(profile, tracker)
    lines = [f"{stories.TRACKER_NAMES[tracker]} read access"]
    problems = []

    def check(name: str, value: object, remedy: str) -> bool:
        status = require_choice(value, name, _STATUS)
        if status != "ok":
            problems.append(name)
        lines.append(f"{name}: {status}" + (f". {remedy}" if status != "ok" else ""))
        return status == "ok"

    connected = check("Connection", item["connection"], "Check the signed-in tracker account.")
    seen = set()
    for raw in require_list(item["scopes"], "scopes", maximum=300):
        entry = require_object(raw, "access check")
        require_exact_fields(entry, required=frozenset({"scope", "access", "search", "fields_access"}),
                             optional=frozenset({"fields", "complete"}), label="access check")
        scope = _scope(entry["scope"], tracker, expected)
        if scope.casefold() in seen:
            raise DataError("duplicate tracker scope")
        seen.add(scope.casefold())
        accessible = check(scope + " issue access", entry["access"], "Check project visibility and issue read permission.")
        searched = check(scope + " search", entry["search"], "Check the query and search permission.")
        visible = check(scope + " fields", entry["fields_access"], "Check field visibility and metadata access.")
        if not connected and (accessible or searched or visible):
            raise DataError("a successful tracker read requires a working connection")
        if not visible:
            if "fields" in entry or "complete" in entry:
                raise DataError("omit field metadata when field access is unverified")
            continue
        fields = _fields(entry.get("fields"))
        complete = require_bool(entry.get("complete"), "complete")
        if not complete:
            problems.append(scope)
            lines.append(f"{scope}: incomplete field metadata. Read the remaining pages.")
        optional = [role for role in ("Sprint", "Story points", "Priority", "Release")
                    if not any(_matches(field, role) for field in fields)]
        if optional:
            lines.append(f"{scope}: optional fields unrecognised: " + ", ".join(optional))
        ok, message = _configured(profile["tracker"].get("criteria_source"), fields, complete)
        lines.append(f"{scope}: {message}")
        if not ok:
            problems.append(scope)
    for scope in expected:
        if scope.casefold() not in seen:
            problems.append(scope)
            lines.append(f"{scope}: unverified. Check access, search and fields for this scope.")
    if not expected:
        lines.append("Coverage applies only to the supplied scopes.")
    if not seen:
        problems.append("coverage")
        lines.append("No scopes tested.")
    lines.append("Partial report. Some checks failed or remain unverified." if problems else "All supplied read checks passed.")
    return not problems, "\n".join(lines)


def criteria_candidates(data: object) -> dict:
    """Describe only the supplied plausible fields and sections. Never change the profile."""
    from tugboat import acceptance, jira

    item = require_object(data, "criteria sample")
    require_exact_fields(item, required=frozenset({"fields", "description", "complete"}), label="criteria sample")
    complete = require_bool(item["complete"], "complete")
    candidates = []

    def visible(value):
        if value is None or isinstance(value, str):
            return value
        return jira.document_text(require_object(value, "rich text"), source="task-list")

    def add(kind, name, value, identifier=None):
        lines = [] if value is None else [line for line in value.splitlines() if line.strip()]
        status = "unavailable" if value is None else "present" if lines else "empty"
        candidates.append({"kind": kind, "name": name, "id": identifier, "status": status,
                           "excerpt": [line[:200] for line in lines[:2]]})

    fields = [require_object(entry, "candidate field") for entry in require_list(item["fields"], "fields", maximum=300)]
    metadata = _fields([{k: v for k, v in entry.items() if k != "value"} for entry in fields])
    for field, entry in zip(metadata, fields):
        add("field", field.label, visible(entry.get("value")), field.identifier)

    body = visible(item["description"])
    if body is None:
        complete = False
    lines = (body or "").splitlines()
    headings = acceptance._titles(lines)
    start, name = 0, "body"
    for end, _, title in [*headings, (len(lines), None, "")]:
        block = lines[start:end]
        tasks = [line for line in block if acceptance._TASK.match(line)]
        if start and (not tasks or any(line.strip() and not acceptance._TASK.match(line) for line in block)):
            add("section", name, "\n".join(block))
        if tasks:
            add("task-list", name, "\n".join(tasks))
        start, name = end + 1, title

    if len(candidates) > 1:
        state = "ambiguous"
    elif not complete or any(c["status"] == "unavailable" for c in candidates):
        state = "unavailable"
    elif not candidates or candidates[0]["status"] == "empty":
        state = "missing"
    else:
        state = "single"
    return {"state": state, "complete": complete, "candidates": candidates}
