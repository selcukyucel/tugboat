"""`tug task remove KEY`: take one task out of every Tugboat record, after a person reviews it.

A task lives in four places, and removal reaches each of them:

- Published records: the story's files on the tip of the team repo's
  `records` branch. They leave in one commit, signed with this machine's
  key, that only deletes files, as `tug expire` does. They stay in the
  branch's Git history.
- Unpublished records: the story's files in this machine's records folder
  that Git has not committed. They are deleted.
- Local task files in the app repos on this machine that use the same team
  repo: the analysis and acceptance work in progress, the acceptance
  observation, the report pages of the story's own reports, the inversion
  report, and the visual record.
- The active lists: the brief, `tug status`, `tug stories progress` and
  `tug task overlap` are worked out from the records, so the task leaves
  them with its records. The story also leaves this machine's saved list
  of assigned stories, until the tracker list is read again.

Four rules:

- Never without a person. `tug task remove KEY --check` shows what would
  go and changes nothing; an agent may run that. The removal itself asks
  in a terminal, with no option that skips the question, and the check
  before each action refuses it for an agent.
- Only what the person reviewed. A record that another machine published
  after the review is left, and named, so that a second run can take it.
  A file that cannot be read, or that a newer tool wrote, is left for a
  tool that can read it.
- All or nothing for the team. When the published records cannot be
  removed, nothing on the machine is removed either.
- Nothing in the tracker, in GitHub pull requests, or in the app repo's
  own tracked files changes.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import random
import time
from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from typing import Any, NamedTuple

from tugboat import apprepo, detect, expire, paths, publish, records, recordstore, repolist, stories, sync, teamcopy
from tugboat.address import TeamRepoAddress, parse_team_repo_address
from tugboat.errors import DataError, TugError
from tugboat.gitrun import GitError, git
from tugboat.recordstore import Stored, Unreadable
from tugboat.strict_json import canonical_json, read_json_file
from tugboat.version import installed_version

MAX_TRIES = publish.MAX_TRIES
LOCK_WAIT = publish.LOCK_WAIT
RECORDS_SHOWN = 20
FILES_SHOWN = 12
NOTHING = "Nothing was removed."

# Pages a report writes under `.tugboat/reports/`, by the report's kind and its commit.
_PAGES = {records.ACCEPTANCE: "acceptance", records.QA_PACK: "qa-pack"}


class LocalFile(NamedTuple):
    repo: Path  # the app repo's top folder
    path: str  # relative to the repo, under `.tugboat/`
    what: str  # in words, for the review


class Plan(NamedTuple):
    """What removing the task would do now. Worked out from the machine alone, with no network."""

    task: dict[str, str]
    published: tuple[Stored, ...]  # the story's records on this machine's copy of the branch tip
    unpublished: tuple[Stored, ...]  # the story's records that Git has not committed
    left: tuple[Unreadable, ...]  # files of the story that cannot be read, which stay
    local: tuple[LocalFile, ...]  # task files in the app repos on this machine
    listed: bool  # the story is in this machine's saved list of assigned stories
    login: str | None  # the account this machine's key signs for, when published records must go
    stop: str | None  # why nothing can be removed now
    cut_short: bool = False

    @property
    def anything(self) -> bool:
        return bool(self.published or self.unpublished or self.local or self.listed)


class Removed(NamedTuple):
    commit: str | None  # the signed commit that took the published records off the branch. None when none went.
    published: tuple[str, ...]  # record files this run removed from the branch
    arrived: tuple[str, ...]  # the story's records another machine published after the review. They stay.
    unpublished: tuple[str, ...]
    local: tuple[LocalFile, ...]
    unlisted: bool
    tries: int
    problems: tuple[str, ...] = ()  # local files that could not be deleted


# ------------------------------------------------------------------ reading


def task_of(address: TeamRepoAddress, key: str, repo: Path | None = None) -> dict[str, str]:
    """The task of a key, as its records hold it: from the saved stories, or from the key's own form.

    In an app repo on GitHub, `311` and `#311` are that repo's issue 311.
    """
    from tugboat import taskstart

    key = taskstart.full_key(key, address, repo)
    try:
        if "/" in key and "#" not in key:  # work with no story: `owner/name/<minted ID>`
            return records._task({"tracker": "none", "key": key}, "the task", contract=2)
        return taskstart._task_of(key, address)
    except DataError as error:
        raise TugError(f"{key} is not a story key Tugboat knows: {error}") from error


def _same(record: Mapping[str, Any], task: Mapping[str, Any]) -> bool:
    return recordstore.task_path(record["task"]).casefold() == recordstore.task_path(task).casefold()


def _story_records(address: TeamRepoAddress, task: Mapping[str, Any]) -> recordstore.Listing:
    listing = recordstore.read_all(address, task)
    kept = tuple(item for item in listing.records if _same(item.record, task))
    return recordstore.Listing(kept, listing.unreadable, listing.cut_short)


def _app_repos(address: TeamRepoAddress, here: Path | None) -> list[Path]:
    """The app repos on this machine set up for this team repo: this one first, then those the machine's list names."""
    found: list[Path] = []
    candidates = [here] if here is not None else []
    for entry in repolist.read():
        with contextlib.suppress(DataError):
            if parse_team_repo_address(entry.team_repo) == address:
                candidates.append(Path(entry.path))
    for repo in candidates:
        with contextlib.suppress(OSError):
            repo = repo.resolve()
        state = teamcopy.read_state(repo) if repo.is_dir() else None
        if state is None or repo in found:
            continue
        with contextlib.suppress(DataError):
            if parse_team_repo_address(state["team_repo"]) == address:
                found.append(repo)
    return found


