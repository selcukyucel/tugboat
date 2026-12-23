"""Remember incomplete syncs independently of the last installed files."""
from pathlib import Path

from tugboat import apprepo
from tugboat.errors import DataError
from tugboat.strict_json import pretty_json, read_json_file


def path(repo: Path) -> Path:
    return apprepo.worktree_git(repo) / "tugboat-sync-incomplete.json"


def begin(repo: Path, source: str) -> None:
    # Use the installer's atomic writer. Never follow an existing marker link.
    from tugboat.layersync import _replace
    _replace(path(repo), pretty_json({"source": source, "reason": "The latest sync did not complete."}).encode(), 0o600)


def fail(repo: Path, reason: str) -> None:
    from tugboat.layersync import _replace
    previous = problem(repo)
    if previous:
        previous["reason"] = reason
        _replace(path(repo), pretty_json(previous).encode(), 0o600)


def finish(repo: Path) -> None:
    path(repo).unlink(missing_ok=True)


def problem(repo: Path) -> dict | None:
    marker = path(repo)
    if marker.is_symlink():
        raise DataError(f"Unsafe sync record: {marker}. Run tug sync.")
    if not marker.exists():
        return None
    data = read_json_file(marker)
    if not isinstance(data, dict) or set(data) != {"source", "reason"} or any(not isinstance(v, str) for v in data.values()):
        raise DataError(f"Invalid sync record: {marker}. Run tug sync.")
    return data
