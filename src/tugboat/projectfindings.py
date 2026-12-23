"""Turn selected, cited findings into one offline Project installation."""

import fcntl
import os
import re
import shutil
from datetime import date
from pathlib import Path

from tugboat import apprepo, bootstrap_classify, bootstrap_source, configlock, finding_routes as routes
from tugboat import formats, frontmatter, layerauthor, layerinit, layers, layersync, syncgate
from tugboat import import_sources
from tugboat.errors import DataError
from tugboat.strict_json import pretty_json, read_json_file, read_text_file
from tugboat.validate import validate_relative_path, validate_slug


def _available(repo, program):
    """Check availability without starting the tool or a repository script."""
    if "/" not in program:
        return shutil.which(program) is not None
    name = validate_relative_path(program.removeprefix("./"), "command executable")
    path = repo / name
    if path.resolve() != path or not path.is_file() or not os.access(path, os.X_OK):
        return False
    # Only a clean executable from the reviewed snapshot can become a local command.
    for source, mode, blob, size in bootstrap_source.tree(repo, "HEAD", name):
        if source == name and mode == "100755" and size <= bootstrap_classify.MAX_INPUT:
            raw = bootstrap_source.read(repo, "cat-file", "blob", blob, limit=bootstrap_classify.MAX_INPUT)
            return path.stat().st_size == size and path.read_bytes() == raw
    return False


def _verify(repo, finding):
    if not finding.evidence:
        raise DataError(f"{finding.key}: cite committed evidence.")
    lines = set()
    for evidence in finding.evidence:
        path = repo / evidence.path
        source = evidence.path.removeprefix(".github/workflows/")
        eligible = bootstrap_source.clean_path(source) or (
            not finding.command and import_sources.eligible_evidence(repo, evidence.path))
        if (not eligible or path.resolve() != path or not path.is_file()
                or not bootstrap_classify._verified(repo, evidence)):
            raise DataError(f"{finding.key}: unavailable or stale evidence at {evidence.path}.")
        text = read_text_file(path, max_bytes=bootstrap_classify.MAX_INPUT)
        if layersync.digest(text.encode()) != evidence.digest:
            raise DataError(f"{evidence.path} changed. Review the finding again.")
        if finding.command and evidence.kind != "interview":
            lines.update(line.strip() for line in text.splitlines())
    if finding.command:
        words = finding.command
        if (finding.contrary or " ".join(words) not in lines
                or not all(re.fullmatch(r"[A-Za-z0-9_./:+,=@-]+", word) for word in words)
                or words[0].startswith(("-", "/")) or ".." in words[0].split("/")
                or not _available(repo, words[0])):
            raise DataError(f"{finding.key}: unresolved command. Check the executable and cite one unambiguous command line.")


def _resource(repo, finding, kind, name, app):
    today = date.today().isoformat()
    body = finding.content
    if not body:
        raise DataError(f"{finding.key}: provide reviewed content separately from the observation.")
    if kind == "knowledge":
        validate_slug(name, "note name")
        if not app or not finding.owner:
            raise DataError("Notes need an owner and a repository. Set --repo OWNER/NAME during layered setup.")
        fields = dict(title=finding.title, owner=finding.owner, repo=app,
                      paths=list(finding.paths), last_verified=today)
        relative = f"knowledge/{name}.md"
    elif kind == "decision":
        fields = dict(id=name, title=finding.title, date=today, status="proposed", paths=list(finding.paths))
        relative = f"decisions/{name}.md"
    elif kind == "rule":
        fields = dict(id=name, title=finding.title, scope=formats.rule_scope(name), mode="advisory", status="adopted")
        relative = f"rules/{name}.md"
    else:
        fields = dict(name=name, description=finding.title)
        relative = f"skills/{name}/SKILL.md"
        if kind == "skill":
            fields["project_paths"] = list(finding.paths) or sorted({e.path for e in finding.evidence})
        if kind == "agent":
            if not finding.tools or set(finding.tools) - routes.READ_ONLY_TOOLS:
                raise DataError("Select explicitly reviewed read-only agent tools. Review additional access separately.")
            fields.update(tools=list(finding.tools), rules=[])
            relative = f"agents/{name}.md"
    path = f"{apprepo.PROJECT}/{relative}"
    if not layersync.project_resource(repo, path):
        raise DataError(f"Invalid Project destination: {path}")
    old = layerinit._read(repo, path)
    if old is not None:
        # A repeat on a later day must not refresh verification or proposal dates.
        for key in ("last_verified", "date"):
            if key in fields:
                fields[key] = frontmatter.parse(old.decode())[0][key]
    raw = frontmatter.render(fields, body).encode()
    if old is not None and old != raw:
        raise DataError(f"Keep existing edits in {path}. Review the difference separately.")
    return path, raw


