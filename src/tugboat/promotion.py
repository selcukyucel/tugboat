"""Compare a child resource with a proposed parent in disposable, offline layer trees."""

from __future__ import annotations

import difflib
import json
import re
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from tugboat import (
    apprepo,
    bootstrap_source,
    configlock,
    detect,
    finding_routes,
    frontmatter,
    layerinit,
    layers,
    layersync,
    locksource,
    note_evidence,
    promptcontracts,
    resolution,
    syncgate,
)
from tugboat.address import parse_team_repo_address
from tugboat.errors import DataError
from tugboat.layers import Category, Item, Role
from tugboat.strict_json import MAX_BYTES, pretty_json, read_json_file, read_text_file

Changes = dict[str, tuple[str | None, str | None]]


def key(item: Item) -> str:
    return f"{item.kind}:{item.id}"


def fingerprint(item: Item) -> str:
    # Release versions and file names can differ. Contract versions are in the content.
    return bootstrap_source.digest(asdict(replace(item, source="", version="")))


def find(layer, target):
    if layer:
        return next((item for item in layer.items if key(item) == target), None)
    return None


def diff(changes: Changes) -> str:
    """One reversible Git patch, including files without a final newline."""
    lines = []
    for name, (before, after) in changes.items():
        if not re.fullmatch(r"[a-zA-Z0-9_./-]+", name) or any(
            p.lower() in {"", ".", "..", ".git"} for p in name.split("/")
        ):
            raise DataError("Unsupported resource path. Keep this resource separate.")
        lines.append(f"diff --git a/{name} b/{name}\n")
        if before is None:
            lines.append("new file mode 100644\n")
        if after is None:
            lines.append("deleted file mode 100644\n")
        for line in difflib.unified_diff(
            (before or "").splitlines(keepends=True),
            (after or "").splitlines(keepends=True),
            fromfile="/dev/null" if before is None else f"a/{name}",
            tofile="/dev/null" if after is None else f"b/{name}",
        ):
            lines.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
    return "".join(lines)


def _committed(root, revision, name):
    entries = list(bootstrap_source.tree(root, revision, name))
    if len(entries) != 1 or entries[0][:2] != (name, "100644"):
        raise DataError(f"Commit the regular file {name} before planning.")
    raw = bootstrap_source.read(root, "cat-file", "blob", entries[0][2], limit=MAX_BYTES)
    if note_evidence.read_file(root, name, MAX_BYTES) != raw:
        raise DataError(f"{name} changed. Review the committed version first.")
    return raw.decode()


@dataclass
class App:
    row: dict
    root: Path
    head: str
    locked: configlock.Result
    installed: layersync.Plan
    trusted: dict[str, locksource.Trusted]
    current: dict[str, Path]
    pinned: dict[str, Path]

    @property
    def repo(self):
        return self.row["repo"]

    @property
    def platform(self):
        return self.locked.document["platform"]

    def inventory(self, trees, root=None, *, project=True):
        return layers.inventory(
            root or self.root,
            lambda address: trees[self.trusted[locksource.identity(address)].role],
            include_project=project,
        )

    def shared(self, role, *, pinned=False):
        source = self.locked.document["sources"].get(role)
        if not source:
            return None
        tree = (self.pinned if pinned else self.current)[role]
        address = parse_team_repo_address("https://" + source["identity"])
        reader, _ = layers._shared(tree, address, role)
        if reader.legacy:
            raise DataError("Promotion needs a layered repository. Keep legacy Team resources separate.")
        return reader.read(())

    def child(self, destination, target):
        if destination == Role.TEAM:
            return find(layers.read_application(self.root).project, target)
        return find(self.shared(Role.TEAM, pinned=True), target)

    def state(self):
        return {
            "repo": self.repo,
            "head": self.head,
            "lock": self.installed.revision,
            "sources": self.locked.document["sources"],
            "platform": self.platform,
            "current": {s.role: s.current for s in self.trusted.values()},
            "hosts": self.installed.hosts,
            "gaps": self.installed.gaps,
        }


def inspect(row, folder: Path) -> App:
    root = Path(row["checkout"])
    remote = detect.remote_address(root)
    if not remote or remote.slug.lower() != row["repo"] or apprepo.find_app_repo(root).resolve() != root:
        raise DataError("Check the application Git root and origin.")
    if syncgate.problem(root) or layerinit._pending(root).exists():
        raise DataError("Finish the pending installation first.")
    head = bootstrap_source.revision(root, "HEAD")
    locked, installed = layersync.active(root)
    doc = locked.document
    if (doc["repo"] or "").lower() != row["repo"]:
        raise DataError("The installed lock belongs to a different repository.")
    for name in (apprepo.LOCK, apprepo.CONFIG):
        _committed(root, head, name)
    pins = {r: entry["commit"] for r, entry in doc["sources"].items()}
    trusted = locksource.trusted_sources(root, doc["platform"], doc["repo"], pins)
    current, pinned = {}, {}
    folder.mkdir()
    for src in trusted.values():
        role = src.role
        locksource.prepare(src, online=False)
        current[role] = folder / role
        locksource.materialize(src, src.current, current[role])
        # The proposed destination must not mutate the original pinned tree.
        pinned[role] = folder / f"{role}-pin"
        locksource.materialize(src, pins[role], pinned[role])
    return App(row, root, head, locked, installed, trusted, current, pinned)


