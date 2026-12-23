"""Render one frozen configuration into checkout-local host files."""

from __future__ import annotations

import base64
import fcntl
import hashlib
import os
import re
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from tugboat import agentdefs, aitools, apprepo, codexhooks, configlock, formats, frontmatter
from tugboat import hostfiles, observed, permissions, promptcontracts, reviewplan, settingsmerge, syncgate, team_repo
from tugboat import teamcopy
from tugboat.errors import DataError
from tugboat.layers import Role
from tugboat.strict_json import canonical_json, parse_json, pretty_json, read_json_file
from tugboat.validate import require_object, validate_repo_ref

REVIEW_LIMIT = "Layered installations do not support signed review runs or automatic task checkpoints."
MANIFEST = f"{apprepo.LOCAL_FOLDER}/{hostfiles.MANIFEST_FILE}"
SETTINGS = settingsmerge.SETTINGS_FILE
RULES = settingsmerge.RULES_RECORD
PROJECT_PROFILE = apprepo.PROJECT + "/profile.json"
INPUT_FILES = (apprepo.CONFIG, apprepo.LOCK, PROJECT_PROFILE)


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class Plan:
    files: dict[str, bytes]
    compiled: permissions.Compiled
    hosts: tuple[str, ...]
    gaps: tuple[str, ...]
    revision: str
    scope: dict | None

    def manifest(self) -> dict:
        return {"schema": hostfiles.MANIFEST_SCHEMA, "lock": self.revision,
                "hosts": list(self.hosts),
                "files": {name: digest(data) for name, data in self.files.items()}}


def _controls(result):
    platform = result.document["platform"]
    allowed = set(observed.SURFACES)
    protected = []
    gaps = []
    registers = {}
    for role, files in result.policies.items():
        for name, data in files.items():
            if name == aitools.FILE:
                register = aitools.Register(formats.validate_ai_tools(parse_json(data.decode())))
                allowed = {host for host in allowed if not register.excludes(host)}
                registers[f"{role}/{name}"] = register
                if register.entries and (register.entries["models"] or register.entries["mcp_servers"]):
                    gaps.append(f"{role}: host model and MCP approvals require separate checks.")
            elif name == reviewplan.FILE:
                reviewplan.validate(parse_json(data.decode()))
            elif name == permissions.SOURCE:
                for entry in formats.validate_protected_paths(parse_json(data.decode()))["paths"]:
                    if entry["platform"] in ("any", platform):
                        protected.append(permissions.Protected(entry["pattern"], entry["reason"], permissions.TEAM))
            else:
                gaps.append(f"{role}/{name}: no native control. Check this policy separately.")
    allowed = {host for host in allowed
               if aitools.eligibility(registers, host, shared=bool(result.document["sources"])).allowed}
    for host in observed.SURFACES:
        if host not in allowed:
            gaps.append(f"{host}: no tool approval. Do not use this host.")
    return tuple(host for host in observed.SURFACES if host in allowed), protected, gaps


def _render(result):
    from tugboat.guidance import ROUTE

    lines = ["# Tugboat", "Use the following resolved guidance. It grants no permissions.", ROUTE]
    agents = []
    skills = {}
    adopted = {d.item.id for d in result.snapshot.effective if d.item.kind == "rule" and d.item.status == "adopted"}
    for definition in result.snapshot.effective:
        item = definition.item
        core = definition.role == Role.CORE
        if item.kind == "requirement":
            lines.append(f"- {item.id} ({item.category}): {'required' if item.enabled else 'disabled'}")
        elif item.kind == "command":
            lines.append(f"- {item.id} command ({item.category}): {canonical_json(item.command)}")
        elif item.kind == "rule" and item.status == "adopted":
            body = item.content if core else parse_json(item.content)[1]
            lines.extend([f"## {item.id} ({item.mode}, {item.category})", body])
        elif item.kind == "agent":
            fields, body = (team_repo.read_markdown(promptcontracts.ROOT / item.source) if core
                            else parse_json(item.content))
            agent = formats.validate_agent(fields, body)
            rules = [rule for rule in agent["rules"] if rule in adopted]
            if rules:
                body += "\n\nRead the applicable rules in .claude/rules/tugboat.md: " + ", ".join(rules)
            agents.append(agentdefs.Agent(item.id, agent["description"], tuple(agent["tools"]), (), body))
        elif item.kind == "skill":
            assets = {}
            if core or item.requires_adopted:
                assets = hostfiles._packaged_files(promptcontracts.ROOT / "skills" / item.id)
            if not core:
                fields, body = parse_json(item.content)
                override = promptcontracts.override(fields, body, adopted=adopted)
                assets["SKILL.md"] = override or frontmatter.render(formats.validate_skill_header(fields), body).encode()
            for name, content in assets.items():
                skills[f"{hostfiles.SKILLS_FOLDER}/{item.id}/{name}"] = content
    return lines, agents, skills


