"""Versioned independent code review. Preserve the accepted JSON separately from display data."""

import re
from copy import deepcopy

from tugboat import formats, records, secretscan
from tugboat.errors import DataError
from tugboat.strict_json import canonical_json
from tugboat.taskreport import identity
from tugboat.validate import (
    require_bool,
    require_choice,
    require_exact_fields,
    require_int,
    require_list,
    require_object,
    require_text,
    require_unique,
    validate_relative_path,
)

REQUEST = "tug.review-request/1"
RESPONSE = "tug.review-response/1"
DISPLAY = ("severity", "title", "detail", "path", "line", "rule")
EXTRA = ("id", "kind", "mode", "confidence", "evidence", "impact", "revision", "limitations", "next_check")
CONFIRMATION = "tug.review-confirmation/1"


def provenance(evidence):
    proof = evidence.get("proof")
    origin = (f"Signed confirmation from {proof['receipt']['host']}." if proof else
              "No signed host confirmation. This response cannot establish completion.")
    return f"{origin} Self-reported coverage. No observed tool reads."


def statement(team, repo, host, evidence, reviewer):
    """Only the publisher signs this digest of the independently captured response."""
    return {"schema": CONFIRMATION, "team": team, "repo": repo, "host": host,
            "request": identity(evidence["request"]), "response": identity(evidence["response"]),
            "reviewer": reviewer}


def check_proof(evidence, team, repo, host):
    proof = _object(evidence["proof"], ("receipt", "signature"), "review confirmation")
    body = require_object(proof["receipt"], "review confirmation body")
    reviewer = _object(body.get("reviewer"), ("actor", "context", "invocation"), "reviewer identity")
    for key, value in reviewer.items():
        require_text(value, key, 160)
    require_text(proof["signature"], "review signature", 16384)
    if not isinstance(host, str) or host not in formats.SURFACES or body != statement(team, repo, host, evidence, reviewer):
        raise DataError("The review confirmation does not match the request, response or host.")
    return proof


def verify(evidence, address, repo, host):
    from tugboat import delegation

    proof = check_proof(evidence, address.url, repo, host)
    key = delegation._host_key(address, evidence["request"]["revision"], host)
    delegation._signature(proof["receipt"], proof["signature"], key)


def reusable(record, address):
    evidence = record.get("review", {})
    if "proof" not in evidence:
        return False
    try:
        verify(evidence, address, record["repo"], evidence["proof"]["receipt"]["host"])
    except (DataError, OSError):
        return False
    return True


def _object(value, fields, label):
    obj = require_object(value, label)
    require_exact_fields(obj, required=frozenset(fields), label=label)
    return obj


def _paths(value):
    return require_unique([validate_relative_path(p, "review path") for p in
                           require_list(value, "paths", minimum=1, maximum=5000)], "review paths")


def dependency_paths(paths):
    from tugboat import note_evidence

    return sorted(require_unique([note_evidence.source_path(path)
                                  for path in require_list(paths, "dependencies", maximum=100)], "dependencies"))


def validate_request(request, task, candidate, revision):
    require_exact_fields(require_object(request, "review request"),
                         required=frozenset({"schema", "run", "task", "base", "candidate", "revision", "reviewer", "prompt",
                                             "paths", "rules", "decisions", "feature_flags", "truncated", "binary", "deleted"}),
                         optional=frozenset({"dependencies"}), label="review request")
    dependency_paths(request.get("dependencies", []))
    if (request["schema"] != REQUEST or request["task"] != task or request["candidate"] != candidate
            or request["revision"] != revision or request["reviewer"] != "reviewer"):
        raise DataError("Review request does not match the task, reviewer or revision.")
    if not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}", require_text(request["run"], "run", 40)):
        raise DataError("Invalid review run ID.")
    if not re.fullmatch(r"[0-9a-f]{64}", require_text(request["prompt"], "prompt", 64)):
        raise DataError("Invalid reviewer prompt digest.")
    if not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", require_text(request["base"], "base", 64)):
        raise DataError("Invalid review base.")
    require_bool(request["truncated"], "truncated")
    paths = set(_paths(request["paths"]))
    for key in ("binary", "deleted"):
        for path in require_list(request[key], key, maximum=5000):
            if validate_relative_path(path, key) not in paths:
                raise DataError("Unknown review path.")
    for rule, mode in require_object(request["rules"], "rules").items():
        formats.validate_rule_id(rule, "rule")
        require_choice(mode, "mode", formats.RULE_MODES)
    for item in require_list(request["decisions"], "decisions", maximum=5000):
        require_text(item, "decision", 100)
    for flag in require_list(request["feature_flags"], "flag requirements", maximum=5000):
        _object(flag, ("rule", "mode", "paths"), "flag requirement")
        require_text(flag["rule"], "rule", 100)
        require_choice(flag["mode"], "flag mode", formats.RULE_MODES)
        if request["rules"].get(flag["rule"]) != flag["mode"]:
            raise DataError("Unexpected flag rule mode.")
        if not paths.issuperset(_paths(flag["paths"])):
            raise DataError("Flag requirement outside review scope.")


