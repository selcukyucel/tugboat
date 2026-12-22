"""Starting a task: the picked story becomes a task on this machine.

`tug task start KEY` takes a story from the list the skill
`tug-pick-story` kept, and writes two records: a claim (this developer,
on this machine, now) and the task's first event, which holds the story.
Both are written on the machine. In a terminal the developer is asked
whether to publish them now; from an agent they wait for `tug records
publish`, which asks the developer through the agent tool.

Three rules:

- Nothing changes in the tracker. Assignee and status stay as they are.
- A claim locks nothing. When another machine holds the story, the
  developer is told who and since when, and the start goes ahead.
- The work happens where the developer says: the current checkout, a new
  branch, or a new worktree. Nothing is reset, stashed, or deleted. A new
  branch carries the developer's uncommitted changes with it, as Git
  does; when Git cannot do that without losing something, it refuses, and
  so does the start.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path
from typing import Any, NamedTuple

from tugboat import brief, detect, hostfiles, questionstate, recordcheck, recordstore, recordverify, records, stories, taskstate, teamcopy
from tugboat.address import TeamRepoAddress
from tugboat.errors import TugError
from tugboat.gitrun import GitError, git
from tugboat.recordstore import Stored
from tugboat.strict_json import canonical_json, read_json_file
from tugboat.version import installed_version

FIRST_ACTION = "Plan the work with the developer."
_REPOSITORY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$")


class TaskStateSummary(NamedTuple):
    step: str | None
    last_at: str


class Started(NamedTuple):
    workspace: Path  # where the work happens: the repo, or the new worktree
    branch: str | None
    commit: str
    written: tuple[Stored, ...]  # claim and first event, or a resume event linking another chat to existing work
    others: tuple[taskstate.Claim, ...]  # claims of other machines on the same story and repo
    earlier: TaskStateSummary | None  # set when the task was started before
    questions: tuple[str, ...] = ()


def _ask(repo: Path, *args: str) -> str | None:
    try:
        return git(*args, cwd=repo, timeout=10.0) or None
    except GitError:
        return None


def _base(repo: Path, given: str | None, default_branch: str | None) -> str:
    """What a new branch starts from: the one given, else the default branch as last fetched, else the current commit."""
    if given:
        if _ask(repo, "rev-parse", "--verify", "--quiet", f"{given}^{{commit}}") is None:
            raise TugError(f"'{given}' is not a commit, branch, or tag in this repo. Nothing was started.")
        return given
    if default_branch and _ask(repo, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{default_branch}^{{commit}}"):
        return f"origin/{default_branch}"
    return "HEAD"


def _check_branch_name(repo: Path, name: str) -> None:
    try:
        git("check-ref-format", "--branch", name, cwd=repo)
    except GitError as error:
        raise TugError(f"'{name}' is not a valid branch name. Nothing was started.") from error
    if _ask(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{name}"):
        raise TugError(f"the branch '{name}' exists already. Switch to it yourself, or give another name. Nothing was started.")


def prepare_workspace(repo: Path, *, branch: str | None, worktree: str | None, base: str | None, default_branch: str | None, pending: Path | None = None) -> Path:
    """Make the branch or the worktree. Returns where the work happens. Never resets, stashes, or deletes."""
    if worktree and not branch:
        raise TugError("a worktree needs a branch of its own: pass --branch NAME too. Nothing was started.")
    if not branch:
        return repo
    _check_branch_name(repo, branch)
    start = _base(repo, base, default_branch)
    if worktree:
        target = Path(worktree).expanduser().resolve()
        if target.exists() and any(target.iterdir()):
            raise TugError(f"{target} exists and is not empty. Nothing was started.")
    if pending:
        # Record the intended base before Git changes the checkout. Only a matching HEAD can recover it.
        from tugboat import taskreport

        commit = git("rev-parse", "--verify", f"{start}^{{commit}}", cwd=repo)
        taskreport.save(pending, canonical_json(commit))
    if worktree:
        try:
            git("worktree", "add", "--quiet", "-b", branch, str(target), start, cwd=repo, timeout=60.0)
        except GitError as error:
            if pending:
                pending.unlink(missing_ok=True)
            raise TugError(f"Git could not make the worktree ({error.reason}). Nothing was started.") from error
        return target
    try:
        # Uncommitted changes come along. When they cannot, Git refuses and changes nothing.
        git("switch", "--quiet", "-c", branch, start, cwd=repo, timeout=60.0)
    except GitError as error:
        if pending:
            pending.unlink(missing_ok=True)
        raise TugError(f"Git could not switch to a new branch from {start} without touching your changes ({error.reason}). Nothing was started.") from error
    return repo


def set_up_worktree(worktree: Path, address: TeamRepoAddress) -> str:
    """Give a new worktree Tugboat's files, so that its sessions get the rules and the checks. Returns the sync report."""
    from tugboat import appsync

    return appsync.render(appsync.run(worktree, address))


