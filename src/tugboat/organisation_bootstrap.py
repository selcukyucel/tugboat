"""Assess selected engineering sources for an Organisation layer. Offline and read-only.

A pattern that several teams share is evidence, not authority. A finding is a
confirmed standard only when a decision is quoted from a document that the
Organisation's own approved authority file names for that area. That file is
read from `main` of the Organisation repository, never from the private input.
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from tugboat import (
    aitools,
    apprepo,
    bootstrap,
    bootstrap_team,
    detect,
    formats,
    import_sources,
    interview,
    layerauthor,
    layers,
    layersync,
    observed,
    paths,
    permissions,
    reviewplan,
    syncgate,
    teamcopy,
)
from tugboat import bootstrap_source as source
from tugboat import finding_routes as routes
from tugboat import gitrun
from tugboat.errors import DataError, TugError
from tugboat.strict_json import canonical_json, parse_json, read_json_file
from tugboat.validate import (
    require_bool,
    require_choice,
    require_exact_fields,
    require_list,
    require_object,
    require_text,
    require_unique,
    validate_glob,
    validate_repo_ref,
    validate_slug,
)
from tugboat.version import installed_version

SCHEMA = "tug.organisation-bootstrap/1"
AUTHORITY_SCHEMA = "tug.organisation-authority/1"
AUTHORITY_FILE = "organisation-authority.json"
AREAS = ("architecture", "technology", "ai-use", "ai-tools", "security", "privacy", "obligation", "review", "ownership")
POLICIES = {
    "ai-use": "policies/ai-use.md",
    "ai-tools": aitools.FILE,
    "protected-paths": permissions.SOURCE,
    "security-review": reviewplan.FILE,
}
INHERITANCE = ("mandatory", "default", "additive")
# A restriction can only be decided by the area that owns it.
RESTRICTION_AREAS = {
    "policy:ai-use": ("ai-use",),
    "policy:ai-tools": ("ai-tools",),
    "policy:protected-paths": ("security", "privacy"),
    "policy:security-review": ("security",),
    "requirement:security-review": ("security",),
}
MIN_QUOTE_WORDS = 4
_MARKER = re.compile(r"^\s*(?:#{1,6}|[-*+>]|\d+[.)])\s+")
_SENTENCE = re.compile(r"(?<=[.!?])\s+")
# The only review requirement that Tugboat enforces itself.
ENFORCED_REQUIREMENTS = ("security-review",)
CONFIRMED, OBSERVED, CONFLICT, MISSING, EXTERNAL = "confirmed", "observed", "conflict", "missing", "external"
GROUPS = (
    (CONFIRMED, "Confirmed standards"),
    (OBSERVED, "Observed patterns"),
    (CONFLICT, "Conflicts"),
    (MISSING, "Missing decisions"),
    (EXTERNAL, "Outside Tugboat: external enforcement or an unsupported format"),
)
MAX_TARGET = 4 * 1024 * 1024


def plain(value: object, label: str, maximum: int = 150) -> str:
    return routes._plain(value, label, maximum)


def account(value: object, label: str) -> str:
    text = plain(value, label, 100)
    if not text.replace("-", "").isalnum():
        raise DataError(f"{label} must be a GitHub account name.")
    return text.lower()


def _fields(row: object, label: str, required: set[str], optional: set[str] | None = None) -> dict:
    data = require_object(row, label)
    require_exact_fields(data, label=label, required=frozenset(required), optional=frozenset(optional or ()))
    return data


def _checkout(value: object) -> str:
    path = Path(require_text(value, "checkout", 2000)).expanduser()
    if not path.is_absolute() or not str(path.resolve()).isprintable():
        raise DataError("Use absolute checkout paths.")
    return str(path.resolve())


# ---------------------------------------------------------------- the input


def _target(value: object) -> tuple[str, str]:
    kind, separator, name = require_text(value, "target", 200).partition(":")
    if not separator or not name:
        raise DataError("A target looks like rule:COM-001, policy:ai-use or external:branch-protection.")
    if kind == "rule":
        formats.validate_rule_id(name, "rule target")
    elif kind == "decision":
        if not formats._DECISION_ID.fullmatch(name):
            raise DataError("A decision target looks like decision:DEC-0001.")
    elif kind == "policy":
        require_choice(name, "policy target", frozenset(POLICIES))
    else:
        validate_slug(kind, "target type")
        validate_slug(name, "target name")
    return kind, name


def _variant(row: dict, kind: str, name: str) -> dict:
    if (kind, name) == ("policy", "ai-tools"):
        return _register(row)
    needed = {("policy", "protected-paths"): {"paths"}, ("policy", "security-review"): {"paths"}}.get((kind, name))
    if needed is None:
        needed = {"content"} if kind in ("rule", "skill", "agent", "decision", "policy") else set()
    optional = {"match", "content", "always"} if (kind, name) == ("policy", "security-review") else {"match", "content"}
    _fields(row, "variant", needed, optional - needed)
    row["match"] = [plain(item, "literal", 200) for item in require_list(row.get("match", []), "match", maximum=20)]
    if "content" in row:
        row["content"] = routes._plain(row["content"], "proposed wording", 8000, lines=True)
    if name == "protected-paths" and kind == "policy":
        entries = []
        for item in require_list(row["paths"], "paths", minimum=1, maximum=100):
            _fields(item, "protected path", {"pattern", "reason"}, {"platform"})
            entries.append(dict(pattern=validate_glob(item["pattern"], "protected path"),
                                reason=plain(item["reason"], "reason", 300), platform=item.get("platform", "any")))
        row["paths"] = entries
    if name == "security-review" and kind == "policy":
        row["paths"] = [validate_glob(item, "review path") for item in require_list(row["paths"], "paths", maximum=100)]
        row["always"] = require_bool(row.get("always", False), "always")
    return row


def _register(row: dict) -> dict:
    """Coding tools, models and MCP servers, checked as the file that applications read."""
    _fields(row, "variant", set(), {"match", "content", "tools", "models", "mcp_servers"})
    row["match"] = [plain(item, "literal", 200) for item in require_list(row.get("match", []), "match", maximum=20)]
    tools = require_unique([require_choice(item, "tool", frozenset(observed.SURFACES))
                            for item in require_list(row.get("tools", []), "tools", maximum=10)], "tools")
    register = formats.validate_ai_tools(dict(
        schema=formats.AI_TOOLS_SCHEMA, agent_tools=[dict(id=item, name=observed.NAMES[item]) for item in tools],
        models=row.get("models", []), mcp_servers=row.get("mcp_servers", [])))
    if not any(register[group] for group, _ in aitools.GROUPS):
        raise DataError("An AI tool policy needs tools, models or MCP servers.")
    if source.sensitive(canonical_json(register)):
        raise DataError("The AI tool policy must not hold secrets or contact details.")
    row["register"] = register
    return row


def load_spec(path: Path) -> dict:
    if not path.is_file() or path.is_symlink():
        raise DataError("Use a regular private input file.")
    spec = read_json_file(path)
    _fields(spec, "organisation input", {"schema", "organisation", "owner", "target", "apps", "topics"},
            {"documents", "areas", "proposers", "consumers", "interview"})
    if spec["schema"] != SCHEMA:
        raise DataError(f"Use {SCHEMA}.")
    spec["organisation"] = layerauthor.identifier(spec["organisation"])
    spec["owner"] = plain(spec["owner"], "Organisation owner")
    spec["target"] = _checkout(spec["target"])
    apps = require_list(spec["apps"], "apps", minimum=1, maximum=16)
    for app in apps:
        require_object(app, "app")
        extra = {name: plain(app.pop(name), name, 100) for name in ("team", "product") if name in app}
        bootstrap_team._selection(app)
        app.update({"team": app["repo"]} | extra)
    require_unique([app["repo"] for app in apps], "apps")
    require_unique([app["checkout"] for app in apps], "checkouts")
    documents = require_list(spec.get("documents", []), "documents", maximum=30)
    for row in documents:
        _fields(row, "document", {"key", "repo", "checkout", "file", "owner"}, {"shared"})
        row["key"] = validate_slug(row["key"], "document key")
        row["repo"] = validate_repo_ref(row["repo"], "document repository").lower()
        row["checkout"] = _checkout(row["checkout"])
        row["file"] = source.scope_path(plain(row["file"], "document file", 500))
        row["owner"] = plain(row["owner"], "document owner", 100)
        row["shared"] = require_bool(row.get("shared", False), "shared")
    spec["documents"] = documents
    require_unique([row["key"] for row in documents], "documents")
    areas = require_object(spec.get("areas", {}), "areas")
    spec["areas"] = {require_choice(area, "area", frozenset(AREAS)): plain(owner, f"{area} owner", 100)
                     for area, owner in areas.items()}
    spec["proposers"] = require_unique([account(item, "proposer")
                                        for item in require_list(spec.get("proposers", []), "proposers", maximum=50)],
                                       "proposers")
    spec["consumers"] = [validate_repo_ref(item, "consumer").lower()
                         for item in require_list(spec.get("consumers", []), "consumers", maximum=200)]
    if "interview" in spec:
        spec["interview"] = validate_slug(spec["interview"], "interview name")
    terms = 0
    for topic in require_list(spec["topics"], "topics", minimum=1, maximum=50):
        _fields(topic, "topic", {"key", "title", "area", "target", "variants"}, {"enforcement", "decision"})
        topic["key"] = validate_slug(topic["key"], "topic key")
        topic["title"] = plain(topic["title"], "title")
        topic["area"] = require_choice(topic["area"], "area", frozenset(AREAS))
        kind, name = _target(topic["target"])
        topic["enforcement"] = require_choice(topic.get("enforcement", "advisory"), "enforcement", formats.RULE_MODES)
        owning = RESTRICTION_AREAS.get(topic["target"])
        if owning and topic["area"] not in owning:
            raise DataError(f"{topic['target']} belongs to the area {' or '.join(owning)}, not {topic['area']}.")
        variants = require_object(topic["variants"], "variants")
        if not variants:
            raise DataError("Supply at least one variant per topic.")
        for label, variant in variants.items():
            if label != validate_slug(label, "variant"):
                raise DataError("Remove spaces around the variant name.")
            _variant(variant, kind, name)
            terms += len(variant["match"])
        if "decision" in topic:
            decision = _fields(topic["decision"], "decision", {"document", "quote", "variant"}, {"inheritance"})
            require_choice(decision["document"], "decision document", frozenset(row["key"] for row in documents))
            decision["quote"] = plain(decision["quote"], "quote", 500)
            require_choice(decision["variant"], "decision variant", frozenset(variants))
            usual = "default" if kind in ("skill", "agent") else "additive"
            decision["inheritance"] = require_choice(decision.get("inheritance", usual), "inheritance",
                                                     frozenset(INHERITANCE))
    if terms > bootstrap_team.MAX_TERMS:
        raise DataError("Narrow the assessment to 128 search terms.")
    for key in ("key", "target"):
        require_unique([topic[key] for topic in spec["topics"]], key)
    roots = [row["checkout"] for row in apps + documents] + [spec["target"]]
    for root in map(Path, roots):
        if path.resolve().is_relative_to(root) or paths.tug_home().resolve().is_relative_to(root):
            raise DataError("Keep the input file and TUG_HOME outside all selected checkouts.")
    return spec


# ---------------------------------------------------------- the Organisation


@dataclass(frozen=True)
class Target:
    root: Path
    address: object
    base: str
    date: str
    files: dict[str, bytes]
    layer: layers.Layer
    authority: dict | None


def validate_authority(data: object) -> dict:
    _fields(data, AUTHORITY_FILE, {"schema", "proposers", "areas"})
    if data["schema"] != AUTHORITY_SCHEMA:
        raise DataError(f"Use {AUTHORITY_SCHEMA} in {AUTHORITY_FILE}.")
    areas = {}
    for area, row in require_object(data["areas"], "areas").items():
        require_choice(area, "area", frozenset(AREAS))
        _fields(row, area, {"owner", "documents"})
        areas[area] = dict(owner=plain(row["owner"], f"{area} owner", 100),
                           documents=[plain(item, "authoritative document", 600)
                                      for item in require_list(row["documents"], "documents", maximum=50)])
    proposers = [account(item, "proposer") for item in require_list(data["proposers"], "proposers", minimum=1,
                                                                     maximum=50)]
    return dict(schema=AUTHORITY_SCHEMA, proposers=proposers, areas=areas)


def revision_files(root: Path, revision: str) -> dict[str, bytes]:
    """The regular files of one commit, without a checkout, filters or hooks."""
    files, size = {}, 0
    for name, mode, blob, length in source.tree(root, revision):
        if mode not in ("100644", "100755") or any(part in ("", ".", "..", ".git") for part in name.split("/")):
            raise DataError(f"{name}: the Organisation repository holds an unsupported file.")
        size += length
        if size > MAX_TARGET:
            raise DataError("The Organisation repository is too large to assess.")
        files[name] = source.read(root, "cat-file", "blob", blob, limit=MAX_TARGET)
    return files


@contextmanager
def materialised(files: dict[str, bytes]):
    with tempfile.TemporaryDirectory(prefix="tug-organisation-") as scratch:
        root = Path(scratch).resolve()
        for name, raw in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_bytes(raw)
        yield root


def read_layer(files: dict[str, bytes], address) -> layers.Layer:
    """Validate with the same reader that applications use, and check every policy file."""
    with materialised(files) as root:
        reader, _ = layers._shared(root, address, layers.Role.ORGANISATION)
        layer = reader.read((layers.core(),))
    for name, raw in files.items():
        if name == POLICIES["ai-use"]:
            from tugboat import frontmatter

            formats.validate_ai_use(*frontmatter.parse(raw.decode("utf-8")))
        elif name == aitools.FILE:
            formats.validate_ai_tools(parse_json(raw.decode("utf-8")))
        elif name == permissions.SOURCE:
            formats.validate_protected_paths(parse_json(raw.decode("utf-8")))
        elif name == reviewplan.FILE:
            reviewplan.validate(parse_json(raw.decode("utf-8")))
    return layer


def organisation(spec: dict) -> Target:
    root = Path(spec["target"])
    if not root.is_dir() or apprepo.find_app_repo(root).resolve() != root:
        raise DataError("Set target to the root of the Organisation repository checkout.")
    address = detect.remote_address(root)
    if not address:
        raise DataError("The Organisation checkout needs its GitHub origin.")
    try:
        base = gitrun.git("rev-parse", "--verify", "--quiet", "refs/remotes/origin/main^{commit}", cwd=root)
    except gitrun.GitError as error:
        raise DataError("Fetch main of the Organisation repository first. "
                        "A new repository needs its first commit pushed.") from error
    files = revision_files(root, base)
    if layers.MANIFEST not in files:
        raise DataError("Create the Organisation layer first with tug layer new organisation, then push it.")
    layer = read_layer(files, address)
    if layer.id != spec["organisation"]:
        raise DataError(f"The Organisation repository holds the layer {layer.id}, not {spec['organisation']}.")
    authority = None
    if AUTHORITY_FILE in files:
        authority = validate_authority(parse_json(files[AUTHORITY_FILE].decode("utf-8")))
    date = gitrun.git("show", "-s", "--format=%cs", base, cwd=root)
    return Target(root, address, base, date, files, layer, authority)


# ------------------------------------------------------------------ sources


@dataclass
class App(bootstrap_team.Input):
    policies: dict = field(default_factory=dict)
    lock: dict | None = None
    blocked: str = ""
    traditional: bool = False

    @property
    def available(self) -> bool:
        return bool(self.revision)


def _guidance(item: App) -> None:
    """What the application has installed now. A Team or a blocked install is reported, never changed."""
    root = item.root
    if teamcopy.read_state(root):
        item.traditional, item.guidance = True, "traditional-team"
        return
    if syncgate.problem(root):
        item.blocked, item.guidance = "An earlier sync did not finish.", "incomplete"
        return
    if not apprepo.has_layered_config(root):
        item.guidance = "none"
        return
    try:
        current, wanted = layersync.active(root)
    except TugError as error:
        item.blocked, item.guidance = str(error).splitlines()[-1], "blocked"
        return
    item.guidance = source.digest(current.document)
    item.lock = current.document
    item.policies = current.policies
    item.inherited = tuple(d for d in current.snapshot.contributions if d.role != layers.Role.CORE)
    item.protected = wanted.compiled


@dataclass(frozen=True)
class Document:
    selection: dict
    revision: str = ""
    blob: str = ""
    text: str = ""
    reason: str = ""
    branch: str = ""

    @property
    def key(self) -> str:
        return self.selection["key"]

    @property
    def owner(self) -> str:
        return self.selection["owner"]

    @property
    def name(self) -> str:
        return f"{self.selection['repo']}:{self.selection['file']}"

    @property
    def reference(self) -> str:
        """How the authority file names it. A private document is named by a digest only."""
        return self.name if self.selection["shared"] else "sha256:" + hashlib.sha256(self.name.encode()).hexdigest()

    def pin(self) -> list:
        return [self.selection, self.revision, self.blob, self.reason, self.branch]


def unreadable(root: Path) -> str:
    """Why a checkout cannot be read, or an empty string. That is partial coverage, not a failure."""
    try:
        if not root.exists():
            return "missing checkout"
        if root.is_dir() and os.access(root, os.R_OK | os.X_OK):
            gitrun.git("rev-parse", "--git-dir", cwd=root)
            return ""
    except (TugError, OSError):
        pass
    return "unreadable checkout"


def _published(root: Path) -> tuple[str, str] | None:
    """The default branch as last fetched. A local commit cannot make or change a decision."""
    try:
        branch = gitrun.git("symbolic-ref", "--quiet", "refs/remotes/origin/HEAD", cwd=root).rpartition("/")[2]
    except gitrun.GitError:
        branch = "main"
    try:
        ref = f"refs/remotes/origin/{branch}^{{commit}}"
        return branch, gitrun.git("rev-parse", "--verify", "--quiet", ref, cwd=root)
    except gitrun.GitError:
        return None


def _document(row: dict) -> Document:
    root, name = Path(row["checkout"]), row["file"]
    if reason := unreadable(root):
        return Document(row, reason=reason)
    address = detect.remote_address(root)
    if apprepo.find_app_repo(root).resolve() != root or not address or address.slug.lower() != row["repo"]:
        raise DataError(f"Check the Git root and remote identity for {row['repo']}.")
    row["host"] = address.host
    published = _published(root)
    if not published:
        return Document(row, reason="not on a fetched default branch of origin")
    branch, revision = published
    try:
        entries = list(source.tree(root, revision, name))
        if (len(entries) != 1 or entries[0][0] != name or entries[0][1] not in ("100644", "100755")
                or entries[0][3] > source.MAX_FILE or source.ignored(root, [name])):
            return Document(row, revision, reason="unavailable document")
        if not import_sources.eligible(name):
            return Document(row, revision, reason="excluded path")
        text, reason = source.source(root, entries[0][2])
    except (TugError, OSError):
        return Document(row, reason="unavailable document")
    if not reason and import_sources._PRIVATE.search(text):
        text, reason = "", "draft or private document"
    return Document(row, revision, entries[0][2], text, reason, branch)


def inventory(spec: dict) -> tuple[Target, list[App], list[Document], str]:
    target = organisation(spec)
    apps = [App(row) for row in spec["apps"]]
    for item in apps:
        if reason := unreadable(item.root):
            item.excluded[reason] += 1
        else:
            bootstrap_team._inventory(item, _guidance)
    documents = [_document(row) for row in spec["documents"]]
    count = sum(len(item.files) for item in apps)
    size = sum(f["size"] for item in apps for f in item.files)
    if count > bootstrap_team.MAX_FILES or size > bootstrap_team.MAX_BYTES:
        raise DataError(f"{count} files and {size} bytes exceed the budget. Narrow the scope or modules.")
    token = source.digest([SCHEMA, bootstrap_team.ANALYSER, str(installed_version()), spec, target.base,
                           [item.pin() for item in apps], [item.pin() for item in documents]])[:24]
    return target, apps, documents, token


# ---------------------------------------------------------------- findings


@dataclass
class Finding:
    topic: dict
    status: str
    variant: str | None
    owner: str | None
    approved_owner: bool
    needs: tuple[str, ...]
    seen: dict[str, list]  # variant: [(app, hit)]
    exceptions: tuple[App, ...] = ()
    document: Document | None = None

    @property
    def key(self) -> str:
        return self.topic["key"]

    @property
    def kind(self) -> str:
        return self.topic["target"].partition(":")[0]

    @property
    def name(self) -> str:
        return self.topic["target"].partition(":")[2]

    @property
    def inheritance(self) -> str:
        return self.topic["decision"]["inheritance"] if self.status == CONFIRMED else "additive"

    def apps(self, variant: str | None = None) -> list[App]:
        found = {}
        for label, rows in self.seen.items():
            if variant in (None, label):
                found.update({item.repo: item for item, _ in rows})
        return list(found.values())


def _statements(text: str) -> list[list[str]]:
    """The sentences of each paragraph, list item and heading. Wrapped lines stay one sentence."""
    text = re.sub(r"(?m)^(#{1,6}.*)$", r"\n\1\n", text)
    text = re.sub(r"(?m)^(?=\s*(?:[-*+>]|\d+[.)])\s)", "\n", text)
    blocks = []
    for block in re.split(r"\n\s*\n", text):
        plain_block = " ".join(_MARKER.sub("", block.strip()).split())
        if plain_block:
            blocks.append([sentence for sentence in _SENTENCE.split(plain_block) if sentence])
    return blocks


def states(text: str, quote: str) -> bool:
    """Whether the quote is one or more whole sentences. Part of a sentence can say the opposite."""
    def bare(value: str) -> str:
        return " ".join(value.split()).rstrip(".!?").casefold()

    wanted = bare(quote)
    if len(wanted.split()) < MIN_QUOTE_WORDS:
        return False
    return any(bare(" ".join(sentences[start:end])) == wanted
               for sentences in _statements(text)
               for start in range(len(sentences)) for end in range(start + 1, len(sentences) + 1))


def _problems(topic: dict, documents: dict[str, Document], authority: dict | None) -> list[str]:
    """Why a claimed decision cannot count. An empty list means documented and authorised."""
    decision, area = topic["decision"], topic["area"]
    document = documents[decision["document"]]
    found = []
    if authority is None:
        found.append(f"No approved {AUTHORITY_FILE}. Agree the authority first.")
    elif area not in authority["areas"]:
        found.append(f"The approved authority names no owner for {area}.")
    elif not {document.reference, document.name} & set(authority["areas"][area]["documents"]):
        found.append(f"The approved authority does not name document {document.key} for {area}.")
    if document.reason:
        found.append(f"Document {document.key} is unavailable: {document.reason}.")
    elif not states(document.text, decision["quote"]):
        found.append(f"The quote is not a whole sentence of at least {MIN_QUOTE_WORDS} words in document "
                     f"{document.key}.")
    return found


def assess(spec: dict, target: Target, apps: list[App], documents: list[Document], results: list) -> list[Finding]:
    by_key = {item.key: item for item in documents}
    found = []
    for topic in spec["topics"]:
        kind, name = topic["target"].split(":", 1)
        seen = defaultdict(list)
        for item, result in zip(apps, results, strict=True):
            for hit in result["hits"]:
                if hit["topic"] == topic["key"]:
                    seen[hit["variant"]].append((item, hit))
        approved = (target.authority or {}).get("areas", {}).get(topic["area"])
        owner = approved["owner"] if approved else spec["areas"].get(topic["area"])
        needs, variant, document = [], None, None
        external = (kind not in ("rule", "skill", "agent", "decision", "policy", "requirement")
                    or kind == "requirement" and name not in ENFORCED_REQUIREMENTS)
        if external:
            status = EXTERNAL
            needs.append("Tugboat cannot enforce this. Keep it in the system that does.")
        elif "decision" in topic and not (needs := _problems(topic, by_key, target.authority)):
            status, variant = CONFIRMED, topic["decision"]["variant"]
            document = by_key[topic["decision"]["document"]]
        elif len(seen) > 1:
            status = CONFLICT
            needs.append("Teams differ. An owner must decide before anything is proposed.")
        elif seen:
            status, variant = OBSERVED, next(iter(seen))
            if "decision" not in topic:
                needs.append("A shared practice is not a decision.")
        else:
            status = MISSING
            needs.append("No evidence and no confirmed decision.")
        if status == CONFIRMED and topic["target"] == "policy:ai-tools":
            register = topic["variants"][variant]["register"]
            if register["models"] or register["mcp_servers"]:
                needs.append("Tugboat checks declared model and server IDs only. Enforce the limit with your "
                             "providers too.")
        if not owner:
            needs.append(f"No owner for {topic['area']}.")
        elif not approved:
            needs.append(f"{owner} is named in the input only. The authority is not approved yet.")
        others = ()
        if status == CONFIRMED:
            followers = {item.repo for item, _ in seen.get(variant, [])}
            others = tuple({item.repo: item for label, rows in seen.items() if label != variant
                            for item, _ in rows if item.repo not in followers}.values())
        found.append(Finding(topic, status, variant, owner, bool(approved), tuple(needs), dict(seen), others, document))
    return found


def missing_areas(spec: dict, target: Target, findings: list[Finding]) -> list[str]:
    lines = []
    covered = {finding.topic["area"] for finding in findings}
    decided = {finding.topic["target"] for finding in findings if finding.status == CONFIRMED}
    if "policy:ai-use" not in decided and POLICIES["ai-use"] not in target.files:
        lines.append("AI use policy: no confirmed decision. An application cannot use coding tools for discovery "
                     "with a shared source that has no adopted policy.")
    if "policy:ai-tools" not in decided and aitools.FILE not in target.files:
        lines.append("AI tools and models: no confirmed decision. The Organisation restricts none.")
    approved = (target.authority or {}).get("areas", {})
    for area in AREAS:
        if area not in covered and area not in ("ai-use", "ai-tools"):
            owner = approved.get(area, {}).get("owner") or spec["areas"].get(area)
            lines.append(f"{area}: nothing assessed. " + (f"Ask {owner}." if owner else "No owner named."))
    return lines


# ------------------------------------------------------------------ output


def show_sources(spec: dict, target: Target, apps: list[App], documents: list[Document]) -> None:
    print(f"Organisation {spec['organisation']} · owner {spec['owner']} · {target.root}")
    print(f"  main {target.base} · authority " + ("approved" if target.authority else "not agreed yet"))
    for item in apps:
        row = item.selection
        print(f"{row['checkout']} · team {row['team']} · {row['owner']}")
        print(f"  {item.repo} · {row['platform']} · {row['scope'] or 'whole app'} · "
              f"{'Organisation citations' if row['shared'] else 'private citations'} · {item.revision or 'unavailable'}")
        print(f"  files {len(item.files)} · bytes {sum(f['size'] for f in item.files)} · exclusions {dict(item.excluded)}")
        if item.traditional:
            print("  Uses a traditional Team, which keeps its own policy.")
        if item.blocked:
            print(f"  Installed guidance is blocked: {item.blocked}")
    for item in documents:
        print(f"Document {item.key} · {item.selection['repo']}:{item.selection['file']} · owner {item.owner} · "
              f"{'Organisation citation' if item.selection['shared'] else 'private'} · "
              f"{item.revision or 'unavailable'}" + (f" · skipped: {item.reason}" if item.reason else ""))
    print("Offline only. No model calls. Only the selected sources are read. Nothing is activated.")


def _interview(spec: dict) -> None:
    if "interview" not in spec:
        return
    record = interview.load(spec["interview"])
    if not record or record["scope"] != "organisation":
        raise DataError("Name a saved organisation interview, or remove the interview field.")
    print("\nStated in the interview. These are not decisions.")
    for key, entry in interview.current(record).items():
        print(f"  {key}: {interview.shown(interview.BY_ID[key], entry)}")


def _exceptions(findings: list[Finding]) -> None:
    print("\nExceptions")
    for finding in findings:
        for item in finding.exceptions:
            print(f"  {finding.key} · team {item.selection['team']} ({item.repo}) does not follow "
                  f"the decision for {finding.variant}. {finding.owner} decides whether it may.")
    if not any(finding.exceptions for finding in findings):
        print("  None.")


def show(spec: dict, target: Target, apps: list[App], documents: list[Document], findings: list[Finding],
         results: list) -> None:
    complete = [item for item, result in zip(apps, results, strict=True) if result["complete"]]
    teams = sorted({item.selection["team"] for item in apps})
    products = sorted({item.selection["product"] for item in apps if "product" in item.selection})
    print(f"\nInventory · teams: {', '.join(teams)} · products: {', '.join(products) or 'none named'} · platforms: "
          f"{', '.join(sorted({item.selection['platform'] for item in apps}))}")
    print(f"Sample coverage · {len(complete)} of {len(apps)} applications complete · "
          f"{sum(not item.reason for item in documents)} of {len(documents)} documents read")
    for item in apps:
        if item not in complete:
            print(f"  Partial: {item.repo}. Nothing here says that it agrees.")
    _interview(spec)
    for status, title in GROUPS:
        chosen = [finding for finding in findings if finding.status == status]
        print(f"\n{title}")
        for finding in chosen:
            owner = finding.owner or "no owner"
            weight = ""
            if status == CONFIRMED:
                weight = " · access restriction" if finding.kind == "policy" else f" · {finding.inheritance}"
                weight += f", {finding.topic['enforcement']}" if finding.kind == "rule" else ""
            print(f"  {finding.key} · {finding.topic['target']} · {finding.topic['area']} · {owner}{weight}")
            if finding.document:
                print(f"    Decision in {finding.document.name} at {finding.document.revision[:12]}")
                print(f"    Quoted: \"{finding.topic['decision']['quote']}\"")
                if content := finding.topic["variants"][finding.variant].get("content"):
                    print(f"    Proposed wording: \"{' '.join(content.split())}\"")
                print("    Check that the sentence supports the change. Tugboat cannot.")
            if finding.seen:
                print(f"    Seen in {len(finding.apps())} of {len(apps)} applications")
            for label, rows in finding.seen.items():
                for item, hit in rows:
                    print(f"    {label} · {item.selection['team']} · {item.repo}@{item.revision[:12]} "
                          f"{hit['path']} L{hit['line']}")
            for reason in finding.needs:
                print(f"    Needs: {reason}")
        if status == MISSING:
            for line in missing_areas(spec, target, findings):
                print(f"  {line}")
        elif not chosen:
            print("  None.")
        if status == OBSERVED:
            _exceptions(findings)


# ------------------------------------------------------------------ command


def scan(spec: dict, apps: list[App], folder: Path, limit: int | None) -> list | None:
    """Reuse the Team comparison's screened and cached literal search."""
    return bootstrap_team._scan(folder, apps, spec["topics"], limit)


