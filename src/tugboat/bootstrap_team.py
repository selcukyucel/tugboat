"""Private, bounded comparisons of committed feature evidence across applications."""

from __future__ import annotations

import os
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from tugboat import (
    apprepo,
    bootstrap,
    bootstrap_literals,
    detect,
    formats,
    gitrun,
    layerauthor,
    layers,
    layersync,
    locksource,
    paths,
    permissions,
    syncgate,
    team_candidates,
)
from tugboat import bootstrap_source as source
from tugboat import finding_routes as routes
from tugboat.errors import DataError, TugError
from tugboat.strict_json import read_json_file
from tugboat.validate import (
    require_bool,
    require_choice,
    require_exact_fields,
    require_int,
    require_list,
    require_object,
    require_text,
    require_unique,
    validate_glob,
    validate_repo_ref,
    validate_slug,
)
from tugboat.version import installed_version

SCHEMA = "tug.team-bootstrap/1"
ANALYSER = 2  # Invalidate plans and file caches that counted comments as evidence.
MAX_BYTES = 16 * 1024 * 1024
MAX_FILES = 2000
MAX_TERMS = 128


def _fields(row, label, required, optional=()):
    require_object(row, label)
    require_exact_fields(row, label=label, required=frozenset(required), optional=frozenset(optional))


def _plain(text, label, maximum=100):
    return routes._plain(text, label, maximum)


def _selection(row, brief=False):
    required = {"repo", "checkout", "owner", "file"} if brief else {"repo", "checkout", "owner", "platform"}
    _fields(row, "source", required, {"shared"} if brief else {"shared", "scope", "modules", "note_paths"})
    row["repo"] = validate_repo_ref(row["repo"], "repository").lower()
    row["owner"] = _plain(row["owner"], "owner")
    row["shared"] = require_bool(row.get("shared", False), "shared")
    path = Path(require_text(row["checkout"], "checkout", 2000)).expanduser()
    if not path.is_absolute() or not str(path.resolve()).isprintable():
        raise DataError("Use absolute checkout paths.")
    row["checkout"] = str(path.resolve())
    if brief:
        row["file"] = source.scope_path(_plain(row["file"], "brief file", 500))
    else:
        row["platform"] = require_choice(row["platform"], "platform", formats.PLATFORMS)
        row["scope"] = source.scope_path(_plain(row["scope"], "scope", 500)) if "scope" in row else ""
        patterns = require_list(row.get("note_paths", ["**"]), "note_paths", minimum=1, maximum=50)
        row["note_paths"] = require_unique(
            [validate_glob(_plain(p, "note path", 300), "note path") for p in patterns], "note_paths"
        )
        modules = require_list(row.get("modules", []), "modules", maximum=50)
        row["modules"] = require_unique([source.scope_path(_plain(m, "module", 500)) for m in modules], "modules")


