"""Offline configuration provenance. Only export structural data, never document bodies."""

from __future__ import annotations

import re
from collections import defaultdict
from functools import lru_cache
from typing import NamedTuple

from tugboat import apprepo, configlock, globmatch, layers, layersync, observed, permissions, reviewplan, secretscan
from tugboat.errors import TugError
from tugboat.strict_json import parse_json, pretty_json
from tugboat.validate import validate_relative_path


class Controls(NamedTuple):
    hosts: tuple[str, ...]
    gaps: tuple[str, ...]
    compiled: permissions.Compiled | None


def _controls(repo, result):
    hosts, _, gaps = layersync._controls(result)
    if hosts:
        return layersync.plan(repo, result)
    return Controls(hosts, tuple(gaps), None)


def safe_text(text):
    if (not text.isprintable() or secretscan.find(text) or secretscan.looks_like_transcript(text)
            or re.search(r"(?:^|[^\w./-])[/\\]|[A-Za-z]:[/\\]|\.\./|~/", text)):
        return "[redacted]"
    return text


def _key(item):
    return "knowledge:[restricted]" if item.kind == "knowledge" else safe_text(f"{item.kind}:{item.id}")


def _source(definition):
    if definition.item.kind in ("knowledge", "decision"):
        return definition.role
    return safe_text(definition.path)


def _public_command(argv):
    # Only expose known command shapes. Never include options, paths or assignments.
    if argv in (("swift", "test"), ("npm", "test"), ("pytest",)):
        return True
    if (len(argv) == 2 and argv[0] == "make") or (len(argv) == 3 and argv[:2] == ("npm", "run")):
        target = argv[-1]
        return bool(re.fullmatch(r"(?:test|lint|check|build)(?:[-_:][a-z][a-z0-9]{0,23}){0,4}", target)
                    and safe_text(target) == target)
    return False


def _value(item, digest):
    if item.kind == "requirement":
        return item.enabled
    if item.kind == "command":
        if _public_command(item.command):
            return list(item.command)
        return "[redacted] sha256 " + digest
    if item.kind == "agent":
        return {"tools": sorted(safe_text(tool) for tool in item.tools), "sha256": digest}
    if item.kind == "rule":
        return {"mode": item.mode, "status": item.status, "sha256": digest}
    return digest


def _reviews(result, files):
    plan = reviewplan.for_scope("core", files, [], [])
    reasons = sorted({rule for rule, _ in plan.matches} | set(plan.reasons))
    for role, policies in result.policies.items():
        if reviewplan.FILE in policies:
            policy = reviewplan.validate(parse_json(policies[reviewplan.FILE].decode()))
            if policy["always"]:
                reasons.append(f"{role} requires every change")
            elif any(globmatch.matches(pattern, path) for pattern in policy["paths"] for path in files):
                reasons.append(f"{role} path policy matched")
    for definition in result.snapshot.effective:
        item = definition.item
        if item.kind == "requirement" and item.id == "security-review" and item.enabled:
            reasons.append(f"{definition.role} requires security-review")
    return reasons


def snapshot(result, plan, files=(), *, show_project_notes=False) -> dict:
    doc = result.document
    contributors = defaultdict(list)
    overridden = defaultdict(list)
    defaults = defaultdict(list)
    for definition in result.snapshot.contributions:
        if definition.item.kind != "knowledge":
            contributors[_key(definition.item)].append(_source(definition))
    for previous, _ in result.snapshot.replacements:
        if previous.item.kind != "knowledge":
            old = previous.item
            overridden[_key(old)].append(_source(previous))
            if old.kind in ("requirement", "command"):
                defaults[_key(old)].append(_value(old, configlock._digest(old.command)))
    items = {}
    for definition in result.snapshot.effective:
        item = definition.item
        if item.kind == "knowledge":
            # Local inspection only. Keep all note identifiers out of recorded task evidence.
            if not show_project_notes or definition.role != layers.Role.PROJECT:
                continue
            patterns = parse_json(item.content)[0]["paths"]
            if files and not any(globmatch.matches(pattern, path) for pattern in patterns for path in files):
                continue
        if item.kind == "decision":
            fields = parse_json(item.content)[0]
            if fields["status"] != "accepted" or (fields["paths"] and not any(
                    globmatch.matches(pattern, path) for pattern in fields["paths"] for path in files)):
                continue
        key = safe_text(f"knowledge:{item.id}") if item.kind == "knowledge" else _key(item)
        winner = safe_text(definition.path) if item.kind == "knowledge" else _source(definition)
        digest = doc["resolved"][f"{item.kind}:{item.id}"]["sha256"]
        items[key] = dict(layer=definition.role, winner=winner, category=item.category, scope=safe_text(item.scope),
                          value=_value(item, digest), contributors=contributors[key], overridden=overridden[key])
        if defaults[key]:
            items[key]["previous_values"] = defaults[key]
    protected = sum(bool(permissions.match(plan.compiled, path)) for path in files) if plan.compiled else None
    gaps = [g.split("/")[0] + " policy requires a separate check." if "no native control" in g else safe_text(g)
            for g in plan.gaps if "no tool approval" not in g]
    return dict(lock=configlock._digest(doc), snapshot=configlock._digest(doc["resolved"]),
                core=doc["core"], platform=doc["platform"], repo=safe_text(doc["repo"]) if doc["repo"] else None,
                revisions={role: src["commit"] for role, src in doc["sources"].items()},
                active=list(result.snapshot.roles), omitted=[r for r in layers.Role if r not in result.snapshot.roles],
                protected_paths_in_scope=protected if files else None,
                policy_exclusions=[host for host in observed.SURFACES if host not in plan.hosts],
                items=items, security_review=_reviews(result, files), hosts=list(plan.hosts),
                hook_trust="unverified", gaps=gaps)


