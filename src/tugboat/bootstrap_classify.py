"""Show who should own each finding, and keep the reviewer's private choices.

A saved choice never writes guidance, publishes or grants anything. It applies
only while the finding and the resources it was compared with stay the same.
"""

from __future__ import annotations

import argparse
import hashlib
import os
from collections import defaultdict
from dataclasses import replace
from pathlib import Path
from typing import NamedTuple

from tugboat import (
    apprepo,
    capture,
    checksprofile,
    decisions,
    detect,
    frontmatter,
    layers,
    layersync,
    proposal_context,
    proposal_review,
    resolution,
    suggestions,
    teamcopy,
)
from tugboat import bootstrap_findings as findings
from tugboat import bootstrap_refresh as refresh
from tugboat import bootstrap_review as review
from tugboat import bootstrap_source as source
from tugboat import finding_routes as routes
from tugboat.address import parse_team_repo_address
from tugboat.errors import EXIT_OK, DataError, TugError
from tugboat.strict_json import parse_json, pretty_json, read_json_file
from tugboat.validate import utc_now

FILE = "routes.json"
MAX_INPUT = 1024 * 1024
MAX_SHOWN = 5
CHOICES = ("accept", "decline", "defer", "investigate")
_STATES = {"accept": "accepted", "decline": "declined", "defer": "deferred by the reviewer",
           "investigate": "further investigation requested"}


# --------------------------------------------------------------- resources


def _resource(definition: resolution.Definition) -> routes.Resource:
    item, role = definition.item, str(definition.role)
    fields, body = {}, item.content
    if item.content and role != routes.CORE:
        fields, body = parse_json(item.content)
    status = item.status or fields.get("status")
    state = {"example": routes.EXAMPLE, "proposed": routes.PENDING, "superseded": routes.SUPERSEDED}.get(
        status, routes.INHERITED)
    file = None
    if role != routes.CORE:
        file = item.source
        if role == routes.PROJECT and file != layers.CONFIG:
            file = f"{apprepo.PROJECT}/{file}"
    digests = set()
    if body:
        digests.add(routes.body_digest(body))
    return routes.Resource(
        item.kind, item.id, role, state, definition.path, title=fields.get("title") or fields.get("description", ""),
        category=str(item.category), paths=tuple(fields.get("paths", ())), owner=fields.get("owner"),
        command=item.command, enabled=item.enabled, tools=item.tools, digests=frozenset(digests), file=file,
        scope=item.scope.lower() if item.kind in ("knowledge", "decision") else "all", body=body or "")


def _team_layer(repo: Path, state: dict) -> layers.Layer:
    """Read the installed Team copy with the reader that layered sources use."""
    address = parse_team_repo_address(state["team_repo"])
    copy = teamcopy.copy_path(repo)
    contract = teamcopy.contract(repo, address)
    team = layers._Source(copy, layers.Role.TEAM, layers._identity(address), f"tug.team-repo/{contract}", {}, address, contract)
    return team.read((layers.core(),))


def _drafts(repo: Path, app: str) -> tuple[list[routes.Resource], list[str]]:
    """Drafts and declined notes on this machine. An unreadable folder is reported, not hidden."""
    found, problems = [], []

    def read(label, load):
        try:
            found.extend(load())
        except (TugError, OSError) as error:
            problems.append(f"Cannot compare local {label}. {error}")

    def notes():
        for draft in capture.scan(repo, app):
            if draft.title and draft.content:
                state = routes.DECLINED if draft.declined else routes.PENDING
                yield routes.Resource("knowledge", draft.name.removesuffix(".md"), routes.TEAM, state, draft.file,
                                      draft.title, "additive", draft.paths, digests=frozenset({draft.content}),
                                      scope=app.lower())
        for number, entry in enumerate(capture.dropped_before(repo), 1):
            if isinstance(entry.get("content"), str):
                paths = entry.get("paths")
                yield routes.Resource("knowledge", f"declined-{number}", routes.TEAM, routes.DECLINED,
                                      "declined note on this machine", entry["title"], "additive",
                                      tuple(p for p in paths if isinstance(p, str)) if isinstance(paths, list) else (),
                                      digests=frozenset({entry["content"]}))

    def records():
        for draft in decisions.scan(repo, app):
            if draft.record and draft.status == decisions.NEW:
                _, body = frontmatter.parse(draft.raw.decode("utf-8"))
                yield routes.Resource("decision", draft.record.id, routes.TEAM, routes.PENDING, draft.record.file,
                                      draft.record.title, "additive", draft.record.paths,
                                      digests=frozenset({routes.body_digest(body)}), scope=(draft.record.repo or "all").lower())

    def rules():
        for draft in suggestions.scan(repo):
            if draft.suggestion:
                yield routes.Resource("rule", draft.name, routes.TEAM, routes.PENDING,
                                      f"{apprepo.LOCAL_FOLDER}/capture/{suggestions.FOLDER}/{draft.name}{suggestions.SUFFIX}",
                                      draft.suggestion.title, "additive",
                                      digests=frozenset({routes.body_digest(draft.suggestion.rule)}))

    read("note drafts", lambda: list(notes()))
    read("decision drafts", lambda: list(records()))
    read("rule suggestions", lambda: list(rules()))
    return found, problems


