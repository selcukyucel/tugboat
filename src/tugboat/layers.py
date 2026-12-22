"""Read configuration sources offline. This module never fetches, merges or installs."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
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
    require_object,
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


@dataclass(frozen=True)
class Layer:
    role: Role
    id: str
    version: str
    items: tuple[Item, ...]
    address: TeamRepoAddress | None = None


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
                          Category.DEFAULT, handoffs=tuple(contract["handoffs"]), contract_digest=contract["sha256"]))
    for name in workflows.PROCEDURES:
        items.append(Item(name, "workflow", "all", f"workflows.py#PROCEDURES.{name}",
                          version, Category.MANDATORY))
    root = promptcontracts.ROOT
    for path in sorted(root.glob("starter/policies/*/*.md")):
        rule = formats.validate_rule(*team_repo.read_markdown(path))
        items.append(Item(rule["id"], "rule", rule["scope"], path.relative_to(root).as_posix(),
                          version, Category.DEFAULT, status=rule["status"]))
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


def _content(root: Path, version: str, data: Mapping, *, legacy: int = 0) -> tuple[Item, ...]:
    categories = dict(require_object(data.get("categories", {}), "categories"))
    items = {}
    if _present(root) and not root.is_dir():
        raise DataError(f"{root}: expected a directory")
    for kind, path in _files(root, legacy):
        if not _present(path) or not path.is_file():
            raise DataError(f"{path}: missing regular file")
        source = path.relative_to(root).as_posix()
        scope = "all"
        status = None
        references = ()
        try:
            fields, body = team_repo.read_markdown(path)
            if kind == "rule":
                rule = formats.validate_rule(fields, body, contract=legacy or 2)
                name, scope = rule["id"], rule["scope"]
                status = rule["status"]
            elif kind == "knowledge":
                scope = formats.validate_note(fields, body)["repo"]
                name = source.removeprefix("knowledge/").removesuffix(".md")
            elif kind == "decision":
                decision = formats.validate_decision(fields, body)
                name, scope = decision["id"], decision["repo"] or "all"
            elif kind == "agent":
                agent = formats.validate_agent(fields, body)
                name = agent["name"]
                references = tuple(agent["rules"])
                if name != path.stem:
                    raise DataError("agent name must match file name")
            else:
                name = formats.validate_skill_header(fields)["name"]
                if name != path.parent.name:
                    raise DataError("skill name must match directory")
                references = _skill_rules(fields, body)
            if references:
                scope = next(iter(formats.platforms_of_rules(list(references))), "all")
            key = f"{kind}:{name}"
            if key in items:
                raise DataError(f"duplicate {key}, also in {items[key].source}")
            default = Category.DEFAULT if kind in {"skill", "agent"} else Category.ADDITIVE
            category = Category(require_choice(categories.pop(key, default), key, frozenset(Category)))
            requires_adopted = kind == "skill" and "contract_version" in fields
            item_version = fields["contract_version"] if requires_adopted else version
            items[key] = Item(name, kind, scope, source, item_version, category, status=status,
                              rules=references, requires_adopted=requires_adopted)
        except DataError as error:
            raise DataError(f"{path}: {error}") from error
    if categories:
        raise DataError(f"{root}: unknown category targets: {', '.join(sorted(categories))}")
    return tuple(items.values())


def read_application(repo: Path) -> Application:
    folder = apprepo.local_folder(repo)
    if not _present(folder) or not _present(repo / CONFIG):
        return Application(None, None, None)
    data = _document(repo / CONFIG, "tug.config/1", set(), {"organisation", "team", "project"})
    project = None
    if "project" in data:
        spec = require_object(data["project"], "project")
        require_exact_fields(spec, required=frozenset({"id", "version"}),
                             optional=frozenset({"commands", "categories"}), label="project")
        version = str(parse_version(spec["version"]))
        items = list(_content(repo / apprepo.PROJECT, version, spec))
        commands = require_object(spec.get("commands", {}), "commands")
        require_exact_fields(commands, required=frozenset(), optional=frozenset(checksprofile.STEPS), label="commands")
        for step, value in sorted(commands.items()):
            command = checksprofile.validate_command(value, step)
            if command is None:
                raise DataError(f"omit an unused command: {step}")
            items.append(Item(step, "command", "project", CONFIG, version, Category.DEFAULT, tuple(command)))
        project = Layer(Role.PROJECT, validate_slug(spec["id"], "project id"), version, tuple(items))
    return Application(_reference(data, "organisation"), _reference(data, "team"), project)


def _shared(root: Path, address: TeamRepoAddress, role: Role) -> tuple[Layer, TeamRepoAddress | None]:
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
        items = _content(root, marker["schema"], {}, legacy=contract)
        return Layer(role, _identity(address), marker["schema"], items, address), None
    data = _document(path, "tug.layer/1", {"id", "role", "version"},
                     {"categories", "organisation"} if role == Role.TEAM else {"categories"})
    if data["role"] != role:
        raise DataError(f"{path}: expected role {role}")
    name = validate_slug(data["id"], "layer id")
    version = str(parse_version(data["version"]))
    return Layer(role, name, version, _content(root, version, data), address), _reference(data, "organisation")


def inventory(repo: Path, checkout: Callable[[TeamRepoAddress], Path] | None = None) -> tuple[Layer, ...]:
    """The caller supplies local trees by Git address. Never infer a source from a cache."""
    app = read_application(repo)
    organisation = app.organisation
    roots = {repo.resolve()}

    def load(address: TeamRepoAddress, role: Role) -> tuple[Layer, TeamRepoAddress | None]:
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

    team = None
    if app.team:
        team, parent = load(app.team, Role.TEAM)
        if parent and organisation and _identity(parent) != _identity(organisation):
            raise DataError(f"{app.team.url}: inconsistent organisation references")
        organisation = organisation or parent
        if organisation and _identity(organisation) == _identity(app.team):
            raise DataError(f"duplicate or cyclic Git identity: {app.team.url}")
    org = load(organisation, Role.ORGANISATION)[0] if organisation else None
    layers = tuple(layer for layer in (core(), org, team, app.project) if layer)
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
    if _present(apprepo.local_folder(repo)) and _present(repo / CONFIG):
        read_application(repo)
        raise DataError(f"{CONFIG}: layered configuration supports inspection only. Legacy installation stopped.")
