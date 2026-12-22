"""Resume one activity from local evidence. Checks never fetch or launch anything."""

from __future__ import annotations

import contextlib
import os
import re
import shutil
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from tugboat import apprepo, detect, doctor, observed, onboarding, onboarding_progress, paths, profile
from tugboat import prompts, setup, sync, team_repo, teamcopy
from tugboat.address import TeamRepoAddress, parse_team_repo_address
from tugboat.errors import EXIT_ERROR, EXIT_OK, TugError
from tugboat.gitrun import git

# Labels used by the optional Team links table. We never follow URLs from Markdown.
MATERIAL = {
    "product": "Story and acceptance criteria",
    "qa": "Test plan and build report",
    "manager": "Delivery risks and owners",
    "designer": "Design and screenshots",
}


def _sync_issue(address: TeamRepoAddress) -> str | None:
    local = sync.read_state(address)
    stamp = local["last_success_at"]
    if not stamp:
        return "No successful team sync is recorded."
    print(f"Last successful team sync: {stamp}.")
    if local["last_error"] is not None:
        return "The last sync failed. The cached team information may be out of date."
    age = datetime.now(timezone.utc) - datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    if not timedelta(0) <= age <= timedelta(days=doctor.STALE_DAYS):
        return "The last sync is stale or dated in the future."
    return None


def _material(clone: Path, revision: str, label: str) -> str:
    """Only inspect the expected table. Do not expose private links or fetch them."""
    with contextlib.suppress(TugError):
        entry = git("ls-tree", "-l", revision, "--", team_repo.GUIDE, cwd=clone)
        if entry.startswith("100") and int(entry.split()[3]) <= team_repo.MAX_MARKDOWN_BYTES:
            text = git("show", f"{revision}:{team_repo.GUIDE}", cwd=clone)
            links = text.partition("## Team links")[2].partition("\n## ")[0]
            for line in links.splitlines():
                cells = [part.strip() for part in line.strip().strip("|").split("|")]
                if len(cells) != 3 or cells[0] != label or not re.search(r"https://[^\s/)]+", cells[1]):
                    continue
                status = f"{label}: the guide lists a link. Access is untested."
                try:
                    reviewed = date.fromisoformat(cells[2])
                except ValueError:
                    return status + " The review date is unknown."
                days = (datetime.now(timezone.utc).date() - reviewed).days
                if not 0 <= days <= doctor.STALE_DAYS:
                    return status + f" Review date {reviewed} is stale or in the future."
                return status + f" The guide lists a review date of {reviewed}."
    return f"{label}: no link verified. Use the example or ask the team for approved material."


def reader(address: TeamRepoAddress | None, activity: str) -> None:
    print(onboarding.ACTIVITIES[activity])
    if not address:
        onboarding.example(activity)
        guide = "https://github.com/selcukyucel/tugboat/blob/main/src/tugboat/starter/" + team_repo.GUIDE
        print(f"Start here in your browser: {guide}#{activity}")
        print(f"Compare setups: {guide}#choose-a-setup")
        return
    issue = _sync_issue(address)
    if issue:
        print(issue)
    base = f"https://{address.host}/{address.slug}"
    if not onboarding.has_guide(address):
        onboarding.example(activity)
        print(f"Open the team overview: {base}")
        print("Select Start here. If the link is missing, ask a maintainer for the team guide.")
        return
    clone = paths.team_repo_clone(address)
    revision = teamcopy.approved_revision(clone)
    print(f"Team guide available from the last fetched revision {revision[:7]}. Browser access is untested.")
    if activity in MATERIAL:
        print(_material(clone, revision, MATERIAL[activity]))
    print(f"Open the guide: {base}/blob/main/{team_repo.GUIDE}#{activity}")


def _project(repo: Path, address: TeamRepoAddress) -> str | None:
    """Return a repair action, if any. Pending proposals stay untouched."""
    state = teamcopy.read_state(repo)
    if not state:
        print("The local setup record is missing or damaged.")
        return "init"
    if parse_team_repo_address(state["team_repo"]) != address:
        raise TugError("This checkout belongs to a different team. Check the folder and team address.")
    remote = detect.remote_address(repo)
    if not remote or remote.host != address.host:
        print("The app remote does not match this team's GitHub host. Check the remote before continuing.")
        return "stop"
    copy = teamcopy.copy_path(repo)
    if copy.parent.is_symlink() or copy.is_symlink():
        print("The local team folder is a symbolic link. Check the folder before continuing.")
        return "stop"
    if not all(isinstance(state[key], str) and state[key].isprintable() for key in ("revision", "tool_version")):
        print("The local setup record is damaged.")
        return "rebuild"
    if copy.is_dir():
        # Ordinary sync skips the copy when its recorded revision still matches.
        try:
            count = sum(1 for item in copy.rglob("*") if not item.is_symlink() and item.is_file())
        except OSError:
            print("Cannot read the local team folder. Check folder access before continuing.")
            return "stop"
        if type(state["files"]) is not int or count != state["files"]:
            print("The local team folder has a different file count from the last sync.")
            return "rebuild"
    issue = _sync_issue(address)
    if issue:
        print(issue)
        return "sync"
    for check in doctor.check_copy(repo, address, state) + doctor.check_host_files(repo):
        if check.result != doctor.PASSED:
            print(check.text)
            return "sync"
    working = profile.load(address, read_only=True)
    if profile.below_minimum(working.approved):
        print("This team needs a newer Tugboat. Run tug update.")
        return "stop"
    if not working.profile or not profile.find_repo(working.profile, remote.slug):
        print("This app is missing from the team profile.")
        return "init"
    if working.pending:
        if not working.pending.branch:
            print("The profile proposal did not reach the team repository. Your local choices are saved.")
            return "init"
        print("A project profile proposal awaits review. This checkout uses the local proposal.")
    print(f"App setup available for {remote.slug} at team revision {state['revision'][:7]}.")
    return None


