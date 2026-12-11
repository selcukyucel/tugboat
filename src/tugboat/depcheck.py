"""Dependency verification: the packages a pull request adds (REQ-G34M-42, D8).

For each dependency that the head adds and the base does not have,
`tug deps verify` checks three things:

1. **It pins a version.** A version range, a `+`, `latest`, or a snapshot is
   not a pin. A Maven library whose version comes from a BOM or a platform
   is reported as managed: the BOM pins it.
2. **It exists in its registry at that version.** Maven: Maven Central,
   Google's Maven repository, and the Gradle plugin portal. CocoaPods: the
   Trunk API. SwiftPM: the tags of its Git repository.
3. **Its ring on the team's tech radar**, when the radar is given.

The check is advisory, as every CI check of the project starts: it reports,
and never fails the pull request. In CI it writes a warning for each
finding, and a summary of the run. A registry that cannot be reached gives
an untested result, never a pass.
"""

from __future__ import annotations

import http.client
import json
import re
import subprocess
import tomllib
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

from tugboat import radar
from tugboat.gitrun import GitError, git

TIMEOUT = 15.0
MAVEN_REPOSITORIES = (
    "https://repo1.maven.org/maven2",
    "https://dl.google.com/dl/android/maven2",
    "https://plugins.gradle.org/m2",
)
_NOT_A_PIN = re.compile(r"[+\[\]()*,]|latest|SNAPSHOT|^$", re.IGNORECASE)
PASSED, FAILED, UNTESTED, MANAGED = "passed", "failed", "untested", "managed"


class Check(NamedTuple):
    dependency: radar.Dependency
    pinned: str  # passed, failed, or managed
    exists: str  # passed, failed, or untested
    note: str | None  # why it failed or was not tested
    entry: radar.Entry | None


# ------------------------------------------------- Android version catalogs


def _catalog(text: str, path: str) -> list[radar.Dependency]:
    """The libraries of a Gradle version catalog, with their versions resolved."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return radar._gradle(text, path)
    versions = data.get("versions") if isinstance(data.get("versions"), dict) else {}
    found = []
    for value in (data.get("libraries") or {}).values():
        module, version = None, None
        if isinstance(value, str):
            parts = value.split(":")
            module, version = ":".join(parts[:2]), parts[2] if len(parts) > 2 else None
        elif isinstance(value, dict):
            module = value.get("module") or (f"{value['group']}:{value['name']}" if value.get("group") and value.get("name") else None)
            given = value.get("version")
            if isinstance(given, str):
                version = given
            elif isinstance(given, dict):
                if isinstance(given.get("ref"), str):
                    version = versions.get(given["ref"]) if isinstance(versions.get(given["ref"]), str) else None
                else:
                    version = given.get("strictly") or given.get("require")
        if isinstance(module, str) and module.count(":") == 1:
            found.append(radar.Dependency("maven", module, version if isinstance(version, str) else None, path))
    return found


def dependencies(repo: Path, revision: str) -> dict[tuple[str, str], radar.Dependency]:
    """The radar's reading of a revision, with versions from the version catalog where it gives them."""
    found = radar.dependencies(repo, revision)
    for path in git("ls-tree", "-r", "--name-only", revision, cwd=repo).splitlines():
        if path.rsplit("/", 1)[-1] != "libs.versions.toml":
            continue
        try:
            text = git("show", f"{revision}:{path}", cwd=repo)
        except GitError:
            continue
        for dependency in _catalog(text, path):
            found[(dependency.ecosystem, dependency.name)] = dependency
    return found


def added(repo: Path, base: str, head: str) -> list[radar.Dependency]:
    before = dependencies(repo, base)
    return [dependency for key, dependency in sorted(dependencies(repo, head).items()) if key not in before]


# ---------------------------------------------------------------- registries


Fetch = Callable[[str], "tuple[int, str] | None"]


