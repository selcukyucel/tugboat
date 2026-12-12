"""Read-only backlog refinement and subtask suggestions from the tracker story."""

from __future__ import annotations

import re
from typing import Any

from tugboat import acceptance, jira, records, secretscan, storyreview
from tugboat.brief import one_line
from tugboat.errors import DataError
from tugboat.validate import require_exact_fields, require_object, require_unique

_PLACEHOLDER = re.compile(r"\b(?:tbd|todo|fixme|tbc|to be (?:confirmed|decided|determined))\b", re.I)
_VAGUE = re.compile(r"\b(?:quickly|fast(?:er)?|soon|large|many|intuitive|user[- ]friendly|seamless(?:ly)?|appropriate(?:ly)?|as needed)\b", re.I)
_NEGATIVE = re.compile(r"\b(?:must not|should not|shall not|do not|never)\s+", re.I)
_POSITIVE = re.compile(r"\b(?:must|should|shall|always)\s+", re.I)


def sensitive(text: str) -> bool:
    return bool(secretscan.find(text)) or secretscan.looks_like_transcript(text)


def display(text: str, limit: int = 150) -> str:
    if sensitive(text):
        return "[sensitive text omitted]"
    return one_line(text, limit)


def _text(value: object, tracker: str, *, source: str | None = None) -> str | None:
    if value is None:
        return None
    if isinstance(value, dict) and tracker == "jira":
        value = jira.document_text(value, source=source)
    if not isinstance(value, str) or len(value) > acceptance.MAX_TEXT:
        raise DataError("provide story text or a Jira document within the story size limit")
    return value.strip()


def _questions(criteria: list[str]) -> tuple[list[str], bool]:
    lines = []
    seen = {}
    repeated = {}
    unresolved = False
    for index, text in enumerate(criteria, 1):
        if _PLACEHOLDER.search(text):
            lines.append(f"Criterion {index}: replace the placeholder with the expected behaviour.")
        if match := _VAGUE.search(text):
            lines.append(f'Criterion {index}: what observable test or limit defines "{match[0]}"?')
        normalized = " ".join(text.casefold().split()).rstrip(".!?")
        if normalized in repeated:
            lines.append(f"Criteria {repeated[normalized]} and {index} repeat the same requirement.")
            unresolved = True
            continue
        repeated[normalized] = index
        negative = bool(_NEGATIVE.search(normalized))
        subject = _POSITIVE.sub("", _NEGATIVE.sub("", normalized))
        if subject in seen:
            earlier, polarity = seen[subject]
            if polarity != negative:
                lines.append(f"Possible conflict between criteria {earlier} and {index}. Which behaviour applies?")
                unresolved = True
        else:
            seen[subject] = (index, negative)
    return lines, unresolved


def _split(title: str, criteria: list[str], platforms: list[str], components: list[str]) -> list[str]:
    """Prefer one split dimension. Never invent a platform/component combination."""
    targets = platforms if len(platforms) > 1 else components if len(components) > 1 else []
    lines = []
    if targets:
        patterns = [re.compile(r"(?<!\w)" + re.escape(name) + r"(?!\w)", re.I) for name in targets]
        assignments = [[n for n, pattern in enumerate(patterns) if pattern.search(text)] for text in criteria]
        for n, name in enumerate(targets):
            numbers = [str(i) for i, matches in enumerate(assignments, 1) if n in matches]
            coverage = "criteria " + ", ".join(numbers) if numbers else "confirm the applicable criteria"
            lines.append(f"- {display(name, 80)} — {display(title)} ({coverage})")
        shared = [str(i) for i, matches in enumerate(assignments, 1) if not matches]
        if shared:
            lines.append("Confirm which subtasks cover criteria " + ", ".join(shared) + ".")
    elif len(criteria) > 1:
        for n, text in enumerate(criteria, 1):
            lines.append(f"- Criterion {n} — {display(text)}")
    else:
        return ["Keep one story. No independent scope was identified."]
    return ["Proposed subtasks. Confirm that each can be tested independently.", *lines]


def review(profile: dict[str, Any], key: str, data: object, *, split: bool = False) -> str:
    key = storyreview.scoped_key(profile, key)
    item = require_object(data, "story refinement")
    require_exact_fields(item, required=frozenset({"key", "title"}),
                         optional=frozenset({"description", "criteria", "links", "platforms", "components"}), label="story refinement")
    if not isinstance(item["key"], str) or item["key"].casefold() != key.casefold():
        raise DataError("the evidence is for a different story")
    title = records._line(item["title"], "story title", 500)
    tracker = profile["tracker"]
    source = tracker.get("criteria_source")
    kind = source["kind"] if source else None
    description = _text(item.get("description"), tracker["kind"], source=kind if kind != "field" else None)
    groups = storyreview.relationships(key, tracker["kind"], item.get("links"))
    platforms, components = [], []
    for name, values in (("platforms", platforms), ("components", components)):
        if item.get(name) is not None:
            values.extend(records._lines(item[name], name, maximum=50, length=100))
            require_unique([v.casefold() for v in values], name)
    lines = [f"{'Story split' if split else 'Backlog refinement'} for {key} — {display(title)} (advisory)"]
    if description is None:
        lines.append("Description unverified.")
    elif not description:
        lines.append("Missing description. What user outcome is required?")
    if _PLACEHOLDER.search(title) or _PLACEHOLDER.search(description or ""):
        lines.append("Resolve the unfinished wording in the title or description.")
    if match := _VAGUE.search(title) or _VAGUE.search(description or ""):
        lines.append(f'Story wording: what measurable result defines "{match[0]}"?')
    if not platforms:
        lines.append("Affected platforms unverified. Which platforms are in scope?")
    criteria = []
    if not source:
        lines.append("Acceptance source unconfigured. Use tug-criteria-source to identify it.")
    else:
        field = source["kind"] == "field"
        if not field and item.get("criteria") is not None:
            raise DataError("the profile uses the description. Supply the configured section or task list there")
        text = _text(item.get("criteria"), tracker["kind"], source="field") if field else description
        if text is None:
            lines.append("Acceptance criteria unverified. Read the configured source.")
        else:
            criteria, notes = acceptance.extract(text, source)
            lines.extend(display(note) for note in notes)
            if not criteria:
                lines.append("Missing acceptance criteria in the configured source. What outcome should a test verify?")
    questions, unresolved = _questions(criteria)
    if criteria:
        lines.extend(f"{n}. {display(text)}" for n, text in enumerate(criteria, 1))
        if len(criteria) == acceptance.MAX_CRITERIA:
            lines.append("At the criteria limit. Check for more requirements.")
        lines.extend(questions)
    if groups is None:
        lines.append("Existing subtasks and prerequisites unverified.")
    else:
        if groups["subtask"]:
            lines.append("Check existing subtasks before splitting: " + ", ".join(k for k, _ in groups["subtask"]))
        for other, state in groups["blocked-by"] + groups["depends-on"]:
            if state != "done":
                lines.append(f"Prerequisite {other} is {state}. Confirm its effect on delivery.")
    if split:
        if unresolved:
            lines.append("Resolve conflicting or repeated criteria before splitting this story.")
        elif not criteria:
            lines.append("Obtain verified acceptance criteria before splitting this story.")
        elif any(_PLACEHOLDER.search(text) for text in criteria):
            lines.append("Resolve placeholders before splitting this story.")
        else:
            lines.extend(_split(title, criteria, platforms, components))
    return "\n".join(lines)
