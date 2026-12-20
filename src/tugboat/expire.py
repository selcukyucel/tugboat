"""Expiring task records: removing old files from the tip of the `records` branch.

The approved retention policy controls which published files can leave the
branch tip. It never removes a record inside the active six-month window.
Git history still contains removed files for explicit historical review.

Four rules:

- Never without a person. Sync says when expired records are on the
  branch. `tug expire` lists them, and a teammate confirms in a terminal.
  No option skips the question, and the check before each action refuses
  it for an agent.
- Only what active readers already leave out: a published record whose own
  timestamp is before the approved retention cutoff. A file that
  cannot be read, or that a newer tool wrote, is left for a tool that can
  read it.
- One commit, signed with the teammate's key, that only deletes files.
  When another machine pushes first, this machine goes again on top of
  what it pushed, as a publish does. Two teammates who expire at once both
  succeed: a file the other one removed is simply no longer removed here.
- When the removal does not reach GitHub, it is undone on this machine.
  Nothing is left half done: the records are back, and `tug expire` can
  run again.
"""

from __future__ import annotations

import os
import random
import tempfile
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

from tugboat import paths, publish, recordstore, retention, sync
from tugboat.address import TeamRepoAddress
from tugboat.errors import TugError
from tugboat.gitrun import GitError, git
from tugboat.recordstore import Listing, Stored
from tugboat.version import installed_version

MAX_TRIES = publish.MAX_TRIES
LOCK_WAIT = publish.LOCK_WAIT
STORIES_SHOWN = 30
STORIES_IN_MESSAGE = 50


class Plan(NamedTuple):
    """What expiring would do now. Worked out from the machine alone, with no network."""

    expired: tuple[Stored, ...]  # records past the retention cutoff, oldest first
    cutoff: datetime | None  # None when cleanup is disabled or the policy is unreadable
    login: str | None  # the account this machine's key signs for
    stop: str | None  # why nothing can be removed now
    cut_short: bool  # the store held more files than one read looks at, so more may follow
    months: int | None = retention.DEFAULT_MONTHS


class Expired(NamedTuple):
    commit: str | None  # None when other machines had removed every one of them already
    files: tuple[str, ...]  # the record files this run removed from the branch
    tries: int


def _published(store: Path) -> set[str]:
    """The record files on this machine's copy of the branch, as committed. Empty when nothing was ever committed."""
    try:
        listed = git("ls-tree", "-r", "--name-only", "-z", "HEAD", cwd=store)
    except GitError:
        return set()
    return {path for path in listed.split("\0") if path.endswith(recordstore.SUFFIX)}


def find(address: TeamRepoAddress, *, now: datetime | None = None, listing: Listing | None = None) -> tuple[Stored, ...]:
    """The published records past retention, oldest first. Reads only, and needs no network.

    `listing` is a read of the whole store that the caller already made, so
    that a session start reads the records once.
    """
    return _find(address, retention.cutoff(retention.months_for(address), now), listing)


def _find(address: TeamRepoAddress, limit: datetime | None, listing: Listing | None) -> tuple[Stored, ...]:
    store = recordstore.folder(address)
    if limit is None or not recordstore.is_worktree(store):
        return ()
    on_branch = _published(store)
    if not on_branch:
        return ()
    found = recordstore.read_all(address) if listing is None else listing
    return tuple(item for item in found.records if item.path in on_branch and _moment(item) < limit)


def _moment(item: Stored) -> datetime:
    return datetime.fromisoformat(item.record["at"].replace("Z", "+00:00"))


def plan(address: TeamRepoAddress, *, now: datetime | None = None) -> Plan:
    """Find the expired records, and say whether they can be removed now. Reads only."""
    try:
        months = retention.months_for(address)
    except TugError as error:
        return Plan((), None, None, str(error), False, None)
    if months is None:
        return Plan((), None, None, None, False, None)
    checked = publish.plan(address)  # the signing key, the minimum version, and published records edited here
    stop = checked.stop
    if stop is None and checked.pending:
        stop = "this machine has published records that GitHub has not taken yet. `tug records publish` pushes them first"
    listing = recordstore.read_all(address)
    cutoff = retention.cutoff(months, now)
    return Plan(_find(address, cutoff, listing), cutoff, checked.login, stop, listing.cut_short, months)


