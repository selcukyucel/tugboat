"""One sync of an app repo: the team repo clone, the copy, and the agent tool files."""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import NamedTuple

from tugboat import aitools, aiuse, apprepo, ciworkflows, codexhooks, hostfiles, observed, paths, profile, releases, repolist, stories, sync, teamcopy
from tugboat.address import TeamRepoAddress
from tugboat.errors import TugError
from tugboat.version import Version, installed_version, parse_version

QUICK_FETCH_TIMEOUT = 10.0
QUICK_LOCK_WAIT = 2.0


class AppSync(NamedTuple):
    repo: Path
    sync: sync.SyncReport
    copy: teamcopy.CopyReport | None
    host: hostfiles.HostReport | None
    problem: str | None  # why the copy or the agent tool files could not be brought up to date
    unfinished: tuple[str, ...] = ()  # setup steps of the project that are still open
    profile_note: str | None = None  # what became of a profile change this machine proposed
    minimum: Version | None = None  # the oldest tool the project accepts, when this tool is older
    newer: Version | None = None  # a release newer than this tool, when one is known
    records: tuple[str, ...] = ()  # what the fetch of the task records found
    update_note: str = ""

    @property
    def rules_synced(self) -> bool:
        """A usable cached copy alone cannot confirm a successful rules refresh."""
        return (self.sync.ok and not self.problem and self.copy is not None and not self.copy.skipped
                and self.host is not None and not self.host.problems)


def unfinished_setup(address: TeamRepoAddress, repo: Path | None = None) -> tuple[tuple[str, ...], str | None, Version | None]:
    """What the profile says about this machine's setup, and about this app repo. Needs no network.

    Returns (the setup steps still open, news of this machine's own profile
    proposal, the project's minimum tool version when this tool is below it).
    The minimum is read from the approved profile only: a proposal that is
    not merged cannot raise or lower it.
    """
    try:
        working = profile.load(address)
    except TugError as error:
        return (str(error),), None, None
    lowest = profile.minimum(working.approved)
    minimum = parse_version(lowest) if lowest is not None and profile.below_minimum(working.approved) else None
    if working.profile is None:
        return ("this project has no profile yet. `tug init`, run in this repo in a terminal, creates it",), working.note, minimum
    stories.for_profile(address, working.profile)
    steps: list[str] = []
    if working.profile["tracker"]["criteria_source"] is None:
        steps.append(
            "where the project's stories keep their acceptance criteria is not chosen yet. "
            f"The skill `{hostfiles.CRITERIA_SKILL}` finds it in an agent session and saves the developer's pick"
        )
    if repo is not None:
        # Sync changes no file Git sees. It only says when the workflows of the CI checks and the profile disagree.
        steps += ciworkflows.unfinished(repo, address, working.profile["ci_features"])
    return tuple(steps), working.note, minimum


def run(repo: Path, address: TeamRepoAddress, *, force: bool = False, quick: bool = False) -> AppSync:
    from tugboat import syncgate
    mutex = apprepo.trust_file(repo).parent / "tugboat-install.lock"
    with sync._lock(mutex, QUICK_LOCK_WAIT if quick else sync.LOCK_WAIT) as held:
        if not held:
            raise TugError("Another installation sync is active. Run tug sync again after it completes.")
        syncgate.begin(repo, address.url)
        try:
            result = _run(repo, address, force=force, quick=quick)
        except (TugError, OSError) as error:
            syncgate.fail(repo, str(error))
            raise
        if result.rules_synced:
            syncgate.finish(repo)
        else:
            syncgate.fail(repo, result.problem or result.sync.error or "The rules sync did not complete.")
        return result


def _run(repo: Path, address: TeamRepoAddress, *, force: bool = False, quick: bool = False) -> AppSync:
    """Sync everything for one app repo. `quick` is for a session start, where the agent tool is waiting."""
    if apprepo.lock_required(repo):
        raise TugError("Use tug lock frozen. Legacy sync cannot replace a locked configuration.")
    if quick:
        report = sync.sync_team_repo(address, lock_wait=QUICK_LOCK_WAIT, fetch_timeout=QUICK_FETCH_TIMEOUT)
    else:
        report = sync.sync_team_repo(address)
    if not report.usable:
        return AppSync(repo, report, None, None, None)
    try:
        # The contract version is read before anything from the team repo is applied.
        profile.contract(paths.team_repo_clone(address))
    except TugError as error:
        return AppSync(repo, report, None, None, str(error))
    unfinished, profile_note, minimum = unfinished_setup(address, repo)
    # The tool's repo is asked at most once a day, and only when the network just worked.
    newer = releases.newer_release(ask=report.ok)
    copy = host = None
    problem = None
    try:
        # Neither step needs the network. Both work from what the last good sync fetched.
        copy = teamcopy.refresh_copy(repo, address, force=force)
        host = hostfiles.apply(repo, address)
    except TugError as error:
        problem = str(error)
    if host is not None:
        # A repo that an older tool set up joins the list here. A list that cannot be written must not stop a sync.
        with contextlib.suppress(Exception):
            repolist.record(repo, address.url)
    if copy is not None:
        # Read from the copy that was just brought up to date.
        step = aiuse.unfinished(aiuse.load(repo))
        unfinished += (step,) if step else ()
    update_note = ""
    if newer is not None and report.ok:
        from tugboat import autoupdate

        update_note = autoupdate.schedule()
    return AppSync(repo, report, copy, host, problem, unfinished, profile_note, minimum, newer, _records(address, quick=quick, reached=report.ok), update_note)


