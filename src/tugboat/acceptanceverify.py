"""Evaluate a verifier's signed observations separately from the author's report."""

from __future__ import annotations

import re
from typing import NamedTuple

from tugboat import acceptance, acceptance_evidence, paths, profile, records, secretscan, taskreport, taskstate
from tugboat.brief import one_line
from tugboat.errors import DataError
from tugboat.strict_json import read_json_file
from tugboat.validate import require_choice, require_exact_fields, require_int, require_list, require_object, require_text

ROLE = "acceptance-verifier"


class Result(NamedTuple):
    status: str
    lines: tuple[str, ...]
    outcomes: tuple[str, ...] = ()


def scope(repo, address, report, checks, history):
    """Bind the ordered original wording and the current test step, including partial reruns."""
    criteria = report["criteria"]
    observed = acceptance.note_observation(repo, report["task"], report["source"])
    approved = profile.approved(paths.team_repo_clone(address))
    tracker = approved["tracker"] if approved else {}
    matched = bool(observed and tracker.get("kind") == report["task"]["tracker"]
                   and tracker.get("criteria_source") == report["source"]
                   and observed.digest == taskstate.criteria_digest(item["text"] for item in criteria))
    test = next((result for result in checks if result.name == "test"), None)
    index = None
    if test and test.status == records.PASSED:
        for check in history[test.report].get("checks", []):
            if check["name"] == "test" and check["status"] == records.PASSED:
                match = re.search(r"\[test-index ([0-9a-f]{64})\]$", check["summary"] or "")
                if match:
                    index = match[1]
    return {
        "criteria": [{"number": n, "digest": taskreport.identity(item["text"]), "claim": item["status"],
                      "original": item.get("original", item["status"]), "gap": item.get("gap")}
                     for n, item in enumerate(criteria, 1)],
        "originals_confirmed": matched, "test_report": test.report if test else None, "test_index": index,
    }


def _tests(folder, scope):
    if not scope["test_index"] or not scope["test_report"]:
        return set()
    try:
        return acceptance_evidence.passing_index(folder, scope["test_report"], scope["test_index"])
    except DataError:
        return set()


def _text(value, label, limit=1000):
    text = require_text(value, label, limit)
    if not text.isprintable() or secretscan.find(text) or secretscan.looks_like_transcript(text):
        raise DataError("Unsafe acceptance verification text. Remove secrets and transcripts before signing.")
    return text


def validated_rows(result, criteria):
    result = require_object(result, "verification result")
    require_exact_fields(result, required=frozenset({"criteria"}), label="verification result")
    rows = {}
    for raw in require_list(result["criteria"], "verified criteria", maximum=acceptance.MAX_CRITERIA):
        row = require_object(raw, "verified criterion")
        require_exact_fields(row, required=frozenset({"number", "digest", "status", "observation", "tests", "limitations"}),
                             label="verified criterion")
        number = require_int(row["number"], "criterion number", minimum=1, maximum=len(criteria))
        if number in rows or row["digest"] != criteria[number - 1]["digest"]:
            raise DataError(f"Duplicate or stale verification for criterion {number}.")
        status = require_choice(row["status"], "verification status", records.CRITERION_STATUSES)
        observation = _text(row["observation"], "observed behaviour") if row["observation"] is not None else None
        limitations = [_text(reason, "limitation") for reason in require_list(row["limitations"], "limitations", maximum=20)]
        tests = []
        for entry in require_list(row["tests"], "supporting tests", maximum=50):
            test = require_object(entry, "test reference")
            require_exact_fields(test, required=frozenset({"report", "test"}), label="test reference")
            tests.append({"report": _text(test["report"], "test report", 100), "test": _text(test["test"], "test name", 500)})
        rows[number] = dict(row, status=status, observation=observation, limitations=limitations, tests=tests)
    return rows


