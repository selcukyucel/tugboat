"""Prepare independent, inactive layer changes. Only reviewed wording and permitted links leave the comparison."""

from __future__ import annotations

import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from tugboat import (
    apprepo,
    bootstrap,
    formats,
    frontmatter,
    layerauthor,
    layers,
    resolution,
)
from tugboat import bootstrap_source as source
from tugboat.address import parse_team_repo_address
from tugboat.errors import DataError
from tugboat.validate import require_unique

Role = layers.Role


@dataclass(frozen=True)
class Candidate:
    destination: str
    owner: str
    key: str
    files: dict[str, str]
    token: str
    differs: tuple[str, ...] = ()  # compared applications that do it another way


def _link(item, hit):
    revision = item.citations[hit["path"]]
    return f"https://{item.selection['host']}/{item.repo}/blob/{revision}/{quote(hit['path'])}#L{hit['line']}"


def _render(topic, apps, role, owner, body, verified):
    kind, name = topic["target"].split(":", 1)
    title = topic["title"]
    if kind == "knowledge":
        # Notes in the existing layer contract each have exactly one repository.
        files = {}
        for app in apps:
            fields = {
                "title": title,
                "owner": owner,
                "repo": app.repo,
                "paths": app.selection["note_paths"],
                "last_verified": verified,
            }
            suffix = f"/{app.repo}" if role == Role.TEAM else ""
            files[f"knowledge/{name}{suffix}.md"] = frontmatter.render(fields, body)
        return files
    if kind == "rule":
        path = f"rules/{name}.md"
        fields = {
            "id": name,
            "title": title,
            "scope": formats.rule_scope(name),
            "mode": "advisory",
            "status": "example",
        }
    elif kind == "skill":
        path = f"skills/{name}/SKILL.md"
        fields = {"name": name, "description": title}
    elif kind == "agent":
        path = f"agents/{name}.md"
        fields = {
            "name": name,
            "description": title,
            "tools": ["Read", "Grep", "Glob"],
            "rules": formats.rule_ids_named(body),
        }
    else:
        raise DataError("Requirements need a separate parent review.")
    return {path: frontmatter.render(fields, body)}


def _write(root, files):
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _validate(files, role, apps, refs):
    """Validate each standalone change against the approved contributions in each app."""
    core = layers.core()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        _write(root, files)
        if role == Role.TEAM:
            reader, _ = layers._shared(root, parse_team_repo_address("https://github.com/local/draft"), role)
        else:
            reader = layers._Source(root / apprepo.PROJECT, role, "draft-project", "1.0.0", {})
        draft = reader.read((core,))
    if not draft.items:
        raise DataError("Empty proposal.")
    keys = {(item.kind, item.id) for item in draft.items}
    for app in apps:
        parents = [core]
        for inherited in (Role.ORGANISATION, Role.PROJECT):
            definitions = [d for d in app.inherited if d.role == inherited]
            if definitions:
                parents.append(
                    layers.Layer(inherited, definitions[0].layer, "locked", tuple(d.item for d in definitions))
                )
        existing = {
            (item.kind, item.id)
            for layer in parents
            for item in layer.items
            if layer.role != Role.CORE or item.status != "example"
        }
        if keys & existing:
            raise DataError("An existing resource owns this target. Review it with its owner.")
        allowed = {
            d.item.id
            for d in app.inherited
            if d.item.kind == "rule"
            and d.item.status == "adopted"
            and (role == Role.PROJECT or d.role == Role.ORGANISATION)
        }
        if set(refs) - allowed:
            raise DataError("Unresolved or inaccessible rule reference.")
        if role == Role.PROJECT and parents[-1].role == Role.PROJECT:
            project = parents.pop()
            candidate = layers.Layer(role, project.id, project.version, project.items + draft.items)
        else:
            candidate = draft
        snapshot = resolution.resolve([*parents, candidate], platform=app.selection["platform"], repo=app.repo)
        effective = [d for d in snapshot.effective if d.role == role and d.item in draft.items]
        if len(effective) != 1:
            raise DataError(f"Check the proposed scope for {app.repo}.")
        print(f"  Validated {effective[0].path} for {app.repo} · inactive draft")