def _inputs(repo, current, rows, keys):
    data = layers._document(repo / apprepo.CONFIG, "tug.config/1", {"project"}, {"organisation", "team"})
    inputs = {apprepo.CONFIG: layerinit._read(repo, apprepo.CONFIG)}
    app = current.document["repo"]
    if len(set(keys)) != len(keys) or set(keys) - rows.keys():
        raise DataError("Select each existing finding key once.")
    # Count competing commands even when the maintainer declined one of them.
    candidates = [row["target"].strip() for row in rows.values() if isinstance(row.get("target"), str)]
    targets = set()
    for key in sorted(keys):
        f = routes.parse_finding(rows[key], app)
        for form in f.forms:
            if form in routes.ACCESS:
                raise DataError(f"Review {form} separately in {routes.ACCESS[form]}.")
        kind, _, name = (f.target or "").partition(":")
        if (not kind or kind == "requirement" or len(f.forms) != 1 or routes.FORMS[f.forms[0]] != kind
                or f.apps != (app,) or (f.authority and f.authority["scope"] != "project")
                or f.platform not in (None, current.document["platform"])):
            raise DataError(f"{f.key}: resolve the type and Project scope first. Review policy separately.")
        if f.target in targets or (kind == "command" and candidates.count(f.target) > 1):
            raise DataError(f"Ambiguous target {f.target}. Resolve competing findings first.")
        targets.add(f.target)
        _verify(repo, f)
        print(f"{f.key} -> {f.target} from " + ", ".join(e.label() for e in f.evidence))
        for exception in f.contrary:
            print(f"Exception: {exception}")
        if kind == "command":
            print("Detected only. No command was run.")
            commands = data["project"].setdefault("commands", {})
            if name in commands and commands[name] != list(f.command):
                raise DataError(f"Keep the existing {name} command. Review its replacement separately.")
            if name not in commands:
                commands[name] = list(f.command)
                inputs[apprepo.CONFIG] = pretty_json(data).encode()
            continue
        path, raw = _resource(repo, f, kind, name, app)
        inputs[path] = raw
    return inputs, targets


def _review(repo, args):
    if layerinit._pending(repo).exists() or syncgate.problem(repo):
        raise DataError("Finish the previous installation before importing findings.")
    if apprepo.trust_file(repo).is_symlink():
        raise DataError("Unsafe trust file.")
    layerauthor.refuse_lock_over_team(repo)
    current, _ = layersync.active(repo)
    if not layers.read_application(repo).project:
        raise DataError("Create and install the Project first. Run tug init --layered --project NAME --preview.")
    if args.findings.resolve().is_relative_to(repo):
        raise DataError("Keep the private findings file outside the application checkout.")
    document = read_json_file(args.findings, max_bytes=bootstrap_classify.MAX_INPUT)
    inputs, targets = _inputs(repo, current, routes.finding_rows(document), args.select)
    old = layerinit._read(repo, apprepo.LOCK)
    with layerinit._stage(repo, inputs, old) as stage:
        result = configlock.run(stage, "preview", say=lambda _: None)
        if result.document["sources"] != current.document["sources"]:
            raise DataError("Review shared source changes separately with tug lock preview.")
        effective = {f"{d.item.kind}:{d.item.id}" for d in result.snapshot.effective if d.role == layers.Role.PROJECT}
        if targets - effective:
            raise DataError(f"Project selection is not effective: {sorted(targets - effective)}")
        inputs[apprepo.LOCK] = pretty_json(result.document).encode()
        (stage / apprepo.LOCK).write_bytes(inputs[apprepo.LOCK])
        configlock.run(stage, "frozen", say=lambda _: None)
    wanted = layersync.plan(repo, result)
    journal = layersync._journal(repo)
    print(result.report)
    for gap in wanted.gaps:
        print(gap)
    before = {name: layerinit._read(repo, name) for name in inputs}
    if before == inputs:
        print("Nothing to change.")
        return 0
    for name, raw in inputs.items():
        print(layerauthor._diff(name, (before[name] or b"").decode(), raw.decode()), end="")

    def inspect(records, admin):
        if any(layerinit._read(repo, name) != prior for name, prior in before.items()):
            raise DataError("Project files changed. Preview again.")
        token = configlock._digest([layerinit._checkout(repo), document, sorted(targets), records])
        if args.confirm_lock is None:
            for name in sorted(records.keys() - inputs.keys()):
                print(f"Local installation: {name}")
            print(f"To approve these changes, repeat without --preview and add --confirm-lock {token}")
        elif args.confirm_lock != token:
            raise DataError("Preview changed or lock approval invalid. Preview again.")

    layersync._apply(repo, wanted, journal, inputs=inputs, preview=args.confirm_lock is None, inspect_changes=inspect)
    if args.confirm_lock is not None:
        print("Verified the frozen lock offline. Run tug explain and tug context PATH --manifest.")
    return 0


def run(repo: Path, args) -> int:
    with (apprepo.trust_file(repo).parent / "tugboat-install.lock").open("a") as mutex:
        fcntl.flock(mutex, fcntl.LOCK_EX)
        return _review(repo, args)
