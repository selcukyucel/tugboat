"""Local and team-reviewed disputes about exact note versions."""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path

from tugboat import apprepo, note_evidence, secretscan, teamcopy, teampr
from tugboat.address import TeamRepoAddress
from tugboat.errors import DataError
from tugboat.gitrun import GitError, git
from tugboat.strict_json import canonical_json, pretty_json, read_json_file
from tugboat.validate import canonical_timestamp, require_exact_fields, require_object, require_text, utc_now, validate_repo_ref

SCHEMA = "tug.local-note-conflict/1"
FOLDER = "note-conflicts"
SHARED_SCHEMA = "tug.note-conflict/1"
SHARED_FOLDER = "knowledge/conflicts"
MAX_BYTES = 32 * 1024


def _folder(repo: Path) -> Path:
    folder = apprepo.local_folder(repo) / FOLDER
    if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
        raise DataError("the local note conflict store is not a regular directory")
    return folder


def _identifier(report: dict) -> str:
    source = report["evidence"]
    parts = [report["repo"], report["note"], source["note_sha256"], source["files"]]
    return hashlib.sha256(canonical_json(parts).encode()).hexdigest()


def _reason(value: object) -> str:
    reason = require_text(value, "observed contradiction", 400)
    if not reason.isprintable() or secretscan.find(reason) or secretscan.looks_like_transcript(reason):
        raise DataError("describe the contradiction on one line without secrets or chat text")
    return reason


def _validate(data: object, *, shared: bool = False) -> dict:
    report = require_object(data, "note conflict")
    fields = {"schema", "repo", "note", "evidence", "reason", "at"}
    if shared:
        fields.add("status")
    require_exact_fields(report, required=frozenset(fields), label="note conflict")
    if report["schema"] != (SHARED_SCHEMA if shared else SCHEMA):
        raise DataError("unknown note conflict schema")
    if shared and report["status"] not in ("confirmed", "dismissed"):
        raise DataError("unknown team review status for the note conflict")
    if validate_repo_ref(report["repo"], "app repo") != report["repo"].lower():
        raise DataError("use a lowercase app repo in a conflict report")
    note_evidence.note_name(report["note"])
    entry = note_evidence.validate_entry(report["evidence"])
    if len(entry["files"]) != 1:
        raise DataError("a note conflict needs one observed file")
    _reason(report["reason"])
    canonical_timestamp(report["at"], "report time")
    return dict(report)


def validate_shared(data: object, identifier: str) -> dict:
    row = _validate(data, shared=True)
    if _identifier(row) != identifier:
        raise DataError("the team note conflict does not match its ID")
    return row


def report(repo: Path, github: str, note: str, sha256: str, path: str, reason: object) -> str:
    observed = _reason(reason)
    evidence = note_evidence.snapshot(repo, [path], sha256)
    row = {"schema": SCHEMA, "repo": github.lower(), "note": note, "evidence": evidence, "reason": observed, "at": utc_now()}
    name = _identifier(row)
    folder = _folder(repo)
    folder.mkdir(exist_ok=True, mode=0o700)
    target = folder / f"{name}.json"
    with tempfile.NamedTemporaryFile(dir=folder, mode="w", encoding="utf-8") as draft:
        draft.write(pretty_json(row))
        draft.flush()
        try:
            os.link(draft.name, target)
        except FileExistsError:
            if target.is_symlink() or not target.is_file():
                raise DataError("the existing report is not a regular file")
            existing = _validate(read_json_file(target, max_bytes=MAX_BYTES))
            if _identifier(existing) != name:
                raise DataError("the existing report does not match its ID")
    return name


def _reports(folder: Path, github: str | None, *, shared: bool = False) -> list[tuple[str, dict]]:
    if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
        raise DataError("the note conflict store is not a regular directory")
    rows = []
    for path in sorted(folder.glob("*.json")):
        if path.is_symlink() or not path.is_file():
            raise DataError("a note conflict file is not a regular file")
        row = _validate(read_json_file(path, max_bytes=MAX_BYTES), shared=shared)
        if _identifier(row) != path.stem:
            raise DataError("a note conflict file does not match its ID")
        if github and row["repo"] == github.lower():
            rows.append((path.stem, row))
    return rows


def local_report(repo: Path, github: str | None, identifier: str) -> dict:
    for key, row in _reports(_folder(repo), github):
        if key == identifier:
            return row
    raise DataError("no local report with that ID for this app")


def reports(repo: Path, github: str | None) -> dict[str, dict]:
    rows = dict(_reports(_folder(repo), github))
    rows.update(_reports(teamcopy.copy_path(repo) / SHARED_FOLDER, github, shared=True))
    return rows


def propose(address: TeamRepoAddress, identifier: str, row: dict, revision: str) -> teampr.Proposal:
    reviewed = {**row, "schema": SHARED_SCHEMA, "status": "confirmed"}
    validate_shared(reviewed, identifier)
    file, = row["evidence"]["files"]
    body = (
        f"Review a conflict report for {row['note']} in {row['repo']}.\n\n"
        f"Review the exact note version and compare {file} at app commit {row['evidence']['commit']}. "
        "Merge only if the cited evidence confirms the contradiction.\n\n"
        f"Reported observation (data): {row['reason']}\n"
    )
    return teampr.propose(address, title=f"Review note conflict {identifier[:12]}", body=body,
                          changes={f"{SHARED_FOLDER}/{identifier}.json": pretty_json(reviewed).encode()},
                          name=f"note-conflict-{identifier[:12]}", create_at=revision)


def active_reports(repo: Path, github: str | None, versions: set[tuple[str, str]]) -> dict[tuple[str, str], dict[str, str]]:
    """Keep every applicable report so a correction can acknowledge the exact set."""
    if not versions:
        return {}
    matching = [(key, row) for key, row in reports(repo, github).items()
                if row.get("status") != "dismissed" and (row["note"], row["evidence"]["note_sha256"]) in versions]
    if not matching:
        return {}
    checkout = note_evidence.Checkout(repo, {path for _, row in matching for path in row["evidence"]["files"]})
    result = {}
    ancestry: dict[str, bool] = {}
    for key, row in matching:
        evidence = row["evidence"]
        files = evidence["files"]
        path, = files
        same_file = checkout.files.get(path) == files[path]
        if checkout.commit is not None and not same_file and evidence["commit"] not in ancestry:
            try:
                git("merge-base", "--is-ancestor", evidence["commit"], checkout.commit, cwd=repo, timeout=5)
                ancestry[evidence["commit"]] = True
            except GitError:
                ancestry[evidence["commit"]] = False
        if checkout.commit is None or same_file or ancestry.get(evidence["commit"]):
            version = (row["note"], row["evidence"]["note_sha256"])
            result.setdefault(version, {})[key] = row.get("status", "local")
    return result


def active(repo: Path, github: str | None, versions: set[tuple[str, str]]) -> dict[tuple[str, str], str]:
    result = {}
    for version, reports in active_reports(repo, github, versions).items():
        confirmed = [key for key, status in reports.items() if status == "confirmed"]
        if confirmed:
            result[version] = f"conflict confirmed by the team ({confirmed[0]})"
        else:
            result[version] = f"disputed by a local report ({next(iter(reports))})"
    return result
