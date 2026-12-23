"""Say what engineering guidance is missing or stale, and what could not be checked.

This module reads the declared, locked and installed configuration, the guidance
in effect and the committed tree. It never fetches, writes into the application,
publishes or adopts anything. The result is a list of findings with their
evidence. It is not a score and not a compliance certificate.
"""

from __future__ import annotations

import argparse
import re
from collections import defaultdict
from datetime import datetime
from functools import partial
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from tugboat import (
    acceptance,
    aitools,
    apprepo,
    assessment,
    checksprofile,
    configlock,
    decisionstate,
    detect,
    estate,
    formats,
    globmatch,
    knowledge,
    layers,
    layersync,
    locksource,
    observed,
    permissions,
    profile,
    questionstate,
    records,
    recordstore,
    recordverify,
    reportpage as page,
    resolution,
    reviewplan,
    risks,
    secretscan,
    syncgate,
    taskstate,
    teamcopy,
)
from tugboat import bootstrap_classify as classify
from tugboat import bootstrap_refresh as refresh
from tugboat import bootstrap_source as source
from tugboat import finding_routes as routes
from tugboat.address import parse_team_repo_address
from tugboat.confirmation import digest
from tugboat.errors import EXIT_OK, DataError, TugError
from tugboat.recordstore import record_path
from tugboat.strict_json import parse_json, pretty_json, read_json_file

SCHEMA = "tug.gaps/1"
MARKER = "<!doctype html>\n<!-- tugboat gaps report -->\n"
MAX_PRIOR = 4 * 1024 * 1024
MAX_NAMED = 5

# The order of the report. Only the first group is a confirmed problem.
CATEGORIES = {
    "gap": "Confirmed gaps",
    "unassessed": "Not assessed",
    "exception": "Accepted exceptions",
    "recommendation": "Recommendations",
    "unused": "Intentionally not used",
}
# Areas that depend on the guidance in effect. Without it, nothing in them was rechecked.
GUIDANCE_AREAS = ("requirements", "reviewers", "controls", "modules", "decisions", "knowledge", "duplication", "conflicts")
# Whole words in a path that suggest sensitive code. A guess from a name is only ever a recommendation.
# The Core review rules match parts of words, so `authoring.py` would count. Those are made to review a change.
SENSITIVE_WORDS = {
    "authentication": "auth oauth authentication login signin session password passkey",
    "permissions": "authorization authorisation permission permissions entitlement entitlements rbac acl",
    "secrets": "secret secrets token tokens credential credentials apikey privatekey keystore keychain",
    "personal data": "privacy pii personal userprofile userdata email birthdate",
    "payments": "payment payments billing invoice checkout stripe purchase purchases wallet creditcard",
}
AUTHOR_GOALS = {routes.ORGANISATION: "organisation", routes.TEAM: "product", routes.PROJECT: "application"}
_WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+")
NOT_SOURCE = source.SKIP - {"secrets", "private", "credentials", "signing", "keys", "config", "configuration"}
TEST_FILE = re.compile(r"(?i:(^|/)(tests?|spec|__tests__|androidtest|uitests?)/|(^|/)test_|[._-](test|spec)\.)"
                       r"|[a-z0-9](Tests?|Spec)(/|\.[A-Za-z]+$)")
