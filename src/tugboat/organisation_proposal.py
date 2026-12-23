"""Turn an Organisation assessment into small reviewable changes, and follow them.

Three separate proposals keep decision authority, shared guidance, and access
and protection apart. Saving writes a private patch. Submitting pushes one new
branch and opens a pull request. Nothing merges, approves a source or moves a
pin: those stay with the Organisation owner and each application.
"""

from __future__ import annotations

import difflib
import json
import os
import shutil
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from tugboat import (
    aitools,
    apprepo,
    bootstrap,
    detect,
    formats,
    frontmatter,
    guideaccess,
    layerauthor,
    layers,
    layersync,
    observed,
    paths,
    permissions,
    resolution,
    reviewplan,
    signing,
    team_candidates,
    teampr,
)
from tugboat import bootstrap_source as source
from tugboat import gitrun
from tugboat import organisation_bootstrap as assessment
from tugboat.errors import DataError, TugError
from tugboat.strict_json import parse_json, pretty_json, read_json_file

AUTHORITY, GUIDANCE, ACCESS = "authority", "guidance", "access"
TITLES = {AUTHORITY: "Decision authority", GUIDANCE: "Shared guidance", ACCESS: "Access and protection"}
SUBMISSIONS = "submissions.json"
Role = layers.Role


@dataclass(frozen=True)
class Candidate:
    kind: str
    files: dict[str, bytes]
    findings: tuple
    token: str
    impact: tuple[dict, ...] = ()  # when this proposal merges on its own


@dataclass(frozen=True)
class Prepared:
    candidates: tuple[Candidate, ...]
    held: dict[str, str]  # topic key: why nothing is proposed
    combined: tuple[dict, ...] = ()  # when guidance and access both merge


# --------------------------------------------------------------------- files


def _markdown(fields: dict, body: str) -> bytes:
    return frontmatter.render(fields, body).encode()


def _slug(text: str) -> str:
    return teampr.slugify(text, 60)


def _resource(finding, target) -> tuple[str, bytes]:
    topic, name = finding.topic, finding.name
    content = topic["variants"][finding.variant]["content"]
    confirmed = finding.status == assessment.CONFIRMED
    if finding.kind == "rule":
        return f"rules/{name}.md", _markdown(dict(
            id=name, title=topic["title"], scope=formats.rule_scope(name),
            mode=topic["enforcement"] if confirmed else "advisory",
            status="adopted" if confirmed else "example"), content)
    if finding.kind == "decision":
        return f"decisions/{name}-{_slug(topic['title'])}.md", _markdown(dict(
            id=name, title=topic["title"], date=target.date,
            status="accepted" if confirmed else "proposed", paths=[]), content)
    if finding.kind == "skill":
        return f"skills/{name}/SKILL.md", _markdown(dict(name=name, description=topic["title"]), content)
    # A reviewer starts with read-only tools. Anything more needs its own review.
    return f"agents/{name}.md", _markdown(dict(
        name=name, description=topic["title"], tools=["Read", "Grep", "Glob"],
        rules=formats.rule_ids_named(content)), content)


def _policy(finding) -> tuple[str, bytes]:
    name, variant = finding.name, finding.topic["variants"][finding.variant]
    if name == "ai-use":
        return assessment.POLICIES[name], _markdown(dict(title=finding.topic["title"], status="adopted"),
                                                    variant["content"])
    if name == "ai-tools":
        data = variant["register"]
    elif name == "protected-paths":
        data = dict(schema=formats.PROTECTED_PATHS_SCHEMA, paths=variant["paths"])
    else:
        data = dict(schema=reviewplan.SCHEMA, always=variant["always"], paths=variant["paths"])
    return assessment.POLICIES[name], pretty_json(data).encode()


