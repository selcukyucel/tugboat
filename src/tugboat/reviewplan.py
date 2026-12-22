"""Plan independent reviews from approved team policy and committed changes."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import NamedTuple

from tugboat import formats, globmatch, paths, teamcopy
from tugboat.errors import DataError, TugError
from tugboat.gitrun import git
from tugboat.strict_json import MAX_BYTES, parse_json
from tugboat.validate import require_exact_fields, require_list, validate_glob

FILE = "permissions/security-review.json"
SCHEMA = "tug.security-review/1"
POLICY_GAP = "Team policy is missing or invalid. Check the team repository and run tug sync."
# Team rules can extend these checks, but cannot remove them.
RULES = {
    "authentication": r"auth(?!ori[sz])|login|sign[-_ ]?in|session|identity|password|passkey",
    "permissions": r"authori[sz]|permission|access[-_ ]?control|entitlement|privilege|isadmin|rbac|acl\b",
    "secrets": r"secret|token|bearer|access[-_ ]?key|credential|api[-_ ]?key|private[-_ ]?key|keystore|\.env|\.pem",
    "personal data": r"personal|privacy|user[-_ ]?profile|contact|analytics|pii|email|phone|location|address|birthdate|user[-_ ]?data",
    "payments": r"payment|billing|credit[-_ ]?card|invoice|checkout|cardnumber|stripe|purchase|wallet",
    "network": r"network|https?|fetch\(|urllib|requests\.|urlrequest|webview|socket|endpoint|urlsession|retrofit|\btls\b|certificate|firewall|cors",
    "dependencies": r"dependenc|\.lock|lock\.ya?ml|gradle|package[.-]|podfile|gemfile|requirements|pyproject|go\.mod|cargo\.toml|pom\.xml|libs\.versions",
    "CI": r"\.github/|\.gitlab|jenkins|circleci|buildkite|azure-pipelines|fastlane|(^|/)ci[./]",
    "agent permissions": r"agents?\b|\.claude|\.codex|copilot|mcp[-_.]|hooks?/",
    "policy": r"polic(y|ies)|protected[-_]paths|codeowners|\.tugboat|security[-_]review",
}


def validate(data: object) -> dict:
    if not isinstance(data, dict):
        raise DataError("security review policy must be an object")
    require_exact_fields(data, required=frozenset({"schema", "always", "paths"}), label="security review policy")
    if data["schema"] != SCHEMA or type(data["always"]) is not bool:
        raise DataError(f"expected {SCHEMA} and a boolean always field")
    for pattern in require_list(data["paths"], "security review paths", maximum=100):
        if validate_glob(pattern, "security review path").split("/").count("**") > 1:
            raise DataError("use at most one ** per security review path")
    return data


class Plan(NamedTuple):
    revision: str
    matches: tuple[tuple[str, str], ...]
    reasons: tuple[str, ...]

    @property
    def roles(self) -> tuple[str, ...]:
        if self.matches or self.reasons:
            return formats.REVIEW_ROLES
        return tuple(role for role in formats.REVIEW_ROLES if role != "security-reviewer")

    def lines(self) -> list[str]:
        lines = ["Required roles: reviewer and acceptance-verifier.", f"Security policy: {SCHEMA} at {self.revision}."]
        if "security-reviewer" in self.roles:
            lines.append("Security review required: security-reviewer.")
            lines.extend(self.reasons)
            lines.extend(f"  {rule}: {json.dumps(path)}" for rule, path in self.matches)
        else:
            lines.append("Security review skipped by policy. No sensitive rule matched.")
        return lines


def changed_files(repo: Path, base: str, commit: str) -> tuple[str, ...]:
    """Keep both names of a rename, even when Git would combine the entries."""
    names = git("diff", "--name-only", "--no-renames", "--ignore-submodules=none", "-z",
                base, commit, "--", cwd=repo)
    return tuple(path for path in names.split("\0") if path)


def evaluate(address, files: tuple[str, ...], *, candidate: tuple[Path, str, str] | None = None) -> Plan:
    """Read policy directly from the fetched team commit, never from app files."""
    revision = "unavailable"
    reasons = []
    patterns = []
    try:
        clone = paths.team_repo_clone(address)
        revision = teamcopy.approved_revision(clone)
        blob = f"{revision}:{FILE}"
        if int(git("cat-file", "-s", blob, cwd=clone)) > MAX_BYTES:
            raise DataError("policy too large")
        policy = validate(parse_json(git("cat-file", "blob", blob, cwd=clone)))
        patterns = policy["paths"]
        if policy["always"]:
            reasons.append("Team policy requires review for every change.")
    except TugError:
        reasons.append(POLICY_GAP)

    return for_scope(revision, files, patterns, reasons, candidate=candidate)


def for_scope(revision, files, patterns, reasons, *, candidate=None) -> Plan:
    """Apply Core checks and validated path extensions to a specific checkout."""
    changes = [""] * len(files)
    if candidate:
        repo, base, commit = candidate
        try:
            patch = git("diff", "--no-ext-diff", "--no-textconv", "--no-color", "--no-renames",
                        "--ignore-submodules=none", "-U0", base, commit, "--", cwd=repo)
            sections = re.split(r"(?m)^diff --git ", patch)[1:]
            if len(sections) != len(files):
                raise DataError("uncertain file list")
            changes = sections
        except TugError:
            reasons.append("Tugboat could not inspect the complete diff.")
    if not files:
        reasons.append("The change scope is unknown.")
    matches = []
    for path, section in zip(files, changes):
        if (not path or path.startswith("/") or ".." in path.split("/") or "\ufffd" in path + section or not path.isprintable()
                or "\x00" in section or (section and "\n@@" not in section)
                or re.search(r"(?m)^(Binary files |[+-]Subproject commit |.*mode 120000)", section)):
            matches.append(("uncertain scope", path))
        content = path + "\n" + "\n".join(line for line in section.splitlines() if line.startswith(("+", "-")))
        for rule, pattern in RULES.items():
            if re.search(pattern, content, re.IGNORECASE):
                matches.append((rule, path))
        for pattern in patterns:
            if globmatch.matches(pattern, path):
                matches.append((f"team path {pattern}", path))
    return Plan(revision, tuple(matches), tuple(reasons))
