"""Recommend a resource type, an owning layer and a reviewer for each finding.

This module only compares data it is given. It reads no source, writes nothing
and grants nothing. Type, layer, inheritance, adoption and enforcement are
separate answers: a strong case for one never settles another.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from functools import lru_cache

from tugboat import bootstrap_source, checksprofile, formats, globmatch, layers, promptcontracts
from tugboat.errors import DataError
from tugboat.strict_json import canonical_json
from tugboat.validate import (
    require_bool,
    require_choice,
    require_exact_fields,
    require_list,
    require_object,
    require_text,
    require_unique,
    validate_glob,
    validate_relative_path,
    validate_repo_ref,
    validate_slug,
)

SCHEMA = "tug.findings/1"
MAX_FINDINGS = 200

CORE, ORGANISATION, TEAM, PROJECT = (str(role) for role in layers.Role)
LAYERS = (ORGANISATION, TEAM, PROJECT)
RANK = {CORE: 0, ORGANISATION: 1, TEAM: 2, PROJECT: 3}
KINDS = ("knowledge", "decision", "rule", "requirement", "command", "agent", "skill")

# What a finding describes. The form suggests a type. It never suggests an owner.
FORMS = {
    "behaviour": "knowledge",
    "practice": "knowledge",
    "choice": "decision",
    "constraint": "rule",
    "check": "requirement",
    "command": "command",
    "role": "agent",
    "procedure": "skill",
}
# Access changes keep their own reviewed files. They never become guidance.
ACCESS = {
    "protected-path": "permissions/protected-paths.json",
    "ai-tools": "permissions/ai-tools.json",
    "signer": "signers",
    "authority": "permissions/decision-authority.json",
}
READ_ONLY_TOOLS = frozenset({"Read", "Grep", "Glob"})

INHERITED, PENDING, SUPERSEDED, DECLINED, EXAMPLE = "inherited", "pending", "superseded", "declined", "example"
REUSE, EXTEND, UPDATE, SEPARATE, ASK = "reuse", "extend", "update", "keep separate", "ask an owner"
READY, REVIEW, DEFERRED, BLOCKED, DUPLICATE, POLICY = (
    "ready", "needs review", "deferred", "blocked", "duplicate", "separate policy")

_OWNERS = {CORE: "Tugboat Core (read-only)", ORGANISATION: "Organisation owner", TEAM: "Team owner",
           PROJECT: "application maintainer"}
_FOLDERS = {"knowledge": "knowledge", "decision": "decisions", "rule": "rules", "agent": "agents", "skill": "skills"}
_STOP = frozenset("a an and for from in new of on or team the to tug use with".split())
_COMPARABLE = ({"knowledge", "decision", "rule", "requirement"}, {"agent", "skill", "workflow"})
_NEW_ID = "NNN"


@dataclass(frozen=True)
class Evidence:
    kind: str
    path: str
    revision: str
    digest: str
    lines: str = ""
    verified: bool = False

    def label(self) -> str:
        place = f"{self.path} {self.lines}".rstrip()
        return f"{self.kind} {place} at {self.revision[:12]}" + ("" if self.verified else " (not verified)")


@dataclass(frozen=True)
class Finding:
    key: str
    title: str
    observation: str
    forms: tuple[str, ...] = ()
    target: str | None = None  # a stable resource ID, such as command:test
    command: tuple[str, ...] = ()
    enabled: bool | None = None
    tools: tuple[str, ...] = ()
    content: str = ""
    platform: str | None = None
    paths: tuple[str, ...] = ()
    apps: tuple[str, ...] = ()
    evidence: tuple[Evidence, ...] = ()
    contrary: tuple[str, ...] = ()
    authority: Mapping[str, str] | None = None  # scope, owner and the document that says so
    owner: str | None = None
    references: tuple[str, ...] = ()
    disputed: tuple[str, ...] = ()  # guidance that already disagrees about this finding
    notes: tuple[str, ...] = ()
    resource: str | None = None  # the name of a new knowledge note
    dependency_fingerprint: str = ""

    @property
    def source(self) -> str:
        return f"{self.evidence[0].path} (finding {self.key})" if self.evidence else f"finding {self.key}"


@dataclass(frozen=True)
class Resource:
    kind: str
    id: str
    layer: str
    state: str
    source: str
    title: str = ""
    category: str = "default"
    paths: tuple[str, ...] = ()
    owner: str | None = None
    command: tuple[str, ...] = ()
    enabled: bool | None = None
    tools: tuple[str, ...] = ()
    digests: frozenset[str] = field(default=frozenset(), repr=False)
    file: str | None = None  # where the approved resource is edited
    scope: str = "all"  # the one application that a note or decision covers
    body: str = field(default="", repr=False)  # assessment previews and import comparisons

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.id}"

    def label(self) -> str:
        covers = "" if self.scope == "all" else f" for {self.scope}"
        return f"{self.key} ({self.layer.capitalize()}, {self.state}) {self.source}{covers}"


@dataclass(frozen=True)
class Context:
    app: str
    platform: str
    connected: frozenset[str]
    resources: tuple[Resource, ...]
    traditional: bool = False  # signed Team format, without a Project layer
    delegates: Mapping[str, tuple[str, ...]] = field(default_factory=dict)


@dataclass(frozen=True)
class Conflict:
    first: str
    second: str
    reason: str


@dataclass(frozen=True)
class Recommendation:
    finding: Finding
    kind: str
    layer: str
    action: str
    owner: str
    reviewer: str
    destination: str | None
    inheritance: str | None
    status: str
    alternatives: tuple[str, ...] = ()
    closest: Resource | None = None
    leads: tuple[Resource, ...] = ()
    reasons: tuple[str, ...] = ()
    questions: tuple[str, ...] = ()
    conflicts: tuple[Conflict, ...] = ()
    blocked_by: tuple[str, ...] = ()
    # Reviewers decide these two. A recommendation never raises them.
    adoption: str = "proposed"
    enforcement: str = "advisory"

    @property
    def certain(self) -> bool:
        return not self.questions and not self.conflicts and not self.blocked_by


# ------------------------------------------------------------------- input


def digest(value: object) -> str:
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


def body_digest(text: str) -> str:
    return hashlib.sha256(" ".join(text.split()).casefold().encode()).hexdigest()


def resource_key(value: object, label: str) -> str:
    """A type and a stable ID, such as rule:IOS-001."""
    text = require_text(value, label, 200)
    kind, _, name = text.partition(":")
    if kind not in KINDS or not name:
        raise DataError(f"{label} must look like command:test, with one of these types: {', '.join(KINDS)}")
    if kind == "command":
        require_choice(name, label, frozenset(checksprofile.STEPS))
    elif kind == "rule":
        formats.validate_rule_id(name, label)
    elif kind == "decision":
        if not re.fullmatch(r"DEC-[0-9]{4}", name):
            raise DataError(f"{label} must name a decision such as DEC-0001")
    elif kind == "knowledge":
        validate_relative_path(name, label)
    else:
        validate_slug(name, label)
    return text


def _plain(value: object, label: str, maximum: int, *, lines: bool = False) -> str:
    text = require_text(value, label, maximum)
    if any(not c.isprintable() and not (lines and c in "\n\t") for c in text) or bootstrap_source.sensitive(text):
        raise DataError(f"{label} must be plain text without secrets, contact details or chat text")
    return text


def _texts(value: object, label: str, check, maximum: int = 50) -> tuple[str, ...]:
    return tuple(require_unique([check(item, label) for item in require_list(value, label, maximum=maximum)], label))


def _evidence(value: object, label: str) -> Evidence:
    row = require_object(value, label)
    require_exact_fields(row, required=frozenset({"kind", "path", "revision", "sha256"}), label=label)
    kind = require_choice(row["kind"], f"{label} kind", frozenset({"code", "test", "document", "interview"}))
    revision, sha = row["revision"], row["sha256"]
    if not isinstance(revision, str) or not re.fullmatch("[0-9a-f]{40}|[0-9a-f]{64}", revision):
        raise DataError(f"{label} revision must be a complete commit ID")
    if not isinstance(sha, str) or not re.fullmatch("[0-9a-f]{64}", sha):
        raise DataError(f"{label} sha256 must be a SHA-256 digest")
    path = _plain(validate_relative_path(row["path"], f"{label} path"), f"{label} path", 500)
    return Evidence(kind, path, revision, sha)


_REQUIRED = frozenset({"key", "title", "observation", "evidence"})
_OPTIONAL = frozenset({"forms", "target", "command", "enabled", "tools", "content", "platform", "paths", "apps",
                       "contrary", "authority", "owner", "references"})


def parse_finding(value: object, app: str) -> Finding:
    row = require_object(value, "finding")
    key = validate_slug(row.get("key"), "finding key", 80)
    label = f"finding {key}"
    require_exact_fields(row, required=_REQUIRED, optional=_OPTIONAL, label=label)
    forms = _texts(row.get("forms", []), f"{label} forms",
                   lambda item, name: require_choice(item, name, frozenset(FORMS) | frozenset(ACCESS)))
    target = resource_key(row["target"], f"{label} target") if "target" in row else None
    kind = target.partition(":")[0] if target else ""
    for name, expected in (("command", "command"), ("enabled", "requirement"), ("tools", "agent")):
        if name in row and kind != expected:
            raise DataError(f"{label}: {name} needs a target such as {expected}:name")
        if name != "tools" and name not in row and kind == expected:
            raise DataError(f"{label}: {target} needs the field {name}")
    command = tuple(checksprofile.validate_command(row["command"], f"{label} command") or ()) if "command" in row else ()
    if command:
        _plain(" ".join(command), f"{label} command", 2000)
    elif kind == "command":
        raise DataError(f"{label}: name the words of the command")
    authority = None
    if "authority" in row:
        given = require_object(row["authority"], f"{label} authority")
        require_exact_fields(given, required=frozenset({"scope", "owner", "document"}), label=f"{label} authority")
        authority = {"scope": require_choice(given["scope"], f"{label} authority scope", frozenset(LAYERS)),
                     "owner": _plain(given["owner"], f"{label} authority owner", 100),
                     "document": validate_relative_path(given["document"], f"{label} authority document")}
    platform = row.get("platform")
    if platform is not None:
        require_choice(platform, f"{label} platform", formats.PLATFORMS)

    def tool(item, name):
        text = require_text(item, name, 100)
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.:*()-]*", text):
            raise DataError(f"{name}: '{text}' is not a valid tool name")
        return text

    return Finding(
        key=key, title=_plain(row["title"], f"{label} title", 150),
        observation=_plain(row["observation"], f"{label} observation", 2000, lines=True),
        forms=forms, target=target, command=command,
        enabled=require_bool(row["enabled"], f"{label} enabled") if "enabled" in row else None,
        tools=_texts(row.get("tools", []), f"{label} tools", tool),
        content=_plain(row["content"], f"{label} content", 20_000, lines=True) if "content" in row else "",
        platform=platform, paths=_texts(row.get("paths", []), f"{label} paths", validate_glob),
        apps=_texts(row["apps"], f"{label} apps", validate_repo_ref) if "apps" in row else (app,),
        evidence=tuple(_evidence(item, f"{label} evidence")
                       for item in require_list(row["evidence"], f"{label} evidence", maximum=50)),
        contrary=_texts(row.get("contrary", []), f"{label} contrary", lambda item, name: _plain(item, name, 300)),
        authority=authority, owner=_plain(row["owner"], f"{label} owner", 100) if "owner" in row else None,
        references=_texts(row.get("references", []), f"{label} references",
                          lambda item, name: resource_key(item, name) if ":" in str(item) else validate_slug(item, name)),
    )


def finding_rows(data: object) -> dict[str, Mapping]:
    """Check the envelope and key uniqueness before selecting any finding payloads."""
    document = require_object(data, "findings")
    require_exact_fields(document, required=frozenset({"schema", "findings"}), label="findings")
    if document["schema"] != SCHEMA:
        raise DataError(f"Use the findings schema {SCHEMA}.")
    rows = {}
    for item in require_list(document["findings"], "findings", maximum=MAX_FINDINGS):
        row = require_object(item, "finding")
        key = validate_slug(row.get("key"), "finding key", 80)
        if key in rows:
            raise DataError(f"findings lists '{key}' more than once")
        rows[key] = row
    return rows


def parse(data: object, app: str) -> list[Finding]:
    return [parse_finding(row, app) for row in finding_rows(data).values()]


# -------------------------------------------------------------- comparison


def _digests(finding: Finding) -> frozenset[str]:
    if not finding.content:
        return frozenset()
    from tugboat import capture

    # Declined notes only keep the digest that the capture commands calculate.
    return frozenset({body_digest(finding.content), capture._digest("", finding.paths, finding.content)})


@lru_cache(maxsize=4096)
def _tokens(text: str) -> frozenset[str]:
    words = re.findall(r"[a-z0-9]+", text.casefold())
    return frozenset(word[:5] for word in words if word not in _STOP and not word.isdigit())


def _overlap(first: Iterable[str], second: Iterable[str]) -> bool:
    first, second = tuple(first), tuple(second)
    return not first or not second or any(
        globmatch.matches(a, b) or globmatch.matches(b, a) for a in first for b in second)


def _leads(finding: Finding, kind: str, context: Context, skip: Resource | None) -> tuple[Resource, ...]:
    """Similar names only. They ask for a comparison and never decide an action."""
    own = _tokens(finding.title)
    group = next((g for g in _COMPARABLE if kind in g), {kind})
    found = []
    for item in context.resources:
        if item == skip or item.kind not in group or not _overlap(finding.paths, item.paths):
            continue
        shared = own & _tokens(item.title or item.id)
        if len(shared) >= 2:
            found.append((-len(shared), item.key, item.source, item))
    return tuple(row[-1] for row in sorted(found, key=lambda row: row[:3])[:3])


def _exact(finding: Finding, kind: str, context: Context) -> Resource | None:
    """The same stable ID, then the same content. Approved resources come first."""
    order = (INHERITED, PENDING, SUPERSEDED, DECLINED, EXAMPLE)
    target = finding.target if finding.target and finding.target.startswith(kind + ":") else None
    if not target and kind == "knowledge" and finding.resource:
        target = f"knowledge:{finding.resource}"
    digests = _digests(finding)
    same_id = [r for r in context.resources if r.key == target]
    same_text = [r for r in context.resources if r.kind == kind and digests & r.digests]
    for found in (same_id, same_text):
        if found:
            return min(found, key=lambda r: (order.index(r.state), -RANK[r.layer], r.source))
    return None


# ------------------------------------------------------------- one finding


def _type(finding: Finding) -> tuple[str, list[str], list[str], list[str]]:
    """The type, other types to consider, reasons and questions."""
    kinds = [finding.target.partition(":")[0]] if finding.target else []
    kinds += [FORMS[form] for form in finding.forms if form in FORMS]
    kinds = list(dict.fromkeys(kinds))
    if not kinds:
        return "knowledge", ["decision", "rule"], [], ["The finding does not say what it describes. Confirm the type."]
    questions = []
    if len(kinds) > 1:
        questions.append(f"It could be {' or '.join(kinds)}. Choose one, or split the finding.")
    kind, others = kinds[0], kinds[1:]
    reasons = []
    if kind == "knowledge" and "practice" in finding.forms:
        others += [k for k in ("rule",) if k not in others]
        reasons.append("A repeated practice describes current code. A rule needs a separate agreement")
    if kind == "decision" and not any(e.kind in ("document", "interview") and e.verified for e in finding.evidence):
        others += [k for k in ("knowledge",) if k not in others]
        questions.append("Nothing cited records who agreed this choice. Confirm the decision, or keep it as knowledge.")
    return kind, others, reasons, questions


def _documented(finding: Finding) -> bool:
    claim = finding.authority
    return bool(claim) and any(
        e.kind == "document" and e.path == claim["document"] and e.verified for e in finding.evidence)


def _reach(finding: Finding, context: Context) -> tuple[str, list[str], list[str]]:
    """The owning layer comes from documented authority or affected apps, never from the type."""
    apps = {app.lower() for app in finding.apps}
    questions = []
    claim = finding.authority
    if claim:
        if _documented(finding):
            return claim["scope"], [f"{claim['document']} names {claim['owner']} as its owner"], []
        questions.append(f"{claim['document']} is not verified evidence. Ask {claim['owner']} to confirm this scope.")
        return claim["scope"], [f"The finding refers to {claim['document']}"], questions
    if len(apps) > 1:
        questions.append("Several apps share this. That shows reach, not agreement. Confirm it with the Team owner, "
                         "or the Organisation owner if the apps belong to different products.")
        return TEAM, [f"It affects {len(apps)} applications"], questions
    return PROJECT, ["It is only observed in one application"], questions


def _fit(finding: Finding, context: Context) -> list[str]:
    """Scope questions that no choice of type or layer can answer."""
    questions = []
    if context.app.lower() not in {app.lower() for app in finding.apps}:
        questions.append(f"The affected apps do not include {context.app}. Confirm the scope.")
    if finding.platform and "general" not in (finding.platform, context.platform) and finding.platform != context.platform:
        questions.append(f"It is about {finding.platform}, but {context.app} is an {context.platform} application. "
                         f"Guidance for {finding.platform} was not compared.")
    return questions


def _value(kind: str, item: Finding | Resource) -> object:
    return {"command": item.command, "requirement": item.enabled, "agent": tuple(sorted(item.tools))}.get(kind)


def _compare(finding: Finding, kind: str, layer: str, exact: Resource, *,
             chosen: bool) -> tuple[str, list[str], list[str], list[Conflict]]:
    """An action, reasons, questions and conflicts against one existing resource.

    `chosen` says that a reviewer picked the layer. Otherwise an update can move to the layer that owns the resource.
    """
    source = finding.source
    if exact.state == DECLINED:
        return ASK, [], ["The same content was declined before. Bring new evidence before offering it again."], []
    if exact.state == SUPERSEDED:
        return ASK, [], [f"{exact.key} was superseded. Check its replacement before using it again."], []
    if exact.state == EXAMPLE:
        return SEPARATE, [f"{exact.key} is an inactive example"], [], []
    same_text = bool(_digests(finding) & exact.digests)
    own = exact.layer == layer and exact.category != "mandatory"
    if kind == "requirement" and finding.enabled != exact.enabled and not own:
        return ASK, [], [], [Conflict(exact.source, source, f"contradictory values for {exact.key}")]
    if kind == "agent" and not set(finding.tools) <= set(exact.tools):
        extra = ", ".join(sorted(set(finding.tools) - set(exact.tools)))
        return ASK, [], [], [Conflict(exact.source, source, f"{exact.key} would gain {extra}. "
                                      "Request tool access through the separate permissions review")]
    if kind in ("command", "requirement"):
        same = _value(kind, finding) == _value(kind, exact)
    elif kind == "agent":
        same = same_text or not finding.content and (not finding.tools or set(finding.tools) == set(exact.tools))
    else:
        same = same_text or not finding.content and exact.state == INHERITED and kind != "knowledge"
    if same:
        if exact.state == PENDING:
            return UPDATE, [f"{exact.key} already waits for review"], [], []
        return REUSE, [f"{exact.layer.capitalize()} already provides {exact.key}"], [], []
    if exact.state == PENDING:
        return UPDATE, [f"A pending draft covers {exact.key}"], [], []
    if exact.category == "mandatory":
        return ASK, [], [], [Conflict(exact.source, source, f"{exact.key} is mandatory and cannot be replaced")]
    if exact.layer == layer:
        return UPDATE, [f"{layer.capitalize()} already owns {exact.key}"], [], []
    if exact.category == "default" and RANK[exact.layer] < RANK[layer]:
        return EXTEND, [f"A {layer.capitalize()} value can override the default from {exact.layer.capitalize()}"], [], []
    if exact.category == "additive" and not chosen:
        return UPDATE, [f"{exact.layer.capitalize()} owns {exact.key}, so the change belongs there"], [], []
    if exact.category == "additive":
        return ASK, [], [], [Conflict(exact.source, source, f"{exact.key} has different content in another layer. "
                                      "Update it there or use a new ID")]
    return ASK, [], [f"{exact.layer.capitalize()} overrides {exact.key}. Agree which layer should own it."], []


def _slug(finding: Finding) -> str:
    return re.sub(r"[^a-z0-9]+", "-", finding.key.casefold()).strip("-") or "finding"


def destination(finding: Finding, kind: str, layer: str, context: Context) -> str | None:
    """The file an accepted change would edit. New rules and decisions still need a free number."""
    if kind == "command" and context.traditional:
        return checksprofile.FILE
    if kind == "requirement" and context.traditional and layer != ORGANISATION:
        return None
    if kind in ("command", "requirement"):
        return layers.CONFIG if layer == PROJECT else layers.MANIFEST
    own = finding.target.partition(":")[2] if finding.target and finding.target.startswith(kind + ":") else None
    # An Organisation rule holds for every platform unless the finding names one.
    scope = finding.platform or ("company" if layer == ORGANISATION else context.platform)
    name = {
        "knowledge": lambda: (own or finding.resource or _slug(finding)) + ".md",
        "decision": lambda: f"{own or 'DEC-NNNN'}-{_slug(finding)}.md",
        "rule": lambda: f"{own or formats.RULE_SCOPES[scope] + '-' + _NEW_ID}.md",
        "agent": lambda: f"{own or _slug(finding)}.md",
        "skill": lambda: f"{own or _slug(finding)}/SKILL.md",
    }[kind]()
    if layer == PROJECT:
        return f"{layers.apprepo.PROJECT}/{_FOLDERS[kind]}/{name}"
    if context.traditional and layer == TEAM and kind == "rule":
        return f"policies/{formats.rule_scope(name[:3] + '-000')}/{name}"
    return f"{_FOLDERS[kind]}/{name}"


_NAMES = {
    "knowledge": r"(?:[a-z0-9][a-z0-9.-]*/){0,3}[a-z0-9][a-z0-9.-]*\.md",
    "decision": r"DEC-[0-9]{4}-[a-z0-9][a-z0-9-]{0,79}\.md",
    "rule": r"(?:COM|IOS|AND|GEN)-[0-9]{3}\.md",
    "agent": r"[a-z0-9][a-z0-9._-]*\.md",
    "skill": r"[a-z0-9][a-z0-9._-]*/SKILL\.md",
}


def check_destination(value: str, expected: str | None, finding: Finding, kind: str, layer: str, context: Context) -> str:
    """Accept only a file that the readers of this type and layer would load."""
    value = validate_relative_path(value, "destination")
    if expected is None:
        raise DataError(f"This Team format has no file for a {kind}.")
    if value == expected and _NEW_ID not in value:
        return value
    if kind in ("command", "requirement"):
        raise DataError(f"A {kind} in {layer.capitalize()} belongs in {expected}.")
    if kind == "rule" and context.traditional and layer == TEAM:
        folder, _, name = value.rpartition("/")
        valid = (re.fullmatch(_NAMES[kind], name) and folder == f"policies/{formats.rule_scope(name[:-3])}")
    else:
        base = (layers.apprepo.PROJECT + "/" if layer == PROJECT else "") + _FOLDERS[kind] + "/"
        valid = value.startswith(base) and re.fullmatch(_NAMES[kind], value.removeprefix(base))
    if not valid or value.endswith("README.md"):
        raise DataError(f"Tugboat would not load {value} as a {layer.capitalize()} {kind}. "
                        f"Use a file such as {expected}.")
    target = finding.target if finding.target and finding.target.startswith(kind + ":") else None
    if target and (kind != "decision" or not value.rpartition("/")[2].startswith(target.partition(":")[2] + "-")):
        raise DataError(f"{target} belongs in {expected}. A different file would create a second resource.")
    return value


def _access(finding: Finding, form: str, correction: Mapping[str, str]) -> Recommendation:
    if set(correction) - {"owner"}:
        raise DataError("Access changes keep their separate review. Only the owner can be corrected.")
    owner = correction.get("owner") or finding.owner or "permissions owner"
    return Recommendation(
        finding, form, "separate review", ASK, owner, owner, ACCESS[form], None, POLICY,
        reasons=(f"Access changes use {ACCESS[form]} and its own approval, not shared guidance",),
        questions=tuple(finding.notes))


def recommend(finding: Finding, context: Context, correction: Mapping[str, str] | None = None) -> Recommendation:
    """Judge one finding. A correction replaces an answer, and every check runs again."""
    correction = correction or {}
    form = next((form for form in finding.forms if form in ACCESS), None)
    if form:
        return _access(finding, form, correction)
    kind, others, reasons, questions = _type(finding)
    if "kind" in correction:
        kind = require_choice(correction["kind"], "type", frozenset(KINDS))
        if finding.target and not finding.target.startswith(kind + ":"):
            raise DataError(f"This finding is about {finding.target}. Its type cannot change to {kind}.")
        if kind in ("command", "requirement") and not finding.target:
            raise DataError(f"A {kind} needs an explicit target and value in the findings file.")
        others, reasons, questions = [], ["The reviewer chose this type"], []
    layer, why, doubts = _reach(finding, context)
    if context.traditional and layer == PROJECT and kind != "command":
        layer = TEAM
        why.append("This Team format keeps application guidance in the Team repository, limited to this app")
    if "layer" in correction:
        layer = require_choice(correction["layer"], "layer", frozenset(LAYERS))
        why, doubts = ["The reviewer chose this layer"], []
    if kind == "command" and context.traditional and layer != PROJECT:
        layer = PROJECT
        why.append(f"This Team format reads commands from each application's {checksprofile.FILE}")

    exact = _exact(finding, kind, context)
    conflicts = [Conflict(finding.disputed[0], ", ".join(finding.disputed[1:]), "existing guidance disagrees for this scope")] if len(finding.disputed) > 1 else []
    for name in layers._disabled(finding.content):
        parent = next((r for r in context.resources if r.key == f"requirement:{name}" and r.enabled), None)
        if parent:
            conflicts.append(Conflict(parent.source, finding.source, f"the text disables {parent.key}"))
    leads = ()
    if exact:
        action, compared, asked, found = _compare(finding, kind, layer, exact, chosen="layer" in correction)
        outside = [app for app in finding.apps if exact.scope not in ("all", app.lower())]
        if outside and len(outside) == len(finding.apps):
            # The resource belongs to another application, so it cannot be reused or updated for this finding.
            action, compared, asked, found = SEPARATE, [], [f"{exact.key} has the same content for {exact.scope} only."], []
            if exact.key == finding.target:
                asked, found = [], [Conflict(exact.source, finding.source, f"{exact.key} covers {exact.scope}, not "
                                             f"{', '.join(outside)}. Use a new ID or ask its owner to widen it")]
        elif outside:
            asked.append(f"{exact.key} covers {exact.scope} only. Ask its owner before it applies to {', '.join(outside)}.")
        elif not _overlap(finding.paths, exact.paths):
            asked.append(f"{exact.key} covers other paths. Confirm that it applies to {', '.join(finding.paths)}.")
        if action == UPDATE and exact.state == INHERITED and exact.layer != layer:
            layer, why, doubts = exact.layer, [], []
        reasons += compared
        questions += asked
        conflicts += found
    else:
        action = SEPARATE
        leads = _leads(finding, kind, context, exact)
        if leads:
            questions.append("A similar name is only a lead. Compare the content before adding another resource.")
    if action != REUSE and kind == "skill" and finding.content and finding.target:
        name = finding.target.partition(":")[2]
        if name in promptcontracts.PROTECTED:
            conflicts.append(Conflict(exact.source if exact else f"core/skills/{name}/SKILL.md", finding.source,
                                      f"{finding.target} is protected and only accepts references to adopted rules. "
                                      "Propose a rule or use a new skill name"))
    if action == REUSE:
        # Nothing new is written, so the reach of the finding no longer matters.
        if correction.get("layer") not in (None, exact.layer) or "destination" in correction:
            raise DataError(f"{exact.layer.capitalize()} already provides {exact.key}. Nothing needs another destination.")
        layer, why, doubts = exact.layer, [], []
    if action != REUSE:
        reasons += why
        questions += doubts
        if not finding.evidence:
            questions.append("No evidence is cited.")
        elif not all(e.verified for e in finding.evidence):
            questions.append("Some evidence does not match the cited or current commit. Check it again.")
        if finding.contrary:
            questions.append("Contrary evidence exists. Narrow the scope or state the exception.")
        if kind == "agent" and not exact and set(finding.tools) - READ_ONLY_TOOLS:
            questions.append(f"It asks for {', '.join(sorted(set(finding.tools) - READ_ONLY_TOOLS))}. "
                             "Tool access needs its own permissions review.")
        if kind == "requirement" and context.traditional:
            questions.append("This Team format has no requirement resource. Ask the Team owner for a required rule instead.")
    questions += [*_fit(finding, context), *finding.notes]
    if conflicts:
        action = ASK

    target = None
    if action != REUSE:
        # An update stays in the file that already holds the resource.
        target = (exact.file if exact and action == UPDATE else None) or destination(finding, kind, layer, context)
        if "destination" in correction:
            target = check_destination(correction["destination"], target, finding, kind, layer, context)
    owner = (correction.get("owner") or (exact.owner if exact and action in (UPDATE, REUSE) else None)
             or (finding.authority["owner"] if finding.authority and finding.authority["scope"] == layer else None)
             or finding.owner or _OWNERS[layer])
    delegates = context.delegates.get(target or "", ()) if layer == TEAM else ()
    if action == REUSE:
        inheritance = exact.category
    elif _documented(finding) and layer == finding.authority["scope"] != PROJECT and kind in ("rule", "requirement"):
        inheritance = "mandatory"
        reasons.append("A documented obligation can be mandatory once its owner confirms it")
    else:
        inheritance = "additive" if kind in ("knowledge", "decision", "rule", "requirement") else "default"

    if conflicts:
        status = BLOCKED
    elif action != REUSE and layer not in context.connected and not (kind == "command" and context.traditional):
        status = DEFERRED
        reasons.append(f"No {layer.capitalize()} layer is connected. Keep the recommendation. No repository is created")
    else:
        status = REVIEW if questions else READY
    return Recommendation(
        finding, kind, layer, action, owner, ", ".join(delegates) or owner, target, inheritance, status,
        tuple(others), exact, leads, tuple(dict.fromkeys(reasons)), tuple(dict.fromkeys(questions)), tuple(conflicts))


def inputs(result: Recommendation) -> str:
    """What a saved choice depends on. Wording and new commits with the same files do not count."""
    finding = result.finding
    closest = [[r.key, r.layer, r.state, r.category, r.scope, list(r.paths), list(r.command), r.enabled, sorted(r.tools), sorted(r.digests)]
               for r in ((result.closest,) if result.closest else ()) + result.leads]
    evidence = [
        finding.title, finding.observation, sorted(finding.forms), finding.target, list(finding.command), finding.enabled,
        sorted(finding.tools), finding.content, finding.platform, sorted(finding.paths), sorted(finding.apps),
        [[e.kind, e.path, e.digest, e.lines, e.verified] for e in finding.evidence], sorted(finding.contrary),
        dict(finding.authority or {}), finding.owner, sorted(finding.references), sorted(finding.disputed), finding.notes,
        result.kind, result.layer, result.action, result.status == DEFERRED, closest,
        [[c.first, c.second, c.reason] for c in result.conflicts]]
    if finding.dependency_fingerprint:
        evidence.append(finding.dependency_fingerprint)
    return digest(evidence)


# ------------------------------------------------------------ all findings


def _together(first: Recommendation, second: Recommendation) -> bool:
    """Whether both changes would define the same resource in the same place."""
    a, b = first.finding, second.finding
    if a.target != b.target:
        return False
    if a.platform and b.platform and a.platform != b.platform and "general" not in (a.platform, b.platform):
        return False
    return first.layer != PROJECT or second.layer != PROJECT or bool(
        {app.lower() for app in a.apps} & {app.lower() for app in b.apps})


def _silent(result: Recommendation) -> bool:
    """A finding that only names a resource proposes no value, so it cannot disagree with another finding."""
    return result.kind not in ("command", "requirement") and not result.finding.content and not result.finding.tools


def combine(results: Iterable[Recommendation], context: Context, declined: Iterable[str] = ()) -> list[Recommendation]:
    """Compare findings with each other. Only the findings that depend on a conflict are blocked."""
    results, declined = list(results), frozenset(declined)
    approved = {r.key for r in context.resources if r.state == INHERITED}
    active = [r for r in results if r.finding.key not in declined]
    conflicts = {r.finding.key: list(r.conflicts) for r in active}
    duplicates = {}
    targeted = [r for r in active if r.finding.target and r.status != POLICY]
    for index, first in enumerate(targeted):
        for second in targeted[index + 1:]:
            if not _together(first, second) or _silent(first) != _silent(second):
                continue
            a, b = sorted((first.finding, second.finding), key=lambda f: f.key)
            if (_value(first.kind, a), body_digest(a.content)) == (_value(first.kind, b), body_digest(b.content)):
                # The same text for other apps is a different scope, not a duplicate.
                if {app.lower() for app in a.apps} == {app.lower() for app in b.apps}:
                    duplicates.setdefault(b.key, a.key)
                continue
            clash = Conflict(a.source, b.source, f"two findings propose different values for {a.target}")
            conflicts[a.key].append(clash)
            conflicts[b.key].append(clash)

    index_by_name: dict[str, set[str]] = {}
    for result in active:
        for name in {result.finding.key, result.finding.target} - {None}:
            index_by_name.setdefault(name, set()).add(result.finding.key)

    def providers(reference: str) -> set[str]:
        return index_by_name.get(reference, set())

    blocked = {key: {key} for key, found in conflicts.items() if found}
    changed = True
    while changed:
        changed = False
        for result in active:
            key = result.finding.key
            causes = {cause for reference in result.finding.references for provider in providers(reference) - {key}
                      for cause in blocked.get(provider, ())} - {key}
            if causes - blocked.get(key, set()):
                blocked[key] = blocked.get(key, set()) | causes
                changed = True
    final = []
    for result in results:
        key = result.finding.key
        missing = [name for name in result.finding.references if name not in approved and not providers(name)]
        if missing:
            result = replace(result, status=REVIEW if result.status == READY else result.status, questions=(
                *result.questions, f"Nothing provides {', '.join(missing)}. Add it first or remove the reference."))
        if key in declined:
            final.append(result)
        elif key in blocked:
            final.append(replace(result, status=BLOCKED, conflicts=tuple(conflicts[key]), blocked_by=tuple(sorted(blocked[key] - {key}))))
        elif key in duplicates:
            final.append(replace(result, status=DUPLICATE, reasons=(f"Finding {duplicates[key]} already proposes this",)))
        else:
            final.append(result)
    return final
