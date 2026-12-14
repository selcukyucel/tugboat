"""Evidence for the exact version of a reviewed knowledge note."""

from __future__ import annotations

import hashlib
import os
import re
import stat
from pathlib import Path
from typing import Any

from tugboat.errors import DataError
from tugboat.gitrun import GitError, git
from tugboat.strict_json import parse_json, pretty_json
from tugboat.validate import require_exact_fields, require_list, require_object, require_unique, validate_relative_path, validate_repo_ref

FILE = "knowledge/evidence.json"
SCHEMA = "tug.note-evidence/1"
MAX_INPUTS = 20
MAX_SOURCE_BYTES = 2 * 1024 * 1024
OBJECT_ID = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")
NOTE_DIGEST = re.compile(r"[a-f0-9]{64}")


def read_file(root: Path, name: str, limit: int) -> bytes:
    path = root / name
    for parent in path.relative_to(root).parents:
        if (root / parent).is_symlink():
            raise OSError("parent is a symbolic link")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise OSError("expected a regular file")
        raw = handle.read(limit + 1)
    if len(raw) > limit:
        raise OSError("file exceeds the read limit")
    return raw


def source_path(value: object) -> str:
    path = validate_relative_path(value, "evidence path")
    if not path.isprintable() or any(part.lower() in {".git", ".tugboat"} for part in path.split("/")):
        raise DataError("evidence must name an app file")
    return path


def note_name(value: object) -> str:
    name = validate_relative_path(value, "note name")
    if not name.isprintable() or not name.endswith(".md") or name.split("/")[-1] == "README.md":
        raise DataError("use a Markdown note path relative to knowledge/")
    return name


def validate(data: object) -> dict[str, Any]:
    label = "note evidence"
    root = require_object(data, label)
    require_exact_fields(root, required=frozenset({"schema", "repos", "notes"}), label=label)
    if root["schema"] != SCHEMA:
        raise DataError(f"expected schema {SCHEMA}")
    repos = require_unique([
        validate_repo_ref(repo, "evidence repo").lower()
        for repo in require_list(root["repos"], "evidence repos", maximum=100, minimum=1)
    ], "evidence repos")
    notes = require_object(root["notes"], "evidence notes")
    for name, entry in notes.items():
        note_name(name)
        validate_entry(entry)
    return {**root, "repos": repos}


def validate_entry(entry: object) -> dict[str, Any]:
    from tugboat import note_watches

    row = require_object(entry, "evidence entry")
    require_exact_fields(row, required=frozenset({"note_sha256", "commit", "files"}),
                         optional=note_watches.FIELDS, label="evidence entry")
    digest, commit = row["note_sha256"], row["commit"]
    if not isinstance(digest, str) or not NOTE_DIGEST.fullmatch(digest):
        raise DataError("invalid note SHA-256")
    if not isinstance(commit, str) or not OBJECT_ID.fullmatch(commit):
        raise DataError("invalid reviewed commit")
    files = require_object(row["files"], "evidence files")
    if not 1 <= len(files) <= MAX_INPUTS:
        raise DataError(f"provide from 1 to {MAX_INPUTS} evidence files")
    for path, blob in files.items():
        source_path(path)
        if not isinstance(blob, str) or len(blob) != len(commit) or not OBJECT_ID.fullmatch(blob):
            raise DataError("invalid evidence blob ID")
    checked = dict(row)
    note_watches.validate(checked)
    return checked


def load(copy: Path) -> dict[str, Any] | None:
    path = copy / FILE
    if not path.exists() and not path.is_symlink():
        return None
    try:
        return validate(parse_json(read_file(copy, FILE, 1024 * 1024).decode("utf-8")))
    except (OSError, UnicodeError, DataError) as error:
        raise DataError("the team note evidence file is invalid") from error


def enabled(manifest: dict | None, github: str | None) -> bool:
    return bool(manifest and github and github.lower() in manifest["repos"])