def _pending_task(file: Path) -> object:
    try:
        data = read_json_file(file)
    except DataError:
        return None
    return data.get("task") if isinstance(data, dict) else None


def _files_under(repo: Path, folder: Path) -> list[str]:
    if not folder.is_dir() or folder.is_symlink():
        return []
    return [item.relative_to(repo).as_posix() for item in sorted(folder.rglob("*")) if item.is_file() and not item.is_symlink()]


def _inside(repo: Path, path: Path) -> bool:
    """True for a file that really lies inside the repo's local folder, with no link on the way."""
    top = os.path.realpath(apprepo.local_folder(repo))
    return not path.is_symlink() and os.path.realpath(path).startswith(top.rstrip("/") + "/")


def _local_files(repo: Path, task: dict[str, str], story: tuple[Stored, ...], others: tuple[Stored, ...]) -> list[LocalFile]:
    """The files of this task in one app repo's local folder. Every one of them is something Tugboat wrote."""
    from tugboat import acceptance, analysis

    local = apprepo.local_folder(repo)
    found: list[tuple[str, str]] = []

    def add(file: Path, what: str) -> None:
        if (file.is_file() or file.is_symlink()) and _inside(repo, file):
            found.append((file.relative_to(repo).as_posix(), what))

    for module, name in ((analysis, "code analysis"), (acceptance, "acceptance report")):
        folder = module._folder(repo)
        if _pending_task(folder / module.PENDING) == task:
            add(folder / module.PENDING, f"{name} in progress")
            add(folder / module.REVIEW, f"{name} in progress")
            if module is acceptance:
                add(folder / acceptance.STORY, f"{name} in progress")
            else:
                for diff in sorted(folder.glob("*.diff")):
                    add(diff, f"{name} in progress")
    add(acceptance._folder(repo) / "observations" / f"{hashlib.sha256(canonical_json(task).encode()).hexdigest()}.json", "acceptance criteria last read")

    # A page is named by its report's kind and commit. It goes only when no other task has a report of that kind there.
    def pages(items: tuple[Stored, ...]) -> set[str]:
        return {f"{_PAGES[item.record['report']]}-{item.record['commit'][:12]}" for item in items
                if item.record["schema"].startswith("tug.report/") and item.record.get("report") in _PAGES}

    for stem in sorted(pages(story) - pages(others)):
        for suffix in (".html", ".md"):
            add(local / "reports" / f"{stem}{suffix}", "report page")

    for path in _files_under(repo, local / "reports" / "inversion" / recordstore.task_path(task)):
        add(repo / path, "inversion report")

    slugs = {item.record["repo"] for item in story}
    remote = detect.remote_address(repo)
    if remote is not None:
        slugs.add(remote.slug)
    for slug in sorted(slugs):
        identity = json.dumps([slug, task], sort_keys=True)
        for path in _files_under(repo, local / "visual" / hashlib.sha256(identity.encode()).hexdigest()):
            add(repo / path, "visual record")
    seen: set[str] = set()
    return [LocalFile(repo, path, what) for path, what in found if not (path in seen or seen.add(path))]


