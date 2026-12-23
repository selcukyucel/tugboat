"""Local snapshot and team inputs for bootstrap. Never run a checkout's code or filters."""

from __future__ import annotations

import hashlib
import os
import re
import selectors
import subprocess
import time
from collections import Counter
from dataclasses import asdict
from pathlib import Path

from tugboat import (
    detect,
    formats,
    frontmatter,
    gitrun,
    paths,
    profile,
    secretscan,
    teamcopy,
)
from tugboat.address import parse_team_repo_address
from tugboat.errors import DataError, TugError
from tugboat.strict_json import canonical_json, parse_json
from tugboat.validate import validate_relative_path

MAX_FILE = 192 * 1024
MAX_TREE = 16 * 1024 * 1024
MAX_FILES = 50000
SUFFIXES = set("swift m mm h kt kts java py pyw js jsx ts tsx vue dart cs go rs rb php scala c cpp cc hpp sh sql".split())
SKIP = set("vendor vendors external thirdparty third-party pods carthage build generated deriveddata node_modules dist "
           "target coverage fixtures snapshots secrets private credentials signing keys config configuration".split())
SENSITIVE = re.compile(r"(?i)(secret|password|credential|api[-_]?key|private[-_]?key|access[-_]?token|"
                       r"google[-_]?service|\.env\b|\.min\.|\.g\.dart$|\.generated\.|(?:^|/)local\.)")
CHAT = re.compile(r"(?im)^[ \t>*#/_-]*(?:user|human|assistant|system|claude|copilot|chatgpt|ai|tool)\**\s*:|"
                  r"""["']role["']\s*:\s*["'](?:assistant|user|system|tool)["']""")
PERSONAL = re.compile(r"(?i)\b[\w.+-]{1,100}@[\w.-]{1,253}\.[a-z]{2,}\b|(?:\+?\d[ ()\-]*){10,15}\b|"
                      r"""-----BEGIN .*PRIVATE KEY|://[^/\s]+:[^/\s]+@|(?:token|password|api_key)\s*[:=]\s*['"]""")
MANIFESTS = {"Package.swift", "build.gradle", "build.gradle.kts", "package.json", "pyproject.toml",
             "Cargo.toml", "go.mod", "pubspec.yaml", "pom.xml"}


def digest(value: object) -> str:
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


def sensitive(text: str) -> bool:
    return bool(CHAT.search(text) or PERSONAL.search(text) or secretscan.find(text))


