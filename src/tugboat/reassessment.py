"""Compare only the facts named in a proposal or assumption. Never fetch or post."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tugboat import records, recordverify, storychanges
from tugboat.address import TeamRepoAddress
from tugboat.confirmation import digest
from tugboat.errors import DataError, TugError
from tugboat.recordstore import Stored, record_path
from tugboat.strict_json import read_json_file
from tugboat.validate import require_list, require_object, require_text, require_unique, validate_date, validate_slug

UNKNOWN = "unknown"


def watch(raw: object, task: dict[str, str], *, assumptions: bool = False) -> list[str]:
    result = []
    for item in require_list(raw, "watch", maximum=30):
        name = require_text(item, "watched input", 230)
        kind, _, value = name.partition(":")
        if name in ("description", "criteria", "commit"):
            pass
        elif kind in ("criterion", "evidence") and re.fullmatch("[1-9][0-9]{0,2}", value):
            pass
        elif kind == "dependency":
            records._task({"key": value, "tracker": task["tracker"]}, "dependency")
            if value.casefold() == task["key"].casefold():
                raise DataError("a story cannot depend on itself")
        elif kind == "check":
            validate_slug(value, "check", 60)
        elif kind == "date":
            validate_date(value, "review date")
        elif kind == "assumption" and assumptions:
            records._record_id(value, "assumption ID")
        else:
            raise DataError("unknown watched input. Use description, criteria, criterion:N, evidence:N, dependency:KEY, check:NAME, commit or date:YYYY-MM-DD")
        result.append(name)
    return require_unique(result, "watch")


def baseline(raw: object, names: list[str]) -> dict[str, str]:
    saved = require_object(raw, "input snapshot")
    if set(saved) != set(names):
        raise DataError("the snapshot must match the watched inputs")
    sha = "[0-9a-f]{64}"
    patterns = {
        "description": sha, "criteria": sha, "criterion": f"absent|{sha}",
        "dependency": "open|done|absent", "commit": "[0-9a-f]{40}|" + sha, "date": "before|due",
        "check": f"(passed|failed|blocked|untested):{sha}",
        "evidence": f"absent|(met|not-met|blocked|not-applicable|unverified):{sha}:{sha}",
        "assumption": f"(confirmed|disproved|outdated):{sha}",
    }
    for name, value in saved.items():
        pattern = patterns[name.partition(":")[0]]
        if not isinstance(value, str) or not re.fullmatch(f"unknown|{pattern}", value):
            raise DataError("invalid input snapshot")
    return dict(saved)


def changes(before: dict[str, str], after: dict[str, str]) -> tuple[list[str], list[str]]:
    changed, missing = [], []
    for name, old in before.items():
        new = after.get(name, UNKNOWN)
        if UNKNOWN in (old, new):
            missing.append(name)
        elif old != new:
            def short(value: str) -> str:
                return value.split(":")[0] if ":" in value else value[:12]

            detail = f"{short(old)} to {short(new)}" if short(old) != short(new) else "new evidence"
            changed.append(f"{name} changed ({detail})")
    return changed, missing


def blockers(snapshot: dict[str, str]) -> list[str]:
    return [k for k, v in snapshot.items() if v in (UNKNOWN, "due", "absent")
            or (k.startswith("check:") and not v.startswith("passed:"))
            or (k.startswith("evidence:") and not v.startswith("met:"))
            or (k.startswith("assumption:") and not v.startswith("confirmed:"))]


class Inputs:
    def __init__(self, address: TeamRepoAddress, checkout: Path | None, task: dict[str, str], repo: str,
                 commit: str | None, kept: list[Stored], checked: recordverify.Checked, partial: bool,
                 revision: str | None = None, *, check_team_revision: bool = True):
        self.address, self.checkout, self.task = address, checkout, task
        self.repo = repo.casefold()
        self.commit, self.partial, self.revision = commit, partial, revision
        self.check_team_revision = check_team_revision
        self.published = checked.published
        self.records = [s.record for s in kept if s.record["repo"].casefold() == repo.casefold()
                        and s.record["task"]["tracker"] == task["tracker"]
                        and s.record["task"]["key"].casefold() == task["key"].casefold()]
        self._tracker = None
        self._criteria = None
        self._assumptions = None

    def _story(self, name: str) -> str:
        if self._tracker is None:
            target = storychanges.observation_file(self.address, self.task["tracker"], self.task["key"])
            self._tracker = storychanges._previous(target, latest=True)
        if name == "description":
            value = self._tracker.get(name)
            return value if isinstance(value, str) else UNKNOWN
        links = self._tracker.get("links")
        if not isinstance(links, dict):
            return UNKNOWN
        key = name.partition(":")[2].casefold()
        ids = [digest([kind, key]) for kind in ("depends-on", "blocked-by")]
        states = {links[i] for i in ids if i in links}
        if not states:
            return "absent"
        return next((s for s in ("open", "done") if states == {digest(s)}), UNKNOWN)

    def _requirements(self, name: str, previous: str | None) -> str:
        from tugboat import acceptance
        if self.checkout is None:
            return UNKNOWN
        if self._criteria is None:
            if acceptance.observation(self.checkout, self.task) is None:
                return UNKNOWN
            path = acceptance._observation_file(self.checkout, self.task)
            self._criteria = require_object(read_json_file(path), "criteria observation") if path.is_file() else {}
        items = self._criteria.get("items")
        if not isinstance(items, list) or not items or not all(isinstance(i, str) and re.fullmatch("[0-9a-f]{64}", i) for i in items):
            return UNKNOWN
        if name == "criteria":
            return digest(sorted(items))
        # A renumbered criterion still has the same text.
        if previous in items:
            return previous
        number = int(name.split(":")[1])
        return items[number - 1] if number <= len(items) else "absent"

    def _evidence(self, name: str, previous: str | None) -> str:
        from tugboat import taskstate

        if self.partial or not self.commit:
            return UNKNOWN
        earlier = previous.split(":")[1] if previous and ":" in previous else None
        requirement = self._requirements(name, earlier)
        if requirement in (UNKNOWN, "absent"):
            return requirement
        reports = [r for r in self.records if r.get("report") == records.ACCEPTANCE and r["commit"] == self.commit]
        if not reports:
            return UNKNOWN
        latest = max(datetime.fromisoformat(r["at"]) for r in reports)
        candidates = [r for r in reports if datetime.fromisoformat(r["at"]) == latest]
        if len(candidates) != 1:
            return UNKNOWN
        report = candidates[0]
        matching = [c for c in report["criteria"] if taskstate.criteria_digest([c["text"]]) == requirement]
        if len(matching) != 1 or report["team_repo_revision"] != self.revision:
            return UNKNOWN
        criterion = matching[0]
        if criterion["status"] == records.MET and record_path(report) not in self.published:
            return UNKNOWN
        # A report about another criterion can repeat this evidence unchanged.
        return ":".join([criterion["status"], requirement, digest([self.commit, criterion["evidence"]])])

    def _check(self, name: str) -> str:
        if self.partial or not self.commit:
            return UNKNOWN
        matching = [(datetime.fromisoformat(r["at"]), r, c) for r in self.records
                    if r.get("report") == records.CHECKS and r["commit"] == self.commit
                    for c in r["checks"] if c["name"] == name]
        if not matching:
            return UNKNOWN
        latest = max(at for at, _, _ in matching)
        results = [(r, c) for at, r, c in matching if at == latest]
        if len(results) != 1:
            return UNKNOWN
        r, c = results[0]
        if ((self.check_team_revision and r["team_repo_revision"] != self.revision)
                or (c["status"] == records.PASSED and record_path(r) not in self.published)):
            return UNKNOWN
        return c["status"] + ":" + digest([r["id"], r["commit"], c])

    def read(self, name: str, previous: str | None = None) -> str:
        kind, _, value = name.partition(":")
        if name == "commit":
            return self.commit or UNKNOWN
        if kind == "date":
            return "due" if datetime.now(timezone.utc).date().isoformat() >= value else "before"
        if kind == "check":
            return self._check(value)
        if kind == "evidence":
            return self._evidence(name, previous)
        if kind == "assumption":
            from tugboat import assumptions
            if self._assumptions is None:
                self._assumptions = assumptions.states(self)
            item = self._assumptions.get(value)
            if not item or not item.shared or self.partial or item.status == "unverified":
                return UNKNOWN
            return item.status + ":" + item.reference
        if kind in ("criteria", "criterion"):
            return self._requirements(name, previous)
        return self._story(name)

    def snapshot(self, names: list[str], previous: dict[str, str] | None = None) -> dict[str, str]:
        result = {}
        for name in names:
            try:
                result[name] = self.read(name, (previous or {}).get(name))
            except (TugError, OSError):
                result[name] = UNKNOWN
        return result