def _proposals(state: dict, app: str) -> list[tuple[str, routes.Resource]]:
    """Private proposals, with the finding each one came from."""
    found = []
    for item in state["findings"].values():
        proposal = proposal_review.validate(item["proposal"])
        kind = {"document": "knowledge", "instruction": "rule"}.get(proposal["resource_kind"], proposal["resource_kind"])
        if proposal["source"].lower() != app.lower() or kind not in routes.KINDS:
            continue
        declined = item["review"] == "reject"
        found.append((proposal["key"], routes.Resource(
            kind, f"proposal/{proposal['key']}", routes.TEAM, routes.DECLINED if declined else routes.PENDING,
            f"private proposal for {proposal['destination']}", proposal["key"], proposal["inheritance"],
            digests=frozenset({routes.body_digest(proposal["content"])}))))
    return found


def context(repo: Path) -> tuple[routes.Context, list[str]]:
    """Compare against installed, approved guidance only. Never fetch or repair it here."""
    from tugboat import syncgate

    incomplete = syncgate.problem(repo)
    if incomplete:
        raise DataError(f"{incomplete['reason']} Run tug sync before classification.")
    remote = detect.remote_address(repo)
    app, platform, traditional = remote.slug.lower() if remote else repo.name, "general", False
    delegates: dict[str, tuple[str, ...]] = {}
    state = teamcopy.read_state(repo)
    if apprepo.has_layered_config(repo):
        result, _ = layersync.active(repo)
        definitions = result.snapshot.effective
        platform = result.document["platform"]
        app = (result.document["repo"] or app).lower()
        connected = {str(role) for role in result.snapshot.roles}
    elif state:
        team = source.context(repo)
        app, platform, traditional = team["app"], team["platform"], True
        connected = {routes.CORE, routes.TEAM}
        definitions = [
            resolution.Definition(layer.role, layer.id, item)
            for layer in (layers.core(), _team_layer(repo, state)) for item in layer.items
            if resolution._applies(item, platform, app)]
        try:
            owners = proposal_context.load(repo)["owners"]
        except TugError:
            owners = {}  # Without an approved policy, no account is delegated.
        if isinstance(owners, dict):
            for owner, grants in owners.items():
                for name in grants if isinstance(grants, list) else ():
                    delegates[name] = (*delegates.get(name, ()), owner)
    else:
        source.local_context(repo)  # Damaged Team inputs must not look like an unconfigured checkout.
        definitions = resolution.resolve((layers.core(),), platform=platform, repo=None).effective
        connected = {routes.CORE}
    resources = [_resource(definition) for definition in definitions]
    drafts, problems = _drafts(repo, app)
    if traditional:
        try:
            profile = checksprofile.load(repo)
        except DataError as error:
            profile = None
            problems.append(f"Cannot compare build commands. {error}")
        for step in checksprofile.steps(profile) if profile else ():
            if step.argv:
                resources.append(routes.Resource("command", step.name, routes.PROJECT, routes.INHERITED, checksprofile.FILE,
                                                 command=step.argv, file=checksprofile.FILE))
    return routes.Context(app, platform, frozenset(connected), tuple(resources + drafts), traditional, delegates), problems


# ---------------------------------------------------------------- findings


def _verified(repo: Path, evidence: routes.Evidence) -> bool:
    """Match the digest against the cited and current commits. The content is never shown or stored."""
    try:
        for revision in dict.fromkeys((evidence.revision, source.revision(repo, "HEAD"))):
            rows = [row for row in source.tree(repo, revision, evidence.path) if row[0] == evidence.path]
            if len(rows) != 1 or rows[0][1] not in ("100644", "100755"):
                return False
            raw = source.read(repo, "cat-file", "blob", rows[0][2], limit=MAX_INPUT)
            if hashlib.sha256(raw).hexdigest() != evidence.digest:
                return False
    except TugError:
        return False
    return True