def fetch(url: str) -> tuple[int, str] | None:
    """(status, body) of a GET, or None when the registry cannot be reached."""
    request = urllib.request.Request(url, headers={"User-Agent": "tugboat-dependency-verification"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:  # noqa: S310 - fixed https registries
            return response.status, response.read(2 * 1024 * 1024).decode("utf-8", "replace")
    except urllib.error.HTTPError as error:
        return error.code, ""
    except (OSError, http.client.HTTPException):
        return None


def git_tags(url: str) -> list[str] | None:
    try:
        done = subprocess.run(["git", "ls-remote", "--tags", url], capture_output=True, text=True, timeout=TIMEOUT * 2,
                              check=False, stdin=subprocess.DEVNULL, env={"GIT_TERMINAL_PROMPT": "0", "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"})
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode != 0:
        return None
    return [line.split("refs/tags/", 1)[1].removesuffix("^{}") for line in done.stdout.splitlines() if "refs/tags/" in line]


def _maven_versions(body: str) -> set[str]:
    try:
        metadata = ET.fromstring(body)
    except ET.ParseError:
        return set()
    if metadata.tag.rsplit("}", 1)[-1] != "metadata":
        return set()
    return {entry.text for entry in metadata.findall("{*}versioning/{*}versions/{*}version") if entry.text}


def _maven_exists(dependency: radar.Dependency, get: Fetch) -> tuple[str, str | None]:
    group, artifact = dependency.name.split(":", 1)
    group_path = group.replace(".", "/")
    known, incomplete = False, False
    for base in MAVEN_REPOSITORIES:
        status, body = get(f"{base}/{group_path}/{artifact}/maven-metadata.xml") or (0, "")
        if status == 404:
            continue
        versions = _maven_versions(body) if status == 200 else set()
        if not versions:
            incomplete = True
            continue
        known = True
        # A later repository can have a version that is missing from the first one.
        if not dependency.version or dependency.version in versions:
            return PASSED, None
    if incomplete:
        return UNTESTED, "one or more Maven repositories did not return usable results"
    if known:
        return FAILED, f"version {dependency.version} is not in the registry"
    return FAILED, "it is in no Maven repository that the check knows"


def _cocoapods_exists(dependency: radar.Dependency, get: Fetch) -> tuple[str, str | None]:
    status, body = get(f"https://trunk.cocoapods.org/api/v1/pods/{dependency.name}") or (0, "")
    if status == 404:
        return FAILED, "the pod is not in the CocoaPods registry"
    if status != 200:
        return UNTESTED, "the CocoaPods registry did not return a usable response"
    try:
        payload = json.loads(body)
    except ValueError:
        payload = None
    versions = payload.get("versions") if isinstance(payload, dict) else None
    if not isinstance(versions, list) or not versions or any(
        not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item["name"]
        for item in versions
    ):
        return UNTESTED, "the CocoaPods registry did not return a usable version list"
    if dependency.version and all(item["name"] != dependency.version for item in versions):
        return FAILED, f"version {dependency.version} of the pod is not in the registry"
    return PASSED, None


def _exists(dependency: radar.Dependency, get: Fetch, tags: Callable[[str], list[str] | None]) -> tuple[str, str | None]:
    if dependency.ecosystem == "maven":
        return _maven_exists(dependency, get)
    if dependency.ecosystem == "cocoapods":
        return _cocoapods_exists(dependency, get)
    if not dependency.location:
        return UNTESTED, "the package has no repository address"
    found = tags(dependency.location)
    if found is None:
        return UNTESTED, "the package's repository could not be reached"
    version = dependency.version
    if version and version not in found and f"v{version}" not in found:
        return FAILED, f"the repository has no tag {version}"
    return PASSED, None


def _pinned(dependency: radar.Dependency) -> str:
    if dependency.version is None:
        return MANAGED if dependency.ecosystem == "maven" else FAILED
    return FAILED if _NOT_A_PIN.search(dependency.version) else PASSED


def verify(repo: Path, base: str, head: str, entries: list[radar.Entry] | None, *, get: Fetch | None = None,
           tags: Callable[[str], list[str] | None] | None = None) -> list[Check]:
    """One check for each dependency the head adds. `get` and `tags` reach the registries: tests give fakes."""
    checks = []
    for item in radar.place(entries or [], added(repo, base, head)):
        pinned = _pinned(item.dependency)
        exists, note = _exists(item.dependency, get or fetch, tags or git_tags)
        checks.append(Check(item.dependency, pinned, exists, note, item.entry))
    return checks


# ------------------------------------------------------------------ reporting


def findings(checks: list[Check], radar_given: bool) -> list[tuple[radar.Dependency, str]]:
    """Each finding: a missing pin, a package or version not in its registry, a library on hold, or one the radar does not name."""
    found = []
    for check in checks:
        name = f"{check.dependency.name}{f' {check.dependency.version}' if check.dependency.version else ''}"
        if check.pinned == FAILED:
            found.append((check.dependency, f"{name} does not pin a version. Give an exact version."))
        if check.exists == FAILED:
            found.append((check.dependency, f"{name}: {check.note}. Check the name for a typing error: a look-alike package is a known attack."))
        if check.entry is not None and check.entry.ring == "hold":
            found.append((check.dependency, f"{name} is on hold on the team's tech radar: {check.entry.reason}"))
        elif check.entry is None and radar_given:
            found.append((check.dependency, f"{name} is not on the team's tech radar. Propose it in {radar.FILE} when the team should know it."))
    return found


def report(checks: list[Check], radar_given: bool, radar_note: str | None) -> list[str]:
    lines = [f"Dependencies added: {len(checks)}."]
    if radar_note:
        lines.append(radar_note)
    for check in checks:
        ring = (check.entry.ring if check.entry else "not on the radar") if radar_given else "radar not checked"
        exists = check.exists if check.exists != UNTESTED else f"untested ({check.note})"
        lines.append(f"- {check.dependency.name} {check.dependency.version or '(no version)'} ({check.dependency.ecosystem}, {check.dependency.path}): "
                     f"pinned {check.pinned}, in the registry {exists}, {ring}")
    found = findings(checks, radar_given)
    lines.append(f"Findings: {len(found)}. The check is advisory: it does not fail the pull request." if found else "No finding.")
    lines += [f"- {message}" for _, message in found]
    return lines


def annotations(checks: list[Check], radar_given: bool) -> list[str]:
    """GitHub workflow commands: one warning for each finding, on the file it was read from."""
    def escape(text: str) -> str:
        return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    return [f"::warning file={dependency.path},title=Dependency verification::{escape(message)}" for dependency, message in findings(checks, radar_given)]
