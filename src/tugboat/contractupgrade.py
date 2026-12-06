"""Moving a team repo from contract version 1 to 2: `tug team upgrade`.

An older Tugboat stops at sync when it meets a version 2 profile, so the
order matters (docs/team-repo-contract-v2-draft.md, section 8):

1. Raise the minimum Tugboat in the version 1 profile to one that reads
   version 2. `tug team upgrade --raise-minimum` proposes it.
2. Wait until every teammate has updated. Each sync tells a teammate whose
   tool is too old.
3. Switch: `tug team upgrade` proposes the change of `tugboat.json`,
   `profile.json`, `permissions/protected-paths.json`, and
   `estate/estate.json` to their version 2 schema. No content changes.

Both steps are pull requests that a person merges. The switch is refused
while the profile still accepts a tool that cannot read version 2.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import NamedTuple

from tugboat import formats, profile, teamcopy, teampr
from tugboat.errors import DataError, TugError
from tugboat.gitrun import git
from tugboat.strict_json import parse_json, pretty_json
from tugboat.version import Version, installed_version, parse_version

# The first Tugboat that reads contract version 2.
READS_CONTRACT_2 = parse_version("0.53.0")
NOTHING = "Nothing was proposed."
# The JSON files whose schema number belongs to the contract version, with the name in their schema.
VERSIONED = (("tugboat.json", "team-repo"), ("permissions/protected-paths.json", "protected-paths"), ("estate/estate.json", "estate"))


class Switch(NamedTuple):
    title: str
    body: str
    changes: dict[str, bytes]
    lines: tuple[str, ...]  # what changes, one line per file


def _show(clone: Path, revision: str, path: str) -> str | None:
    """A file of the approved revision. None when it is not there."""
    if path not in git("ls-tree", "--name-only", revision, "--", path, cwd=clone).splitlines():
        return None
    return git("show", f"{revision}:{path}", cwd=clone) + "\n"


def _with_schema(text: str, kind: str) -> str:
    """The same file with its schema number moved from 1 to 2. Only that one value changes, so the pull request is easy to read."""
    pattern = re.compile(r'("schema"\s*:\s*)"tug\.' + re.escape(kind) + r'/1"')
    if len(pattern.findall(text)) == 1:
        return pattern.sub(rf'\1"tug.{kind}/2"', text)
    data = parse_json(text)
    if not isinstance(data, dict):
        raise DataError("is not a JSON object")
    return pretty_json({**data, "schema": f"tug.{kind}/2"})


def _minimum(approved: dict | None) -> Version | None:
    lowest = profile.minimum(approved)
    return None if lowest is None else parse_version(lowest)


def raise_minimum(clone: Path) -> dict:
    """The approved version 1 profile with a minimum that reads version 2: this tool's version. Raises TugError when there is nothing to raise."""
    if profile.contract(clone) >= 2:
        raise TugError(f"the team repo is already on contract version 2. {NOTHING}")
    approved = profile.approved(clone)
    if approved is None:
        raise TugError(f"the project has no profile yet, so no tool is held to a minimum. `tug team upgrade` can switch the team repo now. {NOTHING}")
    lowest = _minimum(approved)
    if lowest is not None and lowest >= READS_CONTRACT_2:
        raise TugError(f"the profile already needs tug {lowest} or newer, which reads contract version 2. `tug team upgrade` switches the team repo. {NOTHING}")
    return formats.validate_profile({**approved, "minimum_tool_version": str(installed_version())})


def switch(clone: Path) -> Switch:
    """The change that moves the approved revision to contract version 2. Raises TugError when it must wait."""
    if profile.contract(clone) >= 2:
        raise TugError(f"the team repo is already on contract version 2. {NOTHING}")
    approved = profile.approved(clone)
    lowest = _minimum(approved)
    if approved is not None and (lowest is None or lowest < READS_CONTRACT_2):
        raise TugError(
            f"the project profile still accepts tug {lowest}, which cannot read contract version 2: after the switch, its sync would stop. "
            f"First run `tug team upgrade --raise-minimum`, have the pull request merged, and wait until every teammate has updated. {NOTHING}"
        )
    revision = teamcopy.approved_revision(clone)
    changes: dict[str, bytes] = {}
    lines: list[str] = []
    for path, kind in VERSIONED:
        text = _show(clone, revision, path)
        if text is None:
            continue  # `tug team check` reports a missing file. The switch adds none.
        try:
            # The marker is written whole, in the one form that a proposal may give it.
            changes[path] = teampr.UPGRADED_MARKER if kind == "team-repo" else _with_schema(text, kind).encode("utf-8")
        except DataError as error:
            raise TugError(f"{path} on the team repo's main cannot be read ({error}). Repair it first, through a pull request. {NOTHING}") from error
        lines.append(f"{path}: \"tug.{kind}/1\" becomes \"tug.{kind}/2\"")
    if approved is not None:
        upgraded = {key: value for key, value in approved.items() if key != "minimum_tool_version"}
        upgraded.update(schema="tug.profile/2", minimum_versions={"tugboat": str(lowest)})
        changes[profile.FILE] = profile.to_bytes(upgraded)
        lines.append(f"{profile.FILE}: \"tug.profile/1\" becomes \"tug.profile/2\", and minimum_tool_version {lowest} becomes minimum_versions {json.dumps({'tugboat': str(lowest)})}")
    body = "\n".join(
        [
            "Moves the team repo from contract version 1 to version 2. No rule, note, permission, or other content changes.",
            "",
            *[f"- {line}" for line in lines],
            "",
            f"Merge it only when every teammate has tug {READS_CONTRACT_2} or newer. The profile already requires it, and each sync tells a teammate whose tool is older.",
            "",
            "After the merge, Tugboat writes version 2 records, and Piper can connect to this team repo. Records of version 1 stay valid.",
        ]
    )
    check(changes)
    return Switch("Move the team repo to contract version 2", body, changes, tuple(lines))


def check(changes: dict[str, bytes]) -> None:
    """Refuse a switch whose files would not pass the version 2 checks."""
    for path, kind in ((path, kind) for path, kind in (*VERSIONED, (profile.FILE, "profile")) if path in changes):
        data = parse_json(changes[path].decode("utf-8"))
        validate = {
            "team-repo": formats.validate_marker,
            "protected-paths": formats.validate_protected_paths,
            "estate": formats.validate_estate,
            "profile": formats.validate_profile,
        }[kind]
        try:
            checked = validate(data)
        except DataError as error:
            raise TugError(f"{path} would not be valid in version 2 ({error}). {NOTHING}") from error
        if checked["schema"] != f"tug.{kind}/2":
            raise TugError(f"{path} would not be on version 2. {NOTHING}")
