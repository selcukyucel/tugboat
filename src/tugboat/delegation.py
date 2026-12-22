"""Verify host testimony about isolated runs, separately from review verdicts."""

from __future__ import annotations

import hashlib
import re
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import NamedTuple

from tugboat import acceptanceverify, agentdefs, aitools, analysis, apprepo, formats, frontmatter, observed, paths, securityreview, signing, sync, taskreport, teamcopy
from tugboat.errors import DataError, TugError
from tugboat.gitrun import git
from tugboat.strict_json import canonical_json, parse_json, pretty_json, read_json_file
from tugboat.validate import canonical_timestamp, require_exact_fields, require_object

FILE = "permissions/review-hosts.json"
MAX_RECEIPT_BYTES = 65536
NAMESPACE = "tugboat-delegation-v1"
SCHEMA = "tug.delegation/1"
IDENTITY = {"actor", "context", "invocation"}


def _object(value, fields, label):
    data = require_object(value, label)
    require_exact_fields(data, required=frozenset(fields), label=label)
    return data


def validate_hosts(value: object) -> dict:
    data = _object(value, {"schema", "hosts"}, "review hosts")
    hosts = require_object(data["hosts"], "review hosts")
    if data["schema"] != "tug.review-hosts/1" or not hosts.keys() <= formats.SURFACES:
        raise DataError("Unknown review host or review host schema.")
    for surface, key in hosts.items():
        if not isinstance(key, str):
            raise DataError(f"Expected a public SSH key for {surface}.")
        signing.parse_public_key(key, surface)
    return data


class Verification(NamedTuple):
    lines: tuple[str, ...] = ()
    security: securityreview.Result | None = None
    acceptance: acceptanceverify.Result | None = None


def initial(repo, address, state, now, view, surface):
    """The two change reviews start before the analysis and acceptance reports exist."""
    from tugboat import hostfiles, reviewplan

    pending = analysis.read_pending(repo)
    entry = hostfiles.repo_entry(repo, address)
    base = analysis.candidate_base(repo, state, entry.get("default_branch") if entry else None)
    if (not pending or not base or pending.get("task") != state.task or pending.get("commit") != view.commit
            or pending.get("base") != base or pending.get("review_surface") != surface
            or pending.get("team_repo_revision") != now.team_repo_revision or "checks" in view.missing
            or git("status", "--porcelain", "--untracked-files=no", cwd=repo)):
        raise DataError("Run the checks and prepare a fresh review for this host and commit.")
    files = reviewplan.changed_files(repo, base, view.commit)
    plan = reviewplan.evaluate(address, files, candidate=(repo, base, view.commit))
    scope = snapshot(repo, address, state, now, view.commit, base, plan, view.reports, files, initial_host=surface)
    return {**request(repo, address, scope, surface), "review_request": pending["request"]}


def validate_result(record, result, task, repo, commit):
    """Reject an event that claims a different outcome from the underlying report."""
    from tugboat import acceptance, records

    if not record or record.get("commit") != commit or not result.current:
        raise DataError("Run the checks and reports again for this exact commit.")
    if record["task"] != task or record["repo"] != repo or result.commit != commit:
        raise DataError("The report belongs to a different task, repository or commit.")
    if result.name == "analysis" and record.get("report") == records.ANALYSIS:
        status = record["status"]
    elif result.name == "acceptance" and record.get("report") == records.ACCEPTANCE:
        status = acceptance.overall(acceptance.Judged(record["criteria"], record["blocked_reason"], ()))
    elif record.get("report") == records.CHECKS:
        status = next((item["status"] for item in record["checks"] if item["name"] == result.name), None)
    else:
        status = None
    if status != result.status:
        raise DataError(f"The {result.name} result disagrees with its report. Repeat the step.")


