"""Resolve validated offline inventories. No result authorises execution."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Never

from tugboat import checksprofile, formats, layers
from tugboat.address import TeamRepoAddress
from tugboat.errors import DataError
from tugboat.layers import Category, Item, Layer, Role
from tugboat.validate import validate_repo_ref


@dataclass(frozen=True)
class Definition:
    role: Role
    layer: str
    item: Item

    @property
    def path(self) -> str:
        return layers.source_path(self.role, self.layer, self.item.source)


@dataclass(frozen=True)
class Snapshot:
    effective: tuple[Definition, ...]
    replacements: tuple[tuple[Definition, Definition], ...]
    contributions: tuple[Definition, ...] = ()
    roles: tuple[Role, ...] = ()


def _applies(item: Item, platform: str, repo: str | None) -> bool:
    if item.kind in {"knowledge", "decision"}:
        if item.scope == "all":
            return True
        if repo is None:
            raise DataError("Repository-specific content requires --repo OWNER/NAME.")
        return validate_repo_ref(item.scope, item.source).lower() == repo.lower()
    if item.kind == "command":
        if item.scope != "project" or item.id not in checksprofile.STEPS or not item.command:
            raise DataError(f"{item.source}: invalid command:{item.id}")
        checksprofile.validate_command(list(item.command), item.id)
        return True
    if item.kind == "requirement":
        if type(item.enabled) is not bool:
            raise DataError(f"{item.source}: invalid requirement:{item.id}")
    elif item.kind not in {"agent", "skill", "workflow", "rule"}:
        raise DataError(f"{item.source}: unknown type {item.kind}:{item.id}")
    if item.scope not in formats.PLATFORMS | {"company", "all"}:
        raise DataError(f"{item.source}: unknown scope {item.scope}")
    return item.scope in {"all", "company", platform}


def _conflict(old: Definition, new: Definition, reason: str) -> Never:
    raise layers.Conflict(old.item, old.path, new.path, reason)


def _replace(old: Definition, new: Definition) -> bool:
    """Return False for a redundant declaration. Raise before publishing any conflict."""
    a, b = old.item, new.item

    same = replace(b, source=a.source, version=a.version) == a
    if old.role == new.role:
        if same and a.category == Category.ADDITIVE:
            return False
        _conflict(old, new, "ambiguous same-layer definitions")
    # Starter rules are templates. A real rule establishes its own inheritance policy.
    if old.role == Role.CORE and a.category == Category.DEFAULT and a.kind == "rule" and a.status == "example":
        return True
    if a.category != b.category:
        _conflict(old, new, f"cannot change category to {b.category}")
    if a.category == Category.DEFAULT:
        if a.kind == "agent" and not set(b.tools) <= set(a.tools):
            _conflict(old, new, "agent override expands tool access")
        return True
    if same:
        return False
    if a.kind == "requirement" and a.enabled != b.enabled:
        _conflict(old, new, "contradictory requirements")
    if a.category == Category.ADDITIVE:
        _conflict(old, new, "incompatible additive duplicate")
    if (a.kind == "rule" and a.mode == "advisory" and b.mode == "required"
            and replace(b, mode=a.mode, version=a.version, source=a.source) == a):
        return True
    _conflict(old, new, "cannot prove mandatory constraint is preserved")


def resolve(inventory: Iterable[Layer], *, platform: str, repo: str | None) -> Snapshot:
    """Select one platform and GitHub repository before comparing stable IDs."""
    if platform not in formats.PLATFORMS:
        raise DataError(f"unknown platform: {platform}")
    if repo is not None:
        validate_repo_ref(repo, "repository")
    ranks = {role: index for index, role in enumerate(Role)}
    ordered = sorted(inventory, key=lambda layer: ranks[layer.role])
    if not ordered or ordered[0].role != Role.CORE:
        raise DataError("missing Core layer")
    if len({layer.role for layer in ordered}) != len(ordered):
        raise DataError("duplicate layer role")
    if len({layer.id for layer in ordered}) != len(ordered):
        raise DataError("duplicate layer id")
    effective = {}
    replacements = []
    contributions = []
    contracts = {item.id: item for item in ordered[0].items if item.kind == "skill"}
    for layer in ordered:
        for item in sorted(layer.items, key=lambda i: (i.kind, i.id, i.source)):
            if item.category not in tuple(Category):
                raise DataError(f"{item.source}: unknown category for {item.kind}:{item.id}")
            if not _applies(item, platform, repo):
                continue
            key = item.kind, item.id
            if item.kind == "skill" and item.requires_adopted:
                # A versioned extension supplies references only. Keep the Core contract.
                base = contracts.get(item.id)
                if not base or base.version != item.version:
                    raise DataError(f"{item.source}: missing matching Core contract for skill:{item.id}")
                item = replace(item, handoffs=base.handoffs, contract_digest=base.contract_digest)
            new = Definition(layer.role, layer.id, item)
            contributions.append(new)
            old = effective.get(key)
            if old:
                if not _replace(old, new):
                    continue
                replacements.append((old, new))
            effective[key] = new
    for definition in effective.values():
        for name, expected in definition.item.requirements:
            requirement = effective.get(("requirement", name))
            if not requirement:
                raise DataError(f"{definition.path}: unresolved requirement:{name}. Declare it in a manifest.")
            if requirement.item.enabled != expected:
                _conflict(requirement, definition, "instruction contradicts the configured requirement")
        for name in definition.item.disabled:
            requirement = effective.get(("requirement", name))
            if requirement and requirement.item.enabled:
                _conflict(requirement, definition, "instruction contradicts the configured requirement")
        for name in definition.item.rules:
            rule = effective.get(("rule", name))
            if (not rule or rule.role == Role.CORE
                    or definition.item.requires_adopted and rule.item.status != "adopted"):
                raise DataError(f"{definition.path}: unresolved rule:{name}. Restore an applicable rule.")
    return Snapshot(tuple(effective.values()), tuple(replacements), tuple(contributions),
                    tuple(layer.role for layer in ordered))


class Configuration:
    """Retain the last good result for inspection. Block use after any failed refresh."""

    def __init__(self) -> None:
        self.previous: Snapshot | None = None
        self._ready = False

    def refresh(self, app: Path, *, platform: str, repo: str,
                checkout: Callable[[TeamRepoAddress], Path] | None = None) -> Snapshot:
        self._ready = False
        candidate = resolve(layers.inventory(app, checkout), platform=platform, repo=repo)
        self.previous = candidate
        self._ready = True
        return candidate

    def for_action(self) -> Snapshot:
        if not self._ready or self.previous is None:
            raise DataError("configuration unavailable. Resolve configuration errors and refresh first.")
        return self.previous