def destination_path(item):
    if item.kind == "skill":
        return f"skills/{item.id}/SKILL.md"
    if item.kind == "knowledge":
        return f"knowledge/{item.id}.md"
    return f"{item.kind}s/{item.id}.md"


def _resource(root, item):
    path = root / item.source
    text = note_evidence.read_file(root, item.source, MAX_BYTES).decode()
    if item.kind == "skill" and set(path.parent.iterdir()) != {path}:
        raise DataError("The skill contains other files. Keep its resources together.")
    if bootstrap_source.sensitive(text) or any(not c.isprintable() and c not in "\r\n\t" for c in text):
        raise DataError("Review sensitive or unsupported resource text separately.")
    return text


def origin(app: App, role: Role, target: str, prior: dict | None):
    """After adoption, recover the reviewed identity only from an exact, trusted successor."""
    item = app.child(role, target)
    if not item:
        successor = find(app.shared(role), target)
        if not prior or not successor or fingerprint(successor) != prior["fingerprint"]:
            raise DataError(f"No matching source for {target}. Check the selected application and layer.")
        return successor, _resource(app.current[role], successor), prior
    if role == Role.TEAM:
        root = app.root / apprepo.PROJECT
        path = f"{apprepo.PROJECT}/{item.source}"
        revision = app.head
        repo = app.repo
        _committed(app.root, revision, path)
    else:
        root = app.pinned[Role.TEAM]
        path = item.source
        team = app.locked.document["sources"][Role.TEAM]
        repo, revision = team["identity"], team["commit"]
    text = _resource(root, item)
    sha = layersync.digest(text.encode())
    if item.kind == "agent" and set(item.tools) - finding_routes.READ_ONLY_TOOLS:
        raise DataError("Review agent tool grants separately. Only read-only tools can move.")
    fields, body = frontmatter.parse(text)
    if item.kind == "skill" and "rules" in fields and not item.requires_adopted:
        raise DataError("Use supported skill rule references before sharing.")
    if item.kind == "skill" and fields.keys() - {
        "name",
        "description",
        "project_paths",
        "requirements",
        "contract_version",
        "rules",
    }:
        raise DataError("Review unsupported skill metadata separately before sharing.")
    if item.kind == "skill" and "project_paths" in fields:
        # Path selection is local. Never publish private Project paths or remove the local trigger.
        del fields["project_paths"]
        text = frontmatter.render(fields, body)
        item = replace(item, content=json.dumps([fields, frontmatter.parse(text)[1]], sort_keys=True))
    return (
        item,
        text,
        {"repo": repo, "revision": revision, "path": path, "fingerprint": fingerprint(item), "source_sha256": sha},
    )


def _category(root, item, changes, *, project=False, remove=False):
    name = apprepo.CONFIG if project else layers.MANIFEST
    path = root / name
    data = (
        layers._document(path, "tug.config/1", {"project"}, {"organisation", "team"})
        if project
        else read_json_file(path)
    )
    spec = data["project"] if project else data
    categories = spec.setdefault("categories", {})
    default = Category.DEFAULT if item.kind in {"agent", "skill"} else Category.ADDITIVE
    if remove:
        if key(item) not in categories:
            return
        del categories[key(item)]
    elif item.category != default:
        categories[key(item)] = item.category
    else:
        return
    changes[name] = (read_text_file(path), pretty_json(data))
    path.write_text(changes[name][1], encoding="utf-8")


def _add(root, item, text) -> Changes:
    name = destination_path(item)
    path = root / name
    if path.exists():
        raise DataError(f"Destination collision at {name}. Keep the resources distinct.")
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(text, encoding="utf-8")
    changes = {name: (None, text)}
    _category(root, item, changes)
    return changes


def _remove(root, item, *, project=False) -> Changes:
    base = root / apprepo.PROJECT if project else root
    if base.is_symlink():
        raise DataError("Unsafe resource directory.")
    name = (base / item.source).relative_to(root).as_posix()
    changes = {name: (_resource(base, item), None)}
    path = root / name
    path.unlink()
    if item.kind == "skill":
        path.parent.rmdir()
    _category(root, item, changes, project=project, remove=True)
    return changes


def _resolve(app, inventory):
    snapshot = resolution.resolve(inventory, platform=app.platform, repo=app.locked.document["repo"])
    return snapshot, configlock._records(snapshot, promptcontracts.manifest()["prompts"])


def _authority(app):
    inventory = app.inventory(app.current, project=False)
    _, records = _resolve(app, inventory)
    _, old = _resolve(app, app.inventory(app.pinned, project=False))
    configlock._enforce(old, records, app.locked.document["resolved"])
    return records


