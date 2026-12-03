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

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NamedTuple

from tugboat import brief, detect, hostfiles, recordcheck, recordstore, recordverify, records, stories, taskstate, teamcopy
from tugboat.address import TeamRepoAddress
from tugboat.errors import TugError
from tugboat.gitrun import GitError, git
from tugboat.recordstore import Stored
from tugboat.version import installed_version

FIRST_ACTION = "Plan the work with the developer."


class TaskStateSummary(NamedTuple):
    step: str | None
    last_at: str


class Started(NamedTuple):
    workspace: Path  # where the work happens: the repo, or the new worktree
    branch: str | None
    commit: str
    written: tuple[Stored, ...]  # the claim and the first event. Empty when this machine had started the task already.
    others: tuple[taskstate.Claim, ...]  # claims of other machines on the same story and repo
    earlier: TaskStateSummary | None  # set when the task was started before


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


def prepare_workspace(repo: Path, *, branch: str | None, worktree: str | None, base: str | None, default_branch: str | None) -> Path:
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
        try:
            git("worktree", "add", "--quiet", "-b", branch, str(target), start, cwd=repo, timeout=60.0)
        except GitError as error:
            raise TugError(f"Git could not make the worktree ({error.reason}). Nothing was started.") from error
        return target
    try:
        # Uncommitted changes come along. When they cannot, Git refuses and changes nothing.
        git("switch", "--quiet", "-c", branch, start, cwd=repo, timeout=60.0)
    except GitError as error:
        raise TugError(f"Git could not switch to a new branch from {start} without touching your changes ({error.reason}). Nothing was started.") from error
    return repo


def set_up_worktree(worktree: Path, address: TeamRepoAddress) -> str:
    """Give a new worktree Tugboat's files, so that its sessions get the rules and the checks. Returns the sync report."""
    from tugboat import appsync

    return appsync.render(appsync.run(worktree, address))


def _base_record(kind: str, task: dict[str, Any], repo: str, platform: str, author: str, machine: str, moment: datetime) -> dict[str, Any]:
    return {
        "schema": records.schema_name(kind),
        "id": records.new_id(moment),
        "at": moment.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tool_version": str(installed_version()),
        "task": dict(task),
        "repo": repo,
        "platform": platform,
        "author": author,
        "machine": machine,
    }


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
    if loaded.state is not None:
        others = tuple(claim for claim in loaded.state.claims if not (claim.machine == machine and claim.author.lower() == author.lower()))
        mine = len(others) != len(loaded.state.claims)
        if mine and loaded.state.step is not None:
            earlier = TaskStateSummary(loaded.state.step, loaded.state.last_at)

    workspace = prepare_workspace(repo, branch=branch, worktree=worktree, base=base, default_branch=entry.get("default_branch"))
    commit = _ask(workspace, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
    if commit is None:
        raise TugError("this repo has no commit yet, so a task cannot say where it starts.")
    current_branch = _ask(workspace, "symbolic-ref", "--quiet", "--short", "HEAD")
    if earlier is not None:
        return Started(workspace, current_branch, commit, (), others, earlier)

    moment = datetime.now(timezone.utc)
    claim = _base_record(records.CLAIM, story.task, remote.slug, entry["platform"], author, machine, moment)
    event = {
        **_base_record(records.EVENT, story.task, remote.slug, entry["platform"], author, machine, moment),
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
    written = (recordcheck.write(address, claim), recordcheck.write(address, event))
    return Started(workspace, current_branch, commit, written, others, None)


def render(key: str, started: Started, repo: Path) -> list[str]:
    lines = []
    where = "this checkout" if started.workspace == repo else f"the new worktree {started.workspace}"
    branch = started.branch or "no branch (detached)"
    if started.earlier is not None:
        lines.append(f"This machine started {key} before; its last step was {started.earlier.step or 'none'}, on {brief.when(started.earlier.last_at)}. Nothing new was written. `tug status` shows where it stopped.")
    else:
        lines.append(f"Started {key} in {where}, on {branch} at {started.commit[:12]}.")
        lines.append(f"Written on this machine: a claim and the task's first event ({len(started.written)} records). The tracker was not changed.")
    for claim in started.others:
        lines.append(f"Warning: {claim.author} on {claim.machine} holds this story too, since {brief.when(claim.at)}. A claim locks nothing: you can go on. Agree with them who does what.")
    return lines