def _spec(path):
    if not path.is_file() or path.is_symlink():
        raise DataError("Use a regular private comparison file.")
    spec = read_json_file(path)
    _fields(spec, "comparison", {"schema", "team", "owner", "apps", "topics"}, {"brief", "max_bytes", "parent_owner"})
    if spec["schema"] != SCHEMA:
        raise DataError(f"Use {SCHEMA}.")
    spec["team"] = layerauthor.identifier(spec["team"])
    spec["owner"] = _plain(spec["owner"], "Team owner")
    if "parent_owner" in spec:
        spec["parent_owner"] = _plain(spec["parent_owner"], "Organisation owner")
    spec["max_bytes"] = require_int(spec.get("max_bytes", MAX_BYTES), "max_bytes", minimum=1, maximum=MAX_BYTES)
    apps = require_list(spec["apps"], "apps", minimum=2, maximum=16)
    for app in apps:
        _selection(app)
    repos = require_unique([app["repo"] for app in apps], "apps")
    require_unique([app["checkout"] for app in apps], "checkouts")
    if "brief" in spec:
        _selection(spec["brief"], True)
    for row in apps + ([spec["brief"]] if "brief" in spec else []):
        root = Path(row["checkout"])
        if path.resolve().is_relative_to(root) or paths.tug_home().resolve().is_relative_to(root):
            raise DataError("Keep the comparison file and TUG_HOME outside all selected checkouts.")
    terms = 0
    for topic in require_list(spec["topics"], "topics", minimum=1, maximum=50):
        _fields(topic, "topic", {"key", "title", "target", "variants"}, {"owner", "project"})
        topic["key"] = validate_slug(topic["key"], "topic key")
        topic["title"] = _plain(topic["title"], "title", 150)
        topic["target"] = routes.resource_key(topic["target"], "target")
        kind, name = topic["target"].split(":", 1)
        if kind not in {"agent", "skill", "rule", "knowledge", "requirement"}:
            raise DataError("Select knowledge, a rule, an agent, a skill or an inherited requirement.")
        if kind == "knowledge":
            validate_slug(name, "note name", 60)
        if "owner" in topic:
            topic["owner"] = _plain(topic["owner"], "topic owner")
        if "project" in topic:
            topic["project"] = require_choice(topic["project"], "project", frozenset(repos))
        variants = require_object(topic["variants"], "variants")
        if not variants:
            raise DataError("Supply at least one variant per topic.")
        for label, variant in variants.items():
            if label != validate_slug(label, "variant"):
                raise DataError("Remove spaces around the variant name.")
            _fields(variant, "variant", {"match", "content"}, {"intent"})
            variant["content"] = routes._plain(variant["content"], "proposed wording", 8000, lines=True)
            matches = require_list(variant["match"], "match", minimum=1, maximum=20)
            variant["match"] = [_plain(m, "literal", 200) for m in matches]
            if "intent" in variant:
                variant["intent"] = _plain(variant["intent"], "brief literal", 300)
            terms += len(matches) + 1
    if terms > MAX_TERMS:
        raise DataError("Narrow the comparison to 128 search terms including variant names.")
    for key in ("key", "target"):
        require_unique([t[key] for t in spec["topics"]], key)
    return spec


@dataclass
class Input:
    selection: dict
    revision: str = ""
    files: list = field(default_factory=list)
    excluded: Counter = field(default_factory=Counter)
    guidance: str = ""
    project_id: str | None = None
    parent: dict | None = None
    inherited: tuple = ()
    protected: permissions.Compiled | None = None
    citations: dict[str, str] = field(default_factory=dict)

    @property
    def repo(self):
        return self.selection["repo"]

    @property
    def root(self):
        return Path(self.selection["checkout"])

    @property
    def brief(self):
        return "file" in self.selection

    def pin(self):
        return {
            "selection": self.selection,
            "revision": self.revision,
            "files": self.files,
            "excluded": self.excluded,
            "guidance": self.guidance,
            "parent": self.parent,
        }


def _guidance(item):
    root = item.root
    if syncgate.problem(root):
        raise DataError(f"{item.repo} needs a completed sync.")
    if not apprepo.has_layered_config(root):
        item.guidance = source.local_context(root)["revision"]
        return
    current, wanted = layersync.active(root)
    doc = current.document
    if "team" in doc["sources"]:
        raise DataError("This workflow builds a new Team. Review existing Team changes separately.")
    if (doc["repo"] and doc["repo"].lower() != item.repo) or (
        not item.brief and doc["platform"] != item.selection["platform"]
    ):
        raise DataError(f"{item.repo} differs from the installed scope.")
    item.guidance = source.digest(doc)
    item.parent = doc["sources"].get("organisation")
    application = layers.read_application(root)
    if application.project:
        item.project_id = application.project.id
    item.inherited = tuple(d for d in current.snapshot.contributions if d.role != layers.Role.CORE)
    item.protected = wanted.compiled