def snapshot(repo, address, state, now, commit, base, plan, reports, files, *, initial_host=None):
    """Bind all three reports, including their contents, to the same task and commit."""
    from tugboat import acceptance, checksprofile

    checks = reports["checks"]
    profile = checksprofile.load(repo)
    if profile:
        required = {step.name for step in checksprofile.steps(profile) if step.argv}
        missing = required.difference(item.name for item in checks)
        if missing:
            raise DataError(f"Missing configured checks ({', '.join(sorted(missing))}). Run `tug checks run` again.")
    selected = checks if initial_host else [*checks, reports["analysis"], reports["acceptance"]]
    history = {item.record["id"]: item.record for item in state.history}
    evidence = {}
    for result in selected:
        record = history.get(result.report)
        validate_result(record, result, state.task, now.repo, commit)
        if record.get("team_repo_revision") != plan.revision or result.team_repo_revision != plan.revision:
            raise DataError("The team revision changed. Repeat the checks and reviews.")
        evidence[result.report] = {"digest": taskreport.identity(record), "at": record["at"]}
    if not base or plan.revision != now.team_repo_revision:
        raise DataError("Sync the team policy and verify the candidate base.")
    inputs = {
        "task": state.task, "repo": now.repo, "base": base, "candidate": commit,
        "revision": plan.revision, "roles": list(plan.roles), "evidence": evidence,
        "checks": sorted({item.report for item in checks}),
        "review_host": initial_host,
    }
    if not initial_host:
        inputs["analysis"] = reports["analysis"].report
        inputs["acceptance"] = reports["acceptance"].report
        inputs["review_host"] = history[inputs["analysis"]].get("surface")
        _sequence(inputs)
        acceptance.revalidate(repo, address, state, history[inputs["acceptance"]])
        inputs["verification"] = acceptanceverify.scope(repo, address, history[inputs["acceptance"]], checks, history)
    if securityreview.ROLE in plan.roles:
        inputs["security"] = {
            "paths": list(files), "rules": sorted({rule for rule, _ in plan.matches}),
            "checks": {key: {item.name: item.status for item in checks if item.report == key}
                       for key in inputs["checks"]},
        }
    return inputs


def _host_key(address, revision, surface):
    if not isinstance(surface, str) or surface not in formats.SURFACES:
        raise DataError("Unknown review host.")
    clone = paths.team_repo_clone(address)

    def blob(name):
        return git("cat-file", "blob", f"{revision}:{name}", cwd=clone)

    try:
        hosts = validate_hosts(parse_json(blob(FILE)))["hosts"]
    except TugError as error:
        raise DataError(f"Missing or invalid {FILE} in the approved team revision.") from error
    tools = formats.validate_ai_tools(parse_json(blob(aitools.FILE)))["agent_tools"]
    if surface not in hosts or not any(tool["id"] == surface for tool in tools):
        raise DataError(f"No approved delegation signer and tool approval for {surface}.")
    if surface == observed.COPILOT_CLI and not any(tool["id"] == observed.COPILOT_VSCODE for tool in tools):
        raise DataError("The Copilot CLI bridge also requires team approval for copilot-vscode. " + analysis.MANUAL_REVIEW)
    key = signing.parse_public_key(hosts[surface])
    signers = git("ls-tree", "--name-only", revision, "--", signing.SIGNERS_FILE, cwd=clone)
    if signers and any(signer.key == key for signer in signing.parse_signers(blob(signing.SIGNERS_FILE))):
        raise DataError("Use a dedicated host key. A team member's signing key cannot attest delegation.")
    return key


def _approved(repo, address, snapshot, surface):
    apprepo.require_legacy_action(repo)
    clone = paths.team_repo_clone(address)
    revision = teamcopy.approved_revision(clone)
    if revision != snapshot["revision"]:
        raise DataError("Team policy changed. Run tug sync and repeat the reviews.")
    if snapshot["review_host"] and snapshot["review_host"] != surface:
        raise DataError("The code review belongs to another host.")
    key = _host_key(address, revision, surface)
    definitions = {}
    for role in snapshot["roles"]:
        installed = analysis.reviewer_digest(repo, surface, role)
        if not installed:
            raise DataError(f"Missing or changed {role}. Check team approval and run tug sync.")
        source = git("cat-file", "blob", f"{revision}:agents/{role}.md", cwd=clone)
        fields = formats.validate_agent(*frontmatter.parse(source))
        agent = agentdefs.Agent(**fields)
        rendered = agent.codex_text() if surface == observed.CODEX else agent.installed_text()
        if agent.name != role or hashlib.sha256(rendered.encode()).hexdigest() != installed:
            raise DataError(f"The installed {role} differs from the approved team definition.")
        definitions[role] = installed
    return key, {**snapshot, "team": address.url, "host": surface, "definitions": definitions}


def request(repo, address, snapshot, surface):
    """Return the public inputs for the host to compare with its own observations."""
    return _approved(repo, address, snapshot, surface)[1]


