"""Explicit layered onboarding. Preview candidates outside the working tree."""

from __future__ import annotations

import fcntl
import os
import re
import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path

from tugboat import apprepo, configlock, detect, formats, layers, layersync, locksource
from tugboat import hostfiles, observed, onboarding, paths, profile, prompts, settingsmerge, teamcopy
from tugboat.address import parse_team_repo_address
from tugboat.errors import DataError, TugError
from tugboat.gitrun import git
from tugboat.strict_json import MAX_BYTES, parse_json, pretty_json, read_json_file
from tugboat.validate import require_object


OPTIONS = ("solo", "project", "team_repo", "organisation", "detach", "migrate", "repo", "platform", "prefer")


def _pending(repo):
    return layersync._journal(repo).with_name("tugboat-init.json")


def _checkout(repo):
    head = git("rev-parse", "--revs-only", "HEAD", cwd=repo)
    return layersync.digest(pretty_json([str(repo.resolve()), head]).encode())


def read_pending(repo):
    pending = _pending(repo)
    resumed = require_object(read_json_file(pending), "unfinished setup")
    options = require_object(resumed.get("options"), "saved choices")
    if (set(options) != set(OPTIONS) or not isinstance(resumed.get("lock"), str)
            or not re.fullmatch("[0-9a-f]{64}", resumed["lock"])
            or not isinstance(options["detach"], list)
            or any(role not in ("team", "organisation") for role in options["detach"])
            or any(not isinstance(options[key], bool) for key in ("solo", "migrate"))
            or any(options[key] is not None and not isinstance(options[key], str)
                   for key in ("project", "team_repo", "organisation", "repo", "platform", "prefer"))):
        raise DataError("Incomplete saved setup. Repeat the original setup command.")
    if "checkout" not in resumed or "prior" not in resumed:
        raise DataError("Cannot verify the saved checkout. Repeat the original setup command to review the proposal.")
    if resumed["checkout"] != _checkout(repo):
        raise DataError("The checkout changed. Review the original setup command again.")
    return resumed


def restart(repo, saved):
    """Abandon only an unfinished proposal, after restoring any partial writes."""
    pending = _pending(repo)
    journal = layersync._journal(repo)
    with (apprepo.trust_file(repo).parent / "tugboat-install.lock").open("a") as mutex:
        fcntl.flock(mutex, fcntl.LOCK_EX)
        if pending.is_symlink() or journal.is_symlink() or read_pending(repo) != saved:
            raise DataError("Setup changed. Run tug setup layers again.")
        layersync._recover(repo, journal)
        old = _read(repo, apprepo.LOCK)
        if (layersync.digest(old) if old is not None else None) != saved["prior"]:
            raise DataError("The previous lock changed. Check the installation before restarting.")
        pending.unlink()
    command = "tug setup layers" if old or teamcopy.read_state(repo) else "tug init"
    print(f"Discarded the unfinished proposal. Run {command} to review new choices.")


def current():
    try:
        repo = apprepo.find_app_repo(".")
    except TugError:
        return None
    if apprepo.has_layered_config(repo) or _pending(repo).exists() or layersync._journal(repo).exists():
        return repo
    return None


def connected_team(repo, *, history=False):
    """Old Team state is retained for rollback, even after replacing or detaching Team."""
    state = teamcopy.read_state(repo)
    if not state or not apprepo.has_layered_config(repo):
        return state
    if not (repo / apprepo.LOCK).is_file():
        return None
    locked = require_object(read_json_file(repo / apprepo.LOCK), "lock")
    source = require_object(locked.get("sources"), "sources").get("team")
    if not source or require_object(source, "team").get("identity") != locksource.identity(parse_team_repo_address(state["team_repo"])):
        return None
    if not history:
        configlock.run(repo, "frozen", say=lambda _: None)
    return state


def requested(args):
    return bool(args.solo or args.layered or args.organisation or args.detach or args.migrate or args.rollback
                or args.prefer or args.repo or args.preview or ((args.check or args.resume) and current()))


