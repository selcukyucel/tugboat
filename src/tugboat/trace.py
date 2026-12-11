"""Check story references without storing commit messages or pull request bodies."""

from __future__ import annotations

import re
from pathlib import Path

from tugboat import analysis, changelog, detect, hostfiles, pullrequest
from tugboat.address import TeamRepoAddress
from tugboat.errors import DataError, TugError
from tugboat.gitrun import GitError, git
from tugboat.taskstate import TaskState
from tugboat.validate import require_exact_fields, require_object

MAX_COMMITS = 200
_LOCAL = re.compile(r"(?<![\w./#-])#([1-9][0-9]{0,8})(?!\w)")
_BRANCH = re.compile(r"(?:^|/)(?:issue[-/]|#)([1-9][0-9]{0,8})(?=$|[-/])", re.I)
_JIRA = re.compile(r"(?<!\w)[A-Z][A-Z0-9_]{1,19}-[1-9][0-9]{0,8}(?!\w)", re.I | re.ASCII)


def references(text: str, tracker: str, remote: TeamRepoAddress, *, branch: bool = False) -> set[str]:
    """Only local shorthand inherits the app repo. A pull request number is not an issue reference."""
    if tracker == "github-projects":
        title, separator, rest = text.partition("\n")
        text = changelog._SQUASH.sub("", changelog._MERGE.sub("", title)) + separator + rest
        text = re.sub(r"\b(?:PR|pull request)\s+#[0-9]+\b", "", text, flags=re.I)
        refs = set(changelog._references(text, "github-projects", remote))
        refs.update(f"{remote.slug}#{n}" for n in _LOCAL.findall(text))
        if branch:
            refs.update(f"{remote.slug}#{n}" for n in _BRANCH.findall(text))
    else:
        refs = {match.upper() for match in _JIRA.findall(text)}
    return {ref.casefold() for ref in refs}


def check(text: str, key: str, remote: TeamRepoAddress, *, branch: bool = False) -> str:
    refs = references(text, "github-projects" if "#" in key else "jira", remote, branch=branch)
    if key.casefold() in refs:
        return "matches"
    return "different story reference" if refs else "missing reference"


def review(repo: Path, address: TeamRepoAddress, state: TaskState, body: object = None) -> str:
    remote = detect.remote_address(repo)
    if remote is None:
        raise TugError("the app repository address is unknown")
    key = state.task["key"]
    lines = [f"Story references for {key} in {remote.slug} (advisory)"]
    head = git("rev-parse", "HEAD", cwd=repo)
    branch = git("branch", "--show-current", cwd=repo)
    if branch:
        lines.append("Branch: " + check(branch, key, remote, branch=True))
        if state.branch and state.branch != branch:
            lines.append("Warning: the current branch differs from the last task record.")
    else:
        lines.append("Branch: unverified (detached HEAD)")
    entry = hostfiles.repo_entry(repo, address)
    base = analysis.candidate_base(repo, state, (entry or {}).get("default_branch"), allow_unchanged=True)
    if base is None:
        lines.append("Commits: unverified (no comparison base)")
    else:
        try:
            log = git("log", "--no-show-signature", "--format=%H%x00%B", "-z", f"--max-count={MAX_COMMITS + 1}", f"{base}..{head}", cwd=repo)
        except GitError:
            lines.append("Commits: unverified (Git could not read the history)")
        else:
            parts = log.rstrip("\0").split("\0") if log else []
            entries = list(zip(parts[::2], parts[1::2]))
            if not entries:
                lines.append("Commits: none since the comparison base")
            for sha, message in entries[:MAX_COMMITS]:
                lines.append(f"Commit {sha[:12]}: " + check(message.strip(), key, remote))
            if len(entries) > MAX_COMMITS:
                lines.append(f"Older commits unverified. Only the newest {MAX_COMMITS} were checked.")
    report = pullrequest.latest(state)
    if report is None:
        if body is not None:
            raise DataError("record the pull request before supplying its body")
        lines.append("Pull request: unverified (no recorded pull request)")
    else:
        pr = report["pull_request"]
        text = pr["title"] or ""
        evidence = "title only"
        if body is not None:
            supplied = require_object(body, "pull request")
            require_exact_fields(supplied, required=frozenset({"url", "head_sha", "body"}), label="pull request")
            if supplied["url"] != pr["url"] or supplied["head_sha"] != report["commit"] or not isinstance(supplied["body"], str):
                raise DataError("the body must be text for the recorded pull request URL and head commit")
            text += "\n" + supplied["body"]
            evidence = "title and body"
        lines.append(f"Pull request #{pr['number']} ({evidence}): " + check(text, key, remote))
        if pr["head_branch"]:
            lines.append("Pull request branch: " + check(pr["head_branch"], key, remote, branch=True))
        if report["commit"] != head:
            lines.append("Warning: the recorded pull request head differs from this checkout.")
    return "\n".join(lines)
