"""Preview and write the files of a new Organisation, Team or Project source.

Nothing here commits, pushes, approves or connects a source. A new source stays
inactive until an administrator approves it and an application connects it.
The file that identifies a source is written last, so an interrupted write never
looks complete and a second run finishes it.
"""

from __future__ import annotations

import argparse
import difflib
import os
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path

from tugboat import apprepo, ciworkflows, detect, formats, layers, paths, profile, prompts, signing, team_repo, teamcopy
from tugboat.address import TeamRepoAddress, parse_team_repo_address
from tugboat.errors import DataError, TugError
from tugboat.gitrun import GitError, git
from tugboat.strict_json import pretty_json, read_json_file
from tugboat.validate import validate_slug
from tugboat.version import parse_version

ORGANISATION, TEAM, PROJECT = "organisation", "team", "project"
ROLES = (ORGANISATION, TEAM, PROJECT)
LAYERED, TRADITIONAL = "layered", "traditional"
FORMATS = (LAYERED, TRADITIONAL)
DEFAULT_VERSION = "1.0.0"
# Files are written under this name first. A killed run can leave one behind.
_TEMPORARY = ".tug-new-"
TEAM_WARNING = ("No Team setup was found on this machine. If this application uses a Tugboat Team repository, "
                "stop: once committed, this file changes how every checkout behaves. Migrate instead.")

FORMAT_NOTES = {
    LAYERED: "Locked guidance for applications, with an optional parent Organisation. "
             "No signed task records, claims, handover or shared approvals.",
    TRADITIONAL: "The existing Team workflow with signed task records, claims, handover and shared approvals. "
                 "One Team for each application and no parent Organisation.",
}

# Files a fresh GitHub clone can already hold. Tugboat never changes them.
_CLONE_FILES = frozenset({".git", ".gitignore", ".gitattributes", "LICENSE", "LICENSE.md", "README.md"})

_FOLDERS = {
    "rules": """# Rules

Add one rule in each `.md` file. Name the file after its ID, for example `GEN-001.md`.
This README is not loaded. The example below stays inactive until you copy it into its own file.

```markdown
---
id: GEN-001
title: Keep changes reviewable
scope: general
mode: advisory
status: example
---
State the rule, when it applies and why.
```

Scopes are `common`, `ios`, `android` and `general`. Their ID prefixes are `COM`, `IOS`, `AND` and `GEN`.
Change `status` to `adopted` only after your team agrees the rule.
""",
    "knowledge": """# Knowledge

Add notes about shared code or product behaviour. This README is not loaded.

```markdown
---
title: Cart totals
owner: github-account
repo: owner/application
paths:
  - Sources/Cart/**
last_verified: 2026-01-01
---
Describe what you verified and where.
```
""",
    "decisions": """# Decisions

Add one accepted decision in each `.md` file, with a file name that starts with its ID.
This README is not loaded. See the Tugboat team repository contract for the fields.
""",
    "agents": """# Agents

Add one specialist definition in each `.md` file, named after the agent. This README is not loaded.
A definition cannot grant tools or permissions that the application has not approved.
""",
    "skills": """# Skills

Add each skill as `<name>/SKILL.md`. This README is not loaded.

```markdown
---
name: release-notes
description: Draft release notes from merged changes.
---
State the steps.
```
""",
}


@dataclass(frozen=True)
class Request:
    role: str
    folder: Path
    id: str | None = None
    version: str | None = None
    parent: str | None = None
    format: str | None = None


@dataclass(frozen=True)
class Proposal:
    """What a run would do. `status` is create, current or differs."""

    role: str
    folder: Path
    format: str
    status: str
    files: tuple[tuple[str, bytes], ...] = ()
    kept: tuple[str, ...] = ()
    diff: str = ""
    parent: TeamRepoAddress | None = None
    stale: tuple[str, ...] = ()
    warning: str = ""


def _leftovers(folder: Path, names) -> tuple[str, ...]:
    """Temporary files of an interrupted run, in the folders Tugboat writes."""
    found = []
    for parent in sorted({Path(name).parent for name in names}):
        base = folder / parent
        if base.is_dir() and not base.is_symlink():
            found += [(parent / path.name).as_posix() for path in sorted(base.glob(_TEMPORARY + "*"))
                      if path.is_file() and not path.is_symlink()]
    return tuple(found)


