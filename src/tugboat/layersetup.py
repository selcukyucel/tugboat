"""Review an existing installation offline, then delegate approved edits to init."""

from pathlib import Path
from tempfile import TemporaryDirectory

from tugboat import apprepo, cli, configlock, guided, initstate, layerinit, layers, layersync
from tugboat import locksource, permissions, prompts, readiness
from tugboat.address import parse_team_repo_address
from tugboat.configexplain import safe_text
from tugboat.errors import DataError, TugError
from tugboat.gitrun import local_only
from tugboat.strict_json import read_json_file
from tugboat.validate import require_object

SHARED = {"team": "Share product knowledge across repositories",
          "organisation": "Apply organisation standards"}
CAPABILITIES = {"project": "application-specific commands and guidance",
                "team": "shared product knowledge, decisions and workflows",
                "organisation": "shared standards and policy controls"}
KEEP = ("keep", "Keep the current setup")


def _changes(label, before, after):
    for entry in sorted(after - before):
        print(f"Gain {label} — {safe_text(entry)}")
    for entry in sorted(before - after):
        print(f"Lose {label} — {safe_text(entry)}")


def _protected(compiled):
    return {p.pattern for p in compiled.protected if p.source == permissions.TEAM} if compiled else set()


def _definitions(previous, current):
    before = require_object(previous.get("resolved", {}), "previous guidance")
    after = current["resolved"]
    for key in sorted(before.keys() | after.keys()):
        if before.get(key) == after.get(key):
            continue
        action = "Remove" if key not in after else "Add" if key not in before else "Change"
        label = "knowledge" if key.startswith("knowledge:") else safe_text(key)
        print(f"{action} guidance — {label}")


def impact(repo, previous, result, plan):
    """Describe the same resolved candidate and host plan the installer will apply."""
    print("Guidance and permissions after this change")
    print(f"Application — {result.document['repo'] or 'local checkout'} ({result.document['platform']})")
    _definitions(previous, result.document)
    for role, source in result.document["sources"].items():
        print(f"Pin {role} — {source['identity']} at {source['commit']}")
    before = set(previous.get("sources", {}))
    for role in sorted(before | result.document["sources"].keys()):
        old = require_object(previous.get("sources", {}).get(role, {}).get("permissions", {}), "previous policies")
        new = result.document["sources"].get(role, {}).get("permissions", {})
        for path in sorted(old.keys() | new.keys()):
            if old.get(path) != new.get(path):
                print(f"Review {role} policy — {safe_text(path)}")
    if layers.read_application(repo).project:
        before.add("project")
    after = set(result.snapshot.roles) - {"core"}
    _changes("guidance", before, after)
    for role in sorted(before ^ after):
        print(f"{'Enable' if role in after else 'Remove'} {CAPABILITIES[role]}.")
    receipt = repo / layersync.MANIFEST
    if receipt.exists():
        hosts = require_object(read_json_file(receipt), "installation").get("hosts")
        if isinstance(hosts, list) and all(isinstance(host, str) for host in hosts):
            _changes("tool approval", set(hosts), set(plan.hosts))
    _changes("protected path", _protected(permissions.read_compiled(repo)), _protected(plan.compiled))
    print("Layered setup does not provide signed review runs or automatic task checkpoints.")
    print("Local task history stays local. Signed records and personal tool trust stay unchanged.")
    print("A Team source supplies guidance. Publishing still needs Team services, permission and a trusted signer.")


def _requires_parent(source, commit, address):
    """Inspect the pinned Team, even when the Organisation approval has changed."""
    with TemporaryDirectory() as folder:
        root = Path(folder) / "team"
        locksource.materialize(source, commit, root)
        _, parent = layers._shared(root, address, layers.Role.TEAM)
        return parent is not None


def _inspect(repo, actions):
    _, lock, platform, application, pins = configlock.read_lock(repo, "frozen")
    app = layers.read_application(repo)
    print(f"Core — active, required for built-in guidance. Version {lock['core']} matches this installation.")
    if configlock._inputs(repo, (app.project,) if app.project else ()) == lock.get("inputs_sha256"):
        print("Local inputs match the lock.")
    else:
        print("Local inputs differ from the lock. Review the changes with tug lock preview.")
    if app.project:
        print(f"Project — active, {app.project.id} {app.project.version}.")
    else:
        print("Project — optional guidance in this repository.")
        actions.append(("project", "Add Project guidance for this application"))
    try:
        approved = locksource.trusted_sources(repo, platform, application, pins)
    except TugError as error:
        print(f"Approval unverified — {error}")
        approved = {}
    parent_required = False
    for role, description in SHARED.items():
        address = getattr(app, role)
        if role in pins:
            source = lock["sources"][role]
            identity = source.get("identity")
            if not isinstance(identity, str):
                raise DataError("Restore the reviewed source identity in the lock.")
            print(f"{role.title()} — active in the lock, pinned {safe_text(identity)} at {pins[role]}.")
            trusted = approved.get(identity)
            if trusted and trusted.role == role:
                try:
                    locksource.prepare(trusted, online=False)
                    if role == "team" and app.team and "organisation" in pins:
                        parent_required = _requires_parent(trusted, pins[role], app.team)
                    else:
                        locksource.verify_commit(trusted, pins[role])
                    print(f"Verified local {role} revision. Current approved revision {trusted.current}.")
                except TugError as error:
                    print(f"{role.title()} revision unverified — {error}")
            else:
                print(f"{role.title()} revision unverified. No matching local approval.")
            if role == "organisation" and app.team and (parent_required or not address):
                print("Organisation is required through Team. Review the parent before changing Team.")
                continue
            if address:
                actions.append(("detach-" + role, f"Detach {role.title()} after an approved release"))
        else:
            print(f"{role.title()} — optional. {description}.")
        if address or role not in pins:
            actions.append((role, "Change " + role.title() if role in pins else description))
    if pins:
        print("Shared sources stay required by the application lock until the administrator releases them.")
        actions.append(("refresh", "Review updated approvals and pinned revisions"))
    if layersync._journal(repo).with_name("tugboat-migration.json").exists():
        actions.append(("rollback", "Restore the previous Team installation after release of all sources"))
    try:
        return layerinit.check(repo)
    except TugError as error:
        print(f"Verification incomplete — {error}")
        print("Check tugboat-trust.json with the administrator. Review changed sources before resuming.")
        return 1


