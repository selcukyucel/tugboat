"""Resolve acceptance references against committed blobs and recorded runner artifacts."""

from __future__ import annotations

import re

from tugboat import records, taskreport
from tugboat.errors import DataError, TugError
from tugboat.gitrun import git
from tugboat.strict_json import read_json_file
from tugboat.validate import require_choice, require_exact_fields, require_int, require_object, require_text, validate_relative_path

CAPTURE = "Capture the exact test, attempt, environment and asserted outcome in a complete test run."


def source_digest(source, texts):
    return taskreport.identity([source, texts])


def validate_observations(text, observations):
    """Check actual assertion values independently of the runner's criterion label."""
    if not isinstance(observations, dict) or not 1 <= len(observations) <= 30:
        raise DataError("Capture assertion observations with expected and actual values in tug.assertions.")
    for subject, pair in observations.items():
        if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_.-]{0,99}", subject):
            raise DataError("Invalid assertion subject.")
        pair = require_object(pair, "assertion values")
        require_exact_fields(pair, required=frozenset({"expected", "actual"}), label="assertion values")
        for value in pair.values():
            require_text(value, "assertion value", 200)
        if pair["expected"] != pair["actual"]:
            raise DataError(f"Contradictory observation for {subject}. Expected and actual values differ.")

    words = text.casefold()
    if "subscription" in words and re.search(r"\binactive\b|\bnot (?:be |become )?active\b|\b(?:never|not) activat", words):
        if observations.get("subscription.active", {}).get("actual") != "false":
            raise DataError("Capture subscription.active with expected and actual values of false after the action.")
        if re.search(r"\berror\b", words) and observations.get("error.visible", {}).get("actual") != "true":
            raise DataError("Capture error.visible with expected and actual values of true.")


def passing_index(folder, run, digest):
    path = folder / (records._record_id(run, "test report") + ".tests.json")
    if path.is_symlink() or not path.is_file():
        raise DataError("Missing passing test index. " + CAPTURE)
    entries = read_json_file(path, max_bytes=8_000_000)
    if (not isinstance(entries, list) or not all(isinstance(name, str) for name in entries)
            or taskreport.identity(entries) != digest):
        raise DataError("Changed passing test index. " + CAPTURE)
    return set(entries)


def reference(raw, text, commit, status, *, resolved=False):
    ref = require_object(raw, "evidence reference")
    if ref.get("criterion") != taskreport.identity(text):
        raise DataError("Missing or stale criterion ID.")
    if ref.get("kind") == "static":
        require_exact_fields(ref, required=frozenset({"kind", "criterion", "revision", "path", "start", "end", "method"}), label="inspection")
        if ref["revision"] != commit or not isinstance(commit, str) or not re.fullmatch("[0-9a-f]{40}|[0-9a-f]{64}", commit):
            raise DataError("Stale inspection revision.")
        if status != records.NOT_APPLICABLE and not text.startswith("[static] "):
            raise DataError("Runtime criteria require an observed outcome.")
        validate_relative_path(ref["path"], "inspection path")
        start = require_int(ref["start"], "first line", minimum=1, maximum=10_000_000)
        require_int(ref["end"], "last line", minimum=start, maximum=10_000_000)
        require_text(ref["method"], "inspection method", 300)
    elif ref.get("kind") == "test" and status == records.MET:
        fields = {"kind", "criterion", "run", "test", "attempt"}
        if resolved:
            fields.update({"artifact", "environment", "outcome", "result", "observations"})
        require_exact_fields(ref, required=frozenset(fields), label="test reference")
        records._record_id(ref["run"], "test run")
        require_text(ref["test"], "test ID", 500)
        require_int(ref["attempt"], "attempt", minimum=1, maximum=10000)
        if resolved:
            require_text(ref["environment"], "test environment", 300)
            validate_observations(text, ref["observations"])
            if (ref["attempt"] != 1 or ref["result"] != records.PASSED or ref["outcome"] != text
                    or not isinstance(ref["artifact"], str) or not re.fullmatch("[0-9a-f]{64}", ref["artifact"])):
                raise DataError("Invalid assertion or artifact digest.")
    else:
        raise DataError("Supply a static scope inspection for an exclusion or a typed reference for a claim.")
    return ref