def _by_story(found: tuple[Stored, ...]) -> dict[str, list[Stored]]:
    stories: dict[str, list[Stored]] = defaultdict(list)
    for item in found:
        stories[item.record["task"]["key"]].append(item)
    return stories


def render_plan(address: TeamRepoAddress, found: Plan) -> str:
    """The expired records on the branch, by story, for a person to confirm."""
    if found.cutoff is None or found.months is None:
        return f"Cleanup is unavailable: {found.stop}." if found.stop else "The team retention policy keeps published records on the branch."
    day = found.cutoff.date().isoformat()
    duration = retention.duration(found.months)
    if not found.expired:
        return f"No task record on the `records` branch of {address.slug} is older than {duration} (dated before {day})."
    count = len(found.expired)
    lines = [f"Task records on the `records` branch of {address.slug} that are older than {duration} (dated before {day}): {count}."]
    stories = _by_story(found.expired)
    for key, items in list(stories.items())[:STORIES_SHOWN]:
        first, last = items[0].record["at"][:10], items[-1].record["at"][:10]
        when = first if first == last else f"{first} to {last}"
        lines.append(f"  {key}: {len(items)} record{'' if len(items) == 1 else 's'}, {when}")
    if len(stories) > STORIES_SHOWN:
        lines.append(f"  and {len(stories) - STORIES_SHOWN} more stories")
    lines.append("Active briefs already exclude these records. They stay in the branch's Git history.")
    if found.cut_short:
        lines.append("The store holds more files than one run looks at, so more may follow. Run `tug expire` again afterwards.")
    if found.stop:
        lines.append(f"They cannot be removed now: {found.stop}.")
    elif found.login:
        lines.append(f"`tug expire` removes them in one commit signed with this machine's key, for the GitHub account {found.login}, after you confirm.")
    return "\n".join(lines)


def _message(files: list[str], expired: tuple[Stored, ...], cutoff: datetime, months: int) -> str:
    chosen = set(files)
    stories = {key: sum(1 for item in items if item.path in chosen) for key, items in _by_story(expired).items()}
    stories = {key: number for key, number in stories.items() if number}
    count = len(files)
    lines = [f"Remove {count} task record{'' if count == 1 else 's'} older than {retention.duration(months)}", ""]
    lines.append(f"Records dated before {cutoff.date().isoformat()}. They stay in this branch's history.")
    lines.append("")
    lines += [f"- {key}: {number}" for key, number in sorted(stories.items())[:STORIES_IN_MESSAGE]]
    if len(stories) > STORIES_IN_MESSAGE:
        lines.append(f"- and {len(stories) - STORIES_IN_MESSAGE} more stories")
    lines += ["", f"Removed with Tugboat {installed_version()}."]
    return "\n".join(lines) + "\n"


def _remove(store: Path, files: list[str], message: str) -> None:
    """Delete the files and commit their removal, signed. On a failure the files are back as they were."""
    for path in files:
        (store / path).unlink(missing_ok=True)
    try:
        publish._commit(store, tuple(files), message)  # stages each named path as it is now: deleted
    except TugError as error:
        _restore(store, files)
        raise TugError(str(error).replace("Nothing was published", "Nothing was removed")) from error
    for path in files:
        _drop_empty_folders(store, (store / path).parent)


def _restore(store: Path, files: list[str]) -> None:
    handle, name = tempfile.mkstemp(prefix="expire-", dir=paths.tug_home())
    listing = Path(name)
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(b"\0".join(path.encode("utf-8") for path in files) + b"\0")
        git("checkout", "HEAD", f"--pathspec-from-file={listing}", "--pathspec-file-nul", cwd=store)
    except (GitError, OSError):
        pass  # the next publish names them as deleted, with the command that puts them back
    finally:
        listing.unlink(missing_ok=True)


def _drop_empty_folders(store: Path, folder: Path) -> None:
    while folder != store and store in folder.parents:
        try:
            folder.rmdir()  # only an empty folder
        except OSError:
            return
        folder = folder.parent


