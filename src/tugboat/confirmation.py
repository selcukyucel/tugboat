"""A personal decision signature, separate from the records publication signature."""

from __future__ import annotations

import hashlib
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from tugboat import decisionpolicy, prompts, records, signing
from tugboat.address import TeamRepoAddress
from tugboat.errors import DataError, TugError
from tugboat.strict_json import canonical_json
from tugboat.validate import require_choice, require_exact_fields, require_int, require_object, validate_date, validate_slug

ACTIONS = ("confirm", "resolve", "evidence", "delegate", "escalate", "defer", "withdraw")
NAMESPACE = "tugboat-decision-v1"
_PROOF = re.compile(r"-----BEGIN SSH SIGNATURE-----\n[A-Za-z0-9+/=\n]+\n-----END SSH SIGNATURE-----\n")


def digest(value: object) -> str:
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


def _hash(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
        raise DataError("expected a SHA-256 reference")
    return value


def proof(value: object) -> str:
    if not isinstance(value, str) or len(value) > 8192 or not _PROOF.fullmatch(value):
        raise DataError("a decision needs a separate SSH confirmation signature")
    return value


def validate(value: object, common: dict[str, Any]) -> dict[str, Any]:
    data = require_object(value, "decision")
    action = require_choice(data.get("action"), "decision action", frozenset(ACTIONS))
    fields = {"action", "opening", "proposal", "role", "reason", "seen"}
    fields.update({
        "confirm": {"choice"}, "resolve": {"choice"}, "evidence": {"condition", "report_id", "report_hash", "check"},
        "delegate": {"to"}, "escalate": {"to"}, "withdraw": {"response"},
        "defer": {"until"} if "until" in data else {"event"},
    }[action])
    optional = frozenset({"via"}) if action == "confirm" else frozenset()
    proposal = decisionpolicy.proposal(data.get("proposal"))
    if "watch" in proposal and action in ("confirm", "resolve") and data.get("choice") in ("approve", "reject"):
        fields.add("basis")
    if "exception" in proposal and action in ("confirm", "resolve") and data.get("choice") == "approve":
        fields.add("failure_hash")
    require_exact_fields(data, required=frozenset(fields), optional=optional, label="decision")
    if proposal["key"] != common["task"]["key"] or common["repo"].casefold() not in proposal["repos"]:
        raise DataError("the proposal does not cover this story and repository")
    seen = require_object(data["seen"], "reviewed events")
    if len(seen) > 500 or common["id"] in seen or common["id"] == proposal["question_id"]:
        raise DataError("invalid decision history")
    result = {"action": action, "opening": _hash(data["opening"]), "proposal": proposal,
              "role": validate_slug(data["role"], "role"), "reason": decisionpolicy.line(data["reason"], "decision reason"),
              "seen": {records._record_id(k, "reviewed event"): _hash(v) for k, v in seen.items()}}
    if "failure_hash" in fields:
        item = proposal["exception"]
        if common["commit"] != item["commit"] or common["at"][:10] > item["review_on"]:
            raise DataError("the exception needs its exact commit and a current or future review date")
        result["failure_hash"] = _hash(data["failure_hash"])
    if "basis" in fields:
        from tugboat import reassessment

        result["basis"] = reassessment.baseline(data["basis"], proposal["watch"])
        if data["choice"] == "approve" and (blocked := reassessment.blockers(result["basis"])):
            raise DataError("cannot approve until these inputs are verified: " + ", ".join(blocked))
    if "via" in data or action == "withdraw":
        field = "via" if "via" in data else "response"
        result[field] = records._record_id(data[field], field)
        if result[field] not in result["seen"]:
            raise DataError("the referenced response must be in the signed history")
    if action == "delegate":
        result["to"] = records._login(data["to"], "substitute").casefold()
    elif action == "escalate":
        result["to"] = validate_slug(data["to"], "escalation role")
    elif action == "defer":
        if "until" in data:
            result["until"] = validate_date(data["until"], "review date")
            if result["until"] <= common["at"][:10]:
                raise DataError("choose a future review date in UTC")
        else:
            result["event"] = decisionpolicy.line(data["event"], "review event")
    elif action == "evidence":
        number = require_int(data["condition"], "condition", minimum=1, maximum=len(proposal["conditions"]))
        condition = proposal["conditions"][number - 1]
        check = validate_slug(data["check"], "check", 60)
        if (condition["repo"] != common["repo"].casefold() or condition["role"] != result["role"]
                or condition.get("check", check) != check):
            raise DataError("the evidence must match the repository, role and check in the condition")
        result.update(condition=number, check=check, report_id=records._record_id(data["report_id"], "check report"),
                      report_hash=_hash(data["report_hash"]))
    elif action in ("confirm", "resolve"):
        choices = {"approve", "reject", "object"} if action == "confirm" else {"approve", "reject"}
        result["choice"] = require_choice(data["choice"], "choice", frozenset(choices))
    return result


def _message(address: TeamRepoAddress, record: dict[str, Any]) -> bytes:
    body = {key: value for key, value in record.items() if key != "proof"}
    return canonical_json({"team": f"{address.host}/{address.slug}".casefold(), "record": body}).encode()


def _ssh(*args: str, message: bytes) -> bytes:
    try:
        proc = subprocess.run(["ssh-keygen", "-Y", *args], input=message, capture_output=True, timeout=signing.SIGN_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise TugError("could not run ssh-keygen to check the decision") from error
    if proc.returncode:
        raise TugError("the separate SSH decision signature failed. Check the signing key, its validity and the team policy.")
    return proc.stdout


def verify(address: TeamRepoAddress, record: dict[str, Any], signers: list[signing.Signer]) -> None:
    # The team must opt in to using its account keys for this separate namespace.
    # Preserve the key validity periods. Never use a date supplied by the writer.
    author = record["author"].casefold()
    lines = []
    for signer in signers:
        if signer.login.casefold() != author:
            continue
        options = [f'namespaces="{NAMESPACE}"', *(v for v in signer.options if v.startswith("valid-"))]
        lines.append(f"{author} {','.join(options)} {signer.key.text}\n")
    if not lines:
        raise TugError("no eligible decision key for this account under the team policy")
    with tempfile.TemporaryDirectory(prefix="tug-decision-") as folder:
        allowed, signature = Path(folder) / "allowed", Path(folder) / "proof"
        allowed.write_text("".join(lines), encoding="ascii")
        signature.write_text(proof(record["proof"]), encoding="ascii")
        _ssh("verify", "-f", str(allowed), "-I", author, "-n", NAMESPACE, "-s", str(signature), message=_message(address, record))


def sign(address: TeamRepoAddress, clone: Path, record: dict[str, Any], signers: list[signing.Signer],
         display: str) -> None:
    setup = signing.machine_setup(clone)
    if not setup.key or not setup.source or signing.login_of(signers, setup.key) != record["author"]:
        raise TugError("a team signing key is required for personal confirmation")
    if not prompts.interactive():
        raise TugError("a person must confirm the decision in an interactive terminal")
    print(display, flush=True)
    action = record["decision"].get("choice", record["decision"]["action"])
    phrase = f"{action} {record['id'][-8:]}"
    try:
        response = input(f"Type {phrase} to sign this decision: ")
    except EOFError:
        response = ""
    if response != phrase:
        raise TugError("confirmation cancelled. No decision was written.")
    with tempfile.TemporaryDirectory(prefix="tug-confirm-") as folder:
        source = setup.source
        if source == "a key written into the Git setting":
            public = Path(folder) / "key.pub"
            public.write_text(setup.key.text + "\n", encoding="ascii")
            source = str(public)
        result = _ssh("sign", "-n", NAMESPACE, "-f", source, message=_message(address, record))
        record["proof"] = proof(result.decode("ascii", errors="replace"))
    verify(address, record, signers)
