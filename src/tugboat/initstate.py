"""Route plain interactive init using local evidence only."""

from __future__ import annotations

import os
from pathlib import Path

from tugboat import apprepo, configlock, hostfiles, initrepo, layerinit, layers, layersync
from tugboat import locksource, observed, permissions, teamcopy
from tugboat.address import parse_team_repo_address
from tugboat.errors import DataError, TugError
from tugboat.gitrun import git, local_only
from tugboat.strict_json import read_json_file
from tugboat.validate import require_object

STATE = f"{apprepo.LOCAL_FOLDER}/{teamcopy.STATE_FILE}"


def _tracked(repo: Path) -> set[str]:
    # Include staged deletions, even before the first local installation.
    head = git("rev-parse", "--revs-only", "HEAD", cwd=repo)
    tree = [f"--with-tree={head}"] if head else []
    return set(git("ls-files", "-z", *tree, "--",
                   apprepo.CONFIG, apprepo.LOCK, STATE, layersync.MANIFEST, cwd=repo).split("\0"))


def _installed(repo: Path, lock: dict) -> bool:
    # A receipt can show local drift. Only --check resolves policy and approvals again.
    receipt = repo / layersync.MANIFEST
    if not receipt.exists():
        return False
    data = require_object(read_json_file(receipt), layersync.MANIFEST)
    hosts = data.get("hosts")
    files = hostfiles.read_manifest(repo)
    if (data.get("lock") != configlock._digest(lock) or not isinstance(hosts, list) or not hosts
            or any(host not in observed.SURFACES for host in hosts)
            or hostfiles.RULES_FILE not in files or files != data.get("files")
            or permissions.read_compiled(repo) is None):
        return False
    for name, digest in files.items():
        path = repo / name
        if not hostfiles.safe_target(repo, name) or not path.is_file() or layersync.digest(path.read_bytes()) != digest:
            return False
    if not hostfiles.safe_target(repo, layersync.SETTINGS):
        raise DataError("Unsafe local hook settings path.")
    layerinit.check_hooks(repo, hosts)
    print("Local host files match the installation record for " + ", ".join(hosts) + ".")
    return True


def _layered(repo: Path) -> int:
    try:
        app = layers.read_application(repo)
    except TugError as error:
        raise DataError(f"Cannot read {apprepo.CONFIG}. {error}") from error
    print("Layered configuration. Core comes with Tugboat.")
    if app.project:
        print(f"Project {app.project.id} {app.project.version}")
    for role in ("organisation", "team"):
        address = getattr(app, role)
        if address:
            print(f"{role.title()} {address.url}")
    if not (repo / apprepo.LOCK).is_file():
        raise DataError(f"Missing {apprepo.LOCK}. Restore the reviewed lock before setup.")
    _, lock, platform, application, pins = configlock.read_lock(repo, "frozen")
    for role, commit in pins.items():
        print(f"Locked {role} revision {commit}.")
        if role == "organisation" and app.team and not app.organisation:
            parent = require_object(lock["sources"][role], role).get("identity")
            address = parse_team_repo_address(f"https://{parent}")
            print(f"Locked parent Organisation for Team — {locksource.identity(address)}. Verify it independently.")
    for role in ("team", "organisation"):
        address = getattr(app, role)
        # A Team may supply its own Organisation reference.
        if not address and role in pins and not (role == "organisation" and app.team):
            raise DataError(f"Missing enrolled {role} source. Restore {apprepo.CONFIG}.")
        if address and role not in pins:
            raise DataError(f"Missing {role} in {apprepo.LOCK}. Restore the matching lock.")
    if not pins and apprepo.enrollment(repo).exists():
        raise DataError("Missing enrolled sources. Restore the manifest and lock.")
    if configlock._inputs(repo, (app.project,) if app.project else ()) != lock.get("inputs_sha256"):
        if "organisation" in pins and app.team and not app.organisation:
            raise DataError(f"The enrolled organisation is absent from {apprepo.CONFIG}. "
                            "Restore its declaration unless the Team supplies it. Check the other Project inputs.")
        raise DataError("Project inputs differ from the lock. Check config.yaml and Project files. Run tug lock preview.")
    print("Local inputs match the lock. Tool approval and local hook trust are separate.")
    if pins and not apprepo.trust_file(repo).exists():
        raise DataError("Missing local approval. Ask the administrator to verify each repository and revision. "
                        "Request tugboat-trust.json in the Git common directory for this application and platform. "
                        "Then run tug init again.")
    configlock.check_scope(repo, lock, platform, application)
    trusted = locksource.trusted_sources(repo, platform, application, pins)
    approved_pins = []
    for role, commit in pins.items():
        source = require_object(lock["sources"][role], role)
        address = getattr(app, role)
        identity = source.get("identity")
        if address and locksource.identity(address) != identity:
            raise DataError(f"Conflicting {role} identities in the manifest and lock.")
        approved = trusted.get(identity) if isinstance(identity, str) else None
        if not approved or approved.role != role:
            raise DataError(f"Missing local approval for {role}. Ask the administrator to verify the repository and revision. "
                            "Request an updated tugboat-trust.json in the Git common directory. Then run tug init again.")
        approved_pins.append((approved, commit))
    for source in trusted.values():
        if source.role not in pins:
            raise DataError(f"Missing enrolled {source.role} source. Restore the manifest and lock. "
                            "For a newly approved source, run tug setup layers to review the change.")
    # Check all approvals before suggesting a network sync for a missing cache.
    for approved, commit in approved_pins:
        locksource.prepare(approved, online=False)
        locksource.verify_commit(approved, commit)
        print(f"Verified local {approved.role} revision {commit} for {approved.identity}.")
    if _installed(repo, lock) and (not pins or apprepo.enrollment(repo).is_file()):
        print("Run tug init --check to verify the installation and current policy.")
    else:
        print("Local setup is missing or out of date. Run tug init --resume.")
        print("This installs local tool files and hooks from the lock. Review local hook trust separately.")
        print("Then run tug init --check to verify the installation.")
    return 0


