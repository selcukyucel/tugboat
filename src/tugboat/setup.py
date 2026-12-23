"""Guide one developer through repository-local hook setup. The host owns trust."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import NamedTuple

from tugboat import aitools, apprepo, codexhooks, hostfiles, observed, onboarding_progress, permissions, prompts, settingsmerge, teamcopy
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


def _review_agents(repo: Path, surface: str) -> None:
    from tugboat import analysis, formats

    missing = [role for role in formats.REVIEW_ROLES if not analysis.reviewer_digest(repo, surface, role)]
    if missing:
        print("Missing or unverified review agents: " + ", ".join(missing) + ". Check team approval and run tug sync.")
    print(f"{observed.NAMES[surface]}: independent review isolation is unverified.")


def report(repo: Path, surface: str, address: TeamRepoAddress) -> str:
    """Print the tool check and return the first step still needed."""
    from tugboat import doctor

    from tugboat import guideaccess
    print(guideaccess.describe(guideaccess.check(repo, surface), surface))
    name = observed.NAMES[surface]
    print(aitools.approval(aitools.load(repo), surface))
    _review_agents(repo, surface)
    print("Tracker comments require manual posting. Hooks cannot verify account-bound confirmation.")
    try:
        state = _configured(repo, surface)
        contract = teamcopy.contract(repo, address) if surface == observed.CODEX and state == "Hooks configured" else None
    except TugError as error:
        print(f"{name} — {error}")
        return "repair"
    print(f"{name} — {state}.")
    if state != "Hooks configured":
        if state == "Protection rules unavailable":
            print("  Run tug sync. Check the protection rules with tug doctor.")
            return "sync"
        print(f"  Run tug setup {surface} for guided setup.")
        return "configure"
    events = observed.read(repo).get(surface, {})
    attempt, previous = observed.mark(events, "setup_started")
    started, session = observed.mark(events, "session_start")
    if contract == 1:
        print("  Codex checkpoints require contract 2.")
    if started is None or not session or (attempt and (started <= attempt or session == previous)):
        print("  No fresh session verified. " + HOSTS[surface].review)
        print(f"  Start a new session in {repo.name} after approval.")
        return "session"
    now = datetime.now(timezone.utc)
    if not timedelta(0) <= now - started <= timedelta(days=doctor.STALE_DAYS):
        print("  The recorded session is stale or dated in the future. Start a new session.")
        return "session"
    context = onboarding_progress.evidence(repo, surface)
    if not context or events["session_start"].get("context") != context:
        print("  No matching session for this account, checkout and configuration. Start a new session.")
        return "session"
    print(f"  Last session start {started.isoformat(timespec='seconds')}.")
    sync_ok = events["session_start"].get("sync_ok")
    if sync_ok is True:
        print("  Team rules synced at session start.")
    elif sync_ok is False:
        print("  Sync failed or was incomplete. Team rules may be out of date.")
    else:
        print("  The sync result is unknown.")
    checked, caller = observed.mark(events, "command_check")
    checked_here = (session == caller and checked is not None and started <= checked <= now
                    and events["command_check"].get("context") == context)
    if checked_here:
        print("  Tugboat checked a tool call in that session.")
    else:
        print("  No matching command check yet.")
    saved, owner = observed.mark(events, "checkpoint_saved")
    if contract != 1:
        if session == owner and saved and started <= saved <= now and events["checkpoint_saved"].get("context") == context:
            print("  Tugboat saved a checkpoint in that session.")
        else:
            print("  Checkpoint saving is untested in that session.")
    if sync_ok is False:
        print("  Run tug sync to check the problem. Start a fresh session after a successful sync.")
        return "session"
    if sync_ok is not True:
        print("  Start a new session to verify sync.")
        return "session"
    if not checked_here:
        print(f"  Ask {name} to run git status.")
        return "command"
    print("  Session sync and command checks verified.")
    return "ready"


def _open(repo: Path, surface: str, executable: str) -> int:
    args = [executable]
    if surface == observed.COPILOT_VSCODE:
        args.append(os.fspath(repo))
    try:
        return subprocess.run(args, cwd=repo, check=False).returncode
    except OSError as error:
        raise TugError(f"Could not start {observed.NAMES[surface]}: {error.strerror}") from error


def offer(repo: Path, address: TeamRepoAddress) -> int:
    """The optional last step of interactive init. Repository setup has already finished."""
    from tugboat import autoupdate

    autoupdate.offer_onboarding()
    try:
        if _configured(repo, observed.CODEX) == "Sync only":
            print("Codex is configured for sync only. Full hooks add command checks and checkpoints.")
    except TugError as error:
        print(f"Codex settings need review. {error}")
    onboarding_progress.save(repo, address, "choose")
    choice = prompts.one("Connect a coding tool now?", [("continue", "Continue"), ("later", "Later")], default="later")
    if choice == "later":
        onboarding_progress.save(repo, address, "later")
        print("Run tug setup to connect a coding tool, or tug init --resume to continue onboarding.")
        return EXIT_OK
    try:
        return run(repo, None)
    except TugError as error:
        raise TugError(f"{error} Repository setup is saved. Run tug setup to retry.") from error


def choose_tool() -> str | None:
    options = [(key, observed.NAMES[key] + ("" if shutil.which(host.program) else f" ({host.program} not on PATH)"))
               for key, host in HOSTS.items()]
    choice = prompts.one("Which coding tool do you want to set up?", [*options, ("cancel", "Cancel")])
    if choice == "cancel":
        print("Cancelled. No settings changed. Run tug setup to resume.")
        return None
    return choice


def _request_approval(address: TeamRepoAddress, revision: str, surface: str) -> None:
    from tugboat import teampr

    name = observed.NAMES[surface]
    entry = json.dumps(aitools.agent_entry(surface), separators=(",", ":"))
    print(f"Team repository: {address.host}/{address.slug} at {revision[:12]}.")
    print(f"Add {entry} to agent_tools in {aitools.FILE}.")
    print("Approval applies to the whole team, including work beyond bootstrap. The AI policy and model list still apply.")
    if not prompts.confirm("Push this change to a new team branch and open a pull request?"):
        print(f"Cancelled. Nothing was proposed. Run tug setup {surface} to try again.")
        return
    proposal = teampr.propose(
        address, title=f"Request team approval for {name}", name=f"approve-{surface}",
        body=f"Add {name} to the team's approved agent tools. The AI policy and model restrictions still apply.",
        changes={}, add_agent=surface, create_at=revision,
    )
    print(teampr.render(proposal))
    print(f"After merge, run tug sync in this app checkout. Run tug setup {surface} to continue.")


def run(start: str | Path, surface: str | None, *, check: bool = False) -> int:
    repo = apprepo.find_app_repo(start)
    state = teamcopy.read_state(repo)
    if state is None:
        raise TugError("Run tug init in this app repository first. Then run tug setup.")
    address = parse_team_repo_address(state["team_repo"])
    print(f"App repository: {repo}")
    if check or not prompts.interactive():
        for key in ([surface] if surface else HOSTS):
            report(repo, key, address)
        print("These are local observations. Only the coding tool can show its current trust decision.")
        if not check:
            print("Run tug setup in an interactive terminal to make changes.")
        return EXIT_OK

    from tugboat.layers import check_legacy_install
    check_legacy_install(repo)
    surface = surface or choose_tool()
    if not surface:
        return EXIT_OK

    host = HOSTS[surface]
    name = observed.NAMES[surface]
    register = aitools.load(repo)
    print(aitools.approval(register, surface))
    _review_agents(repo, surface)
    print("Tracker comments require manual posting. Hooks cannot verify account-bound confirmation.")
    executable = shutil.which(host.program)
    if not executable:
        onboarding_progress.save(repo, address, "configure", surface)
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
    if register.excludes(surface):
        print(f"Type request to ask the team to approve {name}. This leaves local hooks unchanged.")
        print(f"Type yes to configure local hooks and open {name} ({executable}) without changing team permissions.")
        answer = prompts.text("How do you want to continue? (request, yes, no)", default="no").lower()
        if answer == "request":
            _request_approval(address, state["revision"], surface)
            return EXIT_OK
        configure = answer in ("yes", "y")
    else:
        configure = prompts.confirm(f"Configure the local hooks and open {name} ({executable})?")
    if not configure:
        print("Cancelled. No settings changed. Run tug setup to resume.")
        return EXIT_OK

    onboarding_progress.save(repo, address, "configure", surface)
    if surface == observed.CODEX:
        print(codexhooks.configure(repo, program, extended=True))
    else:
        _configured(repo, surface)  # refuse redirected settings before refreshing the local files
        refreshed = hostfiles.apply(repo, address, tug_command=program)
        if refreshed.problems:
            raise TugError(hostfiles.render(refreshed))
    if _configured(repo, surface) != "Hooks configured":
        raise TugError("Setup is incomplete. Run tug sync and then tug setup again.")
    observed.begin_setup(repo, surface)
    return launch(repo, surface, address, executable)


def launch(repo: Path, surface: str, address: TeamRepoAddress, executable: str) -> int:
    """Open a confirmed tool without repeating configuration or granting trust."""
    name = observed.NAMES[surface]
    onboarding_progress.save(repo, address, "launch", surface)
    print("Approve only the settings you accept. Start a new session after approval.")
    print(f"Ask the agent to run git status. Run tug setup {surface} --check in Terminal to see which hooks ran.", flush=True)
    result = _open(repo, surface, executable)
    if result:
        print(f"{name} exited with code {result}. The local hooks are configured. Trust remains unverified.")
        print("Run tug setup to retry.")
        return EXIT_ERROR
    onboarding_progress.save(repo, address, "verify", surface)
    if surface != observed.COPILOT_VSCODE:
        report(repo, surface, address)
    return EXIT_OK