def _base_record(kind: str, task: dict[str, Any], repo: str, platform: str, author: str, machine: str, moment: datetime, *, contract: int) -> dict[str, Any]:
    """The fields every record has, in the version that the team repo's contract version gives."""
    base = {
        "schema": records.write_schema(kind, contract),
        "id": records.new_id(moment),
        # To the microsecond: two records a command writes in the same second must keep their order.
        "at": moment.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
    }
    if contract >= 2:
        base["tool"] = "tugboat"
    return {
        **base,
        "tool_version": str(installed_version()),
        "task": dict(task),
        "repo": repo,
        "platform": platform,
        "author": author,
        "machine": machine,
    }


def _resume_record(
    state: taskstate.TaskState,
    *,
    author: str,
    machine: str,
    contract: int,
    moment: datetime,
    branch: str | None,
    commit: str,
    session: str | None,
    surface: str | None,
    revision: str,
) -> dict[str, Any]:
    """Link an explicit task resume to its chat without resetting the work's state."""
    next_action = state.next_action or FIRST_ACTION
    if state.handover is not None:
        next_action = brief.one_line(state.handover["next_steps"], 500)
    return {
        **_base_record(records.EVENT, state.task, state.repo, state.platform, author, machine, moment, contract=contract),
        "branch": branch,
        "commit": commit,
        "session": session,
        "surface": surface,
        "team_repo_revision": revision,
        "step": records.RESUMED,
        "results": [],
        "next_action": next_action,
        "agent": {"produced": False, "files": []},
    }


def _serialise(operation):
    """Keep the claim lookup and workspace creation together across local sessions."""
    @wraps(operation)
    def locked(repo, address, *args, **kwargs):
        from tugboat import paths, sync

        with sync.hold_lock(paths.records_lock_file(address).with_suffix(".start.lock"), 30) as held:
            if not held:
                raise TugError("Another task start is in progress. Check tug status before retrying.")
            return operation(repo, address, *args, **kwargs)
    return locked


def _linked(address: TeamRepoAddress, state: taskstate.TaskState, author: str, machine: str,
            branch: str | None, session: str, surface: str) -> bool:
    kept, _ = taskstate.within_window(recordverify.load(address).listing.records)
    local = [item for item in kept if item.record["repo"].lower() == state.repo.lower()]
    binding = taskstate.session_binding(local, author, machine, session, surface)
    if not binding or binding["branch"] != branch or binding["task"] != state.task:
        return False
    return any(claim.machine == machine and claim.author.lower() == author.lower()
               and datetime.fromisoformat(claim.at) <= datetime.fromisoformat(binding["at"])
               for claim in state.claims)


def _existing_workspace(repo: Path, state: taskstate.TaskState, author: str, machine: str,
                        branch: str | None, worktree: str | None) -> Path | None:
    """Only reuse the requested branch in this Git repository for a recorded local task."""
    if not branch or not any(
        item.record.get("branch") == branch and item.record.get("step") in (records.STARTED, records.RESUMED)
        and item.record["machine"] == machine and item.record["author"].lower() == author.lower()
        for item in state.history
    ):
        return None
    return _matching_workspace(repo, branch, worktree)


def _matching_workspace(repo: Path, branch: str, worktree: str | None) -> Path | None:
    target = Path(worktree).expanduser().resolve() if worktree else repo
    if not target.is_dir() or _ask(target, "symbolic-ref", "--quiet", "--short", "HEAD") != branch:
        return None
    common = ("rev-parse", "--path-format=absolute", "--git-common-dir")
    if _ask(target, "rev-parse", "--show-toplevel") != str(target.resolve()):
        return None
    root = _ask(repo, *common)
    return target if root and root == _ask(target, *common) else None


