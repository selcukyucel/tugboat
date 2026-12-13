"""Local position in app onboarding. Saved steps are hints, never proof of readiness."""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path
from typing import NamedTuple

from tugboat import detect, observed, paths, teamcopy
from tugboat.address import TeamRepoAddress, parse_team_repo_address
from tugboat.errors import TugError
from tugboat.strict_json import canonical_json, pretty_json, read_json_file
from tugboat.version import installed_version

SCHEMA = "tug.onboarding-progress/1"


class Position(NamedTuple):
    step: str
    surface: str | None = None


def _identity(repo: Path, address: TeamRepoAddress) -> str:
    from tugboat.onboarding import _account

    remote = detect.remote_address(repo)
    context = [str(repo.resolve()), address.host, address.slug.lower(),
               [remote.host, remote.slug.lower()] if remote else None, (_account(address) or "").lower()]
    return hashlib.sha256(canonical_json(context).encode()).hexdigest()


def _path(repo: Path, address: TeamRepoAddress) -> Path:
    return paths.tug_home() / "onboarding" / "progress" / (_identity(repo, address) + ".json")


def load(repo: Path, address: TeamRepoAddress) -> Position | None:
    try:
        path = _path(repo, address)
        if path.is_symlink():
            return None
        data = read_json_file(path, max_bytes=2048)
    except (TugError, OSError):
        return None
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        return None
    step, surface = data.get("step"), data.get("surface")
    if step in ("roles", "choose", "later") and surface is None:
        return Position(step)
    if step in ("configure", "launch", "verify") and surface in observed.SURFACES:
        return Position(step, surface)
    return None


def save(repo: Path, address: TeamRepoAddress, step: str, surface: str | None = None) -> None:
    """A missing or unwritable preference must never interrupt repository setup."""
    try:
        path = _path(repo, address)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, temp = tempfile.mkstemp(dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(pretty_json({"schema": SCHEMA, "step": step, "surface": surface}))
            os.replace(temp, path)
        finally:
            Path(temp).unlink(missing_ok=True)
    except (TugError, OSError):
        print("Could not save onboarding progress. Run tug setup to continue manually.")


def evidence(repo: Path, surface: str) -> str | None:
    """Bind a session to this checkout, account, team revision and configured hooks."""
    from tugboat import codexhooks, settingsmerge

    state = teamcopy.read_state(repo)
    if not state:
        return None
    address = parse_team_repo_address(state["team_repo"])
    if surface == observed.CODEX:
        hooks = [codexhooks.installed(repo), codexhooks.full(repo)]
    else:
        hooks = sorted(settingsmerge.installed_hooks(repo))
    values = [_identity(repo, address), state["revision"], str(installed_version()), surface, hooks]
    return hashlib.sha256(canonical_json(values).encode()).hexdigest()
