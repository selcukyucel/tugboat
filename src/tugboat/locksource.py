"""Read explicitly trusted revisions from local or account-scoped Git stores."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from tugboat import apprepo, formats, paths
from tugboat.address import TeamRepoAddress, parse_remote_url, parse_team_repo_address
from tugboat.errors import DataError, TugError
from tugboat.gitrun import git, git_environment, run_process
from tugboat.strict_json import read_json_file
from tugboat.validate import canonical_timestamp, require_exact_fields, require_object, validate_repo_ref


def identity(address: TeamRepoAddress) -> str:
    return f"{address.host}/{address.slug}".lower()


def revision(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", value):
        raise DataError("Expected a full Git commit ID. No fallback revision is permitted.")
    return value


@dataclass(frozen=True)
class Trusted:
    role: str
    identity: str
    cache: Path
    current: str
    account: str | None = None


def revision_report(locked: dict[str, str], current: dict[str, str], *,
                    proposed: dict[str, str] | None = None, expired: bool = False) -> str:
    lines = []
    label = "last known enforcement" if expired else "current enforcement"
    for role in sorted(locked.keys() | current.keys()):
        line = f"{role} locked {locked.get(role, 'none')}"
        if proposed is not None:
            line += f" / proposed {proposed.get(role, 'none')}"
        lines.append(f"{line} / {label} {current.get(role, 'unavailable')}")
    return "\n".join(lines)


def trusted_sources(repo: Path, platform: str, application: str | None,
                    locked: dict[str, str], *, approval_path: Path | None = None) -> dict[str, Trusted]:
    path = approval_path or apprepo.trust_file(repo)
    if path.is_symlink():
        raise DataError("The trust file cannot be a symbolic link.")
    if not path.exists():
        return {}
    data = require_object(read_json_file(path), "trust file")
    require_exact_fields(data, required=frozenset({"schema", "platform", "repo", "expires", "sources"}), label="trust file")
    if data["schema"] != "tug.trust/1":
        raise DataError("Unsupported trust schema.")
    if (platform not in formats.PLATFORMS or data["platform"] != platform
            or validate_repo_ref(data["repo"], "trusted repository") != application):
        raise DataError("Lock scope differs from the trusted application or platform.")
    expires = canonical_timestamp(data["expires"], "trust expiry")
    sources = require_object(data["sources"], "trusted sources")
    require_exact_fields(sources, required=frozenset(), optional=frozenset({"team", "organisation"}), label="trusted sources")
    if datetime.fromisoformat(expires) <= datetime.now(timezone.utc):
        # Report only validated commit IDs. Never access a cache on expired trust.
        known = {role: revision(require_object(value, role).get("commit")) for role, value in sources.items()}
        report = revision_report(locked, known, expired=True)
        raise DataError(f"{report}\nCurrent restrictions expired at {expires}. Refresh the trusted source revisions.")
    result = {}
    for role, value in sources.items():
        entry = require_object(value, role)
        required = {"url", "commit", "account" if "account" in entry else "cache"}
        require_exact_fields(entry, required=frozenset(required), label=role)
        address = identity(parse_team_repo_address(entry["url"]))
        commit = revision(entry["commit"])
        account = entry.get("account")
        if "account" in entry:
            if not isinstance(account, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9-]{0,38}", account):
                raise DataError(f"{role}: invalid GitHub account")
            key = hashlib.sha256(f"{address}/{account.lower()}".encode()).hexdigest()
            cache = (paths.tug_home() / "layers" / key / commit).resolve()
        else:
            if not isinstance(entry["cache"], str) or not Path(entry["cache"]).is_absolute():
                raise DataError(f"{role}: expected an absolute trusted cache path")
            cache = Path(entry["cache"]).resolve()
        if cache.is_relative_to(repo.resolve()) or address in result:
            raise DataError(f"{role}: supply a distinct cache outside the application")
        result[address] = Trusted(role, address, cache, commit, account)
    return result


def _fetch(source: Trusted, target: Path) -> None:
    url = f"https://{source.identity}.git"
    git("init", "--bare", "-q", str(target), cwd=target.parent)
    git("remote", "add", "origin", url, cwd=target)
    git("-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential",
        "-c", "fetch.fsckObjects=true", "-c", "protocol.allow=never", "-c", "protocol.https.allow=always",
        "fetch", "--no-tags", "--no-recurse-submodules", "origin",
        f"{source.current}:refs/tugboat/approved", cwd=target)


_ACCOUNT_RECOVERY = (
    "Sync checks GitHub access and can download approved revisions into a local cache. "
    "It installs local tool files and hooks from the lock and updates local Git exclusions. "
    "Tool approval and local hook trust are separate. "
    "To proceed with network access, run tug sync. Then run tug init --check."
)


def prepare(source: Trusted, *, online: bool) -> None:
    """Only called for a declared identity, after checking the independent trust file."""
    denied = source.cache.parent / "access-denied"
    if source.account and not online and denied.exists():
        raise DataError(f"{source.role}: access unavailable. {_ACCOUNT_RECOVERY}")
    if source.account and online:
        host, slug = source.identity.split("/", 1)
        base = source.cache.parent
        base.mkdir(parents=True, exist_ok=True)
        try:
            def api(endpoint: str, field: str) -> str:
                return run_process(["gh", "api", "--hostname", host, endpoint, "--jq", field],
                                   action="verify access", cwd=base).strip().lower()

            if api("user", ".login") != source.account.lower() or api(f"repos/{slug}", ".full_name") != slug:
                raise DataError("account or repository mismatch")
            # Repository metadata can remain visible after content access is revoked.
            if api(f"repos/{slug}/git/commits/{source.current}", ".sha") != source.current:
                raise DataError("approved commit is unavailable")
            if not source.cache.exists():
                with tempfile.TemporaryDirectory(dir=base) as tmp:
                    stage = Path(tmp) / "objects"
                    _fetch(source, stage)
                    if git("rev-parse", "refs/tugboat/approved", cwd=stage) != source.current:
                        raise DataError("unexpected revision")
                    try:
                        stage.rename(source.cache)
                    except OSError:
                        if not source.cache.is_dir():
                            raise
            denied.unlink(missing_ok=True)
        except (TugError, OSError) as error:
            denied.touch()
            raise DataError(f"{source.role}: cannot verify access to {source.identity} at {source.current}. "
                            f"Check gh auth status for {source.account} and repository access.") from error
    if not source.cache.is_dir():
        recovery = _ACCOUNT_RECOVERY if source.account else (
            "Ask the administrator to restore the trusted cache. Then run tug init again."
        )
        raise DataError(f"{source.role}: missing verified cache for {source.identity}. {recovery}")
    try:
        origin = parse_remote_url(git("config", "--local", "--get", "remote.origin.url", cwd=source.cache))
    except TugError as error:
        raise DataError(f"{source.role}: cannot read cache origin. Restore the trusted cache.") from error
    if not origin or identity(origin) != source.identity:
        raise DataError(f"{source.role}: mismatched trusted cache identity")


def _git(source: Trusted, *args: str, stdin: bytes = b"") -> bytes:
    env = dict(git_environment(), GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1", GIT_ALLOW_PROTOCOL="")
    try:
        return subprocess.run(["git", *args], cwd=source.cache, env=env, input=stdin, capture_output=True,
                              timeout=30, check=True).stdout
    except (OSError, subprocess.SubprocessError) as error:
        raise DataError(f"{source.role}: missing or unverifiable Git objects. Restore the trusted cache.") from error


def verify_commit(source: Trusted, commit: str) -> None:
    revision(commit)
    if _git(source, "cat-file", "-t", commit).strip() != b"commit":
        raise DataError(f"{source.role}: expected a commit at {commit}")
    _git(source, "merge-base", "--is-ancestor", commit, source.current)


def materialize(source: Trusted, commit: str, root: Path) -> None:
    """Read immutable blobs without checkout filters, working-tree files, hooks or network."""
    verify_commit(source, commit)
    entries = []
    size = 0
    for line in _git(source, "ls-tree", "-rlz", commit).split(b"\0"):
        if not line:
            continue
        header, name = line.split(b"\t", 1)
        mode, _, oid, length = header.split()
        parts = os.fsdecode(name).split("/")
        if mode not in (b"100644", b"100755") or any(p.lower() in ("", ".", "..", ".git") for p in parts):
            raise DataError(f"{source.role}: unsupported file in shared source")
        size += int(length)
        if size > 64 * 1024 * 1024:
            raise DataError(f"{source.role}: shared configuration exceeds 64 MiB")
        entries.append((oid, root.joinpath(*parts)))
    raw = _git(source, "cat-file", "--batch", stdin=b"".join(oid + b"\n" for oid, _ in entries))
    offset = 0
    root.mkdir()
    for oid, path in entries:
        end = raw.index(b"\n", offset)
        header = raw[offset:end].split()
        if header[:2] != [oid, b"blob"]:
            raise DataError(f"{source.role}: missing blob at {commit}")
        offset = end + 1
        content = raw[offset:offset + int(header[2])]
        offset += len(content) + 1
        digest = hashlib.new("sha1" if len(oid) == 40 else "sha256", b"blob " + header[2] + b"\0" + content)
        if digest.hexdigest().encode() != oid:
            raise DataError(f"{source.role}: corrupt blob at {commit}")
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as out:
            out.write(content)
