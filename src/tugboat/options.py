"""Read-only comparisons drafted by the agent. References use one-based numbers."""

from __future__ import annotations

from typing import Any

from tugboat import records, reportpage, secretscan, storyreview
from tugboat.errors import DataError
from tugboat.validate import require_exact_fields, require_int, require_list, require_object, require_unique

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
    require_exact_fields(item, required=frozenset({"option", "facts", "reason"}), label="recommendation")
    number = require_int(item["option"], "recommended option", minimum=1, maximum=len(names))
    if not fact_count:
        raise DataError("a recommendation needs at least one supplied fact")
    references = require_list(item["facts"], "supporting facts", minimum=1, maximum=fact_count)
    cited = [str(require_int(n, "fact number", minimum=1, maximum=fact_count)) for n in references]
    require_unique(cited, "supporting facts")
    reason = _text(item["reason"], "recommendation reason")
    source = "Fact" if len(cited) == 1 else "Facts"
    return [f"Recommendation: {number}. {names[number - 1]}", f"{reason} ({source} {', '.join(cited)})"]


def render(profile: dict[str, Any], key: str, given: object) -> str:
    """Check the entire draft before returning any of its text to the terminal."""
    draft = require_object(given, "options draft")
    require_exact_fields(draft, required=frozenset({"story", "comparison"}), label="options draft")
    readiness = storyreview.inspect(profile, key, draft["story"])
    if secretscan.find(readiness):
        raise DataError("story evidence contains sensitive text")
    if draft["comparison"] is None:
        return readiness + "\nNo alternatives requested."

    data = require_object(draft["comparison"], "comparison")
    require_exact_fields(data, required=_FIELDS, optional=frozenset({"challenge"}), label="comparison")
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

    names = []
    for n, raw in enumerate(require_list(data["options"], "options", minimum=2, maximum=10), 1):
        option = require_object(raw, f"option {n}")
        require_exact_fields(option, required=frozenset(("name", *_ASPECTS)), label=f"option {n}")
        name = _text(option["name"], f"option {n} name")
        names.append(name)
        lines.extend(["", f"{n}. {name}"])
        for field in _ASPECTS:
            lines.append(f"  {field.capitalize()}: {_text(option[field], f'option {n} {field}')}")
    require_unique([name.casefold() for name in names], "options")
    lines.append("")
    lines.extend(_recommendation(data["recommendation"], names, len(facts), missing))
    lines.append("You can combine choices or suggest another option. This preview grants no approval.")
    return "\n".join(lines)
