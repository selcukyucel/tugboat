"""The build and test profile: how one app repo is built, tested, and linted.

The developer commits it at the root of the app repo as `tugboat-checks.json`.
It is not under `.tugboat/`, because Git ignores that folder and this file
must reach every machine and CI.

An iOS profile names the Xcode project or workspace, the scheme, the test
target, and the destination. An Android profile names the Gradle wrapper, the
JDK, the module, and the variant. `commands` holds the repo's own command for
a step, where it has one. A step left at null runs the command Tugboat makes
from the fields. iOS has no lint command of Tugboat's, so an iOS lint left at
null is no lint step.

This module reads and writes the file, works out the commands, and reads an
Xcode project's schemes from disk. `tug doctor` checks the toolchain the
profile names. The check runner (T2-14, T2-15) runs the commands.
"""

from __future__ import annotations

import json
import os
import re
import xml.etree.ElementTree as ElementTree
from pathlib import Path
from typing import Any, NamedTuple

from tugboat import secretscan
from tugboat.errors import DataError, TugError
from tugboat.strict_json import parse_json
from tugboat.validate import require_choice, require_exact_fields, require_int, require_list, require_object, require_text, validate_relative_path

FILE = "tugboat-checks.json"
SCHEMA = "tug.checks/1"
STEPS = ("build", "test", "lint")
PLATFORMS = frozenset({"ios", "android"})
MAX_BYTES = 64 * 1024
MAX_XML_BYTES = 2 * 1024 * 1024
MAX_WORDS = 64
SEARCH_DEPTH = 3  # folders below the repo root searched for an Xcode project or a Gradle wrapper
SKIPPED_FOLDERS = frozenset({"Pods", "Carthage", "node_modules", "vendor", ".build", "build", "DerivedData", "SourcePackages"})

# The keys an xcodebuild destination may have. Others are refused, to catch a typing error early.
DESTINATION_KEYS = frozenset({"platform", "name", "OS", "id", "arch", "variant"})
SIMULATOR_RUNTIMES = {"iOS Simulator": "iOS", "tvOS Simulator": "tvOS", "watchOS Simulator": "watchOS", "visionOS Simulator": "xrOS"}