def _listed(address: TeamRepoAddress, task: Mapping[str, Any]) -> bool:
    saved = stories.load(address)
    return saved is not None and any(_same(story.record, task) for story in saved.stories)


def plan(address: TeamRepoAddress, key: str, *, repo: Path | None = None) -> Plan:
    """Find everything of one task, and say whether it can be removed now. Reads only, and needs no network."""
    task = task_of(address, key, repo)
    listing = _story_records(address, task)
    store = recordstore.folder(address)
    on_branch = expire._published(store) if recordstore.is_worktree(store) else set()
    new = set(recordstore.changes(address).new)
    published = tuple(item for item in listing.records if item.path in on_branch)
    unpublished = tuple(item for item in listing.records if item.path in new)
    whole = recordstore.read_all(address).records
    others = tuple(item for item in whole if not _same(item.record, task))
    local: list[LocalFile] = []
    for app in _app_repos(address, repo):
        local += _local_files(app, task, listing.records, others)
    stop = login = None
    if published:
        checked = publish.plan(address)  # the signing key, the minimum version, and published records edited here
        stop, login = checked.stop, checked.login
        if stop is None and checked.pending:
            stop = "this machine has published records that GitHub has not taken yet. `tug records publish` pushes them first"
    return Plan(task, published, unpublished, listing.unreadable, tuple(local), _listed(address, task), login, stop, listing.cut_short)


# ------------------------------------------------------------------ the review


def _record_line(item: Stored) -> str:
    record = item.record
    kind = record["schema"].split("/")[0].removeprefix("tug.")
    if kind == "report":
        kind = f"{record['report']} report"
    elif kind == "task-event":
        kind = f"event ({record['step']})"
    return f"    {record['at'][:16].replace('T', ' ')}  {kind}, {record['repo']}, by {record['author']} on {record['machine']}"


def _records_block(title: str, items: tuple[Stored, ...]) -> list[str]:
    lines = [title]
    lines += [_record_line(item) for item in items[:RECORDS_SHOWN]]
    if len(items) > RECORDS_SHOWN:
        lines.append(f"    and {len(items) - RECORDS_SHOWN} more")
    return lines


def _count(number: int, word: str) -> str:
    return f"{number} {word}{'' if number == 1 else 's'}"


def render_plan(address: TeamRepoAddress, found: Plan) -> str:
    """Every item that removal would take away, for a person to review."""
    key = found.task["key"]
    if not found.anything:
        lines = [f"Tugboat has nothing of {key} on this machine or on the `records` branch of {address.slug}, as last fetched."]
        lines += [f"  Left: {item.path} ({item.reason})." for item in found.left]
        return "\n".join(lines)
    lines = [f"Removing {key} takes it out of every Tugboat record. This is what goes:"]
    if found.published:
        lines += _records_block(f"  {_count(len(found.published), 'published record')} on the `records` branch of {address.slug}, for the whole team:", found.published)
        authors = Counter(item.record["author"] for item in found.published)
        if found.login is not None and set(authors) - {found.login}:
            others = ", ".join(sorted(set(authors) - {found.login}))
            lines.append(f"    Some are by other people ({others}). Removing them takes them away for everyone.")
        lines.append("    They stay in the branch's Git history. `tug records history` still shows them, marked as removed.")
    if found.unpublished:
        lines += _records_block(f"  {_count(len(found.unpublished), 'unpublished record')} on this machine:", found.unpublished)
    if found.local:
        lines.append(f"  {_count(len(found.local), 'local task file')} in app repos on this machine:")
        for item in found.local[:FILES_SHOWN]:
            lines.append(f"    {item.repo / item.path} ({item.what})")
        if len(found.local) > FILES_SHOWN:
            lines.append(f"    and {len(found.local) - FILES_SHOWN} more")
    if found.published or found.unpublished:
        lines.append("  Local offline pages and usage details for the selected records will be removed.")
        lines.append("  The task brief, `tug status`, `tug stories progress` and `tug task overlap` no longer show it, with its records gone.")
    if found.listed:
        lines.append("  The story leaves this machine's saved list of assigned stories. It is back when the tracker still assigns it and the list is read again.")
    for item in found.left:
        lines.append(f"  Left: {item.path}, because {item.reason}.")
    if found.cut_short:
        lines.append("  The store holds more files than one read looks at, so more may follow. Run this again afterwards.")
    lines.append("Nothing changes in the tracker, in pull requests, or in files that Git tracks in an app repo.")
    if found.stop:
        lines.append(f"It cannot be removed now: {found.stop}.")
    elif found.published and found.login:
        lines.append(f"The published records go in one commit signed with this machine's key, for the GitHub account {found.login}.")
    return "\n".join(lines)