def artifact(address, state, commit, run):
    current = next((r for r in state.results if r.name == "test" and r.kind == records.CHECKS), None)
    if not current or not current.current or current.report != run or current.commit != commit:
        raise DataError("Stale or unrelated test run.")
    report = next((s.record for s in state.history if s.record["id"] == run), None)
    if not report or report["repo"] != state.repo or report["task"] != state.task or report["commit"] != commit or report.get("report") != records.CHECKS:
        raise DataError("Test run does not match the task or commit.")
    check = next((c for c in report["checks"] if c["name"] == "test"), None)
    match = check and re.search(r"\[assertions ([0-9a-f]{64})\](?: \[test-index ([0-9a-f]{64})\])?$", check["summary"] or "")
    if not match or check["status"] != current.status:
        raise DataError("No assertion adapter output. " + CAPTURE)
    path = taskreport.directory(address, state.task, report["repo"]) / (run + ".assertions.json")
    if path.is_symlink() or not path.is_file():
        raise DataError("Missing assertion artifact. " + CAPTURE)
    data = read_json_file(path, max_bytes=8_000_000)
    if not isinstance(data, dict) or taskreport.identity(data) != match[1] or any(
        data.get(k) != report[k] for k in ("id", "task", "repo", "commit")
    ):
        raise DataError("Changed or unrelated assertion artifact.")
    rows = data.get("assertions")
    if (not isinstance(data.get("complete"), bool) or not isinstance(rows, list)
            or not all(isinstance(row, dict) and set(row) == {"test", "result", "attempt", "environment", "outcome", "observations"} for row in rows)):
        raise DataError("Invalid assertion artifact. " + CAPTURE)
    return data, match[1], check["status"], match[2]


def resolve(repo, ref, text, commit, status, context):
    reference(ref, text, commit, status)
    if ref["kind"] == "static":
        try:
            content = git("cat-file", "blob", f"{commit}:{ref['path']}", cwd=repo)
        except TugError as error:
            raise DataError("Inspection path missing at this revision.") from error
        if "\x00" in content or len(content.splitlines()) < ref["end"]:
            raise DataError("Inspection lines unavailable at this revision.")
        return ref
    if not context:
        raise DataError(CAPTURE)
    address, state = context
    data, digest, result, index = artifact(address, state, commit, ref["run"])
    rows = data["assertions"]
    for row in rows:
        if row["result"] == records.FAILED and (row["test"] == ref["test"] or row["outcome"] == text):
            raise DataError(f"Contradictory failure in {row['test']} attempt {row['attempt']} of {ref['run']}.")
    matches = [row for row in rows if row["test"] == ref["test"]]
    if len(matches) != 1 or matches[0]["attempt"] != ref["attempt"] or ref["attempt"] != 1:
        raise DataError("Missing test or ambiguous retry. " + CAPTURE)
    row = matches[0]
    if row["result"] != records.PASSED or result != records.PASSED or not data["complete"]:
        raise DataError("Skipped, failed or partial test run. " + CAPTURE)
    names = sorted({taskreport.identity(r["test"]) for r in rows if r["result"] == records.PASSED})
    if not index or taskreport.identity(names) != index:
        raise DataError("The recorded passing test index disagrees with the assertion artifact. " + CAPTURE)
    passing_index(taskreport.directory(address, state.task, state.repo), ref["run"], index)
    if not isinstance(row["environment"], str) or not row["environment"].strip():
        raise DataError("Missing test environment. " + CAPTURE)
    if row["outcome"] != text:
        raise DataError("The recorded assertion does not cover the full criterion. " + CAPTURE)
    for other in rows:
        if other is not row and other["outcome"] == text and other["observations"]:
            try:
                validate_observations(text, other["observations"])
            except DataError as error:
                raise DataError(f"Conflicting assertion in {other['test']} attempt {other['attempt']}: {error}") from error
    return reference({**ref, **row, "artifact": digest}, text, commit, status, resolved=True)


def decisions(record, criteria):
    """Validate the versioned report without depending on local artifacts."""
    texts = [item["text"] for item in criteria]
    if record["source_digest"] != source_digest(record["source"], texts) or len(set(texts)) != len(texts):
        raise DataError("Changed or duplicate acceptance criteria.")
    for item in criteria:
        if item["id"] != taskreport.identity(item["text"]):
            raise DataError("Incorrect criterion ID.")
        original = require_choice(item["original"], "original status", records.CRITERION_STATUSES)
        if item["gap"] is not None:
            require_text(item["gap"], "evidence gap", 1000)
        if item["status"] != original and (item["status"] != records.UNVERIFIED or not item["gap"]):
            raise DataError("Invalid effective acceptance status.")
        if item["status"] in (records.MET, records.NOT_APPLICABLE):
            if item["gap"] or not item["evidence"]:
                raise DataError("Missing explanation or unresolved evidence gap.")
            reference(item["reference"], item["text"], record["commit"], item["status"], resolved=True)
        elif item["reference"] is not None:
            raise DataError("Unexpected resolved evidence.")