def _change(finding, target, files: dict) -> dict[str, bytes]:
    """The files that one finding would add or edit, on top of the files chosen so far."""
    if finding.kind == "policy":
        name, raw = _policy(finding)
        return {name: raw}
    manifest = json.loads(files.get(layers.MANIFEST, target.files[layers.MANIFEST]))
    key = f"{finding.kind}:{finding.name}"
    changed = {}
    if finding.kind == "requirement":
        if manifest.get("requirements", {}).get(finding.name) is False:
            raise DataError("The layer already declares the opposite. Review it with its owner.")
        manifest.setdefault("requirements", {})[finding.name] = True
        default = "additive"
    else:
        name, raw = _resource(finding, target)
        changed[name] = raw
        default = "default" if finding.kind in ("skill", "agent") else "additive"
    if finding.status == assessment.CONFIRMED and finding.inheritance != default:
        previous = manifest.get("categories", {}).get(key)
        if previous not in (None, finding.inheritance):
            raise DataError(f"{key} already has the category {previous}. Review it with its owner.")
        manifest.setdefault("categories", {})[key] = finding.inheritance
    if manifest != json.loads(files.get(layers.MANIFEST, target.files[layers.MANIFEST])):
        changed[layers.MANIFEST] = pretty_json(manifest).encode()
    return changed


def _proposable(finding) -> str:
    """Why a finding produces no file, or an empty string."""
    if finding.status == assessment.CONFIRMED:
        return ""
    if finding.status == assessment.OBSERVED and finding.kind in ("rule", "decision"):
        if not finding.approved_owner:
            return "Agree who owns this area before an inactive draft is proposed."
        return ""
    if finding.status == assessment.OBSERVED:
        return "Only a confirmed decision can add this. An observation cannot switch it on."
    return "Resolve it first."


def _inactive(target, name: str) -> bool:
    """A draft rule or decision that no application applies."""
    if not name.startswith(("rules/", "decisions/")):
        return False
    fields, _ = frontmatter.parse(target.files[name].decode("utf-8"))
    return fields.get("status") in ("example", "proposed")


def _existing(target, files: dict[str, bytes], confirmed: bool) -> str:
    """Never replace content that the Organisation already applies."""
    for name, raw in files.items():
        if (name != layers.MANIFEST and name in target.files and target.files[name] != raw
                and not (confirmed and _inactive(target, name))):
            return f"{name} already exists with other content. Review it with its owner."
    keys = {(item.kind, item.id): item.source for item in target.layer.items}
    for name, raw in files.items():
        for kind, folder in (("rule", "rules/"), ("skill", "skills/"), ("agent", "agents/")):
            if name.startswith(folder):
                identifier = name.split("/")[1].removesuffix(".md")
                if keys.get((kind, identifier), name) != name:
                    return f"{kind}:{identifier} already exists in {keys[kind, identifier]}."
    return ""


def _authority(spec: dict, target, documents) -> dict[str, bytes]:
    if not spec["areas"]:
        return {}
    approved = target.authority or {"proposers": [], "areas": {}}
    cited = {}
    for topic in spec["topics"]:
        if "decision" in topic:
            document = documents[topic["decision"]["document"]]
            cited.setdefault(topic["area"], set()).add(document.reference)
    areas = dict(approved["areas"])
    for area, owner in spec["areas"].items():
        kept = areas.get(area, {}).get("documents", [])
        areas[area] = dict(owner=owner, documents=sorted({*kept, *cited.get(area, ())}))
    proposers = spec["proposers"] or approved["proposers"]
    if not proposers:
        raise DataError("Name at least one GitHub account in proposers.")
    data = dict(schema=assessment.AUTHORITY_SCHEMA, proposers=proposers, areas=areas)
    if target.authority == assessment.validate_authority(data):
        return {}
    return {assessment.AUTHORITY_FILE: pretty_json(data).encode()}


