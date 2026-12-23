"""Compare accepted snapshots locally. Only unchanged modules can be carried forward."""

from __future__ import annotations

import os
import stat
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from tugboat import bootstrap_findings as findings
from tugboat import bootstrap_history as history
from tugboat import bootstrap_source as source
from tugboat import note_evidence, note_watches
from tugboat.errors import DataError, TugError
from tugboat.strict_json import parse_json

DEPENDENCIES = source.MANIFESTS | {
    "Package.resolved", "Podfile", "Podfile.lock", "Cartfile.resolved", "gradle.lockfile",
    "settings.gradle", "settings.gradle.kts", "gradle.properties", "gradle-wrapper.properties",
    "libs.versions.toml", "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "uv.lock",
    "poetry.lock", "requirements.txt", "Cargo.lock", "go.sum", "pubspec.lock",
}


def modules(files: list[dict]) -> list[str]:
    return sorted({item["module"] for item in files})


def inputs(repo: Path, revision: str) -> dict:
    return {p: oid for p, mode, oid, _ in source.tree(repo, revision)
            if p.split("/")[-1] in DEPENDENCIES and source.clean_path(p)}


def authorities(ctx: dict, rev: str) -> dict:
    return {p: oid for p, mode, oid, _ in source.tree(ctx["clone"], rev)
            if p.startswith("permissions/") or p in ("policies/ai-use.md", "profile.json", "tugboat.json")}


def coverage(guide: dict, path: str) -> list:
    return [item for kind in ("notes", "decisions", "rules") for item in guide[kind] if findings.applies(item, path)]


def changed_history(repo: Path, scope: str, commit: str, depth: int, paths: set[str]) -> dict:
    """Compare changes in the requested window, ignoring commits that never touched a file."""
    if not depth:
        return {}
    revisions = source.read(repo, "rev-list", "--first-parent", f"--max-count={depth}", commit).decode().splitlines()
    previous = {}
    result = {}
    for rev in reversed(revisions):
        current = {p: (mode, blob) for p, mode, blob, _ in source.tree(repo, rev, scope) if p in paths}
        for path in previous.keys() | current.keys():
            if previous.get(path) != current.get(path):
                result.setdefault(path, []).append(current.get(path))
        previous = current
    return result


def moves(repo: Path, before: str, after: str, scope: str, old: dict, new: dict) -> list[list[str]]:
    """Pair unique exact moves first, then use Git's bounded similarity check."""
    removed, added = old.keys() - new.keys(), new.keys() - old.keys()
    departed, arrived = defaultdict(list), defaultdict(list)
    for path in removed:
        departed[old[path]["blob"]].append(path)
    for path in added:
        arrived[new[path]["blob"]].append(path)
    pairs = [[departed[blob][0], arrived[blob][0]] for blob in departed.keys() & arrived.keys()
             if len(departed[blob]) == len(arrived[blob]) == 1]
    if removed and added and (len(pairs) < min(len(removed), len(added))):
        exact_sources, exact_targets = {left for left, _ in pairs}, {right for _, right in pairs}
        entries = source.read(repo, "diff", "--no-ext-diff", "--no-textconv", "--find-renames=50%", "-l1000",
                              "--name-status", "-z", before, after, "--", *([scope] if scope else []))
        fields = iter(entries.decode("utf-8", "replace").rstrip("\0").split("\0") if entries else ())
        for status in fields:
            left = next(fields)
            if status.startswith(("R", "C")):
                right = next(fields)
                if (status.startswith("R") and status != "R100" and left in removed and right in added
                        and left not in exact_sources and right not in exact_targets):
                    pairs.append([left, right])
    return sorted(pairs)


