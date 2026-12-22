"""Reproducible guidance and a separate, current enforcement check."""

from __future__ import annotations

import hashlib
import os
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Mapping

from tugboat import apprepo, layers, locksource, promptcontracts, resolution, workflows
from tugboat.errors import DataError, TugError
from tugboat.strict_json import MAX_BYTES, canonical_json, parse_json, pretty_json, read_text_file
from tugboat.validate import require_object
from tugboat.version import installed_version

SCHEMA = "tug.lock/1"
RESOLVER = "1.0.0"


def _digest(value: object) -> str:
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


def _inputs(repo: Path, inventory: tuple[layers.Layer, ...]) -> str:
    # Only declared inputs participate. Local state, generated files and the lock never do.
    files = {}
    manifest = repo / apprepo.CONFIG
    if manifest.exists():
        files[apprepo.CONFIG] = hashlib.sha256(manifest.read_bytes()).hexdigest()
    for layer in inventory:
        if layer.role == layers.Role.PROJECT:
            choices = repo / apprepo.PROJECT / "profile.json"
            if choices.is_symlink():
                raise DataError("The Project profile cannot be a symbolic link.")
            if choices.exists():
                from tugboat import formats
                raw = read_text_file(choices)
                formats.validate_profile(parse_json(raw))
                files["profile.json"] = hashlib.sha256(raw.encode()).hexdigest()
            for item in layer.items:
                if item.source != apprepo.CONFIG:
                    path = repo / apprepo.PROJECT / item.source
                    files[item.source] = hashlib.sha256(path.read_bytes()).hexdigest()
    return _digest(files)


def _records(snapshot: resolution.Snapshot, prompts: dict) -> dict:
    records = {}
    for definition in snapshot.effective:
        item = definition.item
        value = asdict(item)
        # A shared release bump alone does not change a mandatory constraint.
        del value["version"]
        if definition.role == layers.Role.CORE:
            if item.kind == "workflow":
                value["procedure"] = workflows.PROCEDURES[item.id]
            elif item.kind == "rule":
                value["source_sha256"] = hashlib.sha256((promptcontracts.ROOT / item.source).read_bytes()).hexdigest()
            elif item.kind in {"agent", "skill"}:
                value["prompt"] = prompts[item.id]
        record = {"source": definition.path, "version": item.version, "category": item.category,
                  "scope": item.scope, "sha256": _digest(value)}
        if item.kind == "agent":
            record["tools"] = sorted(item.tools)
        if item.kind == "rule":
            record.update(mode=item.mode, status=item.status)
        if item.kind == "requirement":
            record["enabled"] = item.enabled
        records[f"{item.kind}:{item.id}"] = record
    return records


def _permissions(root: Path) -> dict:
    paths = [root / "policies/ai-use.md", *sorted((root / "permissions").rglob("*"))]
    return {path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in paths if path.is_file()}


@dataclass(frozen=True)
class Result:
    document: dict
    snapshot: resolution.Snapshot
    report: str
    policies: dict[str, dict[str, bytes]]
    evidence: dict


