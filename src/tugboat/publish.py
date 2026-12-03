"""Publishing task records: from this machine to the team repo's `records` branch.

A record is written on the machine first, into the checkout of the
`records` branch, as a file Git has not committed. Publishing commits those
files in one commit, signed with the developer's own key, and pushes it.
Every teammate's machine then reads them.

Five rules:

- Only after the developer confirms. The command asks in a terminal. An
  agent's shell is no terminal, so an agent needs `--yes`, and the check
  before each action asks the developer on Claude Code and refuses on
  Copilot.
- Only what passed the checks before publishing: the schema and the
  secret patterns. A record that fails stays on the machine with the
  reason, and holds no other record up.
- Only records this machine may sign. The account that the team repo's
  `signers` gives for this machine's key must be the record's author, so
  that every other machine can verify it.
- Only by adding files. Two machines that publish at once both succeed:
  the second push is refused by Git, and this machine fetches what the
  other pushed, puts its own commit on top, signs it again, and pushes
  again. File names never collide, because each record's name holds its
  own random ID.
- Not from a tool below the project's minimum version. It keeps working
  and keeps its records on the machine until it is updated.
"""

from __future__ import annotations

import random
import subprocess
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import NamedTuple

from tugboat import paths, recordcheck, recordstore, records, signing, sync
from tugboat.address import TeamRepoAddress
from tugboat.errors import DataError, TugError
from tugboat.gitrun import GitError, git, git_environment
from tugboat.recordstore import Stored
from tugboat.version import installed_version

REMOTE_REF = recordstore.REMOTE_REF
MAX_TRIES = 6
PUSH_TIMEOUT = 60.0
FETCH_TIMEOUT = 60.0
LOCK_WAIT = 30.0
_REJECTED = ("[rejected]", "fetch first", "non-fast-forward", "stale info", "cannot lock ref")


class Plan(NamedTuple):
    """What publishing would do now. Worked out from the machine alone, with no network."""

    ready: tuple[Stored, ...]  # pass every check, and this machine may sign them
    held: tuple[recordcheck.Held, ...]  # stay on the machine, with the reasons
    pending: tuple[str, ...]  # committed on this machine by an earlier publish whose push did not go through
    other: tuple[str, ...]  # new files in the store that are no record files
    login: str | None  # the account this machine's key signs for
    stop: str | None  # why nothing can be published now


class Published(NamedTuple):
    commit: str
    files: tuple[str, ...]  # every record file that reached the branch with this publish
    tries: int  # 1 when no other machine pushed in between


def _approved_minimum(clone: Path) -> str | None:
    """The project's minimum tool version when this tool is below it. Read from the approved profile only."""
    from tugboat import profile

    try:
        approved = profile.approved(clone)
    except TugError:
        return None
    return approved["minimum_tool_version"] if profile.below_minimum(approved) else None


def plan(address: TeamRepoAddress) -> Plan:
    """Sort this machine's unpublished records, and say whether publishing can go ahead. Reads only."""
    clone = paths.team_repo_clone(address)
    checked = recordcheck.check(address)
    waiting = recordstore.unpushed(address)
    stop = None
    login = None
    minimum = _approved_minimum(clone) if (clone / ".git").exists() else None
    if minimum is not None:
        stop = f"this project needs tug {minimum} or newer, and this is {installed_version()}. Update it with `tug update`. The records stay on this machine until then"
    elif checked.changed:
        listed = ", ".join(checked.changed[:3]) + (f" and {len(checked.changed) - 3} more" if len(checked.changed) > 3 else "")
        store = recordstore.folder(address)
        stop = (
            f"published records were changed or deleted on this machine: {listed}. A record is never edited. "
            f"`git -C {store} restore --source=HEAD --staged --worktree -- .` puts them back as they were published"
        )
    else:
        setup = signing.machine_setup(clone)
        try:
            signers = signing.team_signers(clone) or []
        except DataError as error:
            signers, stop = [], f"the team repo's `{signing.SIGNERS_FILE}` file cannot be used: {error}"
        if stop is None and setup.key is None:
            stop = f"this machine has no signing key for the team repo ({setup.problem}). `tug signing use` sets one up"
        elif stop is None:
            assert setup.key is not None
            login = signing.login_of(signers, setup.key)
            if login is None:
                stop = f"this machine's signing key is not in the team repo's `{signing.SIGNERS_FILE}` yet. `tug signing propose` opens the pull request that adds it"
    ready: list[Stored] = []
    held = list(checked.held)
    for stored in checked.ready:
        if login is not None and stored.record["author"].lower() != login.lower():
            reason = (
                f"its author is {stored.record['author']}, and this machine's key signs for {login}. "
                "Other machines would not trust it. It is published from a machine whose key belongs to its author"
            )
            held.append(recordcheck.Held(stored.path, (reason,)))
        else:
            ready.append(stored)
    return Plan(tuple(ready), tuple(held), waiting, checked.other, login, stop)