def _check_impact(app, snapshot, records, target):
    before = app.locked.document["resolved"]
    for name, old in before.items():
        new = records.get(name)
        if not new:
            raise DataError(f"Lost guidance for {name}. Keep the existing pin.")
        if old == new:
            continue
        if old.get("mode") == "required" and new.get("mode") != "required":
            raise DataError(f"Cannot weaken required rule {name}.")
        if set(new.get("tools", ())) - set(old.get("tools", ())):
            raise DataError(f"Cannot expand tools for {name}.")
        if name != target and old["sha256"] != new["sha256"]:
            raise DataError(f"Review unrelated changes to {name} separately.")
    if records.keys() - before.keys() - {target}:
        raise DataError("Review unrelated new guidance separately.")
    old = next((d for d in app.locked.snapshot.effective if key(d.item) == target), None)
    new = next((d for d in snapshot.effective if key(d.item) == target), None)
    if old and (not new or fingerprint(old.item) != fingerprint(new.item)):
        raise DataError(f"Cannot preserve {old.path}. Keep this resource distinct.")
    return new


@dataclass
class Impact:
    parent: Changes
    cleanup: Changes
    consumer: Changes
    effective: str
    plan: layersync.Plan
    ready: bool


def _lock(app, stage, trees, snapshot, changes):
    # No speculative commit IDs. Keep every unrelated pin at its existing revision.
    pins = {r: s["commit"] for r, s in app.locked.document["sources"].items()}
    revisions = {s.role: s.current for s in app.trusted.values()}
    for r, tree in trees.items():
        if tree == app.current[r]:
            pins[r] = revisions[r]
    result = configlock._evaluate(
        stage, app.platform, app.locked.document["repo"], pins, app.trusted, revisions, "", False
    )
    if result.snapshot != snapshot or result.policies != app.locked.policies:
        raise DataError("Shared guidance or permissions changed. Review them separately.")
    lock = pretty_json(result.document)
    if len(lock.encode()) > MAX_BYTES:
        raise DataError("The proposed lock exceeds the size limit.")
    (stage / apprepo.LOCK).write_text(lock, encoding="utf-8")
    configlock.run(stage, "frozen", say=lambda _: None)
    before = read_text_file(app.root / apprepo.LOCK)
    if before != lock:
        changes[apprepo.LOCK] = (before, lock)
    return result


def simulate(app: App, role: Role, proposal: Item, text: str, *, consolidate: bool) -> Impact:
    """Check the proposed parent, continued use of old pins, then the paired adoption."""
    target = key(proposal)
    if proposal.kind == "knowledge" and any(
        note_evidence.enabled(note_evidence.load(tree), app.repo)
        for tree in [*app.pinned.values(), *app.current.values()]
    ):
        raise DataError("Keep the note with its verified evidence. Review evidence migration separately.")
    parent = find(app.shared(role), target)
    if parent and fingerprint(parent) != fingerprint(proposal):
        raise DataError(
            f"Keep distinct. Cannot replace {parent.category} {target} "
            f"({parent.mode or parent.kind}) with different content, scope, category or tools."
        )
    addition = {} if parent else _add(app.current[role], proposal, text)
    candidate = find(app.shared(role), target)
    if not candidate or fingerprint(candidate) != fingerprint(proposal):
        raise DataError("The proposed file does not preserve its identity.")
    current = _authority(app)
    trees = {**app.pinned, role: app.current[role]}
    cleanup = {}
    child = app.child(role, target)
    if role == Role.ORGANISATION and consolidate:
        team = app.shared(Role.TEAM)
        latest = find(team, target)
        if not team.requires_organisation:
            raise DataError("Keep the Team resource until the Team requires its Organisation.")
        if latest:
            if fingerprint(latest) != fingerprint(child):
                raise DataError("The Team resource changed since the pin. Review the new version.")
            cleanup = _remove(app.current[Role.TEAM], latest)
            current = _authority(app)
        trees[Role.TEAM] = app.current[Role.TEAM]
    changes = {}
    with layerinit._stage(
        app.root, {apprepo.CONFIG: (app.root / apprepo.CONFIG).read_bytes()}, (app.root / apprepo.LOCK).read_bytes()
    ) as stage:
        if role == Role.TEAM and consolidate:
            changes = _remove(stage, child, project=True)
            for name, (before, _) in changes.items():
                if _committed(app.root, app.head, name) != before:
                    raise DataError("Project resource changed. Preview again.")
        inventory = app.inventory(trees, stage)
        snapshot, records = _resolve(app, inventory)
        _, shared = _resolve(app, [layer for layer in inventory if layer.role != Role.PROJECT])
        configlock._enforce(shared, current, records)
        new = _check_impact(app, snapshot, records, target)
        ready = not addition and not cleanup
        result = replace(app.locked, snapshot=snapshot, document=dict(app.locked.document, resolved=records))
        if ready:
            result = _lock(app, stage, trees, snapshot, changes)
        plan = layersync.plan(app.root, result)
        layersync._apply(app.root, plan, layersync._journal(app.root), preview=True)
        return Impact(addition, cleanup, changes, new.path if new else "", plan, ready)