def _records(address: TeamRepoAddress, *, quick: bool, reached: bool) -> tuple[str, ...]:
    """Fetch the task records and check them. Never stops a sync."""
    from tugboat import expire, recordstore, recordverify

    lines = []
    try:
        if reached:
            fetched = recordverify.fetch(address, quick=quick)
            if fetched.new:
                lines.append(f"Task records: {fetched.new} new from GitHub.")
            if fetched.note:
                lines.append(f"Note: {fetched.note}.")
        listing = recordstore.read_all(address)  # read once, for both checks
        checked = recordverify.load(address, quick=quick, listing=listing)
        old = expire.notice(address, listing)
        if old:
            lines.append(old)
        if checked.unverified:
            count = len(checked.unverified)
            lines.append(f"Task records: {count} published record{'' if count == 1 else 's'} {'is' if count == 1 else 'are'} not used, because {'it is' if count == 1 else 'they are'} not verified. `tug records status` says why.")
    except Exception as error:  # noqa: BLE001 - records must never stop a sync
        lines.append(f"Note: the task records could not be checked ({type(error).__name__}: {error}).")
    return tuple(lines)


class SessionApproval(NamedTuple):
    context: str = ""
    system_message: str = ""


def session_approval(result: AppSync, surface: str) -> SessionApproval:
    """Only a fresh sync can establish that the active tool is excluded."""
    if not result.rules_synced:
        label = "Codex bootstrap" if surface == observed.CODEX else f"{observed.NAMES[surface]} approval"
        return SessionApproval(f"{label}: sync incomplete. Run tug sync to verify current team approval.")

    register = aitools.load(result.repo)
    # Preserve the Codex bootstrap instructions, even when there is no warning.
    from tugboat import guideaccess
    context = guideaccess.describe(guideaccess.check(result.repo, surface), surface)
    if surface == observed.CODEX:
        context += "\n" + aitools.codex_bootstrap(register, show_skill=True)
    if register.problem:
        return SessionApproval(context or aitools.approval(register, surface))
    if not register.excludes(surface):
        return SessionApproval(context)

    warning = aitools.approval_warning(surface)
    if warning not in context:
        context += "\n" + warning
    if surface in (observed.COPILOT_CLI, observed.COPILOT_VSCODE):
        # The shared Copilot hook delivers context to the agent.
        return SessionApproval(f"Show the developer this warning once in your first reply. {context}")
    return SessionApproval(context, warning)


def session_update(result: AppSync, surface: str) -> SessionApproval:
    if result.newer is None:
        return SessionApproval()
    message = (
        f"Tugboat {result.newer} is available. You have {installed_version()}. "
        + (result.update_note or "Run tug update to upgrade.")
    )
    if surface in (observed.COPILOT_CLI, observed.COPILOT_VSCODE):
        return SessionApproval(f"Show this update notice once in your first reply. {message}")
    return SessionApproval(message, message)


def render(result: AppSync, *, codex: bool | None = None) -> str:
    lines = []
    if result.minimum is not None:
        # First, because nothing this machine proposes or publishes is accepted until it is fixed.
        lines.append(
            f"This project needs tug {result.minimum} or newer, and this machine has {installed_version()}. "
            "Update it with `tug update`. Until then Tugboat opens no pull request in the team repo and publishes no task record."
        )
    lines.append(sync.render(result.sync))
    # The original sync-only Codex hook calls the ordinary CLI. Native hooks supply their own notice.
    if codex is None:
        with contextlib.suppress(TugError, OSError):
            codex = bool(codexhooks.installed(result.repo))
    if codex:
        lines.append(session_approval(result, observed.CODEX).context)
    if result.copy is not None:
        lines.append(teamcopy.render(result.copy, result.repo))
    if result.host is not None:
        lines.append(hostfiles.render(result.host))
    if result.problem:
        lines.append(f"Note: this repo's files were not all brought up to date: {result.problem}")
    if result.profile_note:
        lines.append(result.profile_note)
    lines.extend(f"Setup is not finished: {step}." for step in result.unfinished)
    lines.extend(result.records)
    if result.newer is not None:
        lines.append(f"A newer Tugboat is released: {result.newer}. This machine has {installed_version()}. `tug update` installs it.")
    if result.update_note:
        lines.append(result.update_note)
    return "\n".join(lines)
