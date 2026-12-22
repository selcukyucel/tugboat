"""The file formats of a team repo.

One function per kind of file. Each takes parsed data, returns the checked
form, and raises DataError with a message that names the field.

JSON files carry a "schema" field such as "tug.profile/1". The number rises
only when an older tool could misread the file.

The team repo contract has two versions, named by `tugboat.json`. This tool
reads both. Version 2 lets another tool, Piper, share the team repo: it adds
the platform `general` and its rules, the surface `codex`, and the tracker
`none`, and gives the profile a minimum version for each tool. Each JSON file
says its own version, and a version 1 file never holds a value that only
version 2 has. See docs/team-repo-contract.md and its version 2 design.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from tugboat import secretscan
from tugboat.errors import DataError
from tugboat.strict_json import parse_json
from tugboat.validate import (
    require_choice,
    require_exact_fields,
    require_list,
    require_object,
    require_text,
    require_unique,
    validate_date,
    validate_glob,
    validate_repo_ref,
    validate_slug,
)
from tugboat.version import parse_version

# The team repo contract versions this tool reads.
CONTRACTS = (1, 2)
MARKER_SCHEMA = "tug.team-repo/1"  # what a new team repo starts with
PROFILE_SCHEMA = "tug.profile/1"
PROTECTED_PATHS_SCHEMA = "tug.protected-paths/1"
AI_TOOLS_SCHEMA = "tug.ai-tools/1"
ESTATE_SCHEMA = "tug.estate/1"

# Platforms of the app repos that Tugboat serves. Version 1 knows only these.
APP_PLATFORMS = frozenset({"ios", "android"})
# Every platform a version 2 file may name. `general` is a repo that is not a mobile app.
PLATFORMS = APP_PLATFORMS | {"general"}
TRACKERS_V1 = frozenset({"jira", "github-projects"})
TRACKERS = TRACKERS_V1 | {"none"}
CRITERIA_KINDS = frozenset({"field", "section", "task-list"})
CI_FEATURES = frozenset({"secret-scan", "guardrail-pack", "dependency-verification"})
# The agent tools Tugboat supports. Version 1 knows only these.
TUGBOAT_SURFACES = frozenset({"claude-code", "copilot-cli", "copilot-vscode"})
SURFACES = TUGBOAT_SURFACES | {"codex"}
APPROVAL_MODES = frozenset({"teammate", "owner"})
FRAMEWORKS = frozenset({"nist-ai-rmf"})
# The tools that may share a team repo from version 2 on.
TOOLS = frozenset({"tugboat", "piper"})

# Rule scope -> the prefix of its rule IDs. The scope is also the folder name.
RULE_SCOPES = {"company": "COM", "ios": "IOS", "android": "AND", "general": "GEN"}
RULE_SCOPES_V1 = {scope: prefix for scope, prefix in RULE_SCOPES.items() if scope != "general"}
RULE_MODES = frozenset({"advisory", "required"})
RULE_STATUSES = frozenset({"example", "adopted"})
DECISION_STATUSES = frozenset({"proposed", "accepted", "superseded"})
DECISION_HEADINGS = ("Context", "Options", "Choice", "Reason")
# What the AI use policy must say something about. One heading for each.
AI_USE_HEADINGS = ("Data that must never enter a prompt", "Accounts", "Accountability")
AI_USE_MAX = 8000  # one page

_RULE_ID = re.compile(r"^(COM|IOS|AND|GEN)-[0-9]{3}$")
_RULE_ID_IN_TEXT = re.compile(r"(?<![A-Za-z0-9-])(?:COM|IOS|AND|GEN)-[0-9]{3}(?![A-Za-z0-9])")
_SCOPE_OF_PREFIX = {prefix: scope for scope, prefix in RULE_SCOPES.items()}
_DECISION_ID = re.compile(r"^DEC-[0-9]{4}$")
_TOOL_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_.:*()-]{0,99}$")
_BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}$")
_HOST = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")
_COMMAND_WORD = re.compile(r"^[@A-Za-z0-9][A-Za-z0-9@/._+-]{0,99}$")
_SECRET_ADVICE = "Take it out. If it is a real secret, replace it where it is used too, because Git keeps what was pushed."


def _schema(data: Mapping[str, Any], expected: str, label: str) -> None:
    found = data.get("schema")
    if found != expected:
        raise DataError(f'{label} must have "schema": "{expected}" (found {found!r})')


def _version(data: Mapping[str, Any], name: str, versions: tuple[int, ...], label: str) -> int:
    """The version of a file that says `"schema": "tug.<name>/<n>"`, when this tool reads that version."""
    found = data.get("schema")
    for version in versions:
        if found == f"tug.{name}/{version}":
            return version
    known = " or ".join(f'"tug.{name}/{version}"' for version in versions)
    newer = isinstance(found, str) and found.startswith(f"tug.{name}/")
    hint = " A newer tug wrote it: update `tug` to read it." if newer else ""
    raise DataError(f'{label} must have "schema": {known} (found {found!r}).{hint}')


def contract_platforms(contract: int) -> frozenset[str]:
    return PLATFORMS if contract >= 2 else APP_PLATFORMS


def contract_scopes(contract: int) -> dict[str, str]:
    return RULE_SCOPES if contract >= 2 else RULE_SCOPES_V1


def _choices(value: object, label: str, allowed: frozenset[str], *, minimum: int = 0) -> list[str]:
    items = require_list(value, label, maximum=len(allowed), minimum=minimum)
    return require_unique([require_choice(item, f"{label} item", allowed) for item in items], label)


def _body(body: str, label: str, maximum: int = 20_000) -> str:
    text = body.strip()
    if not text:
        raise DataError(f"{label} has no text under its header")
    if len(text) > maximum:
        raise DataError(f"{label} text cannot exceed {maximum} characters")
    return text


def rule_ids_named(text: str) -> list[str]:
    """Every rule ID a text names, such as IOS-005, each once, in the order they appear."""
    return list(dict.fromkeys(match.group(0) for match in _RULE_ID_IN_TEXT.finditer(text)))


def rule_scope(rule_id: str) -> str:
    """The scope a rule ID belongs to: IOS-005 is an ios rule."""
    return _SCOPE_OF_PREFIX[rule_id[:3]]


def skill_platforms(text: str) -> frozenset[str]:
    """The platforms a skill is for, read from the rules it names.

    A skill that names iOS rules and no Android rule is an iOS skill, and
    the other way round. A skill that names rules of both platforms, only
    company rules, or no rule is for every app repo: the empty set.
    """
    return platforms_of_rules(rule_ids_named(text))


def platforms_of_rules(rule_ids: list[str]) -> frozenset[str]:
    """The one platform a list of rule IDs is for, or the empty set when it is not one platform only."""
    scopes = {rule_scope(rule_id) for rule_id in rule_ids} & PLATFORMS
    return frozenset(scopes) if len(scopes) == 1 else frozenset()


def validate_rule_id(value: object, label: str) -> str:
    text = require_text(value, label, 20)
    if not _RULE_ID.fullmatch(text):
        raise DataError(f"{label} must look like COM-001, IOS-001, AND-001, or GEN-001")
    return text


# ---------------------------------------------------------------- JSON files


def validate_marker(data: object) -> dict[str, Any]:
    """tugboat.json: says that this folder is a Tugboat team repo, and which version of the contract it follows."""
    marker = require_object(data, "tugboat.json")
    require_exact_fields(marker, required=frozenset({"schema"}), label="tugboat.json")
    _version(marker, "team-repo", CONTRACTS, "tugboat.json")
    return dict(marker)


def contract_of(marker: Mapping[str, Any]) -> int:
    """The contract version of a checked marker."""
    return int(str(marker["schema"]).rpartition("/")[2])


def _minimum_versions(value: object, label: str) -> dict[str, str]:
    versions = require_object(value, label)
    require_exact_fields(versions, required=frozenset(), optional=TOOLS, label=label)
    return {tool: str(parse_version(versions[tool], f"{label} {tool}")) for tool in sorted(versions)}


def jira_project(value: object) -> str:
    """The project part of a supported Jira issue key."""
    key = require_text(value, "Jira project key", 20)
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{1,19}", key):
        raise DataError("a Jira project key must look like SHOP or APP2")
    return key.upper()


def validate_profile(data: object) -> dict[str, Any]:
    """profile.json: the choices one project made at init."""
    label = "profile"
    profile = require_object(data, label)
    version = _version(profile, "profile", (1, 2), label)
    minimum = "minimum_tool_version" if version == 1 else "minimum_versions"
    require_exact_fields(
        profile,
        required=frozenset({"schema", "project", "app_repos", "tracker", "ci_features", "surfaces", "approval_mode", minimum, "frameworks"}),
        label=label,
    )
    platforms = contract_platforms(version)
    trackers = TRACKERS if version >= 2 else TRACKERS_V1
    surfaces = SURFACES if version >= 2 else TUGBOAT_SURFACES

    repos = []
    for index, raw in enumerate(require_list(profile["app_repos"], "profile app_repos", maximum=50)):
        item_label = f"profile app_repos[{index}]"
        repo = require_object(raw, item_label)
        require_exact_fields(repo, required=frozenset({"github", "default_branch", "platform"}), label=item_label)
        branch = require_text(repo["default_branch"], f"{item_label} default_branch", 100)
        if not _BRANCH.fullmatch(branch) or ".." in branch:
            raise DataError(f"{item_label} default_branch is not a valid branch name")
        repos.append(
            {
                "github": validate_repo_ref(repo["github"], f"{item_label} github"),
                "default_branch": branch,
                "platform": require_choice(repo["platform"], f"{item_label} platform", platforms),
            }
        )
    require_unique([repo["github"].lower() for repo in repos], "profile app_repos")

    tracker = require_object(profile["tracker"], "profile tracker")
    require_exact_fields(tracker, required=frozenset({"kind", "criteria_source"}), optional=frozenset({"jira_projects"}), label="profile tracker")
    source = tracker["criteria_source"]
    if source is not None:
        source = require_object(source, "profile tracker criteria_source")
        require_exact_fields(source, required=frozenset({"kind", "name"}), label="profile tracker criteria_source")
        source = {
            "kind": require_choice(source["kind"], "profile tracker criteria_source kind", CRITERIA_KINDS),
            "name": require_text(source["name"], "profile tracker criteria_source name", 200),
        }

    kind = require_choice(tracker["kind"], "profile tracker kind", trackers)
    if kind == "none" and source is not None:
        raise DataError("profile tracker criteria_source must be null when the tracker is none")
    checked = {
        "schema": f"tug.profile/{version}",
        "project": validate_slug(profile["project"], "profile project", 60),
        "app_repos": repos,
        "tracker": {"kind": kind, "criteria_source": source},
        "ci_features": _choices(profile["ci_features"], "profile ci_features", CI_FEATURES),
        "surfaces": _choices(profile["surfaces"], "profile surfaces", surfaces, minimum=1),
        "approval_mode": require_choice(profile["approval_mode"], "profile approval_mode", APPROVAL_MODES),
    }
    if "jira_projects" in tracker:
        if kind != "jira":
            raise DataError("jira_projects requires the Jira tracker")
        keys = require_list(tracker["jira_projects"], "jira_projects", minimum=1, maximum=100)
        checked["tracker"]["jira_projects"] = sorted(require_unique([jira_project(key) for key in keys], "jira_projects"))
    if version == 1:
        checked["minimum_tool_version"] = str(parse_version(profile["minimum_tool_version"], "profile minimum_tool_version"))
    else:
        checked["minimum_versions"] = _minimum_versions(profile["minimum_versions"], "profile minimum_versions")
    checked["frameworks"] = _choices(profile["frameworks"], "profile frameworks", FRAMEWORKS)
    return checked


def minimum_tugboat(profile: Mapping[str, Any]) -> str | None:
    """The oldest Tugboat a checked profile accepts. None when it names no minimum for Tugboat."""
    if "minimum_tool_version" in profile:
        return str(profile["minimum_tool_version"])
    return profile["minimum_versions"].get("tugboat")


def validate_protected_paths(data: object) -> dict[str, Any]:
    """permissions/protected-paths.json: files the agent must not edit unasked."""
    label = "protected paths"
    document = require_object(data, label)
    require_exact_fields(document, required=frozenset({"schema", "paths"}), label=label)
    version = _version(document, "protected-paths", (1, 2), label)
    paths = []
    for index, raw in enumerate(require_list(document["paths"], f"{label} paths", maximum=500)):
        item_label = f"{label} paths[{index}]"
        entry = require_object(raw, item_label)
        require_exact_fields(entry, required=frozenset({"pattern", "platform", "reason"}), label=item_label)
        paths.append(
            {
                "pattern": validate_glob(entry["pattern"], f"{item_label} pattern"),
                "platform": require_choice(entry["platform"], f"{item_label} platform", contract_platforms(version) | {"any"}),
                "reason": require_text(entry["reason"], f"{item_label} reason", 300),
            }
        )
    require_unique([f"{path['platform']} {path['pattern']}" for path in paths], f"{label} paths")
    return {"schema": f"tug.protected-paths/{version}", "paths": paths}


def validate_ai_tools(data: object) -> dict[str, Any]:
    """permissions/ai-tools.json: the approved AI tools, models, and MCP servers."""
    label = "AI tool register"
    groups = ("agent_tools", "models", "mcp_servers")
    document = require_object(data, label)
    require_exact_fields(document, required=frozenset({"schema", *groups}), label=label)
    _schema(document, AI_TOOLS_SCHEMA, label)
    result: dict[str, Any] = {"schema": AI_TOOLS_SCHEMA}
    for group in groups:
        entries = []
        for index, raw in enumerate(require_list(document[group], f"{label} {group}", maximum=100)):
            item_label = f"{label} {group}[{index}]"
            entry = require_object(raw, item_label)
            # Only an MCP server needs a way to be recognised on a machine.
            known_by = frozenset({"hosts", "commands"}) if group == "mcp_servers" else frozenset()
            require_exact_fields(entry, required=frozenset({"id", "name"}), optional=frozenset({"note"}) | known_by, label=item_label)
            checked = {
                "id": validate_slug(entry["id"], f"{item_label} id", 60),
                "name": require_text(entry["name"], f"{item_label} name", 100),
            }
            if "note" in entry:
                checked["note"] = require_text(entry["note"], f"{item_label} note", 300)
            for field, pattern, what in (("hosts", _HOST, "a host name in lowercase, such as mcp.example.com"), ("commands", _COMMAND_WORD, "a program or package name with no spaces")):
                if field not in entry:
                    continue
                words = [require_text(item, f"{item_label} {field} item", 100) for item in require_list(entry[field], f"{item_label} {field}", maximum=10, minimum=1)]
                for word in words:
                    if not pattern.fullmatch(word):
                        raise DataError(f"{item_label} {field} item '{word}' must be {what}")
                checked[field] = require_unique(words, f"{item_label} {field}")
            entries.append(checked)
        require_unique([entry["id"] for entry in entries], f"{label} {group}")
        if group == "mcp_servers":
            # One host or command cannot stand for two servers.
            require_unique([word for entry in entries for word in entry.get("hosts", [])], f"{label} {group} hosts")
            require_unique([word for entry in entries for word in entry.get("commands", [])], f"{label} {group} commands")
        result[group] = entries
    return result


def validate_estate(data: object) -> dict[str, Any]:
    """estate/estate.json: apps, modules, repos, owners, and environments."""
    label = "estate map"
    document = require_object(data, label)
    require_exact_fields(document, required=frozenset({"schema", "apps"}), label=label)
    version = _version(document, "estate", (1, 2), label)
    apps = []
    for index, raw in enumerate(require_list(document["apps"], f"{label} apps", maximum=50)):
        app_label = f"{label} apps[{index}]"
        app = require_object(raw, app_label)
        require_exact_fields(
            app, required=frozenset({"id", "name", "platform", "repo", "owner", "environments", "modules"}), label=app_label
        )
        environments = [
            validate_slug(item, f"{app_label} environments item", 40)
            for item in require_list(app["environments"], f"{app_label} environments", maximum=20)
        ]
        modules = []
        for position, raw_module in enumerate(require_list(app["modules"], f"{app_label} modules", maximum=500)):
            module_label = f"{app_label} modules[{position}]"
            module = require_object(raw_module, module_label)
            require_exact_fields(module, required=frozenset({"id", "paths", "owner"}), label=module_label)
            paths = [
                validate_glob(item, f"{module_label} paths item")
                for item in require_list(module["paths"], f"{module_label} paths", maximum=50, minimum=1)
            ]
            modules.append(
                {
                    "id": validate_slug(module["id"], f"{module_label} id", 60),
                    "paths": require_unique(paths, f"{module_label} paths"),
                    "owner": require_text(module["owner"], f"{module_label} owner", 100),
                }
            )
        require_unique([module["id"] for module in modules], f"{app_label} modules")
        apps.append(
            {
                "id": validate_slug(app["id"], f"{app_label} id", 60),
                "name": require_text(app["name"], f"{app_label} name", 100),
                "platform": require_choice(app["platform"], f"{app_label} platform", contract_platforms(version)),
                "repo": validate_repo_ref(app["repo"], f"{app_label} repo"),
                "owner": require_text(app["owner"], f"{app_label} owner", 100),
                "environments": require_unique(environments, f"{app_label} environments"),
                "modules": modules,
            }
        )
    require_unique([app["id"] for app in apps], f"{label} apps")
    return {"schema": f"tug.estate/{version}", "apps": apps}


# ------------------------------------------------------------ Markdown files


_FENCED_CODE = re.compile(
    r"^ {0,3}(?P<fence>(?P<mark>`|~)(?P=mark){2,})[^\n]*(?:\n|\Z)"
    r".*?(?:^ {0,3}(?P=fence)(?P=mark)*[ \t]*(?:\r?\n|\Z)|\Z)",
    re.M | re.S,
)
_CHANGE_SIZE_SECTION = re.compile(r"^## Change-size limit[ \t]*(?:\r?\n|\Z)(.*?)(?=^#{1,2}[ \t]|\Z)", re.M | re.S)
_FORBIDDEN_PATHS_SECTION = re.compile(r"^## Forbidden added paths[ \t]*(?:\r?\n|\Z)(.*?)(?=^#{1,2}[ \t]|\Z)", re.M | re.S)
_FEATURE_FLAG_PATHS_SECTION = re.compile(r"^## Feature flag paths[ \t]*(?:\r?\n|\Z)(.*?)(?=^#{1,2}[ \t]|\Z)", re.M | re.S)


def outside_code_fences(body: str) -> str:
    """Ignore examples inside Markdown code fences when reading directives."""
    return _FENCED_CODE.sub("\n", body)


def _change_size_limit(body: str, mode: str) -> int | None:
    sections = _CHANGE_SIZE_SECTION.findall(body)
    if not sections:
        return None
    limit = sections[0].strip()
    if len(sections) != 1 or not re.fullmatch(r"[1-9][0-9]{0,8}", limit):
        raise DataError("rule must have one 'Change-size limit' section with a whole number from 1 to 999999999")
    if mode != "advisory":
        raise DataError("a rule with a 'Change-size limit' section must be advisory")
    return int(limit)


def _rule_paths(sections: list[str], heading: str) -> list[str]:
    if not sections:
        return []
    label = f"rule '{heading}'"
    if len(sections) != 1:
        raise DataError(f"{label} may appear only once")
    try:
        raw = parse_json(sections[0])
    except DataError as error:
        raise DataError(f"{label} must contain a JSON array of path patterns: {error}") from error
    patterns = [validate_glob(item, label) for item in require_list(raw, label, minimum=1, maximum=50)]
    return require_unique(patterns, label)


def validate_rule(fields: Mapping[str, Any], body: str, *, contract: int = 2) -> dict[str, Any]:
    """policies/<scope>/<ID>.md: one engineering rule. The scope `general` needs contract version 2."""
    label = "rule"
    require_exact_fields(fields, required=frozenset({"id", "title", "scope", "mode", "status"}), label=label)
    rule_id = validate_rule_id(fields["id"], "rule id")
    scope = require_choice(fields["scope"], "rule scope", frozenset(contract_scopes(contract)))
    if not rule_id.startswith(RULE_SCOPES[scope] + "-"):
        raise DataError(f"rule id {rule_id} does not match scope '{scope}', whose IDs start with {RULE_SCOPES[scope]}-")
    mode = require_choice(fields["mode"], "rule mode", RULE_MODES)
    text = _body(body, label)
    sections = outside_code_fences(text)
    return {
        "id": rule_id,
        "title": require_text(fields["title"], "rule title", 150),
        "scope": scope,
        "mode": mode,
        "status": require_choice(fields["status"], "rule status", RULE_STATUSES),
        "text": text,
        "change_size_limit": _change_size_limit(sections, mode),
        "forbidden_added_paths": _rule_paths(_FORBIDDEN_PATHS_SECTION.findall(sections), "Forbidden added paths"),
        "feature_flag_paths": _rule_paths(_FEATURE_FLAG_PATHS_SECTION.findall(sections), "Feature flag paths"),
    }


def validate_ai_use(fields: Mapping[str, Any], body: str) -> dict[str, Any]:
    """policies/ai-use.md: the one page that says how the team uses AI tools."""
    label = "AI use policy"
    require_exact_fields(fields, required=frozenset({"title", "status"}), label=label)
    text = _body(body, label, AI_USE_MAX)
    headings = {line[3:].strip() for line in text.splitlines() if line.startswith("## ")}
    missing = [heading for heading in AI_USE_HEADINGS if heading not in headings]
    if missing:
        raise DataError(f"{label} is missing sections: {', '.join('## ' + heading for heading in missing)}")
    return {
        "title": require_text(fields["title"], f"{label} title", 150),
        "status": require_choice(fields["status"], f"{label} status", RULE_STATUSES),
        "text": text,
    }


def validate_note(fields: Mapping[str, Any], body: str) -> dict[str, Any]:
    """knowledge/**/*.md: one note about the code. No secret and no raw chat transcript."""
    label = "note"
    require_exact_fields(fields, required=frozenset({"title", "owner", "repo", "paths", "last_verified"}), label=label)
    paths = [
        validate_glob(item, "note paths item")
        for item in require_list(fields["paths"], "note paths", maximum=50, minimum=1)
    ]
    note = {
        "title": require_text(fields["title"], "note title", 150),
        "owner": require_text(fields["owner"], "note owner", 100),
        "repo": validate_repo_ref(fields["repo"], "note repo"),
        "paths": require_unique(paths, "note paths"),
        "last_verified": validate_date(fields["last_verified"], "note last_verified"),
        "text": _body(body, "note"),
    }
    in_header = secretscan.find(f"{note['title']}\n{note['owner']}")
    if in_header:
        raise DataError(f"note header holds what looks like a secret ({in_header[0].kind}). {_SECRET_ADVICE}")
    in_text = secretscan.find(note["text"])
    if in_text:
        raise DataError(f"note holds what looks like a secret: {secretscan.describe(in_text)} of its text. {_SECRET_ADVICE}")
    if secretscan.looks_like_transcript(note["text"]):
        raise DataError("note looks like a raw chat transcript: it has lines that open a turn, such as 'User:'. Write what was learned, in plain sentences.")
    return note


def validate_decision(fields: Mapping[str, Any], body: str) -> dict[str, Any]:
    """decisions/DEC-NNNN-*.md: one technology or architecture choice.

    `repo` is optional. With it, the record and its paths are about one app
    repo. Without it, the record holds for the whole project.
    """
    label = "decision record"
    require_exact_fields(fields, required=frozenset({"id", "title", "date", "status", "paths"}), optional=frozenset({"repo"}), label=label)
    decision_id = require_text(fields["id"], "decision record id", 20)
    if not _DECISION_ID.fullmatch(decision_id):
        raise DataError("decision record id must look like DEC-0001")
    text = _body(body, "decision record")
    headings = {line[3:].strip() for line in text.splitlines() if line.startswith("## ")}
    missing = [heading for heading in DECISION_HEADINGS if heading not in headings]
    if missing:
        raise DataError(f"decision record is missing sections: {', '.join('## ' + heading for heading in missing)}")
    paths = [
        validate_glob(item, "decision record paths item")
        for item in require_list(fields["paths"], "decision record paths", maximum=50)
    ]
    title = require_text(fields["title"], "decision record title", 150)
    found = secretscan.find(f"{title}\n{text}")
    if found:
        raise DataError(f"decision record holds what looks like a secret ({found[0].kind}). {_SECRET_ADVICE}")
    return {
        "id": decision_id,
        "title": title,
        "date": validate_date(fields["date"], "decision record date"),
        "status": require_choice(fields["status"], "decision record status", DECISION_STATUSES),
        "paths": require_unique(paths, "decision record paths"),
        "repo": validate_repo_ref(fields["repo"], "decision record repo") if "repo" in fields else None,
        "text": text,
    }


REVIEW_ROLES = ("reviewer", "acceptance-verifier", "security-reviewer")


def agent_rule_ids(value: object) -> list[str]:
    rules = [
        validate_rule_id(item, "agent definition rules item")
        for item in require_list(value, "agent definition rules", maximum=200)
    ]
    return require_unique(rules, "agent definition rules")


def validate_agent(fields: Mapping[str, Any], body: str) -> dict[str, Any]:
    """agents/<name>.md: one approved agent definition."""
    label = "agent definition"
    require_exact_fields(fields, required=frozenset({"name", "description", "tools", "rules"}), label=label)
    tools = []
    for item in require_list(fields["tools"], "agent definition tools", maximum=50, minimum=1):
        tool = require_text(item, "agent definition tools item", 100)
        if not _TOOL_NAME.fullmatch(tool):
            raise DataError(f"agent definition tools item '{tool}' is not a valid tool name")
        tools.append(tool)
    if fields["name"] in REVIEW_ROLES and set(tools) - {"Read", "Grep", "Glob"}:
        raise DataError("review agents can only use Read, Grep and Glob")
    return {
        "name": validate_slug(fields["name"], "agent definition name", 60),
        "description": require_text(fields["description"], "agent definition description", 300),
        "tools": require_unique(tools, "agent definition tools"),
        "rules": agent_rule_ids(fields["rules"]),
        "text": _body(body, "agent definition"),
    }


def validate_skill_header(fields: Mapping[str, Any]) -> dict[str, Any]:
    """skills/<name>/SKILL.md: only the two fields every agent tool needs."""
    missing = sorted({"name", "description"} - set(fields))
    if missing:
        raise DataError(f"skill is missing fields: {', '.join(missing)}")
    return {
        "name": validate_slug(fields["name"], "skill name", 60),
        "description": require_text(fields["description"], "skill description", 1000),
    }
