"""Policy suggestions: a rule the work showed the team needs, proposed as a team repo pull request.

The agent writes a suggestion as a small JSON file into the app repo's
`.tugboat/capture/policies/`, the folder where it keeps drafts. A
suggestion keeps four things apart:

- the observed fact: what happened in this task;
- the evidence: where it can be seen, such as a file and a line, a
  failed check, or a finding;
- the proposed rule: what the team should do from now on;
- its scope: company, iOS, or Android, and whether it is advisory or
  required.

`tug policy propose NAME`, on the developer's request, turns it into a rule
file with the next free ID of its scope, and opens one pull request in the
team repo. Only a merged pull request changes a rule.

A suggestion cannot change the rules its own task is judged by. The rule
file names its task in an `## Origin` section: the task's results do not
go stale when the rule is merged, and the instruction file tells the agent
not to apply the rule to that task.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, NamedTuple

from tugboat import apprepo, formats, secretscan, teamcopy
from tugboat.errors import DataError, TugError
from tugboat.strict_json import read_json_file
from tugboat.validate import require_choice, require_exact_fields, require_object, require_text

FOLDER = "policies"
SUFFIX = ".json"
_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,60}$")
_ID_NUMBER = re.compile(r"^[A-Z]+-(\d{3,})\.md$")


IMPACT = {
    "conflicts": "Conflicts",
    "false_positives": "False positives",
    "cost": "Enforcement cost",
    "exemptions": "Exemptions",
    "compliant": "Compliant example",
    "noncompliant": "Noncompliant example",
    "rollback": "Rollback",
}


class Suggestion(NamedTuple):
    name: str  # the draft's file name without .json
    title: str
    rule: str
    fact: str
    evidence: str
    check: str | None
    scope: str
    mode: str
    task: str
    impact: dict[str, str]


class Draft(NamedTuple):
    name: str
    suggestion: Suggestion | None
    problem: str | None


def folder(repo: Path) -> Path:
    return apprepo.local_folder(repo) / "capture" / FOLDER


def _text(value: object, label: str, maximum: int) -> str:
    text = require_text(value, label, maximum)
    found = secretscan.find(text)
    if found:
        raise DataError(f"{label} holds what looks like a secret ({secretscan.describe(found)})")
    return text


def validate(data: object, name: str) -> Suggestion:
    item = require_object(data, "the suggestion")
    require_exact_fields(item, required=frozenset({"title", "rule", "fact", "evidence", "scope", "mode", "task", "impact"}), optional=frozenset({"check"}), label="the suggestion")
    check = item.get("check")
    task = _text(item["task"], "task", 200)
    if "\n" in task or "`" in task:
        raise DataError("task must be one line without backticks")
    details = require_object(item["impact"], "impact")
    require_exact_fields(details, required=frozenset(IMPACT), label="impact")
    impact = {key: _text(details[key], f"impact.{key}", 500) for key in IMPACT}
    return Suggestion(
        name=name,
        title=_text(item["title"], "title", 150).replace("\n", " "),
        rule=_text(item["rule"], "rule", 2000),
        fact=_text(item["fact"], "fact", 2000),
        evidence=_text(item["evidence"], "evidence", 2000),
        check=None if check is None else _text(check, "check", 2000),
        scope=require_choice(item["scope"], "scope", frozenset(formats.RULE_SCOPES_V1)),
        mode=require_choice(item["mode"], "mode", formats.RULE_MODES),
        task=task,
        impact=impact,
    )


def scan(repo: Path) -> list[Draft]:
    found = []
    place = folder(repo)
    for file in sorted(place.glob(f"*{SUFFIX}")) if place.is_dir() and not place.is_symlink() else ():
        name = file.name[: -len(SUFFIX)]
        if not _NAME.fullmatch(name) or file.is_symlink():
            found.append(Draft(name, None, "its name must be lower-case letters, digits, and dashes"))
            continue
        try:
            found.append(Draft(name, validate(read_json_file(file), name), None))
        except DataError as error:
            found.append(Draft(name, None, str(error)))
    return found


def next_id(repo: Path, scope: str) -> str:
    """The first free rule ID of a scope, after every rule in the repo's copy of the team repo."""
    prefix = formats.RULE_SCOPES_V1[scope]
    rules = teamcopy.copy_path(repo) / "policies" / scope
    used = [int(match.group(1)) for file in (rules.glob(f"{prefix}-*.md") if rules.is_dir() else ()) if (match := _ID_NUMBER.match(file.name))]
    return f"{prefix}-{max(used, default=0) + 1:03}"