def prepare(spec: dict, target, apps: list, findings: list, token: str) -> Prepared:
    guidance, access, used, held = {}, {}, {GUIDANCE: [], ACCESS: []}, {}
    for finding in findings:
        if reason := _proposable(finding):
            held[finding.key] = reason
            continue
        kind = ACCESS if finding.kind == "policy" else GUIDANCE
        try:
            changed = _change(finding, target, guidance)
            if reason := _existing(target, changed, finding.status == assessment.CONFIRMED):
                held[finding.key] = reason
                continue
            if all(target.files.get(name) == raw for name, raw in changed.items()):
                held[finding.key] = "Already in place."
                continue
            # A change that no application could load is never offered.
            assessment.read_layer({**target.files, **guidance, **access, **changed}, target.address)
        except (DataError, ValueError) as error:
            held[finding.key] = f"Blocked: {error}"
            continue
        (access if kind == ACCESS else guidance).update(changed)
        used[kind].append(finding)
    documents = {row["key"]: assessment.Document(row) for row in spec["documents"]}
    candidates = []
    for kind, files, chosen in ((AUTHORITY, _authority(spec, target, documents), findings),
                                (GUIDANCE, guidance, used[GUIDANCE]), (ACCESS, access, used[ACCESS])):
        if files:
            impact = () if kind == AUTHORITY else tuple(simulate(target, files, apps))
            candidates.append(Candidate(kind, files, tuple(chosen), source.digest(
                [token, kind, {name: raw.decode() for name, raw in files.items()}])[:24], impact))
    combined = tuple(simulate(target, {**guidance, **access}, apps)) if guidance and access else ()
    return Prepared(tuple(candidates), held, combined)


# ---------------------------------------------------------------- simulation


def _approved_ids(policies: dict, group: str) -> list[str] | None:
    """The IDs that every source with a list allows. None when no source has one."""
    found = None
    for files in policies.values():
        if aitools.FILE in files:
            register = formats.validate_ai_tools(parse_json(files[aitools.FILE].decode()))
            if ids := {entry["id"] for entry in register[group]}:
                found = ids if found is None else found & ids
    return None if found is None else sorted(found)


def _hosts(policies: dict) -> set[str]:
    """The coding tools that could be used by a session with an approved model and no MCP server."""
    models = _approved_ids(policies, "models")
    return {host for host in observed.SURFACES if guideaccess.policies(
        policies, host, shared=bool(policies), model=models[0] if models else None, mcp=()).allowed}


def _shared_files(files: dict[str, bytes]) -> dict[str, bytes]:
    return {name: raw for name, raw in files.items()
            if name == assessment.POLICIES["ai-use"] or name.startswith("permissions/")}


def _tracked(app) -> list[str]:
    try:
        return [name for name, *_ in source.tree(app.root, app.revision)]
    except (TugError, OSError):
        return []


def simulate(target, files: dict[str, bytes], apps: list) -> list[dict]:
    """What the merged change would do to each selected application, from its installed layers."""
    proposed = assessment.read_layer({**target.files, **files}, target.address)
    before_items = {(item.kind, item.id): item for item in target.layer.items}
    policy_files = _shared_files({**target.files, **files})
    found = []
    for app in apps:
        row = dict(app=app.repo, shared=app.selection["shared"], unknown="", blocked="", mandatory=[], overridden=[],
                   hosts=[], protected=[], connected=False, no_policy=False, limits={}, pin="")
        found.append(row)
        if not app.available:
            row["unknown"] = "Unreadable. The effect is unknown."
            continue
        if app.traditional:
            row["unknown"] = "A traditional Team keeps its own policy. An Organisation cannot be attached to it."
            continue
        if app.blocked:
            row["unknown"] = f"Its installed guidance is already blocked: {app.blocked}"
            continue
        stack = [layers.core(), proposed]
        for role in (Role.TEAM, Role.PROJECT):
            definitions = [d for d in app.inherited if d.role == role]
            if definitions:
                stack.append(layers.Layer(role, definitions[0].layer, "locked", tuple(d.item for d in definitions)))
        current = dict(app.policies)
        connected = row["connected"] = bool(app.lock and "organisation" in app.lock["sources"])
        row["no_policy"] = assessment.POLICIES["ai-use"] not in policy_files
        newly = dict(current, organisation=policy_files)
        row["hosts"] = sorted(_hosts(current) - _hosts(newly))
        for group in ("models", "mcp_servers"):
            if (approved := _approved_ids(newly, group)) != _approved_ids(current, group) and approved is not None:
                row["limits"][group] = approved
        try:
            snapshot = resolution.resolve(stack, platform=app.selection["platform"], repo=app.repo)
        except DataError as error:
            row["blocked"] = str(error)
            continue
        for definition in snapshot.effective:
            item = definition.item
            old = before_items.get((item.kind, item.id))
            if (definition.role == Role.ORGANISATION and item.category == layers.Category.MANDATORY
                    and (old is None or old.category != layers.Category.MANDATORY)):
                row["mandatory"].append(f"{item.kind}:{item.id}")
        row["overridden"] = sorted(f"{old.item.kind}:{old.item.id} by {new.role}"
                                   for old, new in snapshot.replacements if old.role == Role.ORGANISATION)
        if permissions.SOURCE in files:
            entries = formats.validate_protected_paths(parse_json(files[permissions.SOURCE].decode()))["paths"]
            patterns = [permissions.Protected(entry["pattern"], entry["reason"], permissions.TEAM)
                        for entry in entries if entry["platform"] in ("any", app.selection["platform"])]
            compiled = permissions.Compiled(app.selection["platform"], tuple(patterns))
            row["protected"] = [name for name in _tracked(app) if permissions.match(compiled, name)]
        if connected and (row["mandatory"] or _shared_files(files)):
            row["pin"] = ("Once trust moves to the merged revision, its current lock is refused until it is "
                          "refreshed.")
    return found