def load(repo: Path, path: Path, app: str) -> list[routes.Finding]:
    result = []
    for finding in routes.parse(read_json_file(path, max_bytes=MAX_INPUT), app):
        evidence = tuple(replace(e, verified=_verified(repo, e)) for e in finding.evidence)
        result.append(replace(finding, evidence=evidence))
    return result


def scanned(plan: dict, run: dict, files: list[dict], history: dict, guide: dict, app: str) -> list[routes.Finding]:
    """Turn scan candidates into findings, with the variants that contradict each one."""
    cases = defaultdict(list)
    for file in files:
        for row in file["rows"]:
            if "variant" in row:
                cases[row["case"].casefold()].append((file["path"], row["line"], row["variant"]))
    groups = {(path, g["case"].casefold()): g for g in findings.groups(files, history, guide) for path in g["paths"]}
    by_path = {file["path"]: file for file in files}
    result = []
    for note in review.candidates(plan, run, files, history, guide):
        file = by_path[note.path]
        rows = [row for row in file["rows"] if (row["case"] if "variant" in row else row["title"]) == note.title]
        variants = {row["variant"] for row in rows if "variant" in row}
        group = groups.get((note.path, note.title.casefold())) if variants else None
        contrary = [f"{path} L{line} uses {variant}" for path, line, variant in cases[note.title.casefold()]
                    if variants and variant not in variants]
        if len(variants) > 1:
            contrary.insert(0, f"{note.path} mixes {', '.join(sorted(variants))}")
        disputed = tuple(group["refs"]) if group and group["category"] == "conflicting guidance" else ()
        references = []
        for name in group["refs"] if group else ():
            identifier = name.split(" ")[0]
            references.append(("decision:" if identifier.startswith("DEC-") else "rule:") + identifier)
        observation = f"Uses {', '.join(sorted(variants))}" if variants else rows[0]["observation"]
        lines = ", ".join(f"L{row['line']}" for row in rows[:MAX_SHOWN])
        result.append(routes.Finding(
            key=note.key, title=note.title, observation=observation, forms=("practice",) if variants else ("behaviour",),
            paths=(note.path,), apps=(app,), contrary=tuple(contrary), disputed=disputed,
            evidence=(routes.Evidence("code", note.path, plan["commit"], file["blob"], lines, verified=True),),
            references=tuple(references), notes=(note.blocked,) if note.blocked else (), resource=f"bootstrap/{note.key}",
            dependency_fingerprint=refresh.binding(plan, note.key, note.path)))
    return result


# ------------------------------------------------------------ saved choices


def _saved(folder: Path) -> dict:
    from tugboat import bootstrap

    path = folder / FILE
    return bootstrap.load(path)["choices"] if path.exists() or path.is_symlink() else {}


def own_context(ctx: routes.Context, proposals: list[tuple[str, routes.Resource]], key: str) -> routes.Context:
    """A finding must not match the proposal that was exported from it."""
    return replace(ctx, resources=ctx.resources + tuple(r for other, r in proposals if other != key))


def _identity(finding: routes.Finding) -> str:
    """Scan and file findings can share a short key. Their origin keeps choices apart."""
    return ("scan:" if finding.resource else "file:") + finding.key


def judge(found: list[routes.Finding], ctx: routes.Context, saved: dict,
          proposals: list[tuple[str, routes.Resource]]) -> tuple[list[routes.Recommendation], dict[str, str]]:
    """Recommend, apply the choices that still match, then compare the findings with each other."""
    results, states = [], {}
    for finding in found:
        own = own_context(ctx, proposals, finding.key)
        fresh = routes.recommend(finding, own)
        choice = saved.get(_identity(finding))
        states[finding.key] = ""
        if choice and choice["inputs"] != routes.inputs(fresh):
            states[finding.key] = "changed"
        elif choice:
            states[finding.key] = choice["choice"]
            try:
                fresh = routes.recommend(finding, own, choice["correction"])
            except DataError:
                states[finding.key] = "changed"
        results.append(fresh)
    declined = [key for key, state in states.items() if state == "decline"]
    return routes.combine(results, ctx, declined), states


