"""Deterministic pull request checks and the app's native test command."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, NamedTuple

from tugboat import brief, changesize, checkrun, checksprofile, formats, globmatch, profile, records, reportpage, rules, secretscan
from tugboat.errors import DataError
from tugboat.gitrun import GitError, git
from tugboat.strict_json import read_json_file

# CI treats other nonzero exits, including failure to install the CLI, as untested.
REQUIRED_RULE_FAILED = 4


class Result(NamedTuple):
    check: str
    status: str
    detail: str
    required: bool = False


def test_profile(repo: Path) -> tuple[dict[str, Any] | None, str | None]:
    try:
        build = checksprofile.load(repo)
    except DataError as error:
        return None, str(error)
    if build is None:
        return None, f"The app repo has no {checksprofile.FILE}."
    return build, None


def set_test_outputs(build: dict[str, Any]) -> None:
    if output := os.environ.get("GITHUB_OUTPUT"):
        with open(output, "a", encoding="utf-8") as handle:
            handle.write(f"platform={build['platform']}\n")
            if build["platform"] == "android":
                handle.write(f"jdk={build['android']['jdk']}\n")


def run_tests(repo: Path) -> list[Result]:
    build, problem = test_profile(repo)
    if build is None:
        return [Result("Project tests", records.UNTESTED, problem or "No test profile.")]
    outcomes = checkrun.run(repo, build, "ci-guardrail-tests", only=("test",), say=lambda _: None)
    if not outcomes:
        return [Result("Project tests", records.UNTESTED, "No test command is configured.")]
    (test,) = outcomes
    return [Result("Project tests", test.status, test.summary or "The configured test command ran.")]


def _policy_unavailable(reason: str) -> list[Result]:
    return [Result(check, records.UNTESTED, reason) for check in ("Engineering rules", "Change size")]


def _changed_paths(repo: Path, base: str, head: str) -> tuple[str, ...]:
    raw = git("diff", "--no-ext-diff", "--no-textconv", "--name-only", "--diff-filter=A", "--find-renames", "-z", base, head, "--", cwd=repo)
    return tuple(path for path in raw.split("\0") if path)


def _check_paths(rule: rules.Rule, paths: tuple[str, ...]) -> Result:
    forbidden = [path for path in paths if any(globmatch.matches(pattern, path) for pattern in rule.forbidden_added_paths)]
    if not forbidden:
        return Result(rule.id, records.PASSED, "No new file matches a forbidden path.")
    examples = ", ".join(json.dumps(path, ensure_ascii=not path.isprintable()) for path in forbidden[:5])
    if len(forbidden) > 5:
        examples += f" and {len(forbidden) - 5} more"
    return Result(rule.id, records.FAILED, f"New files match forbidden paths: {examples}.", rule.mode == "required")


def _check_size(rule_id: str, size: changesize.Size, limit: int) -> Result:
    detail = f"{size.lines} changed lines ({size.added} added, {size.deleted} deleted). Limit {limit}."
    if size.binary_files:
        detail += f" Binary files outside the line count: {size.binary_files}."
    if size.lines > limit:
        detail += f" {changesize.suggest_split(size.files)}"
        return Result(f"{rule_id} change size", records.FAILED, detail)
    return Result(f"{rule_id} change size", records.PASSED, detail)


def policy(repo: Path, team: Path | None, app: str, base: str) -> tuple[str | None, list[Result]]:
    """Apply static rules from the team's checkout to the committed app change."""
    if team is None:
        return None, _policy_unavailable("The approved team repo was not checked out.")
    try:
        profile_file = team / "profile.json"
        if profile_file.is_symlink() or (team / "policies").is_symlink():
            raise DataError("the team profile and policies must be inside the team checkout")
        configured = formats.validate_profile(read_json_file(profile_file))
        entry = profile.find_repo(configured, app)
        platform = entry["platform"] if entry else None
        applied = rules.load_team(team, platform)
        revision = git("rev-parse", "HEAD", cwd=team)
    except (DataError, GitError, OSError) as error:
        return None, _policy_unavailable(f"The team policy could not be read. {error}")

    results = [Result("Engineering rules", records.UNTESTED, problem) for problem in applied.problems]
    path_rules = [rule for rule in applied.applied if rule.forbidden_added_paths]
    size_rules = [(rule.id, limit) for rule in applied.applied if (limit := rule.change_size_limit) is not None]
    for rule in applied.applied:
        if not rule.forbidden_added_paths and rule.change_size_limit is None:
            results.append(Result(rule.id, records.UNTESTED, "This rule needs a reviewer to apply it."))
    if not applied.applied:
        results.append(Result("Engineering rules", records.UNTESTED, "No adopted rules apply to this repo."))
    if not size_rules:
        results.append(Result("Change size", records.UNTESTED, "No adopted change-size limit applies to this repo."))
    if not path_rules and not size_rules:
        return revision, results

    try:
        base_commit = git("rev-parse", "--verify", "--end-of-options", f"{base}^{{commit}}", cwd=repo)
        head = git("rev-parse", "HEAD", cwd=repo)
        comparison = git("merge-base", base_commit, head, cwd=repo)
    except GitError as error:
        reason = f"The comparison base could not be read. {error}"
        results.extend(Result(rule.id, records.UNTESTED, reason) for rule in path_rules)
        results.extend(Result(f"{rule_id} change size", records.UNTESTED, reason) for rule_id, _ in size_rules)
        return revision, results
    if path_rules:
        try:
            paths = _changed_paths(repo, comparison, head)
            results.extend(_check_paths(rule, paths) for rule in path_rules)
        except GitError as error:
            results.extend(Result(rule.id, records.UNTESTED, str(error)) for rule in path_rules)
    if size_rules:
        try:
            size = changesize.measure(repo, comparison, head=head)
            results.extend(_check_size(rule_id, size, limit) for rule_id, limit in size_rules)
        except GitError as error:
            results.extend(Result(f"{rule_id} change size", records.UNTESTED, str(error)) for rule_id, _ in size_rules)
    return revision, results


def report(title: str, results: list[Result], *, revision: str | None = None, github: bool = False) -> None:
    lines = [f"Team repo revision {revision}."] if revision else []
    for item in results:
        detail = brief.one_line(item.detail, 1000)
        if secretscan.find(detail):
            detail = "The detail is withheld because it contains text that looks like a secret."
        advisory = " (advisory)" if item.status == records.FAILED and not item.required else ""
        line = f"{item.check}: {item.status}{advisory}. {detail}"
        lines.append(line)
        if github and item.status != records.PASSED:
            level = "error" if item.required and item.status == records.FAILED else "warning"
            print(f"::{level}::{line.replace('%', '%25')}")
    print("\n".join(lines))
    if github and (summary := os.environ.get("GITHUB_STEP_SUMMARY")):
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(f"## {title}\n\n")
            handle.writelines(f"- {reportpage.markdown_text(line, one_line=True)}\n" for line in lines)
