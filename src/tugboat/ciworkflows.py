"""The optional CI checks: the workflow files `tug init` puts into an app repo.

The secret scan, dependency verification, and guardrail pack each have a caller. Each check
itself is a reusable workflow in the team repo, such as
`.github/workflows/secret-scan.yml`. An app repo gets a short workflow that
calls it for every pull request.

These are the files Tugboat writes into an app repo that Git is meant to
see: a workflow runs only when it is committed. Tugboat writes the file and
never commits it. A person commits it, through the app repo's own review.

A file is written when the project's profile selects its feature, and
removed when the profile no longer does. It is removed only while it is
still exactly what Tugboat wrote. A file somebody changed is left alone.
"""

from __future__ import annotations

from pathlib import Path
from typing import NamedTuple

from tugboat import sync
from tugboat.address import TeamRepoAddress
from tugboat.gitrun import GitError, git

SECRET_SCAN = "secret-scan"
DEPENDENCY_VERIFICATION = "dependency-verification"
GUARDRAIL_PACK = "guardrail-pack"
ABSENT, OURS, CHANGED = "absent", "ours", "changed"


class Feature(NamedTuple):
    key: str
    label: str  # how the messages name it
    caller: str  # the file in an app repo
    reusable: str  # the file in the team repo
    job: str
    reads_team_repo: bool  # it gets the team repo's name and, when a person saved one, a token to read it


FEATURES = {
    SECRET_SCAN: Feature(SECRET_SCAN, "CI secret scan", ".github/workflows/tugboat-secret-scan.yml", ".github/workflows/secret-scan.yml", "secret-scan", False),
    DEPENDENCY_VERIFICATION: Feature(
        DEPENDENCY_VERIFICATION, "CI dependency verification", ".github/workflows/tugboat-dependency-verification.yml",
        ".github/workflows/dependency-verification.yml", "dependency-verification", True,
    ),
    GUARDRAIL_PACK: Feature(
        GUARDRAIL_PACK, "CI guardrail pack", ".github/workflows/tugboat-guardrail-pack.yml",
        ".github/workflows/guardrail-pack.yml", "guardrail-pack", True,
    ),
}
CALLER = FEATURES[SECRET_SCAN].caller
REUSABLE = FEATURES[SECRET_SCAN].reusable


class Change(NamedTuple):
    action: str  # "wrote", "removed", "kept", "none"
    lines: tuple[str, ...]  # what to tell the developer


def caller_text(address: TeamRepoAddress, key: str = SECRET_SCAN) -> str:
    """The workflow an app repo gets. It only calls the check in the team repo."""
    feature = FEATURES[key]
    if not feature.reads_team_repo:
        return f"""# Tugboat wrote this file with `tug init`, because the project uses the CI secret scan.
# It calls the scan that lives in the team repo. A person commits it through this repo's own review.
# Do not edit it. `tug init` removes it when the project deselects the scan, and only while it is exactly as written.
name: Tugboat secret scan

on:
  pull_request:

permissions:
  contents: read

jobs:
  {feature.job}:
    uses: {address.owner}/{address.name}/{feature.reusable}@{sync.BRANCH}
"""
    name, data, unavailable = {
        DEPENDENCY_VERIFICATION: ("dependency verification", "tech radar", "the radar is not read"),
        GUARDRAIL_PACK: ("guardrail pack", "engineering rules", "the rules are not read"),
    }[key]
    return f"""# Tugboat wrote this file with `tug init`, because the project uses the CI {name}.
# It calls the check that lives in the team repo. A person commits it through this repo's own review.
# Do not edit it. `tug init` removes it when the project deselects the check, and only while it is exactly as written.
# The check reads the team's {data} when this repo, or its organisation, has the secret TEAM_REPO_TOKEN:
# a fine-grained token with read access to the contents of {address.slug} only. Without it, {unavailable}.
name: Tugboat {name}

on:
  pull_request:

permissions:
  contents: read

jobs:
  {feature.job}:
    uses: {address.owner}/{address.name}/{feature.reusable}@{sync.BRANCH}
    with:
      team_repo: {address.owner}/{address.name}
    secrets:
      TEAM_REPO_TOKEN: ${{{{ secrets.TEAM_REPO_TOKEN }}}}
"""


def state(repo: Path, address: TeamRepoAddress, key: str = SECRET_SCAN) -> str:
    """Whether the caller workflow is absent, is exactly what Tugboat writes, or was changed by someone."""
    file = repo / FEATURES[key].caller
    if not file.exists() and not file.is_symlink():
        return ABSENT
    try:
        same = not file.is_symlink() and file.read_text(encoding="utf-8") == caller_text(address, key)
    except (OSError, UnicodeDecodeError):
        same = False
    return OURS if same else CHANGED


