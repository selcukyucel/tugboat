"""Read only the local sources a maintainer selected for Bootstrap import."""

from __future__ import annotations

import hashlib
import os
import re
import stat
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from tugboat import bootstrap_source, hostfiles, observed
from tugboat.errors import DataError
from tugboat.strict_json import parse_json

MAX_BYTES = 64 * 1024
MAX_FILES = 80
MAX_ENTRIES = 4000
_HOST_DIRS = {".agents", ".claude", ".codex", ".github"}
_EXCLUDED = (bootstrap_source.SKIP - {"config", "configuration"}) | {
    "draft", "drafts", "_drafts", "local", "node_modules", ".git", ".tugboat",
}
_CONFIG = bootstrap_source.MANIFESTS | {
    "Makefile", "Gemfile", "Gemfile.lock", "Brewfile", "Dockerfile", "CMakeLists.txt",
    "requirements.txt", "gradle.properties", "settings.gradle", "settings.gradle.kts",
    "libs.versions.toml", "uv.lock", "pnpm-lock.yaml", "package-lock.json", "yarn.lock",
    "Package.resolved", "Podfile", "Podfile.lock", "go.sum", "Cargo.lock", ".gitlab-ci.yml",
    "azure-pipelines.yml", "Jenkinsfile", "dependabot.yml", "dependabot.yaml", "renovate.json",
    "renovate.json5", "verification-metadata.xml",
}
_PRIVATE = re.compile(r"(?im)^\s*(?:draft|private|confidential)\s*:\s*(?:true|yes)\b"
                      r"|^\s*(?:status|visibility|classification)\s*:\s*(?:draft|private|confidential|restricted)\b"
                      r"|^\s*#\s+(?:private|confidential|draft)\b")
_SCOPE_FIELD = re.compile(r"(?m)^(applyTo|paths):[^\S\n]*(.*)(?:\n((?:[ \t]*-[ \t]+[^\n]+\n?)*))?")
_TOOL_FIELD = re.compile(
    r"(?mi)^[ \t]*(?:tools|allowed[-_]tools|disallowedTools|disallowed[-_]tools)[ \t]*[:=][ \t]*"
    r"([^\n]*)((?:\n[ \t]*-[ \t]+[^\n]*)*)"
)
_TOOL_LIST = re.compile(r"""[\w \t\n,'".\[\]-]+""")
_ACCESS = re.compile(
    r"""(?im)^[ \t]*["']?(?:hooks|mcpServers|mcp[-_]servers|permissions|permissionMode|sandbox_mode|"""
    r"""approval_policy|network_access|skillHooks|disallowedTools|disallowed[-_]tools|tools\.[\w.]+)["']?[ \t]*[:=]"""
    r"|^[ \t]*\[{1,2}(?:mcp[-_]servers|permissions|hooks|tools)(?:\.|\])"
    r"|\b(?:bypassPermissions|danger-full-access|dangerously-skip-permissions|"
    r"dangerously-bypass-approvals-and-sandbox)\b"
    r"|\b(?:disable|bypass|skip|ignore|turn off)\s+(?:all\s+)?(?:hooks?|approvals?|permissions?|sandboxing)\b"
    r"|\b(?:allow|grant|enable)\s+(?:unrestricted |full )?(?:network access|shell access|write access)\b"
)
_LINKS = re.compile(r"!?\[[^\]\n]*\]\(<?([^\s)<>]+)>?[^)\n]*\)|^\[[^\]\n]+\]:\s*<?([^\s<>]+)>?", re.M)
_AT = re.compile(r"(?<![\w/`])@((?:[./~][^\s`<>]+)|(?:[\w-]+/[^\s`<>]+)|(?:[\w-]+\.[\w-]+))")
_SKILL_PATH = re.compile(r"`((?:references|assets|scripts)/[^`\n]+|[^/`\s]+\.(?:md|txt|html|sh|py))`")


@dataclass(frozen=True)
class Native:
    kind: str
    hosts: tuple[str, ...] = ()
    scope: str = ""
    scope_known: bool = True