def _signature(receipt, signature, key):
    if (not isinstance(signature, str) or len(signature) > 16384
            or not re.fullmatch(r"-----BEGIN SSH SIGNATURE-----\n[A-Za-z0-9+/=\n]+\n-----END SSH SIGNATURE-----\n?", signature)):
        raise DataError("Expected an SSH signature from the review host.")
    with tempfile.TemporaryDirectory() as folder:
        signers = Path(folder) / "allowed"
        proof = Path(folder) / "receipt.sig"
        signers.write_text(f"host {key.text}\n", encoding="ascii")
        proof.write_text(signature, encoding="ascii")
        try:
            result = subprocess.run(
                ["ssh-keygen", "-Y", "verify", "-f", str(signers), "-I", "host",
                 "-n", NAMESPACE, "-s", str(proof)],
                input=canonical_json(receipt).encode("ascii"), capture_output=True, timeout=10,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise DataError("Could not verify the host signature with ssh-keygen.") from error
    if result.returncode:
        raise DataError("Invalid review host signature.")


def _time(value):
    try:
        return datetime.fromisoformat(canonical_timestamp(value, "run time"))
    except OverflowError as error:
        raise DataError("Invalid run time.") from error


def _sequence(expected):
    evidence = expected["evidence"]
    checked = max(_time(evidence[item]["at"]) for item in expected["checks"])
    analysed = _time(evidence[expected["analysis"]]["at"])
    reported = _time(evidence[expected["acceptance"]]["at"])
    if not checked <= analysed <= reported <= datetime.now(timezone.utc):
        raise DataError("The checks, analysis and acceptance report are out of order. Repeat the reviews after the checks.")
    return checked, analysed, reported


def validate_runs(receipt, expected):
    """Only validate executions after authenticating the full host statement."""
    if receipt["schema"] != SCHEMA or receipt["snapshot"] != expected:
        raise DataError("Delegation evidence does not match the current candidate, host, roles or reports.")
    implementer = _object(receipt["implementer"], IDENTITY, "implementer")
    runs = _object(receipt["runs"], expected["roles"], "required runs")
    seen = {field: set() for field in IDENTITY}
    checked, analysed, reported = _sequence(expected)
    for role, run in [("implementer", implementer), *runs.items()]:
        if role != "implementer":
            fields = IDENTITY | {"started", "finished", "read_only", "isolated"}
            if role in (securityreview.ROLE, acceptanceverify.ROLE) and isinstance(run, dict) and "result" in run:
                fields.add("result")
            _object(run, fields, role)
            if run["read_only"] is not True or run["isolated"] is not True:
                raise DataError(f"{role} did not run in a separate read-only context.")
            start, end = _time(run["started"]), _time(run["finished"])
            lower = reported if role == "acceptance-verifier" else checked
            upper = {"reviewer": analysed, "security-reviewer": reported}.get(role, datetime.now(timezone.utc))
            if not lower <= start <= end <= upper or end - start > timedelta(minutes=analysis.LIMIT_MINUTES):
                raise DataError(f"{role} timed out or ran outside the required review sequence.")
        for field in IDENTITY:
            value = run[field]
            if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,160}", value):
                raise DataError(f"Invalid {role} {field} ID.")
            if value in seen[field]:
                raise DataError(f"Duplicate {field} ID for {role}. Self-review and shared runs are forbidden.")
            seen[field].add(value)
    return runs


def _file(address, snapshot):
    folder = taskreport.directory(address, snapshot["task"], snapshot["repo"])
    return folder / (snapshot["acceptance"] + ".delegation.json")


def verify(repo, address, snapshot, envelope, criteria, *, surface=None, store=False):
    data = _object(envelope, {"receipt", "signature"}, "host proof")
    receipt = _object(data["receipt"], {"schema", "snapshot", "implementer", "runs"}, "receipt")
    host = require_object(receipt["snapshot"], "snapshot").get("host")
    if surface is not None and surface != host:
        raise DataError("The receipt belongs to another host.")
    key, expected = _approved(repo, address, snapshot, host)
    _signature(receipt, data["signature"], key)
    # Original delegation-only receipts did not include the security scope.
    security = expected.get("security")
    if security and "security" not in receipt["snapshot"] and isinstance(receipt["runs"], dict):
        run = receipt["runs"].get(securityreview.ROLE)
        if isinstance(run, dict) and "result" not in run:
            del expected["security"]
    if "verification" not in receipt["snapshot"] and isinstance(receipt["runs"], dict):
        verifier = receipt["runs"].get(acceptanceverify.ROLE)
        if isinstance(verifier, dict) and "result" not in verifier:
            del expected["verification"]
    runs = validate_runs(receipt, expected)
    folder = taskreport.directory(address, snapshot["task"], snapshot["repo"])
    acceptance = acceptanceverify.evaluate(runs[acceptanceverify.ROLE], expected.get("verification"), folder, criteria)
    result = securityreview.evaluate(runs[securityreview.ROLE], security) if security else None
    if git("rev-parse", "HEAD", cwd=repo) != snapshot["candidate"] or git("status", "--porcelain", "--untracked-files=no", cwd=repo):
        raise DataError("The candidate changed. Commit the change and repeat the reviews.")

    _history(address, snapshot, data, runs, store)
    return Verification(_invocations(host, runs), result, acceptance)