def compare(repo: Path, ctx: dict, plan: dict, files: list[dict], guide: dict,
            prior: dict | None, earlier: dict | None) -> dict:
    scope = plan["scope"]
    plan["window"] = history.window(repo, plan)
    all_modules = modules(files)
    current = plan.get("dependencies")
    today = datetime.now(UTC).date().isoformat()
    expects_dependencies = (earlier is not None or "input_file" in plan
                            or (prior is not None and "input_schema" in prior))
    vanished = missing_dependencies(earlier, current)
    unreadable = expects_dependencies and (current is None or plan.get("input_unreadable"))
    blocked = bool(unreadable or unverified(current, today) or vanished)

    def outcome(reason, selected, paths=(), removed=(), moved=(), *, duplicate=False):
        affected = dependency_changes(earlier, current, set(paths), today)
        return dict(modules=selected, reason=reason, removed=list(removed), moved=list(moved),
                    impacts=affected, blocked=blocked, duplicate=duplicate and not affected and not blocked)

    def full(reason):
        return outcome(reason, all_modules, (f["path"] for f in files))

    if not prior:
        return full("No accepted run for this exact scope.")
    plan["baseline"] = prior["run"]
    if "input_schema" in prior and earlier is None:
        return full("The accepted dependency records are unavailable on this machine.")
    if current is not None and earlier is None:
        return full("No accepted dependency records are available for these inputs.")
    if prior["settings"] != history.settings(plan):
        return full("Analysis settings or tool version changed.")
    try:
        old, excluded = source.inventory(repo, prior["commit"], scope)
        if (source.digest([old, excluded]) != prior["tree"] or len(old) != prior["eligible"]
                or history.window(repo, prior) != prior["window"]):
            return full("The previous source or history window cannot be reproduced.")
        old_locks = inputs(repo, prior["commit"])
        new_locks = inputs(repo, plan["commit"])
        if not ctx.get("local"):
            if authorities(ctx, prior["team_revision"]) != authorities(ctx, ctx["revision"]):
                return full("The team profile or permissions changed.")
            approved = {f"knowledge/bootstrap/{key}.md" for key in prior["notes"]}
            intervening = source.read(ctx["clone"], "diff", "--name-only", "-z", "--no-renames",
                                      prior["team_revision"], prior["merged"], "--", "policies", "decisions", "knowledge")
            if any(p and p.decode("utf-8", "replace") not in approved | {note_evidence.FILE}
                   for p in intervening.split(b"\0")):
                return full("Other guidance changed during the earlier review.")
            before = source.guidance(dict(ctx, revision=prior["merged"]))
            if before["problems"]:
                return full("Some guidance cannot be checked.")
        if guide["problems"]:
            return full("Some guidance cannot be checked.")
        by_path = {f["path"]: f for f in files}
        was = {f["path"]: f for f in old}
        paths = was.keys() | by_path.keys()
        changed = {p for p in paths if by_path.get(p) != was.get(p)}
        removed = sorted(was.keys() - by_path.keys())
        moved = moves(repo, prior["commit"], plan["commit"], scope, was, by_path)
        reasons = ["source"] if changed else []
        if prior["window"] != plan["window"]:
            left = changed_history(repo, scope, prior["commit"], plan["history"], paths)
            right = changed_history(repo, scope, plan["commit"], plan["history"], paths)
            affected = {p for p in paths if left.get(p) != right.get(p)}
            if affected:
                reasons.append("history")
                changed.update(affected)
        if ctx.get("local"):
            guidance_changed = {p for p in paths if p in was and p in by_path
                                and prior["coverage"].get(p) != source.digest(coverage(guide, p))}
        else:
            guidance_changed = {p for p in paths if coverage(before, p) != coverage(guide, p)}
        if guidance_changed:
            reasons.append("local guidance" if ctx.get("local") else "team guidance")
            changed.update(guidance_changed)
        lock_dirs = {note_watches._dependency_directory(p) for p in old_locks.keys() | new_locks.keys()
                     if old_locks.get(p) != new_locks.get(p)}
        lock_paths = {p for p in paths if any(PurePosixPath(p).is_relative_to(d) for d in lock_dirs)}
        changed.update(lock_paths)

        affected = dependency_changes(earlier, current, changed, today)
        patterns = {pattern for item in affected for pattern in item["paths"]}
        dependency_paths = {p for p in paths if patterns and findings.applies({"paths": patterns}, p)}
        dirty = {index[p]["module"] for index in (was, by_path) for p in changed | dependency_paths if p in index}
        if dirty and prior["analysed"] + prior["carried"] != prior["eligible"]:
            return outcome("The earlier scan excluded source files. Check the full scope.", all_modules, changed, removed, moved)
        selected = sorted(dirty.intersection(all_modules))
        if not dirty and prior["tree"] != plan["tree"]:
            return full("Snapshot exclusions changed.")
        if dirty and not selected:
            return outcome("A module disappeared. Check remaining callers.", all_modules, changed, removed, moved)
        reason = "Changed " + ", ".join(reasons) if reasons else ""
        if lock_paths:
            reason += (" · " if reason else "") + "Dependency files changed."
        if affected:
            reason += (" · " if reason else "") + "Finding dependencies need review."
        return outcome(reason or "Accepted inputs unchanged.", selected, changed, removed, moved,
                       duplicate=not dirty)
    except (TugError, OSError):
        return full("The earlier evidence is unavailable. Check the entire scope.")


INPUT_SCHEMA = history.INPUT_SCHEMA
INPUT_KINDS = frozenset({
    "code", "contract", "document", "interview", "decision", "requirement", "policy", "lock", "prompt",
})
INPUT_STATES = frozenset({"current", "missing", "inaccessible", "revoked", "contradictory"})