def validate_response(request, response):
    require_exact_fields(require_object(response, "review response"),
                         required=frozenset({"schema", "request_digest", "run", "candidate", "complete", "reason",
                                             "coverage", "findings", "feature_flags"}),
                         optional=frozenset({"questions"}), label="review response")
    if (response["schema"] != RESPONSE or response["request_digest"] != identity(request)
            or any(response[k] != request[k] for k in ("run", "candidate"))):
        raise DataError("Unexpected review request, run or candidate.")
    if not require_bool(response["complete"], "complete") or response["reason"] is not None:
        require_text(response["reason"], "reason", 400)
    for value in records.text_values(response):
        if value != value.strip():
            raise DataError("Review fields cannot contain leading or trailing whitespace.")
        if secretscan.find(value) or secretscan.looks_like_transcript(value):
            raise DataError("Remove possible secrets or transcripts from the reviewer response.")
    coverage = {}
    for row in require_list(response["coverage"], "coverage", maximum=5000):
        _object(row, ("path", "status", "reason", "source"), "coverage")
        path = validate_relative_path(row["path"], "coverage path")
        status = require_choice(row["status"], "coverage", {"inspected", "partial", "omitted"})
        source = require_choice(row["source"], "source", {"diff", "file", "none"})
        require_text(row["reason"], "coverage reason", 500)
        if path in coverage or (source == "none") != (status == "omitted"):
            raise DataError("Duplicate or inconsistent review coverage.")
        if status == "inspected" and source == "diff" and (request["truncated"] or path in request["binary"]):
            raise DataError("A truncated or binary diff cannot establish complete coverage. Read the file.")
        coverage[path] = status
    if set(coverage) != set(request["paths"]):
        raise DataError("Report coverage once for every requested path.")
    for question in require_list(response.get("questions", []), "questions", maximum=100):
        _object(question, ("path", "question", "next_check"), "review question")
        if validate_relative_path(question["path"], "question path") not in coverage:
            raise DataError("Question outside review scope.")
        for key in ("question", "next_check"):
            require_text(question[key], key, 500)
    ids = []
    for item in require_list(response["findings"], "findings", maximum=200):
        _object(item, DISPLAY + EXTRA, "review finding")
        ids.append(require_text(item["id"], "finding ID", 100))
        require_choice(item["kind"], "kind", {"rule", "decision", "note", "defect", "secret", "scope", "test"})
        require_choice(item["severity"], "severity", {"high", "medium", "low"})
        require_choice(item["confidence"], "confidence", {"certain", "likely", "unsure"})
        for key in ("title", "detail", "evidence", "impact", "next_check"):
            require_text(item[key], key, 200 if key == "title" else 2000)
        if item["limitations"] is not None:
            require_text(item["limitations"], "limitations", 2000)
        if item["kind"] == "rule":
            rule = formats.validate_rule_id(item["rule"], "rule")
            mode = require_choice(item["mode"], "mode", formats.RULE_MODES)
            if request["rules"].get(rule) != mode or (mode == "required" and item["severity"] != "high"):
                raise DataError("Unknown review rule, changed mode or reduced required severity.")
        elif item["rule"] is not None or item["mode"] is not None:
            raise DataError("Only rule findings can specify a rule and mode.")
        path = validate_relative_path(item["path"], "finding path")
        if coverage.get(path, "omitted") == "omitted":
            raise DataError("Finding outside inspected paths.")
        if item["revision"] != request["base" if path in request["deleted"] else "candidate"]:
            raise DataError("Finding location has the wrong revision.")
        if item["line"] is not None:
            require_int(item["line"], "line", minimum=1, maximum=10_000_000)
    require_unique(ids, "finding IDs")
    for flag in require_list(response["feature_flags"], "feature flags", maximum=5000):
        _object(flag, ("paths", "name", "owner", "remote", "gate"), "flag")
        require_bool(flag["remote"], "remote")
        require_text(flag["name"], "name", 200)
        require_text(flag["owner"], "owner", 100)
        validate_relative_path(flag["gate"], "gate")
        if not set(coverage).issuperset(_paths(flag["paths"])):
            raise DataError("Flag evidence outside review scope.")
    return [path for path, status in coverage.items() if status == "inspected"]


def capture(request, response):
    return deepcopy({"request": request, "response": response, "digest": identity(response)})


def validate_record(record):
    evidence = require_object(record["review"], "review evidence")
    require_exact_fields(evidence, required=frozenset({"request", "response", "digest"}),
                         optional=frozenset({"proof"}), label="review evidence")
    if "proof" in evidence:
        proof = require_object(evidence["proof"], "review confirmation")
        body = require_object(proof.get("receipt"), "review confirmation body")
        team = require_text(body.get("team"), "review team", 500)
        host = require_text(body.get("host"), "review host", 100)
        check_proof(evidence, team, record["repo"], host)
    elif record["status"] in ("passed", "failed"):
        raise DataError("A completed review requires host confirmation.")
    request, response = evidence["request"], evidence["response"]
    validate_request(request, record["task"], record["commit"], record["team_repo_revision"])
    inspected = validate_response(request, response)
    if evidence["digest"] != identity(response):
        raise DataError("Reviewer response digest changed.")
    if record["status"] in ("passed", "failed") and (not response["complete"] or len(inspected) != len(request["paths"])):
        raise DataError("Incomplete review cannot pass or fail.")
    findings = require_list(record["findings"], "recorded findings", maximum=200)
    if canonical_json(findings[:len(response["findings"])]) != canonical_json(response["findings"]):
        raise DataError("Recorded findings differ from the reviewer response.")
    return evidence