OWNER_FILES = (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS")
_TEMPORARY = re.compile(r"[^\s'\"]*/tug-lock-[^/\s'\"]+/")


def _named(values, maximum: int = MAX_NAMED) -> str:
    values = list(values)
    more = f" and {len(values) - maximum} more" if len(values) > maximum else ""
    return ", ".join(values[:maximum]) + more


def _reason(error: BaseException | str) -> str:
    """One line of a message. Temporary folders change on every run, so they are removed."""
    text = _TEMPORARY.sub("", " ".join(str(error).split()))
    return "[redacted]" if secretscan.find(text) else text[:600]


def _moment(record: dict) -> tuple[datetime, str]:
    return datetime.fromisoformat(record["at"]), record["id"]


def _suggested(path: str) -> list[str]:
    """The kinds of sensitive work that the words of a path suggest."""
    words = [word.lower() for word in _WORD.findall(path)]
    words += [first + second for first, second in zip(words, words[1:])]  # sign-in, api_key, UserProfile
    return [f"file names suggest {kind}" for kind, known in SENSITIVE_WORDS.items() if set(words) & set(known.split())]


def _fields(item: layers.Item) -> tuple[dict, str]:
    """The header and body of one shared or Project definition."""
    fields, body = parse_json(item.content)
    return fields, body


class Effective(NamedTuple):
    """What applies to this application, or as much of it as could be read."""

    mode: str  # core, team or layered
    app: str
    platform: str
    declared: tuple[str, ...]
    revisions: dict[str, str]
    definitions: tuple[resolution.Definition, ...] | None
    contributions: tuple[resolution.Definition, ...]
    policies: dict[str, dict[str, bytes]]
    note_evidence: dict
    lock: configlock.Result | None = None


class Assessment:
    def __init__(self) -> None:
        self.items: dict[str, dict] = {}
        self.subjects: dict[str, dict[str, str]] = defaultdict(dict)  # area, then subject and its layer
        self.unread: set[str] = set()
        self.notes: list[str] = []

    def seen(self, area: str, subject: str, layer: str = routes.PROJECT) -> None:
        self.subjects[area].setdefault(subject, layer)

    def add(self, category: str, area: str, subject: str, problem: str, *, checked: str, why: str, next_step: str,
            evidence=(), missing: str = "", layer: str = routes.PROJECT, owner: str | None = None,
            priority: int | None = None, control: str | None = None) -> None:
        key = routes.digest([area, problem, subject])[:12]
        if category != "unused":
            self.subjects[area][subject] = layer
        evidence = [str(entry) for entry in evidence]
        self.items[key] = dict(
            id=key, category=category, area=area, subject=subject, layer=layer,
            owner=owner or routes._OWNERS[layer],
            priority=priority or {"gap": 2, "unassessed": 2, "exception": 3, "recommendation": 3, "unused": 4}[category],
            checked=checked, why=why, evidence=evidence,
            missing=missing or ("" if evidence else "No evidence is available."),
            next_step=next_step, control=control)


# ------------------------------------------------------------ what applies


def _core_definitions() -> tuple[resolution.Definition, ...]:
    return resolution.resolve((layers.core(),), platform="general", repo=None).effective


def _app_name(repo: Path) -> str:
    remote = detect.remote_address(repo)
    return remote.slug.lower() if remote else repo.name


def _lock_failure(repo: Path, report: Assessment, error: BaseException) -> configlock.Result | None:
    """Tell a conflict, an outdated lock and missing access apart. Return what can still be read."""

    def attempt(action):
        try:
            return configlock.run(repo, action, say=lambda _: None)
        except (TugError, OSError, UnicodeError):
            return None

    conflict = error.__cause__
    if isinstance(conflict, layers.Conflict):
        role = routes.PROJECT if f"{apprepo.LOCAL_FOLDER}/" in conflict.rejected else routes.TEAM
        report.add("gap", "conflicts", f"{conflict.item.kind}:{conflict.item.id}", "conflict", priority=1,
                   checked="The layered definitions were resolved against each other.",
                   why=f"Conflicting guidance cannot be applied. {conflict.reason}.",
                   evidence=(conflict.inherited, conflict.rejected), layer=role,
                   next_step=f"Remove the definition in {conflict.rejected} or restore the inherited value.")
        return attempt("authority")
    if preview := attempt("preview"):
        report.add("gap", "layers", "lock", "drift", priority=1, checked="The lock was compared with its inputs.",
                   why="Tasks use the lock. It no longer matches the declared configuration.",
                   evidence=(apprepo.LOCK, _reason(error)), next_step="Run tug lock preview, then tug lock update.")
        return preview
    if shared := attempt("authority"):
        report.add("gap", "layers", "project", "project-invalid", priority=1,
                   checked="The Project guidance was read with the shared layers.",
                   why="The Project guidance cannot be loaded.", evidence=(_reason(error),),
                   next_step="Correct the named Project file, then run tug lock preview.")
        return shared
    report.add("unassessed", "layers", "shared", "access", priority=1,
               checked="The locked sources were read offline.",
               why="Guidance that cannot be read is unknown. It is not treated as current.",
               missing=_reason(error), next_step="Restore access or the trusted cache, then run tug sync.")
    return None


def _layered(repo: Path, report: Assessment) -> Effective:
    app, platform, declared, lock, result = _app_name(repo), "general", (), {}, None
    try:
        config = layers.read_application(repo)
        declared = tuple(role for role, value in (
            (routes.ORGANISATION, config.organisation), (routes.TEAM, config.team), (routes.PROJECT, config.project)) if value)
    except (TugError, OSError, UnicodeError) as error:
        report.add("gap", "layers", "configuration", "invalid", priority=1, checked="The declared layers were read.",
                   why="An invalid declaration stops every layer.", evidence=(apprepo.CONFIG, _reason(error)),
                   next_step=f"Correct {apprepo.CONFIG}.")
        return Effective("layered", app, platform, declared, {}, None, (), {}, {})
    for role in declared:
        report.seen("layers", role, role)
    if not (repo / apprepo.LOCK).is_file():
        report.add("gap", "layers", "lock", "not-locked", priority=1, checked="The declared layers were compared with the lock.",
                   why="Declared guidance does not apply until it is locked.", evidence=(apprepo.CONFIG,),
                   missing=f"{apprepo.LOCK} does not exist.", next_step="Run tug lock create.")
        return Effective("layered", app, platform, declared, {}, None, (), {}, {})
    try:
        lock = configlock.read_lock(repo, "preview")[1]
        app, platform = (lock.get("repo") or app).lower(), lock.get("platform", platform)
        result = configlock.run(repo, "frozen", say=lambda _: None)
    except (TugError, OSError, UnicodeError) as error:
        report.unread.add("layers")
        result = _lock_failure(repo, report, error)
    else:
        try:
            layersync.active(repo)
        except (TugError, OSError, UnicodeError) as error:
            report.add("gap", "layers", "installation", "not-installed", priority=1,
                       checked="The installed tool files were compared with the lock.",
                       why="The coding tools do not get the locked guidance.", evidence=(_reason(error),),
                       next_step="Run tug init --resume.")
        else:
            report.seen("layers", "installation")
    if incomplete := syncgate.problem(repo):
        report.add("gap", "layers", "sync", "incomplete", priority=1, checked="The last sync was checked.",
                   why="An interrupted sync leaves the guidance unknown.", evidence=(incomplete["reason"],),
                   next_step="Run tug sync.")

    revisions = {role: entry["commit"] for role, entry in (lock.get("sources") or {}).items() if "commit" in entry}
    try:
        trusted = locksource.trusted_sources(repo, platform, lock.get("repo"), revisions)
    except (TugError, OSError, UnicodeError):
        trusted = {}  # The failure above already names why the sources cannot be read.
    for item in trusted.values():
        if item.role in revisions and item.current != revisions[item.role]:
            report.add("recommendation", "layers", item.role, "newer-revision", layer=item.role,
                       checked="The locked revision was compared with the approved one.",
                       why="Newer approved guidance is available.",
                       evidence=(f"locked {revisions[item.role][:12]}", f"approved {item.current[:12]}"),
                       next_step="Run tug lock preview and review the changes.")
    if not result:
        return Effective("layered", app, platform, declared, revisions, None, (), {}, {})
    return Effective("layered", app, platform, declared, revisions, result.snapshot.effective,
                     result.snapshot.contributions, result.policies, result.evidence, result)


def _team(repo: Path, state: dict, report: Assessment) -> Effective:
    address = parse_team_repo_address(state["team_repo"])
    app, platform, revision = _app_name(repo), "general", state.get("revision", "")
    definitions, policies = None, {}
    report.seen("layers", routes.TEAM, routes.TEAM)
    if incomplete := syncgate.problem(repo):
        report.add("gap", "layers", "sync", "incomplete", priority=1, checked="The last sync was checked.",
                   why="An interrupted sync leaves the guidance unknown.", evidence=(incomplete["reason"],),
                   next_step="Run tug sync.")
    try:
        team = source.context(repo)
        app, platform = team["app"], team["platform"]
        if not team["current"]:
            report.add("recommendation", "layers", routes.TEAM, "newer-revision", layer=routes.TEAM,
                       checked="The installed Team copy was compared with the fetched team revision.",
                       why="Newer approved guidance is available.",
                       evidence=(f"installed {revision[:12]}", f"fetched {team['revision'][:12]}"), next_step="Run tug sync.")
        definitions = tuple(
            resolution.Definition(layer.role, layer.id, item)
            for layer in (layers.core(), classify._team_layer(repo, state)) for item in layer.items
            if resolution._applies(item, platform, app))
        for name in (aitools.FILE, permissions.SOURCE, reviewplan.FILE):
            path = teamcopy.copy_path(repo) / name
            if path.is_file() and not path.is_symlink():
                policies[name] = path.read_bytes()
    except (TugError, OSError, UnicodeError) as error:
        report.add("unassessed", "layers", routes.TEAM, "access", priority=1, layer=routes.TEAM,
                   checked="The installed Team copy was read.",
                   why="Guidance that cannot be read is unknown. It is not treated as current.",
                   missing=_reason(error), next_step="Run tug sync, then tug doctor.")
    return Effective("team", app, platform, (routes.TEAM,), {routes.TEAM: revision}, definitions, definitions or (),
                     {routes.TEAM: policies}, {})


def effective(repo: Path, report: Assessment) -> Effective:
    if apprepo.has_layered_config(repo):
        found = _layered(repo, report)
    elif state := teamcopy.read_state(repo):
        found = _team(repo, state, report)
    else:
        definitions = None
        try:
            source.local_context(repo)  # Damaged Team inputs must not look like an unconfigured checkout.
            definitions = _core_definitions()
        except (TugError, OSError, UnicodeError) as error:
            report.add("gap", "layers", "configuration", "damaged", priority=1, checked="The installed inputs were read.",
                       why="Damaged inputs leave the guidance unknown.", evidence=(_reason(error),),
                       next_step="Run tug init --resume.")
        found = Effective("core", _app_name(repo), "general", (), {}, definitions, definitions or (), {}, {})
    # An absent optional layer is a choice. It is listed and it is never counted as a gap.
    for role in routes.LAYERS:
        if role not in found.declared:
            report.add("unused", "layers", role, "unused", layer=role, checked="The declared layers were read.",
                       why=f"No {role.capitalize()} layer is declared. This is not a gap.",
                       evidence=("No declaration in this application.",), next_step="Nothing to do.")
    if found.definitions is None:
        report.unread.update(GUIDANCE_AREAS)
        report.add("unassessed", "layers", "guidance", "not-read", priority=1, checked="The guidance in effect was read.",
                   why="Requirements, reviewers, controls, decisions and notes were not checked.",
                   missing="The guidance in effect.", next_step="Fix the layer findings first.")
    return found


# ------------------------------------------------------------ the tracked tree


class Tree(NamedTuple):
    head: str
    blobs: dict[str, str]
    sources: tuple[str, ...]  # tracked files that are not vendored or generated
    tests: tuple[str, ...]

    @property
    def folders(self) -> set[str]:
        """Folders that `tug bootstrap plan --path` accepts."""
        return {str(parent) for name in self.sources for parent in PurePosixPath(name).parents
                if str(parent) != "." and source.clean_path(str(parent))}


def _tree(repo: Path, report: Assessment) -> Tree | None:
    try:
        head = source.revision(repo, "HEAD")
        blobs = {name: blob for name, mode, blob, _ in source.tree(repo, head) if mode in ("100644", "100755")}
    except (TugError, OSError) as error:
        report.add("unassessed", "modules", "repository", "no-commit", checked="The committed tree was read.",
                   why="Modules, owners and paths are unknown without a commit.", missing=_reason(error),
                   next_step="Commit the source files and run this again.")
        report.unread.update(("modules", "tests", "ownership"))
        return None
    kept = tuple(sorted(
        name for name in blobs if not secretscan.find(name)
        and all(not part.startswith(".") and part.lower() not in NOT_SOURCE for part in name.split("/")[:-1])))
    return Tree(head, blobs, kept, tuple(name for name in kept if TEST_FILE.search(name)))


def _code_owners(repo: Path, tree: Tree) -> tuple[str, list[tuple[str, tuple[str, ...]]]]:
    """The first CODEOWNERS file, as path patterns. The last matching line wins."""
    for name in OWNER_FILES:
        if name not in tree.blobs:
            continue
        try:
            text = source.read(repo, "cat-file", "blob", tree.blobs[name], limit=256 * 1024).decode("utf-8", "replace")
        except (TugError, OSError):
            return name, []
        found = []
        for line in text.splitlines():
            words = line.split("#")[0].split()
            if not words:
                continue
            pattern, anchored = words[0].rstrip("/"), words[0].startswith("/")
            if pattern in ("", "*", "**"):
                pattern = "**"
            elif anchored:
                pattern = pattern.lstrip("/")
            elif "/" not in pattern:
                pattern = "**/" + pattern
            found.append((pattern, tuple("[redacted]" if source.sensitive(owner) else owner for owner in words[1:])))
        return name, found
    return "", []


class Module(NamedTuple):
    name: str
    files: tuple[str, ...]
    reasons: tuple[str, ...]
    declared: bool  # A policy names it. Otherwise only its file names suggest it.


def _sensitive(tree: Tree, found: Effective, report: Assessment) -> list[Module]:
    patterns = []
    for role, files in found.policies.items():
        try:
            if permissions.SOURCE in files:
                for entry in formats.validate_protected_paths(parse_json(files[permissions.SOURCE].decode()))["paths"]:
                    if entry["platform"] in ("any", found.platform):
                        patterns.append((entry["pattern"], f"{role} protected path {entry['pattern']}"))
            if reviewplan.FILE in files:
                for pattern in reviewplan.validate(parse_json(files[reviewplan.FILE].decode()))["paths"]:
                    patterns.append((pattern, f"{role} security review path {pattern}"))
        except (TugError, UnicodeError) as error:
            report.add("gap", "controls", f"{role} policy", "invalid-policy", priority=1, layer=role,
                       checked="The path policies were read.", why="An invalid policy protects nothing.",
                       evidence=(_reason(error),), next_step="Correct the policy in its repository and sync.")
    roots = {str(PurePosixPath(name).parent) for name in tree.sources
             if name.split("/")[-1] in source.MANIFESTS and "/" in name}
    tests = set(tree.tests)
    modules: dict[str, tuple[set, set, list]] = {}
    for name in tree.sources:
        if name in tests:
            continue
        declared = [label for pattern, label in patterns if globmatch.matches(pattern, name)]
        heuristic = _suggested(name) if name.rsplit(".", 1)[-1].lower() in source.SUFFIXES else []
        if declared or heuristic:
            files, reasons, policy = modules.setdefault(source.module(name, roots), (set(), set(), []))
            files.add(name)
            reasons.update(declared + heuristic)
            policy.extend(declared)
    return [Module(name, tuple(sorted(files)), tuple(sorted(reasons)), bool(policy))
            for name, (files, reasons, policy) in sorted(modules.items())]


# ------------------------------------------------------------ the checks


def _blobs_at(repo: Path, commit: str) -> dict[str, str] | None:
    """The files of an earlier commit. None when this clone does not have it."""
    try:
        return {name: blob for name, _, blob, _ in source.tree(repo, commit)}
    except (TugError, OSError):
        return None


class TestRun(NamedTuple):
    known: bool  # False when runs can exist and cannot be read.
    commit: str | None  # of the latest passing test run with the current check profile


def _check_modules(repo: Path, found: Effective, tree: Tree, report: Assessment, tests: TestRun) -> None:
    modules = _sensitive(tree, found, report)
    if not modules:
        return
    owners_file, owned = _code_owners(repo, tree)
    apps = []
    if found.mode == "team":
        loaded = estate.load(repo)
        apps = estate.apps_of(loaded.apps or [], found.app)
        if loaded.problem:
            report.notes.append(loaded.problem)

    def owners(path: str) -> tuple[str, ...]:
        line = next((who for pattern, who in reversed(owned) if globmatch.matches(pattern, path)), None)
        if line is not None:
            return line
        return tuple(match.owner for match in estate.owners_of(apps, path)) if apps else ()

    scoped = []
    for definition in found.definitions or ():
        item = definition.item
        if definition.role == routes.CORE or item.kind not in ("knowledge", "decision", "skill"):
            continue
        fields = _fields(item)[0]
        for pattern in fields.get("project_paths" if item.kind == "skill" else "paths", ()):
            scoped.append((pattern, f"{item.kind}:{item.id}"))

    at_run = _blobs_at(repo, tests.commit) if tests.commit else None
    scan = "tug bootstrap refresh" if found.mode == "layered" else "tug bootstrap plan"
    for module in modules:
        subject = f"module:{module.name}"
        evidence = (*module.files[:MAX_NAMED], *module.reasons[:MAX_NAMED])
        why = ("It is sensitive: " if module.declared else "It may be sensitive: ") + _named(module.reasons) + "."
        # Nothing but a policy makes a module critical. A name alone never confirms a gap.
        shortfall, priority = ("gap", 1) if module.declared else ("recommendation", 3)
        who = {path: owners(path) for path in module.files}
        accountable = ", ".join(sorted({name for names in who.values() for name in names})) or None
        report.seen("ownership", subject)
        if unowned := sorted(path for path, names in who.items() if not names):
            report.add(shortfall, "ownership", subject, "no-owner", priority=priority,
                       checked="CODEOWNERS" + (" and the estate map were" if found.mode == "team" else " was") + " read.",
                       why=why + " Nobody is named to decide about it.",
                       evidence=(*unowned[:MAX_NAMED], owners_file or "No CODEOWNERS file."),
                       missing=f"No owner for {_named(unowned)}.",
                       next_step=f"Add an owner line to {owners_file or 'CODEOWNERS'}.")
        if found.definitions is not None:
            report.seen("modules", subject)
            if not any(globmatch.matches(pattern, path) for pattern, _ in scoped for path in module.files):
                report.add("recommendation", "modules", subject, "no-guidance", owner=accountable,
                           checked="Knowledge, decisions and Project skills were matched against its files.",
                           why=why + " No guidance is scoped to it.", evidence=evidence,
                           missing="No scoped note, decision or skill.", control="guidance",
                           next_step=f"Run {scan}" + (f" --path {module.name}." if module.name in tree.folders else "."))
        report.seen("tests", subject)
        stems = {PurePosixPath(path).stem.lower() for path in module.files}
        named = [test for test in tree.tests
                 if any(len(stem) >= 3 and stem in PurePosixPath(test).stem.lower() for stem in stems)]
        # A pass holds while the module and its tests are the ones that ran.
        current = at_run is not None and all(at_run.get(path) == tree.blobs[path] for path in (*module.files, *named))
        if named and current:
            continue
        if named:
            state = ("Its files or tests changed after the last passing run." if at_run is not None
                     else "No passing test run is recorded." if tests.known else "Test runs cannot be read.")
            category, problem, note, missing = (
                "unassessed", "tests-not-run", "Test files name it. " + state, "A passing test run of the current files.")
        elif current:
            category, problem, note, missing = (
                "recommendation", "no-named-test", "The tests pass, and no test file is named after its files.",
                "A test file named after these files.")
        elif not tests.known:
            category, problem, note, missing = (
                "unassessed", "tests-unknown", "No test file is named after its files. Test runs cannot be read.",
                "Recorded test runs.")
        else:
            category, problem, note, missing = (
                shortfall, "no-verified-test",
                "No test file is named after its files and no passing test run covers them.",
                "A verified test of this module.")
        ran = (f"last passing run at {tests.commit[:12]}",) if tests.commit else ()
        report.add(category, "tests", subject, problem, owner=accountable, priority=priority if category == shortfall else None,
                   checked="Test file names and recorded test runs were read. Coverage was not measured.",
                   why=why + " " + note, evidence=(*named[:MAX_NAMED], *module.files[:MAX_NAMED], *ran), missing=missing,
                   next_step="Add or name the tests, then run tug checks run.")


def _records(found: Effective, state: dict | None, report: Assessment) -> recordverify.Checked | None:
    """The verified records on this machine. None when there is no store to read."""
    if found.mode != "team" or not state:
        return None
    try:
        address = parse_team_repo_address(state["team_repo"])
        if not recordstore.is_worktree(recordstore.folder(address)):
            raise TugError("This machine has no readable record store.")
        checked = recordverify.load(address, read_only=True)
    except (TugError, OSError, UnicodeError) as error:
        report.unread.update(("verification", "tests", "exceptions", "approvals"))
        report.add("unassessed", "verification", "records", "unavailable", checked="The local record store was looked for.",
                   why="Recorded runs, decisions and exceptions are unknown.", missing=_reason(error),
                   next_step="Run tug sync, then tug records status.")
        return None
    report.notes.append("Records are read from this machine. Records of teammates that were not fetched are unseen.")
    unused = len(checked.unverified) + len(checked.listing.unreadable)
    if unused or checked.listing.cut_short:
        report.add("unassessed", "verification", "records", "partial", checked="The local record store was read.",
                   why="A record that cannot be read or verified can change a result.",
                   missing=f"{unused} records are not used." if unused else "Too many records.",
                   next_step="Run tug records status.")
    return checked


def _app_records(checked: recordverify.Checked, app: str) -> list[dict]:
    return [stored.record for stored in checked.listing.records if stored.record.get("repo", "").lower() == app]


def _runs(kept: list[dict], name: str) -> list[tuple[datetime, dict, dict]]:
    return sorted(((datetime.fromisoformat(r["at"]), r, check) for r in kept if r.get("report") == records.CHECKS
                   for check in r["checks"] if check["name"] == name), key=lambda row: (row[0], row[1]["id"]))


def _run_checks(repo: Path) -> str:
    return "tug checks run" if checksprofile.path(repo).is_file() else "tug checks new, then tug checks run"


def _check_commands(repo: Path, found: Effective, tree: Tree | None, checked: recordverify.Checked | None,
                    report: Assessment) -> TestRun:
    """Say which declared commands have a passing run that still applies."""
    commands: dict[str, tuple[str, str]] = {}
    try:
        if found.mode == "layered":
            for definition in found.definitions or ():
                if definition.item.kind == "command":
                    commands[definition.item.id] = (str(definition.role), definition.path)
        elif declared := checksprofile.load(repo):
            for step in checksprofile.steps(declared):
                if step.argv:
                    commands[step.name] = (routes.PROJECT, checksprofile.FILE)
    except (TugError, OSError, UnicodeError) as error:
        report.add("gap", "verification", "commands", "invalid-profile", checked="The check commands were read.",
                   why="An invalid profile runs no check.", evidence=(_reason(error),),
                   next_step="Run tug checks show and correct the profile.")
        return TestRun(False, None)
    if found.mode == "layered" and found.definitions is None:
        report.unread.add("verification")
        return TestRun(False, None)
    unavailable = found.mode == "team" and checked is None
    if "test" not in commands:
        report.add("recommendation", "verification", "command:test", "no-command",
                   checked="The declared check commands were read.",
                   why="Without a test command no agent can verify a change the same way twice.",
                   missing="No test command is declared.", control="guidance",
                   next_step=f"Declare a test command in {apprepo.CONFIG} or a shared layer." if found.mode == "layered"
                   else f"Run tug checks new, or add a test command to {checksprofile.FILE}.")
    kept = _app_records(checked, found.app) if checked else []
    tested = None
    for name, (role, declared_in) in sorted(commands.items()):
        subject = f"command:{name}"
        report.seen("verification", subject, role)
        common = dict(layer=role, control="check")
        if checked is None:
            report.add("unassessed", "verification", subject, "no-records", **common,
                       checked="Recorded check runs were looked for.",
                       why="A declared command is not a verified one.", evidence=(declared_in,),
                       missing="The record store cannot be read." if unavailable
                       else "This installation keeps no record of check runs.",
                       next_step=f"Run {_run_checks(repo)} and read the result.")
            continue
        runs = _runs(kept, name)
        if not runs:
            report.add("gap", "verification", subject, "unverified", **common,
                       checked="Recorded check runs on this machine were looked for.",
                       why="The command is declared and no run shows that it works.", evidence=(declared_in,),
                       missing="No recorded run on this machine.",
                       next_step=f"In a started task, run {_run_checks(repo)}.")
            continue
        _, record, check = runs[-1]
        evidence = (declared_in, f"record {record['id']} at {record['commit'][:12]}: {check['status']}")
        if check["status"] != records.PASSED:
            report.add("gap", "verification", subject, "not-passing", **common, evidence=evidence,
                       checked="The latest recorded run was read.", why="The latest run did not pass.",
                       next_step="Fix the failure, then run tug checks run.")
            continue
        at_run = _blobs_at(repo, record["commit"])
        if at_run is None or not tree:
            report.add("unassessed", "verification", subject, "unknown-commit", **common, evidence=evidence,
                       checked="The commit of the latest passing run was looked for.",
                       why="This clone cannot compare that commit with the current files.", next_step="Run tug checks run.")
            continue
        if declared_in in at_run and declared_in in tree.blobs and at_run[declared_in] != tree.blobs[declared_in]:
            report.add("gap", "verification", subject, "changed-since-run", **common, evidence=evidence,
                       checked="The check profile was compared with the one at the last passing run.",
                       why="The profile changed after the last passing run.", next_step="Run tug checks run.")
            continue
        if name == "test":
            tested = record["commit"]
        changed = sorted(path for path in {*tree.sources, *at_run}
                         if path.rsplit(".", 1)[-1].lower() in source.SUFFIXES and at_run.get(path) != tree.blobs.get(path))
        if changed:
            report.add("recommendation", "verification", subject, "older-commit", **common,
                       evidence=(*evidence, *changed[:MAX_NAMED]),
                       checked="Source files were compared with the last passing run.",
                       why="Source files changed after the last passing run.", next_step="Run tug checks run.")
    return TestRun(not unavailable, tested)


def _hosts(repo: Path, found: Effective, report: Assessment) -> tuple[str, ...] | None:
    """Coding hosts that the policies allow. None when that cannot be known."""
    try:
        if found.mode == "layered":
            if not found.lock:
                return None
            hosts, _, gaps = layersync._controls(found.lock)
            for gap in gaps:
                if "no native control" in gap:
                    name = gap.split(":")[0]
                    report.add("gap", "controls", name, "unsupported", layer=name.split("/")[0], control="guidance",
                               checked="The shared policy files were matched with what Tugboat enforces.",
                               why="This policy is not enforced for a layered installation.", evidence=(name,),
                               next_step="Check this policy separately or in CI.")
                elif "model and MCP approvals" in gap:
                    role = gap.split(":")[0]
                    report.add("recommendation", "controls", f"{role} models and MCP", "manual", layer=role,
                               checked="The AI tool register was read.", why="Model and MCP approvals are not enforced.",
                               evidence=(f"{role}/{aitools.FILE}",), control="guidance",
                               next_step="Check the model and MCP servers before a task.")
            return hosts
        if found.mode != "team":
            return observed.SURFACES
        register = aitools.load(repo)
        hosts = tuple(host for host in observed.SURFACES if aitools.eligibility({aitools.FILE: register}, host).allowed)
        approved = profile.approved(source.context(repo)["clone"])
        return tuple(host for host in hosts if host in approved["surfaces"]) if approved else hosts
    except (TugError, OSError, UnicodeError) as error:
        report.unread.add("controls")
        report.add("unassessed", "reviewers", "hosts", "unknown", checked="The host policy was read.",
                   why="Reviewer availability depends on an approved host.", missing=_reason(error),
                   next_step="Run tug sync, then tug doctor.")
        return None


def _check_requirements(found: Effective, hosts: tuple[str, ...] | None, repo: Path, report: Assessment) -> None:
    definitions = found.definitions or ()
    consumers = {name for definition in definitions for name, _ in definition.item.requirements}
    commands = {d.item.id for d in definitions if d.item.kind == "command"}
    demanded: dict[str, list[str]] = defaultdict(list)
    for definition in definitions:
        item, role = definition.item, str(definition.role)
        if role == routes.CORE:
            continue
        if item.kind == "agent" and item.id in formats.REVIEW_ROLES:
            demanded[item.id].append(definition.path)
        if item.kind != "requirement":
            continue
        subject = f"requirement:{item.id}"
        if not item.enabled:
            report.add("unused", "requirements", subject, "disabled", layer=role, checked="The requirement was read.",
                       why="It is switched off on purpose.", evidence=(definition.path,), next_step="Nothing to do.")
            continue
        report.seen("requirements", subject, role)
        if item.id == "security-review":
            demanded["security-reviewer"].append(definition.path)
        elif item.id not in consumers | commands:
            report.add("recommendation", "requirements", subject, "no-procedure", layer=role,
                       checked="Skills and commands were searched for this requirement.",
                       why="Nothing carries it out or checks it. An agent only reads it.", evidence=(definition.path,),
                       missing="No skill or command uses it.", control="guidance",
                       next_step=f"Run tug author plan --goal {AUTHOR_GOALS[role]} to add a procedure or a check.")
    for role, files in found.policies.items():
        try:
            if reviewplan.FILE in files:
                policy = reviewplan.validate(parse_json(files[reviewplan.FILE].decode()))
                if policy["always"] or policy["paths"]:
                    demanded["security-reviewer"].append(f"{role}/{reviewplan.FILE}")
        except (TugError, UnicodeError):
            pass  # The sensitive module check reports an invalid policy.

    for name, evidence in sorted(demanded.items()):
        subject = f"agent:{name}"
        report.seen("reviewers", subject)
        defined = any(d.item.kind == "agent" and d.item.id == name for d in definitions)
        if found.mode == "layered":
            report.add("gap", "controls", subject, "unsigned-review", priority=1, control="guidance",
                       checked="The configured review was matched with what this installation supports.",
                       why=f"The review is guidance here, not a check. {layersync.REVIEW_LIMIT}", evidence=evidence,
                       next_step="Require the review in CI or in branch protection.")
        if not defined or hosts == ():
            report.add("gap", "reviewers", subject, "unavailable", priority=1, evidence=evidence,
                       checked="The configured reviewer was matched with its definition and the approved hosts.",
                       why="A review is configured and nobody can run it.",
                       missing="No reviewer definition." if not defined else "No approved coding host.",
                       next_step="Restore the definition or approve a host through team review.")
            continue
        if hosts is None:
            report.add("unassessed", "reviewers", subject, "hosts-unknown", evidence=evidence,
                       checked="The configured reviewer was matched with the approved hosts.",
                       why="The review is configured. Its hosts are unknown.", next_step="Run tug sync.")
            continue
        if not any(observed.last_check(repo, host) for host in hosts):
            report.add("unassessed", "reviewers", subject, "not-verified", evidence=(*evidence, f"approved hosts {_named(hosts)}"),
                       checked="Setup checks on this machine were read.",
                       why="The review is configured. No host was shown to work on this machine.",
                       missing="No setup check on an approved host.",
                       next_step="In a session on an approved host, ask for the Tugboat setup check.")


def _check_rules(found: Effective, repo: Path, report: Assessment) -> None:
    features: list = []
    if found.mode == "team":
        try:
            approved = profile.approved(source.context(repo)["clone"])
            features = approved["ci_features"] if approved else []
        except (TugError, OSError, UnicodeError):
            pass  # The layer check reports an unreadable team copy.
    for definition in found.definitions or ():
        item, role = definition.item, str(definition.role)
        if role == routes.CORE or item.kind != "rule" or item.status != "adopted" or item.mode != "required":
            continue
        subject = f"rule:{item.id}"
        report.seen("controls", subject, role)
        fields, body = _fields(item)
        try:
            rule = formats.validate_rule({**fields, "mode": item.mode}, body)
        except TugError:
            continue
        measured = rule["change_size_limit"] or rule["forbidden_added_paths"] or rule["feature_flag_paths"]
        if measured and "guardrail-pack" in features:
            continue
        report.add("recommendation", "controls", subject, "guidance-only", layer=role, control="guidance",
                   checked="The required rule was matched with automated checks.",
                   why="It is marked required and no automated check enforces it.", evidence=(definition.path,),
                   missing="No machine-checked section with the guardrail pack enabled.",
                   next_step="Check it in review, or add a machine-checked section and the guardrail pack.")


def _changed_after(repo: Path, head: str, day: str) -> list[str]:
    """Files that a commit after that day touched."""
    raw = source.read(repo, "log", f"--since={day}T23:59:59", "--no-renames", "--name-only", "--format=", "-z", head)
    return sorted({name.strip("\n") for name in raw.decode("utf-8", "replace").split("\0")} - {""})


def _check_guidance(found: Effective, repo: Path, tree: Tree | None, report: Assessment) -> None:
    """Stale claims and unfinished decisions."""
    notes = []
    for definition in found.definitions or ():
        item, role = definition.item, str(definition.role)
        if role == routes.CORE or item.kind not in ("decision", "knowledge"):
            continue
        fields = _fields(item)[0]
        area, subject = ("decisions" if item.kind == "decision" else "knowledge"), f"{item.kind}:{item.id}"
        owner = fields.get("owner")
        if item.kind == "decision" and fields.get("status") == "superseded":
            continue
        report.seen(area, subject, role)
        if item.kind == "knowledge":
            notes.append(item.id)
        elif fields.get("status") == "proposed":
            report.add("recommendation", area, subject, "not-accepted", layer=role,
                       checked="The decision status was read.", why="A proposed decision settles nothing yet.",
                       evidence=(definition.path, f"dated {fields.get('date')}"),
                       next_step="Accept or supersede it through team review.")
        paths = fields.get("paths") or []

        def covered(name: str) -> bool:
            return any(globmatch.matches(pattern, name) for pattern in paths)

        if tree and paths and not any(map(covered, tree.blobs)):
            everywhere = item.scope == "all"  # It can describe another application.
            report.add("recommendation" if everywhere else "gap", area, subject, "paths-gone", layer=role, owner=owner,
                       checked="Its paths were matched against the committed tree.",
                       why="It describes files that this application does not have.",
                       evidence=(definition.path, f"paths {_named(paths)}"),
                       next_step="Update the paths, or retire it through review.")
        elif tree and paths and item.kind == "decision" and fields.get("status") == "accepted":
            try:
                changed = [name for name in _changed_after(repo, tree.head, fields["date"]) if covered(name)]
            except (TugError, OSError) as error:
                report.add("unassessed", area, subject, "history-unread", layer=role,
                           checked="The commits after its date were read.", why="Later changes are unknown.",
                           missing=_reason(error), next_step="Confirm that the decision still holds.")
                continue
            if changed:
                report.add("recommendation", area, subject, "code-changed", layer=role,
                           checked="Commits after its date were matched against its paths.",
                           why="Files it covers changed after its date. Nothing shows that it was checked since.",
                           evidence=(definition.path, f"dated {fields['date']}", *changed[:MAX_NAMED]),
                           next_step="Confirm that it still holds and update its date, or supersede it through review.")
    if found.definitions is None or not notes:
        return
    groups: list[tuple[str, list, dict]] = []
    unverified: list[str] = []
    try:
        if found.mode == "team":
            here = knowledge.notes_of(knowledge.load(repo).notes, found.app)
            entries, problem = knowledge.evidence_for(repo, found.app)
            if entries is None or problem:
                unverified = sorted(knowledge.name_of(note) for note in here)
            else:
                groups.append((routes.TEAM, here, entries))
        else:
            for definition in found.definitions:
                item = definition.item
                if definition.role == routes.CORE or item.kind != "knowledge":
                    continue
                if item.id in found.note_evidence:
                    note, entries = found.note_evidence[item.id]
                    groups.append((str(definition.role), [note], entries))
                else:
                    unverified.append(item.id)
        for role, here, entries in groups:
            for note, problem in sorted(knowledge.assess(repo, here, entries).items(), key=lambda row: row[0].file):
                if not problem:
                    continue
                subject = f"knowledge:{knowledge.name_of(note).removesuffix('.md')}"
                disputed = "conflict" in problem or "disputed" in problem
                report.add("gap", "conflicts" if disputed else "knowledge", subject,
                           "disputed" if disputed else "unverified", layer=role, owner=note.owner,
                           checked="The note was compared with its recorded evidence.",
                           why="Agents cannot rely on this note: " + problem + ".",
                           evidence=(f"{knowledge.name_of(note)} last verified {note.last_verified}",),
                           next_step="Run tug notes --inspect, then update the note through review." if found.mode == "team"
                           else "Update the note and its evidence through review in its layer repository.")
    except (TugError, OSError, UnicodeError) as error:
        report.add("unassessed", "knowledge", "verification", "unreadable", checked="Note evidence was read.",
                   why="Whether the notes are current is unknown.", missing=_reason(error), next_step="Run tug doctor.")
        report.unread.update(("knowledge", "conflicts"))
        return
    if unverified:
        report.add("unassessed", "knowledge", "verification", "no-evidence",
                   checked="Recorded evidence was looked for.",
                   why="Without evidence a change to the code cannot mark a note stale.",
                   evidence=tuple(f"knowledge:{name}" for name in unverified[:MAX_NAMED]),
                   missing=f"No verification record for {len(unverified)} notes.",
                   next_step="Run tug notes --snapshot NOTE PATH for each reviewed note." if found.mode == "team"
                   else "Record evidence for each reviewed note in its layer repository.")


def _check_duplicates(found: Effective, report: Assessment) -> None:
    bodies: dict[tuple[str, str], dict[str, str]] = defaultdict(dict)
    for definition in found.contributions:
        item = definition.item
        if definition.role == routes.CORE or item.kind not in ("knowledge", "decision", "rule", "skill", "agent"):
            continue
        report.seen("duplication", f"{item.kind}:{item.id}", str(definition.role))
        bodies[item.kind, routes.body_digest(_fields(item)[1])][definition.path] = str(definition.role)
    for (kind, digest), places in sorted(bodies.items()):
        if len(places) < 2:
            continue
        role = max(places.values(), key=lambda name: routes.RANK[name])
        report.add("recommendation", "duplication", f"{kind} {_named(sorted(places))}", "same-text", layer=role,
                   checked="The text of effective guidance was compared.",
                   why="One text is kept in two places and the copies can drift.", evidence=sorted(places),
                   next_step="Keep one copy and remove the other through review in its repository.")


def _passed_since(history: list[dict], record: dict, item: dict) -> bool:
    """A later report of the same kind no longer shows the failure."""
    kind = risks.source_kind(item["source"])
    later = sorted((r for r in history if _moment(r)[0] > _moment(record)[0]), key=_moment)
    if kind.startswith("check:"):
        runs = _runs(later, kind[6:])
        return bool(runs) and runs[-1][2]["status"] == records.PASSED
    reports = [r for r in later if r.get("report") == kind]
    if not reports:
        return False
    last = reports[-1]
    if kind == records.ANALYSIS:
        return last["status"] == records.PASSED
    return acceptance.overall(acceptance.Judged(last["criteria"], last["blocked_reason"], ())) == records.PASSED


def _check_approvals(repo: Path, found: Effective, state: dict | None, checked: recordverify.Checked | None,
                     tree: Tree | None, report: Assessment) -> None:
    """Risk exceptions and story decisions, replayed the way `tug question show` replays them."""
    if found.mode != "team" or not state:
        report.add("unused", "exceptions", "risk exceptions", "not-available", checked="The installation mode was read.",
                   why="This installation keeps no risk exception records. This is not a gap.",
                   evidence=(f"installation mode {found.mode}",), next_step="Nothing to do.")
        return
    if checked is None:
        report.add("unassessed", "exceptions", "risk exceptions", "no-records", layer=routes.TEAM,
                   checked="Recorded risk exceptions were looked for.", why="Accepted and expired exceptions are unknown.",
                   missing="The record store cannot be read.", next_step="Run tug sync, then tug records status.")
        return
    history = _app_records(checked, found.app)
    decided = sorted((r for r in history if r.get("report") == records.DECISION), key=_moment)
    if not decided:
        return
    address = parse_team_repo_address(state["team_repo"])
    kept, _ = taskstate.within_window(checked.listing.records)
    incomplete = questionstate.gaps(checked)

    def replay(task: dict, identifier: str, commit: str | None) -> questionstate.Question | None:
        questions = questionstate.compute(kept, found.app, task=task, partial=checked.listing.cut_short,
                                          incomplete=incomplete)
        selected = [q for q in questions if q.identifier == identifier]
        if not selected:
            return None
        return decisionstate.apply(address, selected, kept, checked, found.app, commit, repo)[0]

    withdrawn = {r["decision"]["response"] for r in decided if r["decision"]["action"] == "withdraw"}
    exceptions: dict[tuple, list[dict]] = defaultdict(list)
    for record in decided:
        decision = record["decision"]
        if ("exception" in decision["proposal"] and decision.get("choice") == "approve" and record["id"] not in withdrawn):
            item = decision["proposal"]["exception"]
            exceptions[record["task"]["key"], item["rule"], item["source"]].append(record)

    for (task, rule, name), approvals in sorted(exceptions.items()):
        record = approvals[-1]
        proposal = record["decision"]["proposal"]
        item = proposal["exception"]
        subject = f"{task} {rule} {name}"
        report.seen("exceptions", subject, routes.TEAM)
        if _passed_since([r for r in history if r["task"]["key"] == task], record, item):
            continue
        add = partial(report.add, area="exceptions", subject=subject, owner=item["owner"], layer=routes.TEAM,
                      checked="The decision was replayed as tug question show replays it.",
                      evidence=(f"record {record['id']} by {record['author']}", f"expires {item['expires']}",
                                f"review {item['review_on']}", f"covers commit {item['commit'][:12]}"))
        show = f"Run tug question show {task} {proposal['question_id']}."
        if item["expires"] <= risks.today():
            if record_path(record) in checked.published:
                add("gap", problem="expired", priority=1, next_step=f"Fix the failure, or get a new decision for {task}.",
                    why="The accepted risk has expired and no later passing result is recorded.")
            else:
                add("unassessed", problem="expired-unshared", next_step=show,
                    why="It has expired, and it cannot be confirmed that the approval was ever shared.")
            continue
        question = replay(record["task"], proposal["question_id"], item["commit"])
        if question is None:
            add("unassessed", problem="no-history", why="The question is outside the records that are read.", next_step=show)
        elif question.status == "unverified":
            add("unassessed", problem="cannot-verify", next_step=show,
                why="Tugboat cannot confirm this exception. " + _reason(" ".join(question.decision_lines[:1])))
        elif question.status == "risk-accepted":
            if question.decided_proposal != digest(proposal):
                continue  # A later proposal replaced it.
            other = " The current commit is a different one." if tree and tree.head != item["commit"] else ""
            due = " Its review is due." if item["review_on"] <= risks.today() else ""
            add("exception", problem="active", next_step=f"Do the corrective action: {item['corrective_action']}",
                why=f"Accepted risk until {item['expires']}, for commit {item['commit'][:12]} only.{other}{due} "
                    f"Mitigation: {item['mitigation']}")
        elif question.status != "rejected":
            add("gap", problem="not-in-effect", next_step=show,
                why="The failure has no exception in effect. " + _reason(" ".join(question.decision_lines[:1])))

    asked = {(r["task"]["key"], r["decision"]["proposal"]["question_id"]): r["task"]
             for r in decided if "exception" not in r["decision"]["proposal"]}
    for (task, identifier), wanted in sorted(asked.items()):
        question = replay(wanted, identifier, tree.head if tree else None)
        if question is None:
            continue
        subject = f"{task} {identifier}"
        report.seen("approvals", subject, routes.TEAM)
        message = _reason(" ".join(question.decision_lines[:1]))
        add = partial(report.add, area="approvals", subject=subject, layer=routes.TEAM,
                      owner=question.details["owner"] if question.details else None,
                      checked="The decision was replayed as tug question show replays it.",
                      evidence=(f"question {identifier} for {task}",),
                      next_step=f"Run tug question show {task} {identifier}.")
        if question.status == "unverified":
            add("unassessed", problem="cannot-verify", why="Tugboat cannot confirm this decision. " + message)
        elif question.status == "conflict":
            add("gap", problem="conflict", priority=1, why="The recorded decisions disagree. " + message)
        elif question.needs_reassessment:
            add("gap", problem="needs-reassessment", why="The decision no longer stands as recorded. " + message)
        elif question.deferred and question.review_on and question.review_on.isoformat() <= risks.today():
            add("recommendation", problem="review-due", why="Its deferred review is due. " + message)


def _check_inputs(repo: Path, args: argparse.Namespace, report: Assessment) -> None:
    """Declared dependency records, as `tug bootstrap refresh --inputs` reads them."""
    if not args.inputs:
        report.unread.add("inputs")
        return
    try:
        declared = refresh.tracked_dependencies(repo, source.revision(repo, "HEAD"), args.inputs)
    except (TugError, OSError):
        declared = None
    if declared is None:
        raise DataError("Cannot read the dependency records. Check the --inputs file.")
    due = refresh.unverified(declared, risks.today())
    for key, item in sorted(declared["inputs"].items()):
        report.seen("inputs", key)
        if key not in due:
            continue
        state = item["state"] if item["state"] != "current" else "review date passed"
        users = [name for name, finding in declared["findings"].items() if key in finding["inputs"]]
        report.add("gap", "inputs", key, "stale", owner=item.get("owner"),
                   checked="The declared dependency records were read.",
                   why=f"This input is not current: {state}." + (f" It supports {_named(users)}." if users else ""),
                   evidence=(f"{item['kind']} {item.get('location') or item.get('revision') or key}",
                             *([f"review by {item['review_by']}"] if "review_by" in item else [])),
                   next_step="Verify the input, then run tug bootstrap refresh.")


def _check_findings(repo: Path, found: Effective, args: argparse.Namespace, report: Assessment) -> None:
    """Compare a scan or a findings file with the guidance, as `tug bootstrap classify` does."""
    command = " ".join(filter(None, ("tug bootstrap report", args.id, "--findings FILE" if args.findings else "")))
    if not args.id and not args.findings:
        report.unread.add("findings")
        report.add("unassessed", "findings", "code", "not-compared", checked="No run or findings file was named.",
                   why="Practices in the code that no guidance covers are unknown.",
                   missing="A completed scan or a findings file.",
                   next_step="Run tug bootstrap " + ("refresh" if found.mode == "layered" else "plan")
                   + ", or name a completed run here.")
        return
    try:
        gathered = classify.gather(repo, args)
    except DataError as error:
        broken = any(item["area"] in ("layers", "conflicts") and item["category"] in ("gap", "unassessed")
                     for item in report.items.values())
        if not broken:
            raise
        report.unread.add("findings")
        report.add("unassessed", "findings", "code", "guidance-broken", checked="The findings were to be compared.",
                   why="They cannot be compared until the guidance is readable.", missing=_reason(error),
                   next_step="Fix the layer findings first.")
        return
    saved = classify._saved(classify.choices_folder(repo, create=False))
    results, states = classify.judge(gathered.findings, gathered.context, saved, gathered.proposals)
    report.notes.extend(gathered.problems)
    for result in results:
        finding, choice = result.finding, states[result.finding.key]
        subject = f"finding:{finding.key}"
        layer = result.layer if result.layer in routes.LAYERS else routes.PROJECT
        report.seen("findings", subject, layer)
        if result.action == routes.REUSE or choice == "decline":
            continue
        add = partial(report.add, layer=layer, owner=result.owner, evidence=[e.label() for e in finding.evidence],
                      checked="The finding was compared with approved, pending and declined guidance.",
                      next_step=f"Run {command} and decide on it.")
        if result.status == routes.BLOCKED:
            sides = [f"{c.first} and {c.second}: {c.reason}" for c in result.conflicts]
            why = "; ".join(sides) or f"It waits for {_named(result.blocked_by)}"
            add("gap", "findings", subject, "conflict", why=f"{finding.title}. Conflict: {why}.", priority=1)
        elif result.status == routes.DUPLICATE:
            add("recommendation", "findings", subject, "duplicate", why=f"{finding.title}. Another finding proposes the same.")
        else:
            add("recommendation", "findings", subject, "uncovered", why=f"{finding.title}. Guidance does not cover it.")
    rows = [dict(evidence=[dict(verified=e.verified) for e in f.evidence]) for f in gathered.findings]
    coverage = assessment._coverage(gathered.scan, rows, bool(args.findings))
    report.notes.extend(coverage["notes"])
    if coverage["state"] == "partial":
        report.add("unassessed", "findings", "scope", "partial", checked="The scope of the findings was read.",
                   why="Areas outside this scope were not compared.", evidence=coverage["notes"],
                   next_step="Run tug bootstrap refresh for the rest.")


# ------------------------------------------------------------ the result


def _summary(report: Assessment, items: list[dict]) -> dict[str, dict[str, int]]:
    """Subjects per area. `checked` is the denominator. A subject can be in two columns."""
    areas = {}
    for area in sorted(report.subjects):
        rows = [item for item in items if item["area"] == area and item["category"] != "unused"]
        affected = {item["subject"] for item in rows}
        counts = dict(checked=len(report.subjects[area]), met=len(report.subjects[area].keys() - affected))
        for category in CATEGORIES:
            if category != "unused":
                counts[category] = len({item["subject"] for item in rows if item["category"] == category})
        areas[area] = counts
    return areas


def _layer_totals(report: Assessment, items: list[dict]) -> dict[str, dict[str, int]]:
    """The same subjects as the areas, grouped by the layer that owns them."""
    affected: dict[str, set[tuple[str, str]]] = defaultdict(set)
    for item in items:
        if item["category"] != "unused":
            affected[item["category"]].add((item["area"], item["subject"]))
    totals = {}
    for layer in (routes.CORE, *routes.LAYERS):
        subjects = {(area, subject) for area, names in report.subjects.items()
                    for subject, owner in names.items() if owner == layer}
        if not subjects:
            continue
        counts = dict(checked=len(subjects), met=len(subjects - set().union(*affected.values())))
        counts.update((category, len(subjects & affected[category])) for category in CATEGORIES if category != "unused")
        totals[layer] = counts
    return totals


def build(repo: Path, args: argparse.Namespace) -> dict:
    """The `tug.gaps/1` data. The same inputs on the same day give the same ID."""
    report = Assessment()
    found = effective(repo, report)
    state = teamcopy.read_state(repo) if found.mode == "team" else None
    tree = _tree(repo, report)
    checked = _records(found, state, report)
    tests = _check_commands(repo, found, tree, checked, report)
    if found.definitions is not None:
        hosts = _hosts(repo, found, report)
        _check_requirements(found, hosts, repo, report)
        _check_rules(found, repo, report)
        _check_guidance(found, repo, tree, report)
        _check_duplicates(found, report)
    if tree:
        _check_modules(repo, found, tree, report, tests)
    _check_approvals(repo, found, state, checked, tree, report)
    _check_inputs(repo, args, report)
    _check_findings(repo, found, args, report)

    order = list(CATEGORIES)
    items = sorted(report.items.values(),
                   key=lambda i: (order.index(i["category"]), i["priority"], i["area"], i["subject"], i["id"]))
    counts: dict = {name: [i["id"] for i in items if i["category"] == name] for name in CATEGORIES}
    owners: dict[str, list[str]] = defaultdict(list)
    for item in items:
        item["repository"] = found.app
        if item["category"] != "unused":
            owners[item["owner"]].append(item["id"])
    data = dict(
        schema=SCHEMA, app=found.app, platform=found.platform, mode=found.mode, as_of=risks.today(),
        revision=tree.head if tree else None,
        layers=dict(declared=list(found.declared), locked=found.revisions if found.mode != "core" else {},
                    effective=sorted({str(d.role) for d in found.definitions or ()}, key=routes.RANK.get)),
        coverage=dict(state="unknown" if found.definitions is None else "partial" if counts["unassessed"] else "complete",
                      notes=list(dict.fromkeys(report.notes))),
        areas=_summary(report, items), layer_totals=_layer_totals(report, items), unread=sorted(report.unread), counts=counts, owners=dict(sorted(owners.items())),
        subjects={area: sorted(names) for area, names in sorted(report.subjects.items())}, items=items)
    data = assessment._scrub(data, assessment.machine_places(repo))
    return dict(data, id=routes.digest(data))


def compare(before: object, after: dict) -> dict[str, list[str]]:
    """What changed since a saved assessment. An area that was not read resolves nothing."""
    if not isinstance(before, dict) or before.get("schema") != SCHEMA or not isinstance(before.get("items"), list):
        raise DataError(f"Compare with a file that tug bootstrap gaps --json wrote ({SCHEMA}).")
    if before.get("app") != after["app"]:
        raise DataError("The saved assessment is about another application.")
    try:
        old = {item["id"]: item for item in before["items"]}
        new = {item["id"]: item for item in after["items"]}
        gone = old.keys() - new.keys()
        unchecked = {key for key in gone if old[key]["area"] in after["unread"]
                     and old[key]["subject"] not in after["subjects"].get(old[key]["area"], ())}
        changed = {key for key in old.keys() & new.keys()
                   if any(old[key].get(field) != new[key][field] for field in ("category", "priority", "why", "owner", "evidence"))}
    except (KeyError, TypeError) as error:
        raise DataError("The saved assessment is damaged.") from error
    return dict(new=sorted(new.keys() - old.keys()), resolved=sorted(gone - unchecked), not_rechecked=sorted(unchecked),
                changed=sorted(changed), unchanged=sorted((old.keys() & new.keys()) - changed))


# ------------------------------------------------------------ output


def _blocks(data: dict) -> list[page.Block]:
    """The text and the page are made from the same blocks."""
    counts = data["counts"]
    blocks: list[page.Block] = [
        page.Heading(1, f"Guidance gaps · {data['app']}"),
        page.Facts((
            ("Platform", data["platform"]), ("Commit", (data["revision"] or "unknown")[:12]), ("Date", data["as_of"]),
            ("Declared layers", ", ".join(data["layers"]["declared"]) or "Core only"),
            ("Locked", ", ".join(f"{role} {commit[:12]}" for role, commit in data["layers"]["locked"].items()) or "none"),
            ("In effect", ", ".join(data["layers"]["effective"]) or "unknown"),
            ("Coverage", data["coverage"]["state"]))),
        page.Text(" · ".join(f"{title} {len(counts[name])}" for name, title in CATEGORIES.items())),
    ]
    if data["coverage"]["notes"]:
        blocks.append(page.Bullets(tuple(data["coverage"]["notes"])))
    columns = [name for name in CATEGORIES if name != "unused"]
    blocks += [page.Heading(2, "Checked subjects by area"), page.Table(
        ("Area", "Checked", "Met", *(CATEGORIES[name] for name in columns)),
        tuple((area, str(row["checked"]), str(row["met"]), *(str(row[name]) for name in columns))
              for area, row in data["areas"].items()))]
    blocks += [page.Heading(2, "Checked subjects by layer"), page.Table(
        ("Layer", "Checked", "Met", *(CATEGORIES[name] for name in columns)),
        tuple((layer.capitalize(), str(row["checked"]), str(row["met"]), *(str(row[name]) for name in columns))
              for layer, row in data["layer_totals"].items()))]
    if data["owners"]:
        blocks += [page.Heading(2, "By owner"), page.Table(
            ("Owner", "Findings"), tuple((owner, str(len(ids))) for owner, ids in data["owners"].items()))]
    if comparison := data.get("comparison"):
        blocks += [page.Heading(2, "Since the saved assessment"), page.Facts(tuple(
            (name.replace("_", " "), f"{len(ids)}" + (f" · {_named(ids)}" if ids and name != "unchanged" else ""))
            for name, ids in comparison.items()))]
    for name, title in CATEGORIES.items():
        rows = [item for item in data["items"] if item["category"] == name]
        if not rows:
            continue
        blocks.append(page.Heading(2, title))
        for item in rows:
            if name == "unused":
                blocks.append(page.Text(f"{item['subject']} · {item['why']}"))
                continue
            facts = (
                ("Where", f"{item['layer'].capitalize()} · {item['repository']}"), ("Checked", item["checked"]),
                ("Why", item["why"]), ("Evidence", "; ".join(item["evidence"]) or "none"),
                ("Missing", item["missing"]), ("Who decides", item["owner"]),
                ("Kind", {"check": "enforceable check", "guidance": "guidance only", None: ""}[item["control"]]),
                ("Next step", item["next_step"]))
            blocks += [page.Heading(3, f"P{item['priority']} · {item['area']} · {item['subject']} · {item['id']}"),
                       page.Facts(tuple((label, value) for label, value in facts if value))]
    blocks.append(page.Text("This is not a compliance certificate. It reports only what was checked on this machine. "
                            "Nothing was published, adopted or changed."))
    return blocks


def _terminal(data: dict) -> str:
    lines = []
    for block in _blocks(data):
        if isinstance(block, page.Heading):
            lines += ["", block.text]
        elif isinstance(block, page.Text):
            lines.append(block.text)
        elif isinstance(block, page.Facts):
            lines += [f"  {label} · {value}" for label, value in block.rows]
        elif isinstance(block, page.Bullets):
            lines += [f"  {value}" for value in block.items]
        else:
            lines += ["  " + " · ".join(block.header), *("  " + " · ".join(row) for row in block.rows)]
    return "\n".join("".join(c for c in line if c.isprintable()) for line in lines).strip()


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("id", metavar="RUN", nargs="?", help="a completed run whose findings to compare")
    parser.add_argument("--findings", type=Path, metavar="FILE", help="findings as tug.findings/1 JSON")
    parser.add_argument("--store", type=Path, help="private proposal record file, if not the default")
    parser.add_argument("--inputs", type=Path, help="local JSON with versioned evidence dependencies")
    parser.add_argument("--compare", type=Path, metavar="FILE", help="an earlier --json result to compare with")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--output", type=Path, metavar="FILE", help="write an offline HTML page outside the checkout")
    output.add_argument("--json", action="store_true", help="print the assessment as JSON")


def run(repo: Path, args: argparse.Namespace) -> int:
    data = build(repo, args)
    if args.compare:
        data["comparison"] = compare(read_json_file(args.compare, max_bytes=MAX_PRIOR), data)
    if args.json:
        print(pretty_json(data))
        return EXIT_OK
    print(_terminal(data))
    if args.output:
        html = page.to_html(_blocks(data), f"Guidance gaps · {data['app']}")
        target = assessment.write(repo, args.output, MARKER + html.removeprefix("<!doctype html>\n"), marker=MARKER)
        print(f"\nOpen this file in a browser: {target}")
    return EXIT_OK
