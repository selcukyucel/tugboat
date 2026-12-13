"""Preview decision authority from the team's last fetched main revision.

No proposal, task claim, answer, or caller-supplied identity is an approval.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from tugboat import formats, frontmatter, records, secretscan, teamcopy
from tugboat.errors import DataError, TugError
from tugboat.gitrun import git
from tugboat.questionstate import Question
from tugboat.strict_json import MAX_BYTES, canonical_json, parse_json
from tugboat.validate import require_choice, require_exact_fields, require_list, require_object, require_unique, validate_repo_ref, validate_slug

FILE = "permissions/decision-authority.json"
SCHEMA = "tug.decision-authority/1"


def _accounts(raw: object, label: str, minimum: int = 0) -> list[str]:
    accounts = [records._login(account, label).casefold() for account in require_list(raw, label, minimum=minimum, maximum=50)]
    return require_unique(accounts, label)


def validate(raw: object, profile: dict[str, Any] | None) -> dict[str, Any]:
    data = require_object(raw, "decision policy")
    require_exact_fields(data, required=frozenset({"schema", "roles", "rules"}),
                         optional=frozenset({"confirmation"}), label="decision policy")
    if data["schema"] != SCHEMA:
        raise DataError(f"expected {SCHEMA}")
    if not profile:
        raise DataError("a decision policy needs a project profile")
    if any(secretscan.find(text) for text in records.text_values(data)):
        raise DataError("the decision policy contains sensitive text")
    repos = {entry["github"].casefold(): entry["platform"] for entry in profile["app_repos"]}
    roles = {}
    for value in require_list(data["roles"], "roles", minimum=1, maximum=100):
        role = require_object(value, "role")
        require_exact_fields(role, required=frozenset({"name", "accounts"}),
                             optional=frozenset({"substitutes", "escalate_to"}), label="role")
        name = validate_slug(role["name"], "role name")
        if name in roles:
            raise DataError(f"duplicate role {name}")
        accounts = _accounts(role["accounts"], "accounts", 1)
        substitutes = _accounts(role.get("substitutes", []), "substitutes")
        if set(accounts).intersection(substitutes):
            raise DataError(f"role {name} repeats an account as a substitute")
        target = validate_slug(role["escalate_to"], "escalate_to") if "escalate_to" in role else None
        roles[name] = {"accounts": accounts, "substitutes": substitutes, "escalate_to": target}

    for name in roles:
        seen = set()
        target = name
        while target:
            if target not in roles:
                raise DataError(f"unknown escalation role {target}")
            if target in seen:
                raise DataError(f"circular escalation route at {target}")
            seen.add(target)
            target = roles[target]["escalate_to"]

    rules = {}
    assigned = set()
    for value in require_list(data["rules"], "rules", minimum=1, maximum=500):
        rule = require_object(value, "decision rule")
        require_exact_fields(rule, required=frozenset({"type", "repo", "mode", "roles"}),
                             optional=frozenset({"final_role", "exceptions"}), label="decision rule")
        kind = validate_slug(rule["type"], "decision type")
        repo = validate_repo_ref(rule["repo"], "decision repository").casefold()
        if repo not in repos:
            raise DataError(f"{repo} is outside the approved project profile")
        if (kind, repo) in rules:
            raise DataError(f"duplicate {kind} rule for {repo}")
        mode = require_choice(rule["mode"], "decision mode", frozenset({"one", "all", "final"}))
        required = require_unique([validate_slug(r, "required role") for r in
                                   require_list(rule["roles"], "required roles", minimum=1, maximum=50)], "required roles")
        if ("final_role" in rule) != (mode == "final"):
            raise DataError("only final mode requires a final_role")
        final = validate_slug(rule["final_role"], "final role") if mode == "final" else None
        if any(r not in roles for r in required) or (final and final not in roles):
            raise DataError(f"{kind} for {repo} names an unknown role")
        rules[kind, repo] = {"mode": mode, "roles": required, "final": final}
        if "exceptions" in rule:
            from tugboat import risks

            exceptions = risks.allowed(rule["exceptions"], repos[repo])
            for pair in exceptions:
                if (repo, pair) in assigned:
                    raise DataError("each permitted exception needs one authority per repository")
                assigned.add((repo, pair))
            rules[kind, repo]["exceptions"] = exceptions
    confirmation = require_choice(data.get("confirmation", "off"), "confirmation", frozenset({"off", "ssh"}))
    return {"roles": roles, "rules": rules, "confirmation": confirmation}


def _approved(clone: Path, revision: str) -> dict[str, Any] | None:
    # Pin the marker, profile and policy to the same Git tree. Ignore pending proposals.
    if not git("ls-tree", revision, "--", FILE, cwd=clone):
        return None

    def read(path: str) -> str:
        info = git("ls-tree", "-l", revision, "--", path, cwd=clone).split()
        if len(info) < 4 or info[0] not in {"100644", "100755"} or int(info[3]) > MAX_BYTES:
            raise DataError(f"{path} must be a regular file of at most {MAX_BYTES} bytes")
        return git("show", f"{revision}:{path}", cwd=clone)

    def document(path: str) -> Any:
        return parse_json(read(path))

    contract = formats.contract_of(formats.validate_marker(document("tugboat.json")))
    profile = formats.validate_profile(document("profile.json"))
    if profile["schema"] != f"tug.profile/{contract}":
        raise DataError("the approved profile does not match the team repository contract")
    policy = validate(document(FILE), profile)
    for identifier in {key for rule in policy["rules"].values() for key, _ in rule.get("exceptions", ())}:
        from tugboat import risks

        path = f"policies/{formats.rule_scope(identifier)}/{identifier}.md"
        rule = formats.validate_rule(*frontmatter.parse(read(path)), contract=contract)
        if rule["id"] != identifier or not risks.eligible(rule):
            raise DataError(f"{identifier} is not an eligible adopted rule")
    return policy


def suggest_roles(clone: Path, account: str) -> list[str]:
    """Names for onboarding only. Role preferences never enter decision checks."""
    policy = _approved(clone, teamcopy.approved_revision(clone))
    if not policy:
        return []
    return [name for name, role in policy["roles"].items() if account.casefold() in role["accounts"]]


def _contacts(roles: dict[str, Any], name: str) -> str:
    role = roles[name]
    text = f"{name}: " + ", ".join(role["accounts"])
    if role["substitutes"]:
        text += ". Possible substitutes: " + ", ".join(role["substitutes"])
    while role["escalate_to"]:
        target = role["escalate_to"]
        role = roles[target]
        text += f". Escalate to {target}: " + ", ".join(role["accounts"])
    return text


def line(value: object, label: str) -> str:
    text = records._line(value, label, 500)
    if not text.isprintable() or secretscan.find(text) or secretscan.looks_like_transcript(text):
        raise DataError(f"{label} must contain visible text without secrets or transcripts")
    return text


def proposal(raw: object) -> dict[str, Any]:
    data = require_object(raw, "proposal")
    require_exact_fields(data, required=frozenset({"key", "question_id", "type", "terms", "reason", "repos", "conditions"}),
                         optional=frozenset({"watch", "exception"}), label="proposal")
    key = records._line(data["key"], "story key", 200)
    identifier = records._record_id(data["question_id"], "question ID")
    kind = validate_slug(data["type"], "decision type")
    repos = require_unique([validate_repo_ref(repo, "proposal repo").casefold() for repo in
                            require_list(data["repos"], "proposal repos", minimum=1, maximum=50)], "proposal repos")
    conditions = []
    for raw_condition in require_list(data["conditions"], "conditions", maximum=50):
        item = require_object(raw_condition, "condition")
        require_exact_fields(item, required=frozenset({"repo", "commit", "role", "evidence"}),
                             optional=frozenset({"check"}), label="condition")
        repo = validate_repo_ref(item["repo"], "condition repo").casefold()
        if repo not in repos:
            raise DataError("the condition is outside the proposed scope")
        condition = {"repo": repo, "commit": records._revision(item["commit"], "candidate commit"),
                     "role": validate_slug(item["role"], "evidence role"), "evidence": line(item["evidence"], "required evidence")}
        if "check" in item:
            condition["check"] = validate_slug(item["check"], "check name", 60)
        conditions.append(condition)
    extra = {}
    if "exception" in data:
        from tugboat import risks

        if len(repos) != 1:
            raise DataError("an exception covers exactly one repository")
        extra["exception"] = risks.validate(data["exception"])
        if any(c["commit"] != extra["exception"]["commit"] for c in conditions):
            raise DataError("conditions must cover the same exception commit")
    if "watch" in data:
        from tugboat import reassessment

        task = {"tracker": "github-projects" if "#" in key else "jira", "key": key}
        extra["watch"] = reassessment.watch(data["watch"], task, assumptions=True)
        if not extra["watch"]:
            raise DataError("name at least one watched input")
    return {**extra, "key": key, "question_id": identifier, "type": kind,
            "terms": line(data["terms"], "terms"), "reason": line(data["reason"], "reason"),
            "repos": sorted(repos), "conditions": conditions}


def _terms(raw: object, question: Question, kind: str, scope: list[str]) -> dict[str, Any]:
    data = proposal(raw)
    if (data["key"], data["question_id"], data["type"]) != (question.key, question.identifier, kind):
        raise DataError("the proposal names a different story, question or decision type")
    if not set(data["repos"]).issubset(scope):
        raise DataError("the proposal extends beyond the question scope")
    return data


def review(clone: Path, item: Question, decision_type: str, draft: object | None = None, *, partial: bool = False,
           inputs=None) -> str:
    """Read-only routing and review. A reference identifies the terms without approving them."""
    kind = validate_slug(decision_type, "decision type")
    if not item.details:
        raise TugError("the original question and its summaries are unavailable")
    revision = teamcopy.approved_revision(clone)
    policy = _approved(clone, revision)
    scope = sorted(repo.casefold() for repo in item.details["repos"])
    proposal = _terms(draft, item, kind, scope) if draft is not None else None
    lines = [f"Decision review for {item.key} / {item.identifier} ({kind})", f"Question: {item.details['text']}",
             f"Scope: {item.details['scope']}", f"Last fetched team revision: {revision}"]
    incomplete = partial or item.status == "unverified" or not any(e["question"]["action"] == "open" for e in item.events)
    if incomplete:
        lines.append("Incomplete history. Check the shared records before deciding.")
    if item.status == "conflict":
        lines.append("Conflicting answers remain unresolved.")
    for event in item.events:
        if event["question"]["action"] == "respond":
            lines.append(f"Reported by {event['author']} ({event['id']}): {event['question']['answer']}")
    basis = {}
    if proposal:
        if "watch" in proposal:
            from tugboat import reassessment

            basis = inputs.snapshot(proposal["watch"]) if inputs else dict.fromkeys(proposal["watch"], reassessment.UNKNOWN)
            lines.extend(f"Watch {name}: {value}" for name, value in basis.items())
            if blocked := reassessment.blockers(basis):
                lines.append("Approval needs verified inputs: " + ", ".join(blocked))
        lines.extend([f"Proposed terms: {proposal['terms']}", f"Reason: {proposal['reason']}"])
    if not policy:
        lines.append(f"Authority unknown. The approved team revision has no {FILE}.")
    roles = policy["roles"] if policy else {}
    for repo in scope:
        if proposal and repo not in proposal["repos"]:
            lines.append(f"{repo}: outside this proposal. Still pending.")
            continue
        rule = policy["rules"].get((kind, repo)) if policy else None
        if not rule:
            lines.append(f"{repo}: no assigned authority for {kind}.")
        else:
            mode = {"one": "One listed account can decide.", "all": "Every listed role must agree.",
                    "final": "Each listed role reviews before the final decision."}[rule["mode"]]
            lines.append(f"{repo}: {mode}")
            if inputs and repo == inputs.repo and ("exceptions" in rule or proposal and "exception" in proposal):
                from tugboat import risks

                lines.extend(risks.preview(rule, proposal, inputs))
            lines.extend("  " + _contacts(roles, role) for role in rule["roles"])
            if rule["final"]:
                lines.append("  Final decision by " + _contacts(roles, rule["final"]))
        for number, condition in enumerate(proposal["conditions"] if proposal else (), 1):
            if condition["repo"] == repo:
                name = condition["role"]
                contact = _contacts(roles, name) if name in roles else f"{name}: authority unknown"
                check = condition.get("check", "add a check name before signing")
                label = "Required evidence" if item.decision_lines else "Pending evidence"
                lines.append(f"  {label} {number} for {condition['commit']}: {condition['evidence']} ({contact}, {check})")
    if proposal:
        context = {"team_revision": revision, "task": item.events[0]["task"], "id": item.identifier, "type": kind,
                   "history": list(item.events), "incomplete": incomplete, "proposal": proposal}
        if basis:
            context["basis"] = basis
        lines.append("Review reference: " + hashlib.sha256(canonical_json(context).encode()).hexdigest())
    if item.decision_lines:
        lines.append("Preview only. The shared decision history follows separately.")
    else:
        lines.append("Preview only. No approval or delegation has been verified.")
    return "\n".join(lines)