def _pending_start(repo, address, task, author, machine, branch, worktree, base, *, operation="start"):
    """A receipt belongs to one Git checkout, user and requested operation."""
    from tugboat import paths

    target = Path(worktree).expanduser().resolve() if worktree else repo.resolve()
    identity = [operation, str(repo.resolve()), str(target), task, author.lower(), machine, branch, base]
    name = hashlib.sha256(canonical_json(identity).encode()).hexdigest()
    return paths.stories_file(address).with_suffix(".starts") / name


def _recover_workspace(repo: Path, branch: str | None, worktree: str | None, pending: Path) -> Path | None:
    if branch and pending.is_file():
        target = _matching_workspace(repo, branch, worktree)
        if target and read_json_file(pending) == _ask(target, "rev-parse", "--verify", "HEAD^{commit}"):
            return target
    return None


@_serialise
def start(
    repo: Path,
    address: TeamRepoAddress,
    key: str,
    *,
    login: str | None = None,
    branch: str | None = None,
    worktree: str | None = None,
    base: str | None = None,
    session: str | None = None,
    surface: str | None = None,
    quick: bool = False,
) -> Started:
    """Start the task of one kept story in this app repo. Raises TugError, with nothing written, when it cannot."""
    key = full_key(key, address, repo)
    saved = stories.load(address)
    if saved is None:
        raise TugError("no assigned stories are kept on this machine yet. The skill `tug-pick-story` reads them from the tracker in an agent session.")
    story = stories.find(saved, key)
    if story is None:
        raise TugError(f"{key} is not among the kept stories. The skill `tug-pick-story` reads them again; `tug stories list` shows them.")
    remote = detect.remote_address(repo)
    if remote is None:
        raise TugError("this repo has no GitHub address that Tugboat can read, so no record can be about it.")
    entry = hostfiles.repo_entry(repo, address)
    contract = teamcopy.contract(repo, address)  # the version the records are written in
    if entry is None:
        raise TugError(f"{remote.slug} is not in the project profile. `tug init` in this repo proposes it.")
    author = login or brief.signing_account(address)
    if author is None:
        raise TugError(
            "this machine has no signing key that the team repo lists, so Tugboat cannot tell which GitHub account starts the task. "
            "Set it up with `tug signing use` and `tug signing propose`, or pass --login ACCOUNT. Nothing was started."
        )
    state_of_app = teamcopy.read_state(repo)
    if state_of_app is None:
        raise TugError("this folder is not set up with Tugboat. Run `tug init` first. Nothing was started.")
    machine = brief.machine_name()

    # Who holds the story already: from the newest records other machines published.
    recordverify.fetch(address, quick=quick)
    loaded = taskstate.load(address, story.task, remote.slug)
    others: tuple[taskstate.Claim, ...] = ()
    earlier = None
    mine = False
    if loaded.state is not None:
        others = tuple(claim for claim in loaded.state.claims if not (claim.machine == machine and claim.author.lower() == author.lower()))
        mine = len(others) != len(loaded.state.claims)
        if mine and loaded.state.step is not None:
            earlier = TaskStateSummary(loaded.state.step, loaded.state.last_at)

    pending = _pending_start(repo, address, story.task, author, machine, branch, worktree, base)
    workspace = _existing_workspace(repo, loaded.state, author, machine, branch, worktree) if earlier else None
    new_location = workspace is None and bool(branch)
    workspace = workspace or _recover_workspace(repo, branch, worktree, pending)
    if workspace is None:
        workspace = prepare_workspace(repo, branch=branch, worktree=worktree, base=base, default_branch=entry.get("default_branch"), pending=pending)
    commit = _ask(workspace, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
    if commit is None:
        raise TugError("this repo has no commit yet, so a task cannot say where it starts.")
    if any(q.decision_lines for q in loaded.questions):
        loaded = loaded._replace(questions=taskstate.load(address, story.task, remote.slug, commit=commit, checkout=workspace).questions)
    current_branch = _ask(workspace, "symbolic-ref", "--quiet", "--short", "HEAD")
    if earlier is not None:
        written = ()
        if new_location or (session is not None and not _linked(address, loaded.state, author, machine, current_branch, session, surface)):
            event = _resume_record(
                loaded.state, author=author, machine=machine, contract=contract, moment=datetime.now(timezone.utc),
                branch=current_branch, commit=commit, session=session, surface=surface, revision=state_of_app["revision"],
            )
            written = (recordcheck.write(address, event),)
        pending.unlink(missing_ok=True)
        return Started(workspace, current_branch, commit, written, others, earlier, tuple(questionstate.summary(loaded.questions)))

    moment = datetime.now(timezone.utc)
    claim = _base_record(records.CLAIM, story.task, remote.slug, entry["platform"], author, machine, moment, contract=contract)
    event = {
        **_base_record(records.EVENT, story.task, remote.slug, entry["platform"], author, machine, moment, contract=contract),
        "branch": current_branch,
        "commit": commit,
        "session": session,
        "surface": surface,
        "team_repo_revision": state_of_app["revision"],
        "step": records.STARTED,
        "results": [],
        "next_action": FIRST_ACTION,
        "agent": {"produced": False, "files": []},
        "story": dict(story.story),
    }
    recordcheck.prepare(event)
    written = () if mine else (recordcheck.write(address, claim),)
    written += (recordcheck.write(address, event),)
    pending.unlink(missing_ok=True)
    from tugboat import agentlines

    agentlines.clear(workspace)  # the task's lines are counted from its start
    return Started(workspace, current_branch, commit, written, others, None, tuple(questionstate.summary(loaded.questions)))


def render(key: str, started: Started, repo: Path) -> list[str]:
    lines = []
    where = "this checkout" if started.workspace == repo else f"the new worktree {started.workspace}"
    branch = started.branch or "no branch (detached)"
    if started.earlier is not None:
        saved = "A resume event links this chat to the task." if started.written else "Nothing new was written."
        lines.append(f"This machine started {key} before; its last step was {started.earlier.step or 'none'}, on {brief.when(started.earlier.last_at)}. {saved} `tug status` shows where it stopped.")
    else:
        lines.append(f"Started {key} in {where}, on {branch} at {started.commit[:12]}.")
        if len(started.written) == 1:
            lines.append("Reused the existing claim and wrote the first task event. The tracker was not changed.")
        else:
            lines.append("Written on this machine: a claim and the task's first event (2 records). The tracker was not changed.")
    for claim in started.others:
        lines.append(f"Warning: {claim.author} on {claim.machine} holds this story too, since {brief.when(claim.at)}. A claim locks nothing: you can go on. Agree with them who does what.")
    return lines + list(started.questions)


# ------------------------------------------------------------------ release


class Released(NamedTuple):
    written: Stored  # the handover note
    warnings: tuple[str, ...]  # what the next holder could not get from GitHub
    questions: tuple[str, ...] = ()


def unshared_work(repo: Path) -> tuple[str, ...]:
    """What of the work in this checkout another machine cannot get from GitHub. Reads only what is on the machine."""
    warnings = []
    changed = _ask(repo, "status", "--porcelain", "--untracked-files=no")
    if changed:
        count = len(changed.splitlines())
        warnings.append(f"{count} changed file{'' if count == 1 else 's'} are not committed. They stay on this machine")
    branch = _ask(repo, "symbolic-ref", "--quiet", "--short", "HEAD")
    if branch is None:
        warnings.append("no branch is checked out, so the next holder cannot fetch where the work stands")
    elif _ask(repo, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}") is None:
        warnings.append(f"the branch {branch} is not on GitHub yet. Push it, so that the next holder can fetch it")
    else:
        ahead = _ask(repo, "rev-list", "--count", "@{upstream}..HEAD")
        if ahead and ahead != "0":
            warnings.append(f"{ahead} commit{'' if ahead == '1' else 's'} on {branch} {'is' if ahead == '1' else 'are'} not pushed")
    return tuple(warnings)


def release(
    repo: Path,
    address: TeamRepoAddress,
    key: str,
    *,
    reason: str,
    next_steps: str,
    login: str | None = None,
    session: str | None = None,
    surface: str | None = None,
) -> Released:
    """Write a handover note that releases this developer's claim on the task. Raises TugError, with nothing written, when it cannot."""
    remote = detect.remote_address(repo)
    entry = hostfiles.repo_entry(repo, address)
    contract = teamcopy.contract(repo, address)  # the version the records are written in
    if remote is None or entry is None:
        raise TugError("this repo is not in the project profile, so it has no task to release.")
    author = login or brief.signing_account(address)
    if author is None:
        raise TugError("this machine has no signing key that the team repo lists, so Tugboat cannot tell whose claim to release. Pass --login ACCOUNT.")
    key = full_key(key, address, repo)
    task = _task_of(key, address)
    recordverify.fetch(address)
    commit = _ask(repo, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
    loaded = taskstate.load(address, task, remote.slug, commit=commit, checkout=repo)
    if loaded.state is None or not any(claim.author.lower() == author.lower() for claim in loaded.state.claims):
        raise TugError(f"{author} holds no claim on {key} in {remote.slug}, so there is nothing to release.")
    if commit is None:
        raise TugError("this repo has no commit yet.")
    note = {
        **_base_record(records.HANDOVER, task, remote.slug, entry["platform"], author, brief.machine_name(), datetime.now(timezone.utc), contract=contract),
        "branch": _ask(repo, "symbolic-ref", "--quiet", "--short", "HEAD"),
        "commit": commit,
        "session": session,
        "surface": surface,
        "reason": reason,
        "next_steps": next_steps,
    }
    from tugboat import questions

    # Release the claim only after all outstanding question summaries are safe.
    if loaded.questions:
        app = teamcopy.read_state(repo)
        if not app:
            raise TugError("the app setup is unavailable. The claim was not released.")
        recordcheck.prepare(note)
        questions.remember(address, {**note, "team_repo_revision": app["revision"]}, contract, loaded.questions)
    from tugboat import configevidence, taskreport

    stored = recordcheck.write(address, note)
    configevidence.handover(address, stored.record, loaded.state.history)
    taskreport.refresh(address, stored.record, repo=repo)
    return Released(stored, unshared_work(repo), tuple(questionstate.summary(loaded.questions)))


def _tracker_kind(address: TeamRepoAddress) -> str | None:
    from tugboat import profile

    try:
        current = profile.load(address, read_only=True).profile
    except TugError:
        return None
    return current["tracker"]["kind"] if current else None


def full_key(key: str, address: TeamRepoAddress, repo: Path | None = None) -> str:
    """The full story key of what a person or an agent typed.

    `311` or `#311` is the issue of this app repo on GitHub: `owner/repo#311`.
    A repository alone, `owner/repo`, names no task, and is refused with the
    form that does.
    """
    text = key.strip()
    number = text.removeprefix("#")
    if records._ISSUE_NUMBER.fullmatch(number):
        if _tracker_kind(address) == "jira":
            raise TugError(f"{text} is only a number. A Jira story key names its project too, such as SHOP-{number}.")
        remote = detect.remote_address(repo) if repo is not None else None
        if remote is None:
            raise TugError(f"{text} is only an issue number, and this folder is no app repo on GitHub that it belongs to. Give the full key, such as 'owner/repo#{number}'.")
        return f"{remote.slug}#{number}"
    if _REPOSITORY.fullmatch(text):
        raise TugError(f"{text} names a repository, not a task. Add the issue number, such as '{text}#311'. In zsh, keep the quotes.")
    return text


def _task_of(key: str, address: TeamRepoAddress, repo: Path | None = None) -> dict[str, str]:
    """The task of a key: from the kept stories when it is there, otherwise from the key's own form."""
    key = full_key(key, address, repo)
    saved = stories.load(address)
    found = stories.find(saved, key) if saved else None
    if found is not None:
        return dict(found.task)
    tracker = "github-projects" if "#" in key else "jira"
    return records._task({"tracker": tracker, "key": key.strip()}, "the task")


# ------------------------------------------------------------------- resume


class Resumed(NamedTuple):
    workspace: Path
    branch: str | None  # what is checked out in the workspace now
    commit: str
    recorded_branch: str | None  # where the task stood in its records
    recorded_commit: str | None
    step: str | None
    written: tuple[Stored, ...]  # the claim and the "resumed" event. Empty when this machine holds the task already.
    others: tuple[taskstate.Claim, ...]  # other machines that still hold it
    handover: dict[str, Any] | None  # the note that released it, when it was released
    moved: str | None  # what was done to the workspace, in words. None when nothing was.
    questions: tuple[str, ...] = ()


def _fetch_branch(repo: Path, branch: str) -> bool:
    try:
        git("fetch", "--quiet", "--no-tags", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}", cwd=repo, timeout=60.0)
        return True
    except GitError:
        return False


def _go_to_branch(repo: Path, branch: str) -> str:
    """Check out the task's branch, only when nothing of the developer's can be touched. Returns what was done."""
    if _ask(repo, "status", "--porcelain", "--untracked-files=no"):
        raise TugError(f"this checkout has changes that are not committed, so it is not switched to {branch}. Nothing was resumed. Commit them, or use --worktree.")
    on_github = _fetch_branch(repo, branch)
    local = _ask(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")
    try:
        if local is None:
            if not on_github:
                raise TugError(f"the branch {branch} is neither on this machine nor on GitHub. Ask the previous holder to push it. Nothing was resumed.")
            git("switch", "--quiet", "-c", branch, "--track", f"origin/{branch}", cwd=repo, timeout=60.0)
            return f"switched to {branch}, as fetched from GitHub"
        git("switch", "--quiet", branch, cwd=repo, timeout=60.0)
        if on_github and _ask(repo, "merge-base", "--is-ancestor", "HEAD", f"origin/{branch}") is not None:
            git("merge", "--quiet", "--ff-only", f"origin/{branch}", cwd=repo, timeout=60.0)
            return f"switched to {branch} and moved it forward to what GitHub has"
        return f"switched to {branch}. It differs from GitHub's, and was left as it is" if on_github else f"switched to {branch}"
    except GitError as error:
        raise TugError(f"Git could not switch to {branch} without touching your files ({error.reason}). Nothing was resumed.") from error


@_serialise
def resume(
    repo: Path,
    address: TeamRepoAddress,
    key: str,
    *,
    checkout: bool = False,
    worktree: str | None = None,
    login: str | None = None,
    session: str | None = None,
    surface: str | None = None,
) -> Resumed:
    """Take a task up again on this machine, at the step its records reached. Never resets, stashes, or checks out over local changes."""
    remote = detect.remote_address(repo)
    entry = hostfiles.repo_entry(repo, address)
    contract = teamcopy.contract(repo, address)  # the version the records are written in
    if remote is None or entry is None:
        raise TugError("this repo is not in the project profile, so it has no task to resume.")
    author = login or brief.signing_account(address)
    if author is None:
        raise TugError("this machine has no signing key that the team repo lists, so Tugboat cannot tell who resumes the task. Pass --login ACCOUNT.")
    state_of_app = teamcopy.read_state(repo)
    if state_of_app is None:
        raise TugError("this folder is not set up with Tugboat. Run `tug init` first.")
    key = full_key(key, address, repo)
    task = _task_of(key, address)
    recordverify.fetch(address)
    loaded = taskstate.load(address, task, remote.slug)
    if loaded.state is None:
        raise TugError(f"no verified record of {key} in {remote.slug} is on this machine. It was never started here or elsewhere, or its records are not published yet.")
    state = loaded.state
    machine = brief.machine_name()
    holds = any(claim.machine == machine and claim.author.lower() == author.lower() for claim in state.claims)
    others = tuple(claim for claim in state.claims if not (claim.machine == machine and claim.author.lower() == author.lower()))

    moved = None
    existing = _existing_workspace(repo, state, author, machine, state.branch, worktree) if holds and worktree else None
    pending = _pending_start(repo, address, state.task, author, machine, state.branch, worktree, None, operation="resume")
    recovered = _recover_workspace(repo, state.branch, worktree, pending) if worktree and not existing else None
    workspace = existing or recovered or repo
    if worktree and not (existing or recovered):
        if not state.branch:
            raise TugError("the task's records name no branch, so no worktree can be made for it. Nothing was resumed.")
        target = Path(worktree).expanduser().resolve()
        if target.exists() and any(target.iterdir()):
            raise TugError(f"{target} exists and is not empty. Nothing was resumed.")
        if _ask(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{state.branch}") is None and not _fetch_branch(repo, state.branch):
            raise TugError(f"the branch {state.branch} is neither on this machine nor on GitHub. Ask the previous holder to push it. Nothing was resumed.")
        exists_here = _ask(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{state.branch}") is not None
        args = ["worktree", "add", "--quiet", str(target), state.branch] if exists_here else ["worktree", "add", "--quiet", "--track", "-b", state.branch, str(target), f"origin/{state.branch}"]
        from tugboat import taskreport

        ref = f"refs/heads/{state.branch}" if exists_here else f"refs/remotes/origin/{state.branch}"
        taskreport.save(pending, canonical_json(git("rev-parse", "--verify", f"{ref}^{{commit}}", cwd=repo)))
        try:
            git(*args, cwd=repo, timeout=60.0)
        except GitError as error:
            pending.unlink(missing_ok=True)
            raise TugError(f"Git could not make the worktree ({error.reason}). Nothing was resumed.") from error
        workspace, moved = target, f"made the worktree {target} on {state.branch}"
    elif not worktree and checkout and state.branch and _ask(repo, "symbolic-ref", "--quiet", "--short", "HEAD") != state.branch:
        moved = _go_to_branch(repo, state.branch)

    commit = _ask(workspace, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
    if commit is None:
        raise TugError("this repo has no commit yet.")
    if any(q.decision_lines for q in loaded.questions):
        loaded = loaded._replace(questions=taskstate.load(address, task, remote.slug, commit=commit, checkout=workspace).questions)
    branch = _ask(workspace, "symbolic-ref", "--quiet", "--short", "HEAD")
    written: tuple[Stored, ...] = ()
    new_claim = not holds or state.handover is not None
    if new_claim or recovered or (session is not None and not _linked(address, state, author, machine, branch, session, surface)):
        moment = datetime.now(timezone.utc)
        event = _resume_record(
            state, author=author, machine=machine, contract=contract, moment=moment,
            branch=branch, commit=commit, session=session, surface=surface, revision=state_of_app["revision"],
        )
        if new_claim:
            recordcheck.prepare(event)
            claim = _base_record(records.CLAIM, task, remote.slug, entry["platform"], author, machine, moment, contract=contract)
            written = (recordcheck.write(address, claim),)
        written += (recordcheck.write(address, event),)
    if new_claim:
        from tugboat import agentlines

        agentlines.clear(workspace)  # this machine's lines are counted from here
    pending.unlink(missing_ok=True)
    return Resumed(workspace, branch, commit, state.branch, state.commit, state.step, written, others, state.handover, moved, tuple(questionstate.summary(loaded.questions)))


def render_resume(key: str, done: Resumed, repo: Path) -> list[str]:
    lines = []
    if done.handover is not None:
        note = done.handover
        lines.append(f"{key} was released by {note['author']} on {brief.when(note['at'])}. Reason: {brief.one_line(note['reason'], 300)}")
        lines.append(f"Their next steps: {brief.one_line(note['next_steps'], 600)}")
    if done.written:
        saved = 'a claim and a "resumed" event' if len(done.written) == 2 else 'a "resumed" event linking this chat to the task'
        lines.append(f"Resumed {key} at the step {done.step or 'none'}. Written on this machine: {saved}. The tracker was not changed.")
    else:
        lines.append(f"This machine holds {key} already, at the step {done.step or 'none'}. Nothing new was written.")
    if done.moved:
        lines.append(f"Done in the checkout: {done.moved}.")
    if done.recorded_branch and done.branch != done.recorded_branch and done.workspace == repo:
        lines.append(f"The task's work is on {done.recorded_branch}, and {done.branch or 'no branch'} is checked out here. Nothing was switched. `--checkout` switches when no change would be touched; `--worktree FOLDER` works beside it.")
    elif done.recorded_commit and done.commit != done.recorded_commit:
        lines.append(f"The records were made for commit {done.recorded_commit[:12]}, and {done.commit[:12]} is checked out. Results made for another commit show as stale in `tug status`, unless the files are the same.")
    for claim in done.others:
        lines.append(f"Warning: {claim.author} on {claim.machine} still holds this story, since {brief.when(claim.at)}. A claim locks nothing.")
    return lines + list(done.questions)