@dataclass(frozen=True)
class Input:
    path: str
    text: str
    sha256: str
    native: Native
    external: bool = False


def native_type(path: str, text: str = "") -> Native:
    parts = PurePosixPath(path).parts
    name, parent = parts[-1], "/".join(parts[:-1])
    directory_scope = f"{parent}/**" if parent else "**"
    if name == "AGENTS.override.md":
        return Native("instruction", (observed.CODEX,), directory_scope)
    if name == "AGENTS.md":
        return Native("instruction", (observed.CODEX, observed.COPILOT_CLI, observed.COPILOT_VSCODE), directory_scope)
    if name == "CLAUDE.md":
        native_scope = "/".join(parts[:-2]) if len(parts) > 1 and parts[-2] == ".claude" else parent
        return Native("instruction", (observed.CLAUDE, observed.COPILOT_CLI),
                      f"{native_scope}/**" if native_scope else "**")
    if name == "copilot-instructions.md" and ".github" in parts[:-1]:
        folder = "/".join(parts[:-2])
        hosts = ((observed.COPILOT_CLI, observed.COPILOT_VSCODE) if not folder else (observed.COPILOT_CLI,))
        return Native("instruction", hosts, f"{folder}/**" if folder else "**")
    if name.endswith(".instructions.md") and ".github" in parts[:-1]:
        return _scoped(text, (observed.COPILOT_CLI, observed.COPILOT_VSCODE), required=True)
    if ".claude" in parts and "rules" in parts[:-1] and name.endswith(".md"):
        return _scoped(text, (observed.CLAUDE,))
    if name == "SKILL.md":
        hosts = {
            ".claude": (observed.CLAUDE, observed.COPILOT_CLI, observed.COPILOT_VSCODE),
            ".agents": (observed.CODEX, observed.COPILOT_CLI, observed.COPILOT_VSCODE),
            ".github": (observed.COPILOT_CLI, observed.COPILOT_VSCODE),
        }
        return Native("skill", next((hosts[p] for p in parts if p in hosts), ()))
    if "agents" in parts[:-1] and name.endswith((".md", ".toml")):
        hosts = {
            ".claude": (observed.CLAUDE, observed.COPILOT_CLI, observed.COPILOT_VSCODE),
            ".codex": (observed.CODEX,),
            ".github": (observed.COPILOT_CLI, observed.COPILOT_VSCODE),
        }
        return Native("agent", next((hosts[p] for p in parts if p in hosts), ()))
    if name == "CODEOWNERS":
        return Native("ownership")
    if ".github" in parts and "workflows" in parts and name.endswith((".yaml", ".yml")):
        return Native("configuration")
    if name in _CONFIG:
        return Native("configuration")
    if name.lower().startswith("adr-") or {part.lower() for part in parts[:-1]} & {"adr", "adrs", "decisions"}:
        return Native("decision")
    return Native("document")


def _patterns(match: re.Match[str]) -> list[str]:
    value = match[2].strip()
    if not value:
        return [line.strip().removeprefix("-").strip() for line in (match[3] or "").splitlines()]
    if value.startswith("[") and value.endswith("]"):
        return value[1:-1].split(",")
    if match[1] == "applyTo":
        return value.strip("'\"").split(",")
    return [value]


def _scoped(text: str, hosts: tuple[str, ...], *, required: bool = False) -> Native:
    header = text.split("\n---", 1)[0] if text.startswith("---\n") else ""
    match = _SCOPE_FIELD.search(header)
    if not match:
        return Native("instruction", hosts, "" if required else "**", not required)
    patterns = [p.strip().strip("'\"") for p in _patterns(match)]
    # Keep unfamiliar YAML and glob forms visible for manual review.
    known = bool(patterns) and all(re.fullmatch(r"[a-zA-Z0-9_./*?@ -]+", p)
                                    and not p.startswith("/") and ".." not in p.split("/") for p in patterns)
    return Native("instruction", hosts, ", ".join(patterns) if known else "", known)