def _invocations(host, runs):
    return tuple(f"{role}: delegation verified by {host}, invocation {run['invocation']}." for role, run in runs.items())


def _history(address, snapshot, data, runs, store):
    # Keep only hashes in the team-wide replay index. A saved receipt must own every ID.
    directory = taskreport.root(address) / "delegation-ids"
    digest = taskreport.identity(data["receipt"])
    claims = [(field, directory / taskreport.identity([field, run[field]]))
              for field in ("invocation", "context") for run in runs.values()]
    file = _file(address, snapshot)
    with sync.hold_lock(paths.records_lock_file(address).with_suffix(".delegation.lock"), 5) as held:
        if not held:
            raise DataError("Could not lock the delegation history.")
        if store and file.exists():
            raise DataError("Delegation already recorded for this acceptance report.")
        for field, claim in claims:
            if claim.is_symlink() or directory.is_symlink():
                raise DataError("Unsafe delegation history.")
            if claim.exists():
                if read_json_file(claim) != digest:
                    raise DataError(f"Duplicate {field} ID from an earlier review.")
            elif not store:
                raise DataError("Missing delegation history.")
        if store:
            for _, claim in claims:
                if not claim.exists():
                    taskreport.save(claim, pretty_json(digest), once=True)
            taskreport.save(file, pretty_json(data), once=True)


def historical_reviews(address, record):
    """Recheck a local receipt against its original approval, never against today's checkout."""
    file = _file(address, {**record, "acceptance": record["id"]})
    if not file.exists():
        return None
    if file.is_symlink():
        raise DataError("Unsafe delegation evidence.")
    data = _object(read_json_file(file), {"receipt", "signature"}, "host proof")
    receipt = _object(data["receipt"], {"schema", "snapshot", "implementer", "runs"}, "receipt")
    saved = require_object(receipt["snapshot"], "snapshot")
    revision = record["team_repo_revision"]
    clone = paths.team_repo_clone(address)
    git("merge-base", "--is-ancestor", revision, teamcopy.approved_revision(clone), cwd=clone)
    _signature(receipt, data["signature"], _host_key(address, revision, saved.get("host")))
    if (saved["team"] != address.url or saved["revision"] != revision or saved["task"] != record["task"]
            or saved["repo"] != record["repo"] or saved["candidate"] != record["commit"]
            or saved["acceptance"] != record["id"]
            or saved["evidence"][record["id"]]["digest"] != taskreport.identity(record)):
        raise DataError("Unrelated security receipt.")
    runs = validate_runs(receipt, saved)
    _history(address, saved, data, runs, False)
    security = None
    if securityreview.ROLE in runs:
        scope = saved.get("security")
        security = securityreview.evaluate(runs[securityreview.ROLE], scope) if scope else securityreview.missing()
    acceptance = acceptanceverify.evaluate(runs[acceptanceverify.ROLE], saved.get("verification"), file.parent, record["criteria"])
    return Verification(_invocations(saved["host"], runs), security, acceptance)


def status(repo, address, snapshot, criteria):
    file = _file(address, snapshot)
    if not file.exists():
        return Verification()
    try:
        if file.is_symlink():
            raise DataError("Unsafe delegation evidence.")
        verified = verify(repo, address, snapshot, read_json_file(file), criteria)
        note = (f"Rechecked original receipt for {snapshot['acceptance']}. The candidate, policy, definitions and reports match. "
                "No new review ran or cost was added.")
        return verified._replace(lines=(*verified.lines, note))
    except (OSError, TugError):
        return Verification(("Delegation unverified. Check the signed receipt, current reports and approved host definitions.",))