def _parent(value: str, folder: Path) -> TeamRepoAddress:
    """An address, or a local clone of the Organisation that can be checked offline."""
    local = Path(value).expanduser()
    if not local.is_dir():
        return parse_team_repo_address(value)
    local = local.resolve()
    if local == folder:
        raise DataError("A Team cannot be its own parent Organisation.")
    if existing_format(local, ORGANISATION) != LAYERED:
        raise DataError(f"{local} is not an Organisation layer.")
    source, _ = _read_shared(local, ORGANISATION)
    address = detect.remote_address(local)
    if not address:
        raise DataError(f"{local} has no GitHub origin, so {source.id} has no address to declare.")
    return address


def _team_evidence(repo: Path) -> str | None:
    """Why this application appears to use a traditional Team. A fresh clone has no state of its own."""
    listed = git("worktree", "list", "--porcelain", cwd=repo).splitlines()
    checkouts = [repo] + [Path(line.removeprefix("worktree ")) for line in listed if line.startswith("worktree ")]
    if any(teamcopy.read_state(checkout) for checkout in checkouts):
        return "A checkout of this repository has a Team installation."
    if any((repo / feature.caller).exists() for feature in ciworkflows.FEATURES.values()):
        return "This application holds a Tugboat Team CI workflow."
    remote = detect.remote_address(repo)
    for path in sorted((paths.tug_home() / "team-repos").glob("*/*/*/" + team_repo.PROFILE)) if remote else ():
        try:
            listed_here = profile.find_repo(formats.validate_profile(read_json_file(path)), remote.slug)
        except DataError:
            continue
        if listed_here:
            return f"The Team repository {path.parent.parent.name}/{path.parent.name} lists this application."
    return None


def refuse_lock_over_team(repo: Path) -> None:
    """A lock without the Team would replace the Team setup and drop its protections."""
    if os.path.lexists(repo / apprepo.LOCK):
        return
    if apprepo.has_layered_config(repo) and layers.read_application(repo).team:
        return  # The documented manual opt-in: the lock keeps the Team as a source.
    if evidence := _team_evidence(repo):
        raise DataError(f"{evidence} A lock without that Team would replace its setup and protections. Nothing was "
                        "changed. Run tug init, then review tug init --migrate --preview.")


def _folder(path: Path) -> Path:
    """Resolve the parents. The folder itself must not redirect writes elsewhere."""
    path = Path(os.path.abspath(path.expanduser()))
    if path.is_symlink():
        raise DataError(f"{path} is a symbolic link. Choose the real folder.")
    path = path.resolve()
    if path.exists() and not path.is_dir():
        raise DataError(f"{path} is not a folder.")
    return path


def _destination(folder: Path, name: str) -> Path:
    path = folder
    parts = Path(name).parts
    for index, part in enumerate(parts):
        path = path / part
        if path.is_symlink():
            raise DataError(f"{path} is a symbolic link. Nothing was written.")
        if path.exists() and (path.is_dir() == (index == len(parts) - 1)):
            raise DataError(f"{path} has the wrong file type. Nothing was written.")
    return path


def _diff(name: str, current: str, proposed: str) -> str:
    return "".join(difflib.unified_diff(
        current.splitlines(keepends=True), proposed.splitlines(keepends=True),
        fromfile=f"current/{name}", tofile=f"proposed/{name}"))


def _read_shared(folder: Path, role: str):
    """Validate with the same reader that applications use."""
    # The address only names traditional sources. These files are not connected yet.
    draft = parse_team_repo_address("https://github.com/local/draft")
    source, parent = layers._shared(folder, draft, layers.Role(role))
    source.read((layers.core(),))
    return source, parent


def identifier(value: str) -> str:
    validate_slug(value, "identifier")
    if value == "core":
        raise DataError("core is reserved for Tugboat Core")
    return value


def _outside_other_repositories(folder: Path) -> None:
    for parent in folder.parents:
        if parent != Path.home() and (parent / ".git").exists():
            raise DataError(f"{folder} is inside the repository {parent}. "
                            "Choose an empty folder or fresh clone of its own.")


