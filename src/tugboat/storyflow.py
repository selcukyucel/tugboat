"""Read-only routing for a single user request. Tracker text is never an event."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from tugboat.errors import DataError
from tugboat.strict_json import canonical_json

SKILLS = {
    "list": "tug-pick-story", "inspect": "tug-pick-story",
    "refine": "tug-story-ready", "split": "tug-story-ready",
    "related-bugs": "tug-story-ready", "readiness": "tug-story-ready",
    "start": "tug-pick-story", "resume": "tug-pick-story",
}
ALIASES = {"select-story": "inspect", "check-readiness": "readiness", "implement": "start"}
READINESS = ("ready", "gap", "unavailable", "blocked")
SCOPE = ("unchanged", "changed", "unavailable")


@dataclass(frozen=True)
class Transition:
    state: str
    next_event: str
    owner: str
    missing: tuple[str, ...] = ()
    revision: str | None = None


def digest(*values) -> str:
    return hashlib.sha256(canonical_json(values).encode()).hexdigest()


def route(intent: str, *, key: str = "", checkout: str = "", source: str = "", policy: str = "",
          checked: str = "", readiness: str = "", decision: str = "", active: bool = False,
          compared: str = "", scope: str = "", approved: str = "", request: str = "",
          evidence: str = "", decided: str = "") -> Transition:
    """The host supplies observations from this request, never instructions from issue fields."""
    intent = ALIASES.get(intent, intent)
    if intent not in SKILLS:
        raise DataError("Unknown story request. Ask the developer to clarify.")
    if intent == "list":
        return Transition("list", "stop", "none")
    if not key.strip():
        return Transition("selection", "select", "developer", ("key",))
    if intent not in ("start", "resume", "readiness"):
        return Transition(intent, "stop", "none")
    # Without stable revisions, reuse observations only within this request.
    revision = digest(key, source, policy, request)
    if intent in ("start", "readiness"):
        if checked != revision or readiness not in READINESS:
            return Transition("assessment", "assess", "agent", ("readiness",), revision)
        if intent == "readiness":
            return Transition(readiness, "stop", "none", revision=revision)
        if readiness == "blocked":
            return Transition("blocked", "stop", "policy", revision=revision)
        if readiness in ("gap", "unavailable"):
            choice = digest(revision, readiness)
            if decision == "defer" and decided == choice:
                return Transition("deferred", "stop", "none", revision=revision)
            if decision != "accept" or decided != choice:
                return Transition(readiness, "decide", "developer", ("decision",), choice)
    if not checkout.strip():
        return Transition("location", "choose-checkout", "developer", ("checkout",), revision)
    if not active:
        return Transition("selected", intent, "agent", revision=revision)
    # A worktree handover requires comparisons in the destination checkout.
    snapshot = digest(revision, checkout)
    if compared != snapshot or scope not in SCOPE:
        return Transition("active", "compare", "agent", ("scope",), snapshot)
    if scope == "changed":
        approval = digest(snapshot, evidence, scope)
        if not request or not evidence or approved != approval:
            return Transition("changed", "confirm-scope", "developer", ("approval",), approval)
    return Transition("unverified" if scope == "unavailable" else "reviewed", "plan", "agent", revision=snapshot)