def _refresh(repo: Path, address: TeamRepoAddress, *, force: bool = False) -> bool:
    from tugboat import appsync

    result = appsync.run(repo, address, force=force)
    print(appsync.render(result))
    return result.rules_synced


def _developer(repo: Path, address: TeamRepoAddress, surface: str | None, resume: bool) -> int:
    action = _project(repo, address)
    question = ("Fetch the team repository, replace .tugboat/team/ and refresh tool files?" if action == "rebuild"
                else "Fetch the team repository and refresh local rules and tool files?")
    if action in ("sync", "rebuild") and resume and prompts.confirm(question):
        if not _refresh(repo, address, force=action == "rebuild"):
            print("Setup remains incomplete. Run tug doctor to review the problem.")
            return EXIT_ERROR
        return _developer(repo, address, surface, False)
    if action == "init":
        print("Run tug init and choose Develop a change to review the project setup.")
    elif action == "sync":
        print("Run tug sync to refresh this checkout. Then run tug init --resume.")
    elif action == "rebuild":
        print("Check .tugboat/team/ for local changes before running tug sync --force.")
    if action:
        return EXIT_OK

    position = onboarding_progress.load(repo, address)
    if position and position.step == "roles" and not surface:
        if not resume:
            print("Role selection is unfinished. Run tug init --resume to continue or skip it.")
            return EXIT_OK
        onboarding.personalise(address, "developer")
        return setup.offer(repo, address)
    if resume:
        from tugboat import autoupdate

        autoupdate.offer_onboarding()
    if not surface and position:
        surface = position.surface
    if not surface:
        if position and position.step == "later":
            print("You deferred coding tool setup.")
        if not resume:
            print("Choose a coding tool with tug init --resume.")
            return EXIT_OK
        surface = setup.choose_tool()
        if not surface:
            return EXIT_OK

    host = setup.HOSTS[surface]
    executable = shutil.which(host.program)
    if not executable:
        if resume:
            onboarding_progress.save(repo, address, "configure", surface)
        print(f"Cannot find {host.program}. Add it to PATH and run tug init --resume --tool {surface}.")
        return EXIT_OK
    if position and position.surface == surface and position.step == "launch":
        print("The previous launch did not finish. Checking the current hook settings.")
    step = setup.report(repo, surface, address)
    if resume and step in ("ready", "command") and (not position or position.surface != surface):
        onboarding_progress.save(repo, address, "verify", surface)
    if step == "ready":
        print(f"{observed.NAMES[surface]} hooks are ready. Check the separate team approval result.")
        print("This check does not verify a build, tracker access or signing authority.")
    elif step == "configure" and resume:
        return setup.run(repo, surface)
    elif step == "sync" and resume and prompts.confirm("Retry sync and refresh local rules and tool files?"):
        if not _refresh(repo, address):
            print("Sync remains incomplete. Run tug doctor to review the problem.")
            return EXIT_ERROR
        print("Start a new session to verify sync and command checks.")
    elif step == "session" and resume:
        program = os.path.abspath(executable)
        if prompts.confirm(f"Open {observed.NAMES[surface]} ({program}) without changing its settings?"):
            return setup.launch(repo, surface, address, program)
    return EXIT_OK


def run(start: str | os.PathLike[str], team: str | None, activity: str | None, surface: str | None, *, resume: bool) -> int:
    address, in_app = onboarding._context(start, team)
    account = onboarding._account(address)
    prefs = onboarding._load(onboarding._file(address, account)) if address and account else None
    if not activity:
        activity = prefs.activity if prefs else ("developer" if in_app else "explore")
        if surface:
            activity = "developer"
    if address:
        print(f"Team: {address.slug}")
    if activity != "developer":
        reader(address, activity)
        return EXIT_OK
    print(f"Onboarding — {onboarding.ACTIVITIES[activity]}")
    if not in_app or not address:
        print("Open the app checkout and run tug init. Choose Develop a change.")
        return EXIT_OK
    return _developer(apprepo.find_app_repo(start), address, surface, resume and prompts.interactive())