# -------------------------------------------------------------------- output


def _impact_lines(impact, *, private_names: bool) -> list[str]:
    lines, hidden = [], 0
    for row in impact:
        effects = []
        if row["unknown"]:
            effects.append(row["unknown"] if private_names else "Effect unknown.")
        if row["blocked"]:
            effects.append(f"Its configuration would not lock: {row['blocked']}" if private_names
                           else "Its configuration would not lock.")
        if row["hosts"]:
            cause = ", because this Organisation has no adopted AI use policy" if row["no_policy"] else ""
            effects.append("Newly blocked coding tools: " + ", ".join(row["hosts"]) + cause)
        for group, ids in row["limits"].items():
            label = "models" if group == "models" else "MCP servers"
            effects.append(f"Only these {label} are approved: {', '.join(ids)}" if ids
                           else f"No {label} are approved by every source")
        if row["mandatory"]:
            effects.append("Newly mandatory: " + ", ".join(row["mandatory"]))
        if row["overridden"]:
            effects.append("Its own value overrides: " + ", ".join(row["overridden"]))
        if row["protected"]:
            effects.append(f"Newly protected files: {len(row['protected'])}")
        if row["pin"]:
            effects.append(row["pin"])
        if row["shared"] or private_names:
            when = "" if row["connected"] or row["unknown"] else "Not connected yet. If it connects: "
            lines.append(f"{row['app']}: {when}"
                         + (" ".join(f"{text.rstrip('.')}." for text in effects) or "No change to what applies."))
        else:
            hidden += 1
    if hidden:
        lines.append(f"{hidden} private application(s) were also simulated. The proposer holds the details.")
    lines.append("Other applications that connect this Organisation are unknown.")
    return lines


def show(spec: dict, target, apps: list, prepared: Prepared) -> None:
    print("\nProposals")
    if not prepared.candidates:
        print("  None.")
    for candidate in prepared.candidates:
        print(f"\n{TITLES[candidate.kind]} · propose to {spec['owner']} · {candidate.token}")
        for name, raw in sorted(candidate.files.items()):
            current = target.files.get(name, b"").decode()
            if current and not current.endswith("\n"):
                current += "\n"  # On screen only, so that the old and new lines do not run together.
            print(layerauthor._diff(name, current, raw.decode()), end="")
        if candidate.impact:
            print("  Impact if this proposal merges alone")
            for line in _impact_lines(candidate.impact, private_names=True):
                print(f"    {line}")
        if candidate.kind == AUTHORITY:
            for row in spec["documents"]:
                if not row["shared"]:
                    document = assessment.Document(row)
                    print(f"  Private reference {document.reference} is {document.name}. It stays off the file.")
        print(f"  Save a patch with --propose {candidate.token}, or submit it with --submit {candidate.token}")
    if prepared.held:
        print("\nNot proposed")
        for key, reason in prepared.held.items():
            print(f"  {key}: {reason}")
    if prepared.combined:
        print("\nImpact once the guidance and access proposals have both merged")
        for line in _impact_lines(prepared.combined, private_names=True):
            print(f"  {line}")
    for consumer in spec["consumers"]:
        if consumer not in {app.repo for app in apps}:
            print(f"{consumer}: listed as a consumer and not selected. The effect is unknown.")


