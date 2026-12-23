"""Plan a private migration from selected native guidance and engineering documents."""

from __future__ import annotations

import argparse
import hashlib
import os
import posixpath
import re
import shlex
import tempfile
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
from functools import cache
from pathlib import Path

from tugboat import bootstrap_classify, bootstrap_source, finding_routes as routes
from tugboat import import_sources as sources
from tugboat import observed, promptcontracts, proposal_review
from tugboat.errors import DataError
from tugboat.strict_json import pretty_json, read_json_file

SCHEMA = "tug.bootstrap-import/1"
MAX_DIFF_LINES = 200
TAIL_BLOCK_LINES = 256
MAX_REFERENCES = 50
FORMS = {"instruction": "constraint", "agent": "role", "skill": "procedure", "decision": "choice"}
_STATEMENTS = re.compile(r"(?im)^\s*(?:[-*]\s+|\d+\.\s+)?(do not |never |always )?"
                         r"(use|run|enable|disable|allow|deny)\s+([^.!?\n]+)")
_SUBJECT = re.compile(r"(.+?)\s+for\s+(.+)")
_SAFE_TOOLS = {tool.lower(): tool for tool in routes.READ_ONLY_TOOLS}


@dataclass(frozen=True)
class Candidate:
    item: sources.Input
    finding: routes.Finding
    refs: tuple[sources.Input, ...]
    issues: tuple[str, ...]
    native: tuple[str, ...]


def configure(parser):
    parser.add_argument("--path", action="append", default=[], help="file or folder relative to the application root")
    parser.add_argument("--export", action="append", type=Path, default=[], help="explicitly approved local Markdown or text export")
    parser.add_argument("--revision", help="source revision label for one export")
    parser.add_argument("--access", choices=("local-copy", "restricted"), default="local-copy",
                        help="access limit for an export. Restricted exports are skipped")
    parser.add_argument("--save", action="store_true", help="save private fingerprints for the next comparison")
    parser.add_argument("--select", metavar="ID", help="prepare a private proposal for one item")
    parser.add_argument("--content-file", type=Path, help="separately written proposal text")
    parser.add_argument("--owner", help="accountable reviewer for the proposal")
    parser.add_argument("--destination", help="reviewed destination, required when the route needs a new ID")
    parser.add_argument("--findings-out", type=Path, help="also save a Project finding for the existing approval flow")
    parser.add_argument("--store", type=Path, help="private proposal store outside the checkout")
    parser.add_argument("--json", action="store_true", help="show the read and review plan as JSON")


def _id(item):
    return "import-" + bootstrap_source.digest(item.path)[:16]


def _scope(item):
    return tuple(item.native.scope.split(", ")) if item.native.scope_known and item.native.scope else ()


def _refs(item, inputs):
    linked, issues = [], []
    references = sorted(sources.references(item))
    for ref in references[:MAX_REFERENCES]:
        if re.match(r"^(?:[\w+.-]+:|//)", ref):
            issues.append("External reference skipped.")
            continue
        target = posixpath.normpath(posixpath.join(posixpath.dirname(item.path), ref))
        if ref.startswith(("/", "~")) or target == ".." or target.startswith("../"):
            issues.append("Reference outside selected sources skipped.")
        elif target in inputs and not item.external:
            linked.append(inputs[target])
        else:
            issues.append(f"Reference unavailable or outside selection: {sources.display(ref)}")
    if len(references) > MAX_REFERENCES:
        issues.append("Additional references need manual review.")
    return tuple(linked), tuple(dict.fromkeys(issues))


def _statements(text):
    values = {}
    for prefix, verb, rest in _STATEMENTS.findall(text.lower()):
        verb, rest = verb.strip(), " ".join(rest.split())
        positive = prefix.strip() not in {"do not", "never"}
        if verb in {"disable", "deny"}:
            verb, positive = {"disable": "enable", "deny": "allow"}[verb], not positive
        values[(verb, rest)] = positive
        match = _SUBJECT.fullmatch(rest) if verb == "use" and positive else None
        if match:
            values[("use for", match[2])] = match[1]
    return values


def _contradicts(first, second):
    return any(first[key] != second[key] for key in first.keys() & second.keys())


def _scope_overlap(first, second):
    def prefix(pattern):
        return re.split(r"[*?\[{]", pattern, maxsplit=1)[0].rstrip("/")
    return not first or not second or any(
        a == b or not a or not b or a.startswith(b + "/") or b.startswith(a + "/")
        for a in map(prefix, first) for b in map(prefix, second))


def _in_scope(item, peer):
    return _scope_overlap(_scope(item), _scope(peer))


