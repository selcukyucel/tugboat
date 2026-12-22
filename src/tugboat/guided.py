"""Interactive entry and follow-up for the offline installer."""

from pathlib import Path

from tugboat import apprepo, cli, initstate, layerinit, localtasks, observed, prompts
from tugboat.errors import DataError
from tugboat.gitrun import GitError, git, local_only
from tugboat.validate import validate_slug


def project_identifier(value: str) -> None:
    if validate_slug(value, "project id") == "core":
        raise DataError("Core already uses this identifier")


def warn_ignored(repo: Path, project: bool, *, manifest: bool = False) -> None:
    paths = [apprepo.LOCK]
    if project:
        paths.append(apprepo.PROJECT + "/")
    if manifest or project:
        paths.append(apprepo.CONFIG)
    try:
        ignored = set(git("check-ignore", "--", *paths, cwd=repo).splitlines())
    except GitError as error:
        if error.returncode != 1:  # Git returns 1 when no path matches.
            raise
        ignored = set()
    if project and apprepo.PROJECT + "/" not in ignored:
        files = git("ls-files", "--others", "--ignored", "--exclude-standard", "--", apprepo.PROJECT, cwd=repo)
        ignored.update(files.splitlines())
    if ignored:
        for path in sorted(ignored):
            print(f"Git currently ignores {path}.")
        print("Review the Git ignore rules before you commit these files. Tugboat leaves your .gitignore unchanged.")


def install(start, *, project: bool) -> int:
    with local_only():
        repo = apprepo.find_app_repo(start)
        initstate.require_fresh(repo)
        command = ["init", "--solo"]
        if project:
            print(f"Keep the manifest {apprepo.CONFIG} and any guidance under {apprepo.PROJECT}/ in Git.")
            name = prompts.text("Project identifier, for example shop", check=project_identifier)
            platform = prompts.one("Which platform does this project use?", [
                ("general", "General"), ("ios", "iOS"), ("android", "Android"), ("cancel", "Cancel")
            ], default="general")
            if platform == "cancel":
                print("Setup cancelled. Nothing was installed.")
                return 0
            command.extend(["--project", name])
            if platform != "general":
                command.extend(["--platform", platform])
        else:
            print("Core needs no project manifest or project guidance.")
        print(f"Review the lock {apprepo.LOCK} for Git. Keep all files marked Local on this machine.")
        initstate.require_fresh(repo)
        warn_ignored(repo, project)
        return layerinit.run(cli.build_parser().parse_args(command), guided_repo=repo)


def finish(repo: Path) -> int:
    print("Installed. Running tug init --check.")
    status = layerinit.check(repo)
    if status:
        return status
    print("This check verifies files. It cannot confirm that a coding tool runs hooks.")
    print("Check tool approval before use. Review local hook trust separately.")
    print("To add Project guidance or shared sources later, run tug setup layers.")
    tool = prompts.one("Optional coding tool setup instructions", [
        ("skip", "Skip tool setup"), *((host, observed.NAMES[host]) for host in observed.SURFACES)
    ], default="skip")
    if tool == observed.CODEX:
        print("Run tug codex install --full. Open Codex CLI and check trust with /hooks.")
    elif tool == observed.CLAUDE:
        print("Review .claude/settings.local.json and project trust in Claude Code. Check /hooks in a new session.")
    elif tool == observed.COPILOT_CLI:
        print("Review folder trust in GitHub Copilot CLI. Check that the session loads the shared .claude hooks.")
    elif tool == observed.COPILOT_VSCODE:
        print("Review Workspace Trust and hook support in VS Code. Check that Copilot runs the shared .claude hooks.")
    print("Try a first task to review the project guidance. Its records stay on this machine.")
    key = localtasks.example_key(repo)
    if prompts.confirm(f"Start the example task {key} and show its report?"):
        parser = cli.build_parser()
        for action in ("start", "report"):
            status = localtasks.run(repo, parser.parse_args(["task", action, key]))
            if status:
                return status
    else:
        print(f"To start later, run tug task start {key}.")
    print(f"Run tug task report {key} to see the local history after you start.")
    return 0