def _link(row: dict, repo: str, revision: str, name: str, line: int | None = None) -> str:
    return f"https://{row['host']}/{repo}/blob/{revision}/{quote(name)}" + (f"#L{line}" if line else "")


def body(spec: dict, target, prepared: Prepared, candidate: Candidate) -> str:
    """The pull request text. Private sources appear only as counts and owners."""
    lines = [f"Organisation layer `{spec['organisation']}` · {TITLES[candidate.kind].lower()} · owner {spec['owner']}.",
             f"Base `{target.base}`.", "", "## Changes"]
    lines += [f"- `{name}`" for name in sorted(candidate.files)]
    if candidate.kind == AUTHORITY:
        lines += ["", "Merging this decides who owns each area and which documents are authoritative.",
                  "It changes no guidance. Check every owner and proposer.", "",
                  "A private document is listed as a digest. Ask its owner for `OWNER/REPO:PATH`, then compare",
                  "`printf %s 'OWNER/REPO:PATH' | shasum -a 256` with the digest."]
    else:
        lines += ["", "## Evidence"]
        for finding in candidate.findings:
            state = ("confirmed decision" if finding.status == assessment.CONFIRMED
                     else "observed practice only, proposed inactive")
            lines.append(f"- `{finding.topic['target']}` {finding.topic['title']}. Owner {finding.owner}. {state.capitalize()}.")
            if document := finding.document:
                if document.selection["shared"]:
                    lines.append("  - Decision: " + _link(document.selection, document.selection["repo"],
                                                          document.revision, document.selection["file"]))
                    lines.append(f"  - Quoted: \"{finding.topic['decision']['quote']}\"")
                else:
                    lines.append(f"  - Decision: a private document that the authority lists for "
                                 f"{finding.topic['area']}. Ask {finding.owner} for the sentence.")
                lines.append("  - Check that the sentence supports the change. Tugboat only checks that it is there.")
            hidden = 0
            for item, hit in (row for rows in finding.seen.values() for row in rows):
                if item.selection["shared"]:
                    lines.append(f"  - {_link(item.selection, item.repo, item.revision, hit['path'], hit['line'])}")
                else:
                    hidden += 1
            if hidden:
                lines.append(f"  - {hidden} citation(s) from private applications, not copied here.")
            if finding.exceptions:
                lines.append(f"  - {len(finding.exceptions)} selected application(s) do it differently.")
        lines += ["", "## Impact if this merges alone"]
        lines += [f"- {line}" for line in _impact_lines(candidate.impact, private_names=False)]
        if prepared.combined:
            other = TITLES[ACCESS if candidate.kind == GUIDANCE else GUIDANCE].lower()
            lines += ["", f"## Impact once the {other} proposal has merged too"]
            lines += [f"- {line}" for line in _impact_lines(prepared.combined, private_names=False)]
    lines += [
        "", "## After merge",
        "1. An administrator approves the merged commit in the trust file of each application.",
        "2. Each application previews and applies the new lock. Nothing changes for an application until then.",
        "", "## Rollback",
        "Revert the merge commit here through a reviewed pull request. Approve the revert in each trust file and "
        "refresh the locks that already moved.",
    ]
    return "\n".join(lines) + "\n"


def _patch(name: str, before: bytes | None, after: bytes) -> str:
    """One file of a patch for `git apply`."""
    lines = difflib.unified_diff(
        (before or b"").decode().splitlines(keepends=True), after.decode().splitlines(keepends=True),
        fromfile="/dev/null" if before is None else f"a/{name}", tofile=f"b/{name}")
    return "".join(line if line.endswith("\n") else f"{line}\n\\ No newline at end of file\n" for line in lines)


