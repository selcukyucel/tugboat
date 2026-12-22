"""Read only explicitly trusted revisions from local Git object stores."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from tugboat import apprepo, formats
from tugboat.address import TeamRepoAddress, parse_remote_url, parse_team_repo_address
from tugboat.errors import DataError
from tugboat.gitrun import git, git_environment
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
                    locked: dict[str, str]) -> dict[str, Trusted]:
    path = apprepo.trust_file(repo)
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
        require_exact_fields(entry, required=frozenset({"url", "cache", "commit"}), label=role)
        address = identity(parse_team_repo_address(entry["url"]))
        if not isinstance(entry["cache"], str) or not Path(entry["cache"]).is_absolute():
            raise DataError(f"{role}: expected an absolute trusted cache path")
        cache = Path(entry["cache"]).resolve()
        if cache.is_relative_to(repo.resolve()) or not cache.is_dir():
            raise DataError(f"{role}: supply an independent Git cache outside the application")
        origin = parse_remote_url(git("config", "--local", "--get", "remote.origin.url", cwd=cache))
        if not origin or identity(origin) != address or address in result:
            raise DataError(f"{role}: mismatched or duplicate trusted cache identity")
        result[address] = Trusted(role, address, cache, revision(entry["commit"]))
    return result


def _git(source: Trusted, *args: str, stdin: bytes = b"") -> bytes:
    env = dict(git_environment(), GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1", GIT_ALLOW_PROTOCOL="")
    try:
        return subprocess.run(["git", *args], cwd=source.cache, env=env, input=stdin, capture_output=True,
                              timeout=30, check=True).stdout
    except (OSError, subprocess.SubprocessError) as error:
        raise DataError(f"{source.role}: missing or unverifiable Git objects. Restore the trusted cache.") from error


def materialize(source: Trusted, commit: str, root: Path) -> None:
    """Read immutable blobs without checkout filters, working-tree files, hooks or network."""
    revision(commit)
    if _git(source, "cat-file", "-t", commit).strip() != b"commit":
        raise DataError(f"{source.role}: expected a commit at {commit}")
    _git(source, "merge-base", "--is-ancestor", commit, source.current)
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
