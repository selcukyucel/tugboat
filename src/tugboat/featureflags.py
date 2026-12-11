"""Session review of sensitive paths that need an owned remote flag."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from tugboat import brief, globmatch, rules
from tugboat.gitrun import git
from tugboat.validate import require_bool, require_exact_fields, require_list, require_object, require_text, validate_relative_path

TITLE = "Remote feature flag evidence is missing"


def affected(repo: Path, platform: str | None, task: str, paths: tuple[str, ...]) -> list[dict[str, Any]]:
    checks = []
    for rule in rules.load(repo, platform).applied:
        if not rule.feature_flag_paths or rule.origin == task:
            continue
        matched = [path for path in paths if any(globmatch.matches(pattern, path) for pattern in rule.feature_flag_paths)]
        if matched:
            checks.append({"rule": rule.id, "mode": rule.mode, "paths": matched})
    return checks


def _shown_path(path: str) -> str:
    return json.dumps(path, ensure_ascii=not path.isprintable())


def describe(checks: list[dict[str, Any]]) -> list[str]:
    return [f"{check['rule']} ({check['mode']}): {_shown_path(path)}" for check in checks for path in check["paths"]]


def required_rules(checks: list[dict[str, Any]]) -> list[str]:
    return [check["rule"] for check in checks if check["mode"] == "required"]


def _covered(repo: Path, commit: str, evidence: object) -> set[str]:
    gates: dict[str, set[str]] = {}
    for index, raw in enumerate(require_list(evidence, "feature_flags", maximum=5000), 1):
        label = f"feature flag {index}"
        item = require_object(raw, label)
        require_exact_fields(item, required=frozenset({"paths", "name", "owner", "remote", "gate"}), label=label)
        require_text(item["name"], f"{label} name", 200)
        require_text(item["owner"], f"{label} owner", 100)
        remote = require_bool(item["remote"], f"{label} remote")
        gate = validate_relative_path(item["gate"], f"{label} gate")
        paths = require_list(item["paths"], f"{label} paths", minimum=1, maximum=5000)
        checked = {validate_relative_path(path, f"{label} path") for path in paths}
        if remote:
            gates.setdefault(gate, set()).update(checked)
    if not gates:
        return set()

    # Accept regular files from the reviewed commit, even when the gate itself did not change.
    listing = git("ls-tree", "-r", "-z", commit, cwd=repo)
    covered: set[str] = set()
    for row in listing.split("\0"):
        info, _, path = row.partition("\t")
        if path in gates and info.split(" ", 1)[0] in {"100644", "100755"}:
            covered.update(gates[path])
    return covered


def evaluate(repo: Path, commit: str, checks: list[dict[str, Any]], evidence: object) -> tuple[list[dict[str, Any]], list[str]]:
    """Return advisory findings and required rule violations for this review."""
    if not checks:
        return [], []
    covered = _covered(repo, commit, evidence)
    findings = []
    blockers = []
    for check in checks:
        missing = [path for path in check["paths"] if path not in covered]
        if not missing:
            continue
        paths = ", ".join(brief.one_line(_shown_path(path), 110) for path in missing[:3])
        if len(missing) > 3:
            paths += f" and {len(missing) - 3} more"
        if check["mode"] == "required":
            blockers.append(f"{check['rule']} needs evidence for {paths}")
        else:
            findings.append({
                "severity": "low", "title": TITLE, "path": missing[0], "line": None, "rule": check["rule"],
                "detail": f"The review did not verify a remote flag with a named owner for {paths}.",
            })
    return findings, blockers