def save(folder: Path, spec: dict, target, prepared: Prepared, token: str) -> int:
    candidate = next((item for item in prepared.candidates if item.token == token), None)
    if not candidate:
        raise DataError("Unknown or stale proposal. Review the latest diffs.")
    patch = "".join(_patch(name, target.files.get(name), raw) for name, raw in sorted(candidate.files.items()))
    review = body(spec, target, prepared, candidate)
    files = {f"files/{name}": raw.decode() for name, raw in candidate.files.items()}
    stored = team_candidates.Candidate("organisation", "", candidate.kind,
                                       files | {"change.patch": patch, "REVIEW.md": review}, candidate.token)
    path = team_candidates._store(folder, stored)
    print(f"Local patch ready at {path}. No branch, pull request or installation changed.")
    return 0


# -------------------------------------------------------------------- submit


def _gh(*args: str) -> str:
    program = signing.gh_program()
    if not program:
        raise TugError("Submitting needs the GitHub command-line tool gh. Use --propose for a local patch.")
    return gitrun.run_process([program, *args], action="gh", timeout=signing.GH_TIMEOUT).strip()


def _history(root: Path, address) -> Path:
    """One private record for each Organisation repository on this machine, whichever input file is used."""
    owner = {"local": True, "checkout": f"organisation:{address.host}/{address.slug}".lower(),
             "actor": f"organisation-{os.getuid()}"}
    return bootstrap.private_folder(root, owner)


def _fingerprint(target, files: dict[str, bytes]) -> str:
    """What a change adds. Other movement on main does not turn a rejected change into a new one."""
    parts = {}
    for name, raw in files.items():
        if name == layers.MANIFEST:
            before, after = json.loads(target.files[name]), json.loads(raw)
            parts[name] = {group: {key: value for key, value in after.get(group, {}).items()
                                   if before.get(group, {}).get(key) != value}
                           for group in ("categories", "requirements")}
        else:
            parts[name] = [line for line in raw.decode().splitlines() if not line.startswith("date: ")]
    return source.digest(parts)


def _records(folder: Path) -> list[dict]:
    path = folder / SUBMISSIONS
    return bootstrap.load(path)["submissions"] if path.exists() else []


def _view(record: dict) -> dict:
    data = parse_json(_gh("pr", "view", record["url"], "--json", "state,mergeCommit"))
    if not isinstance(data, dict) or data.get("state") not in ("OPEN", "CLOSED", "MERGED"):
        raise DataError("GitHub returned an unexpected pull request record.")
    return data


def _authorise(spec: dict, target, candidate: Candidate, login: str) -> None:
    if target.authority:
        if login not in target.authority["proposers"]:
            raise DataError(f"{login} is not an approved proposer of this Organisation. Nothing was sent.")
    elif candidate.kind != AUTHORITY:
        raise DataError("Agree the authority first: submit the decision authority proposal and merge it. "
                        "Nothing was sent.")
    elif login not in spec["proposers"]:
        raise DataError(f"{login} is not listed in proposers. Nothing was sent.")


def _commit(target, candidate: Candidate, branch: str, message: str) -> str:
    """Commit on a temporary worktree at the reviewed base. The checkout stays as it is."""
    work = paths.tug_home() / "work"
    work.mkdir(parents=True, exist_ok=True)
    holder = Path(tempfile.mkdtemp(dir=work, prefix="organisation-"))
    tree = holder / "layer"
    no_hooks = ("-c", "core.hooksPath=" + os.devnull)
    try:
        gitrun.git(*no_hooks, "worktree", "add", "--quiet", "--detach", str(tree), target.base, cwd=target.root)
        for name, raw in candidate.files.items():
            path = tree
            for part in Path(name).parts:
                path /= part
                if path.is_symlink():
                    raise DataError(f"Refusing to write through a symbolic link at {name}.")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
        gitrun.git("add", "--all", "--", *candidate.files, cwd=tree)
        gitrun.git(*no_hooks, "-c", "user.useConfigOnly=true", "commit", "--quiet", "-m", message, cwd=tree,
                   timeout=signing.SIGN_TIMEOUT)
        commit = gitrun.git("rev-parse", "HEAD", cwd=tree)
        gitrun.git(*no_hooks, "push", "--quiet", f"--force-with-lease=refs/heads/{branch}:", "origin",
                   f"{commit}:refs/heads/{branch}", cwd=tree, timeout=teampr.PUSH_TIMEOUT)
        return commit
    finally:
        try:
            if tree.exists():
                gitrun.git("worktree", "remove", "--force", str(tree), cwd=target.root)
            gitrun.git("worktree", "prune", cwd=target.root)
        except gitrun.GitError:
            pass
        shutil.rmtree(holder, ignore_errors=True)


