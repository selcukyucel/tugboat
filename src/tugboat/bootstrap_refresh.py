"""Compare accepted snapshots locally. Only unchanged modules can be carried forward."""

from __future__ import annotations

from pathlib import Path

from tugboat import bootstrap_findings as findings
from tugboat import bootstrap_history as history
from tugboat import bootstrap_source as source
from tugboat import note_evidence
from tugboat.errors import TugError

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


def compare(repo: Path, ctx: dict, plan: dict, files: list[dict], guide: dict) -> dict:
    rows = history.records(ctx)
    scope = plan["scope"]
    plan["window"] = history.window(repo, plan)
    plan["sequence"] = len(rows) + 1
    all_modules = modules(files)

    def full(reason: str) -> dict:
        return dict(modules=all_modules, reason=reason, removed=[], duplicate=False)

    prior = next((row for row in reversed(rows) if row["scope"] == scope), None)
    if not prior:
        return full("No accepted run for this exact scope.")
    plan["baseline"] = prior["run"]
    if prior["settings"] != history.settings(plan):
        return full("Analysis settings or tool version changed.")
    try:
        old, excluded = source.inventory(repo, prior["commit"], scope)
        if (source.digest([old, excluded]) != prior["tree"] or len(old) != prior["eligible"]
                or history.window(repo, prior) != prior["window"]):
            return full("The previous source or history window cannot be reproduced.")
        if inputs(repo, prior["commit"]) != inputs(repo, plan["commit"]):
            return full("Dependency files changed.")
        if authorities(ctx, prior["team_revision"]) != authorities(ctx, ctx["revision"]):
            return full("The team profile or permissions changed.")
        approved = {f"knowledge/bootstrap/{key}.md" for key in prior["notes"]}
        intervening = source.read(ctx["clone"], "diff", "--name-only", "-z", "--no-renames",
                                  prior["team_revision"], prior["merged"], "--", "policies", "decisions", "knowledge")
        # The scanner compares guidance text. Evidence metadata governs later delivery.
        if any(p and p.decode("utf-8", "replace") not in approved | {note_evidence.FILE}
               for p in intervening.split(b"\0")):
            return full("Other guidance changed during the earlier review.")
        before = source.guidance(dict(ctx, revision=prior["merged"]))
        if guide["problems"] or before["problems"]:
            return full("Some guidance cannot be checked.")
        by_path = {f["path"]: f for f in files}
        was = {f["path"]: f for f in old}
        paths = was.keys() | by_path.keys()
        changed = {p for p in paths if by_path.get(p) != was.get(p)}
        removed = sorted(was.keys() - by_path.keys())
        reasons = ["source"] if changed else []
        if prior["window"] != plan["window"]:
            left = changed_history(repo, scope, prior["commit"], plan["history"], paths)
            right = changed_history(repo, scope, plan["commit"], plan["history"], paths)
            affected = {p for p in paths if left.get(p) != right.get(p)}
            if affected:
                reasons.append("history")
                changed.update(affected)
        if before != guide:
            affected = {p for p in paths if coverage(before, p) != coverage(guide, p)}
            if affected:
                reasons.append("team guidance")
                changed.update(affected)
        dirty = {index[p]["module"] for index in (was, by_path) for p in changed if p in index}
        if dirty and prior["analysed"] + prior["carried"] != prior["eligible"]:
            return dict(full("The earlier scan excluded source files. Check the full scope."), removed=removed)
        selected = sorted(dirty.intersection(all_modules))
        if not dirty and prior["tree"] != plan["tree"]:
            return full("Snapshot exclusions changed.")
        if dirty and not selected:
            return dict(full("A module disappeared. Check remaining callers."), removed=removed)
        return dict(modules=selected, removed=removed, duplicate=not dirty,
                    reason="Changed " + ", ".join(reasons) if dirty else "Accepted inputs unchanged.")
    except TugError:
        return full("The earlier evidence is unavailable. Check the entire scope.")