def _inventory(item, guidance=None):
    root, row = item.root, item.selection
    if not root.is_dir():
        item.excluded["missing checkout"] += 1
        return
    address = detect.remote_address(root)
    if apprepo.find_app_repo(root).resolve() != root or not address or address.slug.lower() != item.repo:
        raise DataError(f"Check the Git root and remote identity for {item.repo}.")
    row["host"] = address.host
    (guidance or _guidance)(item)
    try:
        item.revision = source.revision(root, "HEAD")
        if item.brief:
            path = row["file"]
            entries = list(source.tree(root, item.revision, path))
            if (
                len(entries) != 1
                or entries[0][0] != path
                or entries[0][1] not in ("100644", "100755")
                or entries[0][3] > source.MAX_FILE
                or source.ignored(root, [path])
            ):
                item.excluded["unavailable brief"] += 1
                return
            files = [{"path": path, "blob": entries[0][2], "size": entries[0][3], "module": "brief"}]
        else:
            files, item.excluded = source.inventory(root, item.revision, row["scope"])
        for file in files:
            if row.get("modules") and file["module"] not in row["modules"]:
                item.excluded["outside modules"] += 1
            elif item.protected and permissions.match(item.protected, file["path"]):
                item.excluded["protected"] += 1
            else:
                item.files.append(file)
    except (TugError, OSError):
        item.excluded["unavailable snapshot or scope"] += 1


def _plan(spec):
    items = [Input(row) for row in spec["apps"]]
    if "brief" in spec:
        items.append(Input(spec["brief"]))
    for item in items:
        _inventory(item)
    if any(spec["team"] in {i.project_id, (i.parent or {}).get("id")} for i in items if not i.brief):
        raise DataError("Choose a Team ID distinct from the Organisation and Project IDs.")
    parents = [i.parent for i in items if not i.brief and i.guidance]
    if parents and any(p != parents[0] for p in parents):
        raise DataError("Use the same approved Organisation revision for every app.")
    if parents and parents[0] and "parent_owner" not in spec:
        raise DataError("Set parent_owner for the approved Organisation.")
    count = sum(len(i.files) for i in items)
    size = sum(f["size"] for i in items for f in i.files)
    if count > MAX_FILES or size > spec["max_bytes"]:
        raise DataError(f"{count} files and {size} bytes exceed the budget. Narrow the scope or modules.")
    token = source.digest([SCHEMA, ANALYSER, str(installed_version()), spec, [i.pin() for i in items]])[:24]
    return items, token


def _show(items):
    for item in items:
        row = item.selection
        scope = row["file"] if item.brief else row["scope"] or "whole app"
        print(f"{row['checkout']} · {row.get('host', 'unavailable')}")
        print(
            f"{item.repo} · {row.get('platform', 'brief')} · {row['owner']} · {scope} · "
            f"{'Team citations' if row['shared'] else 'private citations'} · {item.revision or 'unavailable'}"
        )
        print(
            f"  {len(item.files)} files · {sum(f['size'] for f in item.files)} bytes · "
            f"modules {row.get('modules') or 'all'} · exclusions {dict(item.excluded)}"
        )
        if not item.brief:
            print(f"  Team note scope {item.repo} · {row['note_paths']}")
        if item.parent:
            print(f"  Organisation {item.parent['identity']} at {item.parent['commit']}")
        for d in item.inherited:
            print(f"  {d.role} {d.item.kind}:{d.item.id} ({d.item.category})")
    print("Team notes identify the apps and note paths. Citation access requires your confirmation.")
    print("Offline only. No model calls. No host permissions, hook trust or signed publishing granted.")


def _search(item, file, terms):
    text, reason = source.source(item.root, file["blob"])
    hits = []
    if not reason:
        if not item.brief:
            text = bootstrap_literals.searchable(file["path"], text)
        for key, variant, literals in terms:
            offsets = [pos for term in literals if (pos := text.find(term)) >= 0]
            if offsets:
                hits.append([key, variant, text.count("\n", 0, min(offsets)) + 1])
    return {"reason": reason, "hits": hits}


def _citation_revision(item, previous, ancestors):
    """Keep a verified link to the same file blob while its commit remains in the selected history."""
    locksource.revision(previous)
    if previous == item.revision:
        return previous
    if previous not in ancestors:
        try:
            source.read(item.root, "merge-base", "--is-ancestor", previous, item.revision, limit=128)
            ancestors[previous] = previous
        except (TugError, OSError):
            ancestors[previous] = item.revision
    return ancestors[previous]