def existing_format(folder: Path, role: str) -> str | None:
    """The format already in a shared folder. Refuse a folder that has another role."""
    if (folder / apprepo.CONFIG).exists() or (folder / apprepo.LOCK).exists():
        raise DataError(f"{folder} is an application. A shared source needs its own repository.")
    manifest = folder / layers.MANIFEST
    marker = folder / team_repo.MARKER
    if manifest.is_symlink() or marker.is_symlink():
        raise DataError(f"{folder} holds a symbolic link instead of a configuration file.")
    if manifest.exists() and marker.exists():
        raise DataError(f"{folder} holds both {layers.MANIFEST} and {team_repo.MARKER}. Keep one format.")
    if marker.exists():
        if role != TEAM:
            raise DataError(f"{folder} is already a traditional Team repository.")
        return TRADITIONAL
    return LAYERED if manifest.exists() else None


def _existing_layer(request: Request, folder: Path, parent: TeamRepoAddress | None) -> Proposal:
    data = layers._document(
        folder / layers.MANIFEST, "tug.layer/1", {"id", "role", "version"},
        {"categories", "commands", "requirements", "organisation"})
    if data["role"] != request.role:
        raise DataError(f"{folder} already holds the {data['role']} layer {data['id']}. "
                        "Choose another folder for a different role.")
    _, declared = _read_shared(folder, request.role)
    proposed = dict(data)
    if request.id:
        proposed["id"] = request.id
    if request.version:
        proposed["version"] = request.version
    if parent and (not declared or layers._identity(declared) != layers._identity(parent)):
        proposed["organisation"] = parent.url
    if proposed == data:
        return Proposal(request.role, folder, LAYERED, "current", parent=declared)
    return Proposal(request.role, folder, LAYERED, "differs", parent=declared,
                    diff=_diff(layers.MANIFEST, pretty_json(data), pretty_json(proposed)))


def _entries(folder: Path):
    """Walk lazily so that a wrong, large folder is refused at its first other file."""
    def fail(error):
        raise error

    for current, folders, files in os.walk(folder, onerror=fail):
        if Path(current) == folder:
            folders[:] = [name for name in folders if name != ".git"]
            files = [name for name in files if name != ".git"]
        folders.sort()
        for name in sorted([*folders, *files]):
            yield Path(current) / name


def _new_folder(folder: Path, files: list[tuple[str, bytes]]) -> tuple[list[tuple[str, bytes]], list[str]]:
    """Allow a fresh clone or the leftovers of an interrupted run. Keep every existing file."""
    missing, kept = [], []
    planned = dict(files)
    for path in _entries(folder) if folder.is_dir() else ():
        name = path.relative_to(folder).as_posix()
        if not path.is_symlink():
            if path.is_file() and path.name.startswith(_TEMPORARY):
                continue
            if path.is_dir():
                if any(other.startswith(name + "/") for other in planned):
                    continue
            elif name in _CLONE_FILES or (name in planned and path.read_bytes() == planned[name]):
                continue
        raise DataError(f"{folder} is not empty (found {name}). Choose an empty folder or fresh clone.")
    for name, raw in files:
        path = _destination(folder, name)
        if not path.exists():
            missing.append((name, raw))
        elif path.read_bytes() != raw:
            kept.append(name)
    return missing, kept


def _layer_files(request: Request, parent: TeamRepoAddress | None) -> list[tuple[str, bytes]]:
    manifest = {"schema": "tug.layer/1", "id": request.id, "role": request.role,
                "version": request.version or DEFAULT_VERSION}
    if parent:
        manifest["organisation"] = parent.url
    title = "Organisation" if request.role == ORGANISATION else "Team"
    readme = (f"# {title} guidance: {request.id}\n\n"
              f"`{layers.MANIFEST}` identifies this source. Each folder explains its format.\n"
              "Change guidance through a reviewed pull request. An application uses a commit only after\n"
              "an administrator approves it and the application connects it.\n")
    files = [("README.md", readme.encode())]
    files += [(f"{folder}/README.md", text.encode()) for folder, text in _FOLDERS.items()]
    return files + [(layers.MANIFEST, pretty_json(manifest).encode())]


