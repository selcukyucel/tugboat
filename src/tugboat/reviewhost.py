"""One-shot receipt publisher for a separate, trusted host account.

Only a snapshot fingerprint crosses the request boundary. The host supervisor
owns the observations, ledger and signing key. Never run this in an agent's
account or expose the observations directory to a checkout.
"""

from __future__ import annotations

import argparse
import os
import re
import sqlite3
import stat
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path

from tugboat import (
    acceptanceverify,
    delegation,
    formats,
    reviewcontract,
    securityreview,
    taskreport,
)
from tugboat.errors import DataError
from tugboat.strict_json import canonical_json, read_json_file

SCHEMA = "tug.host-observation/1"


def _private(path: Path, *, directory=False):
    info = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise DataError("Host state must be private and owned by the publisher.")
    if not directory and info.st_nlink != 1:
        raise DataError("Host files cannot have additional links.")


def inputs(snapshot, role):
    """The supervisor must derive these values from the actual invocation."""
    evidence = snapshot["evidence"]
    fields = {key: snapshot[key] for key in ("team", "task", "repo", "host", "base", "candidate", "revision")}
    fields["definition"] = snapshot["definitions"][role]
    fields["checks"] = {key: evidence[key]["digest"] for key in snapshot["checks"]}
    if role == securityreview.ROLE:
        fields["security"] = snapshot["security"]
    elif role == acceptanceverify.ROLE:
        fields["verification"] = snapshot["verification"]
        fields["acceptance"] = evidence[snapshot["acceptance"]]["digest"]
    return taskreport.identity(fields)


def _assemble(observation, identifier, team, surface):
    delegation._object(observation, {"schema", "snapshot", "implementer", "executions"}, "host observation")
    snapshot = observation["snapshot"]
    if observation["schema"] != SCHEMA or taskreport.identity(snapshot) != identifier:
        raise DataError("Observation does not match the requested snapshot.")
    if snapshot["team"] != team or snapshot["host"] != surface or snapshot["review_host"] not in (None, surface):
        raise DataError("Observation belongs to another team or host.")
    roles = {"reviewer", acceptanceverify.ROLE}
    if "security" in snapshot:
        roles.add(securityreview.ROLE)
    if sorted(snapshot["roles"]) != sorted(roles) or set(snapshot["definitions"]) != roles:
        raise DataError("Incomplete review plan.")
    executions = delegation._object(observation["executions"], roles, "executions")
    runs = {}
    for role, execution in executions.items():
        fields = {"inputs", "run"}
        if role == "reviewer":
            fields.add("analysis_digest")
            if execution.get("analysis_digest") != snapshot["evidence"][snapshot["analysis"]]["digest"]:
                raise DataError("The analysis does not match the observed review.")
        delegation._object(execution, fields, "observed execution")
        if execution["inputs"] != inputs(snapshot, role):
            raise DataError("The observed inputs changed.")
        runs[role] = execution["run"]
    receipt = {"schema": delegation.SCHEMA, "snapshot": snapshot,
               "implementer": observation["implementer"], "runs": runs}
    delegation.validate_runs(receipt, snapshot)
    if securityreview.ROLE in runs:
        if "result" not in runs[securityreview.ROLE]:
            raise DataError("Missing security result.")
        securityreview.evaluate(runs[securityreview.ROLE], snapshot["security"])
    verifier = runs[acceptanceverify.ROLE]
    if "result" not in verifier:
        raise DataError("Missing verifier result.")
    acceptanceverify.validated_rows(verifier["result"], snapshot["verification"]["criteria"])
    return receipt


def record(root: Path, team: str, surface: str, observation: dict) -> str:
    """Private supervisor handoff. Never call this from a client request handler."""
    if not root.is_absolute() or root.resolve() != root or surface not in formats.SURFACES:
        raise DataError("Invalid host configuration.")
    _private(root, directory=True)
    identifier = taskreport.identity(observation["snapshot"])
    _assemble(observation, identifier, team, surface)
    target = root / (identifier + ".json")
    encoded = canonical_json(observation).encode("ascii")
    if len(encoded) > delegation.MAX_RECEIPT_BYTES:
        raise DataError("The observation exceeds the receipt limit.")
    with tempfile.NamedTemporaryFile(dir=root) as temp:
        temp.write(encoded)
        temp.flush()
        os.fsync(temp.fileno())
        try:
            os.link(temp.name, target)
        except FileExistsError:
            _private(target)
            if read_json_file(target) != observation:
                raise DataError("A different observation already exists for this snapshot.") from None
    return identifier