def plan(repo: Path, result: configlock.Result) -> Plan:
    hosts, protected, gaps = _controls(result)
    lines, agents, skills = _render(result)
    if not hosts:
        raise DataError("No approved host for these layers. Check the shared AI tool registers.")
    lines.append("Approved host scope: " + ", ".join(hosts))
    lines.extend(f"- Protected path {p.pattern}: {p.reason}" for p in protected)
    files = {hostfiles.RULES_FILE: ("\n".join(lines) + "\n").encode()}
    if any(host != observed.CODEX for host in hosts):
        files.update(skills)
        files.update({agent.target: agent.installed_text().encode() for agent in agents})
        gaps.append("Claude Code and both Copilot hosts share .claude files. Local hook trust is separate.")
    if observed.CODEX in hosts:
        files.update({path.replace(hostfiles.SKILLS_FOLDER, hostfiles.CODEX_SKILLS, 1): data
                      for path, data in skills.items()})
        files.update({f"{hostfiles.CODEX_AGENTS}/{agent.name}.toml": agent.codex_text().encode() for agent in agents})
        if not codexhooks.full(repo):
            gaps.append("Codex needs trusted full hooks for command checks. Run tug codex install --full.")
        gaps.append("Codex agent tool lists are guidance. Reviewer sandboxes are read-only.")
    for path in (apprepo.CONFIG, apprepo.LOCK, apprepo.PROJECT + "/**"):
        protected.append(permissions.Protected(path, "Review configuration changes separately.", permissions.OWN))
    protected.append(permissions.Protected(codexhooks.FILE, permissions.SETTINGS_REASON, permissions.OWN))
    gaps.append(REVIEW_LIMIT)
    compiled = permissions.compile_entries(repo, result.document["platform"], sorted(files), SETTINGS,
                                           protected, None)
    if observed.CLAUDE in hosts and (settingsmerge.read_settings(repo) or {}).get("disableAllHooks") is True:
        gaps.append(f"Claude Code hooks are disabled by disableAllHooks in {SETTINGS}. "
                    "Session guidance and tool checks will not run. Review your local settings.")
    if observed.CLAUDE in hosts and permissions.claude_ask_rules(repo, compiled) is None:
        gaps.append("Claude Code cannot represent this checkout path in Edit rules. Check hooks separately.")
    if observed.COPILOT_CLI in hosts or observed.COPILOT_VSCODE in hosts:
        gaps.append("Copilot requires trusted hooks for path checks. Claude Code Edit rules do not apply.")
    scope = {k: result.document[k] for k in ("repo", "platform")} if result.document["sources"] else None
    return Plan(files, compiled, hosts, tuple(gaps), digest(canonical_json(result.document).encode()), scope)