def _plan_shared(request: Request) -> Proposal:
    folder = _folder(request.folder)
    _outside_other_repositories(folder)
    found = existing_format(folder, request.role) if folder.is_dir() else None
    form = request.format or found or (LAYERED if request.role == ORGANISATION else None)
    if form not in FORMATS:
        raise DataError("Choose --format layered or --format traditional for a Team.")
    if request.role == ORGANISATION and form != LAYERED:
        raise DataError("An Organisation is always a layered source.")
    if found and found != form:
        raise DataError(f"{folder} already uses the {found} format. Tugboat does not convert it.")
    parent = _parent(request.parent, folder) if request.parent else None
    if parent and (request.role != TEAM or form != LAYERED):
        raise DataError("Only a layered Team can declare a parent Organisation.")
    own = detect.remote_address(folder) if (folder / ".git").exists() else None
    if parent and own and layers._identity(parent) == layers._identity(own):
        raise DataError("A Team cannot be its own parent Organisation.")

    if form == TRADITIONAL:
        if request.id or request.version:
            raise DataError("A traditional Team has no identifier or version. Omit --id and --version.")
        if found:
            report = team_repo.check_team_repo(folder)
            if report.errors:
                problem = report.errors[0]
                raise DataError(f"{folder / problem.path}: {problem.message}")
            return Proposal(request.role, folder, form, "current", stale=_leftovers(folder, [team_repo.MARKER]))
        starter = team_repo.starter_layout()
        files = [(name, text.encode()) for name, text in starter.items() if name != team_repo.MARKER]
        files.append((team_repo.MARKER, starter[team_repo.MARKER].encode()))
    else:
        if found:
            existing = _existing_layer(request, folder, parent)
            return replace(existing, stale=_leftovers(folder, [layers.MANIFEST]))
        if not request.id:
            raise DataError("Choose an identifier with --id.")
        files = _layer_files(request, parent)
    missing, kept = _new_folder(folder, files)
    return Proposal(request.role, folder, form, "create", tuple(missing), tuple(kept), parent=parent,
                    stale=_leftovers(folder, [name for name, _ in files]))


def _plan_project(request: Request) -> Proposal:
    repo = apprepo.find_app_repo(_folder(request.folder))
    if (repo / layers.MANIFEST).exists():
        raise DataError(f"{repo} is a shared layer. Project guidance stays inside its application.")
    if request.parent or request.format:
        raise DataError("A Project has no parent or format option.")
    if apprepo.local_folder(repo).is_symlink():
        raise DataError("Unsafe application folder.")
    layered = apprepo.has_layered_config(repo)
    evidence = None if layered else _team_evidence(repo)
    if evidence:
        raise DataError(f"{evidence} A Project file would stop the existing Team setup. "
                        "Run tug init, then review tug init --migrate --preview.")
    written = (apprepo.CONFIG, f"{apprepo.PROJECT}/README.md")
    config = _destination(repo, apprepo.CONFIG)
    if config.exists():
        data = layers._document(config, "tug.config/1", set(), {"organisation", "team", "project"})
        application = layers.read_application(repo)
        proposed = dict(data)
        if application.project:
            project = dict(data["project"])
            if request.id:
                project["id"] = request.id
            if request.version:
                project["version"] = request.version
        else:
            if not request.id:
                raise DataError("Choose an identifier with --id.")
            project = {"id": request.id, "version": request.version or DEFAULT_VERSION}
        proposed["project"] = project
        if proposed == data:
            return Proposal(PROJECT, repo, LAYERED, "current", stale=_leftovers(repo, written))
        return Proposal(PROJECT, repo, LAYERED, "differs",
                        diff=_diff(apprepo.CONFIG, config.read_text(encoding="utf-8"), pretty_json(proposed)))
    if not request.id:
        raise DataError("Choose an identifier with --id.")
    data = {"schema": "tug.config/1",
            "project": {"id": request.id, "version": request.version or DEFAULT_VERSION}}
    readme = ("# Project guidance\n\nKeep guidance for this application here. "
              "Add rules/, knowledge/, decisions/, agents/ or skills/ only when you need them.\n"
              "This README is not loaded.\n")
    files, kept = [], []
    for name, raw in ((f"{apprepo.PROJECT}/README.md", readme.encode()),
                      (apprepo.CONFIG, pretty_json(data).encode())):
        path = _destination(repo, name)
        if not path.exists():
            files.append((name, raw))
        elif path.read_bytes() != raw:
            kept.append(name)
    return Proposal(PROJECT, repo, LAYERED, "create", tuple(files), tuple(kept),
                    stale=_leftovers(repo, written), warning="" if layered else TEAM_WARNING)


