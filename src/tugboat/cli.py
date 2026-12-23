"""The `tug` command.

Each subcommand is one entry in COMMANDS. A command that is planned and not
written yet says so and exits with its own code. It never pretends to work.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import sys
import traceback
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, NamedTuple

from tugboat import configexplain, formats
from tugboat.errors import EXIT_ERROR, EXIT_NOT_BUILT, EXIT_OK, TugError
from tugboat.version import installed_version

Handler = Callable[[argparse.Namespace], int]
Configure = Callable[[argparse.ArgumentParser], None]


class Command(NamedTuple):
    name: str
    summary: str
    handler: Handler | None = None
    configure: Configure | None = None


def _version(_args: argparse.Namespace) -> int:
    print(installed_version())
    return EXIT_OK


def _configure_feedback(parser: argparse.ArgumentParser) -> None:
    from tugboat import feedback

    parser.add_argument("form", nargs="?", choices=feedback.FORMS, help="open one form directly without submitting it")


def _feedback(args: argparse.Namespace) -> int:
    from tugboat import feedback

    print(feedback.open_feedback(args.form))
    return EXIT_OK


def _configure_init(parser: argparse.ArgumentParser) -> None:
    from tugboat import onboarding, profile, setup

    def values(table: object) -> str:
        return ", ".join(value for value, _ in table)  # type: ignore[union-attr]

    parser.add_argument("--yes", action="store_true", help="confirm repository setup without prompts. Supply required choices as options. Skip interactive tool setup.")
    parser.add_argument("--platform", choices=("ios", "android"), help="only for a repo that holds both an iOS and an Android project")
    parser.add_argument("--team-repo", metavar="ADDRESS", help="the team repo, as git@github.com:owner/name.git or https://github.com/owner/name.git. Asked for when not given.")
    layers = parser.add_argument_group("local and layered setup")
    layers.add_argument("--layers", action="store_true", help="review or change sources in an existing checkout")
    layers.add_argument("--solo", action="store_true", help="start offline with Core and optional --project NAME")
    layers.add_argument("--layered", action="store_true", help="use locked sources with --team-repo or --organisation")
    layers.add_argument("--repo", metavar="OWNER/NAME", help="application identity for layered setup")
    layers.add_argument("--organisation", metavar="ADDRESS", help="attach or replace the approved Organisation")
    layers.add_argument("--detach", choices=("team", "organisation"), action="append", default=[])
    layers.add_argument("--migrate", action="store_true", help="import the existing Team project choices")
    layers.add_argument("--prefer", choices=("local", "team"), help="resolve competing migration choices")
    layers.add_argument("--rollback", action="store_true", help="restore the previous Team installation")
    layers.add_argument("--preview", action="store_true", help="show the proposed layered changes without installing")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="show local onboarding readiness and the next step without changing anything")
    mode.add_argument("--resume", action="store_true", help="continue onboarding from the first unfinished step")
    parser.add_argument("--activity", choices=tuple(onboarding.ACTIVITIES), help="activity for --check or --resume")
    parser.add_argument("--tool", choices=tuple(setup.HOSTS), help="developer tool for --check or --resume")
    project = parser.add_argument_group("the project's choices", "Asked at the first init for a project, and saved in the team repo. On a later init, an option changes that choice.")
    project.add_argument("--project", metavar="NAME", help="the project's name, in lowercase. Only at the first init.")
    project.add_argument("--tracker", choices=[value for value, _ in profile.TRACKERS], help="where the stories come from")
    project.add_argument("--jira-projects", metavar="KEYS", help="Jira project keys separated by commas, such as SHOP,APP, or 'all' to remove the filter")
    project.add_argument("--ci", metavar="LIST", help=f"the optional CI checks, separated by commas, or 'none': {values(profile.CI_FEATURES)}")
    project.add_argument("--surfaces", metavar="LIST", help=f"the agent tools the team uses, separated by commas: {values(profile.SURFACES)}")
    project.add_argument("--approval", choices=[value for value, _ in profile.APPROVAL_MODES], help="who approves a change to the team repo: a teammate, or the owner of a solo project")
    project.add_argument("--change", action="store_true", help="ask the project questions again, to change a choice")
    project.add_argument("--propose-again", action="store_true", help="open a new pull request for a profile change whose pull request was closed without a merge")


def _list_option(text: str | None, table: object, option: str, *, none_allowed: bool) -> list[str] | None:
    if text is None:
        return None
    allowed = [value for value, _ in table]  # type: ignore[union-attr]
    parts = [part.strip() for part in text.split(",") if part.strip()]
    if none_allowed and parts == ["none"]:
        return []
    unknown = [part for part in parts if part not in allowed]
    if unknown or not parts or len(set(parts)) != len(parts):
        raise TugError(f"{option} must be a list of these, separated by commas{', or none' if none_allowed else ''}: {', '.join(allowed)}")
    return parts


def _init(args: argparse.Namespace) -> int:
    from tugboat import initrepo, profile

    if args.layers:
        from tugboat import layersetup
        if args != build_parser().parse_args(["init", "--layers"]):
            raise TugError("Use tug init --layers separately. For offline inspection run tug setup layers --check.")
        return layersetup.run()

    from tugboat import layerinit
    if layerinit.requested(args):
        return layerinit.run(args)

    options = initrepo.Options(
        yes=args.yes,
        platform=args.platform,
        team_repo=args.team_repo,
        project=args.project,
        tracker=args.tracker,
        jira_projects=args.jira_projects,
        ci=_list_option(args.ci, profile.CI_FEATURES, "--ci", none_allowed=True),
        surfaces=_list_option(args.surfaces, profile.SURFACES, "--surfaces", none_allowed=False),
        approval=args.approval,
        change=args.change,
        propose_again=args.propose_again,
    )
    if args.check or args.resume:
        from tugboat import readiness

        if options != initrepo.Options(team_repo=args.team_repo):
            raise TugError("Use --check or --resume separately from --yes and project changes.")
        if args.tool and args.activity not in (None, "developer"):
            raise TugError("Only developer onboarding uses --tool.")
        return readiness.run(".", args.team_repo, args.activity, args.tool, resume=args.resume)
    if args.activity or args.tool:
        raise TugError("Use --activity and --tool with tug init --check or tug init --resume.")
    from tugboat import prompts
    if options == initrepo.Options() and prompts.interactive():
        from tugboat import initstate
        result = initstate.route()
        if result is not None:
            return result
    return initrepo.run(".", options)


def _configure_team(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="team_command", metavar="<action>", required=True)
    new = actions.add_parser(
        "new",
        help="Write the starter layout into an empty folder",
        description="Write the starter layout of a team repo into an empty folder. An existing .git folder is fine. "
        "Nothing is committed, pushed, or created in GitHub.",
    )
    new.add_argument("folder", help="the empty folder, usually a fresh clone of the new team repo")
    tools = new.add_mutually_exclusive_group()
    tools.add_argument("--codex", action=argparse.BooleanOptionalAction,
                       help="include or omit Codex alongside Claude Code and both Copilot tools")
    tools.add_argument("--agent-tools", metavar="LIST",
                       help="approve only these tools, separated by commas: claude-code, copilot-cli, copilot-vscode, codex")
    check = actions.add_parser(
        "check",
        help="Check the files of a team repo",
        description="Check every file Tugboat reads in a team repo. Exits with 1 when a file is not valid.",
    )
    check.add_argument("folder", nargs="?", default=".", help="the team repo folder (default: the current folder)")
    guide = actions.add_parser("guide", help="Preview the browser guide or propose it to an existing team")
    guide.add_argument("--team-repo", metavar="ADDRESS", help="team repository address outside an initialised app")
    guide.add_argument("--propose", action="store_true", help="ask before proposing the guide and a Start here link")
    propose = actions.add_parser(
        "propose",
        help="Propose a change to the team repo as a pull request",
        description="Push a branch with the given files and open a pull request in the team repo. "
        "Nothing is merged: a person reviews and merges it in GitHub.",
    )
    propose.add_argument("--title", required=True, help="one line that says what the change is")
    propose.add_argument("--body", default="", help="why the change is proposed")
    propose.add_argument("--body-file", metavar="FILE", help="read the description from a file instead")
    propose.add_argument("--file", action="append", default=[], metavar="TEAM_PATH=LOCAL_FILE", help="put a local file at a path in the team repo. Can be given more than once.")
    propose.add_argument("--remove", action="append", default=[], metavar="TEAM_PATH", help="remove a file from the team repo. Can be given more than once.")
    propose.add_argument("--team-repo", metavar="ADDRESS", help="the team repo. Not needed inside an app repo that Tugboat was set up in.")
    propose.add_argument("--yes", action="store_true", help="open the pull request without being asked")
    upgrade = actions.add_parser(
        "upgrade",
        help="Propose the move of the team repo to contract version 2",
        description="Move the team repo from contract version 1 to 2, in two pull requests that a person merges. "
        "First `--raise-minimum`: the profile then needs a tug that reads version 2. When every teammate has updated, "
        "run it without the option: it changes the schema of tugboat.json, profile.json, protected-paths.json, and estate.json, and nothing else.",
    )
    upgrade.add_argument("--raise-minimum", action="store_true", help="the first step: propose this tug's version as the project's minimum")
    upgrade.add_argument("--team-repo", metavar="ADDRESS", help="the team repo. Not needed inside an app repo that Tugboat was set up in.")
    upgrade.add_argument("--yes", action="store_true", help="open the pull request without being asked")


def _team(args: argparse.Namespace) -> int:
    # Imported here so that `tug version` and `tug hook` start without loading it.
    from tugboat import team_repo

    if args.team_command == "new":
        from tugboat import observed, prompts

        options = [(tool, observed.NAMES[tool]) for tool in observed.SURFACES]
        defaults = [observed.CLAUDE, observed.COPILOT_CLI, observed.COPILOT_VSCODE]
        selected = _list_option(args.agent_tools, options, "--agent-tools", none_allowed=False)
        if args.codex:
            selected = [*defaults, observed.CODEX]
        elif args.codex is None and selected is None and prompts.interactive():
            print("Approval applies to the whole team. The AI policy and model list apply separately.")
            selected = prompts.many(
                "Which coding tools does the team approve?", options, default=defaults, minimum=1,
            )
        written = team_repo.new_team_repo(args.folder, agent_tools=selected)
        for path in written:
            print(f"wrote {path}")
        print(f"Wrote {len(written)} files to {args.folder}. Review them, then commit and push them yourself.")
        return EXIT_OK

    if args.team_command == "propose":
        return _team_propose(args)

    if args.team_command == "guide":
        from tugboat import prompts, teampr

        print(team_repo.starter_layout()[team_repo.GUIDE])
        if args.propose:
            address = _team_repo_of(args.team_repo)
            print(f"Add {team_repo.GUIDE} and a Start here link in the README of {address.slug}.")
            if not prompts.interactive():
                raise TugError("Run tug team guide --propose in a terminal to confirm. Nothing was proposed.")
            if prompts.confirm("Push a branch and request review?"):
                proposal = teampr.propose(
                    address, title="Add the team onboarding guide",
                    body="Review the examples and add links suitable for the intended readers.",
                    changes={}, add_guide=True,
                )
                print(teampr.render(proposal))
            else:
                print("Nothing was proposed.")
        return EXIT_OK

    if args.team_command == "upgrade":
        return _team_upgrade(args)

    report = team_repo.check_team_repo(args.folder)
    for problem in report.problems:
        prefix = "warning: " if problem.level == "warning" else ""
        print(f"{prefix}{problem.path}: {problem.message}")
    errors, warnings = len(report.errors), len(report.warnings)
    counts = f"{errors} problem{'' if errors == 1 else 's'}, {warnings} warning{'' if warnings == 1 else 's'}"
    print(f"Checked {report.files_checked} file{'' if report.files_checked == 1 else 's'}: {counts}.")
    return EXIT_ERROR if errors else EXIT_OK


def _configure_lock(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("action", choices=("create", "preview", "update", "frozen"))
    parser.add_argument("--platform", choices=sorted(formats.PLATFORMS), help="target platform, initially general")
    parser.add_argument("--repo", metavar="OWNER/NAME", help="application scope for repository-specific guidance")
    parser.add_argument("--only", action="append", choices=("organisation", "team"), help="refresh only this source")


def _lock(args: argparse.Namespace) -> int:
    from tugboat import apprepo, configlock

    from tugboat import layerauthor

    repo = apprepo.find_app_repo(".")
    layerauthor.refuse_lock_over_team(repo)
    configlock.run(repo, args.action, platform=args.platform, application=args.repo,
                   only=tuple(args.only or ()), online=args.action != "frozen")
    return EXIT_OK


def _configure_sync(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--offline", action="store_true", help="use only verified cached objects for a locked application")
    parser.add_argument(
        "--team-repo",
        metavar="ADDRESS",
        help="the team repo, as git@github.com:owner/name.git or https://github.com/owner/name.git. "
        "Only needed outside an app repo that `tug init` set up.",
    )
    parser.add_argument(
        "--app-repo",
        metavar="FOLDER",
        help="an app repo to bring up to date, when the command is run from somewhere else",
    )
    parser.add_argument("--force", action="store_true", help="rewrite the copy even when nothing changed")


def _sync(args: argparse.Namespace) -> int:
    from pathlib import Path

    from tugboat import apprepo, appsync, sync, teamcopy
    from tugboat.address import parse_team_repo_address
    from tugboat.errors import DataError

    repo: Path | None = None
    recorded: str | None = None
    if args.app_repo:
        repo = apprepo.find_app_repo(args.app_repo)
    else:
        # Inside an app repo that already has a copy, no option is needed.
        with contextlib.suppress(TugError):
            found = apprepo.find_app_repo(".")
            if teamcopy.read_state(found) is not None or apprepo.has_layered_config(found):
                repo = found
    if repo is not None and apprepo.has_layered_config(repo):
        from tugboat import layersync

        if args.team_repo:
            raise TugError("Declare the Team in .tugboat/config.yaml and update the lock.")
        print(layersync.sync(repo, online=not args.offline))
        return EXIT_OK
    if args.offline:
        raise TugError("Offline sync requires an application lock.")
    if repo is not None:
        state = teamcopy.read_state(repo)
        recorded = state["team_repo"] if state else None

    if args.team_repo:
        address = parse_team_repo_address(args.team_repo)
        if recorded and recorded != address.url:
            raise TugError(f"this repo is set up for the team repo {recorded}. It was left as it is.")
    elif recorded:
        try:
            address = parse_team_repo_address(recorded)
        except DataError as error:
            raise TugError(f"the team repo address saved in this repo is not valid: {recorded}") from error
    else:
        raise TugError("this folder is not set up with Tugboat. Run `tug init` inside the app repo first.")

    if repo is None:
        report = sync.sync_team_repo(address)
        print(sync.render(report))
        usable = report.usable
    else:
        result = appsync.run(repo, address, force=args.force)
        print(appsync.render(result))
        usable = result.sync.usable
    # A sync that did not work still lets work go on, as long as there is a clone to work from.
    return EXIT_OK if usable else EXIT_ERROR


def _configure_setup(parser: argparse.ArgumentParser) -> None:
    from tugboat.setup import HOSTS

    parser.add_argument("tool", nargs="?", choices=(*HOSTS, "layers"), help="coding tool or layers to review guidance sources")
    parser.add_argument("--check", action="store_true", help="report local configuration and observed hooks without making changes")


def _setup(args: argparse.Namespace) -> int:
    from tugboat import setup

    if args.tool == "layers":
        from tugboat import layersetup
        return layersetup.run(check=args.check)
    return setup.run(".", args.tool, check=args.check)


def _configure_codex(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("action", choices=("install", "status", "remove"), help="manage Codex hooks in this checkout")
    parser.add_argument("--full", action="store_true", help="install command protection and checkpoints as well as session sync")


def _codex(args: argparse.Namespace) -> int:
    from tugboat import aitools, apprepo, codexhooks, hostfiles

    repo = apprepo.find_app_repo(".")
    if args.full and args.action != "install":
        raise TugError("--full requires tug codex install")
    if args.action == "status":
        print(codexhooks.status(repo))
    else:
        program = hostfiles.resolve_tug_command() if args.action == "install" else None
        print(codexhooks.configure(repo, program, extended=args.full))
    if args.action != "remove" and not apprepo.lock_required(repo):
        print(aitools.codex_bootstrap(aitools.load(repo)))
    return EXIT_OK


def _configure_hook(parser: argparse.ArgumentParser) -> None:
    from tugboat.hook import EVENTS

    parser.add_argument("event", choices=EVENTS, help="the event the agent tool is reporting")
    parser.add_argument("--codex", action="store_true", help="read the native Codex hook payload")


def _hook(args: argparse.Namespace) -> int:
    from tugboat import hook

    return hook.main(args.event, codex=args.codex)


def _configure_update(parser: argparse.ArgumentParser) -> None:
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="only say whether a newer release exists. Install nothing.")
    mode.add_argument("--auto", action=argparse.BooleanOptionalAction, default=None,
                      help="enable or disable automatic updates on this machine")
    mode.add_argument("--auto-status", action="store_true", help="show the automatic update setting and last attempt")


def _update(args: argparse.Namespace) -> int:
    from tugboat import update

    if args.auto is not None or args.auto_status:
        from tugboat import autoupdate

        return autoupdate.configure(args.auto)
    return update.run(check_only=args.check)


def _configure_context(parser: argparse.ArgumentParser) -> None:
    from tugboat import observed, workflows

    parser.allow_abbrev = False
    parser.add_argument("paths", nargs="*", metavar="PATH", help="affected file or folder, including dependencies")
    parser.add_argument("--manifest", action="store_true", help="show source selection and guidance size as JSON")
    parser.add_argument("--surface", choices=observed.SURFACES, help="check the installed prompt layout for this host")
    parser.add_argument("--changes", action="store_true", help="include all uncommitted files in a dedicated checkout")
    parser.add_argument("--key", help="include committed changes for this held task on its branch")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--workflow", choices=workflows.PROCEDURES, help="show one bundled procedure")
    action.add_argument("--intent", help="look up the installed skill for a prompt contract intent")
    action.add_argument("--role", choices=formats.REVIEW_ROLES, help="look up one independent review role")


def _context(args: argparse.Namespace) -> int:
    from tugboat import apprepo, guidance, workflows
    from tugboat.strict_json import pretty_json

    if args.workflow:
        if args.paths or args.manifest or args.surface or args.changes or args.key:
            raise TugError("Use --workflow by itself.")
        print(workflows.PROCEDURES[args.workflow], end="")
        return EXIT_OK
    try:
        if not (args.paths or args.changes or args.key or args.intent or args.role):
            raise TugError("Give a path, --key, --changes, --intent, --role or --workflow.")
        result = guidance.select(apprepo.find_app_repo("."), args.paths, surface=args.surface,
                                 changes=args.changes, key=args.key, intent=args.intent, role=args.role)
    except TugError as error:
        if not args.manifest:
            raise
        print(pretty_json({"schema": guidance.SCHEMA, "gaps": [str(error)], "guidance": "",
                           "sources": [{"source": "lookup", "status": "unavailable", "reason": str(error)}]}), end="")
        return EXIT_ERROR
    print(pretty_json(result) if args.manifest else result["guidance"], end="")
    return EXIT_ERROR if result["gaps"] else EXIT_OK


def _configure_owner(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("paths", nargs="+", metavar="PATH", help="a file or a folder in this app repo. It need not exist yet.")


def _owner(args: argparse.Namespace) -> int:
    from tugboat import apprepo, detect, estate, teamcopy

    repo = apprepo.find_app_repo(".")
    if teamcopy.read_state(repo) is None:
        raise TugError("this folder is not set up with Tugboat. Run `tug init` inside the app repo first.")
    loaded = estate.load(repo)
    if loaded.apps is None:
        raise TugError(loaded.problem or "the team repo has no estate map, so no owner can be named.")
    remote = detect.remote_address(repo)
    apps = estate.apps_of(loaded.apps, remote.slug if remote else None)
    if not apps:
        name = remote.slug if remote else "this repo"
        raise TugError(f"{name} is not in the estate map ({estate.COPY_PATH}), so no owner can be named. A pull request in the team repo adds it.")
    failed = False
    for given in args.paths:
        try:
            path = estate.repo_path(repo, given)
        except TugError as error:
            print(f"{given}: {error}")
            failed = True
            continue
        for found in estate.owners_of(apps, path):
            print(f"{path}: {estate.owner_words(found)}")
    return EXIT_ERROR if failed else EXIT_OK


def _configure_note_watches(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--story", metavar="KEY", help="tracker story for watched criteria or checks")
    parser.add_argument("--criteria", action="store_true", help="watch the acceptance criteria read from that story")
    parser.add_argument("--check", dest="checks", action="append", metavar="NAME", help="watch a published passing check. Repeat for more checks")
    parser.add_argument("--review-by", metavar="YYYY-MM-DD", help="withhold the note from this date until a reviewer checks it")


def _note_watches(args: argparse.Namespace) -> dict:
    return dict(story=args.story, criteria=args.criteria, checks=args.checks, review_by=args.review_by)


def _configure_notes(parser: argparse.ArgumentParser) -> None:
    parser.allow_abbrev = False
    parser.add_argument("paths", nargs="*", metavar="PATH", help="a file or a folder in this app repo. With no path, list notes for this repo.")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--show", metavar="NOTE", help="show a note after checking its current evidence")
    action.add_argument("--inspect", action="store_true", help="list note review status, including notes withheld from normal use")
    action.add_argument("--snapshot", metavar="NOTE", help="print a draft evidence entry for a reviewed note and the given tracked files")
    action.add_argument("--report-conflict", metavar="NOTE", help="record a suspected contradiction against the given committed app file")
    action.add_argument("--conflicts", action="store_true", help="list conflict reports saved in this checkout")
    action.add_argument("--propose-conflict", metavar="ID", help="submit a local conflict report for review in the team repo")
    parser.add_argument("--reason", metavar="TEXT", help="one-line description for --report-conflict")
    _configure_note_watches(parser)


def _notes(args: argparse.Namespace) -> int:
    import shlex

    from tugboat import apprepo, detect, estate, knowledge, note_conflicts, note_evidence, prompts, teamcopy, teampr
    from tugboat.address import parse_team_repo_address
    from tugboat.strict_json import pretty_json

    repo = apprepo.find_app_repo(".")
    state = teamcopy.read_state(repo)
    if state is None:
        raise TugError("this folder is not set up with Tugboat. Run `tug init` inside the app repo first.")
    remote = detect.remote_address(repo)
    github = remote.slug if remote else None
    watches = _note_watches(args)
    if any(watches.values()) and args.snapshot is None:
        raise TugError("use note watch options with --snapshot")
    if args.reason is not None and args.report_conflict is None:
        raise TugError("use --reason with --report-conflict")
    if args.conflicts:
        if args.paths:
            raise TugError("use `tug notes --conflicts` without paths")
        reports = note_conflicts.reports(repo, github)
        for key, report in reports.items():
            file, = report["evidence"]["files"]
            status = report.get("status", "local")
            print(f"- {key}: {status}. {report['note']} at {report['evidence']['commit'][:12]} ({file})")
            print(f"  Reported observation (data): {report['reason']}")
        if not reports:
            print("No note conflict reports for this app.")
        return EXIT_OK
    name = github or "this repo"
    evidence, evidence_problem = knowledge.evidence_for(repo, github)
    loaded = knowledge.load(repo, hide_problem_paths=evidence is not None and not args.inspect)
    if knowledge.evidence_for(repo, github) != (evidence, evidence_problem):
        raise TugError("the team's note evidence changed during lookup. Run the command again")
    notes = knowledge.notes_of(loaded.notes, github)
    if args.propose_conflict is not None:
        if args.paths or evidence is None or evidence_problem:
            raise TugError("use only the report ID in an app with a valid approved note evidence policy")
        row = note_conflicts.local_report(repo, github, args.propose_conflict)
        note = next((note for note in notes if knowledge.name_of(note) == row["note"]), None)
        if note is None or note.sha256 != row["evidence"]["note_sha256"]:
            raise TugError("the reported note version is no longer current")
        if not prompts.interactive():
            raise TugError("a developer must review and confirm this proposal in Terminal")
        address = parse_team_repo_address(state["team_repo"])
        file, = row["evidence"]["files"]
        print(f"Team {address.slug}. Note {row['note']}. Owner {note.owner}.")
        print(f"App commit {row['evidence']['commit']}. File {file}.")
        print(f"Reported observation (data): {row['reason']}")
        if not prompts.confirm("Send this conflict report for team review?"):
            return EXIT_OK
        proposal = note_conflicts.propose(address, args.propose_conflict, row, state["revision"])
        print(teampr.render(proposal))
        return EXIT_OK
    if args.report_conflict is not None:
        selected = note_evidence.note_name(args.report_conflict)
        note = next((note for note in notes if knowledge.name_of(note) == selected), None)
        if note is None or not github:
            raise TugError("no readable knowledge note with that name for this app")
        if evidence is None or evidence_problem:
            raise TugError("this app needs a valid approved note evidence policy")
        if len(args.paths) != 1 or args.reason is None:
            raise TugError("give one committed app file and a one-line --reason")
        path = note_evidence.source_path(estate.repo_path(repo, args.paths[0]))
        key = note_conflicts.report(repo, github, selected, note.sha256, path, args.reason)
        print(f"Saved local note conflict {key}. Tugboat will withhold this version where the reported evidence applies.")
        print("Tell the developer about the conflict and recheck any conclusions that used this note.")
        return EXIT_OK
    if args.show is not None or args.snapshot is not None:
        selected = note_evidence.note_name(args.show if args.show is not None else args.snapshot)
        note = next((note for note in notes if knowledge.name_of(note) == selected), None)
        if note is None:
            raise TugError("no readable knowledge note with that name for this app")
        if args.snapshot is not None:
            if not github:
                raise TugError("the app needs a registered GitHub remote")
            paths = [note_evidence.source_path(estate.repo_path(repo, path)) for path in args.paths]
            print(pretty_json({selected: note_evidence.reviewed_snapshot(
                repo, github, paths, note.sha256, prior=(evidence or {}).get(selected), **watches)}), end="")
        else:
            if args.paths:
                raise TugError("use only the note name with `tug notes --show`")
            if evidence_problem:
                raise TugError(evidence_problem)
            if evidence is None:
                raise TugError("this app has no approved note evidence policy")
            reason = knowledge.assess(repo, [note], evidence)[note]
            if reason:
                raise TugError(f"the note was withheld: {reason}")
            print(knowledge.text_of(repo, note))
        return EXIT_OK
    for problem in loaded.problems:
        print(f"Note: {problem}.")
    if evidence is None and not args.paths and not args.inspect:
        if not notes:
            print(f"The team repo has no knowledge note about {name}.")
        for note in notes:
            print(f"- {note.title}: {note.file} (covers {', '.join(note.paths)}; owner {note.owner}; last verified {note.last_verified})")
        return EXIT_OK
    asked: list[tuple[str, bool]] = []
    failed = False
    for given in args.paths:
        try:
            path = estate.repo_path(repo, given)
        except TugError as error:
            print(f"{given}: {error}")
            failed = True
            continue
        asked.append((path, (repo / path).is_dir()))
    found = knowledge.matching(notes, asked)
    if args.inspect or evidence is not None:
        selected_notes = [match.note for match in found] if args.paths else notes
        if evidence_problem:
            print(f"Note: {evidence_problem}.")
        assessment = knowledge.assess(repo, selected_notes, evidence or {})
        withheld = 0
        for note in selected_notes:
            reason = evidence_problem or assessment[note]
            if args.inspect:
                from tugboat import note_watches

                status = reason or "verified evidence matches"
                name = knowledge.name_of(note)
                watched = note_watches.describe((evidence or {}).get(name, {}))
                print(f"- {name}: {status} (owner {note.owner}, last verified {note.last_verified})")
                if watched:
                    print(f"  Watched inputs: {', '.join(watched)}.")
            elif reason:
                withheld += 1
            else:
                print(f"- {note.title} (`tug notes --show {shlex.quote(knowledge.name_of(note))}`)")
        if withheld:
            print(f"Knowledge notes withheld: {withheld}. A reviewer can run `tug notes --inspect` to see why.")
        if not selected_notes and not failed:
            print("No knowledge notes match.")
        return EXIT_ERROR if failed else EXIT_OK
    for match in found:
        print(knowledge.note_line(match))
    if asked and not found:
        print(f"No knowledge note covers {', '.join(path for path, _ in asked)}. There is none to read for {'it' if len(asked) == 1 else 'them'}.")
    return EXIT_ERROR if failed else EXIT_OK


def _configure_capture(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", metavar="ACTION", required=True)
    actions.add_parser("status", help="list the draft notes and where each stands", description="List the draft notes in this app repo, and the proposals dropped before.")
    accept = actions.add_parser("accept", help="mark drafts as accepted by the developer", description="Mark drafts as accepted, as they are now. A draft edited later must be accepted again.")
    accept.add_argument("names", nargs="+", metavar="NAME", help="a draft, named by its path under knowledge/, such as auth/token-refresh.md")
    accept.add_argument("--evidence", action="append", default=[], metavar="PATH",
                        help="attach a reviewed app file to a single draft. Repeat for more files")
    accept.add_argument("--reviewed-conflict", action="append", default=[], metavar="ID",
                        help="identify a report reviewed with the owner. Repeat for each conflict")
    _configure_note_watches(accept)
    drop = actions.add_parser("drop", help="remove drafts the developer does not want", description="Remove drafts and remember their content, so the same proposal is not offered again.")
    drop.add_argument("names", nargs="+", metavar="NAME", help="a draft, named by its path under knowledge/")
    propose = actions.add_parser("propose", help="open one pull request with accepted drafts", description="Open one pull request in the team repo. Pass --note to include one accepted draft. By default, include all accepted drafts. A person reviews and merges it in GitHub.")
    propose.add_argument("--note", metavar="NAME", help="include only this accepted draft, named by its path under knowledge/")
    propose.add_argument("--task", metavar="TEXT", help="the task the notes come from, such as a story key. It goes into the pull request.")
    propose.add_argument("--yes", action="store_true", help="open the pull request without being asked")


def _capture(args: argparse.Namespace) -> int:
    from tugboat import apprepo, capture, detect, teamcopy, teampr
    from tugboat.address import parse_team_repo_address

    repo = apprepo.find_app_repo(".")
    state = teamcopy.read_state(repo)
    if state is None:
        raise TugError("this folder is not set up with Tugboat. Run `tug init` inside the app repo first.")
    remote = detect.remote_address(repo)
    github = remote.slug if remote else None
    if args.action == "status":
        print(capture.render_status(repo, capture.scan(repo, github)))
        return EXIT_OK
    if args.action == "accept":
        from tugboat import estate, note_evidence

        sources = [note_evidence.source_path(estate.repo_path(repo, path)) for path in args.evidence]
        for draft in capture.accept(repo, github, args.names, sources=sources, watches=_note_watches(args),
                                    reviewed_conflicts=args.reviewed_conflict):
            print(f"Accepted {draft.name}. It goes into the next pull request, as it is now.")
        if sources:
            print("Saved the reviewed evidence for this draft.")
        return EXIT_OK
    if args.action == "drop":
        for draft in capture.drop(repo, github, args.names):
            print(f"Dropped {draft.name}. The draft is removed, and the same content will not be offered again.")
        return EXIT_OK
    address = parse_team_repo_address(state["team_repo"])
    if not args.yes:
        ready = capture.ready_to_propose(capture.scan(repo, github), args.note)
        print(f"This opens one pull request in {address.slug} with {len(ready)} note{'' if len(ready) == 1 else 's'}:")
        for draft in ready:
            print(f"  {draft.team_path}")
        if not sys.stdin.isatty():
            raise TugError("a pull request needs a person to confirm it. Run this in a terminal, or pass --yes. Nothing was proposed.")
        if input("Open this pull request? [y/N] ").strip().lower() not in {"y", "yes"}:
            raise TugError("stopped. Nothing was proposed.")
    outcome = capture.propose(repo, github, address, task=args.task, name=args.note)
    print(teampr.render(outcome.proposal))
    if outcome.left:
        if args.note is None:
            print(f"{len(outcome.left)} draft{'' if len(outcome.left) == 1 else 's'} stayed in {capture.DRAFTS}/, because {'it was' if len(outcome.left) == 1 else 'they were'} not accepted: {', '.join(draft.name for draft in outcome.left)}.")
        else:
            print(f"Drafts still in {capture.DRAFTS}/: {', '.join(draft.name for draft in outcome.left)}.")
    return EXIT_OK


def _configure_decision(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", metavar="ACTION", required=True)
    actions.add_parser("status", help="list the draft decision records and the next free ID", description="List the draft decision records in this app repo, and the next free ID.")
    propose = actions.add_parser("propose", help="open one pull request with draft records", description="Open one pull request in the team repo with the named draft records. Nothing is merged: a person reviews and merges it in GitHub.")
    propose.add_argument("names", nargs="+", metavar="NAME", help="a draft, named by its file name, such as DEC-0003-use-swift-testing.md")
    propose.add_argument("--yes", action="store_true", help="open the pull request without being asked")


def _decision(args: argparse.Namespace) -> int:
    from tugboat import apprepo, decisions, detect, teamcopy, teampr
    from tugboat.address import parse_team_repo_address

    repo = apprepo.find_app_repo(".")
    state = teamcopy.read_state(repo)
    if state is None:
        raise TugError("this folder is not set up with Tugboat. Run `tug init` inside the app repo first.")
    remote = detect.remote_address(repo)
    github = remote.slug if remote else None
    if args.action == "status":
        print(decisions.render_status(repo, decisions.scan(repo, github)))
        return EXIT_OK
    address = parse_team_repo_address(state["team_repo"])
    if not args.yes:
        print(f"This opens one pull request in {address.slug} with: {', '.join(args.names)}")
        if not sys.stdin.isatty():
            raise TugError("a pull request needs a person to confirm it. Run this in a terminal, or pass --yes. Nothing was proposed.")
        if input("Open this pull request? [y/N] ").strip().lower() not in {"y", "yes"}:
            raise TugError("stopped. Nothing was proposed.")
    proposal, _ = decisions.propose(repo, github, address, args.names)
    print(teampr.render(proposal))
    return EXIT_OK


def _configure_policy(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", metavar="ACTION", required=True)
    actions.add_parser("status", help="list the rule suggestions the agent drafted, with their four parts", description="List the rule suggestions in `.tugboat/capture/policies/`: the observed fact, the evidence, the proposed rule, and its scope, and the ID each would get.")
    propose = actions.add_parser("propose", help="open a team repo pull request for one suggestion, after you say yes", description="Turn one suggestion into a rule file with the next free ID of its scope, and open one pull request in the team repo. Only a merged pull request changes a rule. The rule is not applied to the task it was suggested in.")
    propose.add_argument("name", metavar="NAME", help="the suggestion's name, as `tug policy status` lists it")
    propose.add_argument("--yes", action="store_true", help="open it without being asked, once the developer said yes")


def _policy(args: argparse.Namespace) -> int:
    from tugboat import apprepo, suggestions, teamcopy, teampr
    from tugboat.address import parse_team_repo_address

    repo = apprepo.find_app_repo(".")
    state = teamcopy.read_state(repo)
    if state is None:
        raise TugError("this folder is not set up with Tugboat. Run `tug init` inside the app repo first.")
    if args.action == "status":
        print(suggestions.render_status(repo, suggestions.scan(repo)))
        return EXIT_OK
    address = parse_team_repo_address(state["team_repo"])
    preview = suggestions.render_status(repo, [suggestions.selected(repo, args.name)])
    print(preview)
    if not args.yes:
        print(f"This opens one pull request in {address.slug} that adds the rule suggested in {args.name}.")
        if not sys.stdin.isatty():
            raise TugError("a pull request needs a person to confirm it. Run this in a terminal, or pass --yes once the developer said yes. Nothing was proposed.")
        if input("Open this pull request? [y/N] ").strip().lower() not in {"y", "yes"}:
            raise TugError("stopped. Nothing was proposed.")
    proposal, rule_id = suggestions.propose(repo, address, args.name, preview=preview)
    print(f"Rule {rule_id} is proposed.")
    print(teampr.render(proposal))
    return EXIT_OK


def _configure_protected(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("paths", nargs="*", metavar="PATH", help="a file or a folder in this app repo. It need not exist yet. With no path, every protected pattern is listed.")


def _protected(args: argparse.Namespace) -> int:
    from tugboat import apprepo, estate, permissions, teamcopy

    repo = apprepo.find_app_repo(".")
    if apprepo.lock_required(repo):
        from tugboat import layersync

        _, active = layersync.active(repo)
        compiled = active.compiled
    else:
        if teamcopy.read_state(repo) is None:
            raise TugError("this folder is not set up with Tugboat. Run `tug init` inside the app repo first.")
        compiled = permissions.read_compiled(repo)
    if compiled is None:
        raise TugError(f"no list of protected paths is compiled for this repo yet ({permissions.COMPILED}). Run `tug sync` first.")
    source = {permissions.TEAM: "from the team repo", permissions.OWN: "one of Tugboat's own files"}
    if not args.paths:
        for entry in compiled.protected:
            print(f"- {entry.pattern} ({source[entry.source]}): {entry.reason}")
        return EXIT_OK
    failed = False
    for given in args.paths:
        try:
            path = estate.repo_path(repo, given)
        except TugError as error:
            print(f"{given}: {error}")
            failed = True
            continue
        fold = permissions.ignores_case(repo)
        candidates = permissions.relative_paths(repo, os.path.join(os.getcwd(), given), fold)
        found = next((entry for candidate in candidates
                      if (entry := permissions.match(compiled, candidate, ignore_case=fold))), None)
        if found is None:
            print(f"{path}: not protected.")
        else:
            print(f"{path}: protected by {found.pattern} ({source[found.source]}). {found.reason} Ask the developer before changing it.")
    return EXIT_ERROR if failed else EXIT_OK


def _team_repo_of(option: str | None):  # noqa: ANN202 - the address type is imported late
    """The team repo a command works on: the one given, or the one this app repo is set up for."""
    from tugboat import apprepo, layerinit
    from tugboat.address import parse_team_repo_address

    if option:
        return parse_team_repo_address(option)
    try:
        repo = apprepo.find_app_repo(".")
    except TugError:
        state = None
    else:
        state = layerinit.connected_team(repo)
    if state is None:
        raise TugError("this folder is not set up with Tugboat. Pass --team-repo ADDRESS.")
    return parse_team_repo_address(state["team_repo"])


def _configure_profile(parser: argparse.ArgumentParser) -> None:
    from tugboat import profile

    actions = parser.add_subparsers(dest="profile_command", metavar="<action>", required=True)
    show = actions.add_parser(
        "show",
        help="Print the project profile this machine works from",
        description="Print the project profile this machine works from: the approved one, or this machine's own proposal while it waits for its merge. Needs no network.",
    )
    show.add_argument("--read-only", action="store_true", help="leave the local proposal file unchanged")
    criteria = actions.add_parser(
        "set-criteria",
        help="Save where the project's stories keep their acceptance criteria",
        description="Save where the project's stories keep their acceptance criteria. The change goes to the team repo as a pull request that a person merges. "
        "An agent runs this at the end of the skill `tug-criteria-source`, after the developer picked.",
    )
    criteria.add_argument("--kind", required=True, choices=[value for value, _ in profile.CRITERIA_KINDS], help="a tracker field, a headed section in the story's text, or a task list in the story's text")
    criteria.add_argument("--name", required=True, help="the field's name, or the heading's text. For a task list under no heading: body")
    criteria.add_argument("--yes", action="store_true", help="open the pull request without being asked")
    for action in (show, criteria):
        action.add_argument("--team-repo", metavar="ADDRESS", help="the team repo. Not needed inside an app repo that Tugboat was set up in.")


def _profile(args: argparse.Namespace) -> int:
    from tugboat import paths, profile, sync, teampr

    if args.profile_command == "show" and not args.team_repo:
        from tugboat import layerinit, layersync
        from tugboat.strict_json import read_json_file

        repo = layerinit.current()
        if repo and (repo / layersync.PROJECT_PROFILE).is_file():
            layersync.active(repo)
            print("Project choices from the application. Shared approvals remain under Team control.")
            print("\n".join(profile.describe(formats.validate_profile(read_json_file(repo / layersync.PROJECT_PROFILE)))))
            return EXIT_OK
    address = _team_repo_of(args.team_repo)
    if args.profile_command == "show":
        if not (paths.team_repo_clone(address) / ".git").exists():
            raise TugError(f"this machine has no copy of the team repo {address.url} yet. Run `tug sync` first.")
        working = profile.load(address, read_only=args.read_only)
        if working.note:
            print(working.note)
        if working.profile is None:
            print("This project has no profile yet. `tug init`, run in an app repo in a terminal, creates it.")
            return EXIT_ERROR
        if working.pending is None:
            print(f"Project profile, approved in the team repo {address.slug}:")
        else:
            print(f"Project profile, as this machine proposed it. It waits for its merge: {profile.where(working.pending)}")
        print("\n".join(profile.describe(working.profile)))
        return EXIT_OK

    report = sync.sync_team_repo(address)
    if not report.usable:
        raise TugError(f"the team repo could not be reached, and this machine has no copy of it ({report.error}). Nothing was saved.")
    working = profile.load(address)
    if working.note:
        print(working.note)
    if working.profile is None:
        raise TugError("this project has no profile yet. `tug init`, run in an app repo in a terminal, creates it. Nothing was saved.")
    proposed = profile.with_criteria_source(working.profile, kind=args.kind, name=args.name)
    words = profile.source_words(proposed["tracker"]["criteria_source"])
    needs_proposal, pending, note = profile.plan(address, working, proposed)
    if note:
        print(note)
    if not needs_proposal:
        print(f"Already saved: acceptance criteria are read from {words}.")
        if pending is not None:
            print(f"The change waits for its merge: {profile.where(pending)}")
        return EXIT_OK
    if profile.below_minimum(working.approved):
        raise TugError(f"this project needs tug {profile.minimum(working.approved)} or newer, and this is {installed_version()}. Update `tug` first. Nothing was saved.")

    print(f"Acceptance criteria will be read from {words}.")
    print(f"The profile changes only through a pull request in the team repo {address.slug}.")
    if pending is not None and pending.branch:
        print(f"The new pull request replaces this machine's earlier proposal. Close that one: {profile.where(pending)}")
    if not args.yes:
        if not sys.stdin.isatty():
            raise TugError("a pull request needs a person to confirm it. Run this in a terminal, or pass --yes. Nothing was saved.")
        if input("Open this pull request? [y/N] ").strip().lower() not in {"y", "yes"}:
            raise TugError("stopped. Nothing was saved.")
    pending, proposal, failure = profile.propose(address, working, proposed, title="Set where acceptance criteria are read from", origin="Proposed by `tug profile set-criteria`.")
    if proposal is None:
        print(f"The pull request could not be made: {failure}")
        print("The choice is kept on this machine. Run the same command again to propose it.")
        return EXIT_ERROR
    print(teampr.render(proposal))
    print("Until the merge, Tugboat works from its own copy of the profile on this machine.")
    return EXIT_OK


def _team_propose(args: argparse.Namespace) -> int:
    from pathlib import Path

    from tugboat import teampr

    address = _team_repo_of(args.team_repo)

    changes: dict[str, bytes | None] = {}
    for item in args.file:
        team_path, separator, local = item.partition("=")
        if not separator or not team_path or not local:
            raise TugError(f"--file must look like TEAM_PATH=LOCAL_FILE (got '{item}')")
        try:
            changes[team_path] = Path(local).read_bytes()
        except OSError as error:
            raise TugError(f"cannot read {local}: {error.strerror or error}") from error
    for team_path in args.remove:
        changes[team_path] = None
    body = args.body
    if args.body_file:
        try:
            body = Path(args.body_file).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as error:
            raise TugError(f"cannot read {args.body_file}: {error}") from error

    if not args.yes:
        print(f"This opens a pull request in {address.slug}: {args.title}")
        for team_path, content in changes.items():
            print(f"  {'remove' if content is None else 'write '} {team_path}")
        if not sys.stdin.isatty():
            raise TugError("a pull request needs a person to confirm it. Run this in a terminal, or pass --yes. Nothing was proposed.")
        if input("Open this pull request? [y/N] ").strip().lower() not in {"y", "yes"}:
            raise TugError("stopped. Nothing was proposed.")
    print(teampr.render(teampr.propose(address, title=args.title, body=body, changes=changes)))
    return EXIT_OK


def _team_upgrade(args: argparse.Namespace) -> int:
    from tugboat import contractupgrade, paths, profile, sync, teampr

    address = _team_repo_of(args.team_repo)
    report = sync.sync_team_repo(address)  # the newest profile and marker
    if not report.usable:
        raise TugError(f"the team repo could not be reached ({report.error}). Nothing was proposed.")
    clone = paths.team_repo_clone(address)
    if args.raise_minimum:
        proposed = contractupgrade.raise_minimum(clone)
        title = f"Raise the minimum tug version to {installed_version()}"
        lines = profile.changes(profile.approved(clone), proposed)
        body = (
            "The first step of the move to team repo contract version 2. "
            f"tug {contractupgrade.READS_CONTRACT_2} and newer read version 2; an older tug would stop at sync after the move.\n\n"
            + "\n".join(f"- {line}" for line in lines)
            + "\n\nAfter the merge, each sync tells a teammate whose tug is older. When every teammate has updated, `tug team upgrade` proposes the move itself."
        )
        changes = {profile.FILE: profile.to_bytes(proposed)}
    else:
        move = contractupgrade.switch(clone)
        title, body, changes, lines = move.title, move.body, move.changes, list(move.lines)
    if not args.yes:
        print(f"This opens a pull request in {address.slug}: {title}")
        for line in lines:
            print(f"  {line}")
        if not sys.stdin.isatty():
            raise TugError("a pull request needs a person to confirm it. Run this in a terminal, or pass --yes. Nothing was proposed.")
        if input("Open this pull request? [y/N] ").strip().lower() not in {"y", "yes"}:
            raise TugError("stopped. Nothing was proposed.")
    print(teampr.render(teampr.propose(address, title=title, body=body, changes=dict(changes), name="contract-2", upgrade=not args.raise_minimum)))
    if args.raise_minimum:
        print("Next: when it is merged and every teammate has updated, run `tug team upgrade`.")
    else:
        print("Next: merge it when every teammate has updated. Each machine's next sync then works with contract version 2.")
    return EXIT_OK


def _configure_doctor(parser: argparse.ArgumentParser) -> None:
    from tugboat import observed

    parser.add_argument("action", nargs="?", choices=("observe", "tracker"), help="`tracker`: check project access and field metadata. `observe`: the check an agent runs with its shell tool inside a session, through the skill `tug-setup-check`")
    parser.add_argument("--file", metavar="FILE", help="with tracker: diagnostic JSON or - for standard input")
    parser.add_argument("--surface", choices=observed.SURFACES, help="with `observe`: the agent tool the session runs in")
    parser.add_argument("--tracker", choices=observed.ANSWERS, default=observed.NONE, help="with `observe`: whether the tracker connection answered when the agent tried it")
    parser.add_argument("--github", choices=observed.ANSWERS, default=observed.NONE, help="with `observe`: whether the GitHub connection answered when the agent tried it")


def _doctor(args: argparse.Namespace) -> int:
    from tugboat import doctor

    if args.action == "tracker":
        from tugboat import profile, trackercheck

        current = profile.load(_team_repo_of(None)).profile
        if current is None:
            raise TugError("tracker diagnostics require a project profile")
        passed, text = trackercheck.diagnose(current, _local_json(args.file or "-"))
        print(text)
        return EXIT_OK if passed else EXIT_ERROR
    if args.file is not None:
        raise TugError("--file requires tug doctor tracker")
    if args.action == "observe":
        if not args.surface:
            raise TugError("`tug doctor observe` needs --surface: claude-code, copilot-cli, copilot-vscode, or codex.")
        worked, text = doctor.observe(".", args.surface, args.tracker, args.github)
        print(text)
        return EXIT_OK if worked else EXIT_ERROR
    from tugboat import layerinit
    repo = layerinit.current()
    if repo:
        return layerinit.check(repo, args.surface)
    report = doctor.run(".")
    print(doctor.render(report))
    return EXIT_ERROR if report.failed else EXIT_OK


def _configure_checks(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", metavar="ACTION", required=True)
    new = actions.add_parser("new", help="write the build and test profile `tugboat-checks.json`, from what is in the repo", description="Write the build and test profile `tugboat-checks.json` at the root of this app repo, from what Tugboat finds in it. An option names what it cannot find or should not guess. Never replaces the file. You look at it and commit it.")
    new.add_argument("--platform", choices=("ios", "android"), help="only when the project profile does not name this repo's platform")
    ios = new.add_argument_group("iOS")
    ios.add_argument("--project", metavar="PATH", help="the .xcodeproj or .xcworkspace, from the repo root")
    ios.add_argument("--scheme", metavar="NAME", help="a shared scheme")
    ios.add_argument("--test-target", metavar="NAME", help="the unit test target the scheme runs")
    ios.add_argument("--destination", metavar="TEXT", help='where the tests run, such as "platform=iOS Simulator,name=iPhone 17"')
    android = new.add_argument_group("Android")
    android.add_argument("--gradle-wrapper", metavar="PATH", help="the `gradlew` script, from the repo root")
    android.add_argument("--jdk", metavar="N", type=int, help="the JDK version that runs Gradle, such as 21")
    android.add_argument("--module", metavar="PATH", help="the Gradle module of the app, such as :app")
    android.add_argument("--variant", metavar="NAME", help="the variant to build and test, such as debug (the default)")
    own = new.add_argument_group("the repo's own commands", "Where the repo has its own command for a step, give it here, as you would type it. A step not given runs Tugboat's command, made from the fields.")
    for step in ("build", "test", "lint"):
        own.add_argument(f"--{step}", metavar="COMMAND", help=f"the repo's own {step} command")
    actions.add_parser("show", help="check the build and test profile and print what each check runs", description="Check `tugboat-checks.json` and print what it names and the command each check runs. Reads only. `tug doctor` checks the toolchain it names.")
    size = actions.add_parser("size", help="compare the change with the size limits in the team's rules")
    size.add_argument("--base", metavar="REF", help="compare the tracked working tree with this commit or branch")
    size.add_argument("--key", metavar="KEY", help="the task, when this machine holds more than one")
    run = actions.add_parser("run", help="run the build, test, and lint of the profile, and record the results for your task", description="Run the steps of `tugboat-checks.json` from the repo root, and give each a result: passed, failed, blocked, or untested. The output goes to a log on this machine. The results are recorded for the task this machine holds in the repo, when tracked files have no uncommitted change. A test run can take many minutes.")
    run.add_argument("--step", action="append", choices=("build", "test", "lint"), help="run only this step; give it more than once for more")
    run.add_argument("--key", metavar="KEY", help="the task to record the results for, when this machine holds more than one")
    run.add_argument("--minutes", type=float, metavar="N", help="the time limit of each step. Build 30, test 60, lint 15 when not given.")
    run.add_argument("--surface", choices=sorted(formats.SURFACES), help="the agent tool that runs it, given together with --session")
    run.add_argument("--session", metavar="ID", help="the agent session that runs it, given together with --surface")


def _checks(args: argparse.Namespace) -> int:
    import shlex

    from tugboat import apprepo, checksprofile, detect, doctor, hostfiles, teamcopy
    from tugboat.address import parse_team_repo_address
    from tugboat.errors import DataError

    repo = apprepo.find_app_repo(".")
    if args.action == "size":
        from tugboat import changesize

        state = teamcopy.read_state(repo)
        if state is None:
            raise TugError("this folder is not set up with Tugboat. Run `tug init` first.")
        address = parse_team_repo_address(state["team_repo"])
        for line in changesize.inspect(repo, address, base=args.base, key=args.key, show_within=True):
            print(line)
        return EXIT_OK
    if args.action == "run":
        from tugboat import changesize, checkrun

        if (args.session is None) != (args.surface is None):
            raise TugError("give --session and --surface together, or neither.")
        try:
            build = checksprofile.load(repo)
        except DataError as error:
            raise TugError(f"the build and test profile cannot be used: {error}.") from error
        if build is None:
            raise TugError(f"this repo has no {checksprofile.FILE}. `tug checks new` writes it.")
        state = teamcopy.read_state(repo)
        if state is None:
            raise TugError("this folder is not set up with Tugboat. Run `tug init` first.")
        address = parse_team_repo_address(state["team_repo"])
        for line in changesize.inspect(repo, address, key=args.key):
            print(line)
        from tugboat.gitrun import git

        remote = detect.remote_address(repo)
        candidate = git("rev-parse", "HEAD", cwd=repo)
        outcomes = checkrun.run(repo, build, remote.slug if remote else repo.name, only=tuple(args.step or ()), minutes=args.minutes)
        print(checkrun.record(repo, address, outcomes, key=args.key, session=args.session, surface=args.surface, candidate=candidate))
        _print_reassessment(repo, address, args.key)
        return EXIT_OK
    if args.action == "show":
        try:
            build = checksprofile.load(repo)
        except DataError as error:
            raise TugError(f"the build and test profile cannot be used: {error}.") from error
        if build is None:
            raise TugError(f"this repo has no {checksprofile.FILE}. `tug checks new` writes it.")
        print(checksprofile.render(build))
        return EXIT_OK

    if checksprofile.path(repo).exists():
        raise TugError(f"{checksprofile.FILE} is already in this repo. Tugboat does not replace it: change it by hand, and `tug checks show` checks it.")
    platform = args.platform
    if platform is None:
        state = teamcopy.read_state(repo)
        if state is not None:
            platform = hostfiles.repo_platform(repo, parse_team_repo_address(state["team_repo"]))
    if platform is None:
        try:
            platform = detect.detect(repo).platform
        except TugError as error:
            raise TugError(f"this repo's platform is not known: {error} Give --platform.") from error

    def command(text: str | None, option: str) -> list[str] | None:
        if text is None:
            return None
        try:
            words = shlex.split(text)
        except ValueError as error:
            raise TugError(f"--{option} could not be read as a command: {error}.") from error
        if not words:
            raise TugError(f"--{option} is empty.")
        return words

    commands = {step: command(getattr(args, step), step) for step in checksprofile.STEPS}
    if platform == "ios":
        project = args.project or checksprofile.find_xcode_project(repo)
        if not (repo / project).is_dir():
            raise TugError(f"{project} is not in this repo.")
        scheme = args.scheme or checksprofile.choose_scheme(repo, project)
        if args.destination:
            destination = args.destination
        else:
            worked, output = doctor.program_stdout(["xcrun", "simctl", "list", "devices", "available", "-j"])
            destination = checksprofile.choose_destination(output if worked else None)
        fields: dict[str, object] = {"project": project, "scheme": scheme, "test_target": args.test_target or checksprofile.choose_test_target(repo, project, scheme), "destination": destination}
        if commands["lint"] is None and (repo / ".swiftlint.yml").is_file():
            commands["lint"] = ["swiftlint", "lint"]
    else:
        wrapper = args.gradle_wrapper or checksprofile.find_gradle_wrapper(repo)
        root = (repo / wrapper).parent
        jdk = args.jdk
        if jdk is None:
            jdk = _java_on_this_machine() or checksprofile.jdk_in_build_files(root)
        if jdk is None:
            raise TugError("the JDK that runs Gradle is not known: no Java answers here, and the build files name no toolchain. Give --jdk, such as --jdk 21.")
        fields = {"gradle_wrapper": wrapper, "jdk": jdk, "module": args.module or checksprofile.find_module(root), "variant": args.variant or "debug"}
    profile = {"schema": checksprofile.SCHEMA, "platform": platform, platform: fields, "commands": commands}
    try:
        file = checksprofile.write(repo, profile)
    except DataError as error:
        raise TugError(f"the build and test profile was not written: {error}.") from error
    print(f"Wrote {file.name}.")
    print("")
    print(checksprofile.render(checksprofile.validate(profile)))
    print("")
    print("Look at it, change what is wrong, and commit it. `tug doctor` checks the toolchain it names.")
    return EXIT_OK


def _java_on_this_machine() -> int | None:
    """The version of the Java that `./gradlew` would use here. None when no Java answers."""
    from tugboat import checksprofile, doctor

    home = os.environ.get("JAVA_HOME")
    program = os.path.join(home, "bin", "java") if home else doctor.find_program("java")
    if not program or (home and not os.path.isfile(program)):
        return None
    worked, line = doctor.program_output([program, "-version"])
    return checksprofile.java_major(line) if worked else None


def _configure_signing(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", metavar="ACTION", required=True)
    team = "the team repo's address. Not needed inside an app repo that is set up."
    use = actions.add_parser("use", help="pick the SSH key this machine signs with, for the team repo only", description="Tell Git, inside Tugboat's clone of the team repo only, to sign with this SSH key. Your other repos keep their own signing. Tugboat reads the public key and never the private one.")
    use.add_argument("key", metavar="PUBLIC_KEY_FILE", help="the public key of an SSH key you have, such as ~/.ssh/id_ed25519.pub")
    use.add_argument("--team-repo", metavar="ADDRESS", help=team)
    propose = actions.add_parser("propose", help="open the pull request that adds this machine's key to the team repo", description="Open a pull request in the team repo that adds this machine's public signing key to the `signers` file, beside your GitHub account. A person merges it.")
    propose.add_argument("--login", metavar="ACCOUNT", help="your GitHub account name. Asked from `gh` when not given.")
    propose.add_argument("--team-repo", metavar="ADDRESS", help=team)
    propose.add_argument("--yes", action="store_true", help="open the pull request without being asked")
    check = actions.add_parser("check", help="sign a test commit, and ask GitHub whether signed commits are required", description="Sign one test commit and verify it against the team repo's `signers`. Then ask GitHub whether the team repo requires signed commits on `main` and `records`, and whether this key is a signing key of your account. `tug doctor` shows what this saw.")
    check.add_argument("--team-repo", metavar="ADDRESS", help=team)


def _signing(args: argparse.Namespace) -> int:
    from tugboat import paths, signing, sync, teampr
    from tugboat.errors import DataError
    from tugboat.gitrun import GitError

    address = _team_repo_of(args.team_repo)
    clone = paths.team_repo_clone(address)
    if args.action != "use":
        report = sync.sync_team_repo(address)  # the newest list of keys
        if not report.usable:
            raise TugError(f"the team repo could not be reached ({report.error})")
    if not (clone / ".git").exists():
        raise TugError(f"this machine has no copy of the team repo {address.url} yet. Run `tug sync` first.")

    if args.action == "use":
        key = signing.use_key(clone, args.key)
        print(f"Git now signs with this key inside Tugboat's clone of {address.slug}: {key.key_type}, from {args.key}.")
        print("Nothing else on this machine changed. Your other repos keep their own signing.")
        print("Next:")
        print("1. Add the same public key to your GitHub account as a signing key: Settings, SSH and GPG keys, New SSH key, key type \"Signing Key\".")
        print("2. Run `tug signing propose`. It opens the pull request that adds the key to the team repo.")
        print("3. After the merge, run `tug signing check`.")
        return EXIT_OK

    setup = signing.machine_setup(clone)
    if setup.key is None:
        raise TugError(f"this machine has no signing key for the team repo: {setup.problem}. Pick one with `tug signing use ~/.ssh/<key>.pub`.")
    try:
        signers = signing.team_signers(clone) or []
    except DataError as error:
        raise TugError(f"the team repo's `{signing.SIGNERS_FILE}` file cannot be used: {error}") from error
    program = signing.gh_program()

    if args.action == "propose":
        login = args.login
        if not login and program:
            try:
                login = signing.run_process([program, "api", "user", "--jq", ".login"], action="gh", timeout=signing.GH_TIMEOUT).strip()
            except GitError:
                login = None
        if not login:
            raise TugError("which GitHub account is this key for? Pass --login ACCOUNT.")
        content = signing.with_signer(signing.signers_text(clone), login, setup.key)
        title = f"Add a signing key of {login}"
        body = (
            f"Adds one public SSH signing key ({setup.key.key_type}) for the GitHub account {login}.\n\n"
            "Task records that this key signs will count as written by that account.\n\n"
            f"Before you merge: check that the key is a signing key of the account. `gh api users/{login}/ssh_signing_keys` lists them, and the list is public."
        )
        if not args.yes:
            print(f"This opens a pull request in {address.slug}: {title}")
            print(f"  write  {signing.SIGNERS_FILE} (one more line: {login}, {setup.key.key_type})")
            if not sys.stdin.isatty():
                raise TugError("a pull request needs a person to confirm it. Run this in a terminal, or pass --yes. Nothing was proposed.")
            if input("Open this pull request? [y/N] ").strip().lower() not in {"y", "yes"}:
                raise TugError("stopped. Nothing was proposed.")
        print(teampr.render(teampr.propose(address, title=title, body=body, changes={signing.SIGNERS_FILE: content.encode("utf-8")})))
        return EXIT_OK

    # check
    failed = False
    login = signing.login_of(signers, setup.key)
    if login is None:
        failed = True
        print(f"Failed: this machine's key is not in the team repo's `{signing.SIGNERS_FILE}`. `tug signing propose` opens the pull request that adds it.")
    else:
        print(f"Passed: the team repo's `{signing.SIGNERS_FILE}` gives this machine's key to the GitHub account {login}.")
    signed, sentence = signing.test_signature(clone)
    worked = signed and login is not None
    print(f"{'Passed' if worked else 'Failed'}: {sentence}.")
    failed = failed or not worked
    results: dict = {"login": login, "signature": worked, "branches": None, "account_key": None}
    if not program:
        print("Untested: the GitHub command-line tool `gh` is not installed, so GitHub was not asked.")
    else:
        try:
            branches = signing.required_signatures(address, program)
            results["branches"] = branches
            for branch, required in branches.items():
                print(f"{'Passed' if required else 'Failed'}: GitHub {'requires' if required else 'does not require'} signed commits on the branch '{branch}' of {address.slug}.")
                failed = failed or not required
            if login is not None:
                has = signing.account_has_key(login, setup.key, program)
                results["account_key"] = has
                print(f"{'Passed' if has else 'Failed'}: the key {'is' if has else 'is not'} a signing key of the GitHub account {login}.")
                failed = failed or not has
        except (GitError, DataError) as error:
            print(f"Untested: GitHub could not be asked ({getattr(error, 'reason', error)}).")
    signing.save_check(address, setup.key, results)
    print("`tug doctor` shows this result for 30 days.")
    return EXIT_ERROR if failed else EXIT_OK


def _configure_records(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", metavar="ACTION", required=True)
    team = "the team repo's address. Not needed inside an app repo that is set up."
    status = actions.add_parser("status", help="list the task records on this machine that are not published, and what holds any back", description="List the task records on this machine that are not published yet: those ready to publish, and those held back with the reason. Reads only, and needs no network.")
    status.add_argument("--team-repo", metavar="ADDRESS", help=team)
    publish = actions.add_parser("publish", help="publish the ready records to the team repo, after you confirm", description="Commit the ready task records in one commit signed with this machine's key, and push it to the team repo's `records` branch. Asks first. When another machine publishes at the same moment, it goes again on top of what that machine pushed.")
    publish.add_argument("--yes", action="store_true", help="publish without being asked. For an agent, once the developer said yes in the session.")
    publish.add_argument("--team-repo", metavar="ADDRESS", help=team)
    discard = actions.add_parser("discard", help="delete one record that was held back, so that a clean one can take its place", description="Delete one unpublished task record that the checks held back. Asks first, in a terminal: an agent cannot run it. A record is never edited, so the way out of a record with a secret is a new record, and this deletes the old one.")
    discard.add_argument("path", metavar="PATH", help="the record's path, as `tug records status` lists it")
    discard.add_argument("--team-repo", metavar="ADDRESS", help=team)
    history = actions.add_parser("history", help="review verified published records for one task, including removed records")
    history.add_argument("key", metavar="KEY", help="the task key")
    history.add_argument("--team-repo", metavar="ADDRESS", help=team)
    history.add_argument("--app-repo", metavar="OWNER/REPO", help="only show records for this app")
    history.add_argument("--before", metavar="YYYY-MM-DD", help="only show records dated before this UTC day")
    history.add_argument("--limit", type=int, default=30, metavar="N", help="show up to this many records (default 30, maximum 100)")
    history.add_argument("--show", metavar="ID", help="show the contents of one verified record")


def _records(args: argparse.Namespace) -> int:
    from tugboat import publish, recordcheck, sync

    from tugboat import layerinit, localtasks
    repo = layerinit.current() if not args.team_repo else None
    if repo and not layerinit.connected_team(repo):
        if args.action in ("status", "history"):
            if args.action == "history" and (args.app_repo or args.before or args.show or args.limit != 30):
                raise TugError("Published record filters require Team setup.")
            localtasks.show(repo, getattr(args, "key", None))
            return EXIT_OK
        raise TugError("Publishing and shared record changes require Team setup. Local history stays private.")
    address = _team_repo_of(args.team_repo)
    if args.action == "history":
        from tugboat import recordhistory

        task = recordhistory.task_of(address, args.key)
        history = recordhistory.read(address, task, app=args.app_repo, before=args.before, limit=args.limit, show=args.show)
        print(recordhistory.render(history, task, show=args.show is not None))
        if history.records and not args.show:
            print(f"Local task page in a configured app repo: tug task report {task['key']}")
        return EXIT_ERROR if args.show is not None and not history.records else EXIT_OK
    if args.action == "status":
        from tugboat import expire, recordstore, recordverify

        listing = recordstore.read_all(address)
        old = expire.notice(address, listing)
        lines = [publish.render_plan(address, publish.plan(address)), *recordverify.render(recordverify.load(address, listing=listing)), *([old] if old else [])]
        print("\n".join(lines))
        return EXIT_OK

    if args.action == "discard":
        # The developer, and only the developer: no option skips the question, and an agent's shell is no terminal.
        if not sys.stdin.isatty():
            raise TugError("discarding a record needs the developer to confirm it in a terminal. Nothing was deleted.")
        result = recordcheck.check_one(address, args.path)
        reasons = result.reasons if isinstance(result, recordcheck.Held) else ()
        print(f"This deletes the unpublished record {args.path}.")
        for reason in reasons:
            print(f"  Held back because {reason}.")
        if input("Delete it? [y/N] ").strip().lower() not in {"y", "yes"}:
            raise TugError("stopped. Nothing was deleted.")
        recordcheck.discard(address, args.path)
        print(f"Deleted {args.path}.")
        return EXIT_OK

    # publish: first the newest team repo, for the signing keys and the minimum version
    report = sync.sync_team_repo(address)
    if not report.usable:
        raise TugError(f"the team repo could not be reached, so nothing was published ({report.error}). The records stay on this machine.")
    found = publish.plan(address)
    print(publish.render_plan(address, found))
    if found.stop:
        return EXIT_ERROR
    if not found.ready and not found.pending:
        return EXIT_OK
    count = len(found.ready) + len(found.pending)
    if not args.yes:
        if not sys.stdin.isatty():
            raise TugError("publishing needs the developer to confirm it. Run this in a terminal, or pass --yes once the developer said yes. Nothing was published.")
        if input(f"Publish {count} record{'' if count == 1 else 's'} to the team repo, where the whole team reads them? [y/N] ").strip().lower() not in {"y", "yes"}:
            raise TugError("stopped. Nothing was published. The records stay on this machine.")
    done = publish.publish(address, found)
    again = "" if done.tries == 1 else f" Other machines published at the same moment, so it took {done.tries} tries."
    print(f"Published {len(done.files)} record{'' if len(done.files) == 1 else 's'} to the `records` branch of {address.slug}, in the signed commit {done.commit[:12]}.{again}")
    return EXIT_OK


def _configure_expire(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--team-repo", metavar="ADDRESS", help="the team repo's address. Not needed inside an app repo that is set up.")


def _expire(args: argparse.Namespace) -> int:
    from tugboat import expire, recordverify, sync

    address = _team_repo_of(args.team_repo)
    # First the newest team repo and records: the signing keys, the minimum version, and what other machines removed already.
    report = sync.sync_team_repo(address)
    if not report.usable:
        raise TugError(f"the team repo could not be reached, so nothing was removed ({report.error}).")
    fetched = recordverify.fetch(address)
    if fetched.note:
        print(f"Note: {fetched.note}.")
    found = expire.plan(address)
    print(expire.render_plan(address, found))
    if found.stop:
        return EXIT_ERROR
    if not found.expired:
        return EXIT_OK
    # A teammate, and only a teammate: no option skips the question, and an agent's shell is no terminal.
    if not sys.stdin.isatty():
        raise TugError("removing task records from the team repo needs a teammate to confirm it in a terminal. Nothing was removed.")
    count = len(found.expired)
    question = f"Remove {count} record{'' if count == 1 else 's'} from the `records` branch, for the whole team? They stay in its Git history. [y/N] "
    if input(question).strip().lower() not in {"y", "yes"}:
        raise TugError("stopped. Nothing was removed.")
    done = expire.expire(address, found)
    if done.commit is None:
        print("Other machines had removed them already. Nothing more to do.")
        return EXIT_OK
    again = "" if done.tries == 1 else f" Other machines published at the same moment, so it took {done.tries} tries."
    print(f"Removed {len(done.files)} record{'' if len(done.files) == 1 else 's'} from the `records` branch of {address.slug}, in the signed commit {done.commit[:12]}.{again}")
    if len(done.files) < count:
        print(f"Other machines had removed {count - len(done.files)} of them already.")
    return EXIT_OK


def _local_json(filename: str) -> object:
    from tugboat.strict_json import MAX_BYTES, parse_json, read_json_file

    if filename != "-":
        return read_json_file(filename)
    text = sys.stdin.read(MAX_BYTES + 1)
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise TugError("the JSON input is too large")
    return parse_json(text)


def _configure_stories(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", metavar="ACTION", required=True)
    team = "the team repo's address. Not needed inside an app repo that is set up."
    candidates = actions.add_parser("criteria-sources", help="show competing criteria locations from a local JSON sample")
    candidates.add_argument("--file", default="-")
    save = actions.add_parser("save", help="keep the assigned stories that the agent read from the tracker", description="Check the developer's assigned stories, as JSON from the agent, and keep them on this machine with the time they were read. Run by the skill `tug-pick-story`. Reads standard input when no file is given.")
    save.add_argument("--file", metavar="FILE", default="-", help="the JSON file, or - for standard input (the default)")
    save.add_argument("--team-repo", metavar="ADDRESS", help=team)
    comment = actions.add_parser("comment-adf", help="convert a draft to a Jira rich-text document locally. Posts nothing.")
    comment.add_argument("--file", metavar="FILE", default="-", help="draft text, or - for standard input")
    draft = actions.add_parser("comment-draft", help="prepare a local tracker comment for manual posting")
    draft.add_argument("key", metavar="KEY")
    draft.add_argument("--file", default="-", help="draft text, or - for standard input")
    draft.add_argument("--adf", action="store_true", help="preview the final Jira document")
    inspect = actions.add_parser("inspect", help="review story links, prerequisites, hierarchy and affected app repositories")
    inspect.add_argument("key", metavar="KEY")
    inspect.add_argument("--team-repo", metavar="ADDRESS", help=team)
    inspect.add_argument("--file", metavar="FILE", default="-", help="story evidence as JSON, or - for standard input")
    changes = actions.add_parser("changes", help="compare fresh story fields with the last verified local read")
    changes.add_argument("key", metavar="KEY")
    sprint = actions.add_parser("sprint", help="check workload, capacity and deadlines for active sprints or iterations")
    sprint.add_argument("--date", metavar="YYYY-MM-DD", help="assessment date for sprint risks (default: today)")
    sprint.add_argument("--sprint", metavar="NAME", help="one active sprint or iteration")
    standup = actions.add_parser("standup", help="draft a stand-up from tracker activity and local Git history")
    standup.add_argument("--date", metavar="YYYY-MM-DD", help="today in local time (default: current date)")
    release = actions.add_parser("release", help="check commit, review and QA evidence for a fix version or milestone")
    release.add_argument("version", metavar="VERSION")
    fields = actions.add_parser("fields", help="suggest custom field mappings from tracker metadata")
    discussion = actions.add_parser("discussion", help="identify new or edited comments since the last complete read")
    discussion.add_argument("key", metavar="KEY")
    progress = actions.add_parser("progress", help="show recorded work, pull requests and QA handoffs across app repositories")
    progress.add_argument("key", metavar="KEY")
    progress.add_argument("--team-repo", metavar="ADDRESS", help=team)
    refine = actions.add_parser("refine", help="review a story for gaps, ambiguities and possible conflicts")
    split = actions.add_parser("split", help="suggest subtasks from platforms, components and acceptance criteria")
    bugs = actions.add_parser("related-bugs", help="rank supplied defects by links, files, components and title terms")
    for action in (refine, split, bugs):
        action.add_argument("key", metavar="KEY")
    for action in (refine, split, bugs, fields, discussion, changes, sprint, standup, release):
        if action is not standup:
            action.add_argument("--team-repo", metavar="ADDRESS", help=team)
        action.add_argument("--file", metavar="FILE", default="-", help="fresh tracker JSON, or - for standard input")
    standup.set_defaults(team_repo=None)
    query = actions.add_parser("jql", help="print the Jira query for assignments or a report")
    query.add_argument("--project", metavar="KEY", help="restrict the search to one configured Jira project")
    query.add_argument("--report", choices=("sprint", "standup", "release"), help="include completed work and use the report scope")
    query.add_argument("--team-repo", metavar="ADDRESS", help=team)
    listing = actions.add_parser("list", help="filter saved stories without a network connection",
                                 description="Show saved assignments and their age. Combine filters to require every match. Epic, milestone and repo match part of a name. Other filters match exact names. All ignore case.")
    for action in (listing, query):
        action.add_argument("--active-sprint", action="store_true", help="Jira only: any active sprint")
        action.add_argument("--sprint", metavar="NAME", help="Jira only: sprint name")
        action.add_argument("--component", metavar="NAME", help="Jira only: any matching component")
        action.add_argument("--issue-type", "--type", metavar="NAME", help="issue type, such as Bug")
        action.add_argument("--priority", metavar="NAME", help="priority, such as High")
        action.add_argument("--status", metavar="NAME", help="tracker status, such as In Progress")
        action.add_argument("--fix-version", "--release", metavar="NAME", help="Jira only: any matching fix version")
    from tugboat.stories import PHASES

    listing.add_argument("--phase", choices=sorted(PHASES), help="workflow phase across tracker statuses")
    listing.add_argument("--epic", metavar="TEXT")
    listing.add_argument("--milestone", metavar="TEXT")
    listing.add_argument("--repo", metavar="TEXT", help="GitHub only: the repo of the issue")
    listing.add_argument("--project", metavar="KEY", help="Jira only: exact project key, such as SHOP")
    listing.add_argument("--team-repo", metavar="ADDRESS", help=team)
    show = actions.add_parser("show", help="print the task record of one kept story, in the shape both trackers share", description="Print the task record of one kept story as JSON: its tracker and key, and its title, link, epic, and milestone.")
    show.add_argument("key", metavar="KEY", help="SHOP-123 for Jira, owner/name#123 for GitHub")
    show.add_argument("--team-repo", metavar="ADDRESS", help=team)


def _story_checkout(address):
    """Only use observations from a checkout configured for this team."""
    from tugboat import apprepo, teamcopy
    from tugboat.address import parse_team_repo_address

    try:
        repo = apprepo.find_app_repo(".")
        state = teamcopy.read_state(repo)
        if state and parse_team_repo_address(state["team_repo"]) == address:
            return repo
    except TugError:
        pass
    return None


def _stories(args: argparse.Namespace) -> int:
    import json
    from pathlib import Path

    from tugboat import profile, stories
    from tugboat.errors import DataError
    from tugboat.strict_json import parse_json

    if args.action == "criteria-sources":
        from tugboat import trackercheck
        from tugboat.strict_json import pretty_json

        print(pretty_json(trackercheck.criteria_candidates(_local_json(args.file))), end="")
        return EXIT_OK
    if args.action in ("comment-adf", "comment-draft"):
        from tugboat import jira
        from tugboat.strict_json import MAX_BYTES, pretty_json

        try:
            if args.file == "-":
                text = sys.stdin.read(MAX_BYTES + 1)
            else:
                with Path(args.file).open(encoding="utf-8") as draft:
                    text = draft.read(MAX_BYTES + 1)
        except (OSError, UnicodeError) as error:
            raise TugError(f"cannot read the draft comment: {error}") from error
        if len(text.encode("utf-8")) > MAX_BYTES:
            raise DataError("the draft comment is too large")
        if args.action == "comment-draft":
            from tugboat import comments, observed

            address = _team_repo_of(None)
            current = profile.load(address, read_only=True).profile
            repo = _story_checkout(address)
            if not current or not repo:
                raise TugError("A configured app repository and tracker profile are required.")
            prepared = comments.prepare(current, args.key, text, adf=args.adf)
            probe = observed.fresh_probe(repo, event="draft_probe")
            if probe:
                surface, session, _ = probe
                print(comments.capability(repo, surface, session).report())
                comments.deliver(repo, surface, session or "", prepared)
            else:
                print("No current command hook verified. Manual posting only.")
            print(f"Manual draft for {prepared.key}. Nothing posted.")
            print(prepared.text)
            if prepared.adf:
                print(prepared.adf)
            return EXIT_OK
        print(pretty_json(jira.comment_document(text)), end="")
        return EXIT_OK

    address = _team_repo_of(args.team_repo)
    if args.action in ("list", "jql"):
        filters = stories.Filters(**{key: getattr(args, key) for key in stories.Filters._fields})
    if args.action in ("save", "jql", "inspect", "changes", "sprint", "standup", "release", "fields", "discussion", "progress", "refine", "split", "related-bugs"):
        working = profile.load(address)
        if working.profile is None:
            raise TugError("this project has no profile yet, so its tracker is not known. `tug init` creates it.")
        if args.action in ("split", "refine"):
            from tugboat import refinement

            print(refinement.review(working.profile, args.key, _local_json(args.file), split=args.action == "split"))
            return EXIT_OK
        if args.action == "related-bugs":
            from tugboat import relatedbugs

            print(relatedbugs.find(working.profile, args.key, _local_json(args.file)))
            return EXIT_OK
        if args.action == "fields":
            from tugboat import trackercheck

            print(trackercheck.discover(working.profile, _local_json(args.file)))
            return EXIT_OK
        if args.action == "progress":
            from tugboat import teamwork

            print(teamwork.progress(address, working.profile, args.key, checkout=_story_checkout(address)))
            return EXIT_OK
        if args.action in ("changes", "discussion"):
            from tugboat import storychanges

            compare = storychanges.discussion if args.action == "discussion" else storychanges.compare
            print(compare(address, working.profile, args.key, _local_json(args.file)))
            if args.action == "changes" and (repo := _story_checkout(address)):
                _print_reassessment(repo, address, args.key)
            return EXIT_OK
        if args.action in ("sprint", "standup", "release"):
            from tugboat import apprepo, storyreport

            repo = _story_checkout(address) if args.action == "release" else None
            if args.action == "standup":
                repo = apprepo.find_app_repo(".")
            print(storyreport.render(address, working.profile, args.action, _local_json(args.file),
                                     sprint=getattr(args, "sprint", None), version=getattr(args, "version", None),
                                     day=getattr(args, "date", None), repo=repo))
            return EXIT_OK
        if args.action == "inspect":
            from tugboat import storyreview

            print(storyreview.inspect(working.profile, args.key, _local_json(args.file)))
            return EXIT_OK
        tracker = working.profile["tracker"]
        if args.action == "jql":
            print(stories.jql(tracker, filters, report=args.report, project=args.project))
            return EXIT_OK
        try:
            text = sys.stdin.read() if args.file == "-" else Path(args.file).read_text(encoding="utf-8")
            saved = stories.check(parse_json(text), tracker["kind"], [repo["github"] for repo in working.profile["app_repos"]],
                                  jira_projects=tuple(tracker.get("jira_projects", [])))
        except (OSError, UnicodeDecodeError) as error:
            raise TugError(f"the stories could not be read: {error}") from error
        except DataError as error:
            raise TugError(f"the stories were not kept: {error}") from error
        stories.save(address, saved)
        scope = "Jira projects" if saved.tracker == "jira" else "repos"
        left = f" {saved.left_out} more are in {scope} that are not in the project profile, and were left out." if saved.left_out else ""
        print(f"Kept {len(saved.stories)} assigned stor{'y' if len(saved.stories) == 1 else 'ies'} of {saved.user}, read just now.{left}")
        from tugboat.brief import one_line

        epics, milestones = stories.epics_and_milestones(saved)
        if epics:
            print("Epics: " + ", ".join(one_line(name, 200) for name in epics[:20]))
        if milestones:
            label = "Fix versions" if saved.tracker == "jira" else "Milestones"
            print(f"{label}: " + ", ".join(one_line(name, 200) for name in milestones[:20]))
        return EXIT_OK
    saved = stories.load(address)
    if saved is None:
        raise TugError("no assigned stories are kept on this machine yet. The skill `tug-pick-story` reads them from the tracker in an agent session.")
    if args.action == "list":
        shown = stories.choose(saved, epic=args.epic, milestone=args.milestone, repo=args.repo, project=args.project, filters=filters, phase=args.phase)
        print(stories.render(saved, shown))
        missing = filters.missing_fields(saved)
        if args.phase and args.phase != "unknown" and any(
            stories.workflow(item.status, item.details, saved.tracker) == "unknown" for item in saved.stories
        ):
            missing.append("workflow phase")
        if missing:
            print(f"Some saved issues lack these details: {', '.join(missing)}. Results may be incomplete. Ask tug-pick-story to refresh the list.")
        return EXIT_OK
    found = stories.find(saved, args.key)
    if found is None:
        raise TugError(f"{args.key} is not among the kept stories. `tug stories list` shows them; the skill `tug-pick-story` reads them again.")
    print(json.dumps(found.record, indent=2, ensure_ascii=False))
    return EXIT_OK


def _configure_change_log(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", metavar="ACTION", required=True)
    collect = actions.add_parser("collect", help="read published releases and included changes from GitHub as JSON")
    collect.add_argument("--since", metavar="YYYY-MM-DD", help="first UTC publication date (default: 29 days before --until)")
    collect.add_argument("--until", metavar="YYYY-MM-DD", help="last UTC publication date (default: today)")
    render = actions.add_parser("render", help="format the GitHub data and verified tracker stories as Markdown")
    render.add_argument("--file", metavar="FILE", default="-", help="the JSON from collect, or - for standard input (the default)")
    render.add_argument("--stories", metavar="FILE", help="verified tracker stories as a JSON list with key, title, and url")


def _change_log(args: argparse.Namespace) -> int:
    from tugboat import apprepo, changelog, detect, profile, signing, teamcopy
    from tugboat.address import parse_team_repo_address
    from tugboat.errors import DataError
    from tugboat.strict_json import MAX_BYTES, parse_json, pretty_json, read_json_file

    if args.action == "collect":
        since, until = changelog.dates(args.since, args.until)
        repo = apprepo.find_app_repo(".")
        state = teamcopy.read_state(repo)
        if state is None:
            raise TugError("this folder is not set up with Tugboat. Run `tug init` first.")
        remote = detect.remote_address(repo)
        if remote is None:
            raise TugError("this app repo has no GitHub remote that Tugboat can read.")
        working = profile.load(parse_team_repo_address(state["team_repo"]))
        if working.profile is None:
            raise TugError("the project profile is unavailable, so the tracker is unknown.")
        tracker = working.profile["tracker"]["kind"]
        text = pretty_json(changelog.collect(signing.gh_program(), remote, tracker, since, until, jira_projects=working.profile["tracker"].get("jira_projects", [])))
        if len(text.encode("utf-8")) > MAX_BYTES:
            raise DataError("the change log is too large. Use a shorter date range.")
        print(text, end="")
        return EXIT_OK
    if args.file == "-":
        text = sys.stdin.read(MAX_BYTES + 1)
        if len(text.encode("utf-8")) > MAX_BYTES:
            raise DataError("the change log input is too large")
        given = parse_json(text)
    else:
        given = read_json_file(args.file)
    verified = read_json_file(args.stories) if args.stories else []
    print(changelog.render(given, verified), end="")
    return EXIT_OK


def _print_reassessment(repo, address, key):
    from tugboat import assumptions

    for line in assumptions.alerts(repo, address, key):
        print(line)


def _configure_assumption(parser: argparse.ArgumentParser) -> None:
    from tugboat import assumptions

    assumptions.configure(parser)


def _assumption(args: argparse.Namespace) -> int:
    from tugboat import apprepo, assumptions

    print(assumptions.run(apprepo.find_app_repo("."), _team_repo_of(None), args))
    return EXIT_OK


def _configure_question(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", required=True)
    opening = actions.add_parser("open", help="raise a question for a saved story or task")
    listing = actions.add_parser("list", help="list outstanding questions in this app repository")
    show = actions.add_parser("show", help="show the question and its history")
    show.add_argument("--proposal", metavar="RESPONSE_ID", help="print the verified response's proposal as JSON")
    respond = actions.add_parser("respond", help="record an explicit answer without granting approval")
    review = actions.add_parser("review", help="preview decision authority and proposed conditions without recording approval")
    review.add_argument("--type", dest="decision_type", required=True, help="the decision type in the team policy")
    review.add_argument("--file", metavar="FILE", help="optional proposal as JSON, or - for standard input")
    confirm = actions.add_parser("confirm", help="personally sign an approval, objection or rejection")
    confirm.add_argument("--choice", required=True, choices=("approve", "object", "reject"))
    evidence = actions.add_parser("evidence", help="confirm a condition using a published check result")
    evidence.add_argument("--condition", required=True, type=int, help="condition number from review")
    evidence.add_argument("--report", required=True, help="full ID of a published checks report")
    evidence.add_argument("--check", required=True, help="name of the passing check")
    resolve = actions.add_parser("resolve", help="sign a resolution that explicitly addresses the prior responses")
    resolve.add_argument("--choice", required=True, choices=("approve", "reject"))
    resolve.add_argument("--addresses", required=True, action="append", metavar="ID", help="repeat for each response being resolved")
    confirm.add_argument("--via", metavar="ID", help="published delegation or escalation authorising this review")
    delegate = actions.add_parser("delegate", help="assign this review to a listed substitute")
    delegate.add_argument("--to", required=True, metavar="ACCOUNT")
    escalate = actions.add_parser("escalate", help="refer this review to the next role in the policy")
    defer = actions.add_parser("defer", help="keep this review pending until a date or event")
    trigger = defer.add_mutually_exclusive_group(required=True)
    trigger.add_argument("--until", metavar="YYYY-MM-DD", help="future review date in UTC")
    trigger.add_argument("--event", help="event that prompts a new review")
    withdraw = actions.add_parser("withdraw", help="withdraw your own response and flag affected work")
    withdraw.add_argument("--response", metavar="ID", required=True, help="full ID of your published response")
    signed = (confirm, evidence, resolve, delegate, escalate, defer, withdraw)
    for action in signed:
        action.add_argument("--file", required=True, help="proposal JSON file")
        action.add_argument("--role", required=True, help="your role in the team policy")
        action.add_argument("--reason", required=True, help="why you made this choice")
    for action in (opening, show, respond, review, *signed):
        action.add_argument("key", metavar="KEY")
    listing.add_argument("key", nargs="?", metavar="KEY")
    listing.add_argument("--all", action="store_true", help="include answered questions")
    for action in (show, respond, review, *signed):
        action.add_argument("identifier", metavar="ID", help="the full question ID from the list")
    for action in (opening, respond):
        action.add_argument("--login", metavar="ACCOUNT", help="your account when no signing key is configured")
    opening.add_argument("--text", required=True, help="the question")
    opening.add_argument("--owner", required=True, help="who should follow up")
    opening.add_argument("--scope", required=True, help="the work affected")
    opening.add_argument("--reason", required=True, help="why the answer matters")
    opening.add_argument("--repo", action="append", default=[], help="another affected app repository, repeatable")
    respond.add_argument("--answer", required=True, help="the explicit answer")


def _question(args: argparse.Namespace) -> int:
    from tugboat import apprepo, confirmation, questions
    from tugboat.validate import require_object

    draft = None
    if args.action in confirmation.ACTIONS and args.file == "-":
        raise TugError("personal confirmation requires a proposal file and an interactive terminal")
    if getattr(args, "file", None) is not None:
        draft = require_object(_local_json(args.file), "proposal")
    print(questions.run(apprepo.find_app_repo("."), _team_repo_of(None), args, draft=draft))
    return EXIT_OK


def _configure_guide_access(parser: argparse.ArgumentParser) -> None:
    from tugboat import observed
    parser.add_argument("--surface", required=True, choices=observed.SURFACES)
    parser.add_argument("--model", help="current session model ID from the approved register")
    servers = parser.add_mutually_exclusive_group()
    servers.add_argument("--mcp", action="append", help="current MCP server ID; repeat for each active server")
    servers.add_argument("--no-mcp", action="store_true", help="this discovery uses no MCP servers")


def _guide_access(args: argparse.Namespace) -> int:
    from tugboat import apprepo, guideaccess
    from tugboat.strict_json import pretty_json
    result = guideaccess.check(apprepo.find_app_repo("."), args.surface, model=args.model,
                              mcp=() if args.no_mcp else tuple(args.mcp) if args.mcp else None)
    print(pretty_json({"schema": "tug.guide-access/1", **result._asdict(),
                      "model_and_mcp": "IDs describe the session. Runtime identity and source-policy compliance require host verification.",
                      "hook_trust": "Local hook trust grants no team permission."}))
    return 0 if result.allowed else 1


def _guide(_args: argparse.Namespace) -> int:
    from tugboat import apprepo, guide

    for path in guide.write(apprepo.find_app_repo("."), _local_json("-")):
        print(path)
    return EXIT_OK


def _configure_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("key", metavar="KEY", help="a Jira key or a full GitHub issue key such as owner/name#123")
    parser.add_argument("--file", metavar="FILE", default="-", help="JSON draft, or - for standard input (the default)")
    parser.add_argument("--team-repo", metavar="ADDRESS", help="the team repo when outside an app checkout")


def _options(args: argparse.Namespace) -> int:
    from tugboat import apprepo, detect, options, paths, profile, rules, teamcopy
    from tugboat.address import parse_team_repo_address

    address = _team_repo_of(args.team_repo)
    working = profile.load(address, read_only=True)
    if working.profile is None:
        raise TugError("this project has no profile yet. Run `tug init` first.")
    policy = None
    try:
        repo = apprepo.find_app_repo(".")
    except TugError:
        repo = None
    if repo:
        state = teamcopy.read_state(repo)
        remote = detect.remote_address(repo)
        entry = profile.find_repo(working.profile, remote.slug) if remote else None
        if (state and entry and parse_team_repo_address(state["team_repo"])[:3] == address[:3]
                and teamcopy.copy_path(repo).is_dir()
                and state["revision"] == teamcopy.approved_revision(paths.team_repo_clone(address))):
            policy = rules.load(repo, entry["platform"])
    print(options.render(working.profile, args.key, _local_json(args.file), policy=policy))
    return EXIT_OK


def _configure_inversion(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("key", metavar="KEY", help="a saved story key, such as SHOP-123 or owner/name#123")
    parser.add_argument("--file", metavar="FILE", default="-", help="the report draft as JSON, or - for standard input (the default)")


def _inversion(args: argparse.Namespace) -> int:
    from tugboat import apprepo, inversion, stories, teamcopy
    from tugboat.address import parse_team_repo_address
    from tugboat.errors import DataError
    from tugboat.strict_json import MAX_BYTES, parse_json, read_json_file

    repo = apprepo.find_app_repo(".")
    state = teamcopy.read_state(repo)
    if state is None:
        raise TugError("this folder is not set up with Tugboat. Run `tug init` first.")
    saved = stories.load(parse_team_repo_address(state["team_repo"]))
    story = stories.find(saved, args.key) if saved else None
    if story is None:
        raise TugError("the story is not in the saved list. Use `tug-pick-story` to refresh it, then run `tug stories show KEY`.")
    try:
        if args.file == "-":
            text = sys.stdin.read(MAX_BYTES + 1)
            if len(text.encode("utf-8")) > MAX_BYTES:
                raise DataError(f"the draft is larger than {MAX_BYTES} bytes")
            draft = parse_json(text)
        else:
            draft = read_json_file(args.file)
        page = inversion.write(repo, story, draft)
    except (DataError, OSError, UnicodeError) as error:
        raise TugError(f"the inversion report was not written: {error}") from error
    print(f"Inversion report for {story.task['key']}: {page.relative_to(repo.resolve()).as_posix()}")
    return EXIT_OK


def _configure_task(parser: argparse.ArgumentParser) -> None:
    from tugboat import recovery

    actions = parser.add_subparsers(dest="action", metavar="ACTION", required=True)

    route = actions.add_parser("route", help="look up an explicit intent without starting a task")
    route.add_argument("intent")
    from tugboat import storyflow

    flow = actions.add_parser("flow", help="show the next story event without performing it")
    flow.add_argument("intent", choices=sorted(storyflow.SKILLS.keys() | storyflow.ALIASES.keys()))
    for name in ("key", "checkout", "source", "policy", "checked", "compared", "approved", "decided"):
        flow.add_argument("--" + name, default="")
    flow.add_argument("--request", help="new, current or the saved development request ID")
    flow.add_argument("--branch", help="the selected new branch for this request")
    flow.add_argument("--evidence", metavar="FILE", help="compare tracker evidence in this checkout, or - for stdin")
    flow.add_argument("--active", action="store_true", help="start or resume already succeeded in the chosen checkout")
    flow.add_argument("--readiness", choices=storyflow.READINESS, default="")
    flow.add_argument("--decision", choices=("accept", "defer"), default="")
    flow.add_argument("--scope", choices=storyflow.SCOPE, default="")
    report = actions.add_parser("report", help="build offline task pages or list local tasks")
    report.add_argument("key", nargs="?", metavar="KEY")
    report.add_argument("--local", action="store_true", help="show unsigned worktree history")
    report.add_argument("--repo", metavar="OWNER/REPO")
    report.add_argument("--run", metavar="RECORD_ID")
    usage = actions.add_parser("usage", help="attach local itemized usage to a recorded attempt")
    usage.add_argument("key", metavar="KEY")
    usage.add_argument("--repo", required=True, metavar="OWNER/REPO")
    usage.add_argument("--run", required=True, metavar="RECORD_ID")
    usage.add_argument("--file", required=True, metavar="JSON")
    recover = actions.add_parser("recover", help="compare local history and suggest recovery options without changing work")
    recover.add_argument("key", metavar="KEY", help="the intended tracker story")
    recover.add_argument("--case", choices=sorted(recovery.CASES), help="focus on a reported disruption")
    recover.add_argument("--confirmed-fix", metavar="SHA", help="full commit ID of a confirmed incident fix")
    overlap = actions.add_parser("overlap", help="compare planned and changed paths with active claims in this repository")
    overlap.add_argument("key", metavar="KEY")
    overlap.add_argument("--session", metavar="ID", help="check for paths touched by another session on this machine")
    overlap.add_argument("--path", action="append", default=[], metavar="PATH", help="planned repository-relative file, repeatable")
    trace = actions.add_parser("trace", help="check the branch, candidate commits and recorded pull request for the story key")
    trace.add_argument("--key", metavar="KEY", help="the held task when there is more than one")
    trace.add_argument("--pr-file", metavar="FILE", help="optional JSON with url, head_sha and body, or - for standard input")
    start = actions.add_parser("start", help="start the task of a picked story: a claim and the first event, on this machine", description="Start the task of one story from the list the skill `tug-pick-story` kept. Writes a claim and the task's first event on this machine; in a terminal it offers to publish them. Changes nothing in the tracker. Works in this checkout, or on a new branch, or in a new worktree.")
    start.add_argument("--local", action="store_true", help="record an unsigned task in this worktree only")
    start.add_argument("key", metavar="KEY", help="SHOP-123 for Jira, owner/name#123 for GitHub")
    start.add_argument("--branch", metavar="NAME", help="make this new branch and work on it. Uncommitted changes come along.")
    start.add_argument("--worktree", metavar="FOLDER", help="make a new worktree in this folder, on the new branch of --branch, and set Tugboat up in it")
    start.add_argument("--from", dest="base", metavar="REF", help="what the new branch starts from. The default branch as last fetched, when not given.")
    start.add_argument("--login", metavar="ACCOUNT", help="the GitHub account that starts it, when this machine has no signing key the team repo lists")
    start.add_argument("--surface", choices=sorted(formats.SURFACES), help="the agent tool that runs it, given together with --session")
    start.add_argument("--session", metavar="ID", help="the agent session that runs it, given together with --surface")
    release = actions.add_parser("release", help="release your claim on a task with a handover note", description="Write a handover note that releases your claim on the task: why, and what whoever takes it up should do next. Says what of your work another machine cannot get from GitHub yet.")
    release.add_argument("key", metavar="KEY")
    release.add_argument("--reason", required=True, metavar="TEXT", help="why the task is released")
    release.add_argument("--next", dest="next_steps", required=True, metavar="TEXT", help="what whoever takes it up should do next")
    resume = actions.add_parser("resume", help="take a task up on this machine at the step its records reached", description="Take a task up on this machine, from its verified records, at the step it reached. Writes a claim and a \"resumed\" event. Never resets, stashes, or checks out over local changes.")
    resume.add_argument("key", metavar="KEY")
    where = resume.add_mutually_exclusive_group()
    where.add_argument("--checkout", action="store_true", help="switch this checkout to the task's branch, only when no change would be touched")
    where.add_argument("--worktree", metavar="FOLDER", help="check the task's branch out in a new worktree beside this one, and set Tugboat up in it")
    remove = actions.add_parser("remove", help="remove a task from every Tugboat record, after you review what goes", description="Show every published record, unpublished record, local task file, and list entry of one task, then remove them after you confirm in a terminal. Published records leave the `records` branch in one signed commit and stay in its Git history. Changes nothing in the tracker. With --check, shows the review and changes nothing.")
    remove.add_argument("key", metavar="KEY", help="SHOP-123 for Jira, 'owner/name#123' for GitHub, or the issue number alone in a GitHub app repo")
    remove.add_argument("--check", action="store_true", help="show what would be removed, and change nothing. An agent may run this.")
    remove.add_argument("--team-repo", metavar="ADDRESS", help="the team repo's address. Not needed inside an app repo that is set up.")
    for sub in (start, resume):
        sub.add_argument("--path", action="append", default=[], help="planned repository-relative change path")
        sub.add_argument("--request", help="advance the matching saved story request")
    for sub in (release, resume):
        sub.add_argument("--local", action="store_true", help="use unsigned worktree history")
        sub.add_argument("--login", metavar="ACCOUNT", help="your GitHub account, when this machine has no signing key the team repo lists")
        sub.add_argument("--surface", choices=sorted(formats.SURFACES), help="the agent tool that runs it, given together with --session")
        sub.add_argument("--session", metavar="ID", help="the agent session that runs it, given together with --surface")


def _task(args: argparse.Namespace) -> int:
    from tugboat import apprepo, layerinit, localtasks, publish, taskstart
    from tugboat.address import parse_team_repo_address

    if args.action == "flow" and not args.request:
        from dataclasses import asdict
        from tugboat import storyflow
        from tugboat.strict_json import pretty_json

        if args.evidence or args.branch:
            raise TugError("Use --request with saved evidence or a selected branch.")
        result = storyflow.route(args.intent, key=args.key, checkout=args.checkout, source=args.source,
                                 policy=args.policy, checked=args.checked, readiness=args.readiness,
                                 decision=args.decision, decided=args.decided, active=args.active, compared=args.compared,
                                 scope=args.scope, approved=args.approved)
        print(pretty_json(asdict(result)), end="")
        return EXIT_OK
    if args.action == "route":
        from tugboat import promptcontracts

        target = promptcontracts.route(args.intent)
        print({"discussion": "Read only. Answer the question without starting a task.",
               "implement": "Use tug-pick-story with tug task flow start. Run tug task start KEY only on the start event."}.get(target, target))
        return EXIT_OK
    if args.action == "remove":
        return _task_remove(args)
    repo = apprepo.find_app_repo(".")
    if getattr(args, "local", False):
        if args.action != "report" and not apprepo.has_layered_config(repo):
            raise TugError("Local tasks require a layered installation.")
        return localtasks.run(repo, args)
    state = layerinit.connected_team(repo, history=args.action == "report")
    if state is None and apprepo.has_layered_config(repo):
        return localtasks.run(repo, args)
    if args.action in ("start", "resume"):
        from tugboat.validate import validate_relative_path
        args.path = [validate_relative_path(p, "path") for p in args.path]
    if state is None:
        raise TugError("this folder is not set up with Tugboat. Run `tug init` inside the app repo first.")
    address = parse_team_repo_address(state["team_repo"])
    if getattr(args, "key", None):
        args.key = taskstart.full_key(args.key, address, repo)  # `311` and `#311` are this repo's issue
    if args.action == "flow":
        from tugboat import storyprogress
        from tugboat.strict_json import pretty_json

        evidence = _local_json(args.evidence) if args.evidence else None
        result = storyprogress.advance(repo, address, args.key, args, evidence)
        print(pretty_json(result), end="")
        return EXIT_OK
    if args.action in ("report", "usage"):
        from tugboat import recordhistory, taskreport
        from tugboat.strict_json import read_json_file

        if args.run and not args.key:
            raise TugError("Give the task key with --run.")
        task = recordhistory.task_of(address, args.key) if args.key else None
        usage = read_json_file(args.file) if args.action == "usage" else None
        if args.action == "usage" and usage is None:
            raise TugError("Expected a usage document.")
        print(taskreport.generate(address, task, args.repo, args.run, usage, repo=repo))
        return EXIT_OK
    if args.action == "recover":
        from tugboat import recovery

        print(recovery.review(repo, address, args.key, case=args.case, confirmed_fix=args.confirmed_fix))
        return EXIT_OK
    if args.action == "overlap":
        from tugboat import profile, teamwork

        current = profile.load(address).profile
        if current is None:
            raise TugError("overlap checks require a project profile")
        print(teamwork.overlap(repo, address, current, args.key, args.path, session=args.session))
        return EXIT_OK
    if args.action == "trace":
        from tugboat import checkrun, trace

        found = checkrun.held_task(repo, address, args.key)
        if not found:
            raise TugError("this machine holds no matching task in this repo")
        body = _local_json(args.pr_file) if args.pr_file else None
        print(trace.review(repo, address, found[0], body))
        return EXIT_OK
    if (args.session is None) != (args.surface is None):
        raise TugError("give --session and --surface together, or neither.")
    if args.action == "release":
        released = taskstart.release(repo, address, args.key, reason=args.reason, next_steps=args.next_steps, login=args.login, session=args.session, surface=args.surface)
        print(f"Released your claim on {args.key} with a handover note. Written on this machine. The tracker was not changed.")
        for warning in released.warnings:
            print(f"Warning: {warning}.")
        for line in released.questions:
            print(line)
        return _offer_publish(address, "the handover note")
    from tugboat import storyprogress

    with storyprogress.activation(repo, address, args.key, args):
        return _activate_task(args, repo, address)


def _activate_task(args, repo, address):
    from tugboat import taskstart

    if args.action == "resume":
        done = taskstart.resume(repo, address, args.key, checkout=args.checkout, worktree=args.worktree, login=args.login, session=args.session, surface=args.surface)
        for line in taskstart.render_resume(args.key, done, repo):
            print(line)
        if done.workspace != repo:
            print(taskstart.set_up_worktree(done.workspace, address))
            print(f"Open the new worktree in your agent tool to work there: {done.workspace}")
        _capture_task_prompts(done, address, args.path)
        _refresh_guidance(done.workspace, args)
        _print_reassessment(done.workspace, address, args.key)
        return _offer_publish(address, "the claim" if len(done.written) == 2 else "the resume event") if done.written else EXIT_OK
    started = taskstart.start(repo, address, args.key, login=args.login, branch=args.branch, worktree=args.worktree, base=args.base, session=args.session, surface=args.surface)
    for line in taskstart.render(args.key, started, repo):
        print(line)
    if started.workspace != repo:
        print(taskstart.set_up_worktree(started.workspace, address))
        print(f"Open the new worktree in your agent tool to work there: {started.workspace}")
    if not started.written:
        return EXIT_OK
    _capture_task_prompts(started, address, args.path)
    _refresh_guidance(started.workspace, args)
    label = "the claim" if len(started.written) == 2 else "the resume event" if started.earlier else "the start event"
    return _offer_publish(address, label)


def _refresh_guidance(repo, args):
    from tugboat import guidance, hostfiles

    if hostfiles.on_demand():
        print(guidance.refresh(repo, surface=args.surface, key=args.key))


def _capture_task_prompts(result, address, files=()):
    from tugboat import configevidence, prompthistory, records

    for saved in result.written:
        if saved.record.get("step") in (records.STARTED, records.RESUMED):
            configevidence.capture(result.workspace, address, saved.record, files)
            prompthistory.capture(result.workspace, address, saved.record)


def _task_remove(args: argparse.Namespace) -> int:
    from tugboat import apprepo, recordverify, sync, taskremove, taskstart, teamcopy

    address = _team_repo_of(args.team_repo)
    repo = None
    with contextlib.suppress(TugError):
        here = apprepo.find_app_repo(".")
        repo = here if teamcopy.read_state(here) is not None else None
    args.key = taskstart.full_key(args.key, address, repo)  # before any network: a key that names no task fails at once
    if not args.check:
        # The newest records and signing keys first, so that the review shows what other machines published.
        report = sync.sync_team_repo(address)
        if not report.usable:
            raise TugError(f"the team repo could not be reached, so nothing was removed ({report.error}).")
        fetched = recordverify.fetch(address)
        if fetched.note:
            print(f"Note: {fetched.note}.")
    found = taskremove.plan(address, args.key, repo=repo)
    print(taskremove.render_plan(address, found))
    if args.check:
        if found.anything:
            print(f"Nothing was removed. A person runs `tug task remove '{found.task['key']}'` in a terminal to remove it.")
        return EXIT_OK
    if found.stop:
        return EXIT_ERROR
    if not found.anything:
        return EXIT_OK
    # A person, and only a person: no option skips the question, and an agent's shell is no terminal.
    if not sys.stdin.isatty():
        raise TugError(f"removing a task needs a person to confirm it in a terminal. {taskremove.NOTHING}")
    if input(taskremove.question(found)).strip().lower() not in {"y", "yes"}:
        raise TugError(f"stopped. {taskremove.NOTHING}")
    done = taskremove.remove(address, found)
    for line in taskremove.render_removed(address, args.key, done, found):
        print(line)
    return EXIT_ERROR if done.problems else EXIT_OK


def _offer_publish(address, what: str) -> int:  # noqa: ANN001 - the address type is imported late
    """The developer at a terminal can publish now. An agent never publishes from here: `tug records publish` asks the developer."""
    from tugboat import publish

    if sys.stdin.isatty() and input(f"Publish {what} now, so that other machines see it? [y/N] ").strip().lower() in {"y", "yes"}:
        found = publish.plan(address)
        if found.stop:
            print(f"Not published: {found.stop}.")
        else:
            done = publish.publish(address, found)
            print(f"Published {len(done.files)} record{'' if len(done.files) == 1 else 's'} in the signed commit {done.commit[:12]}.")
    else:
        print(f"Other machines see {what} once it is published: `tug records publish`.")
    return EXIT_OK


def _configure_radar(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", metavar="ACTION", required=True)
    actions.add_parser("show", help="list the radar's entries for this repo's platform, by ring")
    check = actions.add_parser("check", help="list the dependencies this branch adds, each with its ring", description="List the dependencies that this branch adds to the lock and build files, compared with where it left the default branch, each with its ring on the team's tech radar. Advisory: it never fails.")
    check.add_argument("--base", metavar="REF", help="compare with this commit or branch instead")


def _radar(args: argparse.Namespace) -> int:
    from tugboat import apprepo, hostfiles, radar
    from tugboat.gitrun import GitError, git

    repo = apprepo.find_app_repo(".")
    address = _team_repo_of(None)
    entries, problem = radar.load(repo)
    if problem:
        print(f"The tech radar cannot be used: {problem}.")
    platform = hostfiles.repo_platform(repo, address)
    shown = radar.for_platform(entries or [], platform)
    if args.action == "show":
        if entries is None and not problem:
            print(f"The team repo has no tech radar. Add `{radar.FILE}` to the team repo through a pull request.")
            return EXIT_OK
        for ring, items in radar.entries_by_ring(shown).items():
            print(f"{ring.capitalize()}: {', '.join(f'{entry.name} ({entry.ecosystem})' for entry in items) or 'none'}")
        return EXIT_OK
    base = args.base or _default_base(repo, address)
    try:
        placed = radar.place(shown, radar.added(repo, base))
    except GitError as error:
        raise TugError(f"the dependencies could not be read ({error.reason})") from error
    for line in radar.describe(placed, entries):
        print(line)
    return EXIT_OK


def _default_base(repo: Path, address: Any) -> str:
    """Where this branch left the repo's default branch, for the commands that look at what a branch adds."""
    from tugboat import hostfiles
    from tugboat.gitrun import GitError, git

    entry = hostfiles.repo_entry(repo, address)
    branch = entry.get("default_branch") if entry else None
    try:
        base = git("merge-base", "HEAD", f"refs/remotes/origin/{branch}", cwd=repo) if branch else None
    except GitError:
        base = None
    if base is None:
        raise TugError("the default branch of this repo was not fetched, so there is nothing to compare with. Pass --base REF.")
    return base