def describe(found: Plan) -> list[str]:
    """What publishing would send, in lines for a person: how many records of each story, and of which kinds."""
    lines = []
    by_task: dict[str, Counter[str]] = {}
    for stored in found.ready:
        record = stored.record
        by_task.setdefault(record["task"]["key"], Counter())[_kind_word(record)] += 1
    for key, kinds in by_task.items():
        total = sum(kinds.values())
        lines.append(f"  {key}: {total} record{'' if total == 1 else 's'} ({', '.join(f'{count} {kind}' for kind, count in sorted(kinds.items()))})")
    if found.pending:
        lines.append(f"  {len(found.pending)} more, committed by an earlier publish whose push did not go through")
    return lines


def _kind_word(record: dict) -> str:
    kind = records.kind_of(record)
    if kind == records.REPORT:
        return f"{record['report']} report"
    return {records.CLAIM: "claim", records.EVENT: "event", records.SUMMARY: "session summary", records.HANDOVER: "handover note"}[kind]


# ------------------------------------------------------------------ the Git steps


def _fetch(clone: Path) -> bool:
    """Fetch the `records` branch from GitHub. False when GitHub has no such branch yet."""
    try:
        git("fetch", "--quiet", "--no-tags", "origin", f"+refs/heads/{recordstore.BRANCH}:{REMOTE_REF}", cwd=clone, timeout=FETCH_TIMEOUT)
        return True
    except GitError as error:
        if "couldn't find remote ref" in error.reason:
            return False
        raise TugError(f"the team repo could not be reached, so nothing was published ({error.reason}). The records stay on this machine") from error


def _has_commit(store: Path, ref: str) -> bool:
    try:
        git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", cwd=store)
        return True
    except GitError:
        return False


def _is_ancestor(store: Path, older: str, newer: str) -> bool:
    try:
        git("merge-base", "--is-ancestor", older, newer, cwd=store)
        return True
    except GitError:
        return False


def _catch_up(store: Path) -> None:
    """Put this machine's unpushed commits on top of what GitHub has, and sign them again."""
    if not _has_commit(store, "HEAD"):
        git("merge", "--ff-only", "--quiet", REMOTE_REF, cwd=store)  # nothing of our own committed yet: take GitHub's branch
    elif _is_ancestor(store, "HEAD", REMOTE_REF):
        git("merge", "--ff-only", "--quiet", REMOTE_REF, cwd=store)
    elif not _is_ancestor(store, REMOTE_REF, "HEAD"):
        try:
            # Files are only ever added, each under a name of its own, so this never has a conflict to solve.
            git("-c", "user.useConfigOnly=true", "rebase", "--quiet", "--gpg-sign", REMOTE_REF, cwd=store, timeout=signing.SIGN_TIMEOUT)
        except GitError as error:
            try:
                git("rebase", "--abort", cwd=store)
            except GitError:
                pass
            raise TugError(f"this machine's records could not be put on top of what other machines published ({error.reason}). Nothing was pushed") from error


def _commit(store: Path, files: tuple[str, ...], message: str) -> None:
    holder = Path(tempfile.mkdtemp(prefix="publish-", dir=paths.tug_home()))
    try:
        listing = holder / "paths"
        listing.write_bytes(b"\0".join(path.encode("utf-8") for path in files) + b"\0")
        git("add", f"--pathspec-from-file={listing}", "--pathspec-file-nul", cwd=store)
        # Only these files: whatever else Git has staged in the folder is not part of the publish.
        git("-c", "user.useConfigOnly=true", "commit", "--quiet", "-S", "-m", message, f"--pathspec-from-file={listing}", "--pathspec-file-nul", cwd=store, timeout=signing.SIGN_TIMEOUT)
    except GitError as error:
        try:
            git("reset", "--quiet", cwd=store)  # leave the files new and unstaged, as they were
        except GitError:
            pass
        if any(sign in error.reason for sign in ("auto-detection", "no email was given", "no name was given", "identity")):
            raise TugError("Git does not know your name and email, so it cannot commit. Set them with `git config --global user.name` and `user.email`. Nothing was published") from error
        raise TugError(f"the records could not be committed and signed ({error.reason}). `tug signing check` shows more. Nothing was published") from error
    finally:
        for item in holder.iterdir():
            item.unlink()
        holder.rmdir()