def plan(request: Request) -> Proposal:
    """Read the destination and describe the change. Never writes."""
    if request.role not in ROLES:
        raise DataError("Choose organisation, team or project. Tugboat Core is read-only.")
    if request.id:
        identifier(request.id)
    if request.version:
        parse_version(request.version)
    try:
        proposal = _plan_project(request) if request.role == PROJECT else _plan_shared(request)
        if proposal.status == "create":
            _validate(proposal)
    except (OSError, UnicodeError) as error:
        raise TugError(f"Cannot read the destination. {error}") from error
    return proposal


def _validate(proposal: Proposal) -> None:
    """Read the planned files in a scratch folder before the destination changes."""
    with tempfile.TemporaryDirectory(prefix="tug-layer-") as scratch:
        root = Path(scratch).resolve()
        if proposal.role == PROJECT:
            existing = proposal.folder / apprepo.PROJECT
            for path in sorted(existing.rglob("*.md")) if existing.is_dir() else ():
                copy = root / path.relative_to(proposal.folder)
                copy.parent.mkdir(parents=True, exist_ok=True)
                copy.write_bytes(path.read_bytes())
        for name, raw in proposal.files:
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_bytes(raw)
        if proposal.role == PROJECT:
            layers.read_application(root)
        elif proposal.format == TRADITIONAL:
            report = team_repo.check_team_repo(root)
            if report.errors:
                raise DataError(f"{report.errors[0].path}: {report.errors[0].message}")
        else:
            _read_shared(root, proposal.role)


def apply(proposal: Proposal) -> None:
    """Create the missing files without replacing any. Remove them again if a write fails."""
    created: list[Path] = []

    def folders(path: Path) -> None:
        if not path.exists():
            folders(path.parent)
            path.mkdir()
            created.append(path)

    try:
        for name in proposal.stale:
            (proposal.folder / name).unlink(missing_ok=True)
        folders(proposal.folder)
        for name, raw in proposal.files:
            destination = _destination(proposal.folder, name)
            folders(destination.parent)
            handle, temporary = tempfile.mkstemp(dir=destination.parent, prefix=_TEMPORARY)
            try:
                with os.fdopen(handle, "wb") as stream:
                    stream.write(raw)
                os.chmod(temporary, 0o644)
                # A link fails when the file appeared after the preview.
                os.link(temporary, destination)
                created.append(destination)
            finally:
                os.unlink(temporary)
    except BaseException as error:
        for path in reversed(created):
            try:
                path.rmdir() if path.is_dir() else path.unlink()
            except OSError:
                pass
        if isinstance(error, OSError):
            raise TugError(f"Cannot write the files. Removed the partial write. {error}") from error
        raise


# ------------------------------------------------------------------- command