def _configure_store(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", metavar="ACTION", required=True)
    check = actions.add_parser(
        "check",
        help="list what this branch does to what the App Store and Google Play see",
        description="Compare this branch with where it left the default branch, and list the changes to permissions, usage descriptions, "
        "entitlements, privacy manifests, cleartext traffic, and the SDKs it adds, each with what a person must update outside the code. "
        "Advisory: it never fails. The code analysis reports the same findings.",
    )
    check.add_argument("--base", metavar="REF", help="compare with this commit or branch instead")


def _store(args: argparse.Namespace) -> int:
    from tugboat import apprepo, storecheck
    from tugboat.gitrun import GitError

    repo = apprepo.find_app_repo(".")
    base = args.base or _default_base(repo, _team_repo_of(None))
    try:
        items = storecheck.check(repo, base)
    except GitError as error:
        raise TugError(f"the change could not be read ({error.reason})") from error
    if not items:
        print("Nothing in this change touches what the App Store or Google Play see.")
        return EXIT_OK
    found = storecheck.findings(items)
    print(f"{len(items)} change{'s' if len(items) != 1 else ''} the stores see, {len(found)} of them {'a finding' if len(found) == 1 else 'findings'}:")
    for line in storecheck.describe(items):
        print(line)
    print("Advisory: nothing is blocked. The code analysis reports the same findings, and you decide at the checkpoint.")
    return EXIT_OK


def _configure_deps(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", metavar="ACTION", required=True)
    inventory = actions.add_parser("inventory", help="print the packages and versions in local lockfiles as JSON")
    inventory.add_argument("--repo", metavar="PATH", default=".", help="the project folder (default: the current folder)")
    verify = actions.add_parser(
        "verify",
        help="check the dependencies a change adds: a pinned version, in the registry, and their ring on the radar",
        description="For each dependency that the head adds and the base does not have: check that it pins a version, that the package "
        "is in its registry at that version (Maven Central, Google's Maven repository, the Gradle plugin portal, CocoaPods Trunk, "
        "or the tags of a Swift package's Git repository), and its ring on the team's tech radar. Advisory: it reports and never fails. "
        "The CI dependency verification runs it for each pull request.",
    )
    verify.add_argument("--repo", metavar="PATH", default=".", help="the app repo (default: the current folder)")
    verify.add_argument("--base", metavar="REF", help="compare with this commit (default: where this branch left the default branch)")
    verify.add_argument("--head", metavar="REF", default="HEAD", help="the commit to check (default: HEAD)")
    verify.add_argument("--radar", metavar="FILE", help="the tech radar to read (default: the one in this repo's copy of the team repo)")
    verify.add_argument("--no-radar-reason", metavar="TEXT", help="why no radar is given: it goes into the report")
    verify.add_argument("--github", action="store_true", help="in a GitHub workflow: write a warning for each finding and a summary of the run")


def _deps(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    if args.action == "inventory":
        from tugboat import lockfiles
        from tugboat.strict_json import pretty_json

        print(pretty_json(lockfiles.inventory(repo)), end="")
        return EXIT_OK

    from tugboat import depcheck, radar
    from tugboat.errors import DataError
    from tugboat.gitrun import GitError
    from tugboat.strict_json import read_json_file

    def write_summary(lines: list[str]) -> None:
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            try:
                with open(summary, "a", encoding="utf-8") as handle:
                    handle.write("## Dependency verification\n\n" + "\n".join(lines) + "\n")
            except OSError:
                print("::warning title=Dependency verification::The workflow summary could not be written.")

    def advisory_stop(message: str) -> int:
        # In CI the check never fails the pull request: a check that cannot run says so, as a warning.
        if args.github:
            print(f"::warning title=Dependency verification::{message}")
            write_summary([f"Untested: {message}"])
            return EXIT_OK
        raise TugError(message)

    entries: list[radar.Entry] | None = None
    note = args.no_radar_reason
    if args.radar:
        try:
            entries = radar.validate(read_json_file(Path(args.radar)))
        except (DataError, OSError) as error:
            note = f"The tech radar {args.radar} cannot be used ({error}), so the radar was not checked."
    elif not args.github:
        entries, problem = radar.load(repo)
        if problem:
            note = f"The tech radar cannot be used: {problem}."
        elif entries is None:
            note = note or "The team repo has no tech radar, so the radar was not checked."
    try:
        base = args.base or _default_base(repo, _team_repo_of(None))
        checks = depcheck.verify(repo, base, args.head, entries)
    except GitError as error:
        return advisory_stop(f"the dependencies could not be read ({error.reason})")
    except TugError as error:
        return advisory_stop(str(error))
    lines = depcheck.report(checks, entries is not None, note)
    print("\n".join(lines))
    if args.github:
        for line in depcheck.annotations(checks, entries is not None):
            print(line)
        write_summary(lines)
    return EXIT_OK


def _configure_guardrails(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", metavar="ACTION", required=True)
    check = actions.add_parser("check", help="check the committed change against approved team rules")
    check.add_argument("--repo", metavar="PATH", default=".", help="the app repo checked out at the pull request head")
    check.add_argument("--base", metavar="REF", required=True, help="the pull request base branch or commit")
    check.add_argument("--app", metavar="OWNER/REPO", required=True, help="the app repo's name in the team profile")
    check.add_argument("--team", metavar="PATH", help="a checkout of the approved team repo")
    test = actions.add_parser("test", help="run the app's test step and report its result as advisory")
    test.add_argument("--repo", metavar="PATH", default=".", help="the app repo checked out at the pull request head")
    for action in (check, test):
        action.add_argument("--github", action="store_true", help="write GitHub Actions annotations and summary")


def _guardrails(args: argparse.Namespace) -> int:
    from tugboat import guardrails, records

    repo = Path(args.repo).resolve()
    if args.action == "test":
        guardrails.report("Guardrail pack tests", guardrails.run_tests(repo), github=args.github)
        return EXIT_OK

    build, problem = guardrails.test_profile(repo)
    if args.github and build is not None:
        guardrails.set_test_outputs(build)
    team = Path(args.team).resolve() if args.team else None
    revision, results = guardrails.policy(repo, team, args.app, args.base)
    if problem:
        results.append(guardrails.Result("Project tests", records.UNTESTED, problem))
    guardrails.report("Guardrail pack policy", results, revision=revision, github=args.github)
    if any(item.required and item.status == records.FAILED for item in results):
        return guardrails.REQUIRED_RULE_FAILED
    return EXIT_OK


def _configure_layer(parser: argparse.ArgumentParser) -> None:
    from tugboat import layerauthor
    layerauthor.configure(parser)


def _layer(args: argparse.Namespace) -> int:
    from tugboat import layerauthor
    return layerauthor.run(args)


def _configure_author(parser: argparse.ArgumentParser) -> None:
    from tugboat import authoring
    authoring.configure(parser)


def _author(args: argparse.Namespace) -> int:
    from tugboat import authoring
    return authoring.run(args)


def _configure_proposal(parser: argparse.ArgumentParser) -> None:
    from tugboat import proposal_review
    proposal_review.configure(parser)


def _proposal(args: argparse.Namespace) -> int:
    from tugboat import proposal_review
    return proposal_review.run(args)


def _configure_bootstrap(parser: argparse.ArgumentParser) -> None:
    from tugboat import bootstrap_import

    actions = parser.add_subparsers(dest="action", required=True, metavar="<action>")
    bootstrap_import.configure(actions.add_parser("import", help="review selected existing guidance and documents offline"))

    organisation = actions.add_parser(
        "organisation", allow_abbrev=False, help="assess existing standards and propose reviewed Organisation guidance",
        description="Read only the selected sources, group what they show and preview small changes to an "
        "Organisation layer. Reading needs --confirm. Submitting needs --submit and opens a pull request.")
    organisation.add_argument("spec", type=Path, help="private tug.organisation-bootstrap/1 JSON file")
    organisation.add_argument("--confirm", metavar="TOKEN", help="authorise reading the previewed snapshots")
    organisation.add_argument("--limit", type=int, help="pause after this many new applications")
    outcome = organisation.add_mutually_exclusive_group()
    outcome.add_argument("--propose", metavar="TOKEN", help="save one reviewed proposal as a local patch")
    outcome.add_argument("--submit", metavar="TOKEN", help="push one reviewed proposal and open a pull request")
    outcome.add_argument("--status", action="store_true", help="show proposed, merged, trusted and pinned versions")

    team = actions.add_parser("team", help="compare a feature across local repositories for a new layered Team")
    team.add_argument("spec", type=Path, metavar="FILE", help="private tug.team-bootstrap/1 comparison")
    team.add_argument("--confirm", metavar="PLAN", help="authorise the exact offline workload shown by the preview")
    team.add_argument("--limit", type=int, help="pause after this many new repositories")
    choice = team.add_mutually_exclusive_group()
    choice.add_argument("--resolve", metavar="FINDING=VARIANT", help="record a private resolution")
    choice.add_argument("--delegate", metavar="FINDING=OWNER", help="leave a conflict open for an owner")
    team.add_argument("--reason", help="why you resolved or delegated a conflict")
    team.add_argument("--propose", action="append", metavar="TOKEN", default=[], help="save one reviewed local proposal, repeatable")

    promote = actions.add_parser("promote", help="compare and stage a resource for Team or Organisation review")
    promote.add_argument("spec", type=Path, metavar="FILE", help="private tug.promotion/1 selection")
    decision = promote.add_mutually_exclusive_group()
    decision.add_argument("--propose", action="append", default=[], metavar="TOKEN",
                          help="save a reviewed offline patch, repeatable for independent repositories")
    decision.add_argument("--decline", metavar="TOKEN", help="record a private refusal and keep the original")
    promote.add_argument("--reason", help="reason for declining the change")

    export = actions.add_parser('export', help='export one finding as an unverified private proposal')
    export.add_argument('id', metavar='RUN')
    export.add_argument('--finding', required=True)
    export.add_argument('--content-file', type=Path, required=True, help='explicit proposed text; observations never become rules automatically')
    export.add_argument('--owner', required=True)
    export.add_argument('--resource-kind', required=True, choices=('knowledge', 'decision', 'rule', 'command', 'instruction', 'skill', 'agent', 'hook', 'permission', 'signer', 'authority', 'mcp', 'document', 'requirement'))
    export.add_argument('--destination', required=True)
    export.add_argument('--store', type=Path)

    classify = actions.add_parser(
        "classify", help="recommend a type, owning layer and reviewer for each finding",
        description="Compare each finding with approved, pending and declined guidance. Nothing is written to a layer. "
        "A choice stays private and applies only while its inputs match.")
    classify.add_argument("id", metavar="RUN", nargs="?", help="a completed run")
    classify.add_argument("--findings", type=Path, metavar="FILE", help="findings as tug.findings/1 JSON")
    classify.add_argument("--finding", metavar="KEY", help="show or choose one finding")
    classify.add_argument("--json", action="store_true", help="print the recommendations as JSON")
    classify.add_argument("--choice", choices=("accept", "decline", "defer", "investigate"),
                          help="save a private choice for --finding")
    classify.add_argument("--rationale", help="why, for the saved choice")
    classify.add_argument("--type", choices=("knowledge", "decision", "rule", "requirement", "command", "agent", "skill"),
                          help="correct the resource type")
    classify.add_argument("--layer", choices=("organisation", "team", "project"), help="correct the owning layer. Core is read-only")
    classify.add_argument("--owner", help="correct the accountable owner")
    classify.add_argument("--destination", help="correct the file an accepted change would edit")
    classify.add_argument("--store", type=Path, help="private proposal record file, if not the default")

    report = actions.add_parser(
        "report", help="write an offline page to review every finding in one place",
        description="Write one self-contained HTML page from a completed run, a findings file, or both. "
        "The page loads nothing from the network. Choices made there are saved only by apply-review.")
    apply = actions.add_parser(
        "apply-review", help="check the choices exported from the report, then save them",
        description="Recheck every exported choice and preview it. Nothing is saved without --confirm.")
    for action in (report, apply):
        action.add_argument("id", metavar="RUN", nargs="?", help="a completed run")
        action.add_argument("--findings", type=Path, metavar="FILE", help="findings as tug.findings/1 JSON")
        action.add_argument("--store", type=Path, help="private proposal record file, if not the default")
    output = report.add_mutually_exclusive_group()
    output.add_argument("--output", type=Path, metavar="FILE", help="where to write the page, outside the checkout")
    output.add_argument("--json", action="store_true", help="print the assessment as JSON and write nothing")
    apply.add_argument("--review", type=Path, metavar="FILE", required=True, help="choices exported from the report")
    apply.add_argument("--confirm", metavar="DIGEST", help="save the previewed choices")

    from tugboat import gaps

    gaps.configure(actions.add_parser(
        "gaps", help="say what guidance is missing or stale, without changing anything",
        description="Read the declared, locked and installed guidance and the committed tree. Each finding names "
        "its evidence, who decides and the next step. Nothing is fetched, published or adopted."))
    plan = actions.add_parser("plan", help="inspect the committed tree and save a local plan")
    refresh = actions.add_parser("refresh", help="preview changes since the last accepted assessment")
    for command in (plan, refresh):
        command.add_argument("--commit", default="HEAD", help="HEAD or a local Git commit hash")
        command.add_argument("--path", default="", help="one tracked directory or file")
        command.add_argument("--history", default=20, type=int, help="first-parent commits to compare, 0–100")
        command.add_argument("--model", help="optional team-approved local Ollama model ID")
        command.add_argument("--inputs", type=Path, help="local JSON with versioned evidence dependencies")
    plan.add_argument("--preview", action="store_true", help="show the scan plan without writing files")
    refresh.add_argument("--save", dest="preview", action="store_false", help="save a resumable plan after previewing changes")
    accept = actions.add_parser("accept", help="confirm a completed private scan as a local baseline")
    accept.add_argument("id", metavar="RUN")
    from tugboat import interview

    interview.configure(actions.add_parser(
        "interview", help="start without code: plan an app, product or organisation", allow_abbrev=False,
        description="Start without code. Answers stay private and nothing becomes active guidance."))
    status = actions.add_parser("status", help="show accepted baselines and local progress")
    status.add_argument("--reminders", action="store_true", help="check accepted dependency records for changes and review dates")
    history = actions.add_parser("history", help="show merged bootstrap records and private attempt events")
    history.add_argument("--remote", action="store_true", help="also check recent review outcomes using GitHub CLI")
    for action, help_text in [
        ("start", "confirm the plan and analyse the pinned snapshot"),
        ("resume", "continue an unfinished attempt"),
        ("preview", "show findings and evidence, including partial coverage"),
        ("clarify", "record private migration guidance for review"),
        ("review", "select, edit or defer individual notes locally"),
        ("propose", "confirm selected notes for a team pull request"),
        ("cancel", "stop further work on an attempt"),
        ("discard", "delete one local attempt after confirmation"),
    ]:
        command = actions.add_parser(action, help=help_text)
        command.add_argument("id", metavar="PLAN" if action == "start" else "RUN")
        if action in ("start", "resume"):
            command.add_argument("--limit", type=int, help="pause after this many new packets")
            command.add_argument("--claim", action="store_true", help="reserve the scope on a temporary team branch during this scan")
        if action == "start":
            command.add_argument("--repeat", action="store_true", help="make a separate attempt after confirmation")
        if action in ("review", "propose"):
            command.add_argument("--finding", action="append", metavar="ID", help="select one finding, repeat for more")
        if action == "review":
            command.add_argument("--list", action="store_true", help="show finding IDs and local choices without prompts")
        if action == "propose":
            command.add_argument("--baseline-only", action="store_true", help="propose only the completed scan record, without notes")


def _bootstrap(args: argparse.Namespace) -> int:
    from tugboat import bootstrap

    return bootstrap.run(args)


def _configure_analysis(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", metavar="ACTION", required=True)
    delegation = actions.add_parser("delegation", help="show the review snapshot or verify a signed host receipt")
    delegation.add_argument("--surface", choices=sorted(formats.SURFACES), required=True)
    delegation.add_argument("--key", metavar="KEY")
    exchange = delegation.add_mutually_exclusive_group()
    exchange.add_argument("--initial", action="store_true", help="show the prepared inputs before the code and security reviews")
    exchange.add_argument("--request-id", action="store_true", help="print only the snapshot fingerprint for the host publisher")
    exchange.add_argument("--file", type=str, metavar="FILE", help="signed host receipt to verify and save")
    plan = actions.add_parser("plan", help="preview independent reviews before editing")
    plan.add_argument("paths", nargs="*", help="planned repository-relative paths")
    prepare = actions.add_parser("prepare", help="set up the code analysis of your task's candidate: the changed files and the diff", description="Work out the candidate of the task this machine holds: the commit, the base, the changed files, and the diff, written into `.tugboat/analysis/` for the reviewer agent to read. When the last analysis is still current, says so and sets nothing up. Run by the skill `tug-analyse-code`.")
    prepare.add_argument("--key", metavar="KEY", help="the task, when this machine holds more than one")
    prepare.add_argument("--surface", choices=sorted(formats.SURFACES), help="check the reviewer for this host")
    prepare.add_argument("--dependency", action="append", default=[], metavar="PATH",
                         help="require a readable file at the candidate commit, relative to the repository root. Repeat for each dependency")
    prepare.add_argument("--fresh", action="store_true", help="prepare a new code review even when the previous analysis is current")
    record = actions.add_parser("record", help="record the reviewer's report, after Tugboat's own checks", description="Supply JSON on standard input or in a file. For a completed review, supply response and proof from the approved host. A raw tug.review-response/1 preserves findings without confirming completion.")
    record.add_argument("--file", metavar="FILE", default="-", help="the JSON file, or - for standard input (the default)")
    record.add_argument("--blocked", metavar="REASON", help="record that the review could not run, and why, instead of a report")
    record.add_argument("--key", metavar="KEY")
    record.add_argument("--surface", choices=sorted(formats.SURFACES), help="given together with --session")
    record.add_argument("--session", metavar="ID", help="given together with --surface")


def _analysis(args: argparse.Namespace) -> int:
    import json
    from pathlib import Path

    from tugboat import analysis, apprepo, checkrun, hostfiles, teamcopy
    from tugboat.address import parse_team_repo_address
    from tugboat.errors import DataError
    from tugboat.strict_json import parse_json

    repo = apprepo.find_app_repo(".")
    state = teamcopy.read_state(repo)
    if state is None:
        raise TugError("this folder is not set up with Tugboat. Run `tug init` first.")
    address = parse_team_repo_address(state["team_repo"])
    if args.action == "plan":
        from tugboat import reviewplan

        print("Preliminary plan. Preparation checks the committed diff.")
        print(*reviewplan.evaluate(address, tuple(args.paths)).lines(), sep="\n")
        if hostfiles.on_demand() and args.paths:
            from tugboat import guidance

            print(guidance.refresh(repo, files=args.paths))
        return EXIT_OK
    if args.action == "delegation":
        from tugboat import checkpoint, delegation, taskreport
        from tugboat.strict_json import pretty_json, read_json_file

        found = checkrun.held_task(repo, address, args.key)
        if found is None:
            raise TugError("Start or resume the task before verifying delegation.")
        view = checkpoint.build(repo, address, *found)
        if args.initial:
            print(pretty_json(delegation.initial(repo, address, *found, view, args.surface)), end="")
            return EXIT_OK
        snapshot = view.delegation_snapshot
        if snapshot is None:
            raise TugError("Delegation unverified. " + (" ".join(view.delegation_lines) or view.reason))
        try:
            if args.file is None:
                request = delegation.request(repo, address, snapshot, args.surface)
                if args.request_id:
                    print(taskreport.identity(request))
                else:
                    print(pretty_json(request), end="")
            else:
                proof = read_json_file(Path(args.file), max_bytes=delegation.MAX_RECEIPT_BYTES)
                result = delegation.verify(repo, address, snapshot, proof, view.criteria, surface=args.surface, store=True)
                print(*result.lines, sep="\n")

                if result.security:
                    print(*result.security.lines, sep="\n")
                    for finding in result.security.findings:
                        print(f"Security finding ({finding['severity']}): {finding['title']} in {finding['path']}")
                print(*result.acceptance.lines, sep="\n")
                taskreport.refresh(address, snapshot)
        except OSError as error:
            raise TugError("Could not access the local delegation history.") from error
        return EXIT_OK
    if args.action == "prepare":
        found = checkrun.held_task(repo, address, args.key)
        if found is None:
            raise TugError("this machine holds no task in this repo. `tug task start` starts one.")
        task_state, now = found
        if not analysis.reviewer_installed(repo, args.surface):
            said = analysis.record(repo, address, analysis.blocked(f"the reviewer agent is not installed or verified for {args.surface or analysis.REVIEWER}. Check team approval and run `tug sync`"), key=args.key)
            print(f"Blocked: no reviewer agent in this repo. {said}")
            return EXIT_ERROR
        entry = hostfiles.repo_entry(repo, address)
        try:
            prepared = analysis.prepare(repo, address, task_state, now, surface=args.surface, fresh=args.fresh,
                                        dependencies=args.dependency, default_branch=entry.get("default_branch") if entry else None)
        except analysis.DependencyGap as error:
            print(analysis.record(repo, address, analysis.blocked(str(error)), key=args.key))
            return EXIT_ERROR
        print(*prepared.plan, sep="\n")
        if prepared.reuse is None:
            from tugboat import checkpoint

            # The loop's order: the analysis follows the checks of the same commit.
            view = checkpoint.build(repo, address, task_state, now)
            if "checks" in view.missing:
                (analysis._folder(repo) / analysis.PENDING).unlink(missing_ok=True)
                raise TugError("the checks have no result for this commit yet. Run `tug checks run` first; the analysis follows it.")
            from tugboat import taskreport

            evidence = next((item.report for item in view.reports["checks"] or [] if item.report), None)
            if evidence:
                taskreport.prepared(address, now.repo, evidence, analysis.read_pending(repo))
        if prepared.reuse is not None:
            print(f"The analysis of this candidate is current: {prepared.reuse.status}{f'. {prepared.reuse.summary}' if prepared.reuse.summary else ''}. It is not run again.")
            return EXIT_OK
        print(f"Candidate: commit {prepared.commit[:12]}, compared with {prepared.base[:12]}.")
        print(f"Changed files ({len(prepared.files)}):")
        for path in prepared.files:
            print(f"  {path if path.isprintable() else json.dumps(path)}")
        print(f"The diff: {prepared.diff.relative_to(repo).as_posix()}")
        if prepared.ownership is not None:
            print("\n".join(analysis.ownership_lines(prepared.ownership)))
        if prepared.radar:
            print("Dependencies the change adds, on the team's tech radar:")
            for line in prepared.radar:
                print(f"  {line}")
        if prepared.store:
            print("What the change does to what the App Store and Google Play see:")
            for line in prepared.store:
                print(f"  {line}")
        if prepared.feature_flags:
            print("Remote feature flags to verify:")
            for line in prepared.feature_flags:
                print(f"  {line}")
        print(f"Give .tugboat/analysis/request.json and the diff to the reviewer agent, in a context of its own. Then record its report with `tug analysis record` within {analysis.LIMIT_MINUTES} minutes.")
        return EXIT_OK
    if (args.session is None) != (args.surface is None):
        raise TugError("give --session and --surface together, or neither.")
    pending = analysis.read_pending(repo)
    if pending and args.surface and pending.get("review_surface", args.surface) != args.surface:
        raise TugError("The review was prepared for another host. Run `tug analysis prepare` for this host first.")
    if args.blocked:
        verdict = analysis.blocked(args.blocked.strip()[:400], pending)
    else:
        try:
            text = sys.stdin.read() if args.file == "-" else Path(args.file).read_text(encoding="utf-8")
            given = parse_json(text)
            if not pending:
                raise DataError("No active review. Run `tug analysis prepare` first.")
            verdict = analysis.judge(repo, given, pending)
        except (OSError, UnicodeDecodeError) as error:
            raise TugError(f"the review could not be read: {error}") from error
        except DataError as error:
            raise TugError(f"the review was not recorded: {error}") from error
    try:
        print(analysis.record(repo, address, verdict, key=args.key, session=args.session, surface=args.surface, pending=pending))
    except DataError as error:
        raise TugError(f"the review was not recorded: {error}") from error
    return EXIT_ERROR if verdict.feature_flag_blocked else EXIT_OK


def _configure_acceptance(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", metavar="ACTION", required=True)
    compare = actions.add_parser("compare", help="compare fresh tracker criteria with the last read and any acceptance report")
    source = compare.add_mutually_exclusive_group()
    source.add_argument("--file", metavar="FILE", default="-", help="the configured criteria field or description, or - for standard input")
    source.add_argument("--unavailable", action="store_true", help="mark watched criteria unverified after a failed or partial read")
    compare.add_argument("--key", required=True, metavar="KEY", help="the held task whose criteria were read")
    criteria = actions.add_parser("criteria", help="take the acceptance criteria out of the story's text, as the project keeps them", description="Take the acceptance criteria out of the story's text that the agent read from the tracker, from the source the project profile names, each with its tracker text, numbered. Without --file, says where the criteria are kept. A story with no criteria there gives a blocked report at once. Run by the skill `tug-acceptance-report`.")
    criteria.add_argument("--file", metavar="FILE", help="the story's text: its body for a section or a task list, the field's value for a field")
    criteria.add_argument("--key", metavar="KEY", help="the task, when this machine holds more than one")
    record = actions.add_parser("record", help="record each criterion's status and evidence, and write the readable page", description="Record the acceptance report from JSON: {\"criteria\": [{\"number\": 1, \"status\": \"met\", \"evidence\": \"...\"}]}. Supply a typed reference for met and not-applicable. Text alone leaves the criterion unverified.")
    record.add_argument("--file", metavar="FILE", required=True, help="the JSON file")
    record.add_argument("--key", metavar="KEY")
    record.add_argument("--surface", choices=sorted(formats.SURFACES), help="given together with --session")
    record.add_argument("--session", metavar="ID", help="given together with --surface")


def _acceptance(args: argparse.Namespace) -> int:
    from pathlib import Path

    from tugboat import acceptance, apprepo, checkrun, knowledge, profile, taskreport, taskstate, teamcopy
    from tugboat.address import parse_team_repo_address
    from tugboat.errors import DataError
    from tugboat.strict_json import parse_json

    repo = apprepo.find_app_repo(".")
    state = teamcopy.read_state(repo)
    if state is None:
        raise TugError("this folder is not set up with Tugboat. Run `tug init` first.")
    address = parse_team_repo_address(state["team_repo"])
    working = profile.load(address)
    source = working.profile["tracker"]["criteria_source"] if working.profile else None
    if args.action in ("criteria", "compare"):
        found = checkrun.held_task(repo, address, args.key)
        if found is None:
            raise TugError("this machine holds no task in this repo. `tug task start` starts one.")
        task_state, _now = found
        if args.action == "compare" and args.unavailable:
            acceptance.unavailable(repo, task_state.task)
            print("Unverified criteria. The last complete comparison is unchanged.")
            if notice := knowledge.criteria_watch_notice(repo, _now.repo, task_state.task, None):
                print(notice)
            _print_reassessment(repo, address, task_state.task["key"])
            return EXIT_OK
        where = f"{source['kind']} \"{source['name']}\"" if source else None
        if not args.file:
            if where is None:
                print("Where this project keeps acceptance criteria is not chosen yet. The skill `tug-criteria-source` chooses it.")
            else:
                read = "the value of that field" if source["kind"] == "field" else "the story's whole text"
                print(f"This project keeps acceptance criteria in the {where} of each story. Read {read} through the tracker connection, write it to .tugboat/acceptance/story.md, and run `tug acceptance criteria --file .tugboat/acceptance/story.md`.")
            return EXIT_OK
        if working.profile and task_state.task["tracker"] != working.profile["tracker"]["kind"]:
            raise TugError("the held task and the configured tracker differ. Check the story key.")
        try:
            text = sys.stdin.read(acceptance.MAX_TEXT + 1) if args.file == "-" else Path(args.file).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as error:
            acceptance.unavailable(repo, task_state.task)
            raise TugError(f"the story's text could not be read: {error}") from error
        if args.action == "compare":
            if source is None:
                raise TugError("choose the acceptance criteria source with tug-criteria-source first")
            try:
                criteria, notes = acceptance.tracker_criteria(task_state.task, source, text)
            except TugError:
                acceptance.unavailable(repo, task_state.task)
                raise
            for note in notes:
                print(f"Review the criteria source: {note}")
            print(acceptance.compare(repo, task_state, criteria, source=source))
            if notice := knowledge.criteria_watch_notice(
                repo, _now.repo, task_state.task, taskstate.criteria_digest(criteria) if criteria else None,
            ):
                print(notice)
            _print_reassessment(repo, address, task_state.task["key"])
            return EXIT_OK
        from tugboat import checkpoint

        missing = checkpoint.build(repo, address, task_state, _now).missing
        if "checks" in missing or "analysis" in missing:
            # The loop's order: the acceptance report follows the checks and the analysis of the same commit.
            step = "the checks" if "checks" in missing else "the code analysis"
            raise TugError(f"{step} {'have' if step == 'the checks' else 'has'} no result for this commit yet. Run {'`tug checks run`' if step == 'the checks' else 'the skill `tug-analyse-code`'} first; the acceptance report follows.")
        try:
            criteria = acceptance.take_criteria(repo, task_state.task, source, text)
        except DataError:
            acceptance.unavailable(repo, task_state.task)
            raise
        if source:
            print(acceptance.compare(repo, task_state, criteria, source=source))
            if notice := knowledge.criteria_watch_notice(
                repo, _now.repo, task_state.task, taskstate.criteria_digest(criteria) if criteria else None,
            ):
                print(notice)
            _print_reassessment(repo, address, task_state.task["key"])
        if not criteria:
            said, page = acceptance.record(repo, address, acceptance.judge(repo, None, acceptance.read_pending(repo)), key=args.key)
            print(f"Blocked: {said} The page: {page.relative_to(repo).as_posix()}")
            return EXIT_OK
        for note in (acceptance.read_pending(repo) or {}).get("notes", []):
            print(f"Note: {note}. If the project's stories are written so, `tug profile set-criteria` corrects the profile.")
        print(f"Acceptance criteria of {task_state.task['key']}, from the {where}, as the tracker has them:")
        for number, text in enumerate(criteria, start=1):
            print(f"  {number}. {text}")
        for number, criterion in enumerate(criteria, 1):
            print(f"Criterion {number} ID: {taskreport.identity(criterion)}")
        for result in task_state.results:
            if result.name == "test":
                print(f"Test run: {result.report}")
        print("Judge each one for this commit, with evidence that shows the behaviour, then run `tug acceptance record`.")
        return EXIT_OK
    if (args.session is None) != (args.surface is None):
        raise TugError("give --session and --surface together, or neither.")
    try:
        held = checkrun.held_task(repo, address, args.key)
        pending = acceptance.read_pending(repo)
        if pending and pending["source"] != source:
            raise DataError("The tracker source changed. Read the criteria again.")
        context = (address, held[0]) if held and pending and held[0].task == pending["task"] else None
        judged = acceptance.judge(repo, parse_json(Path(args.file).read_text(encoding="utf-8")), pending, context=context)
        said, page = acceptance.record(repo, address, judged, key=args.key, session=args.session, surface=args.surface)
    except (OSError, UnicodeDecodeError) as error:
        raise TugError(f"the judgement could not be read: {error}") from error
    except DataError as error:
        raise TugError(f"the acceptance report was not recorded: {error}") from error
    for note in judged.notes:
        print(f"Note: {note}.")
    print(said)
    print(f"The page: {page.relative_to(repo).as_posix()} (and the same as Markdown beside it).")
    _print_reassessment(repo, address, args.key)
    return EXIT_OK


def _configure_checkpoint(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", metavar="ACTION", required=True)
    show = actions.add_parser("show", help="the reports side by side, one recommendation, and the other choices", description="Show the checks, the code analysis, and the acceptance report of the current commit, with one recommendation and the other choices, the records waiting to be published, and the drafts waiting to be proposed. Saves the open question, so that later sessions know it. Run by the skill `tug-checkpoint`.")
    show.add_argument("--key", metavar="KEY", help="the task, when this machine holds more than one")
    choose = actions.add_parser("choose", help="record the developer's choice", description="Record the choice the developer made, in their own words. Silence, a greeting, or a bare yes chooses nothing and is refused. A repair covers one correction: one finding, or one named problem.")
    choose.add_argument("choice", choices=("inspect-findings", "fix-findings", "leave-unchanged", "pause", "switch-task"))
    choose.add_argument("--snapshot", required=True, help="checkpoint ID printed by show")
    choose.add_argument("--said", required=True, metavar="TEXT", help="what the developer said, in their words")
    choose.add_argument("--finding", metavar="ID_OR_NUMBER", help="for fix-findings: the stable ID or number of the one finding to fix, as `tug checkpoint show` lists it")
    choose.add_argument("--detail", metavar="TEXT", help="for fix-findings without a finding: the one problem to fix; else a note")
    choose.add_argument("--key", metavar="KEY")
    choose.add_argument("--surface", choices=sorted(formats.SURFACES), help="given together with --session")
    choose.add_argument("--session", metavar="ID", help="given together with --surface")


def _checkpoint(args: argparse.Namespace) -> int:
    from tugboat import apprepo, paths, sync, teamcopy
    from tugboat.address import parse_team_repo_address

    repo = apprepo.find_app_repo(".")
    state = teamcopy.read_state(repo)
    if state is None:
        raise TugError("this folder is not set up with Tugboat. Run `tug init` first.")
    address = parse_team_repo_address(state["team_repo"])
    # Serialize reading and answering a pending question, including retries from other sessions.
    with sync.hold_lock(paths.records_lock_file(address).with_suffix(".checkpoint.lock"), 5) as held:
        if not held:
            raise TugError("Another checkpoint is active. Reopen it after that command finishes.")
        return _checkpoint_action(repo, address, args)


def _checkpoint_action(repo, address, args):
    from tugboat import checkpoint, checkrun

    found = checkrun.held_task(repo, address, args.key)
    if found is None:
        raise TugError("this machine holds no task in this repo. `tug task start` starts one.")
    task_state, now = found
    view = checkpoint.build(repo, address, task_state, now)
    if args.action == "show":
        for line in checkpoint.render(view):
            print(line)
        identifier = checkpoint.save_question(address, task_state, now, view, repo)
        print(f"Checkpoint ID: {identifier}")
        from tugboat import visual

        if visual.folder(repo, task_state).is_dir():
            try:
                visual.refresh(repo, view)
            except (OSError, TugError) as error:
                print(f"Visual record could not refresh: {error}", file=sys.stderr)
        return EXIT_OK
    if (args.session is None) != (args.surface is None):
        raise TugError("give --session and --surface together, or neither.")
    print(checkpoint.choose(repo, address, task_state, now, view, args.choice, snapshot=args.snapshot, said=args.said, finding=args.finding, detail=args.detail, session=args.session, surface=args.surface))
    return EXIT_OK


def _configure_qa_pack(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", metavar="ACTION", required=True)
    prepare = actions.add_parser("prepare", help="print what Tugboat knows for the pack: the changed files, the judged criteria, the results", description="Print the facts of the task's candidate for its QA pack: the commit, the changed files, each acceptance criterion as the acceptance report for this commit judged it, and the results of the checks and the analysis. Refuses without a current acceptance report. Run by the skill `tug-qa-pack`.")
    prepare.add_argument("--key", metavar="KEY", help="the task, when this machine holds more than one")
    record = actions.add_parser("record", help="record the pack and write its page, from JSON",
                                description="Supply changes, risks, exploratory_tests, build and feature_flags as JSON. "
                                "Give at least one test with preconditions, a list of steps, expected and failure_path. "
                                "Tugboat adds criterion evidence and verification. Nothing is posted.")
    record.add_argument("--file", metavar="FILE", default="-", help="the JSON file; standard input when not given")
    record.add_argument("--key", metavar="KEY")
    record.add_argument("--surface", choices=sorted(formats.SURFACES), help="given together with --session")
    record.add_argument("--session", metavar="ID", help="given together with --surface")


def _qa_pack(args: argparse.Namespace) -> int:
    from pathlib import Path

    from tugboat import apprepo, hostfiles, qapack, teamcopy
    from tugboat.address import parse_team_repo_address
    from tugboat.errors import DataError
    from tugboat.strict_json import parse_json

    repo = apprepo.find_app_repo(".")
    state = teamcopy.read_state(repo)
    if state is None:
        raise TugError("this folder is not set up with Tugboat. Run `tug init` first.")
    address = parse_team_repo_address(state["team_repo"])
    entry = hostfiles.repo_entry(repo, address)
    default_branch = entry.get("default_branch") if entry else None
    if args.action == "prepare":
        found = qapack.facts(repo, address, args.key, default_branch)
        print(qapack.render_facts(found))
        return EXIT_OK
    if (args.session is None) != (args.surface is None):
        raise TugError("give --session and --surface together, or neither.")
    try:
        text = sys.stdin.read() if args.file == "-" else Path(args.file).read_text(encoding="utf-8")
        given = parse_json(text)
    except (OSError, UnicodeDecodeError) as error:
        raise TugError(f"the pack could not be read: {error}") from error
    except DataError as error:
        raise TugError(f"the pack was not recorded: {error}") from error
    from tugboat import paths, sync

    with sync.hold_lock(paths.records_lock_file(address).with_suffix(".handoff.lock"), 5) as held:
        if not held:
            raise TugError("Another QA handoff is active. Check the latest pack before retrying.")
        found = qapack.facts(repo, address, args.key, default_branch)
        said, page = qapack.record(repo, address, found, given, session=args.session, surface=args.surface)
    print(said)
    print(f"The page: {page.relative_to(repo).as_posix()} (and the same as HTML beside it). Use tug-post-comment to preview the manual draft. Nothing was posted.")
    return EXIT_OK


def _configure_pr(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", metavar="ACTION", required=True)
    record = actions.add_parser("record", help="link the developer's pull request to the task and record its check results, from JSON", description="Record an app repo pull request that the developer opened, and the results of its checks, as the agent read them through the GitHub connection: JSON with number, url, title, state, merged, draft, head_sha, head_branch, base_branch, optional observed_at with timezone, and checks (name, head_sha, numeric attempt, and GitHub's status, conclusion, or state, and url). The results are bound to the pull request's head commit. Tugboat opens, changes, and pushes nothing. Run by the skill `tug-pr-status`.")
    record.add_argument("--file", metavar="FILE", default="-", help="the JSON file; standard input when not given")
    record.add_argument("--key", metavar="KEY", help="the task, when this machine holds more than one")
    record.add_argument("--surface", choices=sorted(formats.SURFACES), help="given together with --session")
    record.add_argument("--session", metavar="ID", help="given together with --surface")
    show = actions.add_parser("show", help="show the task's linked pull request and its check results, as last recorded", description="Show the pull request last recorded for the task, and its check results for its head commit. Reads only, and needs no network.")
    show.add_argument("--key", metavar="KEY")


def _pr(args: argparse.Namespace) -> int:
    from pathlib import Path

    from tugboat import apprepo, brief, checkrun, pullrequest, teamcopy
    from tugboat.address import parse_team_repo_address
    from tugboat.errors import DataError
    from tugboat.strict_json import parse_json

    repo = apprepo.find_app_repo(".")
    state = teamcopy.read_state(repo)
    if state is None:
        raise TugError("this folder is not set up with Tugboat. Run `tug init` first.")
    address = parse_team_repo_address(state["team_repo"])
    if args.action == "show":
        found = checkrun.held_task(repo, address, args.key)
        if found is None:
            raise TugError("this machine holds no task in this repo. `tug task start` starts one.")
        shown = pullrequest.lines(pullrequest.latest(found[0]), pullrequest.here(repo), when=brief.when, attempts=True)
        print("\n".join(shown) if shown else "No pull request is linked to this task yet. The skill `tug-pr-status` links the one the developer opened.")
        return EXIT_OK
    if (args.session is None) != (args.surface is None):
        raise TugError("give --session and --surface together, or neither.")
    try:
        text = sys.stdin.read() if args.file == "-" else Path(args.file).read_text(encoding="utf-8")
        given = parse_json(text)
    except (OSError, UnicodeDecodeError) as error:
        raise TugError(f"the pull request could not be read: {error}") from error
    except DataError as error:
        raise TugError(f"the pull request was not recorded: {error}") from error
    print(pullrequest.record(repo, address, given, key=args.key, session=args.session, surface=args.surface))
    return EXIT_OK


def _status(_args: argparse.Namespace) -> int:
    from tugboat import apprepo, brief, layerinit, localtasks
    from tugboat.address import parse_team_repo_address

    repo = apprepo.find_app_repo(".")
    state = layerinit.connected_team(repo)
    if apprepo.has_layered_config(repo):
        localtasks.show(repo)
        if not state:
            return EXIT_OK
    if state is None:
        raise TugError("this folder is not set up with Tugboat. Run `tug init` inside the app repo first.")
    # The same text the session-start hook gives the agent. It reads the records on this machine and reaches no network.
    print(brief.build(repo, parse_team_repo_address(state["team_repo"])) or brief.NO_STORE)
    return EXIT_OK


def _configure_visual(parser: argparse.ArgumentParser) -> None:
    from tugboat.visual import STAGES

    actions = parser.add_subparsers(dest="action", required=True)
    for action, help_text in (
        ("start", "start a private record for the held task"),
        ("update", "add an entry to the task's record"),
        ("open", "refresh and open the local page"),
        ("export", "save selected stages to a separate HTML file for review"),
        ("publish", "preview selected stages and propose an HTML snapshot to the team"),
    ):
        command = actions.add_parser(action, help=help_text)
        command.add_argument("--key", help="select a held task by key")
        if action in {"start", "update"}:
            command.add_argument("--note", required=True)
            command.add_argument("--evidence", action="append", default=[], help="report ID for this task and commit")
        if action == "update":
            command.add_argument("--stage", choices=STAGES, required=True)
        if action in {"export", "publish"}:
            command.add_argument("--stage", choices=STAGES, action="append", required=True)
        if action == "export":
            command.add_argument("--output", type=Path, required=True)


def _visual(args: argparse.Namespace) -> int:
    import webbrowser

    from tugboat import apprepo, checkrun, teamcopy, visual
    from tugboat.address import parse_team_repo_address

    repo = apprepo.find_app_repo(".")
    setup = teamcopy.read_state(repo)
    if setup is None:
        raise TugError("run `tug init` in the app repository first.")
    address = parse_team_repo_address(setup["team_repo"])
    found = checkrun.held_task(repo, address, args.key)
    if found is None:
        raise TugError("this machine holds no matching task. Use `tug task start` or resume the task.")
    state, now = found
    directory = visual.folder(repo, state)
    if args.action == "export":
        content = visual.render(directory, state, stages=set(args.stage))
        try:
            with args.output.open("x", encoding="utf-8") as file:
                file.write(content)
        except FileExistsError as exc:
            raise TugError("the export file already exists. Choose a new output path.") from exc
        print(args.output.resolve())
        return EXIT_OK
    if args.action == "publish":
        from uuid import uuid4

        from tugboat import teampr

        if not sys.stdin.isatty():
            raise TugError("run visual publication in your terminal to review and confirm the snapshot.")
        snapshot = directory / f"preview-{uuid4().hex}.html"
        content = visual.render(directory, state, stages=set(args.stage))
        snapshot.write_text(content, encoding="utf-8")
        print(f"Review this snapshot before sharing it with {address.slug}: {snapshot}")
        if input("Open a team pull request with this snapshot? [y/N] ").strip().lower() not in {"y", "yes"}:
            raise TugError("stopped. Nothing was proposed.")
        target = f"visual-records/{directory.name[:16]}/{uuid4().hex}.html"
        print(teampr.render(teampr.propose(
            address, title="Share a visual development record",
            body="Selected entries from a local task record for team review.",
            changes={target: content.encode("utf-8")}, create_at=setup["revision"],
        )))
        return EXIT_OK
    from tugboat import checkpoint

    view = checkpoint.build(repo, address, state, now)
    if args.action in {"start", "update"}:
        allowed = {item.record["id"] for item in state.history
                   if item.record.get("report") and item.record.get("commit") == view.commit}
        if set(args.evidence) - allowed:
            raise TugError("Use evidence IDs from reports for this task and commit.")
        metadata = dict(author=now.login or state.claims[0].author, candidate=view.commit, evidence=args.evidence)
    if args.action == "start":
        apprepo.exclude_local_state(repo)
        visual.start(directory, args.note, **metadata)
    elif args.action == "update":
        visual.update(directory, args.stage, args.note, **metadata)
    else:
        visual.require_started(directory)
    page = visual.refresh(repo, view)
    if page is None:
        raise TugError("the visual record folder is missing.")
    print(page)
    if args.action == "open":
        try:
            webbrowser.open(page.resolve().as_uri())
        except webbrowser.Error:
            print("Open the HTML file at the path shown above.", file=sys.stderr)
    return EXIT_OK


def _configure_remove(parser: argparse.ArgumentParser) -> None:
    from tugboat import remove

    parser.add_argument("--all", action="store_true", dest="everything", help="every app repo that Tugboat set up on this machine, one after the other")
    parser.add_argument("--yes", action="store_true", help="remove without being asked. An offer is then taken only when its own option is given.")
    parser.add_argument("--unpublished", "--drafts", dest="unpublished", choices=remove.UNPUBLISHED_CHOICES, help="what to do with drafts nobody proposed yet and task records not published yet: keep moves them out of the repo, delete removes them. Asked for when not given. --drafts is the older name.")
    parser.add_argument("--profile-pr", action="store_true", help="also open the pull request in the team repo that takes the app repo out of the project profile")
    parser.add_argument("--delete-clone", action="store_true", help="also delete a team repo clone that no app repo on this machine uses any more")


def _remove(args: argparse.Namespace) -> int:
    from tugboat import remove

    options = remove.Options(yes=args.yes, everything=args.everything, unpublished=args.unpublished, profile_pr=args.profile_pr, delete_clone=args.delete_clone)
    return remove.run(".", options)


COMMANDS: tuple[Command, ...] = (
    Command("version", "Print the installed version", _version),
    Command("feedback", "Open the Tugboat feedback forms", _feedback, _configure_feedback),
    Command("setup", "Guide a developer through hook setup and trust in their coding tool", _setup, _configure_setup),
    Command("init", "Choose a team activity or set up the app repository", _init, _configure_init),
    Command("explain", "Explain locked or recorded configuration and current restrictions", configexplain.run, configexplain.configure),
    Command("lock", "Create, preview, update or validate the application configuration lock", _lock, _configure_lock),
    Command("sync", "Bring the team repo clone, this repo's copy, and the agent tool files up to date", _sync, _configure_sync),
    Command("profile", "Show the project profile, or save where acceptance criteria are kept: `tug profile show`, `set-criteria`", _profile, _configure_profile),
    Command("owner", "Name the owner of a file or folder in this app repo, from the estate map", _owner, _configure_owner),
    Command("context", "Find task guidance for affected paths", _context, _configure_context),
    Command("notes", "Name the knowledge notes that cover a file or folder in this app repo", _notes, _configure_notes),
    Command("capture", "Keep, accept, drop, and propose the notes an agent drafted: `tug capture status`, `accept`, `drop`, `propose`", _capture, _configure_capture),
    Command("decision", "List and propose the decision records an agent drafted: `tug decision status`, `propose`", _decision, _configure_decision),
    Command("policy", "List and propose the rule suggestions an agent drafted: `tug policy status`, `propose`", _policy, _configure_policy),
    Command("protected", "Say whether a file or folder in this app repo is a protected path, and why", _protected, _configure_protected),
    Command("status", "Print the task brief: where the work on this repo's task stopped", _status),
    Command("doctor", "Check this machine, the app repository and supplied tracker diagnostics", _doctor, _configure_doctor),
    Command("checks", "Set up or run build and test checks, or review change size", _checks, _configure_checks),
    Command("guardrails", "Run the CI guardrail pack's rule and test checks", _guardrails, _configure_guardrails),
    Command("signing", "Set up signed commits for the team repo: `tug signing use`, `propose`, `check`", _signing, _configure_signing),
    Command("stories", "Discover tracker fields, filter assignments, compare stories and discussions, and report progress and release readiness.", _stories, _configure_stories),
    Command("change-log", "Show published GitHub releases, their changes, and linked tracker stories", _change_log, _configure_change_log),
    Command("assumption", "Track assumptions and review changed evidence", _assumption, _configure_assumption),
    Command("question", "Keep independent story questions and answers across sessions", _question, _configure_question),
    Command("guide-access", "Check chat discovery access without reading application source", _guide_access, _configure_guide_access),
    Command("guide", "Save a private Markdown and HTML guide from JSON on standard input", _guide),
    Command("options", "Preview alternatives for a story without starting work or recording a choice", _options, _configure_options),
    Command("inversion", "Save a local HTML report of possible failures for a picked story", _inversion, _configure_inversion),
    Command("task", "Start, resume, release or trace a story with `tug task`", _task, _configure_task),
    Command("visual", "Maintain a local HTML development record for a task", _visual, _configure_visual),
    Command("checkpoint", "The human checkpoint after the reports: `tug checkpoint show`, `choose`", _checkpoint, _configure_checkpoint),
    Command("acceptance", "Compare acceptance criteria and record evidence with `tug acceptance compare`, `criteria` and `record`", _acceptance, _configure_acceptance),
    Command("qa-pack", "Make the QA handoff pack of the task's candidate: `tug qa-pack prepare`, `record`", _qa_pack, _configure_qa_pack),
    Command("pr", "Link the developer's own pull request to the task and record its check results: `tug pr record`, `show`", _pr, _configure_pr),
    Command("analysis", "Set up and record the automatic code analysis: `tug analysis prepare`, `record`", _analysis, _configure_analysis),
    Command("layer", "Create an Organisation, Team or Project source from a preview: `tug layer new`", _layer, _configure_layer),
    Command("proposal", "Review private proposals without changing active policy", _proposal, _configure_proposal),
    Command("author", "Plan, resume and check guidance authoring: `tug author`", _author, _configure_author),
    Command("bootstrap", "Inspect a committed app snapshot and review findings for team notes", _bootstrap, _configure_bootstrap),
    Command("radar", "The team's tech radar: `tug radar show`, and `tug radar check` for what a change adds", _radar, _configure_radar),
    Command("store", "What a change does to what the App Store and Google Play see: `tug store check`", _store, _configure_store),
    Command("deps", "List locked dependencies or verify the dependencies a change adds", _deps, _configure_deps),
    Command("records", "List, publish, or discard this machine's unpublished task records: `tug records status`, `publish`, `discard`", _records, _configure_records),
    Command("update", "Update tug to the newest release", _update, _configure_update),
    Command("expire", "Remove records past the team's retention cutoff, after a teammate confirms", _expire, _configure_expire),
    Command("remove", "Take Tugboat out of this repo, or out of every repo on this machine", _remove, _configure_remove),
    Command("team", "Start, check, or propose a change to a team repo: `tug team new`, `check`, `propose`", _team, _configure_team),
    Command("codex", "Manage Codex sync, command protection and checkpoints", _codex, _configure_codex),
    Command("hook", "Called by the agent tool's hooks. Not typed by a developer.", _hook, _configure_hook),
)


def _not_built(name: str) -> Handler:
    def handler(_args: argparse.Namespace) -> int:
        print(f"tug: '{name}' is not built yet in version {installed_version()}.", file=sys.stderr)
        return EXIT_NOT_BUILT

    return handler


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tug",
        description="Tugboat: shared rules, knowledge, and task history for AI coding agents.",
    )
    parser.add_argument("--version", action="version", version=f"tug {installed_version()}")
    subparsers = parser.add_subparsers(dest="command", metavar="<command>")
    for command in COMMANDS:
        built = command.handler is not None
        summary = command.summary if built else f"{command.summary} (not built yet)"
        sub = subparsers.add_parser(command.name, help=summary, description=summary)
        sub.set_defaults(handler=command.handler or _not_built(command.name))
        if command.configure is not None:
            command.configure(sub)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    planned = {command.name for command in COMMANDS if command.handler is None}
    if arguments and arguments[0] in planned:
        # Answer before parsing, so any arguments give the same message.
        return _not_built(arguments[0])(argparse.Namespace())
    parser = build_parser()
    args = parser.parse_args(arguments)
    handler: Handler | None = getattr(args, "handler", None)
    if handler is None:
        parser.print_help()
        return EXIT_OK
    try:
        if getattr(args, "surface", None) == "codex" and getattr(args, "session", None) is not None:
            from tugboat import apprepo, teamcopy
            from tugboat.address import parse_team_repo_address

            repo = apprepo.find_app_repo(".")
            state = teamcopy.read_state(repo)
            if state and teamcopy.contract(repo, parse_team_repo_address(state["team_repo"])) < 2:
                raise TugError("Codex task sessions require team contract 2. Omit --surface and --session on contract 1.")
        return handler(args)
    except TugError as error:
        print(f"tug: {error}", file=sys.stderr)
        return error.exit_code
    except KeyboardInterrupt:
        print("tug: stopped.", file=sys.stderr)
        return EXIT_ERROR
    except Exception as error:  # noqa: BLE001 - last line of defence for the developer
        if os.environ.get("TUG_DEBUG"):
            traceback.print_exc()
        print(f"tug: internal error: {type(error).__name__}: {error}", file=sys.stderr)
        print("tug: set TUG_DEBUG=1 to see the full trace.", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