def question(found: Plan) -> str:
    parts = []
    if found.published:
        parts.append(f"{_count(len(found.published), 'published record')} for the whole team")
    if found.unpublished:
        parts.append(_count(len(found.unpublished), "unpublished record"))
    if found.local:
        parts.append(_count(len(found.local), "local file"))
    if found.listed:
        parts.append("the saved story")
    return f"Remove {found.task['key']} everywhere: {', '.join(parts)}? [y/N] "


# ------------------------------------------------------------------ removing


def _message(key: str, files: list[str]) -> str:
    lines = [f"Remove the task {key}: {_count(len(files), 'task record')}", ""]
    lines.append("A teammate reviewed and confirmed the removal in a terminal. The records stay in this branch's history.")
    lines += ["", f"Removed with Tugboat {installed_version()}."]
    return "\n".join(lines) + "\n"


def _remove_published(address: TeamRepoAddress, found: Plan, sleep) -> tuple[str | None, tuple[str, ...], tuple[str, ...], int]:  # noqa: ANN001
    """Take the reviewed records off the branch in one signed commit, and push it. The lock is held by the caller."""
    confirmed = {item.path: item.record for item in found.published}
    store = recordstore.ensure(address)
    clone = paths.team_repo_clone(address)
    files: list[str] = []
    arrived: tuple[str, ...] = ()
    committed = False
    try:
        for attempt in range(1, MAX_TRIES + 1):
            if not publish._fetch(clone):
                raise TugError(f"the published records branch is unavailable. {NOTHING}")
            publish._catch_up(store)
            if not committed:
                on_branch = expire._published(store)
                now = _story_records(address, found.task).records
                # Another teammate may have removed some since the review, or published new ones. Only what was reviewed goes.
                files = sorted(item.path for item in now if item.path in on_branch and confirmed.get(item.path) == item.record)
                arrived = tuple(sorted(item.path for item in now if item.path in on_branch and item.path not in confirmed))
                if not files:
                    return None, (), arrived, attempt
                expire._remove(store, files, _message(found.task["key"], files))
                committed = True
            ok, output = publish._push(store)
            if ok:
                head = git("rev-parse", "HEAD", cwd=store)
                git("update-ref", publish.REMOTE_REF, head, cwd=store)
                return head, tuple(files), arrived, attempt
            if not any(sign in output for sign in publish._REJECTED) or "GH0" in output or "protected branch" in output.lower():
                raise TugError(
                    f"GitHub refused the push: {publish._remote_reason(output)}. {NOTHING} "
                    "`tug signing check` shows whether the key and the team repo's settings are in place"
                )
            sleep(random.uniform(0.2, 0.8) * attempt)
        raise TugError(f"other machines kept publishing at the same moment, {MAX_TRIES} times. {NOTHING} Run `tug task remove {found.task['key']}` again")
    except (TugError, GitError):
        if committed:
            expire._undo(store)
        raise


def _remove_unpublished(address: TeamRepoAddress, found: Plan) -> tuple[str, ...]:
    store = recordstore.folder(address)
    new = set(recordstore.changes(address).new)
    gone = []
    for item in found.unpublished:
        if item.path not in new:
            continue  # published in the meantime: it is no longer this machine's alone
        try:
            if recordstore.read_file(address, item.path) != item.record:
                continue
        except DataError:
            continue
        (store / item.path).unlink(missing_ok=True)
        expire._drop_empty_folders(store, (store / item.path).parent)
        gone.append(item.path)
    return tuple(gone)


