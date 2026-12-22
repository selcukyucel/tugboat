"""An app repo, and the one local folder Tugboat owns inside it.

Everything Tugboat writes for itself in an app repo goes under `.tugboat/`.
The manifest, project inputs and configuration lock can be tracked. Keep generated state local.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

from tugboat.errors import DataError, TugError
from tugboat.gitrun import GitError, git

LOCAL_FOLDER = ".tugboat"
CONFIG = f"{LOCAL_FOLDER}/config.yaml"
PROJECT = f"{LOCAL_FOLDER}/project"
LOCK = f"{LOCAL_FOLDER}/tugboat.lock"
INPUTS = (Path(CONFIG).name, Path(PROJECT).name, Path(LOCK).name)
LOCAL_EXCLUDES = (f"/{LOCAL_FOLDER}/*", f"!/{CONFIG}", f"!/{PROJECT}/", f"!/{LOCK}")
_BLOCK_START = "# >>> tugboat: files Tugboat generates. Edit nothing between these lines."
_BLOCK_END = "# <<< tugboat"


def find_app_repo(start: str | os.PathLike[str]) -> Path:
    """The top folder of the Git repo that holds `start`."""
    folder = Path(start).resolve()
    if not folder.is_dir():
        raise TugError(f"{folder} is not a folder")
    try:
        top = Path(git("rev-parse", "--show-toplevel", cwd=folder))
    except GitError as error:
        raise TugError(f"{folder} is not inside a Git repo") from error
    if (top / "tugboat.json").exists():
        raise TugError(f"{top} is a team repo, not an app repo. Nothing was written into it.")
    return top


def local_folder(repo: Path) -> Path:
    return repo / LOCAL_FOLDER


def trust_file(repo: Path) -> Path:
    """The Git common directory belongs to the checkout owner, outside branch control."""
    common = repo / ".git"
    if common.is_file():
        common = repo / git("rev-parse", "--git-common-dir", cwd=repo)
    return common / "tugboat-trust.json"


def worktree_git(repo: Path) -> Path:
    folder = repo / ".git"
    if folder.is_file():
        return Path(git("rev-parse", "--absolute-git-dir", cwd=repo))
    return folder


def enrollment(repo: Path) -> Path:
    return worktree_git(repo) / "tugboat-enrollment.json"


def lock_required(repo: Path) -> bool:
    if os.path.lexists(repo / LOCK) or os.path.lexists(enrollment(repo)):
        return True
    if os.path.lexists(worktree_git(repo) / "tugboat-migration.json"):
        return True
    if not os.path.lexists(trust_file(repo)):
        return False
    # Pre-provisioned trust is not consent to switch an existing Team installation.
    # A branch cannot supply the legacy setup record that grants this exception.
    from tugboat import teamcopy

    state = local_folder(repo) / teamcopy.STATE_FILE
    if (os.path.lexists(repo / CONFIG) or state.parent.is_symlink() or state.is_symlink()
            or not teamcopy.read_state(repo)):
        return True
    try:
        return bool(git("ls-files", "--", state.relative_to(repo).as_posix(), cwd=repo))
    except GitError:
        return True


def has_layered_config(repo: Path) -> bool:
    folder = local_folder(repo)
    manifest = repo / CONFIG
    return folder.is_symlink() or manifest.is_symlink() or manifest.exists() or lock_required(repo)


def require_legacy_action(repo: Path) -> None:
    """A layered manifest invalidates legacy approvals even if the last sync failed."""
    if has_layered_config(repo):
        raise DataError(f"{CONFIG}: layered configuration has no active installation for this legacy action. "
                        "Stop this action. Do not use the previous Team files.")


def _exclude_file(repo: Path) -> Path:
    # Asked from Git, because in a worktree the file is not under <repo>/.git.
    path = Path(git("rev-parse", "--git-path", "info/exclude", cwd=repo))
    return path if path.is_absolute() else repo / path


def _markers(repo: Path) -> tuple[str, str]:
    # Linked worktrees share info/exclude. Give each checkout its own block.
    if (repo / ".git").is_file():
        suffix = " " + hashlib.sha256(os.fsencode(repo.resolve())).hexdigest()[:20]
        return _BLOCK_START + suffix, _BLOCK_END + suffix
    return _BLOCK_START, _BLOCK_END


def excluded_patterns(repo: Path) -> list[str]:
    """The patterns in Tugboat's block of the local exclude file."""
    opening, closing = _markers(repo)
    try:
        lines = _exclude_file(repo).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    if opening not in lines:
        return []
    start = lines.index(opening)
    end = lines.index(closing, start) if closing in lines[start:] else len(lines)
    return [line for line in lines[start + 1 : end] if line.strip()]


def set_excluded_patterns(repo: Path, patterns: list[str]) -> bool:
    """Make Tugboat's block hold exactly these patterns. Every other line stays. Return True when the file changed."""
    file = _exclude_file(repo)
    try:
        before = file.read_text(encoding="utf-8")
    except OSError:
        before = ""
    after = render_excludes(repo, before, patterns)
    if after == before:
        return False
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(after, encoding="utf-8")
    return True


def render_excludes(repo: Path, before: str, patterns: list[str]) -> str:
    """Plan the checkout's exclude block without changing the shared file."""
    opening, closing = _markers(repo)
    lines = before.splitlines()
    if opening in lines:
        start = lines.index(opening)
        end = lines.index(closing, start) + 1 if closing in lines[start:] else len(lines)
        if patterns and lines[start:end] == [opening, *patterns, closing]:
            return before
        del lines[start:end]
    while lines and not lines[-1].strip():
        lines.pop()
    if patterns:
        lines.extend(([""] if lines else []) + [opening, *patterns, closing])
    return "\n".join(lines) + ("\n" if lines else "")


def ensure_excluded(repo: Path, pattern: str) -> bool:
    """Add one pattern to Tugboat's block if it is not there."""
    current = excluded_patterns(repo)
    if pattern in current:
        return False
    return set_excluded_patterns(repo, [*current, pattern])


def exclude_local_state(repo: Path) -> bool:
    """Upgrade the old whole-folder exclusion without dropping host patterns."""
    current = excluded_patterns(repo)
    other = [line for line in current if line != "/.tugboat/" and line not in LOCAL_EXCLUDES]
    return set_excluded_patterns(repo, [*LOCAL_EXCLUDES, *other])