def capabilities():
    print("Core supports offline guidance, local task history and reports. Setup never publishes local records.")
    print("Shared sources require independent approval. Tool approval and local hook trust are separate.")
    print("Command checks need trusted hooks in each approved coding tool.")
    print("Publishing, cross-machine handover and shared approvals require existing Team services, "
          "permissions and a trusted signer.")
    print("Team guidance alone does not enable those services.")


def check(repo, surface=None):
    capabilities()
    result, plan = layersync.active(repo, surface)
    if _pending(repo).exists():
        raise TugError("An installation is unfinished. Run tug init --resume.")
    check_hooks(repo, plan.hosts, surface)
    print(result.report)
    print(f"Ready. Configuration {plan.revision}. Host files verified for {', '.join(plan.hosts)}.")
    print(*plan.gaps, sep="\n")
    from tugboat import guideaccess
    for host in (surface,) if surface else plan.hosts:
        print(guideaccess.describe(guideaccess.layer_access(repo, result, host), host))
    return 0


def check_hooks(repo, hosts, surface=None):
    if surface != observed.CODEX and any(host != observed.CODEX for host in hosts):
        settings = settingsmerge.read_settings(repo) or {}
        merged = settingsmerge.merged_settings(settings, hostfiles.HOOKS, hostfiles.resolve_tug_command())
        if settings != merged:
            raise TugError("Missing or stale host hooks. Run tug init --resume.")


def _confirm(args):
    if args.check or args.preview:
        print("Preview only. No checkout changes.")
        return False
    if args.yes:
        return True
    if not prompts.interactive():
        raise TugError("Review the preview. Repeat with --yes to apply these changes.")
    return prompts.confirm("Install these changes in this checkout?")


def _read(repo, name):
    path = repo / name
    if path.is_symlink() or path.parent.is_symlink():
        raise DataError(f"Unsafe input {name}.")
    return path.read_bytes() if path.exists() else None


def _migrate(repo, data, state, trusted, application, platform, args, *, returning):
    if not state or not application:
        raise DataError("Migration requires an existing Team installation and an application identity.")
    address = parse_team_repo_address(state["team_repo"])
    source = trusted.get(locksource.identity(address))
    if not source or source.role != "team" or source.current != state["revision"]:
        raise DataError("Approve the installed Team revision in tugboat-trust.json before migration.")
    locksource.prepare(source, online=not args.check)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "team"
        locksource.materialize(source, source.current, root)
        approved = formats.validate_profile(read_json_file(root / "profile.json"))
    pending = profile.read_pending(address)
    if paths.pending_profile_file(address).exists() and not pending:
        raise DataError("Repair the local profile proposal before migration.")
    local = _read(repo, layersync.PROJECT_PROFILE)
    choices = formats.validate_profile(parse_json(local.decode())) if local else None
    if pending and choices and pending.profile != choices:
        raise DataError("Resolve the local Project profile and pending Team proposal before migration.")
    choices = choices or (pending.profile if pending else None)
    if choices and choices != approved:
        changed = sorted(k for k in approved.keys() | choices.keys() if approved.get(k) != choices.get(k))
        print("Competing project choices — " + ", ".join(changed))
        if returning:
            args.prefer = prompts.one("Which project choices should migration keep?", [
                ("team", "Approved Team profile"), ("local", "Local project choices"), ("cancel", "Cancel")
            ], default="cancel")
            if args.prefer == "cancel":
                return None
        if not args.prefer:
            raise DataError("Resolve competing choices with --prefer local or --prefer team.")
    selected = choices if choices and args.prefer == "local" else approved
    entry = profile.find_repo(selected, application)
    if not entry or entry["platform"] != platform or selected["project"] != approved["project"]:
        raise DataError("Preserve the approved project identifier, application and platform during migration.")
    project = data.setdefault("project", {"id": selected["project"], "version": "1.0.0"})
    if project.get("id") != selected["project"]:
        raise DataError("Resolve the conflicting Project identifier before migration.")
    data["team"] = address.url
    print(f"Import project {project['id']} and its profile. Keep Team decisions, signer trust, ownership and history in place.")
    return pretty_json(selected).encode()