def _inspect(repo: Path) -> str:
    if apprepo.local_folder(repo).is_symlink():
        raise DataError("Unsafe .tugboat directory.")
    journal = layersync._journal(repo)
    pending = layerinit._pending(repo)
    for path in (pending, journal, repo / STATE, repo / layersync.MANIFEST, repo / apprepo.LOCK,
                 repo / apprepo.CONFIG, apprepo.trust_file(repo), apprepo.enrollment(repo),
                 journal.with_name("tugboat-migration.json")):
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise DataError(f"Unsafe setup file {path.name}.")
    if pending.exists() or journal.exists():
        if pending.exists():
            layerinit.read_pending(repo)
        if journal.exists():
            layersync._recover(repo, journal, preview=True)
        return "interrupted"
    tracked = _tracked(repo)
    if tracked.intersection({STATE, layersync.MANIFEST}):
        raise DataError("Git tracks local installation records. Resolve the conflicting setup markers.")
    for name in (apprepo.LOCK, apprepo.CONFIG):
        if name in tracked and not (repo / name).is_file():
            raise DataError(f"Missing tracked {name}. Restore it from Git before setup.")
    state = teamcopy.read_state(repo)
    if (repo / STATE).exists() and not state:
        raise DataError(f"Cannot read {STATE}. Repair the Team installation.")
    # A pre-provisioned approval permits shared setup only. Never treat a
    # missing tracked input, installation receipt or enrollment as a new app.
    if apprepo.trust_file(repo).exists() and not state and not any(path.exists() for path in (
            repo / apprepo.CONFIG, repo / apprepo.LOCK, repo / layersync.MANIFEST, teamcopy.copy_path(repo),
            apprepo.enrollment(repo), journal.with_name("tugboat-migration.json"))):
        return "provisioned"
    if apprepo.has_layered_config(repo):
        if state:
            try:
                layersync.migration_records(journal.with_name("tugboat-migration.json"))
            except (OSError, UnicodeError, DataError) as error:
                raise DataError("Conflicting Team and layered setup markers. "
                                "Check the migration backup before continuing.") from error
        return "layered"
    if state:
        address = parse_team_repo_address(state["team_repo"])
        locksource.revision(state["revision"])
        print(f"Existing Team installation for {address.slug}. Migration requires tug init --migrate.")
        return "team"
    if (repo / layersync.MANIFEST).exists() or teamcopy.copy_path(repo).exists():
        raise DataError(f"Missing installation record. Restore {apprepo.LOCK} or {STATE} for this checkout.")
    return "new"


def require_fresh(start: str | os.PathLike[str], *, allow_approval: bool = False) -> bool:
    # Recheck after interactive choices. A new lock or approval can invalidate local setup.
    with local_only():
        repo = apprepo.find_app_repo(start)
        mode = _inspect(repo)
        if mode == "provisioned":
            if allow_approval:
                return True
            raise TugError("Local approval found. Use Advanced setup to select approved shared sources.")
        if mode != "new":
            raise TugError("The checkout changed. Run tug init again to inspect the existing setup.")
        return False


def route(start: str | os.PathLike[str] = ".") -> int | None:
    with local_only():
        try:
            repo = apprepo.find_app_repo(start)
        except TugError:
            return None  # Keep the reader menu outside application checkouts.
        try:
            mode = _inspect(repo)
            if mode == "layered":
                print("To add or change guidance, run tug init --layers or tug setup layers.")
                print("To create or review guidance, run tug author.")
                return _layered(repo)
        except (OSError, UnicodeError) as error:
            raise DataError(f"Cannot inspect local setup. {error}") from error
    if mode == "interrupted":
        print("Setup was interrupted. Run tug init --resume to recheck and continue.")
        print("If approvals changed, run tug setup layers to review the revised proposal before installation.")
        return 0
    if mode == "team":
        return initrepo.run(start, initrepo.Options(), installed=True)
    return None