def _native(item, peers):
    if not item.native.hosts:
        return ()
    result = []
    for host in item.native.hosts:
        scope = item.native.scope or {"skill": "when the host loads the skill",
                                      "agent": "when the host selects the agent"}.get(
                                          item.native.kind, "confirm path scope in host")
        detail = f"{host}: {scope}"
        if item.native.kind == "instruction" and host == observed.CODEX:
            folder = posixpath.dirname(item.path)
            regular = posixpath.join(folder, "AGENTS.md")
            override = posixpath.join(folder, "AGENTS.override.md")
            if item.path == regular and any(peer.path == override for peer in peers):
                detail += f". {override} takes precedence in this folder"
            elif item.path == override:
                detail += ". Replaces AGENTS.md in this folder"
            else:
                detail += ". Deeper instructions load later"
        if item.native.kind == "instruction" and host != observed.CODEX:
            detail += ". Compare applicable instructions together"
        result.append(detail)
    return tuple(result)


def _candidate(item, inputs, context, revision, export_revision, verified, statements):
    refs, issues = _refs(item, inputs)
    kind = item.native.kind
    names = sources.tools(item)
    read_only = tuple(sorted({_SAFE_TOOLS[n.lower()] for n in names if n.lower() in _SAFE_TOOLS}))
    unsafe = (sources.access(item.text) or (kind == "skill" and bool(names))
              or any(t.lower() not in _SAFE_TOOLS for t in names))
    flags = list(issues)
    if unsafe:
        flags.append("Tool access, a hook or a permission could change. Review it separately.")
    if kind == "agent" and not read_only:
        flags.append("No explicit portable read-only tool list. Review the agent tools separately.")
    if not item.native.scope_known:
        flags.append("Confirm the native path scope and front matter in its host.")
    if kind in ("configuration", "ownership"):
        flags.append("Evidence only. No command, dependency, CI rule or owner mapping will be installed.")
    if kind == "skill" and refs:
        flags.append("The layered skill renderer does not copy native assets. Review a standalone replacement.")
    if any(sources.access(ref.text) or sources.tools(ref) for ref in refs):
        unsafe = True
        flags.append("A selected reference contains access controls. Review separately.")
    name = Path(item.path).parent.name if kind == "skill" else Path(item.path).stem.removesuffix(".agent")
    portable = bool(re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,59}", name))
    target = f"{kind}:{name}" if kind in {"agent", "skill"} and portable else None
    if kind in {"agent", "skill"} and not portable:
        flags.append("The native name needs a Tugboat-compatible name before migration.")
    if kind == "skill" and name in promptcontracts.PROTECTED:
        flags.append("The bundled prompt contract protects this skill. Review adopted rule references separately.")
    if kind in {"agent", "skill"}:
        flags.append("Review native front matter. Trigger, model, hook and tool settings do not transfer.")
    flags.extend(("Native code and references remain in place.",) if item.native.hosts else ())
    evidence = tuple(routes.Evidence(
        "document", ref.path, (export_revision or "local-export") if ref.external else (revision or "working-tree"),
        ref.sha256, verified=verified(ref),
    ) for ref in dict.fromkeys((item, *refs)))
    contrary = tuple(f"{peer.path} may disagree in the same scope."
                     for peer in inputs.values() if peer != item and _in_scope(item, peer)
                     and _contradicts(statements[item.path], statements[peer.path]))
    current = tuple(r.source for r in context.resources
                    if r.state == routes.INHERITED and r.kind in {"rule", "knowledge", "decision"}
                    and r.scope in ("all", context.app.lower()) and _scope_overlap(_scope(item), r.paths)
                    and _contradicts(statements[item.path], _statements(r.body)))
    comparison = item.text
    if item.text.startswith("---\n"):
        comparison = re.split(r"(?m)^---\s*$", item.text, maxsplit=2)[-1]
    form = FORMS.get(kind, "practice")
    if kind == "instruction" and item.native.scope != "**":
        form = "practice"
        flags.append("Keep path scope in a knowledge note. Project rules do not carry native path filters.")
    if kind in {"configuration", "ownership"}:
        form = "behaviour"
        comparison = ""
    if unsafe:
        form = "ai-tools"
    finding = routes.Finding(
        _id(item), Path(item.path).name, f"Imported {kind} evidence from {item.path}.",
        forms=(form,), target=target, content=comparison, tools=read_only, apps=(context.app,),
        paths=_scope(item), evidence=evidence, contrary=(*contrary, *(f"{path} may disagree." for path in current)),
        notes=tuple(flags),
    )
    return Candidate(item, finding, refs, tuple(flags), _native(item, inputs.values()))