def read_dependencies(path: Path) -> dict | None:
    """Read metadata from an explicitly selected local export."""
    limit = 512 * 1024
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                return None
            raw = handle.read(limit + 1)
        if len(raw) <= limit:
            return check_dependencies(parse_json(raw.decode()))
    except (TugError, OSError, UnicodeError):
        pass
    return None


def check_dependencies(value: object) -> dict:
    from tugboat.validate import (
        require_choice, require_exact_fields, require_list, require_object, require_unique, validate_date, validate_glob,
    )

    def label(value):
        if (not isinstance(value, str) or not 0 < len(value) <= 240 or value != value.strip()
                or not value.isprintable() or source.sensitive(value)):
            raise DataError("Use short reference labels without private evidence text.")
        return value

    record = require_object(value, "Bootstrap dependencies")
    require_exact_fields(record, required=frozenset({"schema", "inputs", "findings"}), label="Bootstrap dependencies")
    if record["schema"] != INPUT_SCHEMA:
        raise DataError("Unsupported Bootstrap dependency schema.")
    inputs = require_object(record["inputs"], "inputs")
    consumers = require_object(record["findings"], "findings")
    if len(inputs) > 500 or len(consumers) > 500:
        raise DataError("Select up to 500 inputs and 500 findings.")
    for key, item in inputs.items():
        label(key)
        item = require_object(item, "input")
        require_exact_fields(item, required=frozenset({"kind", "state"}), optional=frozenset({
            "revision", "scope", "owner", "verified", "review_by", "location",
        }), label="input")
        require_choice(item["kind"], "input kind", INPUT_KINDS)
        require_choice(item["state"], "input state", INPUT_STATES)
        if item["state"] == "current" and not ("revision" in item or "location" in item):
            raise DataError("A current input needs a revision or a tracked path.")
        for field in {"revision", "scope", "owner", "location"} & item.keys():
            label(item[field])
        if "location" in item:
            source.scope_path(item["location"])
        for field in {"verified", "review_by"} & item.keys():
            validate_date(item[field], field)
    for key, finding in consumers.items():
        label(key)
        finding = require_object(finding, "finding")
        require_exact_fields(finding, required=frozenset({"inputs", "paths", "consumers"}), label="finding")
        refs = require_unique([label(ref) for ref in require_list(finding["inputs"], "finding inputs", maximum=100)], "input")
        if any(ref not in inputs and not native_reference(ref) for ref in refs):
            raise DataError("List missing or revoked inputs with their state.")
        for pattern in require_list(finding["paths"], "finding paths", maximum=100):
            validate_glob(pattern, "finding path")
        for consumer in require_list(finding["consumers"], "finding consumers", maximum=100):
            layer, _, resource = label(consumer).partition("/")
            if layer not in {"organisation", "team", "project"} or not resource:
                raise DataError("Start each consumer with organisation/, team/ or project/.")
    return dict(record)


def native_reference(key: str) -> bool:
    return key.startswith(("organisation/requirement/", "team/requirement/", "project/requirement/"))


def tracked_dependencies(repo: Path, commit: str, path: Path) -> dict | None:
    """Pin only tracked files at the selected commit. Read no dependency text."""
    declared = read_dependencies(path)
    if declared is None:
        return None
    paths = {item["location"] for item in declared["inputs"].values()
             if item["state"] == "current" and "location" in item}
    if not paths:
        return declared
    try:
        tree = {name: (mode, blob) for name, mode, blob, _ in source.tree(repo, commit) if name in paths}
        excluded = source.ignored(repo, sorted(paths))
    except (TugError, OSError):
        tree, excluded = {}, paths
    for item in declared["inputs"].values():
        location = item.get("location")
        if item["state"] != "current" or location is None:
            continue
        if location not in tree:
            item["state"] = "inaccessible" if location in excluded else "missing"
            continue
        mode, blob = tree[location]
        if mode not in ("100644", "100755") or location in excluded:
            item["state"] = "inaccessible"
            continue
        try:
            source.read(repo, "cat-file", "-e", blob, limit=32)
        except (TugError, OSError):
            item["state"] = "inaccessible"
        else:
            item["source_revision"] = blob
    return declared


def layered_dependencies(snapshot) -> dict:
    """Record requirements and the installed resources that explicitly consume them."""
    requirements = {}
    record = dict(schema=INPUT_SCHEMA, inputs={}, findings={})
    for definition in snapshot.effective:
        item = definition.item
        if item.kind != "requirement" or definition.role == "core":
            continue
        key = f"{definition.role}/requirement/{item.id}"
        requirements[item.id] = key
        record["inputs"][key] = dict(kind="requirement", state="current", scope=item.scope,
                                    revision=source.digest([definition.layer, item.enabled, item.category]))
    for definition in snapshot.effective:
        item = definition.item
        refs = sorted({requirements[name] for name, _ in item.requirements if name in requirements})
        if not refs:
            continue
        fields, _ = parse_json(item.content)
        key = f"{definition.role}/{item.kind}/{item.id}"
        record["findings"][key] = dict(inputs=refs, paths=fields.get("project_paths", ["**"]), consumers=[key])
    return record