def _still_published(document) -> None:
    """A decision that changed on the server since it was fetched cannot be submitted."""
    root = Path(document.selection["checkout"])
    try:
        listed = gitrun.git("ls-remote", "origin", f"refs/heads/{document.branch}", cwd=root, timeout=teampr.PUSH_TIMEOUT)
    except gitrun.GitError as error:
        raise TugError(f"Cannot check document {document.key} on the server. Nothing was sent. {error.reason}") from error
    if listed.split("\t")[0] != document.revision:
        raise DataError(f"Document {document.key} moved on the server. Fetch it and preview again. Nothing was sent.")


def _open(target, branch: str, title: str, text: str) -> str:
    """Open the pull request for a pushed branch. An empty result leaves it for the next run."""
    try:
        return teampr._open_with_gh(target.address, branch, title, text, signing.gh_program())
    except TugError as error:
        link = f"https://{target.address.host}/{target.address.slug}/compare/main...{branch}?expand=1"
        print(f"Pushed {branch}. The pull request could not be opened: {error}\n"
              f"Submit again, or open it at {link}")
        return ""


def submit(spec: dict, spec_path: Path, target, apps: list, prepared: Prepared, token: str, wanted: str) -> int:
    candidate = next((item for item in prepared.candidates if item.token == wanted), None)
    if not candidate:
        raise DataError("Unknown or stale proposal. Review the latest diffs. Nothing was sent.")
    if assessment.inventory(assessment.load_spec(spec_path))[3] != token:
        raise DataError("A source changed after the review. Preview again. Nothing was sent.")
    try:
        listed = gitrun.git("ls-remote", "origin", "refs/heads/main", cwd=target.root, timeout=teampr.PUSH_TIMEOUT)
    except gitrun.GitError as error:
        raise TugError(f"The Organisation repository could not be reached. Nothing was sent. {error.reason}") from error
    if listed.split("\t")[0] != target.base:
        raise DataError("main of the Organisation repository moved. Fetch it and preview again. Nothing was sent.")
    for finding in candidate.findings:
        if document := finding.document:
            _still_published(document)
    login = _gh("api", "user", "--jq", ".login").lower()
    _authorise(spec, target, candidate, login)

    folder = _history(target.root, target.address)
    with bootstrap.scan_lock(folder) as locked:
        if not locked:
            raise DataError("Another assessment is active.")
        records = _records(folder)
        content = _fingerprint(target, candidate.files)
        for record in records:
            if record["content"] != content:
                continue
            if not record["url"]:
                record["url"] = _open(target, record["branch"], record["title"],
                                      body(spec, target, prepared, candidate))
                if record["url"]:
                    bootstrap.save(folder / SUBMISSIONS, dict(submissions=records))
                    print(f"Proposed {record['url']} · {record['branch']}.")
                    return 0
                return 1
            state = _view(record)["state"]
            if state == "CLOSED":
                raise DataError(f"The same change was rejected at {record['url']}. Change it before you submit again.")
            if state == "MERGED" and record["base"] != target.base:
                continue  # It was merged and main has since lost it, for example through a revert.
            print(f"Already submitted: {record['url']} ({state.lower()}).")
            return 0
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        branch = f"{teampr.BRANCH_PREFIX}organisation-{candidate.kind}-{candidate.token[:8]}-{stamp}"
        title = f"Organisation {spec['organisation']}: {TITLES[candidate.kind].lower()}"
        text = body(spec, target, prepared, candidate) + f"\nProposed by @{login} with Tugboat. Nothing merges automatically.\n"
        if len(text) > teampr.MAX_BODY:
            text = text[: teampr.MAX_BODY - 100] + "\n\nShortened. The proposer holds the full assessment.\n"
        commit = _commit(target, candidate, branch, title)
        record = dict(kind=candidate.kind, content=content, branch=branch, commit=commit, base=target.base,
                      title=title, url="", proposer=login, at=stamp, files=sorted(candidate.files))
        bootstrap.save(folder / SUBMISSIONS, dict(submissions=[*records, record]))
        record["url"] = _open(target, branch, title, text)
        if not record["url"]:
            return 1
        bootstrap.save(folder / SUBMISSIONS, dict(submissions=[*records, record]))
    print(f"Proposed {record['url']} · {branch} at {commit}.")
    print("Nothing is merged, trusted or pinned. The Organisation owner reviews it in GitHub.")
    return 0


