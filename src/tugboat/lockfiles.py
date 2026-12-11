"""Read resolved packages from local mobile lockfiles without running a build."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, NamedTuple

from tugboat import checksprofile
from tugboat.errors import DataError
from tugboat.strict_json import MAX_BYTES, parse_json

SCHEMA = "tug.dependency-inventory/1"
SKIP_FOLDERS = checksprofile.SKIPPED_FOLDERS | {".git", ".gradle", ".tugboat"}
LOCKFILE_NAMES = frozenset({"Package.resolved", "Podfile.lock", "gradle.lockfile", "buildscript-gradle.lockfile"})
_POD = re.compile(r"([^\s(]+) \(([^)]+)\)")
_GRADLE_PIN = re.compile(r"([^:\s]+):([^:\s]+):([^:\s]+)")


class Pin(NamedTuple):
    name: str
    version: str | None
    location: str | None = None  # for matching a Swift package on the tech radar
    revision: str | None = None
    branch: str | None = None
    configurations: tuple[str, ...] = ()


def swiftpm(text: str, *, strict: bool = False) -> list[Pin]:
    """Read the pins shared by the inventory and the tech radar."""
    data = parse_json(text) if strict else json.loads(text)
    if not isinstance(data, dict):
        raise DataError("expected a SwiftPM lockfile object")
    format_version = data.get("version")
    if strict and (type(format_version) is not int or format_version not in {1, 2, 3}):
        raise DataError("expected SwiftPM lockfile version 1, 2, or 3")
    legacy = format_version == 1 if strict else data.get("pins") is None
    body = data.get("object") if legacy else data
    if not isinstance(body, dict) or not isinstance(body.get("pins"), list):
        raise DataError("expected a SwiftPM pins array")
    pins = []
    for index, raw in enumerate(body["pins"], 1):
        if not isinstance(raw, dict):
            if strict:
                raise DataError(f"SwiftPM pin {index} must be an object")
            continue
        location = raw.get("location") or raw.get("repositoryURL")
        location = location if isinstance(location, str) else None
        name = raw.get("identity") or raw.get("package")
        if strict and format_version == 1 and not name and location:
            name = location.rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1].removesuffix(".git")
        state = raw.get("state")
        state = state if isinstance(state, dict) else {}
        version, revision, branch = (
            value if isinstance(value, str) else None for value in (state.get("version"), state.get("revision"), state.get("branch"))
        )
        if strict and (not isinstance(name, str) or not name.strip() or not (version or revision)):
            raise DataError(f"SwiftPM pin {index} must have a name and a version or revision")
        if isinstance(name, str) and name:
            pins.append(Pin(name.lower(), version, location, revision, branch))
    return pins


def cocoapods(text: str, *, strict: bool = False) -> list[Pin]:
    """Read the resolved PODS rows. Nested dependency requirements are not pins."""
    lines = iter(enumerate(text.splitlines(), 1))
    for _, line in lines:
        if line.rstrip() == "PODS: []":
            return []
        if line.rstrip() == "PODS:":
            break
    else:
        if strict:
            raise DataError("expected a CocoaPods PODS section")
        return []

    indentation = None
    pins = []
    for number, line in lines:
        row = line.strip()
        if not row or row.startswith("#"):
            continue
        if row == "[]" and indentation is None:
            return []
        depth = len(line) - len(line.lstrip(" "))
        if depth == 0 and not row.startswith("- "):
            break
        if indentation is None:
            indentation = depth
        if depth > indentation:
            continue
        spec = row[2:].removesuffix(":").strip() if row.startswith("- ") else ""
        if spec[:1] in {"'", '"'} and spec[-1:] == spec[:1]:
            spec = spec[1:-1]
        match = _POD.fullmatch(spec)
        if match:
            pins.append(Pin(match[1], match[2]))
        elif strict:
            raise DataError(f"expected a pod and its version on line {number}")
    if strict and not pins:
        raise DataError("expected a list of resolved pods or an empty PODS list")
    return pins


def gradle(text: str, *, configuration: str | None = None) -> list[Pin]:
    found: dict[tuple[str, str], set[str]] = {}
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        coordinate, separator, scopes = line.partition("=")
        if configuration is None and coordinate == "empty" and separator:
            continue
        match = _GRADLE_PIN.fullmatch(coordinate)
        if match is None:
            raise DataError(f"expected a Gradle group:artifact:version on line {number}")
        if configuration is None:
            configurations = [item.strip() for item in scopes.split(",")]
            if not separator or not all(configurations):
                raise DataError(f"expected Gradle configurations on line {number}")
        elif separator:
            raise DataError(f"expected a legacy Gradle lock entry on line {number}")
        else:
            configurations = [configuration]
        group, artifact, version = match.groups()
        found.setdefault((f"{group}:{artifact}", version), set()).update(configurations)
    return [Pin(name, version, configurations=tuple(sorted(scopes))) for (name, version), scopes in sorted(found.items())]


def _read(path: Path) -> str:
    with path.open("rb") as handle:
        raw = handle.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise DataError(f"lockfile exceeds {MAX_BYTES} bytes")
    # A file with an unresolved merge conflict cannot produce a complete inventory.
    text = raw.decode("utf-8-sig")
    if re.search(r"^<{7}(?: |$)", text, re.M):
        raise DataError("lockfile contains a merge conflict")
    return text


def inventory(repo: Path) -> dict[str, Any]:
    if not repo.is_dir():
        raise DataError(f"{repo} is not a folder")

    def unreadable(error: OSError) -> None:
        raise DataError(f"could not scan for lockfiles: {error}") from error

    lockfiles: list[str] = []
    dependencies: list[dict[str, Any]] = []
    for folder, directories, files in os.walk(repo, onerror=unreadable):
        directories[:] = sorted(name for name in directories if name not in SKIP_FOLDERS)
        directory = Path(folder)
        legacy_folder = directory.parts[-2:] == ("gradle", "dependency-locks")
        for name in sorted(files):
            legacy = legacy_folder and name.endswith(".lockfile")
            if name not in LOCKFILE_NAMES and not legacy:
                continue
            path = directory / name
            if path.is_symlink() or not path.is_file():
                continue
            relative = path.relative_to(repo).as_posix()
            try:
                data = _read(path)
                if name == "Package.resolved":
                    ecosystem, pins = "swiftpm", swiftpm(data, strict=True)
                elif name == "Podfile.lock":
                    ecosystem, pins = "cocoapods", cocoapods(data, strict=True)
                else:
                    ecosystem, pins = "maven", gradle(data, configuration=path.stem if legacy else None)
            except (DataError, OSError, UnicodeError) as error:
                raise DataError(f"{relative}: {error}") from error
            lockfiles.append(relative)
            for pin in pins:
                item: dict[str, Any] = {"ecosystem": ecosystem, "name": pin.name, "version": pin.version, "lockfile": relative}
                for field in ("revision", "branch", "configurations"):
                    if value := getattr(pin, field):
                        item[field] = value
                dependencies.append(item)
    dependencies.sort(key=lambda item: (item["lockfile"], item["name"], item["version"] or "", item.get("revision", "")))
    return {"schema": SCHEMA, "lockfiles": sorted(lockfiles), "dependencies": dependencies}