def evaluate(run, scope, folder, criteria):
    """The host signs the mapping. Tugboat checks identity, support and discrepancies."""
    if not run or "result" not in run:
        gaps = [f"Criterion {n} lacks independent evidence: {one_line(item['text'], 200)}"
                for n, item in enumerate(criteria, 1)]
        return Result(records.BLOCKED, ("Acceptance verification: blocked. Obtain a signed verifier result.", *gaps))
    if not scope or not criteria:
        raise DataError("Verification requires the original criteria and a current acceptance report.")
    rows = validated_rows(run["result"], scope["criteria"])
    passed = _tests(folder, scope)
    lines = [f"Verifier invocation {run['invocation']} from {run['started']} to {run['finished']}."]
    statuses = []
    for number, item in enumerate(criteria, 1):
        row = rows.get(number)
        label = f"Criterion {number}: {one_line(item['text'], 200)}"
        if not row:
            lines.append(f"{label} — unverified. Missing verifier assessment.")
            statuses.append(records.UNTESTED)
            continue
        verdict = row["status"]
        observation = row["observation"]
        reasons = list(row["limitations"])
        evidence = []
        for test in row["tests"]:
            report, name = test["report"], test["test"]
            if report != scope["test_report"]:
                reasons.append(f"Stale or unrelated test report {report}.")
            elif taskreport.identity(name) not in passed:
                reasons.append(f"No recorded pass for {name}.")
            else:
                evidence.append(f"{name} ({report})")
        if not scope["originals_confirmed"]:
            reasons.append("Compare the original tracker criteria with the approved source.")
        ref = item.get("reference")
        if verdict in (records.MET, records.NOT_APPLICABLE) and not ref:
            reasons.append("Missing typed acceptance evidence. Repeat the acceptance report.")
        if ref and ref["kind"] == "test":
            path = folder / (records._record_id(ref["run"], "test report") + ".assertions.json")
            try:
                acceptance_evidence.reference(ref, item["text"], None, records.MET, resolved=True)
                if path.is_symlink() or not path.is_file():
                    raise DataError("Missing assertion artifact.")
                data = read_json_file(path, max_bytes=8_000_000)
                if not isinstance(data, dict) or taskreport.identity(data) != ref["artifact"]:
                    raise DataError("Changed assertion artifact.")
                recorded = {k: ref[k] for k in ("test", "attempt", "environment", "result", "outcome", "observations")}
                assertions = data.get("assertions")
                if data.get("id") != ref["run"] or not isinstance(assertions, list) or recorded not in assertions:
                    reasons.append("Missing recorded assertion values.")
            except DataError as error:
                reasons.append(str(error))
        if item.get("gap"):
            reasons.append(item["gap"])
        if verdict != item["status"]:
            reasons.append(f"Conflicting assessments. Author: {item['status']}. Verifier: {verdict}.")
        if verdict == records.MET:
            if (not observation or acceptance._ONLY_BUILD.match(observation)
                    or re.fullmatch(r"(?i)(?:clean (?:code )?review|(?:code )?review (?:passed|is clean)|green build|passed|ok)\.?", observation)):
                reasons.append("Missing observed behaviour.")
            if ref and ref["kind"] == "test" and {"test": ref["test"], "report": ref["run"]} not in row["tests"]:
                reasons.append("Verifier did not confirm the referenced test.")
            if not evidence and not (ref and ref["kind"] == "static"):
                reasons.append("Missing passing test evidence.")
        if verdict in {records.BLOCKED, records.UNVERIFIED, records.NOT_MET} and not observation and not reasons:
            reasons.append("The verifier supplied no explanation.")
        if verdict == records.NOT_APPLICABLE and not observation:
            reasons.append("Explain why this criterion does not apply.")
        if verdict == records.NOT_MET:
            status = records.FAILED
        elif verdict == records.BLOCKED:
            status = records.BLOCKED
        elif reasons or verdict == records.UNVERIFIED:
            status = records.UNTESTED
        else:
            status = records.PASSED
        statuses.append(status)
        lines.append(f"{label} — {status} (verifier: {verdict}).")
        if observation:
            lines.append(f"Observed: {observation}")
        lines.extend(f"Test: {test}" for test in evidence)
        lines.extend(f"Limitation: {reason}" for reason in reasons)
    status = records.overall(statuses)
    if status == records.PASSED and not any(item["status"] == records.MET for item in criteria):
        status = records.UNTESTED
        lines.append("All criteria excluded. No applicable criterion was verified.")
    if status != records.PASSED:
        lines.append("Inspect the affected criteria. Request additional tests through tug checks run.")
    return Result(status, (f"Acceptance verification: {status}.", *lines), tuple(statuses))
