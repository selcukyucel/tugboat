"""Validate the security review inside a signed host receipt."""

from __future__ import annotations

from typing import NamedTuple

from tugboat import records, secretscan
from tugboat.errors import DataError
from tugboat.validate import (require_choice, require_exact_fields, require_int, require_list, require_object,
                              require_text, require_unique, validate_relative_path)

ROLE = "security-reviewer"


class Result(NamedTuple):
    status: str
    findings: tuple[dict, ...]
    lines: tuple[str, ...]


def _fields(raw, names, label):
    item = require_object(raw, label)
    require_exact_fields(item, required=frozenset(names), label=label)
    return item


def _texts(raw, label, maximum, length):
    return require_unique([require_text(text, label, length)
                           for text in require_list(raw, label, maximum=maximum)], label)


def _finding(raw, inspected, rules):
    item = _fields(raw, {"severity", "title", "detail", "path", "line", "rule", "evidence"}, "security finding")
    path = validate_relative_path(item["path"], "security finding path")
    rule = require_text(item["rule"], "security finding rule", 350)
    if path not in inspected or rule not in rules:
        raise DataError("The security finding must reference an inspected path and a reviewed rule.")
    return {
        "severity": require_choice(item["severity"], "security severity", records.SEVERITIES),
        "title": require_text(item["title"], "security title", 200),
        "detail": require_text(item["detail"], "security detail", 2000),
        "path": path, "rule": rule,
        "line": None if item["line"] is None else require_int(item["line"], "security line", minimum=1, maximum=10_000_000),
        "evidence": require_text(item["evidence"], "security evidence", 1000),
    }


def missing():
    return Result(records.BLOCKED, (), ("Security review: blocked. Obtain a signed security result for this candidate.",))


def evaluate(run, scope):
    """Keep adverse findings even if the rest of the run has gaps."""
    if "result" not in run:
        return missing()
    data = _fields(run["result"], {"status", "inspected", "rules", "evidence", "findings", "limitations"}, "security result")
    if any(not text.isprintable() or secretscan.find(text) or secretscan.looks_like_transcript(text)
           for text in records.text_values(data)):
        raise DataError("Unsafe security review text. Remove secrets and transcripts before signing.")
    status = require_choice(data["status"], "security status", records.RESULT_STATUSES)
    inspected = require_unique([validate_relative_path(path, "inspected path")
                                for path in require_list(data["inspected"], "inspected paths", maximum=5000)], "inspected paths")
    rules = _texts(data["rules"], "reviewed rules", 500, 350)
    limitations = _texts(data["limitations"], "security limitations", 100, 1000)
    if set(inspected) - set(scope["paths"]):
        raise DataError("The security review names a path outside the candidate diff.")
    findings = tuple(_finding(item, inspected, rules) for item in require_list(data["findings"], "security findings", maximum=200))
    if status == records.FAILED and not findings:
        raise DataError("A failed security review must describe the finding.")
    if status in {records.BLOCKED, records.UNTESTED} and not limitations:
        raise DataError("A blocked or untested security review must explain its limitations.")

    checks = scope["checks"]
    evidence = []
    for raw in require_list(data["evidence"], "security check evidence", maximum=100):
        item = _fields(raw, {"report", "check", "observation"}, "security check evidence")
        report = require_text(item["report"], "check report", 100)
        name = require_text(item["check"], "check name", 60)
        observation = require_text(item["observation"], "check observation", 1000)
        if report not in checks or name not in checks[report]:
            raise DataError("Security evidence must reference a named check in a current check report.")
        outcome = checks[report][name]
        evidence.append(f"Evidence {report} / {name} ({outcome}): {observation}")
        if outcome != records.PASSED:
            limitations.append(f"Check {name} did not pass.")
    if not evidence:
        limitations.append("No check evidence. Request the relevant checks through tug checks run.")
    if not scope["paths"]:
        limitations.append("The diff scope is unknown.")
    if not rules:
        limitations.append("No security rules were reviewed.")
    for path in sorted(set(scope["paths"]) - set(inspected)):
        limitations.append(f"Path not inspected: {path!r}")
    for rule in sorted(set(scope["rules"]) - set(rules)):
        limitations.append(f"Rule not reviewed: {rule}")
    if findings:
        status = records.FAILED
    elif limitations and status == records.PASSED:
        status = records.UNTESTED
    lines = [
        f"Security review: {status}.",
        f"Security invocation {run['invocation']} from {run['started']} to {run['finished']}.",
        "Reviewed rules: " + (", ".join(rules) or "none"),
        "Inspected paths: " + (", ".join(inspected) or "none"),
        *evidence, *(f"Limitation: {reason}" for reason in limitations),
    ]
    return Result(status, findings, tuple(lines))