def _choose(repo: Path, folder: Path, args: argparse.Namespace, found: list[routes.Finding], ctx: routes.Context,
            proposals: list) -> None:
    """Save one choice after every check has run again on the corrected answer."""
    from tugboat import bootstrap

    finding = next((f for f in found if f.key == args.finding), None)
    if not finding:
        raise DataError("Unknown finding. Run the command without --choice to list the findings.")
    saved = _saved(folder)
    correction = {name: value for name, value in (("kind", args.type), ("layer", args.layer), ("owner", args.owner),
                                                  ("destination", args.destination)) if value}
    if args.choice == "decline" and correction:
        raise DataError("Decline the finding without a correction.")
    for value in (args.owner, args.rationale):
        if value is not None and (not proposal_review.plain(value) or not value.isprintable() or len(value) > 300
                                  or source.sensitive(value)):
            raise DataError("Use a short plain owner and rationale without contact details or secrets.")
    _, states = judge(found, ctx, saved, proposals)
    own = own_context(ctx, proposals, finding.key)
    fresh = routes.recommend(finding, own)
    previous = saved.get(_identity(finding))
    if previous and states[finding.key] != "changed" and args.choice != "decline":
        kept = dict(previous["correction"])
        if "kind" in correction or "layer" in correction:
            kept.pop("destination", None)  # It was checked for the earlier type and layer.
        correction = kept | correction
    saved = {**saved, _identity(finding): dict(
        inputs=routes.inputs(fresh), choice=args.choice, correction=correction, rationale=args.rationale, at=utc_now())}
    routes.recommend(finding, own, correction)  # Report an invalid correction before anything is saved.
    results, _ = judge(found, ctx, saved, proposals)
    result = next(r for r in results if r.finding.key == finding.key)
    if args.choice == "accept" and result.status in (routes.BLOCKED, routes.DUPLICATE):
        _show(result, "")
        raise DataError("Resolve or decline the finding named above first. Nothing was saved.")
    bootstrap.save(folder / FILE, dict(choices=saved))
    _show(result, args.choice)
    print("Saved privately. No guidance, repository or permission changed.")
    if correction:
        changes = {field: value for field, value in (
            ("resource_kind", correction.get("kind")), ("owner", correction.get("owner")),
            ("destination", correction.get("destination") or (result.destination if {"kind", "layer"} & correction.keys() else None)),
        ) if value}
        outcome = proposal_review.revise(args.store, ctx.app, finding.key, changes)
        if outcome:
            print(f"Updated private proposal {outcome[0]}. It needs validation and review again."
                  + (" The earlier approval no longer applies." if outcome[1] else ""))


# ------------------------------------------------------------------ output


def _some(values: tuple[str, ...], empty: str) -> str:
    shown = "; ".join(values[:MAX_SHOWN]) or empty
    return shown + (f"; and {len(values) - MAX_SHOWN} more" if len(values) > MAX_SHOWN else "")


def _show(result: routes.Recommendation, state: str) -> None:
    finding = result.finding
    print(f"\nFinding {finding.key} · {finding.title} · {result.status}")
    print(f"  Observed · {' '.join(finding.observation.split())}")
    print(f"  Source · {_some(tuple(e.label() for e in finding.evidence), 'none cited')}")
    print(f"  Contrary evidence · {_some(finding.contrary, 'none recorded in this scope')}")
    print(f"  Affects · {_some(finding.apps, 'unknown')}")
    print(f"  Closest resource · {result.closest.label() if result.closest else 'no match by ID or content'}")
    for lead in result.leads:
        print(f"  Lead only · {lead.label()} has a similar name")
    if result.status == routes.POLICY:
        print(f"  Route · {result.kind} change through {result.destination}")
    else:
        print(f"  Recommend · {result.action} · {result.kind} in {result.layer.capitalize()}"
              + (f" · {result.destination}" if result.destination else ""))
        if result.alternatives:
            print(f"  Could also be · {', '.join(result.alternatives)}")
    print(f"  Owner · {result.owner} · reviewer {result.reviewer}")
    if result.inheritance:
        print(f"  Suggested inheritance · {result.inheritance}. Separate decisions · adoption {result.adoption}, "
              f"enforcement {result.enforcement}")
    if result.reasons:
        print(f"  Why · {'. '.join(result.reasons)}.")
    for question in result.questions:
        print(f"  Uncertain · {question}")
    for conflict in result.conflicts:
        print(f"  Conflict · {conflict.first} and {conflict.second}: {conflict.reason}.")
    if result.blocked_by:
        print(f"  Waits for · {', '.join(result.blocked_by)}")
    if state == "changed":
        print("  Your choice · the finding or its closest resource changed. Review it again.")
    elif state:
        print(f"  Your choice · {_STATES[state]}")