def build(spec, topic, apps, evidence, selected, intent, key, decision, verified):
    role = Role.TEAM if len(apps) > 1 else Role.PROJECT
    owner = topic.get("owner", spec["owner"]) if role == Role.TEAM else apps[0].selection["owner"]
    target = topic["target"]
    content = topic["variants"][selected]["content"]
    mandatory = {
        f"{d.item.kind}:{d.item.id}"
        for app in apps
        for d in app.inherited
        if d.role == Role.ORGANISATION and d.item.category == layers.Category.MANDATORY
    }
    exceptions = mandatory & {target, *(f"requirement:{name}" for name in layers._disabled(content))}
    if exceptions:
        role = Role.ORGANISATION
        owner = spec["parent_owner"]
        print(f"  Mandatory parent exception · Organisation owner {owner}. Parent remains in force.")
    if role == Role.TEAM and (intent and selected not in intent or target.startswith("rule:") and not intent):
        raise DataError("Confirm product intent in the brief before proposing this Team change.")
    # A brief in another checkout is never implicitly readable by a Project audience.
    links = set()
    for item, hit in evidence:
        if hit["variant"] != selected:
            continue
        if (role == Role.TEAM and item.selection["shared"]) or (role == Role.PROJECT and item is apps[0]):
            links.add(_link(item, hit))
    if role == Role.ORGANISATION:
        # Only the parent resource itself is known to be accessible to the parent owner.
        parent = apps[0].parent
        links = {
            f"https://{parent['identity']}/blob/{parent['commit']}/{quote(d.item.source)}"
            for app in apps
            for d in app.inherited
            if d.role == role and f"{d.item.kind}:{d.item.id}" in exceptions
        }
    if not links:
        raise DataError("No accessible evidence link for this audience.")
    body = content + "\n\nEvidence\n" + "\n".join(f"- {link}" for link in sorted(links))
    if len(body) > 20000:
        raise DataError("Too many citations. Narrow this topic.")
    if role == Role.ORGANISATION:
        files = {f"requests/{topic['key']}.md": f"# Exception request for {', '.join(sorted(exceptions))}\n\n{body}\n"}
    else:
        files = _render(topic, apps, role, owner, body, verified)
        if role == Role.PROJECT:
            files = {f"{apprepo.PROJECT}/{name}": text for name, text in files.items()}
        else:
            parent = apps[0].parent
            request = layerauthor.Request("team", Path("."), id=spec["team"])
            address = parse_team_repo_address("https://" + parent["identity"]) if parent else None
            files[layers.MANIFEST] = dict(layerauthor._layer_files(request, address))[layers.MANIFEST].decode()
        _validate(files, role, apps, formats.rule_ids_named(content))
    destination = str(role) if role != Role.PROJECT else f"project {apps[0].repo}"
    token = source.digest([key, decision, destination, owner, files])[:24]
    differs = tuple(sorted({item.repo for item, hit in evidence if not item.brief and hit["variant"] != selected}))
    return Candidate(destination, owner, topic["key"], files, token, differs)


def stored(folder: Path, candidate: Candidate) -> Path | None:
    """Return an existing proposal only if all its files still match the review."""
    path = folder / f"proposal-{candidate.token}"
    if path.is_symlink():
        raise DataError("Unsafe proposal folder.")
    if not path.exists():
        return None
    if not path.is_dir() or any(p.is_symlink() for p in path.rglob("*")):
        raise DataError("Unsafe proposal entry.")
    if {p.relative_to(path).as_posix() for p in path.rglob("*") if p.is_file()} != candidate.files.keys() or any(
        (path / name).read_bytes() != value.encode() for name, value in candidate.files.items()
    ):
        raise DataError("Keep existing proposal edits. Review the difference separately.")
    return path


def _store(folder, candidate):
    """Publish a complete local folder atomically. Never replace an edited proposal."""
    existing = stored(folder, candidate)
    if existing is not None:
        return existing
    path = folder / f"proposal-{candidate.token}"
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        staged = Path(tmp) / "proposal"
        _write(staged, candidate.files)
        staged.rename(path)
    return path


def _next_steps(ready):
    """Tugboat submits nothing here, so say who receives each proposal and how."""
    if not ready:
        return
    print("\nSubmit each proposal as its own pull request.")
    for candidate in ready:
        if candidate.destination == str(Role.TEAM):
            step = "Copy its files into a branch of your Team repository."
        elif candidate.destination == str(Role.ORGANISATION):
            step = "Send its requests file. The parent requirement stays in force."
        else:
            step = (f"Copy its {apprepo.LOCAL_FOLDER} folder into a branch of that application. Without a Project there, "
                    "also run tug layer new project --id NAME --preview, then --yes.")
        print(f"  {candidate.destination} · {candidate.key} · ask {candidate.owner}. {step}")
        if candidate.differs:
            print(f"    {', '.join(candidate.differs)} do it differently. Check that the change fits them first.")
    if any("rules/" in name for candidate in ready for name in candidate.files):
        print("A proposed rule starts as an example and applies nowhere. To apply it, its owner sets "
              "status: adopted in the pull request.")
    if any(candidate.destination == str(Role.TEAM) for candidate in ready):
        print("Before applications connect the Team, add an adopted policies/ai-use.md and approve coding tools in "
              "permissions/ai-tools.json. Without them, coding tools cannot run discovery.")


def review(folder, candidates, selected):
    requested = set(require_unique(selected, "proposals"))
    if requested - {c.token for c in candidates}:
        raise DataError("Unknown or stale proposal. Review the latest diffs.")
    failed = 0
    ready = []
    for candidate in sorted(candidates, key=lambda c: (c.destination, c.owner, c.key)):
        print(f"\n{candidate.destination} · owner {candidate.owner} · {candidate.key}")
        for path, content in candidate.files.items():
            print(layerauthor._diff(path, "", content), end="")
        status = folder / f"{candidate.token}.status"
        if candidate.token not in requested:
            if status.exists():
                last = bootstrap.load(status)
                print(f"  Previous selection · {last['state']}")
            print(f"  Review independently with --propose {candidate.token}")
            continue
        state = "ready"
        try:
            path = _store(folder, candidate)
            print(f"  Local proposal ready at {path}")
            ready.append(candidate)
        except (DataError, OSError) as error:
            print(f"  Proposal failed · {error}")
            failed += 1
            state = "failed"
        bootstrap.save(
            status,
            {
                "key": candidate.key,
                "owner": candidate.owner,
                "destination": candidate.destination,
                "token": candidate.token,
                "state": state,
            },
        )
    if requested:
        print(f"{len(requested) - failed} ready · {failed} failed. Repeat the same selection to retry.")
    print("No branch, remote change, installation or activation. A layered Team does not enable signed publishing.")
    _next_steps(ready)
    return int(bool(failed))
