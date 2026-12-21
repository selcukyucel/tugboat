"""Read-only comparisons drafted by the agent. Facts use numbers. Choices use stable names."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from tugboat import globmatch, records, reportpage, rules, secretscan, storyreview
from tugboat.errors import DataError
from tugboat.validate import require_choice, require_exact_fields, require_int, require_list, require_object, require_unique, validate_relative_path

_FIELDS = frozenset({"question", "constraints", "facts", "assumptions", "missing", "can_continue",
                     "waiting", "contact", "options", "recommendation"})
_ASPECTS = ("benefit", "cost", "risk", "verify", "reverse")


def _text(value: object, label: str) -> str:
    text = records._line(value, label, 500)
    if reportpage.clean(text) != text or len(text.splitlines()) != 1 or not text.isprintable():
        raise DataError(f"{label} must be one visible line")
    if secretscan.find(text) or secretscan.looks_like_transcript(text):
        raise DataError(f"{label} contains sensitive text")
    return " ".join(text.split())


def _items(value: object, label: str) -> list[str]:
    return [_text(item, label) for item in require_list(value, label, maximum=20)]


def _recommendation(value: object, names: list[str], fact_count: int, missing: list[str]) -> list[str]:
    if value is None:
        if not missing:
            raise DataError("without a recommendation, name the most useful missing fact first")
        return ["No recommendation yet.", f"Find out first: {missing[0]}"]
    item = require_object(value, "recommendation")
    require_exact_fields(item, required=frozenset({"option", "facts", "reason", "reconsider"}), label="recommendation")
    if not isinstance(item["option"], str):
        raise DataError("Replace the option number with the exact permitted option name")
    name = _text(item["option"], "recommended option")
    if name not in names:
        raise DataError("Recommend a permitted option by name")
    number = names.index(name) + 1
    if not fact_count:
        raise DataError("a recommendation needs at least one supplied fact")
    references = require_list(item["facts"], "supporting facts", minimum=1, maximum=fact_count)
    cited = [str(require_int(n, "fact number", minimum=1, maximum=fact_count)) for n in references]
    require_unique(cited, "supporting facts")
    reason = _text(item["reason"], "recommendation reason")
    source = "Fact" if len(cited) == 1 else "Facts"
    lines = [f"Recommendation: {number}. {names[number - 1]}", f"{reason} ({source} {', '.join(cited)})"]

    lines.append("Reconsider if: " + _text(item["reconsider"], "reconsideration condition"))
    return lines


def _checks(option: Mapping[str, Any], required: dict[str, rules.Rule]) -> tuple[list[str], list[str]]:
    """Apply machine-readable prohibitions independently of the agent's reading of prose."""
    checks = require_object(option["checks"], "option checks")
    require_exact_fields(checks, required=frozenset({"constraints", *required}), label="option checks")
    paths = []
    for path in require_list(option["added_paths"], "added paths", maximum=500):
        if _text(path, "added path") != path:
            raise DataError("Use unambiguous whitespace in added paths")
        paths.append(validate_relative_path(path, "added path"))
    conflicts, evidence = [], []
    for key, raw in checks.items():
        check = require_object(raw, "check")
        require_exact_fields(check, required=frozenset({"result", "reason"}), label="check")
        result = require_choice(check["result"], "check result", frozenset({"meets", "conflict", "unknown"}))
        reason = _text(check["reason"], "check reason")
        rule = required.get(key)
        if rule:
            forbidden = [p for p in paths if any(globmatch.matches(pattern, p) for pattern in rule.forbidden_added_paths)]
            if forbidden:
                result, reason = "conflict", "Forbidden added path " + forbidden[0]
        if result == "meets":
            evidence.append(f"  {key}: {reason}")
        else:
            conflicts.append(f"{result} — {reason} [{key}]")
    return conflicts, evidence