def _scan(folder, items, topics, limit):
    """A file cache key includes the exact Git blob, audience, query and analyser schema."""
    results = []
    started = 0
    for item in items:
        terms = []
        for topic in topics:
            if topic.get("project") and not item.brief and topic["project"] != item.repo:
                continue
            for name, variant in topic["variants"].items():
                if item.brief and "intent" not in variant:
                    continue
                terms.append((topic["key"], name, [variant["intent"]] if item.brief else variant["match"]))
        query = source.digest([SCHEMA, ANALYSER, str(installed_version()), item.selection, terms])
        skipped = Counter()
        reused = 0
        scanning = False
        ancestors = {}
        hits = []
        for file in item.files:
            key = source.digest([query, file])
            path = folder / f"{key}.evidence"
            if path.exists():
                record = bootstrap.load(path)
                if record.get("key") != key:
                    raise DataError("Evidence checkpoint mismatch.")
                reused += 1
            else:
                if not scanning:
                    if limit and started >= limit:
                        print("Paused. Repeat the confirmed command to resume.")
                        return None
                    started += 1
                    scanning = True
                try:
                    record = dict(_search(item, file, terms), key=key, revision=item.revision)
                except (TugError, OSError):
                    # A missing local Git object can become available on retry.
                    skipped["unavailable blob"] += 1
                    continue
                bootstrap.save(path, record)
            if record["reason"]:
                skipped[record["reason"]] += 1
            if record["hits"]:
                item.citations[file["path"]] = _citation_revision(item, record["revision"], ancestors)
            for topic, variant, line in record["hits"]:
                if len(hits) >= 1000:
                    raise DataError("Too many matches in one source. Narrow the scope or search terms.")
                hits.append(
                    {"topic": topic, "variant": variant, "path": file["path"], "blob": file["blob"], "line": line}
                )
        print(f"{item.repo} · reused {reused}/{len(item.files)} · screened out {dict(skipped)}")
        results.append(
            {
                "hits": hits,
                "skipped": skipped,
                "complete": bool(item.files)
                and not skipped
                and not item.excluded.keys() - {"outside modules", "other file type"},
            }
        )
    return results


def _choice(args):
    choice = args.resolve if args.resolve is not None else args.delegate
    if choice is None:
        if args.reason is not None:
            raise DataError("Supply --reason with --resolve or --delegate.")
        return None
    key, _, value = choice.partition("=")
    return {
        "key": key,
        "action": "resolve" if args.resolve is not None else "delegate",
        "value": _plain(value, "variant or owner"),
        "reason": _plain(args.reason, "reason", 500),
    }