def approved(clone: Path, revision: str, github: str | None) -> tuple[dict, str] | None:
    """Get the enabled manifest and blob ID from the exact team revision under review."""
    from tugboat import bootstrap_source

    for path, mode, blob, size in bootstrap_source.tree(clone, revision, FILE):
        if path != FILE or mode != "100644" or size > 1024 * 1024:
            raise DataError("the approved team note evidence file is invalid")
        raw = bootstrap_source.read(clone, "cat-file", "blob", blob, limit=1024 * 1024)
        try:
            manifest = validate(parse_json(raw.decode("utf-8")))
        except UnicodeError as error:
            raise DataError("the approved team note evidence file is invalid") from error
        return (manifest, blob) if enabled(manifest, github) else None
    return None


def updated_manifest(manifest: dict, entries: dict) -> bytes:
    data = {**manifest, "notes": {**manifest["notes"], **entries}}
    validate(data)
    return pretty_json(data).encode()


def snapshot(repo: Path, paths: list[str], note_sha256: str) -> dict:
    if not 1 <= len(set(paths)) == len(paths) <= MAX_INPUTS:
        raise DataError(f"give from 1 to {MAX_INPUTS} distinct evidence files")
    checkout = Checkout(repo, set(paths))
    files = {path: checkout.blob(path) for path in paths}
    if checkout.commit is None or any(blob is None for blob in files.values()):
        raise DataError("use readable, unchanged files tracked at the current commit")
    return validate_entry({"note_sha256": note_sha256, "commit": checkout.commit, "files": files})


def reviewed_snapshot(repo: Path, app: str, paths: list[str], note_sha256: str, **watches: Any) -> dict:
    from tugboat import note_watches

    entry = snapshot(repo, paths, note_sha256)
    return note_watches.Review(repo, app, entry["commit"]).snapshot(entry, **watches)


class Checkout:
    """Read current committed IDs and raw working-tree bytes without running filters."""

    def __init__(self, repo: Path, paths: set[str]) -> None:
        self.repo = repo
        self.files: dict[str, str] = {}
        self.blobs: dict[str, str | None] = {}
        self.commit: str | None = None
        try:
            self.commit = git("rev-parse", "--verify", "HEAD^{commit}", cwd=repo, timeout=5)
            names = sorted(paths)
            for offset in range(0, len(names), 100):
                listing = git("--literal-pathspecs", "ls-tree", "-z", self.commit, "--",
                              *names[offset:offset + 100], cwd=repo, timeout=5)
                for line in listing.split("\0"):
                    if not line:
                        continue
                    meta, path = line.split("\t", 1)
                    mode, kind, blob = meta.split()
                    if mode in {"100644", "100755"} and kind == "blob":
                        self.files[path] = blob
        except GitError:
            self.commit = None
            self.files.clear()

    def blob(self, path: str) -> str | None:
        if path not in self.blobs:
            expected = self.files.get(path)
            actual = None
            if expected is not None:
                try:
                    raw = read_file(self.repo, path, MAX_SOURCE_BYTES)
                except OSError:
                    pass
                else:
                    digest = hashlib.sha1(usedforsecurity=False) if len(expected) == 40 else hashlib.sha256()
                    digest.update(f"blob {len(raw)}\0".encode("ascii"))
                    digest.update(raw)
                    if digest.hexdigest() == expected:
                        actual = expected
            self.blobs[path] = actual
        return self.blobs[path]

    def problem(self, files: dict[str, str]) -> str | None:
        if self.commit is None:
            return "the current commit could not be checked"
        for path, expected in files.items():
            if path not in self.files:
                return f"evidence is missing or is no longer a tracked file ({path})"
            if self.files[path] != expected:
                return f"committed evidence changed ({path})"
            if self.blob(path) is None:
                return f"local evidence changed or could not be read ({path})"
        return None