# -------------------------------------------------------------------- status


def _contains(root: Path, commit: str, pinned: str | None) -> bool | None:
    """Whether a pinned commit includes the merged one. None when this checkout cannot tell."""
    if not pinned:
        return False
    try:
        gitrun.git("cat-file", "-e", f"{pinned}^{{commit}}", cwd=root)
    except gitrun.GitError:
        return None
    try:
        gitrun.git("merge-base", "--is-ancestor", commit, pinned, cwd=root)
        return True
    except gitrun.GitError:
        return False


def _source_commit(path: Path) -> str | None:
    if not path.is_file() or path.is_symlink():
        return None
    try:
        return read_json_file(path)["sources"]["organisation"]["commit"]
    except (DataError, KeyError, TypeError):
        return None


def _version(target_root: Path, merged: str, commit: str | None) -> str:
    if not commit:
        return "none"
    words = {True: "has the change", False: "older", None: "unknown here"}
    return f"{commit[:12]} ({words[_contains(target_root, merged, commit)]})"


def _application(target_root: Path, merged: str, row: dict) -> str:
    repo = Path(row["checkout"])
    if reason := assessment.unreadable(repo):
        return f"{reason}. Trust and pin are unknown."
    trusted = _source_commit(apprepo.trust_file(repo))
    pinned = _source_commit(repo / apprepo.LOCK)
    state = (f"trusted {_version(target_root, merged, trusted)} · "
             f"pinned {_version(target_root, merged, pinned)}")
    if pinned:
        try:
            layersync.active(repo)
        except TugError as error:
            state += " · current restrictions block its pin: " + str(error).splitlines()[-1]
    return state


def status(spec: dict) -> int:
    root = Path(spec["target"])
    with gitrun.local_only():
        address = detect.remote_address(root)
    if not address:
        raise DataError("The Organisation checkout needs its GitHub origin.")
    records = _records(_history(root, address))
    if not records:
        print("No submissions to this Organisation from this machine. A saved patch is not a proposal.")
        return 0
    try:
        gitrun.git("fetch", "--quiet", "origin", "main", cwd=root, timeout=teampr.PUSH_TIMEOUT)
    except gitrun.GitError as error:
        raise TugError(f"Cannot fetch main of the Organisation repository. {error.reason}") from error
    for record in records:
        print(f"\n{TITLES[record['kind']]} · {record['url'] or record['branch']}")
        print(f"  Proposed {record['commit'][:12]} by {record['proposer']}")
        if record["url"]:
            view = _view(record)
            state, merged = view["state"], (view.get("mergeCommit") or {}).get("oid")
        else:
            merged = record["commit"]
            state = "MERGED" if _contains(root, merged, "refs/remotes/origin/main") else "OPEN"
        if state == "CLOSED":
            print("  Rejected. Nothing was merged. The layer and every pin are unchanged.")
            continue
        if state != "MERGED" or not merged or not _contains(root, merged, "refs/remotes/origin/main"):
            print("  Not merged. Nothing is trusted or pinned.")
            continue
        print(f"  Merged {merged[:12]}")
        try:
            assessment.read_layer(assessment.revision_files(root, merged), address)
            print("  Configuration check of the merged revision: passed")
        except (DataError, ValueError) as error:
            print(f"  Configuration check of the merged revision: failed. {error}")
        if record["kind"] == AUTHORITY:
            print("  It changes no guidance. Run the assessment again to apply the agreed authority.")
            continue
        for row in spec["apps"]:
            print(f"  {row['repo']} · {_application(root, merged, row)}")
    return 0