def _compare(folder, spec, items, results, choice, verified):
    candidates = []
    applied = False
    for topic in spec["topics"]:
        observations, intent, evidence, dependencies = set(), set(), [], []
        apps = []
        matched = []
        complete = True
        for item, result in zip(items, results, strict=True):
            if not item.brief:
                if topic.get("project", item.repo) != item.repo:
                    continue
                apps.append(item)
            elif not any("intent" in v for v in topic["variants"].values()):
                continue
            hits = [h for h in result["hits"] if h["topic"] == topic["key"]]
            if hits and not item.brief:
                matched.append(item)
            complete &= result["complete"]
            # The plan pins HEAD. Decisions depend on the cited paths, blobs and
            # matches, plus guidance and coverage. Unrelated commits can reuse them.
            dependencies.append([item.selection, item.guidance, hits, result["complete"]])
            for hit in hits:
                (intent if item.brief else observations).add(hit["variant"])
                evidence.append((item, hit))
        key = source.digest([topic, spec["team"], spec["owner"], spec.get("parent_owner"), dependencies])[:24]
        print(
            f"\n{topic['key']} · {topic['target']} · observed in {len(matched)}/{len(apps)} apps · "
            f"{'selected scope' if complete else 'partial coverage'}"
        )
        for item, hit in evidence:
            print(
                f"  {'Product intent' if item.brief else 'Observed'} · {hit['variant']} · "
                f"{item.repo}@{item.revision[:12]} {hit['path']} L{hit['line']}"
            )
        variants = observations | intent
        if not observations:
            print("  No application evidence.")
            continue
        decision = None
        if len(variants) > 1:
            path = folder / f"{key}.choice"
            if choice and choice["key"] == key:
                if choice["action"] == "resolve" and choice["value"] not in variants:
                    raise DataError("Select a variant shown in the comparison.")
                bootstrap.save(path, choice)
                applied = True
            decision = bootstrap.load(path) if path.exists() else None
            if decision and decision["key"] != key:
                raise DataError("Conflict decision mismatch.")
            if not decision or decision["action"] == "delegate":
                print(f"  Open conflict {key} · {', '.join(sorted(variants))}")
                if decision:
                    print(f"  Delegated privately to {decision['value']} · {decision['reason']}")
                print(f"  Use --resolve {key}=VARIANT or --delegate {key}=OWNER with --reason.")
                continue
            selected = decision["value"]
            print(f"  Resolved as {selected} · {decision['reason']}. Contrary observations remain above.")
        else:
            selected = next(iter(variants))
        if not complete:
            print("  Incomplete evidence. No proposal.")
            continue
        if len(matched) != len(apps) and len(matched) != 1:
            print("  No evidence in some apps. Review scope before sharing.")
            continue
        try:
            # A change elsewhere must not silently refresh a note's verification date.
            stamp = folder / f"{key}.verified"
            note = topic["target"].startswith("knowledge:")
            first_verified = bootstrap.load(stamp)["date"] if note and stamp.exists() else verified
            candidate = team_candidates.build(
                spec, topic, matched, evidence, selected, intent, key, decision, first_verified
            )
            if note and not stamp.exists():
                bootstrap.save(stamp, {"date": first_verified})
            candidates.append(candidate)
        except DataError as error:
            print(f"  Blocked · {error}")
    if choice and not applied:
        raise DataError("No matching current conflict. Review the comparison again.")
    return candidates


def _run(args):
    spec = _spec(args.spec)
    items, token = _plan(spec)
    _show(items)
    if not args.confirm:
        if args.propose or args.resolve or args.delegate or args.reason or args.limit is not None:
            raise DataError("Preview first. Authorise the workload with --confirm.")
        print(f"To authorise these snapshots and citation audiences, repeat with --confirm {token}")
        return 0
    if token != args.confirm:
        raise DataError("Inputs changed. Preview the comparison again.")
    if args.limit is not None and args.limit < 1:
        raise DataError("Use a positive repository limit.")
    choice = _choice(args)
    if args.propose and (choice or args.limit):
        raise DataError("Review the full comparison before selecting proposals.")
    ctx = {"local": True, "checkout": str(args.spec.resolve()), "actor": f"team-{os.getuid()}"}
    folder = bootstrap.private_folder(items[0].root, ctx)
    with bootstrap.scan_lock(folder) as locked:
        if not locked:
            raise DataError("Another comparison is active.")
        results = _scan(folder, items, spec["topics"], args.limit)
        if results is None:
            return 0
        if _plan(_spec(args.spec))[1] != token:
            raise DataError("A revision, exclusion or guidance input changed. Preview again.")
        checkpoint = folder / f"{token}.comparison"
        verified = bootstrap.load(checkpoint)["verified"] if checkpoint.exists() else date.today().isoformat()
        bootstrap.save(
            checkpoint, {"verified": verified, "spec": spec, "pins": [i.pin() for i in items], "results": results}
        )
        candidates = _compare(folder, spec, items, results, choice, verified)
        return team_candidates.review(folder, candidates, args.propose)


def run(args):
    with gitrun.local_only():
        try:
            return _run(args)
        except OSError as error:
            raise DataError("Cannot read or store the private comparison. Check local access and retry.") from error
