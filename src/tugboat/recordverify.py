"""Which task records may be used: fetching other machines' records, and checking who wrote each one.

Sync fetches the team repo's `records` branch and brings this machine's
checkout of it up to date. Every record then on the branch is checked
before anything uses it:

- The commit that last added or changed its file must be signed, and Git
  must find the signing key in the team repo's `signers`, on the approved
  revision. The check runs on this machine, with no network.
- The account that `signers` gives for that key must be the record's
  author. A teammate cannot publish a record in somebody else's name.
- It must hold nothing that looks like a secret. A secret that reached the
  branch stays in its history, so the record is not shown and the report
  says to replace the secret itself.

A record that fails stays out of every state, brief, and history, and is
listed with the reason. A record this machine wrote and has not pushed yet
is used: it never left the machine.

Checking a signature starts a program, about 9 ms for each commit, so
what was found for a commit is kept in a file and used again. A commit
never changes. When `signers` changes, only what the change can touch is
checked again: commits that did not verify, and commits of an account
whose lines changed. Adding a teammate's key costs nothing. A session
start checks at most `QUICK_BUDGET` new commits, newest first; `tug sync`
checks the rest.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path
from typing import Any, NamedTuple

from tugboat import paths, recordcheck, recordstore, signing, sync
from tugboat.address import TeamRepoAddress
from tugboat.errors import DataError, TugError
from tugboat.gitrun import GitError, git
from tugboat.recordstore import Listing, Stored
from tugboat.strict_json import pretty_json, read_json_file

CACHE_SCHEMA = "tug.record-signatures/1"
FETCH_TIMEOUT = 60.0
QUICK_FETCH_TIMEOUT = 10.0
LOCK_WAIT = 15.0
QUICK_LOCK_WAIT = 2.0
CHUNK = 400  # commits checked by one Git call
QUICK_BUDGET = 400  # new commits a session start checks, about four seconds
NOT_CHECKED = "its signature is not checked yet. `tug sync` checks it"
VERIFIED = "G"


class Unverified(NamedTuple):
    path: str
    reason: str


class Checked(NamedTuple):
    listing: Listing  # the records that may be used, with the files that could not be read
    unverified: tuple[Unverified, ...]  # published records that are not used, with the reason
    published: frozenset[str] = frozenset()  # verified paths also present on the last fetched records branch


class Fetched(NamedTuple):
    new: int  # record files that came from GitHub with this fetch
    note: str | None  # what kept the fetch from bringing the records up to date


# ------------------------------------------------------------------- fetch


def _has(store: Path, ref: str) -> bool:
    try:
        git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", cwd=store)
        return True
    except GitError:
        return False


def _ancestor(store: Path, older: str, newer: str) -> bool:
    try:
        git("merge-base", "--is-ancestor", older, newer, cwd=store)
        return True
    except GitError:
        return False


def fetch(address: TeamRepoAddress, *, quick: bool = False) -> Fetched:
    """Fetch the `records` branch and bring this machine's checkout of it up to date. Never raises.

    Only a fast-forward: the checkout is moved to what GitHub has when it
    holds nothing GitHub lacks. A checkout with commits of its own that
    could not be pushed is left as it is, because putting them on top of
    GitHub's branch signs them again, and a session start must not ask a
    person to touch a key. The next `tug records publish` does that.
    """
    clone = paths.team_repo_clone(address)
    if not (clone / ".git").exists():
        return Fetched(0, None)
    try:
        git("fetch", "--quiet", "--no-tags", "origin", f"+refs/heads/{recordstore.BRANCH}:{recordstore.REMOTE_REF}", cwd=clone, timeout=QUICK_FETCH_TIMEOUT if quick else FETCH_TIMEOUT)
    except GitError as error:
        if "couldn't find remote ref" in error.reason:
            return Fetched(0, None)  # nobody has published a record yet
        return Fetched(0, f"the task records could not be fetched ({error.reason}). The brief uses what this machine had")
    store = recordstore.folder(address)
    try:
        if not recordstore.is_worktree(store):
            recordstore.ensure(address)  # takes GitHub's branch as it is
            return Fetched(len(_record_files(store, "HEAD")), None)
        with sync.hold_lock(paths.records_lock_file(address), QUICK_LOCK_WAIT if quick else LOCK_WAIT) as held:
            if not held:
                return Fetched(0, "another `tug` is publishing task records, so the records were not brought up to date this time")
            if _has(store, "HEAD") and _ancestor(store, recordstore.REMOTE_REF, "HEAD"):
                return Fetched(0, None)  # nothing new
            if _has(store, "HEAD") and not _ancestor(store, "HEAD", recordstore.REMOTE_REF):
                return Fetched(0, "this machine has published records that GitHub refused, so records from other machines are not shown until `tug records publish` pushes them")
            before = set(_record_files(store, "HEAD")) if _has(store, "HEAD") else set()
            git("merge", "--ff-only", "--quiet", recordstore.REMOTE_REF, cwd=store)
            return Fetched(len(set(_record_files(store, "HEAD")) - before), None)
    except (GitError, TugError) as error:
        return Fetched(0, f"the task records could not be brought up to date ({getattr(error, 'reason', error)})")


def _record_files(store: Path, revision: str) -> list[str]:
    listed = git("ls-tree", "-r", "--name-only", "-z", revision, cwd=store)
    return [path for path in listed.split("\0") if path.endswith(recordstore.SUFFIX)]


# ------------------------------------------------------------------ verify


def _last_commits(store: Path) -> dict[str, str]:
    """For each record file on the branch, the commit that last added or changed it. In the order of the branch, newest first."""
    if not _has(store, "HEAD"):
        return {}
    found: dict[str, str] = {}
    commit = ""
    for line in git("log", "--format=%x01%H", "--name-only", "--no-renames", "--diff-filter=AM", "HEAD", cwd=store).splitlines():
        if line.startswith("\x01"):
            commit = line[1:]
        elif line.endswith(recordstore.SUFFIX):
            found.setdefault(line, commit)  # newest first: the first commit seen is the last one that touched the file
    return found


def _cache_file(address: TeamRepoAddress) -> Path:
    return paths.record_signatures_file(address)


def _accounts(text: str) -> dict[str, list[str]]:
    """Each account in a signers file, with its lines as they are compared. Empty for a file that cannot be read."""
    try:
        signers = signing.parse_signers(text)
    except DataError:
        return {}
    found: dict[str, list[str]] = {}
    for signer in signers:
        found.setdefault(signer.login.lower(), []).append(f"{','.join(signer.options)} {signer.key.text}")
    return {login: sorted(lines) for login, lines in found.items()}


def _read_cache(address: TeamRepoAddress, accounts: dict[str, list[str]]) -> dict[str, list[str]]:
    """What was found for each commit, without what a change of `signers` can have made wrong."""
    try:
        data = read_json_file(_cache_file(address))
    except DataError:
        return {}
    if not isinstance(data, dict) or data.get("schema") != CACHE_SCHEMA or not isinstance(data.get("commits"), dict) or not isinstance(data.get("accounts"), dict):
        return {}
    commits = {sha: value for sha, value in data["commits"].items() if isinstance(value, list) and len(value) == 2 and all(isinstance(part, str) for part in value)}
    if data["accounts"] == accounts:
        return commits
    changed = {login for login in {*accounts, *data["accounts"]} if accounts.get(login) != data["accounts"].get(login)}
    # A good verdict holds while the lines of its account are the same. Everything else is checked again.
    return {sha: value for sha, value in commits.items() if value[0] == VERIFIED and value[1].lower() not in changed}


def _write_cache(address: TeamRepoAddress, accounts: dict[str, list[str]], commits: dict[str, list[str]]) -> None:
    file = _cache_file(address)
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
        temporary = file.with_name(file.name + ".tmp")
        temporary.write_text(pretty_json({"schema": CACHE_SCHEMA, "accounts": accounts, "commits": commits}), encoding="utf-8")
        os.replace(temporary, file)
    except OSError:
        pass  # a cache that cannot be written only makes the next check slower


def signatures(address: TeamRepoAddress, store: Path, commits: list[str], *, budget: int | None = None, read_only: bool = False) -> dict[str, tuple[str, str]]:
    """For each commit: Git's verdict on its signature (G is good, and found in `signers`) and the account `signers` gives for the key.

    `commits` is newest first. With a budget, at most that many commits are
    checked now; the others are left out of the answer.
    """
    clone = paths.team_repo_clone(address)
    text = signing.signers_text(clone)
    accounts = _accounts(text)
    cache = _read_cache(address, accounts)
    wanted = list(dict.fromkeys(sha for sha in commits if sha not in cache))[:budget]
    if wanted:
        holder = Path(tempfile.mkdtemp(prefix="tug-signers-"))
        try:
            allowed = holder / "allowed_signers"
            # Only lines Tugboat accepts reach Git. A file that cannot be read verifies nobody.
            try:
                signing.parse_signers(text)
                allowed.write_text(text, encoding="utf-8")
            except DataError:
                allowed.write_text("", encoding="utf-8")
            for start in range(0, len(wanted), CHUNK):
                shown = git("-c", f"gpg.ssh.allowedSignersFile={allowed}", "log", "--no-walk=unsorted", "--format=%H%x00%G?%x00%GS", *wanted[start : start + CHUNK], cwd=store, timeout=signing.SIGN_TIMEOUT)
                for line in shown.splitlines():
                    sha, _, rest = line.partition("\0")
                    state, _, signer = rest.partition("\0")
                    cache[sha] = [state.strip() or "N", signer.strip()]
        finally:
            shutil.rmtree(holder, ignore_errors=True)
        if not read_only:
            _write_cache(address, accounts, cache)
    return {sha: (cache[sha][0], cache[sha][1]) for sha in commits if sha in cache}


def _why(state: str, signer: str, author: str) -> str | None:
    if state == "N":
        return "the commit that published it is not signed"
    if state == "B":
        return "the signature of the commit that published it is bad"
    if state != VERIFIED or not signer:
        return "the commit that published it is signed with a key that the team repo's `signers` does not list"
    if signer.lower() != author.lower():
        return f"its author is {author}, and the commit that published it is signed for {signer}"
    return None


def published_problem(record: dict[str, Any], verdict: tuple[str, str]) -> str | None:
    """Check authorship and eligible content for a record read from a signed commit."""
    reason = _why(*verdict, record["author"])
    if reason is not None:
        return reason
    found = recordcheck.findings(record)
    if found:
        return f"{found[0]}. It is not shown to the agent. The secret stays in the branch's history, so it must be replaced where it is used, and its author publishes a record without it"
    return None


def load(address: TeamRepoAddress, task: dict[str, Any] | None = None, *, quick: bool = False, listing: Listing | None = None,
         read_only: bool = False) -> Checked:
    """Every record that may be used, or every one of one story, and the published ones that may not. Needs no network.

    `quick` is for a session start: it checks at most `QUICK_BUDGET` new commits.
    `listing` is a read of the same records that the caller already made.
    """
    listing = recordstore.read_all(address, task) if listing is None else listing
    store = recordstore.folder(address)
    if not recordstore.is_worktree(store):
        return Checked(listing, ())
    try:
        tracked = set(git("ls-files", "-z", cwd=store).split("\0"))
        last = _last_commits(store)
        # The signature covers committed content, never a subsequent edit in the local worktree.
        changed = set(git("diff", "--no-ext-diff", "--no-renames", "--name-only", "-z", "HEAD", "--", cwd=store).split("\0")) if last else set()
        wanted = {last[item.path] for item in listing.records if item.path in tracked and item.path in last}
        verdicts = signatures(address, store, [sha for sha in dict.fromkeys(last.values()) if sha in wanted], budget=QUICK_BUDGET if quick else None, read_only=read_only)
    except (GitError, OSError) as error:
        # Nothing published can be trusted when the check cannot run. What this machine wrote itself still counts.
        reason = f"its signature could not be checked ({getattr(error, 'reason', error)})"
        try:
            tracked = set(git("ls-files", "-z", cwd=store).split("\0"))
        except (GitError, OSError):
            tracked = {item.path for item in listing.records}
        local = tuple(item for item in listing.records if item.path not in tracked)
        return Checked(listing._replace(records=local), tuple(Unverified(item.path, reason) for item in listing.records if item.path in tracked))
    used: list[Stored] = []
    unverified: list[Unverified] = []
    # A deleted response is absent from the listing. Its loss can hide a conflict.
    prefix = recordstore.task_path(task) + "/" if task else ""
    for path in sorted(changed.difference(item.path for item in listing.records)):
        if path in last and path.startswith(prefix):
            unverified.append(Unverified(path, "a published record is missing or unreadable in the local copy"))
    for item in listing.records:
        if item.path in changed:
            unverified.append(Unverified(item.path, "the local file differs from the signed revision"))
            continue
        if item.path not in tracked:
            used.append(item)  # written here and not committed: it never left this machine
            continue
        commit = last.get(item.path, "")
        if commit and commit not in verdicts:
            unverified.append(Unverified(item.path, NOT_CHECKED))
            continue
        reason = published_problem(item.record, verdicts.get(commit, ("N", "")))
        if reason is None:
            used.append(item)
        else:
            unverified.append(Unverified(item.path, reason))
    published = frozenset()
    if read_only or any(item.record.get("report") in ("question", "decision", "assumption") for item in used):
        try:
            head, remote = git("rev-parse", "HEAD", recordstore.REMOTE_REF, cwd=store).splitlines()
            if head == remote:
                published = frozenset(item.path for item in used if item.path in tracked)
        except GitError:
            pass  # A local commit or an unavailable branch cannot establish publication.
    return Checked(listing._replace(records=tuple(used)), tuple(unverified), published)


def render(checked: Checked, limit: int = 10) -> list[str]:
    """The published records that are not used, in lines for a person."""
    if not checked.unverified:
        return []
    lines = [f"Published records not used, because they are not verified: {len(checked.unverified)}."]
    lines += [f"  {item.path}: {item.reason}" for item in checked.unverified[:limit]]
    if len(checked.unverified) > limit:
        lines.append(f"  and {len(checked.unverified) - limit} more")
    return lines