def _rollback(repo, args, backup):
    if not backup.is_file() or backup.is_symlink():
        raise TugError("No migration backup in this worktree.")
    records = layersync.migration_records(backup)
    saved = records[apprepo.LOCK]
    scope = saved["scope"]
    trust = apprepo.trust_file(repo)
    archive = backup.with_name("tugboat-released-trust.json")
    # Only a release previously verified for this exact migration may resume rollback.
    if trust.is_symlink() or archive.is_symlink() or (archive.exists() and not archive.is_file()):
        raise DataError("Cannot archive the release approval. Check the Git directory and retry rollback.")
    source = trust if trust.exists() else archive
    approval = source.read_bytes() if source.is_file() else None
    if (not approval or (source == archive and saved.get("release") != layersync.digest(approval))
            or locksource.trusted_sources(repo, scope["platform"], scope["repo"], {}, approval_path=source)):
        raise DataError("Rollback requires the authority to issue an unexpired trust file with empty sources.")
    layersync._recover(repo, backup, preview=True)
    print("Restore the previous Team installation and archive the empty release approval. Keep local task history.")
    print("Remove layered guidance and restore the previous Team permissions and tool files.")
    for name, record in records.items():
        print(f"{'Remove' if record['before'] is None else 'Restore'} {name}")
    if _confirm(args):
        if layersync.migration_records(backup) != records:
            raise DataError("Migration backup changed. Review rollback again.")
        if source.is_symlink() or source.read_bytes() != approval or (source == archive and trust.exists()):
            raise DataError("Approval changed during rollback. Check the release again.")
        if source == trust:
            updated = {**records, apprepo.LOCK: {**saved, "release": layersync.digest(approval)}}
            layersync._replace(backup, pretty_json(updated).encode(), 0o600)
            trust.replace(archive)
        # Recovery is idempotent. It deletes the backup only after restoring every file.
        layersync._recover(repo, backup)
        print("Restored the previous installation.")
    return 0


@contextmanager
def _stage(repo, inputs, old=None):
    with tempfile.TemporaryDirectory(prefix="tug-init-") as folder:
        stage = Path(folder)
        (stage / ".git").mkdir()
        apprepo.local_folder(stage).mkdir()
        project = repo / apprepo.PROJECT
        if project.is_symlink():
            raise DataError("Unsafe Project directory.")
        if project.exists():
            shutil.copytree(project, stage / apprepo.PROJECT, symlinks=True)
        for name, raw in inputs.items():
            (stage / name).parent.mkdir(parents=True, exist_ok=True)
            (stage / name).write_bytes(raw)
        if old:
            (stage / apprepo.LOCK).write_bytes(old)
        trust = apprepo.trust_file(repo)
        if trust.exists():
            shutil.copyfile(trust, apprepo.trust_file(stage))
        yield stage


def _preview(repo, inputs, old, platform, application, online, *, returning=False):
    with _stage(repo, inputs, old) as stage:
        result = configlock.run(stage, "preview" if old else "create", platform=platform,
                                application=application, online=online, say=lambda _: None)
        plan = layersync.plan(repo, result)
        previous = parse_json(old.decode()) if old else {}
        print(result.report)
        print(f"Extra Git repositories: {len(result.document['sources'])}")
        if returning:
            from tugboat import layersetup
            layersetup.impact(repo, previous, result, plan)
        else:
            print(configlock._changes(previous, result.document) if old else
                  f"Create {apprepo.LOCK} with {len(result.snapshot.effective)} definitions.")
        for definition in result.snapshot.effective:
            item = definition.item
            if item.kind == "command":
                print(f"Effective {item.id} command {list(item.command)}")
        print("Approved hosts — " + ", ".join(plan.hosts))
        print(*plan.gaps, sep="\n")
        return result, plan


def run(args, *, guided_repo: Path | None = None, confirm=None, returning=False):
    try:
        return _run(args, guided_repo=guided_repo, confirm=confirm, returning=returning)
    except (OSError, UnicodeError) as error:
        raise TugError(f"Cannot read or update layered setup. Check the application files. {error}") from error