def rule_file(suggestion: Suggestion, rule_id: str, task: str | None) -> str:
    from tugboat import frontmatter, rules

    header = {"id": rule_id, "title": suggestion.title, "scope": suggestion.scope, "mode": suggestion.mode, "status": "adopted"}
    body = [suggestion.rule.strip(), "", "## Why", "", suggestion.fact.strip(), "", "## How to check", "", (suggestion.check or "Not given yet.").strip()]
    if task:
        body += ["", "## Origin", "", f"Suggested in the task `{task}`. It is not applied to that task."]
    text = frontmatter.render(header, "\n".join(body) + "\n")
    formats.validate_rule(*frontmatter.parse(text))  # the team repo check reads it the same way
    if rules.origin_of(text) != task:
        raise DataError("the rule text conflicts with its originating task")
    return text


def _impact(repo: Path, item: Suggestion) -> list[str]:
    file = teamcopy.copy_path(repo) / "profile.json"
    affected = []
    if file.is_file() and not file.is_symlink():
        try:
            apps = formats.validate_profile(read_json_file(file))["app_repos"]
        except DataError:
            apps = []
        affected = [f"{app['github']} ({app['platform']})" for app in apps
                    if item.scope in ("company", app["platform"])]
    lines = ["Matching repos in the synced profile: " + (", ".join(affected) or "unknown. Check the team profile.")]
    lines.extend(f"{label}: {item.impact[key]}" for key, label in IMPACT.items())
    return lines


def pull_request_body(suggestion: Suggestion, rule_id: str, task: str | None, impact: list[str]) -> str:
    scope = {"company": "the whole company", "ios": "iOS app repos", "android": "Android app repos"}[suggestion.scope]
    lines = [
        "A rule suggested during a task, proposed by the developer. Merging this pull request adopts it.",
        "",
        "## Observed fact",
        "",
        suggestion.fact.strip(),
        "",
        "## Evidence",
        "",
        suggestion.evidence.strip(),
        "",
        "## Proposed rule",
        "",
        f"`{rule_id}`: {suggestion.title}",
        "",
        suggestion.rule.strip(),
        "",
        "## Scope",
        "",
        f"{scope}, mode `{suggestion.mode}`.",
        "",
        "## Impact",
        "",
        *(f"- {line}" for line in impact),
    ]
    if task:
        lines += ["", f"It was suggested in the task `{task}`, and it is not applied to that task: a suggestion cannot change the rules its own task is judged by."]
    return "\n".join(lines)


def selected(repo: Path, name: str) -> Draft:
    draft = next((item for item in scan(repo) if item.name == name.strip().removesuffix(SUFFIX)), None)
    if draft is None:
        raise TugError(f"there is no suggestion named {name} in {folder(repo).relative_to(repo).as_posix()}/. `tug policy status` lists them. Nothing was proposed.")
    if draft.suggestion is None:
        raise TugError(f"{name} is not valid, so it cannot be proposed: {draft.problem}. Nothing was proposed.")
    return draft


def propose(repo: Path, address, name: str, *, preview: str | None = None):  # noqa: ANN001, ANN201
    """Open one pull request in the team repo that adds the suggested rule. The draft is removed afterwards."""
    from tugboat import teampr

    draft = selected(repo, name)
    if preview is not None and preview != render_status(repo, [draft]):
        raise TugError("the suggestion or impact changed. Review the preview again. Nothing was proposed.")
    suggestion = draft.suggestion
    assert suggestion is not None
    task = suggestion.task
    rule_id = next_id(repo, suggestion.scope)
    text = rule_file(suggestion, rule_id, task)
    proposal = teampr.propose(
        address,
        title=f"Suggest rule {rule_id}: {suggestion.title}"[:150],
        body=pull_request_body(suggestion, rule_id, task, _impact(repo, suggestion)),
        changes={f"policies/{suggestion.scope}/{rule_id}.md": text.encode("utf-8")},
        name=f"rule-{rule_id.lower()}",
    )
    (folder(repo) / f"{draft.name}{SUFFIX}").unlink(missing_ok=True)
    return proposal, rule_id


def render_status(repo: Path, drafts: list[Draft]) -> str:
    if not drafts:
        return f"No rule suggestion waits in {folder(repo).relative_to(repo).as_posix()}/."
    lines = [f"Rule suggestions in {folder(repo).relative_to(repo).as_posix()}/:"]
    for draft in drafts:
        if draft.suggestion is None:
            lines.append(f"- {draft.name}: not valid: {draft.problem}")
            continue
        item = draft.suggestion
        lines += [
            f"- {draft.name}: {item.title} ({item.scope}, {item.mode}; it would be {next_id(repo, item.scope)})",
            f"    Observed fact: {item.fact}",
            f"    Evidence: {item.evidence}",
            f"    Proposed rule: {item.rule}",
        ]
        if item.check:
            lines.append(f"    Check: {item.check}")
        lines.extend(f"    {line}" for line in _impact(repo, item))
        if item.task:
            lines.append(f"    Source task: {item.task}")
    lines.append("`tug policy propose NAME` opens the pull request, after the developer says yes.")
    return "\n".join(lines)