def _snapshot(candidates, reports):
    result = {}
    for candidate, report in zip(candidates, reports, strict=True):
        item = candidate.item
        lines = item.text.splitlines()
        record = {
            "key": candidate.finding.key, "sha256": item.sha256,
            "lines": [hashlib.sha256(line.encode()).hexdigest()[:16] for line in lines[:MAX_DIFF_LINES]],
            "line_count": len(lines), "scope": report["scope"], "native": report["native"],
            "access": report["access"], "evidence": report["evidence"],
        }
        if len(lines) > MAX_DIFF_LINES:
            record["tail"] = [bootstrap_source.digest(lines[i:i + TAIL_BLOCK_LINES])[:16]
                              for i in range(MAX_DIFF_LINES, len(lines), TAIL_BLOCK_LINES)]
        result[item.path] = record
    return result


def _ranges(old, new, field, start, width):
    edits = SequenceMatcher(None, old.get(field, []), new.get(field, []), autojunk=False)

    def span(first, last, count):
        return [start + first * width, min(count, start + last * width - 1)] if last > first else []

    return [{"change": op, "old": span(i1, i2, old["line_count"]), "new": span(j1, j2, new["line_count"])}
            for op, i1, i2, j1, j2 in edits.get_opcodes() if op != "equal"]


def _changes(previous, current, skipped, selections):
    changes = {}
    for path, old in previous.items():
        new = current.get(path)
        if not new:
            if path in skipped or any(not selected or path == selected or path.startswith(selected + "/")
                                      for selected in selections if not path.startswith("exports/")):
                changes[path] = {"state": "unavailable"}
            continue
        if old == new:
            continue
        older_baseline = old["line_count"] > MAX_DIFF_LINES and "tail" not in old
        if older_baseline and old == {key: value for key, value in new.items() if key != "tail"}:
            continue
        change = {"state": "changed", "lines": _ranges(old, new, "lines", 1, 1)}
        if older_baseline:
            change["additional_review"] = True
        elif old["sha256"] != new["sha256"]:
            blocks = _ranges(old, new, "tail", MAX_DIFF_LINES + 1, TAIL_BLOCK_LINES)
            if blocks:
                change["blocks"] = blocks
        changes[path] = change
    return changes


def _evidence(finding):
    return [dict(kind=ref.kind, revision=ref.revision, path=ref.path, sha256=ref.digest)
            for ref in finding.evidence]


def _reports(candidates, results, args, context):
    reports = []
    for candidate, route in zip(candidates, results, strict=True):
        item, finding = candidate.item, candidate.finding
        duplicates = [peer.item.path for peer in candidates if peer != candidate and finding.content.strip()
                      and _in_scope(item, peer.item) and
                      routes.body_digest(finding.content) == routes.body_digest(peer.finding.content)]
        if finding.content.strip():
            digest = routes.body_digest(finding.content)
            duplicates.extend(r.source for r in context.resources if digest in r.digests
                              and r.scope in ("all", context.app.lower()) and _scope_overlap(finding.paths, r.paths))
        if route.closest and route.action == routes.REUSE:
            duplicates.append(route.closest.source)
        reports.append(dict(
            id=finding.key, path=item.path, kind=item.native.kind, native=list(candidate.native),
            scope=list(finding.paths), access=args.access if item.external else "selected checkout paths",
            evidence=_evidence(finding), references=[ref.path for ref in candidate.refs],
            mapping=dict(kind=route.kind, layer=route.layer, owner=route.owner, reviewer=route.reviewer,
                         destination=route.destination, status=route.status, action=route.action),
            duplicates=list(dict.fromkeys(duplicates)),
            conflicts=list(finding.contrary) + [conflict.reason for conflict in route.conflicts],
            review=list(dict.fromkeys((*candidate.issues, *route.questions, *route.reasons))),
            cleanup=("After approval, check duplicate native guidance in the affected hosts." if candidate.native else ""),
        ))
    return reports