def _record(result: routes.Recommendation, state: str) -> dict:
    finding = result.finding

    def resource(item):
        return dict(id=item.key, layer=item.layer, state=item.state, source=item.source)

    return dict(
        finding=finding.key, title=finding.title, status=result.status, certain=result.certain,
        source=[e.label() for e in finding.evidence], contrary=list(finding.contrary), apps=list(finding.apps),
        closest=resource(result.closest) if result.closest else None, leads=[resource(item) for item in result.leads],
        type=result.kind, alternatives=list(result.alternatives), layer=result.layer, action=result.action,
        destination=result.destination, owner=result.owner, reviewer=result.reviewer, inheritance=result.inheritance,
        adoption=result.adoption, enforcement=result.enforcement, reasons=list(result.reasons),
        questions=list(result.questions), blocked_by=list(result.blocked_by), choice=state or None,
        conflicts=[dict(sources=[c.first, c.second], reason=c.reason) for c in result.conflicts])


class Scan(NamedTuple):
    plan: dict
    run: dict
    files: list[dict]


class Gathered(NamedTuple):
    context: routes.Context
    problems: list[str]
    findings: list[routes.Finding]
    proposals: list[tuple[str, routes.Resource]]
    scan: Scan | None


def gather(repo: Path, args: argparse.Namespace) -> Gathered:
    """Read the findings and everything they are compared with. Writes nothing."""
    from tugboat import bootstrap

    if not args.id and not args.findings:
        raise DataError("Name a completed run, a findings file with --findings, or both.")
    ctx, problems = context(repo)
    found, scan = [], None
    if args.id:
        session = bootstrap.identify(repo, allow_layered=True)
        if not session["current"]:
            raise DataError("Run tug sync before analysing against a changed team revision.")
        private = bootstrap.private_folder(repo, session, create=False)
        plan, attempt, files, history = bootstrap.completed(repo, session, private, args.id)
        guide = source.guidance(session)
        if guide["problems"]:
            raise DataError("Resolve team guidance errors before classification.")
        found += scanned(plan, attempt, files, history, guide, ctx.app)
        scan = Scan(plan, attempt, files)
    if args.findings:
        found += load(repo, args.findings, ctx.app)
    if len({f.key for f in found}) != len(found):
        raise DataError("The run and the findings file use the same key. Rename the finding in the file.")
    return Gathered(ctx, problems, found, _proposals(proposal_review.peek(args.store), ctx.app), scan)


def choices_folder(repo: Path, *, create: bool) -> Path:
    """Where this checkout keeps its private review choices."""
    from tugboat import bootstrap

    owner = dict(local=True, checkout=str(repo.resolve()), actor=f"local-{os.getuid()}")
    return bootstrap.private_folder(repo, owner, create=create)


def run(repo: Path, args: argparse.Namespace) -> int:
    from tugboat import bootstrap

    corrected = [name for name in ("type", "layer", "owner", "destination") if getattr(args, name)]
    if args.choice and not (args.finding and args.rationale):
        raise DataError("A choice needs --finding and --rationale.")
    if not args.choice and (corrected or args.rationale):
        raise DataError("Add --choice accept or --choice defer to save a correction.")
    ctx, problems, found, proposals, _ = gather(repo, args)
    if args.finding and args.finding not in {f.key for f in found}:
        raise DataError("Unknown finding. Run the command without --finding to list the findings.")
    folder = choices_folder(repo, create=bool(args.choice))
    if args.choice:
        with bootstrap.scan_lock(folder) as locked:
            if not locked:
                raise DataError("Another private Bootstrap command is active. Try again when it finishes.")
            _choose(repo, folder, args, found, ctx, proposals)
        return EXIT_OK
    results, states = judge(found, ctx, _saved(folder), proposals)
    shown = [r for r in results if args.finding in (None, r.finding.key)]
    if args.json:
        print(pretty_json(dict(schema="tug.finding-routes/1", app=ctx.app, platform=ctx.platform,
                               layers=sorted(ctx.connected), problems=problems,
                               findings=[_record(r, states[r.finding.key]) for r in shown])))
        return EXIT_OK
    print(f"Recommendations for {ctx.app} · connected layers {', '.join(sorted(ctx.connected, key=routes.RANK.get))}")
    for problem in problems:
        print(problem)
    for result in shown:
        _show(result, states[result.finding.key])
    print(f"\n{len(shown)} findings. Nothing was written, published or approved. Tugboat Core is never changed.")
    return EXIT_OK
