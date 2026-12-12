"""Guide one developer through repository-local hook setup. The host owns trust."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import NamedTuple

from tugboat import apprepo, codexhooks, hostfiles, observed, permissions, prompts, settingsmerge, teamcopy
from tugboat.address import parse_team_repo_address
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


def _report(repo: Path, surface: str) -> None:
    name = observed.NAMES[surface]
    try:
        state = _configured(repo, surface)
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
    started, session = observed.mark(events, "session_start")
    if started is None:
        print("  No session start observed. " + HOSTS[surface].review)
        return
    print(f"  Last session start {started.isoformat(timespec='seconds')}.")
    checked, caller = observed.mark(events, "command_check")
    if session and session == caller and checked and checked >= started:
        print("  Tugboat checked a tool call in that session.")
    else:
        print("  No matching command check yet. Ask the agent to run git status.")
    saved, owner = observed.mark(events, "checkpoint_saved")
    if session and session == owner and saved and saved >= started:
        print("  Tugboat saved a checkpoint in that session.")


def _open(repo: Path, surface: str, executable: str) -> int:
    args = [executable]
    if surface == observed.COPILOT_VSCODE:
        args.append(os.fspath(repo))
    try:
        return subprocess.run(args, cwd=repo, check=False).returncode
    except OSError as error:
        raise TugError(f"Could not start {observed.NAMES[surface]}: {error.strerror}") from error


def run(start: str, surface: str | None, *, check: bool = False) -> int:
    repo = apprepo.find_app_repo(start)
    state = teamcopy.read_state(repo)
    if state is None:
        raise TugError("Run tug init in this app repository first. Then run tug setup.")
    print(f"App repository: {repo}")
    if check or not prompts.interactive():
        for key in ([surface] if surface else HOSTS):
            _report(repo, key)
        print("These are local observations. Only the coding tool can show its current trust decision.")
        if not check:
            print("Run tug setup in an interactive terminal to make changes.")
        return EXIT_OK

    if not surface:
        options = [(key, observed.NAMES[key] + ("" if shutil.which(host.program) else f" ({host.program} not on PATH)"))
                   for key, host in HOSTS.items()]
        surface = prompts.one("Which coding tool do you want to set up?", [*options, ("cancel", "Cancel")])
    if surface == "cancel":
        print("Cancelled. No settings changed.")
        return EXIT_OK

    host = HOSTS[surface]
    name = observed.NAMES[surface]
    executable = shutil.which(host.program)
    if not executable:
        raise TugError(f"Cannot find {host.program}. Add it to PATH and run tug setup again.")
    executable = os.path.abspath(executable)
    program = hostfiles.resolve_tug_command()
    address = parse_team_repo_address(state["team_repo"])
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
        print("Cancelled. No settings changed.")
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
    print("Approve only the settings you accept. Start a new session after approval.")
    print("Ask the agent to run git status. Run tug setup --check in Terminal to see which hooks ran.", flush=True)
    result = _open(repo, surface, executable)
    if result:
        print(f"{name} exited with code {result}. The local hooks are configured. Trust remains unverified.")
        return EXIT_ERROR
    if surface != observed.COPILOT_VSCODE:
        _report(repo, surface)
    return EXIT_OK