def eligible(path: str, generated=()) -> bool:
    parts = path.split("/")
    return (len(path) <= 500 and all(p and p not in (".", "..") for p in parts)
            and not set(p.lower() for p in parts) & _EXCLUDED
            and all(not p.startswith(".") or p in _HOST_DIRS or p == ".gitlab-ci.yml" for p in parts)
            and path.isprintable() and not set(path) & set("\\*?<>|")
            and not bootstrap_source.SENSITIVE.search(path) and not bootstrap_source.sensitive(path)
            and not re.search(r"(?i)(^|[./_-])(?:draft|private|confidential|local)(?:[./_-]|$)", path)
            and path not in generated and path != hostfiles.RULES_FILE)


def display(path: str) -> str:
    return path if (path.isprintable() and "?" not in path and not bootstrap_source.sensitive(path)
                    and not bootstrap_source.SENSITIVE.search(path)) else "(restricted path)"


def _supported(path: str) -> bool:
    name = PurePosixPath(path).name
    return (name in _CONFIG or name == "CODEOWNERS" or name.lower().endswith((".md", ".txt"))
            or native_type(path).kind in {"agent", "configuration"}
            or ("skills" in PurePosixPath(path).parts and name.endswith(".html")))


@contextmanager
def _open(root: Path, parts: tuple[str, ...]):
    """Walk anchored descriptors. A renamed parent cannot redirect a read to a symlink."""
    directory = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(root, directory)
    try:
        for index, part in enumerate(parts):
            if index == len(parts) - 1:
                info = os.stat(part, dir_fd=fd, follow_symlinks=False)
                if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
                    raise OSError("not a regular file or directory")
            child = os.open(part, directory if index < len(parts) - 1 else flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _read(fd: int, limit: int = MAX_BYTES) -> tuple[str, str]:
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not info.st_mode & 0o444:
        raise DataError("unavailable or not a regular, unlinked file")
    if info.st_size > limit:
        raise DataError("file exceeds the import size limit")
    with os.fdopen(os.dup(fd), "rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise DataError("file exceeds the import size limit")
    try:
        text = raw.decode("utf-8-sig").replace("\r\n", "\n")
    except UnicodeDecodeError as error:
        raise DataError("unsupported text encoding") from error
    if (bootstrap_source.sensitive(text) or _PRIVATE.search(text)
            or any(not c.isprintable() and c not in "\n\t" for c in text)):
        raise DataError("sensitive, private or unsupported text")
    return text, hashlib.sha256(raw).hexdigest()


def review_text(path: Path) -> str:
    file = path.absolute()
    if ".." in file.parts:
        raise DataError("Use a proposal text path without parent components.")
    try:
        with _open(Path(file.anchor), file.parts[1:]) as fd:
            return _read(fd, 19_000)[0]
    except OSError as error:
        raise DataError("Choose a readable proposal text file without links.") from error


def generated_paths(repo: Path) -> set[str]:
    try:
        with _open(repo, (".tugboat", hostfiles.MANIFEST_FILE)) as fd:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return set()
            with os.fdopen(os.dup(fd), "rb") as stream:
                document = parse_json(stream.read(1024 * 1024).decode())
        if isinstance(document, dict) and document.get("schema") == hostfiles.MANIFEST_SCHEMA:
            files = document.get("files")
            if isinstance(files, dict):
                return set(files)
    except (DataError, OSError, UnicodeDecodeError):
        pass
    return set()


def eligible_evidence(repo: Path, path: str) -> bool:
    """Check only the additional native and document locations used by imports."""
    if not eligible(path, generated_paths(repo)) or not _supported(path):
        return False
    try:
        with _open(repo, tuple(path.split("/"))) as fd:
            _read(fd)
    except (DataError, OSError):
        return False
    return not bootstrap_source.ignored(repo, [path])


def collect(repo: Path, paths: list[str], exports: list[Path]) -> tuple[dict[str, Input], dict[str, str]]:
    sources, skipped, selected = {}, {}, {}
    generated = generated_paths(repo)
    remaining = MAX_ENTRIES

    def visit(root, parts, path, *, explicit=False, external=False):
        nonlocal remaining
        if remaining <= 0:
            raise DataError("Too many directory entries. Select narrower folders.")
        remaining -= 1
        if path in selected or path in skipped:
            return
        if path and not eligible(path, generated):
            skipped[display(path)] = "excluded path or Tugboat copy"
            return
        try:
            with _open(root, parts) as fd:
                if stat.S_ISDIR(os.fstat(fd).st_mode) and not external:
                    with os.scandir(fd) as entries:
                        names = []
                        for count, entry in enumerate(entries, 1):
                            child = "/".join(filter(None, (path, entry.name)))
                            if entry.is_dir(follow_symlinks=False) or _supported(child):
                                names.append(entry.name)
                            if count > remaining:
                                raise DataError("Too many directory entries. Select narrower folders.")
                    for name in sorted(names):
                        visit(root, (*parts, name), "/".join(filter(None, (path, name))))
                elif explicit or _supported(path):
                    if not _supported(path):
                        skipped[path] = "unsupported file type"
                        return
                    selected[path] = (root, parts, external)
        except DataError as error:
            if str(error).startswith("Too many"):
                raise
            skipped[display(path)] = str(error)
        except OSError:
            if explicit or _supported(path):
                skipped[display(path)] = "unavailable, inaccessible or linked"

    for name in sorted(set(paths)):
        parts = tuple(name.removeprefix("./").rstrip("/").split("/")) if name not in (".", "./") else ()
        if parts and (name.startswith("/") or any(p in ("", ".", "..") for p in parts)):
            raise DataError("Use a path relative to the application root without parent components.")
        visit(repo, parts, "/".join(parts), explicit=True)
    for export in sorted(set(exports)):
        path = export.absolute()
        if ".." in path.parts:
            raise DataError("Use an export path without parent components.")
        label = f"exports/{bootstrap_source.digest(str(path))[:12]}/{path.name}"
        if path.is_relative_to(repo) and not eligible(path.relative_to(repo).as_posix(), generated):
            skipped[display(label)] = "excluded export path"
        else:
            visit(Path(path.anchor), path.parts[1:], label, explicit=True, external=True)
    ignored = bootstrap_source.ignored(repo, [path for path, (_, _, external) in selected.items() if not external])
    for path, (root, parts, external) in sorted(selected.items()):
        if path in ignored:
            skipped[path] = "ignored checkout path"
            continue
        try:
            with _open(root, parts) as fd:
                text, sha = _read(fd)
            kind = Native("document") if external else native_type(path, text)
            sources[path] = Input(path, text, sha, kind, external)
        except (DataError, OSError) as error:
            skipped[path] = str(error) if isinstance(error, DataError) else "unavailable, inaccessible or linked"
        if len(sources) > MAX_FILES:
            raise DataError("Too many readable sources. Select narrower folders.")
    return sources, skipped


def references(item: Input) -> set[str]:
    refs = {first or second for first, second in _LINKS.findall(item.text)}
    if item.native.kind == "skill":
        refs.update(_SKILL_PATH.findall(item.text))
    if item.native.kind == "instruction":
        refs.update(_AT.findall(item.text))
    return {ref.split("#", 1)[0] for ref in refs if not ref.startswith("#")}


def tools(item: Input) -> tuple[str, ...]:
    names = set()
    for inline, block in _TOOL_FIELD.findall(item.text):
        declaration = inline + block
        listing = re.findall(r"[\w.-]+", declaration)
        if not listing or not _TOOL_LIST.fullmatch(declaration):
            names.add("")  # Keep an empty or unsupported declaration visible for access review.
        names.update(part for part in listing if part != "-")
    return tuple(sorted(names))


def access(text: str) -> bool:
    return bool(_ACCESS.search(text))