def _evaluate(repo: Path, platform: str, application: str | None, pins: dict,
              trusted: dict[str, locksource.Trusted], revisions: dict[str, str], report: str, online: bool,
              *, shared_only: bool = False) -> Result:
    with tempfile.TemporaryDirectory(prefix="tug-lock-") as tmp:
        trees = {}
        prepared = set()

        def load(selected: dict, *, include_project: bool):
            sources = {}

            def checkout(address):
                source = trusted.get(locksource.identity(address))
                if source is None:
                    raise DataError(f"No trusted cache for {address.url}. Configure tugboat-trust.json.")
                if source.role not in prepared:
                    locksource.prepare(source, online=online)
                    prepared.add(source.role)
                commit = selected[source.role]
                key = source.role, commit
                if key not in trees:
                    root = Path(tmp) / f"{source.role}-{commit}"
                    locksource.materialize(source, commit, root)
                    trees[key] = root
                return trees[key]

            inventory = layers.inventory(repo, checkout, include_project=include_project)
            for layer in inventory:
                if not layer.address:
                    continue
                source = trusted[locksource.identity(layer.address)]
                if layer.role != source.role:
                    raise DataError(f"{layer.role}: source role differs from trusted role")
                sources[source.role] = {"identity": source.identity, "commit": selected[source.role],
                                        "version": layer.version, "id": layer.id,
                                        "permissions": _permissions(checkout(layer.address))}
            if sources.keys() != revisions.keys():
                raise DataError("The application omitted a trusted source. Restore the source declaration.")
            snapshot = resolution.resolve(inventory, platform=platform, repo=application)
            return inventory, sources, snapshot

        prompts = promptcontracts.manifest()["prompts"]
        try:
            inventory, sources, snapshot = load(pins, include_project=not shared_only)
            records = _records(snapshot, prompts)
            if pins != revisions:
                # Project references belong to their pinned guidance, even if a newer
                # shared revision no longer publishes the same advisory rules.
                _, current_sources, current = load(revisions, include_project=False)
                for role, source in sources.items():
                    if source["permissions"] != current_sources[role]["permissions"]:
                        raise DataError(f"{role}: current permission files differ. Review the change and update the lock.")
                shared = [layer for layer in inventory if layer.role != layers.Role.PROJECT]
                authority = resolution.resolve(shared, platform=platform, repo=application)
                _enforce(_records(authority, prompts), _records(current, prompts), records)
        except TugError as error:
            raise DataError(f"{report}\n{error}" if report else str(error)) from error
        document = {"schema": SCHEMA, "core": str(installed_version()), "resolver": RESOLVER,
                    "platform": platform, "repo": application, "sources": sources,
                    "inputs_sha256": _inputs(repo, inventory), "resolved": records}
        policies = {role: {path: (trees[role, pins[role]] / path).read_bytes()
                           for path in source["permissions"]} for role, source in sources.items()}
        from tugboat import knowledge, note_evidence

        evidence = {}
        for role in sources:
            root = trees[role, pins[role]]
            manifest = note_evidence.load(root)
            if manifest and note_evidence.enabled(manifest, application):
                for definition in snapshot.effective:
                    if definition.role == role and definition.item.kind == "knowledge":
                        note, _ = knowledge._read(root, definition.item.source)
                        evidence[definition.item.id] = (note, manifest["notes"])
        if any(layer.requires_organisation for layer in inventory):
            report += f"\nTeam requires its parent Organisation {sources['organisation']['identity']}."
        return Result(document, snapshot, report or "No shared sources. Installed Core enforces local restrictions.",
                      policies, evidence)


def _enforce(locked: dict, current: dict, effective: dict) -> None:
    """Compare shared authority first. Project overrides must also respect current tool limits."""
    for key in sorted(locked.keys() | current.keys()):
        old, new = locked.get(key), current.get(key)
        if old and "tools" in old and (not new or old["source"] != new["source"]):
            raise DataError(f"{key}: current policy revoked access. Refresh before using this agent.")
        if new and "tools" in new:
            allowed = set(new["tools"])
            for definition in (old, effective.get(key)):
                if definition and not set(definition["tools"]) <= allowed:
                    raise DataError(f"{key}: current policy revoked access. Refresh before using this agent.")
        if new and new["category"] == "mandatory" and (not old or old["sha256"] != new["sha256"]):
            raise DataError(f"{key}: current mandatory constraint differs. Review and refresh the lock.")


def _read(repo: Path) -> str | None:
    path = repo / apprepo.LOCK
    if path.parent.is_symlink() or path.is_symlink():
        raise DataError("The lock and its parent must not be symbolic links.")
    return read_text_file(path) if path.exists() else None


def _write(repo: Path, before: str | None, content: str) -> None:
    path = repo / apprepo.LOCK
    if len(content.encode()) > MAX_BYTES:
        raise DataError("Configuration exceeds the lock size limit.")
    path.parent.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
            if _read(repo) != before:
                raise DataError("The lock changed during refresh. Retry the preview.")
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def _changes(old: dict, new: dict) -> str:
    lines = []
    for group in ("sources", "resolved"):
        previous = require_object(old.get(group, {}), group)
        for key in sorted(previous.keys() | new[group].keys()):
            a, b = previous.get(key), new[group].get(key)
            if a != b:
                lines.append(f"{key} {canonical_json(a)} -> {canonical_json(b)}")
    for key in ("core", "resolver", "repo", "platform", "inputs_sha256"):
        if old.get(key) != new[key]:
            lines.append(f"{key} {old.get(key)} -> {new[key]}")
    return "\n".join(lines) or "No configuration changes."