def read(repo: Path, *args: str, limit: int = MAX_TREE) -> bytes:
    """Bound stdout while reading it. Never let a partial clone fetch missing objects."""
    env = dict(gitrun.git_environment(), GIT_NO_REPLACE_OBJECTS="1", GIT_NO_LAZY_FETCH="1",
               GIT_ALLOW_PROTOCOL="", GIT_LITERAL_PATHSPECS="1")
    cmd = ["git", "-c", "core.fsmonitor=false", *args]
    end = time.monotonic() + 30
    with subprocess.Popen(cmd, cwd=repo, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as child, selectors.DefaultSelector() as selector:
        try:
            selector.register(child.stdout, selectors.EVENT_READ)
            result = bytearray()
            while True:
                left = end - time.monotonic()
                if left <= 0 or not selector.select(left):
                    raise DataError("Local Git read timed out.")
                data = os.read(child.stdout.fileno(), 65536)
                if not data:
                    break
                result.extend(data)
                if len(result) > limit:
                    raise DataError("Snapshot exceeds the local read limit. Select a narrower path.")
            if child.wait(timeout=max(0.01, end - time.monotonic())):
                raise DataError("Cannot read the selected local Git objects. Check the commit and local history.")
            return bytes(result)
        except subprocess.TimeoutExpired as error:
            raise DataError("Local Git read timed out.") from error
        finally:
            if child.poll() is None:
                child.kill()


def revision(repo: Path, value: str) -> str:
    if value != "HEAD" and not re.fullmatch("[a-fA-F0-9]{7,64}", value):
        raise DataError("Select HEAD or a commit hash of at least seven characters.")
    try:
        return read(repo, "rev-parse", "--verify", value + "^{commit}", limit=128).decode("ascii").strip()
    except DataError as error:
        raise DataError("No readable commit was selected. Commit eligible source files, then run tug bootstrap plan.") from error


def clean_path(path: str) -> bool:
    return (len(path) <= 512 and path.isprintable() and not any(x in path for x in "\\*?<>|")
            and not sensitive(path) and not SENSITIVE.search(path) and
            all(not p.startswith(".") and p.lower() not in SKIP for p in path.split("/")))


def scope_path(path: str) -> str:
    if not path:
        return ""
    if not clean_path(path):
        raise DataError("Choose a non-sensitive tracked file or directory.")
    return validate_relative_path(path, "scope")


def tree(repo: Path, commit: str, scope: str = ""):
    raw = read(repo, "ls-tree", "-rlz", commit, "--", *([scope] if scope else []))
    if raw.count(b"\0") > MAX_FILES:
        raise DataError("Too many paths. Select a narrower scope with --path.")
    for entry in raw.rstrip(b"\0").split(b"\0") if raw else ():
        info, name = entry.split(b"\t", 1)
        mode, _, blob, size = info.split()
        yield (name.decode("utf-8", "replace"), mode.decode(), blob.decode(), int(size) if size.isdigit() else 0)


def module(path: str, roots: set[str]) -> str:
    parts = path.split("/")[:-1]
    for i in range(len(parts), 0, -1):
        candidate = "/".join(parts[:i])
        if candidate in roots:
            return candidate
    for i, item in enumerate(parts):
        if item.lower() in ("sources", "features", "modules", "tests", "packages") and i+1 < len(parts):
            return "/".join(parts[:i+2])
    return parts[0] if parts else "(root)"


def ignored(repo: Path, names: list[str]) -> set[str]:
    """Apply current exclusions to snapshot paths, including paths absent from the index."""
    if not names:
        return set()
    raw = b"\0".join(name.encode() for name in names) + b"\0"
    if len(raw) > MAX_TREE:
        raise DataError("Too many paths for exclusion checks. Select a narrower --path.")
    try:
        result = subprocess.run(["git", "-c", "core.fsmonitor=false", "check-ignore", "--no-index", "--stdin", "-z"],
                                cwd=repo, env=dict(gitrun.git_environment(), GIT_ALLOW_PROTOCOL="", GIT_NO_LAZY_FETCH="1"),
                                input=raw, capture_output=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise DataError("Cannot check local exclusions. Repair Git exclusions before planning.") from error
    if result.returncode not in (0, 1) or len(result.stdout) > MAX_TREE:
        raise DataError("Cannot check local exclusions. Repair Git exclusions before planning.")
    return set(result.stdout.decode("utf-8", "replace").split("\0")) - {""}


def exclusions(repo: Path, commit: str, scope: str) -> str:
    return digest(sorted(ignored(repo, [name for name, *_ in tree(repo, commit, scope)])))


def inventory(repo: Path, commit: str, scope: str) -> tuple[list[dict], Counter]:
    files, roots, excluded = [], set(), Counter()
    entries = list(tree(repo, commit, scope))
    omitted = ignored(repo, [entry[0] for entry in entries])
    for name, mode, blob, size in entries:
        if name in omitted:
            excluded["ignored path"] += 1
        elif mode not in ("100644", "100755"):
            excluded["link or submodule"] += 1
        elif "\ufffd" in name or not clean_path(name):
            excluded["restricted, generated or unsupported path"] += 1
        else:
            if name.split("/")[-1] in MANIFESTS and "/" in name:
                roots.add(name.rsplit("/", 1)[0])
            if name.rsplit(".", 1)[-1].lower() not in SUFFIXES or "." not in name:
                excluded["other file type"] += 1
            elif size > MAX_FILE:
                excluded["oversize"] += 1
            else:
                files.append(dict(path=name, blob=blob, size=size))
    if not files:
        raise DataError("No eligible source files in this snapshot and scope. Commit source files or select another --path.")
    for file in files:
        file["module"] = module(file["path"], roots)
    return sorted(files, key=lambda f: (f["module"], f["path"])), excluded


def source(repo: Path, blob: str) -> tuple[str, str]:
    raw = read(repo, "cat-file", "blob", blob, limit=MAX_FILE)
    try:
        text = raw.decode("utf-8")
    except UnicodeError:
        return "", "non-UTF-8"
    if not text.strip() or any(not c.isprintable() and c not in "\t\r\n" for c in text):
        return "", "empty or binary"
    if re.search(r"(?i)generated (?:by|file|code)|do not edit|auto-generated", text[:1024]):
        return "", "generated"
    if sensitive(text):
        return "", "restricted content"
    return text, ""


def local_context(repo: Path, *, allow_layered: bool = False) -> dict:
    """Validate installed inputs before deciding that no shared policy applies."""
    from tugboat import apprepo, layers, layersync, resolution, syncgate

    incomplete = syncgate.problem(repo)
    if incomplete:
        raise DataError(f"{incomplete['reason']} Run tug sync before Bootstrap.")
    layered = False
    if apprepo.has_layered_config(repo):
        result, _ = layersync.active(repo)
        layered = bool(result.document["sources"])
        if layered and not allow_layered:
            raise DataError("Shared layers apply. Use tug bootstrap refresh for local comparisons of locked inputs.")
        snapshot = result.snapshot
        configuration = result.document
    else:
        # A damaged or deleted legacy state must not become an ungoverned scan.
        markers = (repo / ".tugboat/state.json", teamcopy.copy_path(repo), repo / layersync.MANIFEST,
                   repo / apprepo.PROJECT)
        if any(os.path.lexists(path) for path in markers):
            raise DataError("Existing Tugboat inputs need repair. Run tug init --resume or restore the Team configuration.")
        snapshot = resolution.resolve((layers.core(),), platform="general", repo=None)
        configuration = [asdict(definition.item) for definition in snapshot.effective]
    guide = dict(notes=[], decisions=[], rules=[], policy=False, register={}, problems=0)
    for definition in snapshot.effective:
        item = definition.item
        if item.kind == "rule" and item.status == "adopted":
            fields, text = ({}, item.content) if definition.role == layers.Role.CORE else parse_json(item.content)
            rule = dict(id=item.id, text=text, mode=item.mode)
            if "paths" in fields:
                rule["paths"] = fields["paths"]
            guide["rules"].append(rule)
        elif item.kind in ("knowledge", "decision"):
            fields, body = parse_json(item.content)
            validate = formats.validate_note if item.kind == "knowledge" else formats.validate_decision
            value = validate(fields, body)
            if item.kind == "knowledge" or value["status"] == "accepted":
                guide["notes" if item.kind == "knowledge" else "decisions"].append(value)
    checkout = str(repo.resolve())
    ctx = dict(local=True, checkout=checkout, team="private", app=repo.name, actor=f"local-{os.getuid()}",
               account=None, revision=digest(configuration), current=True, guide=guide)
    if layered:
        from tugboat.bootstrap_refresh import layered_dependencies

        ctx.update(layered=True, native_dependencies=layered_dependencies(snapshot))
    return ctx


def context(repo: Path, *, allow_layered: bool = False) -> dict:
    from tugboat import apprepo
    if apprepo.has_layered_config(repo):
        return local_context(repo, allow_layered=allow_layered)
    state = teamcopy.read_state(repo)
    if not state:
        return local_context(repo)
    address = parse_team_repo_address(state["team_repo"])
    remote = detect.remote_address(repo)
    if not remote or remote.host != address.host:
        raise DataError("Check the app remote and team host.")
    clone = paths.team_repo_clone(address)
    team = teamcopy.approved_revision(clone)
    approved = profile.approved(clone)
    entry = profile.find_repo(approved, remote.slug) if approved else None
    if not entry or profile.below_minimum(approved):
        raise DataError("Bootstrap requires a registered app and a supported Tugboat version.")
    return dict(team=address.host + "/" + address.slug.lower(), app=remote.slug.lower(),
                platform=entry["platform"], revision=team, clone=clone, address=address,
                current=state["revision"] == team, contract=profile.contract(clone), checkout=str(repo.resolve()))


def guidance(ctx: dict, *, include_notes: bool = True) -> dict:
    """Use the fetched team commit, never uncommitted settings or app instructions."""
    if ctx.get("local"):
        return ctx["guide"]
    current = dict(notes=[], decisions=[], rules=[], policy=False, register={}, problems=0)
    for path, mode, blob, size in tree(ctx["clone"], ctx["revision"]):
        if path.rsplit("/", 1)[-1] == "README.md":
            continue
        if path == "policies/ai-use.md":
            kind = "policy"
        elif path == "permissions/ai-tools.json":
            kind = "register"
        elif path.startswith("knowledge/") and path.endswith(".md"):
            kind = "notes"
        elif path.startswith("decisions/") and path.endswith(".md"):
            kind = "decisions"
        elif path.startswith(("policies/company/", "policies/general/", "policies/"+ctx["platform"]+"/")) and path.endswith(".md"):
            kind = "rules"
        else:
            continue
        if not include_notes and kind not in {"rules", "decisions"}:
            continue
        try:
            if mode not in ("100644", "100755") or size > 512*1024:
                raise DataError("Invalid team file.")
            text = read(ctx["clone"], "cat-file", "blob", blob, limit=512*1024).decode()
            if kind == "register":
                current[kind] = formats.validate_ai_tools(parse_json(text))
                continue
            fields, body = frontmatter.parse(text)
            if kind == "policy":
                current[kind] = formats.validate_ai_use(fields, body)["status"] == "adopted"
                continue
            validate = {"notes": formats.validate_note, "decisions": formats.validate_decision, "rules": formats.validate_rule}[kind]
            item = validate(fields, body, contract=ctx["contract"]) if kind == "rules" else validate(fields, body)
            if item.get("repo") and item["repo"].lower() != ctx["app"]:
                continue
            if kind == "decisions" and item["status"] != "accepted":
                continue
            if kind == "rules" and item["status"] != "adopted":
                continue
            if kind == "rules" and item["scope"] != path.split("/")[1]:
                raise DataError("Invalid rule scope.")
            if kind != "notes" and not path.split("/")[-1].startswith(item["id"]):
                raise DataError("Invalid decision or rule name.")
            if kind == "notes" and mode == "100644" and path.startswith("knowledge/bootstrap/"):
                current.setdefault("bootstrap_notes", {})[path] = dict(item, blob=blob)
            current[kind].append(item)
        except (UnicodeError, TugError):
            current["problems"] += 1
    return current