def _show(plan, as_json):
    if as_json:
        print(pretty_json(plan), end="")
        return
    for report in plan["items"]:
        print(f"{report['id']} {report['path']} ({report['kind']})")
        for line in report["native"]:
            print(f"  Retain {line}")
        route = report["mapping"]
        print(f"  Suggested {route['layer']} {route['kind']} ({route['status']}). Reviewer: {route['reviewer']}.")
        if route["destination"]:
            print(f"  Candidate destination: {route['destination']}")
        for label, rows in (("Duplicate", report["duplicates"]), ("Possible conflict", report["conflicts"]),
                            ("Reference", report["references"]), ("Review", report["review"])):
            for row in rows:
                print(f"  {label}: {row}")
        if report["cleanup"]:
            print("  Manual review: " + report["cleanup"])
    for path, reason in plan["skipped"].items():
        print(f"Skipped {path}: {reason}")
    for path, change in plan["changes"].items():
        print(f"{path}: {change['state']} since the saved preview.")
        for edit in change.get("lines", ()):
            print(f"  {edit['change']}: old lines {edit['old']}, new lines {edit['new']}")
        for edit in change.get("blocks", ()):
            print(f"  Changed section: old lines {edit['old']}, new lines {edit['new']}")
        if change.get("additional_review"):
            print("  Compare the remaining lines in the source.")
    for problem in plan["problems"]:
        print(problem)


def _prepare(repo, context, candidate, route, args, state):
    item, finding = candidate.item, candidate.finding
    if (item.native.kind in {"configuration", "ownership"} or not item.native.scope_known
            or route.kind not in routes.KINDS or route.action == routes.REUSE
            or route.status in (routes.BLOCKED, routes.DUPLICATE)
            or (route.kind in {"skill", "agent"} and not finding.target)
            or (route.kind == "agent" and not finding.tools)):
        raise DataError("Resolve the mapping or access review before preparing a proposal for this item.")
    text = sources.review_text(args.content_file)
    if not text.strip() or sources.access(text) or text.startswith("---"):
        raise DataError("Supply reviewed body text without front matter, private details or access changes.")
    if route.kind in {"agent", "skill"}:
        prepared = replace(item, text=text)
        if sources.references(prepared) or sources.tools(prepared):
            raise DataError("Write a standalone prompt body. Review linked assets and tool settings separately.")
    destination = args.destination or route.destination
    if not destination or "NNN" in destination:
        raise DataError("Supply a reviewed --destination with an available resource ID.")
    destination = routes.check_destination(destination, route.destination, finding, route.kind, route.layer, context)
    proposal = proposal_review.validate(dict(
        key=finding.key, source=context.app, source_revision=finding.evidence[0].revision,
        observation=finding.observation, content=text, evidence=_evidence(finding),
        coverage=list(finding.paths) or [item.path], exceptions=list(finding.contrary),
        confidence_rationale="Imported evidence requires review before it can establish guidance.",
        owner=args.owner, resource_kind=route.kind, destination=destination,
        validation="unverified", adoption="proposed", enforcement="advisory", inheritance="default",
    ))
    key = proposal_review.finding_id(proposal)
    old = state["findings"].get(key)
    if old and old["proposal"] != proposal:
        raise DataError(f"Preserve the edited proposal {key}. Run tug proposal show {key} and review the new evidence manually.")
    if args.findings_out:
        _handoff(repo, context, candidate, route, destination, text, args.owner, args.findings_out)
    return proposal_review.put(state, proposal)