def is_committed(repo: Path, key: str = SECRET_SCAN) -> bool:
    """True when the caller workflow is in the commit the repo is on."""
    try:
        return bool(git("ls-tree", "--name-only", "HEAD", "--", FEATURES[key].caller, cwd=repo))
    except GitError:
        return False


def reusable_present(clone: Path, key: str = SECRET_SCAN) -> bool:
    """True when the team repo's approved revision has the check the caller needs."""
    try:
        return bool(git("ls-tree", "--name-only", f"refs/remotes/origin/{sync.BRANCH}", "--", FEATURES[key].reusable, cwd=clone))
    except GitError:
        return False


def apply(repo: Path, address: TeamRepoAddress, wanted: bool, *, team_has_scan: bool = True, key: str = SECRET_SCAN) -> Change:
    """Bring one caller workflow in line with the profile. Nothing is committed."""
    feature = FEATURES[key]
    found = state(repo, address, key)
    file = repo / feature.caller
    label, caller = feature.label, feature.caller
    if wanted:
        notes = []
        if not team_has_scan:
            notes.append(
                f"The team repo {address.slug} has no {feature.reusable} yet, so the check would fail. "
                "A person adds that file there: it is in the starter layout of `tug team new`."
            )
        notes.append(
            f"If {address.slug} is a private repo, a person must let this repo call its workflows: "
            "in the team repo on GitHub, Settings, Actions, General, Access."
        )
        if feature.reads_team_repo:
            data = "tech radar" if key == DEPENDENCY_VERIFICATION else "engineering rules"
            part = "radar" if key == DEPENDENCY_VERIFICATION else "team policy"
            notes.append(
                f"To read the team's {data}, the check needs the secret TEAM_REPO_TOKEN in this repo or its organisation: "
                f"a fine-grained token with read access to the contents of {address.slug} only. Without it, the {part} part is not tested."
            )
        if found == CHANGED:
            return Change("kept", (f"{label}: {caller} is there and is not what Tugboat writes, so it was left alone.", *notes))
        if found == OURS:
            if is_committed(repo, key):
                return Change("none", (f"{label}: {caller} is in place.",))
            return Change("none", (f"{label}: {caller} is written and not committed yet. It runs only once it is committed.", *notes))
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(caller_text(address, key), encoding="utf-8")
        return Change(
            "wrote",
            (
                f"{label}: wrote {caller}. It calls the {'scan' if key == SECRET_SCAN else 'check'} in the team repo for every pull request.",
                "Git sees this file, on purpose: a workflow runs only when it is committed. Tugboat does not commit it. "
                "Commit it through this repo's own review, with whoever owns its CI.",
                *notes,
            ),
        )
    if found == ABSENT:
        return Change("none", ())
    if found == CHANGED:
        return Change("kept", (f"{label}: the project does not use it, and {caller} is still there. It is not what Tugboat writes, so it was left alone.",))
    committed = is_committed(repo, key)
    file.unlink()
    for folder in (file.parent, file.parent.parent):
        if folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()
    extra = " Git shows the removal. Commit it through this repo's own review." if committed else ""
    return Change("removed", (f"{label}: the project does not use it any more, so {caller} was removed.{extra}",))


def apply_all(repo: Path, address: TeamRepoAddress, features: list[str], clone: Path) -> list[str]:
    """Bring every caller workflow in line with the profile, and say what changed. Nothing is committed."""
    lines: list[str] = []
    for key in FEATURES:
        wanted = key in features
        change = apply(repo, address, wanted, team_has_scan=not wanted or reusable_present(clone, key), key=key)
        new = [line for line in change.lines if line not in lines]  # a note two checks share is said once
        if new:
            lines += ["", *new] if lines else new
    return lines


def unfinished(repo: Path, address: TeamRepoAddress, features: list[str]) -> list[str]:
    """What the sync report says when the caller workflows and the profile disagree. Sync changes no tracked file."""
    steps = []
    for key, feature in FEATURES.items():
        found = state(repo, address, key)
        label = feature.label.removeprefix("CI ")
        if key in features:
            if found == ABSENT:
                steps.append(f"the project uses the CI {label}, and this repo has no {feature.caller}. `tug init`, run in this repo in a terminal, writes it")
            elif found == OURS and not is_committed(repo, key):
                steps.append(f"{feature.caller} is written and not committed. The CI {label} runs only once it is committed")
        elif found == OURS:
            steps.append(f"the project does not use the CI {label} any more, and this repo still has {feature.caller}. `tug init`, run in this repo in a terminal, removes it")
    return steps