def current_reader(repo):
    """Resolve the approved revisions once per report, then check each recorded scope."""
    if repo is None:
        return lambda files: None
    try:
        try:
            result = configlock.run(repo, "preview", say=lambda _: None)
            scope = "all layers"
        except TugError:
            result = configlock.run(repo, "authority", say=lambda _: None)
            scope = "shared only · project unavailable"
        controls = _controls(repo, result)
    except (TugError, OSError, UnicodeError):
        return lambda files: None

    @lru_cache(maxsize=16)
    def read(files):
        data = snapshot(result, controls, files)
        data["authority"] = scope
        data["items"] = {k: v for k, v in data["items"].items()
                         if v["category"] == "mandatory" or k.startswith("agent:")}
        return {k: v for k, v in data.items() if k not in ("lock", "snapshot")}

    return read


def current(repo, files=()):
    return current_reader(repo)(tuple(files))


def lines(data, title):
    if data is None:
        return [title + " — unknown"]
    output = [title]
    for key, value in data.items():
        if key == "items":
            continue
        if isinstance(value, list):
            value = ", ".join(value) or "none"
        elif isinstance(value, dict):
            value = ", ".join(f"{k} {v}" for k, v in sorted(value.items())) or "none"
        output.append(f"{key.replace('_', ' ')} — {value if value is not None else 'unknown'}")
    for key, entry in sorted(data["items"].items()):
        if len(data["items"]) > 1 and entry["layer"] == "core" and entry["category"] != "mandatory" and not key.startswith("agent:"):
            continue
        output.append(f"{key} = {entry['value']} · {entry['category']} · {entry['layer']} · {entry['winner']}"
                      f" · contributors {', '.join(entry['contributors'])}"
                      + (" · overrides " + ", ".join(entry["overridden"]) if entry["overridden"] else "")
                      + (f" · previous values {entry['previous_values']}" if entry.get("previous_values") else ""))
    return output


def blocks(data, title="Recorded configuration"):
    from tugboat.reportpage import Heading, Text

    heading, *details = lines(data, title)
    return [Heading(3, heading), Text("\n".join(details))]


def configure(parser):
    parser.add_argument("item", nargs="?", metavar="KIND:ID")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--repo", metavar="OWNER/NAME")
    parser.add_argument("--platform")
    parser.add_argument("--path", action="append", default=[], help="repository-relative change path")
    parser.add_argument("--task", metavar="KEY")
    parser.add_argument("--local", action="store_true")
    parser.add_argument("--run", metavar="RECORD_ID")


def run(args):
    from tugboat import configevidence

    data: dict = {}
    restrictions = None
    failure = "Configuration unavailable. Check the lock, approved cache and scope with tug lock frozen."
    try:
        repo = apprepo.find_app_repo(".")
        files = tuple(validate_relative_path(p, "path") for p in args.path)
        if args.task:
            failure = "Select an existing task and run. Omit --path for recorded evidence."
            if files or not args.run:
                raise TugError(failure)
            selected, files = configevidence.lookup(repo, args)
            restrictions = current(repo, files)
            data["run"] = args.run
        else:
            if args.run or args.local:
                failure = "Give --task KEY and --run ID for history."
                raise TugError(failure)
            restrictions = current(repo, files)
            result = configlock.run(repo, "frozen", say=lambda _: None)
            selected = snapshot(result, _controls(repo, result), files, show_project_notes=True)
        if selected:
            if (args.repo and args.repo.lower() != (selected["repo"] or "").lower()
                    or args.platform and args.platform != selected["platform"]):
                failure = "The requested scope does not match the configuration."
                raise TugError(failure)
            if args.item:
                failure = "No visible item in this scope."
                if args.item not in selected["items"]:
                    raise TugError(failure)
                selected["items"] = {args.item: selected["items"][args.item]}
        data["recorded" if args.task else "locked"] = selected
    except (TugError, OSError, UnicodeError) as error:
        conflict = error.__cause__
        if isinstance(conflict, layers.Conflict):
            private = conflict.item.kind in ("knowledge", "decision")
            data["conflict"] = dict(item=_key(conflict.item), reason=conflict.reason,
                                    inherited=safe_text(conflict.inherited.split("/")[0] if private else conflict.inherited),
                                    rejected=safe_text(conflict.rejected.split("/")[0] if private else conflict.rejected))
            failure = "Remove the conflicting definition or restore the inherited value."
        data["error"] = failure
    data["current"] = restrictions
    if args.json:
        print(pretty_json(data), end="")
    else:
        for key, value in data.items():
            if key in {"locked", "recorded", "current"}:
                print(*lines(value, "Current restrictions" if key == "current" else key.title() + " configuration"), sep="\n")
            else:
                if key == "conflict":
                    print(f"Rejected {value['item']} in {value['rejected']} against {value['inherited']} · {value['reason']}")
                else:
                    print(key, value)
    return int("error" in data)
