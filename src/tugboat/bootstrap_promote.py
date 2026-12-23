"""Private owner reviews for moving one resource up one layer without changing any checkout."""

from __future__ import annotations

import difflib
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from tugboat import (
    apprepo,
    bootstrap,
    bootstrap_source,
    bootstrap_team,
    finding_routes,
    gitrun,
    hostfiles,
    locksource,
    paths,
    promotion,
    proposal_review,
    team_candidates,
)
from tugboat.address import parse_team_repo_address
from tugboat.bootstrap_source import digest
from tugboat.errors import DataError, TugError
from tugboat.layers import Category, Role
from tugboat.strict_json import parse_json, read_json_file
from tugboat.validate import (
    require_bool,
    require_choice,
    require_list,
    require_text,
    require_unique,
    validate_repo_ref,
)


def _spec(path):
    if path.is_symlink() or not path.is_file():
        raise DataError("Use a regular private promotion file.")
    spec = read_json_file(path)
    bootstrap_team._fields(
        spec, "promotion", {"schema", "destination", "url", "owner", "target", "source", "apps"}, {"unknown"}
    )
    if spec["schema"] != "tug.promotion/1":
        raise DataError("Use tug.promotion/1.")
    spec["destination"] = Role(require_choice(spec["destination"], "destination", {Role.TEAM, Role.ORGANISATION}))
    spec["url"] = locksource.identity(parse_team_repo_address(spec["url"]))
    spec["owner"] = bootstrap_team._plain(spec["owner"], "destination owner")
    spec["target"] = finding_routes.resource_key(spec["target"], "target")
    if spec["target"].split(":")[0] not in {"skill", "agent", "rule", "decision", "knowledge"}:
        raise DataError("Choose a Markdown resource. Review manifest commands and requirements separately.")
    apps = require_list(spec["apps"], "apps", minimum=1, maximum=16)
    for row in apps:
        bootstrap_team._fields(
            row,
            "app",
            {"repo", "owner", "checkout"},
            {"shared", "team_owner", "exception", "compare", "evidence", "history"},
        )
        row["repo"] = validate_repo_ref(row["repo"], "application").lower()
        root = Path(require_text(row["checkout"], "checkout", 2000)).expanduser()
        if not root.is_absolute() or not str(root.resolve()).isprintable():
            raise DataError("Use absolute application paths.")
        root = root.resolve()
        if path.resolve().is_relative_to(root) or paths.tug_home().resolve().is_relative_to(root):
            raise DataError("Keep the selection and TUG_HOME outside the applications.")
        row["checkout"] = str(root)
        row["shared"] = require_bool(row.get("shared", False), "shared")
        for name in ("owner", "team_owner", "exception", "evidence", "history"):
            if name in row:
                row[name] = bootstrap_team._plain(row[name], name, 300)
        row["compare"] = finding_routes.resource_key(row.get("compare", spec["target"]), "comparison")
        if spec["destination"] == Role.ORGANISATION and "team_owner" not in row:
            raise DataError("Name the Team owner for each Organisation comparison.")
    require_unique([row["checkout"] for row in apps], "checkouts")
    repos = require_unique([row["repo"] for row in apps], "applications")
    spec["source"] = validate_repo_ref(spec["source"], "source").lower()
    selected = next((row for row in apps if row["repo"] == spec["source"]), None)
    if not selected or selected["compare"] != spec["target"] or not selected["shared"]:
        raise DataError("Select the exact source and confirm its text can reach the destination with shared: true.")
    unknown = require_list(spec.get("unknown", []), "unknown", maximum=100)
    spec["unknown"] = [validate_repo_ref(name, "unknown consumer").lower() for name in unknown]
    require_unique(repos + spec["unknown"], "consumers")
    return spec


def _history(app, item):
    """Local proposal history is evidence only. Never use it as an approval."""
    store = proposal_review.peek(proposal_review.default_store(app.root))
    rows = []
    for entry in store["findings"].values():
        draft = proposal_review.validate(entry["proposal"])
        if draft["source"].lower() == app.repo and draft["destination"] in (
            item.source,
            f"{apprepo.PROJECT}/{item.source}",
            promotion.destination_path(item),
        ):
            rows.append(f"{draft['owner']} {entry['review']} revision {entry['revision']}")
    return sorted(rows)


def _describe(item):
    fields, body = parse_json(item.content)
    details = [
        promotion.key(item),
        item.source,
        f"scope {item.scope}",
        item.category,
        f"body {finding_routes.body_digest(body)[:12]}",
        f"tools {', '.join(item.tools) or 'none'}",
        f"rules {', '.join(item.rules) or 'none'}",
    ]
    for value in (
        item.mode,
        item.status,
        fields.get("status") if not item.status else None,
        fields.get("owner"),
        fields.get("project_paths"),
        fields.get("paths"),
        item.requirements,
    ):
        if value:
            details.append(str(value))
    return " · ".join(details)