def render(profile: dict[str, Any], key: str, given: object, *, policy: rules.RuleSet | None = None) -> str:
    """Check the entire draft before returning any of its text to the terminal."""
    draft = require_object(given, "options draft")
    require_exact_fields(draft, required=frozenset({"story", "comparison"}), label="options draft")
    readiness = storyreview.inspect(profile, key, draft["story"])
    if secretscan.find(readiness):
        raise DataError("story evidence contains sensitive text")
    if draft["comparison"] is None:
        return readiness + "\nNo alternatives requested."

    data = require_object(draft["comparison"], "comparison")
    require_exact_fields(data, required=_FIELDS, optional=frozenset({"challenge", "excluded"}), label="comparison")
    lines = [readiness, "", _text(data["question"], "question"), "Constraints: " + _text(data["constraints"], "constraints")]
    missing = _items(data["missing"], "missing information")
    if "challenge" in data:
        challenge = require_object(data["challenge"], "challenge")
        require_exact_fields(challenge, required=frozenset({"request", "affected"}), label="challenge")
        if not missing:
            raise DataError("a challenge must identify the missing evidence")
        lines.extend(["Request under review: " + _text(challenge["request"], "request"),
                      "Affected components: " + _text(challenge["affected"], "affected components"),
                      "Required checks still apply."])

    facts = require_list(data["facts"], "facts", maximum=20)
    lines.append("Supplied facts:" if facts else "No facts supplied.")
    for n, raw in enumerate(facts, 1):
        fact = require_object(raw, f"fact {n}")
        require_exact_fields(fact, required=frozenset({"text", "source"}), label=f"fact {n}")
        lines.append(f"  {n}. {_text(fact['text'], 'fact')} [{_text(fact['source'], 'source')}]")
    lines.extend("Assumption: " + item for item in _items(data["assumptions"], "assumptions"))
    lines.extend("Missing: " + item for item in missing)
    lines.extend(["Can continue: " + _text(data["can_continue"], "independent work"),
                  "Waiting: " + _text(data["waiting"], "dependent work"),
                  "Suggested contact: " + _text(data["contact"], "contact")])

    excluded = []
    for raw in require_list(data.get("excluded", []), "excluded", maximum=10):
        item = require_object(raw, "excluded option")
        require_exact_fields(item, required=frozenset({"name", "reason", "source"}), label="excluded option")
        excluded.append(_text(item["name"], "excluded name"))
        lines.append(f"Excluded: {excluded[-1]} — {_text(item['reason'], 'reason')} [{_text(item['source'], 'source')}]")

    required = {rule.id: rule for rule in policy.applied if rule.mode == "required" and rule.origin != key} if policy else {}
    names = []
    details = ("evidence", "dependencies", "assumptions")
    for n, raw in enumerate(require_list(data["options"], "options", minimum=1, maximum=10), 1):
        option = require_object(raw, f"option {n}")
        require_exact_fields(option, required=frozenset(("name", "checks", "added_paths", *_ASPECTS)),
                             optional=frozenset(details), label=f"option {n}")
        name = _text(option["name"], f"option {n} name")
        conflicts, evidence = _checks(option, required)
        aspects = [f"  {field.capitalize()}: {_text(option[field], f'option {n} {field}')}"
                   for field in (*_ASPECTS, *details) if field in option]
        if conflicts:
            excluded.append(name)
            lines.append(f"Excluded: {name} — " + ", ".join(conflicts))
            continue
        names.append(name)
        lines.extend(["", f"{len(names)}. {name}", *aspects, *evidence])
    require_unique([name.casefold() for name in names + excluded], "options")
    if len(names) == 1 and not excluded:
        raise DataError("Explain the exclusions when only one option remains")
    lines.append("")
    advice = _recommendation(data["recommendation"], names, len(facts), missing) if names or data["recommendation"] is not None else []
    if not names:
        lines.append("No verified option remains. Resolve the exclusions first.")
    elif policy is None or policy.problems:
        lines.append("No recommendation. Check the synced team rules in the app checkout first.")
    else:
        lines.extend(advice)
    if len(names) > 1:
        lines.append("You can combine choices or suggest another option. This preview grants no approval.")
    elif names and policy and not policy.problems:
        lines.append(f"Only one option passed the supplied checks: {names[0]}. This preview grants no approval.")
    return "\n".join(lines)
