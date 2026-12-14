"""Check changing inputs for a reviewed note without contacting external services."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from functools import cached_property
from pathlib import Path, PurePosixPath
from typing import Any

from tugboat import bootstrap_findings, bootstrap_source as source, formats, paths, teamcopy
from tugboat.address import parse_team_repo_address
from tugboat.errors import DataError, TugError
from tugboat.strict_json import parse_json
from tugboat.validate import require_exact_fields, require_object, validate_date, validate_slug

DIGEST = re.compile(r"[0-9a-f]{64}")
PASSING_CHECK = re.compile(r"passed:[0-9a-f]{64}")
FIELDS = frozenset({"dependencies", "guidance", "tracker_inputs", "review_by"})


def validate(entry: dict) -> None:
    from tugboat import records

    for name in ("dependencies", "guidance"):
        if name in entry and (not isinstance(entry[name], str) or not DIGEST.fullmatch(entry[name])):
            raise DataError(f"invalid {name} digest")
    if "review_by" in entry:
        validate_date(entry["review_by"], "review date")
    if "tracker_inputs" not in entry:
        return
    watch = require_object(entry["tracker_inputs"], "note tracker inputs")
    require_exact_fields(watch, required=frozenset({"task"}), optional=frozenset({"criteria", "checks"}), label="note tracker inputs")
    records._task(watch["task"], "watched story", contract=2)
    if "criteria" in watch and (not isinstance(watch["criteria"], str) or not DIGEST.fullmatch(watch["criteria"])):
        raise DataError("invalid acceptance criteria digest")
    checks = require_object(watch.get("checks", {}), "watched checks")
    if len(checks) > 10 or ("criteria" not in watch and not checks):
        raise DataError("watch criteria, up to ten checks, or both")
    for name, status in checks.items():
        validate_slug(name, "check", 60)
        if not isinstance(status, str) or not PASSING_CHECK.fullmatch(status):
            raise DataError("a watched check needs a published passing result")


def describe(entry: dict) -> list[str]:
    watched = []
    if "dependencies" in entry:
        watched.append("scoped dependencies")
    if "guidance" in entry:
        watched.append("applicable rules and decisions")
    if watch := entry.get("tracker_inputs"):
        key = watch["task"]["key"]
        if "criteria" in watch:
            watched.append(f"acceptance criteria for {key}")
        if checks := watch.get("checks"):
            watched.append(f"published checks for {key} ({', '.join(checks)})")
    if "review_by" in entry:
        watched.append(f"review due {entry['review_by']}")
    return watched


def _dependency_directory(path: str) -> PurePosixPath:
    parts = PurePosixPath(path).parts
    # SwiftPM can keep the app's lockfile inside the Xcode project or workspace.
    if parts[-1] == "Package.resolved":
        for index, part in enumerate(parts[:-1]):
            if part.endswith((".xcodeproj", ".xcworkspace")):
                return PurePosixPath(*parts[:index])
    if parts[-1] in {"libs.versions.toml", "gradle-wrapper.properties"} and "gradle" in parts[:-1]:
        return PurePosixPath(*parts[:parts.index("gradle")])
    return PurePosixPath(path).parent


class Review:
    def __init__(self, repo: Path, github: str, commit: str) -> None:
        self.repo, self.github, self.commit = repo, github.lower(), commit
        self.tracker_reads: dict[tuple[str, str, tuple[str, ...], bool], dict] = {}

    @cached_property
    def _team(self) -> tuple[dict, dict]:
        if not (state := teamcopy.read_state(self.repo)):
            raise DataError("the team copy could not be checked")
        address = parse_team_repo_address(state["team_repo"])
        clone = paths.team_repo_clone(address)
        revision = state["revision"]
        if not isinstance(revision, str) or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", revision):
            raise DataError("the team revision could not be checked")
        marker = formats.validate_marker(parse_json(source.read(clone, "cat-file", "blob", f"{revision}:tugboat.json").decode()))
        profile = formats.validate_profile(parse_json(source.read(clone, "cat-file", "blob", f"{revision}:profile.json").decode()))
        app = next((item for item in profile["app_repos"] if item["github"].lower() == self.github), None)
        if app is None:
            raise DataError("the app is missing from the approved profile")
        context = dict(address=address, clone=clone, revision=revision, app=self.github,
                       platform=app["platform"], contract=formats.contract_of(marker))
        return context, profile

    @cached_property
    def _guidance(self) -> dict:
        guide = source.guidance(self._team[0], include_notes=False)
        if guide["problems"]:
            raise DataError("some approved rules or decisions could not be checked")
        return guide

    @cached_property
    def _dependencies(self) -> dict[str, str]:
        from tugboat import bootstrap_refresh

        return bootstrap_refresh.inputs(self.repo, self.commit)

    @cached_property
    def _dependency_checkout(self):
        from tugboat import note_evidence

        return note_evidence.Checkout(self.repo, set(self._dependencies))

    def _scoped_dependencies(self, files: list[str]) -> dict[str, str]:
        sources = [PurePosixPath(path) for path in files]
        return {path: oid for path, oid in self._dependencies.items()
                if any(file.is_relative_to(_dependency_directory(path)) for file in sources)}

    def committed_dependency_digest(self, files: list[str]) -> str:
        return source.digest(self._scoped_dependencies(files))

    def dependency_digest(self, files: list[str]) -> str:
        relevant = self._scoped_dependencies(files)
        if relevant:
            if self._dependency_checkout.commit != self.commit:
                raise DataError("the checkout changed during dependency review")
            if problem := self._dependency_checkout.problem(relevant):
                raise DataError(problem)
        return source.digest(relevant)

    def guidance_digest(self, files: list[str]) -> str:
        guide = self._guidance
        return source.digest({kind: sorted((row for row in guide[kind] if any(
            bootstrap_findings.applies(row, path) for path in files)), key=lambda row: row["id"])
            for kind in ("rules", "decisions")})

    def tracker(self, task: dict, criteria: bool, checks: list[str]) -> dict:
        context, profile = self._team
        tracker = profile["tracker"]
        if task["tracker"] != tracker["kind"]:
            raise DataError("the watched story uses a different tracker from the approved profile")
        key = (task["tracker"], task["key"], tuple(checks), criteria)
        if key not in self.tracker_reads:
            result: dict[str, Any] = {"task": task}
            if criteria:
                from tugboat import acceptance

                where = tracker["criteria_source"]
                observation = acceptance.note_observation(self.repo, task, where) if where else None
                if observation is None:
                    raise DataError("acceptance criteria need a fresh read from the approved tracker source")
                result["criteria"] = observation.digest
            if checks:
                from tugboat import questionstate, reassessment, recordstore, recordverify, taskstate

                checked = recordverify.load(context["address"], task, read_only=True)
                kept, _ = taskstate.within_window(checked.listing.records)
                partial = checked.listing.cut_short or recordstore.task_path(task).casefold() in questionstate.gaps(checked)
                # Publishing a note changes the team revision. The check still describes its app commit.
                inputs = reassessment.Inputs(context["address"], self.repo, task, self.github, self.commit,
                                             kept, checked, partial, check_team_revision=False)
                result["checks"] = {name: inputs.read(f"check:{name}") for name in checks}
            self.tracker_reads[key] = result
        return self.tracker_reads[key]

    def snapshot(self, entry: dict, *, story: str | None = None, criteria: bool = False,
                 checks: list[str] | None = None, review_by: str | None = None,
                 prior: dict | None = None) -> dict:
        from tugboat import note_evidence, records, taskstart

        if bool(story) != bool(criteria or checks):
            raise DataError("use --story with --criteria, --check, or both")
        files = list(entry["files"])
        result = {**entry, "dependencies": self.dependency_digest(files), "guidance": self.guidance_digest(files)}
        if story:
            context, profile = self._team
            if profile["tracker"]["kind"] == "none":
                if criteria:
                    raise DataError("this app has no tracker for acceptance criteria")
                task = records._task({"tracker": "none", "key": story}, "watched task", contract=2)
            else:
                task = taskstart._task_of(story, context["address"])
            names = [validate_slug(name, "check", 60) for name in checks or []]
            if len(names) > 10 or len(names) != len(set(names)):
                raise DataError("give up to ten distinct checks")
            result["tracker_inputs"] = self.tracker(task, criteria, names)
        elif prior and (watch := prior.get("tracker_inputs")):
            result["tracker_inputs"] = self.tracker(watch["task"], "criteria" in watch, list(watch.get("checks", {})))
        due = review_by if review_by is not None else (prior or {}).get("review_by")
        if due is not None:
            result["review_by"] = validate_date(due, "review date")
        return note_evidence.validate_entry(result)

    def problem(self, entry: dict) -> str | None:
        files = list(entry["files"])
        category = "review date"
        try:
            if "review_by" in entry and entry["review_by"] <= datetime.now(timezone.utc).date().isoformat():
                return f"the review date is due ({entry['review_by']})"
            category = "dependency manifests and lockfiles"
            if "dependencies" in entry and self.dependency_digest(files) != entry["dependencies"]:
                return "dependency manifests or lockfiles changed in scope"
            category = "team rules and decisions"
            if "guidance" in entry and self.guidance_digest(files) != entry["guidance"]:
                return "applicable team rules or accepted decisions changed"
            if "tracker_inputs" in entry:
                expected = entry["tracker_inputs"]
                category = f"criteria or test evidence for {expected['task']['key']}"
                observed = self.tracker(expected["task"], "criteria" in expected, list(expected.get("checks", {})))
                if expected.get("criteria") != observed.get("criteria"):
                    return "the watched acceptance criteria changed"
                for name, digest in expected.get("checks", {}).items():
                    if observed["checks"][name] != digest:
                        return f"the watched check changed or could not be verified ({name})"
        except (OSError, UnicodeError, TugError):
            return f"a watched input could not be verified ({category})"
        return None