def _handoff(repo, context, candidate, route, destination, text, owner, output):
    from tugboat import apprepo, layersync

    finding = candidate.finding
    if (route.layer != routes.PROJECT or route.kind not in {"knowledge", "skill", "agent"} or finding.contrary
            or not finding.evidence or not all(ref.verified for ref in finding.evidence)):
        raise DataError("Project handoff requires verified committed evidence, a resolved scope and a supported mapping.")
    if route.kind == "agent" and any(path != "**" for path in finding.paths):
        raise DataError("Project agents cannot preserve this path scope.")
    if not layersync.project_resource(repo, destination):
        raise DataError("Choose a single-resource Project destination.")
    target = finding.target or f"knowledge:{Path(destination).stem}"
    paths = list(finding.paths) or {"skill": ["**"], "knowledge": [candidate.item.path]}.get(route.kind, [])
    row = dict(key=finding.key, title=finding.title, observation=finding.observation, forms=list(finding.forms),
               target=target, content=text, owner=owner, apps=[context.app],
               evidence=_evidence(finding), paths=paths)
    if route.kind == "agent":
        row["tools"] = list(finding.tools)
    routes.parse_finding(row, context.app)
    if not apprepo.has_layered_config(repo):
        raise DataError("Install the Project layer before preparing a Project finding.")
    if output.resolve().is_relative_to(repo) or output.is_symlink():
        raise DataError("Keep the private Project finding outside the application checkout.")
    raw = pretty_json(dict(schema="tug.findings/1", findings=[row])).encode()
    if output.is_file() and output.stat().st_size == len(raw) and output.read_bytes() == raw:
        return
    # Publish a complete file without replacing hand edits or a concurrent export.
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=output.parent, prefix=".finding-", delete=False) as stream:
            temp = Path(stream.name)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temp, output)
    except FileExistsError as error:
        raise DataError("Keep the existing Project finding. Choose another output path.") from error
    except OSError as error:
        raise DataError("Cannot write the Project finding. Check the output directory.") from error
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def run(repo: Path, args: argparse.Namespace) -> int:
    if not (args.path or args.export):
        raise DataError("Select at least one --path or --export.")
    if (args.revision and (len(args.export) != 1 or not args.revision.isprintable()
                           or not args.revision.strip() or len(args.revision) > 120
                           or bootstrap_source.sensitive(args.revision))
            or (args.access != "local-copy" and not args.export)):
        raise DataError("Use a short, non-sensitive revision label for one export, and set access only for exports.")
    if args.select and (not args.content_file or not args.owner or args.json):
        raise DataError("Select one item with --select, --content-file and --owner. Omit --json.")
    if not args.select and any((args.content_file, args.owner, args.destination, args.findings_out)):
        raise DataError("Use --select to prepare a single proposal.")
    repo = repo.resolve()
    store = args.store or proposal_review.default_store(repo)
    if store.resolve().is_relative_to(repo):
        raise DataError("Keep private import records outside the checkout.")
    snapshot = store.with_name(store.name + ".imports")
    previous = {}
    if snapshot.exists() or snapshot.is_symlink():
        proposal_review.private_store(snapshot)
        ledger = read_json_file(snapshot)
        if not isinstance(ledger, dict) or ledger.get("schema") != SCHEMA:
            raise DataError("Unsupported private import record.")
        previous = ledger.get("sources", {})
    inputs, skipped = sources.collect(repo, args.path, args.export if args.access == "local-copy" else [])
    if args.access == "restricted":
        for export in args.export:
            label = f"exports/{bootstrap_source.digest(str(export.absolute()))[:12]}/{export.name}"
            skipped[sources.display(label)] = "restricted access"
    context, problems = bootstrap_classify.context(repo)
    state = proposal_review.peek(store)
    review_resources = bootstrap_classify._proposals(state, context.app)
    try:
        revision = bootstrap_source.revision(repo, "HEAD")
    except DataError:
        revision = ""

    @cache
    def verified(ref):
        return bool(revision and not ref.external and bootstrap_classify._verified(
            repo, routes.Evidence("document", ref.path, revision, ref.sha256)))

    statements = {path: _statements(item.text) for path, item in inputs.items()}
    candidates = [_candidate(item, inputs, context, revision, args.revision, verified, statements) for item in inputs.values()]
    results = []
    for candidate in candidates:
        # An item's own draft does not make a repeated migration look like a duplicate.
        compared = replace(context, resources=(*context.resources, *(
            resource for key, resource in review_resources if key != candidate.finding.key)))
        results.append(routes.recommend(candidate.finding, compared))
    results = routes.combine(results, context)
    reports = _reports(candidates, results, args, context)
    current = _snapshot(candidates, reports)
    selections = ["" if name in (".", "./") else name.removeprefix("./").rstrip("/") for name in args.path]
    changes = _changes(previous, current, skipped, selections)
    _show(dict(schema=SCHEMA, items=reports, skipped=skipped, changes=changes, problems=problems), args.json)
    if args.save or args.select:
        with proposal_review.opened(store) as (store, latest):
            if args.select:
                pair = next(((candidate, route) for candidate, route in zip(candidates, results, strict=True)
                             if candidate.finding.key == args.select), None)
                if pair is None:
                    raise DataError("Select a readable item from this preview.")
                refreshed, _ = sources.collect(repo, args.path, args.export if args.access == "local-copy" else [])
                if refreshed != inputs:
                    raise DataError("The selected sources changed during review. Preview again.")
                before = proposal_review.digest(latest)
                key = _prepare(repo, context, *pair, args, latest)
                if proposal_review.digest(latest) != before:
                    proposal_review.save(store, latest)
                command = ["tug", "proposal"]
                if args.store or Path.cwd().resolve() != repo:
                    command += ["--store", str(store)]
                print(f"Private proposal {key}. Run {shlex.join([*command, 'preview', key])}.")
                if args.findings_out:
                    output = shlex.quote(str(args.findings_out))
                    print(f"Run tug layer project --findings {output} --select {args.select} --preview.")
            if args.save:
                # Merge only this invocation's selections and preserve baselines for unselected scopes.
                if snapshot.exists():
                    previous = read_json_file(snapshot)["sources"]
                new = {**previous, **current}
                if new != previous:
                    proposal_review.save(snapshot, dict(schema=SCHEMA, sources=new))
    return 0
