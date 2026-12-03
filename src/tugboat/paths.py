"""Where Tugboat keeps its own files on a machine."""

from __future__ import annotations

import os
from pathlib import Path

from tugboat.address import TeamRepoAddress


def tug_home() -> Path:
    """The one folder Tugboat owns on this machine. TUG_HOME moves it, for tests."""
    override = os.environ.get("TUG_HOME")
    return Path(override) if override else Path.home() / ".tugboat"


def team_repo_clone(address: TeamRepoAddress) -> Path:
    """The fixed local path of the clone of one team repo."""
    return tug_home() / "team-repos" / address.host / address.owner / address.name


def _sync_file(address: TeamRepoAddress, suffix: str) -> Path:
    # Kept in a tree of their own, so a state file can never sit where a clone would go.
    return tug_home() / "sync-state" / address.host / address.owner / (address.name + suffix)


def records_worktree(address: TeamRepoAddress) -> Path:
    """The team repo's `records` branch, checked out beside its clone. Task records are written and read here."""
    return tug_home() / "records" / address.host / address.owner / address.name


def records_lock_file(address: TeamRepoAddress) -> Path:
    # Its own lock, so that a record is never kept waiting by a slow fetch of the team repo.
    return _sync_file(address, ".records.lock")


def signing_check_file(address: TeamRepoAddress) -> Path:
    """What the last `tug signing check` saw in GitHub, for the setup check, which reaches no network."""
    return _sync_file(address, ".signing.json")


def record_signatures_file(address: TeamRepoAddress) -> Path:
    """What was found for each commit of the `records` branch, so that a signature is checked once."""
    return _sync_file(address, ".record-signatures.json")


def sync_state_file(address: TeamRepoAddress) -> Path:
    return _sync_file(address, ".json")


def sync_lock_file(address: TeamRepoAddress) -> Path:
    return _sync_file(address, ".lock")


def pending_profile_file(address: TeamRepoAddress) -> Path:
    """A profile change this machine proposed for one team repo and that is not merged yet."""
    return tug_home() / "pending" / address.host / address.owner / (address.name + ".profile.json")


def release_check_file() -> Path:
    """What this machine last learned about the tool's own releases."""
    return tug_home() / "release-check.json"


def app_repos_file() -> Path:
    """The list of the app repos Tugboat set up on this machine."""
    return tug_home() / "app-repos.json"


def stories_file(address: TeamRepoAddress) -> Path:
    """The developer's assigned stories, as the agent last read them from the tracker. On this machine only."""
    return tug_home() / "stories" / address.host / address.owner / (address.name + ".json")


def kept_folder() -> Path:
    """Where `tug remove` puts the drafts and the unpublished task records a developer chose to keep."""
    return tug_home() / "kept"