def private_folder(spec_path: Path, target_root: Path) -> Path:
    owner = {"local": True, "checkout": str(spec_path.resolve()), "actor": f"organisation-{os.getuid()}"}
    return bootstrap.private_folder(target_root, owner)


def _run(args) -> int:
    from tugboat import organisation_proposal as proposal

    spec = load_spec(args.spec)
    if args.status:
        return proposal.status(spec)
    with gitrun.local_only():
        target, apps, documents, token = inventory(spec)
        show_sources(spec, target, apps, documents)
        if not args.confirm:
            if args.propose or args.submit or args.limit is not None:
                raise DataError("Preview first. Authorise the workload with --confirm.")
            print(f"To authorise reading these snapshots, repeat with --confirm {token}")
            return 0
        if args.confirm != token:
            raise DataError("Inputs changed. Preview the assessment again.")
        if args.limit is not None and args.limit < 1:
            raise DataError("Use a positive repository limit.")
        folder = private_folder(args.spec, target.root)
        with bootstrap.scan_lock(folder) as locked:
            if not locked:
                raise DataError("Another assessment is active.")
            results = scan(spec, apps, folder, args.limit)
            if results is None:
                return 0
            if inventory(load_spec(args.spec))[3] != token:
                raise DataError("A source changed during the assessment. Preview again.")
            findings = assess(spec, target, apps, documents, results)
            show(spec, target, apps, documents, findings, results)
            candidates = proposal.prepare(spec, target, apps, findings, token)
            proposal.show(spec, target, apps, candidates)
            if args.propose:
                return proposal.save(folder, spec, target, candidates, args.propose)
    if args.submit:
        return proposal.submit(spec, args.spec, target, apps, candidates, token, args.submit)
    return 0


def run(args) -> int:
    try:
        return _run(args)
    except OSError as error:
        raise DataError("Cannot read or store the private assessment. Check local access and retry.") from error
