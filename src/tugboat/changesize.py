"""Advisory changed-line limits for tracked Git changes."""

from __future__ import annotations

import json
from pathlib import Path
from typing import NamedTuple

from tugboat import analysis, brief, checkrun, hostfiles, rules, teamcopy
from tugboat.address import TeamRepoAddress
from tugboat.gitrun import GitError, git


class FileChange(NamedTuple):
    path: str
    added: int
    deleted: int

    @property
    def lines(self) -> int:
        return self.added + self.deleted


class Size(NamedTuple):
    files: tuple[FileChange, ...]
    binary_files: int

    @property
    def added(self) -> int:
        return sum(item.added for item in self.files)

    @property
    def deleted(self) -> int:
        return sum(item.deleted for item in self.files)

    @property
    def lines(self) -> int:
        return self.added + self.deleted


def measure(repo: Path, base: str, *, head: str | None = None) -> Size:
    """Count added and deleted lines against a commit. Without a head, use the tracked working tree."""
    revisions = (base, head) if head is not None else (base,)
    raw = git("diff", "--numstat", "-z", "--find-renames", "--no-ext-diff", "--no-textconv", *revisions, "--", cwd=repo)
    parts = iter(raw.split("\0"))
    files = []
    binary_files = 0
    for row in parts:
        if not row:
            continue
        added, deleted, path = row.split("\t", 2)
        if not path:  # With -z Git names both paths of a rename as separate fields.
            next(parts)
            path = next(parts)
        if added == "-":
            binary_files += 1
        else:
            files.append(FileChange(path, int(added), int(deleted)))
    return Size(tuple(files), binary_files)


def suggest_split(files: tuple[FileChange, ...]) -> str:
    largest = max(files, key=lambda item: item.lines)
    path = json.dumps(largest.path, ensure_ascii=not largest.path.isprintable())
    if sum(item.lines > 0 for item in files) > 1:
        return f"Consider reviewing the change to {path} and its related tests together. Move independent changes into a follow-up."
    return f"Consider splitting the change to {path} by behavior. Keep each behavior with its tests."


def inspect(
    repo: Path,
    address: TeamRepoAddress,
    *,
    base: str | None = None,
    key: str | None = None,
    show_within: bool = False,
) -> list[str]:
    """Evaluate every applicable limit. Keep this signal separate from check results."""
    entry = hostfiles.repo_entry(repo, address) or {}
    applied = rules.load(repo, entry.get("platform"))
    limits = [(rule, limit) for rule in applied.applied if (limit := rule.change_size_limit) is not None]
    state = None
    if limits:
        held = checkrun.held_task(repo, address, key)
        state = held[0] if held else None
        if state:
            limits = [(rule, limit) for rule, limit in limits if rule.origin != state.task["key"]]
    if not limits:
        if show_within:
            return ["Change size has no applicable team rule.", *applied.problems]
        return []

    try:
        commit = (
            git("rev-parse", "--verify", "--end-of-options", f"{base}^{{commit}}", cwd=repo)
            if base is not None
            else analysis.candidate_base(repo, state, entry.get("default_branch"), allow_unchanged=True)
        )
        if commit is None:
            return ["Change size unavailable. Git has no comparison base. Use `tug checks size --base REF`."]
        size = measure(repo, commit)
    except GitError as error:
        return [f"Change size unavailable. {brief.one_line(error, 300)}"]

    added = size.added
    deleted = size.deleted
    total = added + deleted
    exceeded = [(rule, limit) for rule, limit in limits if total > limit]
    if not exceeded and not show_within:
        return []

    revision = teamcopy.read_state(repo)
    lines = [f"Change size against {commit[:12]} is {total} lines ({added} added, {deleted} deleted)."]
    if revision:
        lines.append(f"Team repo revision {revision['revision']}.")
    if size.binary_files:
        lines.append(f"Binary files outside the line count: {size.binary_files}.")
    for rule, limit in limits if show_within else exceeded:
        if total > limit:
            lines.append(f"Warning ({rule.id}). This change exceeds the limit of {limit} changed lines.")
        else:
            lines.append(f"Within the {rule.id} limit of {limit} changed lines.")
    if exceeded:
        lines.append(suggest_split(size.files))
    return lines