def _replace(path: Path, data: bytes, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fchmod(stream.fileno(), mode)
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def _journal(repo: Path) -> Path:
    # The per-worktree Git directory is independent of the branch and its tracked files.
    return apprepo.worktree_git(repo) / "tugboat-rollback.json"


def _previous_bytes(record: dict) -> bytes | None:
    if record["before"] is None:
        return None
    try:
        return base64.b64decode(record["before"], validate=True)
    except (TypeError, ValueError) as error:
        raise DataError("Damaged installation journal. Restore the recovery record before resuming.") from error


def _read_records(journal: Path) -> dict:
    try:
        records = dict(require_object(parse_json(journal.read_text(encoding="utf-8")), "installation journal"))
    except (DataError, UnicodeError) as error:
        raise DataError("Damaged installation journal. Restore the recovery record before resuming.") from error
    if not records or any(not isinstance(entry, dict) or not {"before", "after", "mode"} <= entry.keys()
                          for entry in records.values()):
        raise DataError("Incomplete installation journal. Restore the recovery record before resuming.")
    for entry in records.values():
        mode, after = entry["mode"], entry["after"]
        if (type(mode) is not int or not 0 <= mode <= 0o777
                or (after is not None and (not isinstance(after, str) or not re.fullmatch("[0-9a-f]{64}", after)))):
            raise DataError("Damaged installation journal. Restore the recovery record before resuming.")
    return records


def migration_records(backup: Path) -> dict:
    """Validate the migration without requiring the checkout to remain unchanged since migration."""
    records = _read_records(backup)
    saved = require_object(records.get(apprepo.LOCK), "migration lock")
    scope = require_object(saved.get("scope"), "migration scope")
    platform = scope.get("platform")
    if (saved["before"] is not None or not saved["after"] or not records.get(MANIFEST, {}).get("after")
            or not isinstance(platform, str) or platform not in formats.PLATFORMS):
        raise DataError("Invalid migration lock or scope.")
    validate_repo_ref(scope.get("repo"), "migration repository")
    for record in records.values():
        _previous_bytes(record)
    return records


def project_resource(repo: Path, name: str) -> bool:
    """Only single-resource destinations generated by layer project, including during rollback."""
    if not re.fullmatch(re.escape(apprepo.PROJECT) + r"/(?:(?:rules|decisions|knowledge|agents)/[A-Za-z0-9][A-Za-z0-9_.-]*\.md"
                        r"|skills/[a-z0-9][a-z0-9_.-]*/SKILL\.md)", name):
        return False
    path = repo / name
    while path != repo:
        if path.is_symlink():
            raise DataError(f"Unsafe Project resource path: {name}")
        path = path.parent
    return True


def _recover(repo: Path, journal: Path, *, preview: bool = False) -> None:
    """Undo only our writes. A second interruption can resume the same rollback."""
    if not journal.exists():
        return
    records = _read_records(journal)
    names = [name for name in records if name not in ("@exclude", "@scope") and name not in INPUT_FILES
             and not project_resource(repo, name)]
    if apprepo.local_folder(repo).is_symlink() or hostfiles._tracked(repo, names):
        raise DataError("Cannot restore the interrupted installation over tracked or linked files.")
    exclude = apprepo._exclude_file(repo)
    restore = []
    for name, record in records.items():
        if name == "@scope":
            path = apprepo.enrollment(repo)
        elif name == "@exclude":
            path = exclude
        else:
            if name == PROJECT_PROFILE and (repo / apprepo.PROJECT).is_symlink():
                raise DataError("Unsafe Project folder during recovery.")
            if (name not in (MANIFEST, RULES, permissions.COMPILED, *INPUT_FILES)
                    and not project_resource(repo, name) and not hostfiles.safe_target(repo, name)):
                raise DataError(f"Unsafe recovery path {name}. Check the interrupted installation.")
            path = repo / name
        if path.is_symlink():
            raise DataError(f"Cannot restore {name} over a symbolic link.")
        prior = _previous_bytes(record)
        current = path.read_bytes() if path.exists() else None
        if current == prior:
            continue
        if (digest(current) if current is not None else None) != record["after"]:
            if name == "@exclude":
                # Another worktree may have updated its block. The next sync merges ours.
                continue
            raise DataError(f"{name} changed after interrupted sync. Back up your edits before recovery.")
        restore.append((path, prior, record["mode"]))
    if preview:
        return
    for path, prior, mode in reversed(restore):
        if prior is None:
            path.unlink()
            if path not in (exclude, apprepo.enrollment(repo)):
                hostfiles._prune_empty(path.parent, repo)
        else:
            _replace(path, prior, mode)
    journal.unlink()


def _apply(repo: Path, wanted: Plan, journal: Path, *, inputs: dict[str, bytes] | None = None,
           backup: Path | None = None, preview: bool = False,
           inspect_changes: Callable[[dict, dict[str, Path]], None] | None = None) -> int:
    old = hostfiles.read_manifest(repo)
    names = sorted(old.keys() | wanted.files.keys())
    targets = [*names, permissions.COMPILED, SETTINGS, RULES, MANIFEST]
    if any(not hostfiles.safe_target(repo, name) or name == SETTINGS for name in names):
        raise DataError("Unsafe managed host path. No files changed.")
    if not hostfiles.safe_target(repo, SETTINGS) or any((repo / name).is_symlink() for name in targets):
        raise DataError("Unsafe settings or state path. No files changed.")
    tracked = hostfiles._tracked(repo, targets)
    if tracked:
        raise DataError(f"Git tracks {sorted(tracked)[0]}. Leave tracked files intact and resolve the collision.")
    if inputs:
        if any((name not in INPUT_FILES and not project_resource(repo, name))
               or (repo / name).is_symlink() for name in inputs):
            raise DataError("Unsafe application input.")
        targets = [*inputs, *targets]
    before = {}
    for name in targets:
        path = repo / name
        if path.exists():
            if name == MANIFEST and not old:
                raise DataError(f"Cannot verify ownership of {name}. Check the previous installation.")
            if name == permissions.COMPILED and permissions.read_compiled(repo) is None:
                raise DataError(f"Cannot verify ownership of {name}. Check the previous installation.")
            raw = path.read_bytes()
            if name in names and old.get(name) != digest(raw):
                raise DataError(f"{name} is unmanaged or edited. Move it before syncing.")
            before[path] = (raw, path.stat().st_mode & 0o777)
    desired = {**wanted.files, **(inputs or {})}
    settings = require_object(read_json_file(repo / SETTINGS), SETTINGS) if repo / SETTINGS in before else {}
    specs = hostfiles.HOOKS if any(host != observed.CODEX for host in wanted.hosts) else []
    merged = settingsmerge.merged_settings(dict(settings), specs, hostfiles.resolve_tug_command())
    ask = permissions.claude_ask_rules(repo, wanted.compiled) if observed.CLAUDE in wanted.hosts else []
    previous_rules = settingsmerge.read_owned_rules(repo)
    if repo / RULES in before and not previous_rules:
        raise DataError(f"Cannot verify ownership of {RULES}. Check the previous installation.")
    if ask or previous_rules:
        merged, owned = settingsmerge.with_ask_rules(merged, ask or [], previous_rules)
        if owned:
            desired[RULES] = pretty_json({"schema": settingsmerge.RULES_SCHEMA, "ask": owned}).encode()
    if merged != settings:
        desired[SETTINGS] = pretty_json(merged).encode()
    desired[permissions.COMPILED] = permissions.compiled_text(wanted.compiled).encode()
    desired[MANIFEST] = pretty_json(wanted.manifest()).encode()
    exclude = apprepo._exclude_file(repo)
    if exclude.is_symlink():
        raise DataError("The local Git exclude file is a symbolic link.")
    if exclude.exists():
        before[exclude] = (exclude.read_bytes(), exclude.stat().st_mode & 0o777)
    patterns = [*apprepo.LOCAL_EXCLUDES, *("/" + name for name in sorted(wanted.files))]
    if specs:
        patterns.append("/" + SETTINGS)
    original = before.get(exclude, (b"", 0))[0].decode()
    desired["@exclude"] = apprepo.render_excludes(repo, original, patterns).encode()
    changes = {}
    records = {}
    scope = apprepo.enrollment(repo)
    if scope.is_symlink():
        raise DataError("Unsafe enrollment record.")
    if scope.exists():
        before[scope] = (scope.read_bytes(), 0o600)
    if wanted.scope:
        desired["@scope"] = pretty_json(wanted.scope).encode()
    admin = {"@exclude": exclude, "@scope": scope}
    for name in [*admin, *targets]:
        if name == SETTINGS and name not in desired:
            continue
        path = admin.get(name, repo / name)
        content = desired.get(name)
        previous, mode = before.get(path, (None, 0o600))
        if previous == content:
            continue
        changes[path] = (content, 0o444 if name in wanted.files else mode)
        records[name] = {"before": base64.b64encode(previous).decode() if previous is not None else None,
                         "after": digest(content) if content is not None else None, "mode": mode}
    if backup:
        records[apprepo.LOCK]["scope"] = wanted.scope
    if inspect_changes:
        inspect_changes(records, admin)
    if preview or not changes:
        if not preview:
            syncgate.finish(repo)
        return len(changes)
    # Publish the recovery record first and the installation manifest last.
    _replace(journal, canonical_json(records).encode(), 0o600)
    try:
        for path, (content, mode) in changes.items():
            if content is None:
                path.unlink()
            else:
                _replace(path, content, mode)
        if inputs:
            # Recheck the real checkout before committing the transaction. Project files or
            # the independent trust policy may have changed while the preview was open.
            configlock.run(repo, "frozen", say=lambda _: None)
        if backup:
            journal.rename(backup)
        else:
            journal.unlink()
    except BaseException:
        _recover(repo, journal)
        raise
    syncgate.finish(repo)
    return len(changes)


def _refuse_over_team(repo: Path) -> None:
    """Migration and layered setup always write the configuration. A lock without it replaces a Team by mistake."""
    if teamcopy.read_state(repo) and not os.path.lexists(repo / apprepo.CONFIG):
        raise DataError(f"This checkout has a Team installation, and {apprepo.LOCK} has no {apprepo.CONFIG}. "
                        "Syncing would remove the Team's protections, so nothing was changed. "
                        f"Delete {apprepo.LOCK} to keep the Team setup.")


def sync(repo: Path, *, online: bool, surface: str | None = None) -> str:
    _refuse_over_team(repo)  # Before anything is recorded, so that a refusal leaves no trace.
    try:
        return _sync(repo, online=online, surface=surface)
    except (DataError, OSError) as error:
        syncgate.fail(repo, str(error))
        raise


def _sync(repo: Path, *, online: bool, surface: str | None = None) -> str:
    # The Git exclude file is shared by worktrees. Snapshot files belong to one checkout.
    common = apprepo.trust_file(repo).parent
    with (common / "tugboat-install.lock").open("a") as mutex:
        fcntl.flock(mutex, fcntl.LOCK_EX)
        syncgate.begin(repo, apprepo.CONFIG + " and " + apprepo.LOCK)
        journal = _journal(repo)
        _recover(repo, journal)
        result = configlock.run(repo, "frozen", online=online, say=lambda _: None)
        wanted = plan(repo, result)
        if surface and surface not in wanted.hosts:
            raise DataError(f"{surface} is outside the approved host scope.")
        changed = _apply(repo, wanted, journal)
    from tugboat import guideaccess
    access = [guideaccess.describe(guideaccess.layer_access(repo, result, host), host) for host in wanted.hosts]
    return "\n".join([result.report, f"Installed {wanted.revision}. Changed {changed} files.", *wanted.gaps, *access])


_RESUME = "To restore local tool files and hooks from the lock, run tug init --resume."


def active(repo: Path, surface: str | None = None):
    if _journal(repo).exists():
        raise DataError(f"Incomplete installation. {_RESUME}")
    result = configlock.run(repo, "frozen", say=lambda _: None)
    wanted = plan(repo, result)
    if surface and surface not in wanted.hosts:
        raise DataError(f"{surface} is outside the approved host scope.")
    manifest = repo / MANIFEST
    expected = wanted.manifest()
    if not manifest.is_file() or manifest.is_symlink() or read_json_file(manifest) != expected:
        raise DataError(f"No matching active installation. {_RESUME}")
    for name, expected_digest in expected["files"].items():
        path = repo / name
        if not hostfiles.safe_target(repo, name) or not path.is_file() or digest(path.read_bytes()) != expected_digest:
            raise DataError(f"{name} changed. {_RESUME}")
    if permissions.read_compiled(repo) != wanted.compiled:
        raise DataError(f"Protected paths changed. {_RESUME}")
    return result, wanted
