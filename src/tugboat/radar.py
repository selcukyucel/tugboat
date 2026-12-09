"""The tech radar: which libraries the team adopts, trials, assesses, or holds (REQ-G34M-28, B5).

The radar is `radar/radar.json` in the team repo, an optional file:

    {"schema": "tug.radar/1",
     "entries": [{"name": "Alamofire", "ecosystem": "swiftpm", "ring": "adopt",
                  "platform": "ios", "reason": "Our HTTP client."}]}

- `ecosystem` says how the name is read: `swiftpm` (the package identity, or
  its repository URL), `cocoapods` (the pod name, without a subspec), or
  `maven` (`group:artifact`, or `group:*` for every artifact of a group).
- `ring` is `adopt`, `trial`, `assess`, or `hold`.
- `platform` is `any`, `ios`, `android`, or `general`.

Tugboat reads the dependencies a change adds from the lock and build files:
`Package.resolved`, `Podfile.lock`, `*.gradle`, `*.gradle.kts`, and
`libs.versions.toml`. A dependency on `hold` is an advisory finding in the
code analysis. A dependency on `assess`, or not on the radar, is reported,
and is not a finding. Nothing is blocked: the developer decides.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any, NamedTuple

from tugboat.errors import DataError
from tugboat.gitrun import GitError, git
from tugboat.validate import require_choice, require_exact_fields, require_list, require_object, require_text, require_unique

FILE = "radar/radar.json"
SCHEMA = "tug.radar/1"
ECOSYSTEMS = frozenset({"swiftpm", "cocoapods", "maven"})
RINGS = ("adopt", "trial", "assess", "hold")
PLATFORMS = frozenset({"any", "ios", "android", "general"})
MAX_FILE_BYTES = 1024 * 1024
_GRADLE_COORDINATE = re.compile(r"""["']([A-Za-z0-9_.\-]+):([A-Za-z0-9_.\-]+):([^"'\s$]+)["']""")
_TOML_MODULE = re.compile(r"""module\s*=\s*["']([A-Za-z0-9_.\-]+):([A-Za-z0-9_.\-]+)["']""")
_TOML_GROUP_NAME = re.compile(r"""group\s*=\s*["']([A-Za-z0-9_.\-]+)["']\s*,\s*name\s*=\s*["']([A-Za-z0-9_.\-]+)["']""")
_POD = re.compile(r"^  - ([^\s(/]+)(?:/[^\s(]+)? \(([^)]+)\):?$")


class Entry(NamedTuple):
    name: str
    ecosystem: str
    ring: str
    platform: str
    reason: str


class Dependency(NamedTuple):
    ecosystem: str
    name: str  # swiftpm: the identity in small letters; cocoapods: the pod; maven: group:artifact
    version: str | None
    path: str  # the file it was read from
    location: str | None = None  # swiftpm: the repository URL


class Placed(NamedTuple):
    dependency: Dependency
    entry: Entry | None  # None when the radar does not name it


# ------------------------------------------------------------------ the file


def validate(data: object) -> list[Entry]:
    document = require_object(data, "tech radar")
    require_exact_fields(document, required=frozenset({"schema", "entries"}), label="tech radar")
    if document["schema"] != SCHEMA:
        raise DataError(f'tech radar must have "schema": "{SCHEMA}" (found {document["schema"]!r})')
    entries = []
    for index, raw in enumerate(require_list(document["entries"], "tech radar entries", maximum=1000)):
        label = f"tech radar entries[{index}]"
        item = require_object(raw, label)
        require_exact_fields(item, required=frozenset({"name", "ecosystem", "ring", "platform", "reason"}), label=label)
        entries.append(Entry(
            require_text(item["name"], f"{label} name", 200),
            require_choice(item["ecosystem"], f"{label} ecosystem", ECOSYSTEMS),
            require_choice(item["ring"], f"{label} ring", frozenset(RINGS)),
            require_choice(item["platform"], f"{label} platform", PLATFORMS),
            require_text(item["reason"], f"{label} reason", 300),
        ))
    require_unique([f"{entry.ecosystem} {entry.name.lower()} {entry.platform}" for entry in entries], "tech radar entries")
    return entries


def load(repo: Path) -> tuple[list[Entry] | None, str | None]:
    """The radar from the app repo's copy of the team repo. Returns (the entries, why they cannot be used). (None, None) when there is none."""
    from tugboat import teamcopy
    from tugboat.strict_json import read_json_file

    path = teamcopy.copy_path(repo) / FILE
    if path.is_symlink() or not path.is_file():
        return None, None
    try:
        return validate(read_json_file(path)), None
    except DataError as error:
        return None, f"{FILE} cannot be used: {error}"


def for_platform(entries: list[Entry], platform: str | None) -> list[Entry]:
    return [entry for entry in entries if entry.platform == "any" or platform is None or entry.platform == platform]


# ----------------------------------------------------- what a revision uses


def _swiftpm(text: str, path: str) -> list[Dependency]:
    try:
        data = json.loads(text)
    except ValueError:
        return []
    pins = data.get("pins") if isinstance(data, dict) else None
    if pins is None and isinstance(data, dict) and isinstance(data.get("object"), dict):
        pins = data["object"].get("pins")  # version 1 of the file
    found = []
    for pin in pins or []:
        if not isinstance(pin, dict):
            continue
        name = pin.get("identity") or pin.get("package")
        location = pin.get("location") or pin.get("repositoryURL")
        state: dict[str, Any] = pin["state"] if isinstance(pin.get("state"), dict) else {}
        version = state.get("version")
        if isinstance(name, str) and name:
            found.append(Dependency("swiftpm", name.lower(), version if isinstance(version, str) else None, path,
                                    location if isinstance(location, str) else None))
    return found


def _cocoapods(text: str, path: str) -> list[Dependency]:
    found, inside = {}, False
    for line in text.splitlines():
        if line.rstrip() == "PODS:":
            inside = True
            continue
        if inside and line and not line.startswith(" "):
            break
        match = _POD.match(line) if inside else None
        if match:
            found.setdefault(match.group(1), Dependency("cocoapods", match.group(1), match.group(2), path))
    return list(found.values())


def _gradle(text: str, path: str) -> list[Dependency]:
    found = {}
    for match in _GRADLE_COORDINATE.finditer(text):
        name = f"{match.group(1)}:{match.group(2)}"
        found.setdefault(name, Dependency("maven", name, match.group(3), path))
    if path.endswith(".toml"):
        for pattern in (_TOML_MODULE, _TOML_GROUP_NAME):
            for match in pattern.finditer(text):
                name = f"{match.group(1)}:{match.group(2)}"
                found.setdefault(name, Dependency("maven", name, None, path))
    return list(found.values())


def _reader(path: str):  # noqa: ANN202
    base = path.rsplit("/", 1)[-1]
    if base == "Package.resolved":
        return _swiftpm
    if base == "Podfile.lock":
        return _cocoapods
    if base.endswith((".gradle", ".gradle.kts")) or base == "libs.versions.toml":
        return _gradle
    return None


def dependencies(repo: Path, revision: str) -> dict[tuple[str, str], Dependency]:
    """Every dependency the lock and build files of one revision name, by (ecosystem, name)."""
    found: dict[tuple[str, str], Dependency] = {}
    for path in git("ls-tree", "-r", "--name-only", revision, cwd=repo).splitlines():
        reader = _reader(path)
        if reader is None:
            continue
        try:
            text = git("show", f"{revision}:{path}", cwd=repo)
        except GitError:
            continue
        if len(text) > MAX_FILE_BYTES:
            continue
        for dependency in reader(text, path):
            found.setdefault((dependency.ecosystem, dependency.name), dependency)
    return found


def added(repo: Path, base: str, head: str = "HEAD") -> list[Dependency]:
    """The dependencies that the head names and the base does not."""
    before = dependencies(repo, base)
    return [dependency for key, dependency in sorted(dependencies(repo, head).items()) if key not in before]


# ------------------------------------------------------------------ placing


def _matches(entry: Entry, dependency: Dependency) -> bool:
    if entry.ecosystem != dependency.ecosystem:
        return False
    name = entry.name.strip()
    if dependency.ecosystem == "maven":
        if name.endswith(":*"):
            return dependency.name.split(":", 1)[0] == name[:-2]
        return dependency.name == name
    if dependency.ecosystem == "swiftpm":
        lowered = name.lower().removesuffix(".git").rstrip("/")
        location = (dependency.location or "").lower().removesuffix(".git").rstrip("/")
        return lowered == dependency.name or (lowered.count("/") > 0 and location.endswith(lowered)) or location.rsplit("/", 1)[-1] == lowered
    return name.lower() == dependency.name.lower()


def place(entries: list[Entry], dependencies_added: list[Dependency]) -> list[Placed]:
    return [Placed(dependency, next((entry for entry in entries if _matches(entry, dependency)), None)) for dependency in dependencies_added]


def findings(placed: list[Placed]) -> list[dict[str, Any]]:
    """The analysis findings: one for each added dependency that the radar holds."""
    return [
        {
            "severity": "medium",
            "title": f"{item.dependency.name} is on hold on the team's tech radar"[:200],
            "detail": f"The change adds {item.dependency.name} in {item.dependency.path}. The radar says: {item.entry.reason} "
                      f"Choose another library, or propose a change to {FILE} in the team repo.",
            "path": item.dependency.path,
            "line": None,
            "rule": None,
        }
        for item in placed
        if item.entry is not None and item.entry.ring == "hold"
    ]


def describe(placed: list[Placed], entries: list[Entry] | None) -> list[str]:
    """The added dependencies as a developer reads them."""
    if not placed:
        return ["No dependency is added."]
    lines = []
    for item in placed:
        what = f"{item.dependency.name}{f' {item.dependency.version}' if item.dependency.version else ''} ({item.dependency.ecosystem}, in {item.dependency.path})"
        if item.entry is None:
            lines.append(f"- {what}: not on the team's tech radar. Propose it in {FILE} when the team should know it." if entries else f"- {what}")
        elif item.entry.ring == "hold":
            lines.append(f"- {what}: on hold. {item.entry.reason} This is a finding of the code analysis.")
        else:
            lines.append(f"- {what}: {item.entry.ring}. {item.entry.reason}")
    return lines


def render(entries: list[Entry] | None, problem: str | None, platform: str | None) -> str:
    """The part of the instruction file that hands the radar to the agent."""
    lines = ["## Tech radar", ""]
    if entries is None:
        lines.append(f"The team's tech radar cannot be used: {problem}." if problem else "The team repo has no tech radar.")
        return "\n".join(lines) + "\n"
    shown = for_platform(entries, platform)
    lines.append(f"Before you add a library, look it up on the team's tech radar, `{FILE}` in the copy of the team repo. `tug radar check` lists what a change adds.")
    lines.append("Prefer `adopt`. Use `trial` with care. Tell the developer before you add one on `assess`, or one the radar does not name. Do not add one on `hold`: the code analysis reports it.")
    for ring in ("hold", "assess"):
        names = [entry.name for entry in shown if entry.ring == ring]
        if names:
            lines.append(f"- {ring.capitalize()}: {', '.join(names[:50])}")
    return "\n".join(lines) + "\n"


def entries_by_ring(entries: list[Entry]) -> Mapping[str, list[Entry]]:
    return {ring: [entry for entry in entries if entry.ring == ring] for ring in RINGS}