def _compare(app, spec, proposed, lines):
    role = spec["destination"]
    child = app.child(role, app.row["compare"])
    if not child:
        lines.append("  No local definition. Check inherited coverage.")
        return False, {}
    if not child.content:
        raise DataError("Choose a Markdown comparison.")
    evidence = {
        "path": child.source,
        "fingerprint": promotion.fingerprint(child),
        "reviews": _history(app, child),
        "evidence": app.row.get("evidence"),
        "history": app.row.get("history"),
    }
    lines.append(f"  {_describe(child)}")
    for previous in evidence["reviews"]:
        lines.append(f"  Prior review · {previous}")
    if child.content != proposed.content:
        fields, body = parse_json(child.content)
        other, proposed_body = parse_json(proposed.content)
        changed = sorted(k for k in fields.keys() | other.keys() if fields.get(k) != other.get(k))
        lines.append(
            f"  Body {'differs' if body != proposed_body else 'matches'} · "
            f"changed fields {', '.join(changed) or 'none'}"
        )
        if body != proposed_body and app.row["shared"] and not bootstrap_source.sensitive(body):
            lines.extend(
                difflib.unified_diff(
                    body.splitlines(), proposed_body.splitlines(), fromfile=app.repo, tofile=spec["url"], lineterm=""
                )
            )
    if app.row.get("exception"):
        lines.append("  Keep local exception · " + app.row["exception"])
    elif evidence["fingerprint"] == promotion.fingerprint(proposed):
        lines.append("  Consolidate the equivalent definition with its lock update.")
        return True, evidence
    elif promotion.key(child) != spec["target"]:
        lines.append("  Keep distinct IDs. Existing references still need the original.")
    elif child.category == proposed.category == Category.DEFAULT:
        lines.append("  Shared default with local specialisation. Keep the local definition.")
    else:
        lines.append("  Keep distinct. The definitions differ.")
    return False, evidence


@dataclass
class Review:
    stage: str
    repo: str
    owner: str
    base: str
    patch: str
    context: dict

    @property
    def token(self):
        return digest(vars(self))[:24]

    def candidate(self):
        return team_candidates.Candidate(self.repo, self.owner, self.stage, {"change.patch": self.patch}, self.token)


@dataclass
class Plan:
    lines: list[str] = field(default_factory=list)
    reviews: dict[str, Review] = field(default_factory=dict)
    blocked: bool = False

    def add(self, review):
        previous = self.reviews.get(review.repo)
        if previous and previous != review:
            raise DataError(f"Conflicting owners or revisions for {review.repo}. Review them together.")
        self.reviews[review.repo] = review


def _hosts(plan, proposed, lines):
    name = proposed.id
    if proposed.kind == "skill":
        paths = [f"{base}/{name}/SKILL.md" for base in (hostfiles.SKILLS_FOLDER, hostfiles.CODEX_SKILLS)]
    elif proposed.kind == "agent":
        paths = [f"{hostfiles.AGENTS_FOLDER}/{name}.md", f"{hostfiles.CODEX_AGENTS}/{name}.toml"]
    elif proposed.kind == "rule" and proposed.status == "adopted":
        paths = [hostfiles.RULES_FILE]
    else:
        paths = []
    lines.append("  Approved hosts · " + ", ".join(plan.hosts))
    lines.extend(f"  Planned installation · {p}" for p in paths if p in plan.files)
    lines.extend(f"  {gap}" for gap in plan.gaps)


def _stages(plan, spec, previous, origin, states, base, parent, dependencies):
    """Issue a consumer patch only after its parent is visible in that consumer's trust file."""
    lines = plan.lines
    identity = spec["url"]
    prior = previous["origin"] if previous and previous["state"] == "proposed" else None
    reviewed = prior and prior["fingerprint"] == origin["fingerprint"]
    if not reviewed or (parent and not plan.reviews and not dependencies):
        plan.reviews.clear()
        if parent is not None:
            review = Review(
                "destination",
                identity,
                spec["owner"],
                base,
                promotion.diff(parent),
                {"selection": digest(spec), "origin": origin, "apps": states},
            )
            if prior and previous["token"] == review.token:
                lines.append("Destination proposal pending. Keep the originals until the reviewed revision is trusted.")
            else:
                lines.append(
                    "Review the destination first."
                    if parent
                    else "Reuse the existing destination. Review its scope first."
                )
            plan.add(review)
    else:
        for team, group in dependencies.items():
            # An out-of-scope app has no resource to adopt. An affected app still
            # waiting for Organisation trust must keep the Team copy in place.
            consumers = [s for s in states if s["successor"] and s["sources"].get("team", {}).get("identity") == team]
            if len(consumers) != len(group):
                lines.append(f"  Keep {team} until all its known consumers can use the Organisation resource.")
                continue
            for app, impact, state in group:
                plan.add(
                    Review(
                        "cleanup",
                        team,
                        app.row["team_owner"],
                        state["current"]["team"],
                        promotion.diff(impact.cleanup),
                        {"selection": digest(spec), "origin": prior, "consumers": consumers},
                    )
                )