def _run(args, *, guided_repo=None, confirm=None, returning=False):
    if args.resume and args.preview:
        raise TugError("Use --preview separately from --resume.")
    repo = guided_repo or apprepo.find_app_repo(".")
    if args.activity and args.activity != "developer":
        if args.tool or not (args.check or args.resume):
            raise TugError("Use a reading activity with --check or --resume without --tool.")
        from tugboat import readiness
        state = connected_team(repo)
        if state:
            readiness.reader(parse_team_repo_address(state["team_repo"]), args.activity)
            return 0
        print(onboarding.ACTIVITIES[args.activity])
        onboarding.example(args.activity)
        capabilities()
        print("Read the project guidance. No developer installation or signing setup is required.")
        return 0
    if any((args.tracker, args.jira_projects, args.ci, args.surfaces, args.approval, args.change, args.propose_again)):
        raise TugError("Use legacy Team setup for shared profile changes.")
    if args.prefer and not args.migrate:
        raise TugError("--prefer requires --migrate.")
    edits = any((args.solo, args.project, args.team_repo, args.organisation, args.detach, args.migrate,
                 args.rollback, args.repo, args.platform))
    pending = _pending(repo)
    resumed = None
    if pending.is_symlink():
        raise DataError("Unsafe setup record.")
    if args.resume and pending.exists() and not edits:
        resumed = read_pending(repo)
        for name in OPTIONS:
            setattr(args, name, resumed["options"][name])
        edits = True
    # A saved solo proposal never authorizes detaching a later enrollment.
    if args.solo and apprepo.enrollment(repo).exists():
        raise DataError("Solo setup cannot remove an enrolled application scope. Restore the shared manifest and lock.")
    if not edits and (args.check or args.resume):
        if args.resume:
            capabilities()
            print(layersync.sync(repo, online=False, surface=args.tool))
            return 0
        return check(repo, args.tool)
    capabilities()
    if apprepo.local_folder(repo).is_symlink():
        raise DataError("Unsafe application folder.")
    journal = layersync._journal(repo)
    backup = journal.with_name("tugboat-migration.json")
    if journal.exists():
        if not args.resume or args.preview:
            raise TugError("Interrupted installation. Run tug init --resume to recover.")
        with (apprepo.trust_file(repo).parent / "tugboat-install.lock").open("a") as mutex:
            fcntl.flock(mutex, fcntl.LOCK_EX)
            layersync._recover(repo, journal)
    if args.rollback:
        if any(getattr(args, name) for name in OPTIONS):
            raise TugError("Use --rollback separately from other changes.")
        if args.preview or args.check:
            return _rollback(repo, args, backup)
        with (apprepo.trust_file(repo).parent / "tugboat-install.lock").open("a") as mutex:
            fcntl.flock(mutex, fcntl.LOCK_EX)
            return _rollback(repo, args, backup)
    old = _read(repo, apprepo.LOCK)
    prior = layersync.digest(old) if old is not None else None
    if resumed and prior not in (resumed["prior"], resumed["lock"]):
        raise DataError("The previous lock changed. Review the original setup command again.")
    checkout = _checkout(repo)
    previous = require_object(parse_json(old.decode()), "lock") if old else {}
    if returning and old:
        project = layers.read_application(repo).project
        if configlock._inputs(repo, (project,) if project else ()) != previous.get("inputs_sha256"):
            raise DataError("Local inputs differ from the lock. Restore the reviewed configuration or "
                            "review the Project changes separately with tug lock preview before changing sources.")
    state = teamcopy.read_state(repo)
    if state and not old and not args.migrate:
        raise TugError("Existing Team setup stays in place. Use tug init --migrate --preview to opt in.")
    if args.migrate and backup.exists():
        if resumed and old and layersync.digest(old) == resumed["lock"]:
            pending.unlink()
        return check(repo, args.tool)
    if args.migrate and (args.team_repo or args.detach or args.solo or old):
        raise TugError("Migrate the existing Team separately from source changes.")
    original = _read(repo, apprepo.CONFIG)
    data: dict = dict(layers._document(repo / apprepo.CONFIG, "tug.config/1", set(), {"project", "team", "organisation"})) if original is not None else {"schema": "tug.config/1"}
    initial = pretty_json(data)
    if "project" in data:
        require_object(data["project"], "Project")
    if args.solo and (args.team_repo or args.organisation or args.detach or previous.get("sources") or "team" in data or "organisation" in data):
        raise TugError("Solo setup cannot remove shared sources. Request an approved detach.")
    if args.project:
        if "project" in data and data["project"].get("id") != args.project:
            raise DataError("Keep the existing Project identifier.")
        data.setdefault("project", {"id": args.project, "version": "1.0.0"})
    for role, address in (("team", args.team_repo), ("organisation", args.organisation)):
        if role in args.detach:
            # Installation can finish before the pending record is removed. Rebuild
            # and verify that proposal below without removing the same source twice.
            if resumed and prior == resumed["lock"] and role not in data and not address:
                continue
            if address or role not in data:
                raise DataError(f"Cannot detach {role}. Check the declared sources.")
            del data[role]
        elif address:
            data[role] = parse_team_repo_address(address).url
    trust = apprepo.trust_file(repo)
    if trust.is_symlink():
        raise DataError("Unsafe trust file.")
    approval = trust.read_bytes() if trust.exists() else None
    scope = require_object(read_json_file(trust), "trust") if approval else {}
    remote = detect.remote_address(repo)
    application = args.repo or previous.get("repo") or scope.get("repo") or (remote.slug if remote else None)
    platform = args.platform or scope.get("platform") or previous.get("platform") or "general"
    if not args.platform and previous.get("platform") not in (None, "general", platform):
        raise DataError("The approved platform differs. Review the application scope before changing --platform.")
    configlock.check_scope(repo, previous, platform, application)
    trusted = locksource.trusted_sources(repo, platform, application, {})
    for source in trusted.values():
        print(f"Independent approval for {source.role} — {source.identity} at {source.current}.")
    if args.detach or previous.get("sources"):
        if not approval or any(s.role in args.detach for s in trusted.values()):
            raise DataError("Detach requires the authority to update tugboat-trust.json and omit the released role.")
    inputs = {}
    profile_before = _read(repo, layersync.PROJECT_PROFILE) if args.migrate else None
    if args.migrate:
        imported = _migrate(repo, data, state, trusted, application, platform, args, returning=returning)
        if imported is None:
            print("Migration cancelled. Kept the current Team installation.")
            return 0
        inputs[layersync.PROJECT_PROFILE] = imported
    if original is not None and pretty_json(data) == initial:
        inputs[apprepo.CONFIG] = original
    elif original or len(data) > 1:
        inputs[apprepo.CONFIG] = pretty_json(data).encode()
    result, plan = _preview(repo, inputs, old, platform, application,
                            online=not (args.check or args.solo), returning=returning)
    if args.tool and args.tool not in plan.hosts:
        raise DataError(f"{args.tool} is outside the approved host scope.")
    inputs[apprepo.LOCK] = pretty_json(result.document).encode()
    if len(inputs[apprepo.LOCK]) > MAX_BYTES:
        raise DataError("Configuration exceeds the lock size limit.")
    mutex_path = trust.parent / "tugboat-install.lock"
    reviewed = None

    def proposal(records):
        # Keep only a digest. Local settings may contain private values.
        return configlock._digest({"files": records, "approval": layersync.digest(approval) if approval else None})

    def show_changes(records, admin):
        nonlocal reviewed
        reviewed = proposal(records)
        if not guided_repo and not resumed:
            return
        for name, record in records.items():
            action = "Remove" if record["after"] is None else "Create" if record["before"] is None else "Update"
            location = "Git" if name in layersync.INPUT_FILES else "Local"
            display = os.path.relpath(admin[name], repo) if name in admin else name
            print(f"{location} — {action} {display}")

    migration_backup = backup if args.migrate else None
    changes = layersync._apply(repo, plan, journal, inputs=inputs, preview=True,
                               backup=migration_backup, inspect_changes=show_changes)
    if guided_repo and not mutex_path.exists():
        print(f"Local — Create {os.path.relpath(mutex_path, repo)}")
        changes += 1
    print(f"Proposed lock {plan.revision}. Files to change together with local exclusions — {changes}.")
    if resumed:
        revised = resumed["lock"] != layersync.digest(inputs[apprepo.LOCK])
        if revised and not returning:
            raise TugError("The approved configuration changed. Preview setup again with the original options.")
        if revised or (changes and resumed.get("proposal") != reviewed):
            print("The file changes or approvals differ from the saved preview. Review the new proposal above.")
            if not prompts.interactive():
                raise TugError("Run tug init --resume in a terminal to confirm the new preview.")
            if not prompts.confirm("Install the revised changes in this checkout?"):
                command = "tug setup layers" if returning else "tug init --resume"
                print(f"Setup paused. Run {command} to review the changes again.")
                return 0
    elif confirm is not None:
        if not confirm(result):
            return 0
    elif not _confirm(args):
        if guided_repo:
            print("Setup cancelled. Nothing was installed.")
        return 0
    with mutex_path.open("a") as mutex:
        fcntl.flock(mutex, fcntl.LOCK_EX)
        if guided_repo and not returning:
            from tugboat import initstate
            initstate.require_fresh(repo, allow_approval=bool(args.team_repo or args.organisation))
        if returning:
            if pending.is_symlink():
                raise DataError("Unsafe setup record.")
            current = read_pending(repo) if pending.exists() else None
            if current != resumed or teamcopy.read_state(repo) != state:
                raise DataError("Setup changed during preview. Run tug setup layers again.")
        if detect.remote_address(repo) != remote:
            raise DataError("The Git remote changed during preview. Run tug init again to review the application.")
        if (_checkout(repo) != checkout or journal.exists() or _read(repo, apprepo.CONFIG) != original
                or _read(repo, apprepo.LOCK) != old or (trust.read_bytes() if trust.exists() else None) != approval):
            raise DataError("Configuration changed during preview. Repeat setup.")
        if locksource.trusted_sources(repo, platform, application, {}) != trusted:
            raise DataError("Approval changed during setup. Preview again.")
        if args.migrate and (_read(repo, layersync.PROJECT_PROFILE) != profile_before or backup.exists()):
            raise TugError("Migration inputs changed. Preview the migration again.")
        if not changes:
            pending.unlink(missing_ok=True)
            print("The installation is current.")
            return check(repo) if returning else 0
        if guided_repo and (args.project or returning):
            # Validate the proposed lock against the current Project before saving
            # a recovery record. A rejected preview must leave setup available.
            try:
                with _stage(repo, inputs) as stage:
                    configlock.run(stage, "frozen", online=False, say=lambda _: None)
            except TugError as error:
                raise DataError(f"{error} Run tug init again to review the current Project.") from error
        saved = {"options": {key: getattr(args, key) for key in OPTIONS}, "proposal": reviewed,
                 "checkout": checkout, "prior": prior, "lock": layersync.digest(inputs[apprepo.LOCK])}

        recorded = False

        def save_proposal(records, admin):
            nonlocal recorded
            if args.solo and "@scope" in records:
                raise DataError("The enrolled application scope changed. Stop solo setup and review the shared sources.")
            if proposal(records) != reviewed:
                raise DataError("Files changed during preview. Run tug init again.")
            layersync._replace(pending, pretty_json(saved).encode(), 0o600)
            recorded = True

        try:
            layersync._apply(repo, plan, journal, inputs=inputs, backup=migration_backup,
                             inspect_changes=save_proposal)
            pending.unlink()
        except TugError as error:
            # Sync removed its journal only after a successful rollback. Discard
            # this rejected guided proposal, never an interrupted transaction.
            if guided_repo and recorded and not journal.exists() and read_json_file(pending) == saved:
                pending.unlink()
                raise TugError(f"{error} Run tug init again to review the changes.") from error
            raise
        except OSError as error:
            retry = "tug init --resume" if pending.exists() else "tug init"
            raise TugError(f"Installation failed. Check file access and run {retry}. {error}") from error
    if confirm is not None or returning:
        print("Installed. Running tug init --check.")
        return check(repo)
    if guided_repo:
        from tugboat import guided
        return guided.finish(repo)
    print("Installed. Run tug init --check. Commit the application inputs after review.")
    return 0