def _undo(store: Path) -> None:
    """Take this run's commit off this machine's branch, and put the files back. What GitHub has is left as it is."""
    try:
        git("reset", "--quiet", "--keep", publish.REMOTE_REF, cwd=store)
    except GitError:
        pass


def expire(address: TeamRepoAddress, found: Plan, *, now: datetime | None = None, sleep=time.sleep) -> Expired:  # noqa: ANN001 - a seam for tests
    """Remove the confirmed records from the `records` branch in one signed commit, and push it, retrying on top of other machines' pushes.

    `found` is the plan the teammate confirmed: nothing outside it is
    removed. Raises TugError, and leaves the branch as GitHub has it, when
    the removal cannot be pushed.
    """
    if found.stop:
        raise TugError(f"nothing was removed, because {found.stop}.")
    if not found.expired or found.cutoff is None or found.months is None:
        raise TugError("no record is eligible for cleanup. Nothing was removed.")
    limit = min(found.cutoff, retention.cutoff(found.months, now) or found.cutoff)
    confirmed = {item.path: item.record for item in found.expired if _moment(item) < limit}
    store = recordstore.ensure(address)
    clone = paths.team_repo_clone(address)
    with sync.hold_lock(paths.records_lock_file(address), LOCK_WAIT) as held:
        if not held:
            raise TugError("another `tug` is publishing or setting up the task records of this team repo. Try again in a moment.")
        files: list[str] = []
        committed = False
        try:
            for attempt in range(1, MAX_TRIES + 1):
                synced = sync.sync_team_repo(address)
                if not synced.ok or retention.months_for(address) != found.months:
                    raise TugError("the reviewed retention policy could not be confirmed. Run tug expire again. Nothing was removed.")
                if not publish._fetch(clone):
                    raise TugError("the published records branch is unavailable. Nothing was removed.")
                publish._catch_up(store)
                if not committed:
                    # Another teammate may have removed some of them since the list was made.
                    files = sorted(item.path for item in _find(address, limit, None)
                                   if confirmed.get(item.path) == item.record)
                    if not files:
                        return Expired(None, (), attempt)
                    _remove(store, files, _message(files, found.expired, found.cutoff, found.months))
                    committed = True
                ok, output = publish._push(store)
                if ok:
                    head = git("rev-parse", "HEAD", cwd=store)
                    git("update-ref", publish.REMOTE_REF, head, cwd=store)
                    from tugboat import taskreport

                    # The push succeeded. A local cache failure cannot undo a published cleanup.
                    tasks = {}
                    for path in files:
                        item = confirmed[path]
                        tasks.setdefault(recordstore.task_path(item["task"]), (item["task"], set()))[1].add(item["id"])
                    for task, ids in tasks.values():
                        try:
                            taskreport.forget(address, task, ids)
                        except (OSError, TugError):
                            import sys
                            print("Published cleanup finished. Local task report cleanup failed.", file=sys.stderr)
                    return Expired(head, tuple(files), attempt)
                if not any(sign in output for sign in publish._REJECTED) or "GH0" in output or "protected branch" in output.lower():
                    raise TugError(
                        f"GitHub refused the push: {publish._remote_reason(output)}. Nothing was removed. "
                        "`tug signing check` shows whether the key and the team repo's settings are in place"
                    )
                sleep(random.uniform(0.2, 0.8) * attempt)
            raise TugError(f"other machines kept publishing at the same moment, {MAX_TRIES} times. Nothing was removed. Run `tug expire` again")
        except (TugError, GitError):
            if committed:
                _undo(store)
            raise


def note(found: tuple[Stored, ...], months: int = retention.DEFAULT_MONTHS) -> str | None:
    """The line a sync gives when expired records are on the branch."""
    if not found:
        return None
    count = len(found)
    are = "is" if count == 1 else "are"
    return (
        f"Task records: {count} on the `records` branch {are} older than {retention.duration(months)}. "
        f"Active briefs exclude {'it' if count == 1 else 'them'}. "
        "`tug expire` removes them from the branch after a teammate confirms, in a terminal."
    )


def notice(address: TeamRepoAddress, listing: Listing) -> str | None:
    try:
        months = retention.months_for(address)
        return None if months is None else note(_find(address, retention.cutoff(months), listing), months)
    except TugError as error:
        return f"Task record cleanup is unavailable: {error}."