def _remove_local(found: Plan) -> tuple[tuple[LocalFile, ...], tuple[str, ...]]:
    gone: list[LocalFile] = []
    problems: list[str] = []
    for item in found.local:
        file = item.repo / item.path
        if not _inside(item.repo, file):
            problems.append(f"{file} is no longer a plain file inside Tugboat's local folder. It was left")
            continue
        try:
            file.unlink(missing_ok=True)
        except OSError as error:
            problems.append(f"{file} could not be deleted ({error.strerror or error})")
            continue
        gone.append(item)
        expire._drop_empty_folders(apprepo.local_folder(item.repo), file.parent)
    return tuple(gone), tuple(problems)


def _unlist(address: TeamRepoAddress, task: Mapping[str, Any]) -> bool:
    saved = stories.load(address)
    if saved is None:
        return False
    kept = tuple(story for story in saved.stories if not _same(story.record, task))
    if len(kept) == len(saved.stories):
        return False
    stories.save(address, saved._replace(stories=kept))
    return True


def remove(address: TeamRepoAddress, found: Plan, *, sleep=time.sleep) -> Removed:  # noqa: ANN001 - a seam for tests
    """Remove what the person reviewed: the published records first, then what is on this machine.

    `found` is the plan that was confirmed: nothing outside it is removed.
    When the published records cannot be removed, TugError is raised and
    nothing on the machine is touched either.
    """
    if found.stop:
        raise TugError(f"nothing was removed, because {found.stop}.")
    if not found.anything:
        raise TugError(f"Tugboat has nothing of {found.task['key']} to remove. {NOTHING}")
    with sync.hold_lock(paths.records_lock_file(address), LOCK_WAIT) as held:
        if not held:
            raise TugError(f"another `tug` is publishing or setting up the task records of this team repo. Try again in a moment. {NOTHING}")
        commit, published, arrived, tries = (None, (), (), 0)
        if found.published:
            commit, published, arrived, tries = _remove_published(address, found, sleep)
        unpublished = _remove_unpublished(address, found) if found.unpublished else ()
    local, problems = _remove_local(found)
    from tugboat import taskreport

    try:
        ids = {item.record["id"] for item in (*found.published, *found.unpublished)}
        if ids:
            taskreport.forget(address, found.task, ids)
    except (OSError, TugError):
        problems += ("Local task report cleanup failed.",)
    unlisted = _unlist(address, found.task) if found.listed else False
    return Removed(commit, published, arrived, unpublished, local, unlisted, tries, problems)


def render_removed(address: TeamRepoAddress, key: str, done: Removed, found: Plan) -> list[str]:
    lines = []
    if done.commit is not None:
        again = "" if done.tries <= 1 else f" Other machines published at the same moment, so it took {done.tries} tries."
        lines.append(f"Removed {_count(len(done.published), 'published record')} of {key} from the `records` branch of {address.slug}, in the signed commit {done.commit[:12]}.{again}")
    if len(done.published) < len(found.published):
        lines.append(f"Other machines had removed {len(found.published) - len(done.published)} of the published records already.")
    if done.arrived:
        lines.append(f"{_count(len(done.arrived), 'record')} of {key} reached the branch after the review and stayed. Run `tug task remove {key}` again to review them.")
    if done.unpublished:
        lines.append(f"Deleted {_count(len(done.unpublished), 'unpublished record')} on this machine.")
    if len(done.unpublished) < len(found.unpublished):
        lines.append(f"{len(found.unpublished) - len(done.unpublished)} unpublished records changed since the review and were left.")
    if done.local:
        lines.append(f"Deleted {_count(len(done.local), 'local task file')}.")
    lines += [f"Not deleted: {problem}." for problem in done.problems]
    if done.unlisted:
        lines.append(f"{key} left this machine's saved list of assigned stories.")
    lines.append(f"{key} no longer shows in the task brief. The tracker was not changed.")
    return lines