def _push(store: Path) -> tuple[bool, str]:
    """Push the branch. Returns whether it went through, and what Git and GitHub said."""
    try:
        done = subprocess.run(
            ["git", "push", "--porcelain", "origin", f"HEAD:refs/heads/{recordstore.BRANCH}"],
            cwd=store, env=git_environment(), stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=PUSH_TIMEOUT, check=False,
        )  # fmt: skip
    except subprocess.TimeoutExpired as error:
        raise TugError(f"GitHub gave no answer within {PUSH_TIMEOUT:g} seconds. Nothing is lost: the records are committed on this machine, and the next `tug records publish` pushes them") from error
    return done.returncode == 0, f"{done.stdout}\n{done.stderr}"


def _remote_reason(output: str) -> str:
    """What GitHub said when it refused a push, in a line or two."""
    lines = [line.strip()[len("remote:") :].strip() for line in output.splitlines() if line.strip().startswith("remote:")]
    lines = [line for line in lines if line and not set(line) <= set("-=* ")]
    if lines:
        return " ".join(lines)[:400]
    errors = [line.strip() for line in output.splitlines() if line.strip().startswith(("error:", "fatal:", "!"))]
    return (" ".join(errors) or "no reason given")[:400]


def _message(found: Plan) -> str:
    keys = Counter(stored.record["task"]["key"] for stored in found.ready)
    count = len(found.ready)
    lines = [f"Add {count} task record{'' if count == 1 else 's'}", ""]
    lines += [f"- {key}: {number}" for key, number in sorted(keys.items())]
    lines += ["", f"Published with Tugboat {installed_version()}."]
    return "\n".join(lines) + "\n"


def publish(address: TeamRepoAddress, found: Plan, *, sleep=time.sleep) -> Published:  # noqa: ANN001 - a seam for tests
    """Commit the ready records in one signed commit and push it to the `records` branch, retrying on top of other machines' pushes.

    `found` is the plan the developer confirmed. Raises TugError, and
    leaves the records on the machine, when it cannot publish.
    """
    if found.stop:
        raise TugError(f"nothing was published, because {found.stop}.")
    if not found.ready and not found.pending:
        raise TugError("there is nothing to publish.")
    store = recordstore.ensure(address)
    clone = paths.team_repo_clone(address)
    files = tuple(stored.path for stored in found.ready)
    with sync.hold_lock(paths.records_lock_file(address), LOCK_WAIT) as held:
        if not held:
            raise TugError("another `tug` is publishing or setting up the task records of this team repo. Try again in a moment.")
        committed = False
        for attempt in range(1, MAX_TRIES + 1):
            if _fetch(clone):
                _catch_up(store)
            if not committed:
                if files:
                    _commit(store, files, _message(found))
                committed = True
            ok, output = _push(store)
            if ok:
                head = git("rev-parse", "HEAD", cwd=store)
                git("update-ref", REMOTE_REF, head, cwd=store)
                return Published(head, tuple(sorted({*files, *found.pending})), attempt)
            if not any(sign in output for sign in _REJECTED) or "GH0" in output or "protected branch" in output.lower():
                raise TugError(
                    f"GitHub refused the push: {_remote_reason(output)}. The records are committed on this machine, and the next "
                    "`tug records publish` pushes them. `tug signing check` shows whether the key and the team repo's settings are in place"
                )
            # Another machine pushed first. Wait a moment, so that two machines do not keep colliding, and go again.
            sleep(random.uniform(0.2, 0.8) * attempt)
    raise TugError(
        f"other machines kept publishing at the same moment, {MAX_TRIES} times. The records are committed on this machine, and the next `tug records publish` pushes them"
    )


def render_plan(address: TeamRepoAddress, found: Plan) -> str:
    """The state of this machine's unpublished records, for `tug records status` and before the confirmation."""
    lines = [f"Task records on this machine for {address.slug} that are not published yet:"]
    total = len(found.ready) + len(found.pending)
    lines.append(f"Ready to publish: {total}")
    lines += describe(found)
    if found.held:
        lines.append(f"Held back: {len(found.held)}. They stay on this machine.")
        for item in found.held[:10]:
            lines.append(f"  {item.path}: {item.reasons[0]}")
        if len(found.held) > 10:
            lines.append(f"  and {len(found.held) - 10} more")
    if found.other:
        lines.append(f"Not records, never published: {', '.join(found.other[:5])}{' and more' if len(found.other) > 5 else ''}")
    if found.stop:
        lines.append(f"Publishing cannot go ahead now: {found.stop}.")
    elif total:
        signer = f" They are signed with this machine's key, for the GitHub account {found.login}." if found.login else ""
        lines.append(f"`tug records publish` publishes them after you confirm.{signer}")
    return "\n".join(lines)