def _review(spec, ledger, folder):
    plan = Plan()
    lines = plan.lines
    role, target, identity = spec["destination"], spec["target"], spec["url"]
    previous = next(
        (
            event
            for event in reversed(ledger["events"])
            if event["stage"] == "destination" and event["selection"] == digest(spec)
        ),
        None,
    )
    prior = previous["origin"] if previous and previous["state"] == "proposed" else None
    lines.append(f"Destination · {role} {identity} · {target} · owner {spec['owner']}")
    lines.append("Unknown consumers · " + ", ".join([*spec["unknown"], "all unlisted applications"]))
    lines.append("Only repository owners can authorise a wider scope. Core is read-only.")
    apps = {}
    for index, row in enumerate(spec["apps"]):
        try:
            apps[row["repo"]] = promotion.inspect(row, folder / str(index))
        except (TugError, OSError) as error:
            lines.append(f"{row['repo']} · unknown impact · blocked · {error}")
            plan.blocked = True
    source = apps.get(spec["source"])
    if not source:
        return plan
    if identity not in source.trusted or source.trusted[identity].role != role:
        raise DataError("The source does not use this destination. Check the trusted layer identity.")
    proposed, text, origin = promotion.origin(source, role, target, prior)
    lines.append(f"Origin · {origin['repo']} at {origin['revision']} · {origin['path']}")
    lines.append(f"  {_describe(proposed)}")
    base = source.trusted[identity].current
    states = []
    parent = None
    dependencies = {}
    for repo, app in apps.items():
        lines.append(f"{repo} · {app.platform} · owner {app.row['owner']} · {app.head}")
        lines.append(app.locked.report)
        for field_name in ("evidence", "history", "team_owner"):
            if field_name in app.row:
                lines.append(f"  {field_name} · {app.row[field_name]}")
        if identity not in app.trusted:
            lines.append("  Unaffected · different parent.")
            continue
        try:
            if app.trusted[identity].role != role:
                raise DataError("Inconsistent destination role.")
            consolidate, evidence = _compare(app, spec, proposed, lines)
            state = dict(app.state(), original=evidence)
            states.append(state)
            impact = promotion.simulate(app, role, proposed, text, consolidate=consolidate)
            state["successor"] = impact.effective
            state["consolidate"] = consolidate
            if app is source:
                parent = impact.parent
            if impact.parent and app.trusted[identity].current != base and not prior:
                raise DataError("Different destination revisions. Review a common base before promotion.")
            _hosts(impact.plan, proposed, lines)
            if not impact.effective:
                lines.append("  Unaffected · outside the resource scope.")
                continue
            before = app.locked.document["resolved"].get(target, {}).get("source", "absent")
            lines.append(f"  Effective now · {before}")
            lines.append(f"  Effective after adoption · {impact.effective}")
            if proposed.kind == "rule":
                for definition in app.locked.snapshot.effective:
                    if proposed.id in definition.item.rules:
                        lines.append(f"  Referenced by {definition.path}")
            if impact.parent:
                lines.append(
                    "  Affected · await destination review and independent trust. Retain the existing pin and original."
                )
            if impact.cleanup:
                team = app.locked.document["sources"]["team"]["identity"]
                lines.append(f"  Review Team cleanup in {team}. Pair both pins in each application.")
                if not impact.parent:
                    dependencies.setdefault(team, []).append((app, impact, state))
                continue
            if not impact.ready:
                continue
            if impact.consumer:
                lines.append("  Affected · update the lock and any removal together.")
                # Use the reviewed origin for every consumer. Rolling back the source
                # changes its HEAD, but does not change another app's pending patch.
                plan.add(
                    Review(
                        "consumer",
                        repo,
                        app.row["owner"],
                        app.head,
                        promotion.diff(impact.consumer),
                        {"selection": digest(spec), "origin": prior, "app": state},
                    )
                )
            else:
                lines.append("  Adopted · verified the effective configuration and installed files.")
        except (TugError, OSError) as error:
            lines.append(f"  Blocked · {error}")
            plan.blocked = True
    if plan.blocked:
        plan.reviews.clear()
    else:
        _stages(plan, spec, previous, origin, states, base, parent, dependencies)
    return plan


