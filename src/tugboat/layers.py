"""Read configuration sources offline. This module never fetches, merges or installs."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from tugboat import (
    apprepo,
    checksprofile,
    formats,
    frontmatter,
    promptcontracts,
    team_repo,
    workflows,
)
from tugboat.address import TeamRepoAddress, parse_team_repo_address
from tugboat.errors import DataError
from tugboat.strict_json import parse_json, read_json_file, read_text_file
from tugboat.validate import (
    require_choice,
    require_exact_fields,
    require_list,
    require_object,
    validate_glob,
    validate_slug,
)
from tugboat.version import installed_version, parse_version

CONFIG = apprepo.CONFIG
MANIFEST = "tugboat-layer.json"


class Role(StrEnum):
    CORE = "core"
    ORGANISATION = "organisation"
    TEAM = "team"
    PROJECT = "project"


class Category(StrEnum):
    MANDATORY = "mandatory"
    DEFAULT = "default"
    ADDITIVE = "additive"


@dataclass(frozen=True)
class Item:
    id: str
    kind: str
    scope: str
    source: str
    version: str
    category: Category
    command: tuple[str, ...] = ()
    status: str | None = None
    rules: tuple[str, ...] = ()
    requires_adopted: bool = False
    handoffs: tuple[str, ...] = ()
    contract_digest: str | None = None
    mode: str | None = None
    tools: tuple[str, ...] = ()
    content: str = field(default="", repr=False)
    enabled: bool | None = None
    requirements: tuple[tuple[str, bool], ...] = ()
    disabled: tuple[str, ...] = ()


@dataclass(frozen=True)
class Layer:
    role: Role
    id: str
    version: str
    items: tuple[Item, ...]
    address: TeamRepoAddress | None = None
    requires_organisation: bool = False


@dataclass(frozen=True)
class Application:
    organisation: TeamRepoAddress | None
    team: TeamRepoAddress | None
    project: Layer | None


def core() -> Layer:
    """Use the same validated sources and independent versions as prompt history."""
    version = str(installed_version())
    items = []
    for name, entry in promptcontracts.manifest()["prompts"].items():
        contract = entry["contract"]
        items.append(Item(name, entry["kind"], "all", entry["source"], str(contract["version"]),
                          Category.DEFAULT, tools=tuple(entry.get("tools", ())),
                          handoffs=tuple(contract["handoffs"]), contract_digest=contract["sha256"]))
    for name in workflows.PROCEDURES:
        items.append(Item(name, "workflow", "all", f"workflows.py#PROCEDURES.{name}",
                          version, Category.MANDATORY))
    root = promptcontracts.ROOT
    for path in sorted(root.glob("starter/policies/*/*.md")):
        rule = formats.validate_rule(*team_repo.read_markdown(path))
        items.append(Item(rule["id"], "rule", rule["scope"], path.relative_to(root).as_posix(),
                          version, Category.DEFAULT, status=rule["status"], mode=rule["mode"], content=rule["text"]))
    return Layer(Role.CORE, "core", version, tuple(items))


def _present(path: Path) -> bool:
    if path.is_symlink():
        raise DataError(f"{path}: symbolic links are not configuration sources")
    return path.exists()


def _document(path: Path, schema: str, required: set[str], optional: set[str]) -> Mapping:
    if not _present(path) or not path.is_file():
        raise DataError(f"{path}: missing configuration file")
    if path.suffix == ".yaml":
        text = read_text_file(path)
        try:
            if text.lstrip().startswith("{"):
                value = parse_json(text)
            else:
                # Reuse the existing restricted YAML grammar, without a Markdown body.
                if any(line == "---" for line in text.splitlines()):
                    raise DataError("unexpected document separator")
                value, _ = frontmatter.parse("---\n" + text.rstrip() + "\n---\n")
        except DataError as error:
            raise DataError(f"{path}: {error}") from error
    else:
        value = read_json_file(path)
    data = require_object(value, str(path))
    if data.get("schema") != schema:
        raise DataError(f"{path}: unsupported schema, expected {schema}")
    require_exact_fields(data, required=frozenset(required | {"schema"}),
                         optional=frozenset(optional), label=str(path))
    return data


def _reference(data: Mapping, key: str) -> TeamRepoAddress | None:
    return parse_team_repo_address(data[key]) if key in data else None


def _identity(address: TeamRepoAddress) -> str:
    return f"{address.host}/{address.slug}".lower()


def _files(root: Path, legacy: int, *, prompts_only: bool = False) -> Iterator[tuple[str, Path]]:
    folders = {"policies" if legacy else "rules": "rule", "knowledge": "knowledge",
               "decisions": "decision", "agents": "agent", "skills": "skill"}
    for folder, kind in folders.items():
        if prompts_only and kind not in {"agent", "skill"}:
            continue
        base = root / folder
        if not _present(base):
            continue
        if not base.is_dir():
            raise DataError(f"{base}: expected a directory")
        if kind == "skill":
            for child in sorted(base.iterdir()):
                if _present(child) and child.is_dir():
                    yield kind, child / "SKILL.md"
            continue
        if legacy and kind == "rule":
            # Team contracts reserve the top level for guidance and the AI use policy.
            for scope in formats.contract_scopes(legacy):
                scoped = base / scope
                if _present(scoped):
                    for path in sorted(scoped.glob("*.md")):
                        if path.name not in team_repo.SKIPPED_NAMES:
                            yield kind, path
            continue
        for path in sorted(base.rglob("*")):
            if not _present(path) or path.suffix != ".md" or path.name in team_repo.SKIPPED_NAMES:
                continue
            yield kind, path


def _skill_rules(fields: dict, body: str) -> tuple[str, ...]:
    if promptcontracts.override(fields, body) is not None:
        return tuple(promptcontracts.rule_ids(fields))
    return tuple(formats.rule_ids_named(frontmatter.render(fields, body)))


def _check_references(source: str, references: tuple[str, ...], available: set[str]) -> None:
    missing = set(references) - available
    if missing:
        raise DataError(f"{source}: unresolved rules: {', '.join(sorted(missing))}")


def check_team_references(root: Path) -> None:
    """Check staged and cached Team prompts before changing the copy or host files."""
    if not _present(root):
        return
    marker = root / team_repo.MARKER
    if not _present(marker) or not marker.is_file():
        raise DataError(f"{marker}: missing Team marker")
    contract = formats.contract_of(formats.validate_marker(read_json_file(marker)))
    available = set()
    adopted = set()
    for kind, path in _files(root, contract, prompts_only=True):
        if not _present(path) or not path.is_file():
            continue
        try:
            fields, body = team_repo.read_markdown(path)
            if kind == "skill":
                formats.validate_skill_header(fields)
        except DataError:
            # The legacy renderer reports malformed definitions and skips them individually.
            continue
        try:
            if kind == "agent":
                refs = tuple(formats.agent_rule_ids(fields.get("rules", [])))
            else:
                refs = _skill_rules(fields, body)
        except DataError as error:
            raise DataError(f"{path.relative_to(root)}: {error}") from error
        for name in refs:
            if name in available:
                continue
            scope = formats.rule_scope(name)
            folder = root / "policies" / scope
            rule_path = folder / f"{name}.md"
            if not (_present(root / "policies") and _present(folder) and _present(rule_path) and rule_path.is_file()):
                continue
            try:
                rule = formats.validate_rule(*team_repo.read_markdown(rule_path), contract=contract)
            except DataError as error:
                raise DataError(f"{path.relative_to(root)}: invalid rule {name}: {error}") from error
            if rule["id"] == name:
                available.add(name)
                if rule["status"] == "adopted":
                    adopted.add(name)
        requires_adopted = kind == "skill" and "contract_version" in fields
        _check_references(str(path.relative_to(root)), refs, adopted if requires_adopted else available)


def source_path(role: Role, layer_id: str, source: str) -> str:
    if role == Role.PROJECT and source != CONFIG:
        source = f"{apprepo.PROJECT}/{source}"
    return f"{layer_id}/{source}"


@dataclass(frozen=True)
class _Source:
    """Read manifests first so even malformed overrides can identify their parents."""

    root: Path
    role: Role
    id: str
    version: str
    data: Mapping
    address: TeamRepoAddress | None = None
    legacy: int = 0

    def read(self, parents: tuple[Layer, ...]) -> Layer:
        items = _content(self, parents)
        return Layer(self.role, self.id, self.version, items, self.address,
                     requires_organisation=self.role == Role.TEAM and "organisation" in self.data)


# Only explicit directives are machine-readable. Never derive a grant from prose.
_DISABLE = re.compile(
    r"^\s*(?:[-*+]\s+|\d+[.)]\s+)?(?:disable|skip|bypass|omit)\s+(?:the\s+)?"
    r"`?([a-z][a-z0-9._-]*(?:[ \t]+[a-z0-9._-]+)*)`?[.!]?\s*$",
    re.IGNORECASE,
)


def _requirement(name: str, enabled: object) -> tuple[str, bool]:
    validate_slug(name, "requirement id")
    if not isinstance(enabled, bool):
        raise DataError(f"requirement:{name} value must be a boolean")
    return name, enabled


def _disabled(body: str) -> tuple[str, ...]:
    names = set()
    for line in formats.outside_code_fences(body).splitlines():
        match = _DISABLE.fullmatch(line)
        if match:
            names.add("-".join(match[1].rstrip(".").lower().split()))
    return tuple(sorted(names))


class Conflict(DataError):
    """Keep source identities separate from validation messages that can contain private input."""

    def __init__(self, item: Item, inherited: str, rejected: str, reason: str, *, malformed=False):
        self.item, self.inherited, self.rejected = item, inherited, rejected
        self.reason = "invalid override" if malformed else reason
        action = "override" if malformed else "conflicting definition"
        super().__init__(f"{item.kind}:{item.id} ({item.category}) {inherited} and {rejected}: {reason}. "
                         f"Remove the {action} in {rejected} or restore the inherited value.")


def _content(layer: _Source, parents: tuple[Layer, ...]) -> tuple[Item, ...]:
    root, version, data, legacy = layer.root, layer.version, layer.data, layer.legacy

    def invalid(key: str, source: str, reason: str) -> DataError:
        path = source_path(layer.role, layer.id, source)
        for parent in reversed(parents):
            for item in parent.items:
                if f"{item.kind}:{item.id}" == key:
                    inherited = source_path(parent.role, parent.id, item.source)
                    return Conflict(item, inherited, path, reason, malformed=True)
        return DataError(f"{path}: {key}: {reason}. Correct or remove this definition.")

    categories = dict(require_object(data.get("categories", {}), "categories"))
    items = {}
    manifest = MANIFEST if "role" in data else CONFIG

    def category_for(key: str, default: Category) -> Category:
        try:
            return Category(require_choice(categories.pop(key, default), key, frozenset(Category)))
        except DataError as error:
            raise invalid(key, manifest, str(error)) from error

    commands = require_object(data.get("commands", {}), "commands")
    require_exact_fields(commands, required=frozenset(), optional=frozenset(checksprofile.STEPS), label="commands")
    for step, value in sorted(commands.items()):
        key = f"command:{step}"
        try:
            command = checksprofile.validate_command(value, step)
        except DataError as error:
            raise invalid(key, manifest, str(error)) from error
        if command is None:
            raise invalid(key, manifest, f"omit an unused command: {step}")
        items[key] = Item(step, "command", "project", manifest, version,
                          category_for(key, Category.DEFAULT), tuple(command))
    for name, enabled in sorted(require_object(data.get("requirements", {}), "requirements").items()):
        key = f"requirement:{name}"
        try:
            _, enabled = _requirement(name, enabled)
        except DataError as error:
            raise invalid(key, manifest, str(error)) from error
        category = category_for(key, Category.ADDITIVE)
        items[key] = Item(name, "requirement", "all", manifest, version, category, enabled=enabled)
    if _present(root) and not root.is_dir():
        raise DataError(f"{root}: expected a directory")
    for kind, path in _files(root, legacy):
        if not _present(path) or not path.is_file():
            raise DataError(f"{path}: missing regular file")
        source = path.relative_to(root).as_posix()
        key = f"{kind}:{path.parent.name if kind == 'skill' else path.stem}"
        scope = "all"
        status = mode = None
        tools = ()
        references = ()
        try:
            fields, body = team_repo.read_markdown(path)
            if kind in {"rule", "decision"} and isinstance(fields.get("id"), str):
                key = f"{kind}:{fields['id']}"
            if kind == "rule":
                rule = formats.validate_rule(fields, body, contract=legacy or 2)
                name, scope = rule["id"], rule["scope"]
                status, mode = rule["status"], rule["mode"]
            elif kind == "knowledge":
                scope = formats.validate_note(fields, body)["repo"]
                name = source.removeprefix("knowledge/").removesuffix(".md")
            elif kind == "decision":
                decision = formats.validate_decision(fields, body)
                name, scope = decision["id"], decision["repo"] or "all"
            elif kind == "agent":
                agent = formats.validate_agent(fields, body)
                name = agent["name"]
                tools = tuple(agent["tools"])
                references = tuple(agent["rules"])
                if name != path.stem:
                    raise DataError("agent name must match file name")
            else:
                name = formats.validate_skill_header(fields)["name"]
                if layer.role == Role.PROJECT and "project_paths" in fields:
                    for pattern in require_list(fields["project_paths"], "project_paths", minimum=1, maximum=50):
                        validate_glob(pattern, "Project skill path")
                if name != path.parent.name:
                    raise DataError("skill name must match directory")
                if {"tools", "permissions", "hooks"} & fields.keys():
                    raise DataError("unsupported permission or hook in layered skill")
                references = _skill_rules(fields, body)
            if references:
                scope = next(iter(formats.platforms_of_rules(list(references))), "all")
            key = f"{kind}:{name}"
            default = Category.DEFAULT if kind in {"skill", "agent"} else Category.ADDITIVE

            requires_adopted = kind == "skill" and "contract_version" in fields
            item_version = fields["contract_version"] if requires_adopted else version
            previous = items.get(key)
            category = previous.category if previous else category_for(key, default)
            # Keep opaque content separate from the one ordered rule field.
            metadata = dict(fields)
            if kind == "rule":
                del metadata["mode"]
            content = json.dumps([metadata, body], sort_keys=True)
            assertions = ()
            if kind == "skill" and not legacy:
                values = require_object(fields.get("requirements", {}), "skill requirements")
                assertions = tuple(_requirement(k, v) for k, v in sorted(values.items()))
            disabled = _disabled(body) if kind in {"skill", "agent", "rule"} else ()
            item = Item(name, kind, scope, source, item_version, category, status=status,
                        rules=references, requires_adopted=requires_adopted,
                        mode=mode, tools=tools, content=content, requirements=assertions, disabled=disabled)
            if previous:
                if category == Category.ADDITIVE and previous.content == content and previous.mode == mode:
                    continue
                raise DataError(f"duplicate {key} ({category}), also in {previous.source}. Keep one definition.")
            items[key] = item
        except DataError as error:
            raise invalid(key, source, str(error)) from error
    if categories:
        raise DataError(f"{root}: unknown category targets: {', '.join(sorted(categories))}")
    return tuple(items.values())


def _application(repo: Path) -> tuple[TeamRepoAddress | None, TeamRepoAddress | None, _Source | None]:
    folder = apprepo.local_folder(repo)
    if not _present(folder) or not _present(repo / CONFIG):
        return None, None, None
    data = _document(repo / CONFIG, "tug.config/1", set(), {"organisation", "team", "project"})
    project = None
    if "project" in data:
        spec = require_object(data["project"], "project")
        require_exact_fields(spec, required=frozenset({"id", "version"}),
                             optional=frozenset({"commands", "categories", "requirements"}), label="project")
        version = str(parse_version(spec["version"]))
        project = _Source(repo / apprepo.PROJECT, Role.PROJECT, validate_slug(spec["id"], "project id"), version, spec)
    return _reference(data, "organisation"), _reference(data, "team"), project


def read_application(repo: Path) -> Application:
    organisation, team, project = _application(repo)
    return Application(organisation, team, project.read(()) if project else None)


def _shared(root: Path, address: TeamRepoAddress, role: Role) -> tuple[_Source, TeamRepoAddress | None]:
    if not _present(root) or not root.is_dir():
        raise DataError(f"missing checkout for {address.url}")
    path = root / MANIFEST
    if role == Role.TEAM and not _present(path):
        _present(root / team_repo.MARKER)
        marker = formats.validate_marker(read_json_file(root / team_repo.MARKER))
        contract = formats.contract_of(marker)
        report = team_repo.check_team_repo(root)
        if report.errors:
            problem = report.errors[0]
            raise DataError(f"{root / problem.path}: {problem.message}")
        return _Source(root, role, _identity(address), marker["schema"], {}, address, contract), None
    data = _document(path, "tug.layer/1", {"id", "role", "version"},
                     {"categories", "commands", "requirements"} | ({"organisation"} if role == Role.TEAM else set()))
    if data["role"] != role:
        raise DataError(f"{path}: expected role {role}")
    name = validate_slug(data["id"], "layer id")
    version = str(parse_version(data["version"]))
    return _Source(root, role, name, version, data, address), _reference(data, "organisation")


def inventory(repo: Path, checkout: Callable[[TeamRepoAddress], Path] | None = None, *,
              include_project: bool = True) -> tuple[Layer, ...]:
    """Load supplied trees. Omit Project when checking independent shared restrictions."""
    organisation, team_address, project = _application(repo)
    roots = {repo.resolve()}

    def load(address: TeamRepoAddress, role: Role) -> tuple[_Source, TeamRepoAddress | None]:
        if checkout is None:
            raise DataError(f"missing checkout for {address.url}")
        try:
            root = checkout(address)
        except (KeyError, FileNotFoundError) as error:
            raise DataError(f"missing checkout for {address.url}") from error
        if root.resolve() in roots:
            raise DataError(f"duplicate or cyclic checkout: {address.url}")
        roots.add(root.resolve())
        return _shared(root, address, role)

    team = parent = None
    if team_address:
        team, parent = load(team_address, Role.TEAM)
        if parent and organisation and _identity(parent) != _identity(organisation):
            raise DataError(f"{team_address.url}: inconsistent organisation references. Use the Team parent {parent.url}.")
        organisation = organisation or parent
        if organisation and _identity(organisation) == _identity(team_address):
            raise DataError(f"duplicate or cyclic Git identity: {team_address.url}")
    try:
        org = load(organisation, Role.ORGANISATION)[0] if organisation else None
    except DataError as error:
        if parent:
            raise DataError(f"Team requires its parent Organisation {parent.url}. {error}") from error
        raise
    layers = (core(),)
    for source in (org, team, project if include_project else None):
        if source:
            layers += (source.read(layers),)
    if len({layer.id for layer in layers}) != len(layers):
        raise DataError("duplicate layer id")
    available = set()
    adopted = set()
    for layer in layers:
        # Core examples are templates. They cannot satisfy an external rule reference.
        if layer.role == Role.CORE:
            continue
        available.update(i.id for i in layer.items if i.kind == "rule")
        adopted.update(i.id for i in layer.items if i.kind == "rule" and i.status == "adopted")
        for item in layer.items:
            _check_references(f"{layer.id}/{item.source}", item.rules, adopted if item.requires_adopted else available)
    return layers


def check_legacy_install(repo: Path) -> None:
    """Never silently apply a single legacy Team to an opted-in application."""
    if apprepo.has_layered_config(repo):
        read_application(repo)
        raise DataError(f"{CONFIG}: layered configuration supports inspection only. Legacy installation stopped.")