_SCHEME = re.compile(r"^[^/\x00-\x1f]{1,200}$")
_TARGET = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_ .+-]{0,199}$")
_MODULE = re.compile(r"^(?::[A-Za-z0-9_][A-Za-z0-9_.-]*)+$")
_VARIANT = re.compile(r"^[a-z][A-Za-z0-9]{0,99}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_JAVA_VERSION = re.compile(r'version "(\d+)(?:\.(\d+))?')
_JVM_TOOLCHAIN = re.compile(r"jvmToolchain\s*\(\s*(\d+)\s*\)|JavaLanguageVersion\.of\s*\(\s*(\d+)\s*\)")
_ANDROID_APP = re.compile(r"com\.android\.application|android\.application")


# ---- the format


def _command(value: object, label: str) -> list[str] | None:
    if value is None:
        return None
    words = require_list(value, label, maximum=MAX_WORDS, minimum=1)
    checked = []
    for index, word in enumerate(words):
        if not isinstance(word, str) or not word or len(word) > 1000 or _CONTROL.search(word):
            raise DataError(f"{label}[{index}] must be text of 1 to 1000 characters with no control characters")
        checked.append(word)
    if checked[0].strip() != checked[0] or not checked[0]:
        raise DataError(f"{label} must start with the program to run")
    if secretscan.find("\n".join(checked)):
        raise DataError(f"{label} looks like it holds a secret. The file is committed, so take the secret out and let the command read it from the environment")
    return checked


def _destination(value: object, label: str) -> str:
    text = require_text(value, label, 300)
    if text.startswith("generic/"):
        raise DataError(f"{label} is a generic destination, and tests need a real one, such as platform=iOS Simulator,name=iPhone 17")
    parts = destination_parts(text)
    if parts is None:
        raise DataError(f"{label} must be key=value pairs separated by commas, with the keys {', '.join(sorted(DESTINATION_KEYS))}")
    if "platform" not in parts:
        raise DataError(f"{label} must name a platform, such as platform=iOS Simulator")
    return text


def destination_parts(text: str) -> dict[str, str] | None:
    """`platform=iOS Simulator,name=iPhone 17` as a dict. None when it is not in that form."""
    parts: dict[str, str] = {}
    for piece in text.split(","):
        key, separator, value = piece.partition("=")
        key, value = key.strip(), value.strip()
        if not separator or key not in DESTINATION_KEYS or not value or key in parts:
            return None
        parts[key] = value
    return parts


def _ios(value: object) -> dict[str, str]:
    label = f"{FILE} ios"
    fields = require_object(value, label)
    require_exact_fields(fields, required=frozenset({"project", "scheme", "test_target", "destination"}), label=label)
    project = validate_relative_path(fields["project"], f"{label} project")
    if not project.endswith((".xcodeproj", ".xcworkspace")):
        raise DataError(f"{label} project must be an .xcodeproj or an .xcworkspace")
    scheme = require_text(fields["scheme"], f"{label} scheme", 200)
    if not _SCHEME.fullmatch(scheme):
        raise DataError(f"{label} scheme cannot contain '/'")
    target = require_text(fields["test_target"], f"{label} test_target", 200)
    if not _TARGET.fullmatch(target):
        raise DataError(f"{label} test_target must be a target name, such as AppTests")
    return {"project": project, "scheme": scheme, "test_target": target, "destination": _destination(fields["destination"], f"{label} destination")}


def _android(value: object) -> dict[str, Any]:
    label = f"{FILE} android"
    fields = require_object(value, label)
    require_exact_fields(fields, required=frozenset({"gradle_wrapper", "jdk", "module", "variant"}), label=label)
    wrapper = validate_relative_path(fields["gradle_wrapper"], f"{label} gradle_wrapper")
    if wrapper.rsplit("/", 1)[-1] != "gradlew":
        raise DataError(f"{label} gradle_wrapper must be the path of the `gradlew` script, such as gradlew")
    module = require_text(fields["module"], f"{label} module", 200)
    if not _MODULE.fullmatch(module):
        raise DataError(f"{label} module must be a Gradle project path, such as :app or :feature:login")
    variant = require_text(fields["variant"], f"{label} variant", 100)
    if not _VARIANT.fullmatch(variant):
        raise DataError(f"{label} variant must be a variant name, such as debug or prodDebug")
    return {"gradle_wrapper": wrapper, "jdk": require_int(fields["jdk"], f"{label} jdk", minimum=8, maximum=99), "module": module, "variant": variant}


def validate(data: object) -> dict[str, Any]:
    """The checked profile. Raises DataError that names the field."""
    profile = require_object(data, FILE)
    platform = profile.get("platform")
    if not isinstance(platform, str) or platform not in PLATFORMS:
        require_exact_fields(profile, required=frozenset({"schema", "platform", "commands"}), optional=PLATFORMS, label=FILE)
        require_choice(platform, f"{FILE} platform", PLATFORMS)
    require_exact_fields(profile, required=frozenset({"schema", "platform", "commands", platform}), label=FILE)
    if profile["schema"] != SCHEMA:
        raise DataError(f"{FILE} schema must be {SCHEMA}")
    commands = require_object(profile["commands"], f"{FILE} commands")
    require_exact_fields(commands, required=frozenset(STEPS), label=f"{FILE} commands")
    return {
        "schema": SCHEMA,
        "platform": platform,
        platform: _ios(profile["ios"]) if platform == "ios" else _android(profile["android"]),
        "commands": {step: _command(commands[step], f"{FILE} commands {step}") for step in STEPS},
    }


def path(repo: Path) -> Path:
    return repo / FILE


def load(repo: Path) -> dict[str, Any] | None:
    """The repo's profile. None when there is none. Raises DataError when it cannot be used."""
    file = path(repo)
    if file.is_symlink():
        raise DataError(f"{FILE} is a link. Tugboat reads it only as a file in the repo")
    try:
        if file.stat().st_size > MAX_BYTES:
            raise DataError(f"{FILE} is larger than {MAX_BYTES // 1024} KiB")
        raw = file.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as error:
        raise DataError(f"{FILE} could not be read") from error
    return validate(parse_json(raw))


def text_of(profile: dict[str, Any]) -> str:
    return json.dumps(validate(profile), indent=2, ensure_ascii=False) + "\n"


def write(repo: Path, profile: dict[str, Any]) -> Path:
    """Write a new profile. Never replaces one: the file belongs to the repo."""
    file = path(repo)
    text = text_of(profile)
    try:
        with open(file, "x", encoding="utf-8") as handle:
            handle.write(text)
    except FileExistsError as error:
        raise TugError(f"{FILE} is already in this repo. Tugboat does not replace it: change it by hand, and `tug checks show` checks it.") from error
    return file


# ---- the commands


class Step(NamedTuple):
    name: str  # build, test, or lint
    argv: tuple[str, ...] | None  # None: this step is not run
    own: bool  # True: the repo's own command from the profile. False: Tugboat's, made from the fields.


def tugboat_command(profile: dict[str, Any], step: str) -> tuple[str, ...] | None:
    """The command Tugboat makes from the fields. Run from the repo root."""
    if profile["platform"] == "ios":
        ios = profile["ios"]
        kind = "-workspace" if ios["project"].endswith(".xcworkspace") else "-project"
        common = (kind, ios["project"], "-scheme", ios["scheme"], "-destination", ios["destination"])
        if step == "build":
            return ("xcodebuild", "build", *common)
        if step == "test":
            return ("xcodebuild", "test", *common, f"-only-testing:{ios['test_target']}")
        return None
    android = profile["android"]
    wrapper = android["gradle_wrapper"]
    folder = wrapper.rpartition("/")[0]
    start = (wrapper, "-p", folder) if folder else (f"./{wrapper}",)
    variant = android["variant"][0].upper() + android["variant"][1:]
    task = {"build": f"assemble{variant}", "test": f"test{variant}UnitTest", "lint": f"lint{variant}"}[step]
    return (*start, f"{android['module']}:{task}")


def steps(profile: dict[str, Any]) -> list[Step]:
    """What each step runs: the repo's own command, Tugboat's, or nothing."""
    found = []
    for step in STEPS:
        own = profile["commands"][step]
        found.append(Step(step, tuple(own), True) if own is not None else Step(step, tugboat_command(profile, step), False))
    return found


def shell_line(argv: tuple[str, ...]) -> str:
    import shlex

    return " ".join(shlex.quote(word) for word in argv)


def render(profile: dict[str, Any]) -> str:
    platform = profile["platform"]
    lines = [f"Build and test profile ({FILE}), {'iOS' if platform == 'ios' else 'Android'}:"]
    if platform == "ios":
        ios = profile["ios"]
        lines += [f"  Xcode {'workspace' if ios['project'].endswith('.xcworkspace') else 'project'}: {ios['project']}", f"  Scheme: {ios['scheme']}", f"  Test target: {ios['test_target']}", f"  Destination: {ios['destination']}"]
    else:
        android = profile["android"]
        lines += [f"  Gradle wrapper: {android['gradle_wrapper']}", f"  JDK: {android['jdk']}", f"  Module: {android['module']}", f"  Variant: {android['variant']}"]
    lines += ["", "What each check runs, from the repo root:"]
    for step in steps(profile):
        if step.argv is None:
            lines.append(f"  {step.name}: nothing. The repo names no {step.name} command, and Tugboat has none for this platform.")
        else:
            lines.append(f"  {step.name}: {shell_line(step.argv)}{'' if step.own else '   (Tugboat makes this from the fields above)'}")
    return "\n".join(lines)


# ---- Xcode files on disk


class Scheme(NamedTuple):
    file: Path
    shared: bool  # False: only in one developer's own Xcode data, which is not committed


def _read_xml(file: Path) -> ElementTree.Element | None:
    try:
        if file.stat().st_size > MAX_XML_BYTES:
            return None
        return ElementTree.fromstring(file.read_bytes())
    except (OSError, ElementTree.ParseError):
        return None


def containers(repo: Path, project: str) -> list[Path]:
    """The project, or the workspace and the projects it names. Only those inside the repo."""
    bundle = repo / project
    found = [bundle]
    if project.endswith(".xcworkspace"):
        root = _read_xml(bundle / "contents.xcworkspacedata")
        if root is not None:
            found += _workspace_projects(root, bundle.parent, repo)
    return found


def _workspace_projects(element: ElementTree.Element, folder: Path, repo: Path) -> list[Path]:
    found = []
    for child in element:
        kind, _, where = (child.get("location") or "").partition(":")
        if kind not in {"group", "container"}:
            continue  # "absolute:" and "self:" point outside the repo or at the workspace itself
        place = (folder / where).resolve() if where else folder
        if child.tag == "Group":
            found += _workspace_projects(child, place, repo)
        elif child.tag == "FileRef" and where.endswith(".xcodeproj") and place.is_relative_to(repo.resolve()):
            found.append(place)
    return found


def shared_schemes(repo: Path, project: str) -> list[str]:
    names = []
    for container in containers(repo, project):
        folder = container / "xcshareddata" / "xcschemes"
        names += sorted(file.stem for file in folder.glob("*.xcscheme")) if folder.is_dir() else []
    return list(dict.fromkeys(names))


def find_scheme(repo: Path, project: str, scheme: str) -> Scheme | None:
    """The scheme file: shared first, then one developer's own."""
    places = containers(repo, project)
    for container in places:
        file = container / "xcshareddata" / "xcschemes" / f"{scheme}.xcscheme"
        if file.is_file():
            return Scheme(file, True)
    for container in places:
        for file in sorted(container.glob(f"xcuserdata/*.xcuserdatad/xcschemes/{scheme}.xcscheme")):
            if file.is_file():
                return Scheme(file, False)
    return None


class Testables(NamedTuple):
    names: tuple[str, ...]  # the test targets the scheme runs, in its order
    unread: tuple[str, ...]  # test plans it names that could not be read


def testables(scheme: Scheme) -> Testables | None:
    """The test targets a scheme runs. None when the scheme file cannot be read."""
    root = _read_xml(scheme.file)
    if root is None:
        return None
    action = root.find("TestAction")
    if action is None:
        return Testables((), ())
    names = []
    for reference in action.iter("TestableReference"):
        buildable = reference.find("BuildableReference")
        if reference.get("skipped", "NO") != "YES" and buildable is not None and buildable.get("BlueprintName"):
            names.append(buildable.get("BlueprintName", ""))
    unread = []
    # A scheme's container folder: the folder that holds the .xcodeproj or .xcworkspace.
    folder = scheme.file.parents[3] if scheme.file.parent.parent.name == "xcshareddata" else scheme.file.parents[4]
    for plan in action.iter("TestPlanReference"):
        where = (plan.get("reference") or "").partition(":")[2]
        plan_names = _test_plan_targets(folder / where) if where else None
        if plan_names is None:
            unread.append(where or "a test plan with no path")
        else:
            names += plan_names
    return Testables(tuple(dict.fromkeys(names)), tuple(unread))


def _test_plan_targets(file: Path) -> list[str] | None:
    try:
        if file.stat().st_size > MAX_XML_BYTES:
            return None
        data = parse_json(file.read_text(encoding="utf-8"))
        names = []
        for item in data.get("testTargets", []):
            target = item.get("target", {})
            if item.get("enabled", True) is not False and isinstance(target.get("name"), str):
                names.append(target["name"])
        return names
    except (OSError, UnicodeDecodeError, DataError, AttributeError):
        return None


class Simulator(NamedTuple):
    runtime: str  # "iOS"
    version: tuple[int, ...]  # (26, 0)
    name: str
    udid: str


def simulators(simctl_json: str) -> list[Simulator] | None:
    """The available simulators from `xcrun simctl list devices available -j`, newest runtime first."""
    try:
        data = json.loads(simctl_json)
        found = []
        for key, devices in data["devices"].items():
            match = re.search(r"SimRuntime\.([A-Za-z]+)-([0-9-]+)$", key)
            if not match:
                continue
            version = tuple(int(part) for part in match[2].split("-"))
            for device in devices:
                if device.get("isAvailable", True) and isinstance(device.get("name"), str):
                    found.append(Simulator(match[1], version, device["name"], str(device.get("udid", ""))))
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    return sorted(found, key=lambda item: item.version, reverse=True)


def matching_simulator(found: list[Simulator], parts: dict[str, str]) -> Simulator | None:
    runtime = SIMULATOR_RUNTIMES.get(parts["platform"])
    for simulator in found:
        if simulator.runtime != runtime:
            continue
        if "id" in parts:
            if simulator.udid == parts["id"]:
                return simulator
            continue
        if simulator.name != parts.get("name"):
            continue
        wanted = parts.get("OS", "latest")
        if wanted == "latest" or _version_matches(simulator.version, wanted):
            return simulator
    return None


def _version_matches(version: tuple[int, ...], wanted: str) -> bool:
    try:
        numbers = tuple(int(part) for part in wanted.split("."))
    except ValueError:
        return False
    padded = version + (0,) * max(0, len(numbers) - len(version))
    return padded[: len(numbers)] == numbers


# ---- Java


def java_major(version_line: str) -> int | None:
    """21 from `openjdk version "21.0.5"`, 8 from `java version "1.8.0_392"`."""
    found = _JAVA_VERSION.search(version_line)
    if not found:
        return None
    first = int(found[1])
    return int(found[2]) if first == 1 and found[2] else first


# ---- what `tug checks new` finds


def _walk(repo: Path, depth: int = SEARCH_DEPTH):
    """Folders below the repo, not hidden ones, not vendored ones, not inside an Xcode bundle."""
    stack = [(repo, 0)]
    while stack:
        folder, level = stack.pop()
        try:
            children = sorted(child for child in folder.iterdir() if child.is_dir() and not child.is_symlink())
        except OSError:
            continue
        for child in children:
            if child.name.startswith(".") or child.name in SKIPPED_FOLDERS:
                continue
            yield child
            if level + 1 < depth and child.suffix not in {".xcodeproj", ".xcworkspace"}:
                stack.append((child, level + 1))


def find_xcode_project(repo: Path) -> str:
    workspaces = [item for item in _walk(repo) if item.suffix == ".xcworkspace"]
    projects = [item for item in _walk(repo) if item.suffix == ".xcodeproj"]
    for found, kind in ((workspaces, "workspace"), (projects, "project")):
        if len(found) == 1:
            return found[0].relative_to(repo).as_posix()
        if len(found) > 1:
            names = ", ".join(item.relative_to(repo).as_posix() for item in found[:8])
            raise TugError(f"this repo has more than one Xcode {kind}: {names}. Name the one to build with --project.")
    raise TugError("no Xcode project or workspace was found in this repo. Name it with --project.")


def choose_scheme(repo: Path, project: str) -> str:
    names = shared_schemes(repo, project)
    if len(names) == 1:
        return names[0]
    stem = Path(project).stem
    if stem in names:
        return stem
    if not names:
        raise TugError(f"{project} has no shared scheme. In Xcode, tick Shared for the scheme in Product > Scheme > Manage Schemes, and commit it. Or name one with --scheme.")
    raise TugError(f"{project} has more than one shared scheme: {', '.join(names[:8])}. Name one with --scheme.")


def choose_test_target(repo: Path, project: str, scheme: str) -> str:
    found = find_scheme(repo, project, scheme)
    listed = testables(found) if found is not None else None
    names = list(listed.names) if listed is not None else []
    if not names:
        raise TugError(f"the scheme {scheme} runs no test target that Tugboat can read. Name one with --test-target.")
    unit = [name for name in names if not name.endswith("UITests")]
    for name in (f"{scheme}Tests", *unit, *names):
        if name in names:
            return name
    return names[0]  # not reached: names is not empty


def choose_destination(simctl_json: str | None) -> str:
    found = simulators(simctl_json) if simctl_json else None
    if not found:
        raise TugError("no available iOS simulator was found. Name the destination with --destination, such as \"platform=iOS Simulator,name=iPhone 17\".")
    phones = [item for item in found if item.runtime == "iOS" and item.name.startswith("iPhone")]
    if not phones:
        raise TugError("no available iPhone simulator was found. Name the destination with --destination.")
    newest = [item for item in phones if item.version == phones[0].version]
    plain = sorted((item for item in newest if re.fullmatch(r"iPhone \d+", item.name)), key=lambda item: int(item.name.split()[1]), reverse=True)
    return f"platform=iOS Simulator,name={(plain or newest)[0].name}"


def find_gradle_wrapper(repo: Path) -> str:
    if (repo / "gradlew").is_file():
        return "gradlew"
    found = [item / "gradlew" for item in _walk(repo, 2) if (item / "gradlew").is_file()]
    if len(found) == 1:
        return found[0].relative_to(repo).as_posix()
    raise TugError("no single Gradle wrapper `gradlew` was found in this repo. Name it with --gradle-wrapper.")


def _build_files(folder: Path) -> list[Path]:
    return [folder / name for name in ("build.gradle.kts", "build.gradle") if (folder / name).is_file()]


def _small_text(file: Path) -> str:
    try:
        return file.read_text(encoding="utf-8", errors="replace")[:200_000]
    except OSError:
        return ""


def module_folder(root: Path, module: str) -> Path:
    """The folder of a Gradle project path, as Gradle lays it out by default: :feature:login is feature/login."""
    return root.joinpath(*module.lstrip(":").split(":"))


def find_module(root: Path) -> str:
    if any(_ANDROID_APP.search(_small_text(file)) for file in _build_files(root / "app")):
        return ":app"
    found = []
    for folder in _walk(root, 2):
        if any(_ANDROID_APP.search(_small_text(file)) for file in _build_files(folder)):
            found.append(":" + ":".join(folder.relative_to(root).parts))
    if len(found) == 1:
        return found[0]
    if found:
        raise TugError(f"more than one module builds an Android app: {', '.join(found[:8])}. Name one with --module.")
    raise TugError("no module that builds an Android app was found. Name it with --module, such as :app.")


def jdk_in_build_files(root: Path) -> int | None:
    numbers = []
    for folder in (root, *[item for item in _walk(root, 2)]):
        for file in _build_files(folder):
            for match in _JVM_TOOLCHAIN.finditer(_small_text(file)):
                numbers.append(int(match[1] or match[2]))
    return max(numbers) if numbers else None