def _arguments(repo, action):
    command = ["init", "--layered"]
    if action == "project":
        name = prompts.text("Project identifier, for example shop", check=guided.project_identifier)
        command.extend(["--project", name])
    elif action in SHARED:
        trust = apprepo.trust_file(repo)
        data = require_object(read_json_file(trust), "trust") if trust.exists() else {}
        sources = require_object(data.get("sources", {}), "approved sources")
        if action not in sources:
            raise TugError(f"Ask the administrator to approve the {action.title()} repository and commit "
                           "in tugboat-trust.json. Then run tug setup layers again.")
        _, _, _, _, pins = configlock.read_lock(repo, "frozen")
        selected = {action} | ((sources.keys() & SHARED.keys()) - pins.keys())
        if len(selected) > 1:
            print("The approval file lists both sources. Review Team and Organisation together before installation.")
        for role in sorted(selected):
            address = parse_team_repo_address(require_object(sources[role], role).get("url"))
            command.extend(["--team-repo" if role == "team" else "--organisation", address.url])
    elif action.startswith("detach-"):
        command.extend(["--detach", action.removeprefix("detach-")])
    elif action == "migrate":
        command.append("--migrate")
    elif action in ("rollback", "resume"):
        command = ["init", "--" + action]
    elif action != "refresh":
        raise TugError("Unknown setup choice.")
    return cli.build_parser().parse_args(command)


def _review(repo, mode, actions):
    if mode == "layered":
        return _inspect(repo, actions)
    if mode == "team":
        print("Existing Team workflow. Migration is optional and keeps the project identity and signed records.")
        print("First ask the administrator to approve the installed Team revision in tugboat-trust.json.")
        print("Rollback needs an approved release of all shared sources.")
        actions.append(("migrate", "Preview migration to locked guidance sources"))
        return readiness.run(repo, None, "developer", None, resume=False)
    if mode == "interrupted":
        print("Setup was interrupted. Run tug init --resume to recover the confirmed change.")
        actions.append(("resume", "Resume the previously confirmed change"))
        if layerinit._pending(repo).exists():
            actions.append(("restart", "Discard the unfinished proposal and choose sources again"))
        return 1
    raise TugError("No installation found. Run tug init in the application checkout first.")


def run(start=".", *, check=False):
    try:
        with local_only():
            repo = apprepo.find_app_repo(start)
            mode = initstate._inspect(repo)
            actions = [KEEP]
            status = _review(repo, mode, actions)
            if check or not prompts.interactive():
                for _, label in actions:
                    print(f"  {label}")
                print("Run tug setup layers in a terminal to review available changes.")
                return status
            checkout = layerinit._checkout(repo)
            action = prompts.one("What would you like to change?", actions, default="keep")
            if action == "keep":
                print("Kept the current setup.")
                return 0
            saved = layerinit.read_pending(repo) if action == "restart" else None
            args = _arguments(repo, action) if action != "restart" else None
            if initstate._inspect(repo) != mode or layerinit._checkout(repo) != checkout:
                raise DataError("The checkout changed. Run tug setup layers again.")
        if action == "restart":
            if prompts.confirm("Restore any partial writes and discard this unfinished proposal?"):
                layerinit.restart(repo, saved)
            return 0
        if action == "resume":
            if not prompts.confirm("Recover the interrupted installation and resume the saved proposal?"):
                return 0
            if layerinit._pending(repo).exists():
                return layerinit.run(args, guided_repo=repo, returning=True)
            layerinit.run(args)
            return run(repo, check=True)
        if action == "rollback":
            layerinit.run(args)
            if not (repo / apprepo.LOCK).exists():
                return run(repo, check=True)
            return 0
        return layerinit.run(args, guided_repo=repo, returning=True)
    except (OSError, UnicodeError) as error:
        raise TugError(f"Cannot inspect setup. Check file access and run tug setup layers again. {error}") from error