def combine_dependencies(declared: dict | None, native: dict | None) -> dict | None:
    if declared is None and native is None:
        return None
    inputs = dict((declared or {}).get("inputs", {}))
    findings = dict((declared or {}).get("findings", {}))
    if native:
        inputs = {key: item for key, item in inputs.items() if not native_reference(key)}
        inputs.update(native["inputs"])
        findings.update(native["findings"])
    used = {key for finding in findings.values() for key in finding["inputs"]}
    for key in used - inputs.keys():
        inputs[key] = dict(kind="requirement", state="missing")
    native_inputs = native["inputs"] if native else {}
    for key in native_inputs.keys() - used:
        findings[key] = dict(inputs=[key], paths=["**"], consumers=[key])
    return dict(schema=INPUT_SCHEMA, inputs=inputs, findings=findings)


def missing_dependencies(before: dict | None, after: dict | None) -> set[str]:
    if not before or not after:
        return set()
    used = {key for finding in before["findings"].values() for key in finding["inputs"]}
    return used - after["inputs"].keys()


def unverified(record: dict | None, today: str) -> dict:
    return {key: item for key, item in (record or {}).get("inputs", {}).items()
            if item["state"] != "current" or item.get("review_by", "9999-12-31") <= today}


def binding(plan: dict, key: str, path: str) -> str:
    """Fingerprint only the declared records that can change this finding."""
    if not (record := plan.get("dependencies")):
        return ""
    connected = {name: finding for name, finding in record["findings"].items()
                 if name == key or (finding["paths"] and findings.applies(finding, path))}
    inputs = {ref: record["inputs"][ref] for finding in connected.values() for ref in finding["inputs"]}
    return source.digest([record["schema"], connected, inputs]) if connected else ""


def verify_dependencies(repo: Path, plan: dict, *, revision: str | None = None) -> None:
    if plan.get("refresh", {}).get("blocked"):
        raise DataError("Restore or update the dependency inputs. Run tug bootstrap refresh again.")
    if "input_file" not in plan:
        return
    record = tracked_dependencies(repo, revision or plan["commit"], Path(plan["input_file"]))
    today = datetime.now(UTC).date().isoformat()
    expected = plan.get("declared_dependencies", plan.get("dependencies"))
    if record is None or record != expected or unverified(record, today):
        raise DataError("Dependency inputs changed, are unavailable or need verification. Run tug bootstrap refresh again.")


def dependency_changes(before: dict | None, after: dict | None, paths: set[str], today: str) -> list[dict]:
    """Follow input and path changes to the findings and their resource consumers."""
    old_inputs = before["inputs"] if before else {}
    new_inputs = after["inputs"] if after else {}
    old_findings = before["findings"] if before else {}
    new_findings = after["findings"] if after else {}
    triggers = {}
    for key in old_inputs.keys() | new_inputs.keys():
        old, new = old_inputs.get(key), new_inputs.get(key)
        if new is None:
            reason = "missing"
        elif new["state"] != "current":
            reason = new["state"]
        elif new.get("review_by", "9999-12-31") <= today:
            reason = "review due"
        elif old is None:
            reason = "added"
        else:
            changed = sorted(field for field in old.keys() | new.keys() if old.get(field) != new.get(field))
            names = [field.replace("_", " ") for field in changed]
            reason = ", ".join(names) + " changed" if names else ""
            if "location" in changed:
                reason = "moved" + (f". {reason}" if len(changed) > 1 else "")
        if reason:
            triggers[key] = reason

    impacted = []
    for key in sorted(old_findings.keys() | new_findings.keys()):
        old, new = old_findings.get(key, {}), new_findings.get(key, {})
        refs = set(old.get("inputs", [])) | set(new.get("inputs", []))
        reasons = [f"{ref} · {triggers[ref]}" for ref in sorted(refs & triggers.keys())]
        patterns = sorted(set(old.get("paths", [])) | set(new.get("paths", [])))
        if patterns and any(findings.applies({"paths": patterns}, path) for path in paths):
            reasons.append("Source or scoped guidance changed")
        if old != new:
            reasons.append("Finding scope or consumers changed" if old and new else
                           "Finding added" if new else "Finding missing")
        if reasons:
            consumers = sorted(set(old.get("consumers", [])) | set(new.get("consumers", [])))
            impacted.append(dict(finding=key, consumers=consumers, paths=patterns, reasons=reasons))
    return impacted