def _sign(root, receipt):
    key = root / "host-key"
    _private(key)
    result = subprocess.run(
        ["/usr/bin/ssh-keygen", "-Y", "sign", "-f", str(key), "-n", delegation.NAMESPACE],
        input=canonical_json(receipt).encode("ascii"), cwd=root, env={"SSH_ASKPASS_REQUIRE": "never"},
        capture_output=True, timeout=10, start_new_session=True,
    )
    if result.returncode:
        raise DataError("The host could not sign the observed runs.")
    envelope = canonical_json({"receipt": receipt, "signature": result.stdout.decode("ascii")})
    if len(envelope) + 1 > delegation.MAX_RECEIPT_BYTES:
        raise DataError("The signed receipt exceeds the import limit.")
    return envelope


def confirm_review(root: Path, team: str, surface: str, statement: dict) -> str:
    """Private publisher API. Accept only the authenticated supervisor's confirmation()."""
    if not root.is_absolute() or root.resolve() != root or surface not in formats.SURFACES:
        raise DataError("Invalid host configuration.")
    _private(root, directory=True)
    delegation._object(statement, {"schema", "team", "repo", "host", "request", "response", "reviewer"}, "review confirmation")
    if statement["schema"] != reviewcontract.CONFIRMATION or statement["team"] != team or statement["host"] != surface:
        raise DataError("Unexpected review confirmation scope.")
    delegation._object(statement["reviewer"], delegation.IDENTITY, "reviewer identity")
    return _sign(root, statement)


def publish(root: Path, team: str, surface: str, identifier: str) -> str:
    """Return one immutable envelope per snapshot. Never sign caller-supplied content."""
    if not re.fullmatch("[a-f0-9]{64}", identifier):
        raise DataError("Expected one snapshot fingerprint.")
    if not root.is_absolute() or root.resolve() != root or surface not in formats.SURFACES:
        raise DataError("Invalid host configuration.")
    _private(root, directory=True)
    observation = root / (identifier + ".json")
    _private(observation)
    receipt = _assemble(read_json_file(observation), identifier, team, surface)
    ledger = root / "receipts.sqlite"
    if ledger.exists() or ledger.is_symlink():
        _private(ledger)
    else:
        ledger.touch(mode=0o600, exist_ok=True)
    with closing(sqlite3.connect(ledger)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS receipts (id TEXT PRIMARY KEY, digest TEXT, envelope TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS claims (kind TEXT, digest TEXT, PRIMARY KEY(kind, digest))")
        saved = db.execute("SELECT digest, envelope FROM receipts WHERE id=?", (identifier,)).fetchone()
        digest = taskreport.identity(receipt)
        if saved:
            # Stop serving receipts if the operator removes or exposes the key.
            _private(root / "host-key")
            if saved[0] != digest:
                raise DataError("A different receipt already exists for this snapshot.")
            return saved[1]
        try:
            for run in receipt["runs"].values():
                for kind in ("invocation", "context"):
                    db.execute("INSERT INTO claims VALUES (?, ?)", (kind, taskreport.identity(run[kind])))
        except sqlite3.IntegrityError as error:
            raise DataError("The host already used this invocation or context.") from error
        envelope = _sign(root, receipt)
        db.execute("INSERT INTO receipts VALUES (?, ?, ?)", (identifier, digest, envelope))
        return envelope


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--team", required=True)
    parser.add_argument("--surface", choices=sorted(formats.SURFACES), required=True)
    args = parser.parse_args()
    try:
        identifier = sys.stdin.buffer.read(66).removesuffix(b"\n").decode("ascii")
        print(publish(args.state, args.team, args.surface, identifier))
    except (DataError, OSError, ValueError, TypeError, KeyError, IndexError, sqlite3.Error, subprocess.TimeoutExpired):
        print("No receipt issued. Check the private host observation, key and execution history.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