def _plan(spec, ledger):
    with tempfile.TemporaryDirectory(prefix="tug-promote-") as folder:
        return _review(spec, ledger, Path(folder))


def _record(folder, ledger, review, reason):
    state = "declined" if reason else "proposed"
    previous = next((e for e in reversed(ledger["events"]) if e["token"] == review.token), None)
    if previous and previous["state"] == "declined" and not reason:
        raise DataError("This review was declined. Revisit the source or record new evidence first.")
    error = None
    if review.patch and not reason:
        try:
            path = team_candidates._store(folder, review.candidate())
            print(f"Private patch · {path / 'change.patch'}")
        except (TugError, OSError) as problem:
            state, error = "failed", problem
    if (not previous or previous["state"] != state) and not (previous and error):
        event = dict(
            review.context,
            stage=review.stage,
            repo=review.repo,
            owner=review.owner,
            token=review.token,
            base=review.base,
            state=state,
            reason=reason,
            at=bootstrap.now(),
        )
        ledger["events"].append(event)
        bootstrap.save(folder / "promotion.json", ledger)
    print(f"{review.repo} · {state} · {review.token}")
    if error:
        print(f"  {error}. Keep completed reviews. Retry with --propose {review.token}")
    return error is None


def _run(args):
    spec = _spec(args.spec)
    requested = require_unique([args.decline] if args.decline else args.propose, "reviews")
    if bool(args.decline) != bool(args.reason):
        raise DataError("Use --reason with --decline only. Supply both values.")
    reason = bootstrap_team._plain(args.reason, "reason", 300) if args.reason else None
    ctx = {
        "local": True,
        "checkout": digest([spec["url"], spec["destination"], spec["target"]]),
        "actor": f"promotion-{os.getuid()}",
    }
    folder = bootstrap.private_folder(Path(spec["apps"][0]["checkout"]), ctx)
    with bootstrap.scan_lock(folder) as acquired:
        if not acquired:
            raise DataError("Another promotion review is active.")
        checkpoint = folder / "promotion.json"
        ledger = bootstrap.load(checkpoint) if checkpoint.exists() else {"events": []}
        latest = {}
        for event in ledger["events"]:
            latest[event["token"]] = event["state"]
            source = event["origin"]
            print(
                f"History · {event['stage']} · {event['repo']} · {event['owner']} · {event['state']} "
                f"· {event['token']} · {event['reason'] or event['base']}"
            )
            print(f"  Origin · {source['repo']}/{source['path']} at {source['revision']}")
        plan = _plan(spec, ledger)
        print("\n".join(plan.lines))
        print("Rollback · reverse each consumer patch with git apply -R before reverting Team and destination changes.")
        print("Recheck current restrictions with tug lock frozen. Restore the installation with tug sync --offline.")
        print("These private decisions do not grant approval, change pins, publish or install files.")
        available = {r.token: r for r in plan.reviews.values()}
        for token, review in available.items():
            print(f"{review.stage} · {review.repo} · owner {review.owner} · base {review.base}")
            if latest.get(token) == "declined":
                print("Declined. Keep the original. Review new evidence before proposing again.")
                continue
            if latest.get(token) == "proposed":
                try:
                    saved = team_candidates.stored(folder, review.candidate())
                except (DataError, OSError) as error:
                    print(f"Saved patch failed verification. Do not apply it. {error}")
                else:
                    if saved is None:
                        print(f"Saved patch is missing. To restore it, repeat with --propose {token}")
                    else:
                        print(f"Already proposed · {saved / 'change.patch'}")
                print(f"To decline this proposal, repeat with --decline {token} --reason TEXT")
                continue
            print(review.patch, end="")
            print(f"Repeat with --propose {token} or --decline {token} --reason TEXT")
        if not requested:
            return int(plan.blocked)
        if set(requested) - available.keys() or _spec(args.spec) != spec or _plan(spec, ledger).reviews != plan.reviews:
            raise DataError(
                "Stale or unavailable review. Check the current files, restrictions and pins. Preview again."
            )
        results = [_record(folder, ledger, available[token], reason) for token in requested]
    return int(not all(results))


def run(args):
    with gitrun.local_only():
        try:
            return _run(args)
        except OSError as error:
            raise DataError(
                "Cannot read or save the promotion. Check local access and retry the unfinished review."
            ) from error