def configure(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", metavar="ACTION", required=True)
    project = actions.add_parser("project", help="preview selected findings and their Project lock update",
                                 allow_abbrev=False)
    project.add_argument("--findings", type=Path, required=True, help="private tug.findings/1 JSON file")
    project.add_argument("--select", action="append", required=True, metavar="KEY", help="repeat for each finding")
    mode = project.add_mutually_exclusive_group()
    mode.add_argument("--preview", action="store_true", help="show the exact changes (default)")
    mode.add_argument("--confirm-lock", metavar="SHA256", help="apply only the matching preview, including its lock")
    new = actions.add_parser(
        "new",
        help="preview and create an Organisation, Team or Project source",
        description="Preview the files of a new source, then create them after you confirm. "
        "Nothing is committed, pushed, approved or connected. Existing files are never replaced.",
    )
    new.add_argument("role", nargs="?", choices=ROLES, help="the source to create. Asked for in a terminal.")
    new.add_argument("folder", nargs="?", help="an empty folder or fresh clone. For a Project, the application (default: .).")
    new.add_argument("--id", help="lowercase identifier, for example shop")
    new.add_argument("--version", help=f"layer version (default: {DEFAULT_VERSION})")
    new.add_argument("--format", choices=FORMATS, help="Team only. layered: locked guidance. traditional: signed Team services.")
    new.add_argument("--parent", metavar="ADDRESS", help="parent Organisation of a layered Team: its address, or a local clone to check it")
    new.add_argument("--github", metavar="OWNER/NAME", help="create or use this GitHub repository and clone it into the folder. Needs a terminal.")
    new.add_argument("--visibility", choices=("private", "internal", "public"), help="visibility of a new GitHub repository")
    new.add_argument("--preview", action="store_true", help="show the files without writing or contacting GitHub")
    new.add_argument("--yes", action="store_true", help="write the local files without a question, including past a Project warning. Never confirms a GitHub change.")


def _valid(check):
    def answer(value):
        check(value)
    return answer


def _request(args: argparse.Namespace) -> Request:
    """Complete missing choices in a terminal. Without one, plan() names what is missing."""
    ask = prompts.interactive() and not args.yes
    role = args.role
    if not role:
        if not ask:
            raise TugError("Name the source: organisation, team or project.")
        role = prompts.one("Which source do you want to create?", [
            (ORGANISATION, "Organisation — standards shared across teams"),
            (TEAM, "Team — knowledge shared across one product"),
            (PROJECT, "Project — guidance kept in this application"),
        ])
    folder = args.folder or ("." if role == PROJECT else None)
    if not folder:
        if not ask:
            raise TugError("Name an empty folder or fresh clone.")
        folder = prompts.text("Empty folder or fresh clone")
    name, version, parent, form = args.id, args.version, args.parent, args.format
    if ask:
        path = Path(folder).expanduser()
        if role == PROJECT:
            repo = apprepo.find_app_repo(path)
            exists = (repo / apprepo.CONFIG).exists() and layers.read_application(repo).project
        else:
            exists = path.is_dir() and existing_format(_folder(path), role)
        if not exists:
            if role == TEAM and not form:
                form = prompts.one("Which Team format?", [(value, f"{value} — {FORMAT_NOTES[value]}") for value in FORMATS])
            if form != TRADITIONAL:
                name = name or prompts.text("Identifier, for example shop", check=_valid(identifier))
                version = version or prompts.text("Version", default=DEFAULT_VERSION, check=_valid(parse_version))
            if role == TEAM and form == LAYERED and not parent:
                answer = prompts.text("Parent Organisation address or local clone, or none", default="none",
                                      check=_valid(lambda value: value == "none" or _parent(value, _folder(path))))
                parent = None if answer == "none" else answer
    return Request(role, Path(folder), name, version, parent, form)


def show(proposal: Proposal) -> None:
    title = {ORGANISATION: "Organisation", TEAM: "Team", PROJECT: "Project"}[proposal.role]
    print(f"{title} source in {proposal.folder}")
    if proposal.role == TEAM:
        print(f"Format {proposal.format}. {FORMAT_NOTES[proposal.format]}")
    if proposal.parent:
        print(f"Parent Organisation {proposal.parent.url}. It needs its own approval.")
    for name in proposal.stale:
        print(f"Remove leftover {name}")
    for name in proposal.kept:
        print(f"Keep existing {name}")
    for name, _ in proposal.files:
        print(f"Create {name}")
    if proposal.warning:
        print(proposal.warning)


def next_steps(proposal: Proposal) -> None:
    if proposal.role == PROJECT:
        print(f"Review — {apprepo.CONFIG} and {apprepo.PROJECT}/.\n"
              "Preview — tug init --layered --preview. Install with tug init --layered --yes.\n"
              "Commit — the configuration, lock and Project guidance with your application.\n"
              "Approve and connect — a Project needs no approval. Add shared sources with tug setup layers.")
        return
    origin = detect.remote_address(proposal.folder) if (proposal.folder / ".git").exists() else None
    url = origin.url if origin else "https://github.com/OWNER/NAME"
    print("Review — every file, and add only guidance your group has agreed.")
    print("Commit — commit and push the files yourself, then protect the branch with required review.")
    if proposal.format == TRADITIONAL:
        print(f"Check — tug team check {proposal.folder}\n"
              "Connect — run tug init in an application and give it this repository address.")
        return
    print("Approve — an administrator records the reviewed commit in the application's tugboat-trust.json"
          + (", with the parent Organisation." if proposal.parent else "."))
    option = "--organisation" if proposal.role == ORGANISATION else "--layered --team-repo"
    print(f"Connect — tug init {option} {url} --preview in the application.")
    print("This source stays inactive until approval and connection.")


def _gh(*args: str, timeout: float = signing.GH_TIMEOUT) -> str:
    program = signing.gh_program()
    if not program:
        raise TugError("GitHub CLI is not installed. Prepare a local folder without --github.")
    return signing.run_process([program, *args], action="gh", timeout=timeout)


def _visibility(slug: str) -> str | None:
    """None only when GitHub says the repository does not exist or is not visible."""
    try:
        return _gh("api", f"repos/{slug}", "--jq", ".visibility").strip()
    except GitError as error:
        if "HTTP 404" in str(error):
            return None
        raise


def _github(args: argparse.Namespace, request: Request) -> Request | None:
    """Create or reuse the repository after an explicit answer, then clone it. Never pushes."""
    address = parse_team_repo_address(f"https://github.com/{args.github}")
    slug = address.slug
    if slug != args.github:
        raise DataError("Name the GitHub repository as OWNER/NAME.")
    if request.role == PROJECT:
        raise DataError("A Project stays inside its application. Omit --github.")
    if request.parent and layers._identity(parse_team_repo_address(request.parent)) == layers._identity(address):
        raise DataError("A Team cannot be its own parent Organisation.")
    folder = _folder(request.folder)
    cloned = (folder / ".git").exists()
    if cloned:
        origin = detect.remote_address(folder)
        if not origin or layers._identity(origin) != layers._identity(address):
            raise DataError(f"{folder} is not a clone of {slug}. Choose another folder.")
    elif folder.exists() and any(folder.iterdir()):
        raise DataError(f"{folder} is not empty and is not a clone of {slug}.")
    previewed = plan(request)
    if previewed.status == "differs":
        # The clone disagrees with the request. Report that before any GitHub change.
        return request
    show(previewed)
    print(f"GitHub owner {address.owner}, repository {address.name}, destination {folder}.")
    if args.preview:
        print("Preview only. GitHub was not contacted and nothing was written.")
        return None
    if not prompts.interactive():
        raise TugError("Run this command in a terminal to confirm the GitHub repository. Nothing was changed.")
    found = _visibility(slug)
    visibility = args.visibility
    if found:
        if visibility and visibility != found:
            raise TugError(f"{slug} exists and is {found}. Tugboat does not change repository settings.")
        question = f"Use the existing {found} repository {slug} and prepare {folder}?"
    else:
        visibility = visibility or prompts.one("Who can see the new repository?", [
            ("private", "private"), ("internal", "internal — your enterprise"), ("public", "public — everyone")],
            default="private")
        question = f"Create the {visibility} repository {slug} on GitHub and prepare {folder}?"
    if not prompts.confirm(question):
        print("Cancelled. Nothing was changed.")
        return None
    if not found:
        _gh("repo", "create", slug, f"--{visibility}")
        print(f"Created {slug} on GitHub.")
    if not cloned:
        try:
            _gh("repo", "clone", slug, str(folder), timeout=120.0)
        except GitError as error:
            raise TugError(f"{slug} exists on GitHub but the clone failed. Run the same command again. {error}") from error
    # A clone can hold content that the first preview could not see.
    current = plan(request)
    if current.status == "create" and (current.files, current.kept) != (previewed.files, previewed.kept):
        show(current)
        if not prompts.confirm("The repository already holds some files. Write the files listed above?"):
            print("Cancelled. No files were written.")
            return None
    args.yes = True
    return request


def run(args: argparse.Namespace) -> int:
    if args.action == "project":
        from tugboat import projectfindings
        return projectfindings.run(apprepo.find_app_repo("."), args)
    request = _request(args)
    if args.visibility and not args.github:
        raise TugError("--visibility needs --github.")
    if args.github:
        request = _github(args, request)
        if request is None:
            return 0
    proposal = plan(request)
    show(proposal)
    if proposal.status == "differs":
        print(proposal.diff, end="")
        print("Nothing was changed. Tugboat does not replace existing configuration. "
              "Apply the changes you agree with and review them.")
        return 1
    if proposal.status == "current" and not proposal.stale:
        print("Already prepared. Nothing to change.")
        next_steps(proposal)
        return 0
    if args.preview:
        print("Preview only. Nothing was written.")
        return 0
    if not args.yes:
        if not prompts.interactive():
            raise TugError("Review the preview. Repeat with --yes to write these files.")
        question = "This application uses no Team repository. " if proposal.warning else ""
        if not prompts.confirm(question + "Write these files?"):
            print("Cancelled. Nothing was written.")
            return 0
    if plan(request) != proposal:
        raise TugError("The destination changed after the preview. Nothing was written. Review it again.")
    apply(proposal)
    print(f"Wrote {len(proposal.files)} files.")
    next_steps(proposal)
    return 0
