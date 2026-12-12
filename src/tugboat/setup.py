"""Guide one developer through repository-local hook setup. The host owns trust."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import NamedTuple

from tugboat import apprepo, codexhooks, hostfiles, observed, permissions, prompts, settingsmerge, teamcopy
from tugboat.address import TeamRepoAddress, parse_team_repo_address
from tugboat.errors import EXIT_ERROR, EXIT_OK, TugError


class Host(NamedTuple):
    program: str
    review: str


HOSTS = {
    observed.CODEX: Host("codex", "Type /hooks in Codex CLI. Review SessionStart, PreToolUse and PreCompact in .codex/hooks.json."),
    observed.CLAUDE: Host("claude", "Review the folder trust prompt in Claude Code. Type /hooks to inspect the project hooks."),
    observed.COPILOT_CLI: Host("copilot", "Review the folder trust prompt in Copilot CLI. Only trust a folder you have checked."),
    observed.COPILOT_VSCODE: Host("code", "Press Shift+Command+P in VS Code. Select Workspaces: Manage Workspace Trust. Review this workspace. Open an Agent chat."),
}


def _configured(repo: Path, surface: str) -> str:
    if surface == observed.CODEX:
        if not codexhooks.installed(repo):
            return "No project hook"
        codexhooks.status(repo)
        if not codexhooks.full(repo):
            return "Sync only"
    else:
        settings = repo / settingsmerge.SETTINGS_FILE
        if settings.parent.is_symlink() or settings.is_symlink():
            raise TugError("The local settings path is a symbolic link.")
        if surface == observed.CLAUDE and (settingsmerge.read_settings(repo) or {}).get("disableAllHooks") is True:
            raise TugError(f"Hooks are disabled. Review disableAllHooks in {settingsmerge.SETTINGS_FILE} before setup.")
        from tugboat import doctor

        if any(c.result == doctor.FAILED for c in doctor.check_hooks(repo)):
            return "Hooks missing or incomplete"
    compiled = permissions.read_compiled(repo)
    if compiled is None or compiled.problem:
        return "Protection rules unavailable"
    return "Hooks configured"


def _report(repo: Path, surface: str, address: TeamRepoAddress) -> None:
    name = observed.NAMES[surface]
    try:
        state = _configured(repo, surface)
        contract = teamcopy.contract(repo, address) if surface == observed.CODEX and state == "Hooks configured" else None
    except TugError as error:
        print(f"{name} — {error}")
        return
    print(f"{name} — {state}.")
    if state != "Hooks configured":
        if state == "Protection rules unavailable":
            print("  Run tug sync. Check the protection rules with tug doctor.")
        else:
            print(f"  Run tug setup {surface} for guided setup.")
        return
    events = observed.read(repo).get(surface, {})
    attempt, previous = observed.mark(events, "setup_started")
    started, session = observed.mark(events, "session_start")
    if contract == 1:
        print("  Codex checkpoints require contract 2.")
    if started is None or not session or (attempt and (started <= attempt or session == previous)):
        print("  No fresh session verified. " + HOSTS[surface].review)
        print(f"  Start a new session in {repo.name} after approval.")
        return
    print(f"  Last session start {started.isoformat(timespec='seconds')}.")
    sync_ok = events["session_start"].get("sync_ok")
    if sync_ok is True:
        print("  Team rules synced at session start.")
    elif sync_ok is False:
        print("  Sync failed or was incomplete. Team rules may be out of date.")
    else:
        print("  The sync result is unknown.")
    checked, caller = observed.mark(events, "command_check")
    checked_here = session == caller and checked is not None and checked >= started
    if checked_here:
        print("  Tugboat checked a tool call in that session.")
    else:
        print("  No matching command check yet.")
    saved, owner = observed.mark(events, "checkpoint_saved")
    if contract != 1:
        if session == owner and saved and saved >= started:
            print("  Tugboat saved a checkpoint in that session.")
        else:
            print("  Checkpoint saving is untested in that session.")
    if sync_ok is False:
        print("  Run tug sync to check the problem. Then start a new session.")
    elif sync_ok is not True:
        print("  Start a new session to verify sync.")
    elif not checked_here:
        print(f"  Ask {name} to run git status.")
    else:
        print("  Session sync and command checks verified.")


def _open(repo: Path, surface: str, executable: str) -> int:
    args = [executable]
    if surface == observed.COPILOT_VSCODE:
        args.append(os.fspath(repo))
    try:
        return subprocess.run(args, cwd=repo, check=False).returncode
    except OSError as error:
        raise TugError(f"Could not start {observed.NAMES[surface]}: {error.strerror}") from error


def offer(repo: Path) -> int:
    """The optional last step of interactive init. Repository setup has already finished."""
    try:
        if _configured(repo, observed.CODEX) == "Sync only":
            print("Codex is configured for sync only. Full hooks add command checks and checkpoints.")
    except TugError as error:
        print(f"Codex settings need review. {error}")
    choice = prompts.one("Connect a coding tool now?", [("continue", "Continue"), ("later", "Later")], default="later")
    if choice == "later":
        print("Run tug setup in this folder when you want to connect a coding tool.")
        return EXIT_OK
    try:
        return run(repo, None)
    except TugError as error:
        raise TugError(f"{error} Repository setup is saved. Run tug setup to retry.") from error


def run(start: str | Path, surface: str | None, *, check: bool = False) -> int:
    repo = apprepo.find_app_repo(start)
    state = teamcopy.read_state(repo)
    if state is None:
        raise TugError("Run tug init in this app repository first. Then run tug setup.")
    address = parse_team_repo_address(state["team_repo"])
    print(f"App repository: {repo}")
    if check or not prompts.interactive():
        for key in ([surface] if surface else HOSTS):
            _report(repo, key, address)
        print("These are local observations. Only the coding tool can show its current trust decision.")
        if not check:
            print("Run tug setup in an interactive terminal to make changes.")
        return EXIT_OK

    if not surface:
        options = [(key, observed.NAMES[key] + ("" if shutil.which(host.program) else f" ({host.program} not on PATH)"))
                   for key, host in HOSTS.items()]
        surface = prompts.one("Which coding tool do you want to set up?", [*options, ("cancel", "Cancel")])
    if surface == "cancel":
        print("Cancelled. No settings changed. Run tug setup to resume.")
        return EXIT_OK

    host = HOSTS[surface]
    name = observed.NAMES[surface]
    executable = shutil.which(host.program)
    if not executable:
        raise TugError(f"Cannot find {host.program}. Add it to PATH and run tug setup again.")
    executable = os.path.abspath(executable)
    program = hostfiles.resolve_tug_command()
    target = codexhooks.FILE if surface == observed.CODEX else settingsmerge.SETTINGS_FILE
    print(f"{name} will use {program} through {target}.")
    print("Tugboat syncs the team copy, checks tool calls and saves local checkpoints for linked tasks.")
    if surface == observed.CODEX:
        if teamcopy.contract(repo, address) < 2:
            print("This project uses contract 1. Codex checkpoints require contract 2.")
    else:
        print("Claude Code and Copilot share these local settings. Setup refreshes their generated files.")
    print("Tugboat will not grant trust. Folder trust can also enable commands from other project files.")
    print(host.review)
    if not prompts.confirm(f"Configure the local hooks and open {name} ({executable})?"):
        print("Cancelled. No settings changed. Run tug setup to resume.")
        return EXIT_OK

    if surface == observed.CODEX:
        print(codexhooks.configure(repo, program, extended=True))
    else:
        _configured(repo, surface)  # refuse redirected settings before refreshing the local files
        report = hostfiles.apply(repo, address, tug_command=program)
        if report.problems:
            raise TugError(hostfiles.render(report))
    if _configured(repo, surface) != "Hooks configured":
        raise TugError("Setup is incomplete. Run tug sync and then tug setup again.")
    observed.begin_setup(repo, surface)
    print("Approve only the settings you accept. Start a new session after approval.")
    print(f"Ask the agent to run git status. Run tug setup {surface} --check in Terminal to see which hooks ran.", flush=True)
    result = _open(repo, surface, executable)
    if result:
        print(f"{name} exited with code {result}. The local hooks are configured. Trust remains unverified.")
        print("Run tug setup to retry.")
        return EXIT_ERROR
    if surface != observed.COPILOT_VSCODE:
        _report(repo, surface, address)
    return EXIT_OK