def check_scope(repo: Path, previous: Mapping, platform: str, application: str | None) -> None:
    """Use the installed scope even if branch inputs or command options change."""
    marker = apprepo.enrollment(repo)
    if marker.is_symlink():
        raise DataError("Unsafe enrollment record.")
    scopes = [previous] if previous.get("sources") else []
    if marker.exists():
        scopes.append(require_object(parse_json(read_text_file(marker)), "enrollment"))
    for scope in scopes:
        if (scope.get("repo"), scope.get("platform")) != (application, platform):
            raise DataError("Cannot change the enrolled application scope. Release its shared sources first.")
        if not apprepo.trust_file(repo).exists():
            raise DataError("Missing trusted source pins. Restore tugboat-trust.json before changing shared layers.")


def read_lock(repo: Path, action: str, platform: str | None = None, application: str | None = None,
              only: tuple[str, ...] = ()) -> tuple[str | None, dict, str, str | None, dict[str, str]]:
    """Read scope and pins without requiring local approval or materializing any source."""
    before = _read(repo)
    if action not in {"create", "preview", "update", "frozen", "authority"}:
        raise DataError("Unknown lock action.")
    if action == "create" and before is not None:
        raise DataError("Lock already exists. Preview an update instead.")
    if before is None and action != "create":
        raise DataError(f"Missing {apprepo.LOCK}. Run tug lock create explicitly.")
    old = dict(require_object(parse_json(before), "lock")) if before is not None else {}
    if before is not None and old.get("schema") != SCHEMA:
        raise DataError("Unsupported lock schema.")
    if only and action not in {"preview", "update"}:
        raise DataError("Selective refresh requires preview or update.")
    if action == "frozen" or only:
        if old.get("core") != str(installed_version()) or old.get("resolver") != RESOLVER:
            raise DataError("Incompatible Core or resolver. Use the locked versions or preview a full update.")
    platform = platform or old.get("platform", "general")
    application = application or old.get("repo")
    if not isinstance(platform, str) or (application is not None and not isinstance(application, str)):
        raise DataError("Invalid lock scope.")
    sources = require_object(old.get("sources", {}), "locked sources")
    if not sources.keys() <= {"organisation", "team"}:
        raise DataError("Unexpected source role in the lock.")
    locked = {role: locksource.revision(require_object(source, role).get("commit"))
              for role, source in sources.items()}
    return before, old, platform, application, locked


def run(repo: Path, action: str, *, platform: str | None = None, application: str | None = None,
        only: tuple[str, ...] = (), online: bool = False, say: Callable[[str], None] = print) -> Result:
    """Create or refresh only on request. Frozen and preview never write to the checkout."""
    before, old, platform, application, locked = read_lock(repo, action, platform, application, only)
    check_scope(repo, old, platform, application)
    trusted = locksource.trusted_sources(repo, platform, application, locked)
    revisions = {src.role: src.current for src in trusted.values()}
    retain_pins = action == "frozen" or bool(only)
    if retain_pins and (locked.keys() != revisions.keys() or not set(only) <= revisions.keys()):
        raise DataError("Missing or unexpected source pin. Restore trusted sources and the matching lock.")
    if only and (old.get("platform"), old.get("repo")) != (platform, application):
        raise DataError("Selective refresh cannot change application scope.")
    pins = locked.copy() if retain_pins else revisions.copy()
    for role in only:
        pins[role] = revisions[role]
    report = locksource.revision_report(locked, revisions, proposed=None if action == "frozen" else pins)
    if action == "authority":
        # An invalid Project override must not hide the current shared restrictions.
        return _evaluate(repo, platform, application, pins, trusted, revisions, report, False, shared_only=True)
    result = _evaluate(repo, platform, application, pins, trusted, revisions, report, online)
    content = pretty_json(result.document)
    if only and old.get("inputs_sha256") != result.document["inputs_sha256"]:
        raise DataError("Project inputs changed. Preview a full update.")
    say(result.report)
    if action == "frozen":
        if before != content:
            raise DataError("Frozen lock drift. Check the manifest, pinned sources, scope and resolved content.")
    else:
        say(_changes(old, result.document))
        if action != "preview" and before != content:
            try:
                _write(repo, before, content)
            except OSError as error:
                raise DataError(f"Cannot write {apprepo.LOCK}: {error}") from error
    return result
