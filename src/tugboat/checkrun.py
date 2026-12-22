"""The check runner: run the repo's build, test, and lint, and say what each one found.

`tug checks run` runs the steps of the build and test profile
(`tugboat-checks.json`) from the repo root, one after the other, and gives
each a result:

- passed: it ran and nothing failed. A test step passes only when tests
  ran: a test command that ran no test is untested.
- failed: it ran and something failed: a test, a compile error, a lint.
- blocked: it could not run here: no Xcode, no simulator for the
  destination, a scheme the project does not have; no JDK of the version
  the profile names, no Android SDK, no device for a device test, a
  Gradle task the project does not have; a time limit reached. A blocked
  step is never shown as passed.
- untested: it ran, and whether it tested anything cannot be told.

The output of each step goes to a log file in Tugboat's folder on the
machine, never into the repo. The result is recorded for the task this
machine holds in the repo: a checks report and a "checks-run" event, both
on the machine until they are published. A result is bound to a commit, so
when tracked files have changes that are not committed, the results are
shown and not recorded.

Tests are counted from what the platform's own tools write: Xcode's result
bundle on iOS, Gradle's JUnit XML reports on Android.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import time
import xml.etree.ElementTree as ElementTree
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NamedTuple

from tugboat import apprepo, checksprofile, paths, records
from tugboat.errors import DataError
from tugboat.strict_json import parse_json

PASSED, FAILED, BLOCKED, UNTESTED = records.PASSED, records.FAILED, records.BLOCKED, records.UNTESTED
DEFAULT_MINUTES = {"build": 30, "test": 60, "lint": 15}
KEEP_LOGS_DAYS = 14
SUMMARY_MAX = 900

# What xcodebuild says when the step could not run here, as opposed to running and failing.
_BLOCKED_SIGNS = (
    (re.compile(r"Unable to find a (?:device|destination) matching the provided destination specifier"), "no simulator or device matches the destination"),
    (re.compile(r'does not contain a scheme named "([^"]+)"'), "the project has no scheme named {0}"),
    (re.compile(r"Unable to boot (?:the )?(?:Simulator|device)|Failed to boot|CoreSimulatorService connection became invalid|Simulator device failed to launch"), "the simulator could not be started"),
    (re.compile(r"is not a workspace file|does not exist\. \(This could happen|Could not open file"), "the Xcode project or workspace could not be opened"),
    (re.compile(r"xcode-select: error|requires Xcode, but active developer directory"), "Xcode is not selected"),
)
_ERROR_LINE = re.compile(r"^(?P<path>/[^:\n]+):(?P<line>\d+):(?:\d+:)? error: (?P<text>.+)$", re.M)
_XCODEBUILD_ERROR = re.compile(r"^xcodebuild: error: (.+)$", re.M)

# What Gradle says when the step could not run here. Read only when the step did not succeed: a passing build is not blocked.
_GRADLE_BLOCKED_SIGNS = (
    (re.compile(r"SDK location not found"), "the Android SDK was not found: set ANDROID_HOME, or sdk.dir in local.properties"),
    (re.compile(r"No connected devices!|No online devices found|DeviceException: No connected devices"), "no Android device or emulator is connected"),
    (re.compile(r"licen[cs]es? (?:for the following [^\n]* )?(?:have|has) not been accepted|not accepted the license agreements"), "Android SDK licences are not accepted on this machine (`sdkmanager --licenses`)"),
    (re.compile(r"Task '([^']+)' not found in (?:root )?project|Cannot locate tasks? that match '([^']+)'|[Pp]roject '([^']+)' not found in (?:root )?project"), "Gradle has no {0}: check `module` and `variant` in tugboat-checks.json"),
    (re.compile(r"Unsupported class file major version|Android Gradle plugin requires Java \d+ to run|requires at least JVM runtime version|Unsupported Java\.|incompatible with the Java version"), "the Java that runs Gradle does not fit this build"),
    (re.compile(r"UnknownHostException|Could not (?:GET|HEAD) '|No cached version of .+ available for offline mode|Network is unreachable|Connect(?:ion)? timed out|Read timed out|Could not install Gradle distribution"), "Gradle could not download what the build needs"),
    (re.compile(r"Gradle build daemon disappeared unexpectedly|JVM heap space is exhausted"), "Gradle stopped unexpectedly, often for lack of memory"),
)
_GRADLE_ERRORS = (
    re.compile(r"^e: (?:file://)?(?P<path>/[^:\n]+?):(?P<line>\d+):\d+ (?P<text>.+)$", re.M),  # Kotlin 2
    re.compile(r"^e: (?P<path>/[^:\n]+?): \((?P<line>\d+), \d+\): (?P<text>.+)$", re.M),  # Kotlin before 2
    re.compile(r"^ERROR:\s*(?P<path>/[^:\n]+?):(?P<line>\d+): AAPT: error: (?P<text>.+)$", re.M),
    re.compile(r"^(?P<path>/[^:\n]+?):(?P<line>\d+): Error: (?P<text>.+)$", re.M),  # lint
    _ERROR_LINE,  # Java
)
_GRADLE_WHAT_WENT_WRONG = re.compile(r"^\* What went wrong:\n(.+(?:\n> .+)?)", re.M)
DEVICE_TASK = re.compile(r"(?:^|:)connected[A-Z]\w*$|(?:^|:)device[A-Z]\w*Test$")


class Outcome(NamedTuple):
    name: str  # build, test, or lint
    status: str
    summary: str | None
    seconds: int | None
    log: Path | None  # the step's full output on this machine
    command: str | None = None
    exit_code: int | None = None
    selection: str | None = None
    passed_tests: tuple[str, ...] = ()
    assertions: tuple[dict, ...] = ()
    complete: bool = False


# ------------------------------------------------------------------ helpers


def _log_folder(repo_slug: str) -> Path:
    return paths.tug_home() / "logs" / repo_slug.replace("/", "--")


def _prune_logs(folder: Path) -> None:
    limit = time.time() - KEEP_LOGS_DAYS * 86400
    for item in folder.glob("*.log") if folder.is_dir() else ():
        try:
            if item.stat().st_mtime < limit:
                item.unlink()
        except OSError:
            pass


def _short(text: str, repo: Path) -> str:
    """One finding in words a person reads: paths relative to the repo, one line, not too long."""
    line = " ".join(text.replace(str(repo) + "/", "").split())
    return line if len(line) <= SUMMARY_MAX else line[: SUMMARY_MAX - 3] + "..."


def _xcresult_summary(bundle: Path) -> dict[str, Any] | None:
    """What a result bundle says about the tests. None when it cannot be read."""
    try:
        done = subprocess.run(["xcrun", "xcresulttool", "get", "test-results", "summary", "--path", str(bundle), "--compact"], capture_output=True, text=True, timeout=120, check=False)
        data = json.loads(done.stdout) if done.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("totalTestCount"), int) else None


def _with_bundle(argv: tuple[str, ...], step: str, bundle: Path) -> tuple[str, ...]:
    """An xcodebuild test command gets a result bundle, so that the tests can be counted. A repo's own bundle path is left as it is."""
    if step == "test" and os.path.basename(argv[0]) == "xcodebuild" and "-resultBundlePath" not in argv:
        return (*argv, "-resultBundlePath", str(bundle))
    return argv


def _run(argv: tuple[str, ...], repo: Path, log: Path, minutes: float, env: dict[str, str] | None = None) -> tuple[int | None, float]:
    """Run one command, its output into the log. Returns the exit code (None when the time limit stopped it) and the seconds it took."""
    start = time.monotonic()
    with log.open("w", encoding="utf-8", errors="replace") as out:
        out.write(f"$ {checksprofile.shell_line(argv)}\n\n")
        out.flush()
        try:
            process = subprocess.Popen(list(argv), cwd=repo, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
        except OSError as error:
            out.write(f"\ncould not start: {error}\n")
            return 127, time.monotonic() - start
        try:
            return process.wait(timeout=minutes * 60), time.monotonic() - start
        except subprocess.TimeoutExpired:
            # The whole group: xcodebuild starts helpers that must stop too.
            try:
                os.killpg(process.pid, signal.SIGTERM)
                process.wait(timeout=30)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except OSError:
                    pass
            return None, time.monotonic() - start


# ------------------------------------------------------------- what it found


def judge(step: str, code: int | None, output: str, repo: Path, *, tests: dict[str, Any] | None, own: bool, minutes: float, platform: str = "ios") -> tuple[str, str | None]:
    """The result of one step from its exit code, its output, and, for a test step, what counted the tests: Xcode's result bundle or Gradle's reports."""
    if code is None:
        return BLOCKED, f"it did not finish within {minutes:g} minutes and was stopped"
    if code == 127 and "could not start" in output:
        return BLOCKED, f"the command could not be started: {_short(output.rsplit('could not start:', 1)[1], repo)}"
    if platform == "ios":
        signs = _BLOCKED_SIGNS
    else:
        # Gradle: only a step that did not succeed, and not one whose tests failed. Gradle prints a failed test's exception,
        # and a test that fails with "Read timed out" failed: it was not blocked.
        signs = _GRADLE_BLOCKED_SIGNS if code != 0 and not (tests is not None and tests.get("failedTests", 0)) else ()
    for pattern, words in signs:
        found = pattern.search(output)
        if found:
            return BLOCKED, words.format(*[group for group in found.groups() if group is not None])
    if step == "test" and tests is not None:
        total, failed = tests["totalTestCount"], tests.get("failedTests", 0)
        if failed:
            names = [str(item.get("testName") or item.get("testIdentifierString") or "?") for item in tests.get("testFailures", []) if isinstance(item, dict)]
            first = next((item.get("failureText") for item in tests.get("testFailures", []) if isinstance(item, dict) and item.get("failureText")), None)
            listed = ", ".join(dict.fromkeys(names[:5])) + (f" and {len(names) - 5} more" if len(names) > 5 else "")
            detail = f" First: {_short(str(first), repo)}" if first else ""
            return FAILED, f"{failed} of {total} tests failed: {listed}.{detail}"
        if code != 0:
            # The tests passed, and the step failed all the same: a build error, or the run itself broke.
            return FAILED, _first_error(output, repo, platform) or f"the test command ended with code {code} although no test failed"
        if tests.get("inconsistent"):
            return UNTESTED, "JUnit reports are incomplete or disagree with the recorded cases"
        if total == 0 or total == tests.get("skippedTests", 0):
            return UNTESTED, "the test command ran no test"
        skipped = tests.get("skippedTests", 0)
        return PASSED, f"{tests.get('passedTests', total)} of {total} tests passed" + (f", {skipped} skipped" if skipped else "")
    if code != 0:
        return FAILED, _first_error(output, repo, platform) or f"the command ended with code {code}"
    if step == "test" and not own:
        if platform == "android":
            return UNTESTED, "Gradle wrote no test report, so whether any test ran cannot be told"
        return UNTESTED, "the tests ran, and the result bundle that counts them could not be read"
    return PASSED, None if step != "test" else "the repo's own test command succeeded; Tugboat cannot count its tests"


def _first_error(output: str, repo: Path, platform: str = "ios") -> str | None:
    for pattern in _GRADLE_ERRORS if platform == "android" else (_ERROR_LINE,):
        found = pattern.search(output)
        if found:
            path = found.group("path").replace(str(repo) + "/", "")
            return _short(f"{path}:{found.group('line')}: {found.group('text')}", repo)
    if platform == "android":
        found = _GRADLE_WHAT_WENT_WRONG.search(output)
        return _short(found.group(1).replace("\n> ", " "), repo) if found else None
    found = _XCODEBUILD_ERROR.search(output)
    return _short(found.group(1), repo) if found else None


# ----------------------------------------------------------------- Android


class Ready(NamedTuple):
    """Whether the steps can run on this machine, and how."""

    reason: str | None  # why no step can run here. None when they can
    env: dict[str, str] | None = None  # the environment to run them in, when it differs from this one
    note: str | None = None  # what was chosen for the run, for the person


JAVA_HOME_FINDER = "/usr/libexec/java_home"
REPORT_FOLDERS = (("test-results",), ("outputs", "androidTest-results"))  # under a module's `build` folder
REPORT_SEARCH_DEPTH = 6
MAX_REPORT_BYTES = 64 * 1024 * 1024


def _java_major(java: str) -> int | None:
    """The major version of one `java` program. None when it does not answer or says something unreadable."""
    try:
        done = subprocess.run([java, "-version"], stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    lines = [line for line in (done.stderr + "\n" + done.stdout).splitlines() if line.strip()]
    return checksprofile.java_major(lines[0]) if done.returncode == 0 and lines else None


def _gradle_property(root: Path, name: str) -> str | None:
    try:
        lines = (root / "gradle.properties").read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return None
    for line in lines:
        key, separator, value = line.partition("=")
        if separator and key.strip() == name and value.strip():
            return value.strip()
    return None


def _choose_java(root: Path, jdk: int) -> Ready:
    """Run Gradle with the JDK the profile names: the one it would use anyway, or the one of that version this Mac has."""
    pinned = _gradle_property(root, "org.gradle.java.home")
    if pinned:
        # The project chose its Java itself: Gradle uses that one whatever JAVA_HOME says.
        major = _java_major(os.path.join(pinned, "bin", "java"))
        if major == jdk:
            return Ready(None, None, f"JDK {jdk} from org.gradle.java.home in gradle.properties")
        return Ready(f"gradle.properties sets org.gradle.java.home to a Java that is {'not there' if major is None else f'version {major}'}, and the profile names JDK {jdk}")
    home = os.environ.get("JAVA_HOME")
    current = os.path.join(home, "bin", "java") if home else shutil.which("java")
    major = _java_major(current) if current else None
    if major == jdk:
        return Ready(None, None, f"JDK {jdk} from {'JAVA_HOME' if home else 'the PATH'}")
    found = None
    if os.path.isfile(JAVA_HOME_FINDER):
        try:
            done = subprocess.run([JAVA_HOME_FINDER, "-v", str(jdk)], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30, check=False)
            found = done.stdout.strip() if done.returncode == 0 and done.stdout.strip().startswith("/") else None
        except (OSError, subprocess.TimeoutExpired):
            found = None
    if found and _java_major(os.path.join(found, "bin", "java")) == jdk:
        return Ready(None, {**os.environ, "JAVA_HOME": found}, f"JDK {jdk} at {found}, as the profile names; this shell's Java is {major or 'not there'}")
    here = f"the Java here is {major}" if major is not None else "no Java answers here"
    return Ready(f"the profile names JDK {jdk}, and this Mac has no JDK {jdk} ({here})")


def _sdk_folder(root: Path) -> str | None:
    """The Android SDK the build would use: `local.properties`, else ANDROID_HOME. None when neither names one that is there."""
    try:
        lines = (root / "local.properties").read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        lines = []
    for line in lines:
        name, separator, value = line.partition("=")
        if separator and name.strip() == "sdk.dir" and value.strip():
            folder = value.strip().replace("\\:", ":").replace("\\\\", "\\")
            return folder if os.path.isdir(folder) else None
    for variable in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        folder = os.environ.get(variable)
        if folder:
            return folder if os.path.isdir(folder) else None
    return None


def prepare_android(repo: Path, profile: dict[str, Any]) -> Ready:
    """Why no Gradle step can run here, or the environment to run them in."""
    android = profile["android"]
    wrapper = repo / android["gradle_wrapper"]
    if not wrapper.is_file():
        return Ready(f"the Gradle wrapper `{android['gradle_wrapper']}` is not in the repo")
    if not os.access(wrapper, os.X_OK):
        return Ready(f"the Gradle wrapper `{android['gradle_wrapper']}` may not be run: `chmod +x {android['gradle_wrapper']}`, and commit it")
    root = wrapper.parent
    if _sdk_folder(root) is None:
        return Ready("no Android SDK is named, in `local.properties` or in ANDROID_HOME, or the one named is not there")
    return _choose_java(root, android["jdk"])


def prepare(repo: Path, profile: dict[str, Any]) -> Ready:
    """Whether the steps can run on this machine, and in which environment."""
    if profile["platform"] == "android":
        return prepare_android(repo, profile)
    return Ready(preflight(profile))


def needs_device(argv: tuple[str, ...]) -> bool:
    """True for a Gradle command that runs tests on a device or emulator, such as `connectedDebugAndroidTest`."""
    return any(DEVICE_TASK.search(word) for word in argv if not word.startswith("-"))


def _device_missing(root: Path) -> str | None:
    """Why a device test cannot run here: no device or emulator is ready. None when one is, or when that cannot be told."""
    sdk = _sdk_folder(root)
    adb = os.path.join(sdk, "platform-tools", "adb") if sdk else shutil.which("adb")
    if not adb or not os.path.isfile(adb):
        return None  # not known: Gradle says it, if it is so
    try:
        done = subprocess.run([adb, "devices"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode != 0:
        return None
    ready = [line for line in done.stdout.splitlines()[1:] if line.strip().endswith("\tdevice")]
    return None if ready else "no Android device or emulator is connected, and the test command runs on one"


def _report_folders(root: Path) -> list[Path]:
    """Every folder under the Gradle root where Gradle writes test reports, existing or not yet."""
    found = []
    for current, folders, _files in os.walk(root):
        here = Path(current)
        depth = len(here.relative_to(root).parts)
        if "build" in folders:
            found += [here.joinpath("build", *parts) for parts in REPORT_FOLDERS]
        folders[:] = [name for name in folders if name != "build" and not name.startswith(".") and name not in checksprofile.SKIPPED_FOLDERS and depth < REPORT_SEARCH_DEPTH]
    return found


def clear_reports(root: Path) -> bool:
    """Delete the test reports of earlier runs, so that what is read afterwards is this run's. Gradle runs a test task again when its reports are gone."""
    cleared = True
    for folder in _report_folders(root):
        if any(parent.is_symlink() for parent in (folder, *folder.parents) if parent.is_relative_to(root)):
            cleared = False
            continue
        if folder.is_dir():
            shutil.rmtree(folder, ignore_errors=True)
            if folder.exists():
                cleared = False
    return cleared


def _case_skipped(case):
    """Only known execution markers can support a pass."""
    return (case.find("skipped") is not None or case.find("disabled") is not None
            or case.get("disabled", "false").lower() not in {"false", "0"}
            or case.get("status", "run").lower() not in {"run", "passed", "success", "completed"}
            or case.get("result", "completed").lower() not in {"completed", "passed", "success"})


def _observations(values):
    try:
        data = parse_json(values.get("tug.assertions") or "{}")
    except DataError:
        return {}
    return data if isinstance(data, dict) else {}


def junit_summary(root: Path) -> dict[str, Any] | None:
    """The tests in the JUnit XML reports under the Gradle root, in the shape a result bundle gives. None when there is no report."""
    files = [file for folder in _report_folders(root) if folder.is_dir() for file in sorted(folder.rglob("*.xml")) if file.is_file() and not file.is_symlink()]
    if not files:
        return None
    total = failed = skipped = 0
    failures: list[dict[str, str]] = []
    passed_names = []
    assertions = []
    complete = True
    errors = 0
    read = 0
    for file in files:
        before = total, failed, skipped, errors, len(failures), len(passed_names)
        try:
            if file.stat().st_size > MAX_REPORT_BYTES:
                complete = False
                continue
            suites = []
            counted = False
            for event, element in ElementTree.iterparse(file, events=("start", "end")):
                if element.tag in {"testsuite", "testsuites"}:
                    if event == "start":
                        suites.append((total, failed, skipped, errors))
                        continue
                    start, failures_before, skipped_before, errors_before = suites.pop()
                    case_errors = errors - errors_before
                    counts = {"tests": total - start, "failures": failed - failures_before - case_errors,
                              "errors": case_errors, "skipped": skipped - skipped_before, "disabled": 0}
                    if element.tag == "testsuite":
                        counted = True
                        if "tests" not in element.attrib:
                            complete = False
                    if any(key in element.attrib and element.get(key) != str(value) for key, value in counts.items()):
                        complete = False
                if event == "end" and element.tag == "testcase":
                    if not suites:
                        complete = False
                    total += 1
                    problem = element.find("failure")
                    if problem is None:
                        problem = element.find("error")
                        if problem is not None:
                            errors += 1
                    omitted = _case_skipped(element)
                    if problem is not None:
                        failed += 1
                        owner = (element.get("classname") or "").rsplit(".", 1)[-1]
                        name = f"{owner}.{element.get('name')}" if owner else str(element.get("name"))
                        text = problem.get("message") or (problem.text or "").strip().split("\n", 1)[0]
                        failures.append({"testName": name, "failureText": text})
                    elif omitted:
                        skipped += 1
                    elif element.get("name") and element.get("classname"):
                        passed_names.append(f"{element.get('classname')}.{element.get('name')}")
                    props = element.findall("./properties/property")
                    values = {p.get("name"): p.get("value") for p in props}
                    if len(values) != len(props) or any(element.find(tag) is not None for tag in ("flakyFailure", "flakyError", "rerunFailure", "rerunError")):
                        complete = False
                    attempt = values.get("tug.attempt") or ""
                    assertions.append({
                        "test": f"{element.get('classname')}.{element.get('name')}",
                        "attempt": int(attempt) if re.fullmatch(r"[1-9][0-9]{0,3}", attempt) else 0,
                        "environment": values.get("tug.environment"), "outcome": values.get("tug.outcome"),
                        "observations": _observations(values),
                        "result": FAILED if problem is not None else "skipped" if omitted else PASSED,
                    })
                    if not element.get("classname") or not element.get("name"):
                        complete = False
                    element.clear()
            complete = complete and counted
            read += 1
        except (OSError, ElementTree.ParseError):
            # Do not accept a partial test list from a malformed file.
            total, failed, skipped, errors, failure_count, pass_count = before
            del failures[failure_count:]
            del passed_names[pass_count:]
            del assertions[total:]
            complete = False
            continue
    if not read:
        return None
    return {"assertions": assertions, "complete": complete and not skipped and not failed,
            "inconsistent": not complete, "totalTestCount": total, "failedTests": failed,
            "passedTests": total - failed - skipped, "skippedTests": skipped,
            "testFailures": failures, "passedNames": passed_names}


def passing_tests(summary, output: str) -> tuple[str, ...]:
    """Accept a named list only when it agrees with the platform's pass count."""
    if not summary or summary.get("failedTests") or summary.get("inconsistent"):
        return ()
    names = summary.get("passedNames")
    if names is None:
        names = re.findall(r"(?m)^Test Case '([^'\r\n]+)' passed(?:[ .]|$)", output)
    if len(names) != summary.get("passedTests") or len(names) > 100_000:
        return ()
    return tuple(sorted(set(names)))


# --------------------------------------------------------------------- run


def preflight(profile: dict[str, Any]) -> str | None:
    """Why no step can run on this machine. None when they can."""
    if shutil.which("xcodebuild") is None:
        return "Xcode's `xcodebuild` is not on this machine"
    parts = checksprofile.destination_parts(profile["ios"]["destination"]) or {}
    if parts.get("platform") in checksprofile.SIMULATOR_RUNTIMES:
        try:
            done = subprocess.run(["xcrun", "simctl", "list", "devices", "available", "-j"], capture_output=True, text=True, timeout=60, check=False)
        except (OSError, subprocess.TimeoutExpired):
            return None  # not known: xcodebuild says it, if it is so
        found = checksprofile.simulators(done.stdout) if done.returncode == 0 else None
        if found is not None and checksprofile.matching_simulator(found, parts) is None:
            return f"no available simulator on this Mac matches the destination {profile['ios']['destination']}"
    return None


def _check_configuration(repo: Path, profile: dict[str, Any], only: tuple[str, ...]) -> None:
    """Never substitute a layered command for an approved checks profile."""
    if not apprepo.has_layered_config(repo):
        return
    from tugboat import detect, resolution, teamcopy

    if apprepo.lock_required(repo):
        from tugboat import configlock

        snapshot = configlock.run(repo, "frozen", platform=profile["platform"]).snapshot
    else:
        if teamcopy.read_state(repo) is not None:
            apprepo.require_legacy_action(repo)
        remote = detect.remote_address(repo)
        if remote is None:
            raise DataError("Cannot resolve check scope. Configure the application GitHub remote.")
        config = resolution.Configuration()
        config.refresh(repo, repo=remote.slug, platform=profile["platform"])
        snapshot = config.for_action()
    commands = {step.name: step.argv for step in checksprofile.steps(profile)}
    for definition in snapshot.effective:
        item = definition.item
        if item.kind == "command" and (not only or item.id in only) and commands[item.id] != item.command:
            raise DataError(f"command:{item.id} ({item.category}) {definition.path} and {checksprofile.FILE}: "
                            "commands differ. Reconcile the checks profile before running this step.")


def run(repo: Path, profile: dict[str, Any], repo_slug: str, *, only: tuple[str, ...] = (), minutes: float | None = None, say=print) -> list[Outcome]:  # noqa: ANN001
    """Run the profile's steps. A step that is not set up for this platform is left out."""
    _check_configuration(repo, profile, only)
    folder = _log_folder(repo_slug)
    folder.mkdir(parents=True, exist_ok=True)
    _prune_logs(folder)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    platform = profile["platform"]
    ready = prepare(repo, profile)
    reason = ready.reason
    if reason is None and ready.note:
        say(f"Using {ready.note}.")
    root = (repo / profile["android"]["gradle_wrapper"]).parent if platform == "android" else repo
    outcomes = []
    skip_tests = False
    for step in checksprofile.steps(profile):
        if step.argv is None or (only and step.name not in only):
            continue
        if skip_tests and step.name == "test":
            # The test command builds first and would fail the same way, after minutes. Not run, and not called failed.
            outcomes.append(Outcome(step.name, UNTESTED, "not run, because the build failed", None, None))
            say("test: untested, because the build failed.")
            continue
        if reason is not None:
            outcomes.append(Outcome(step.name, BLOCKED, reason, None, None))
            say(f"{step.name}: blocked, because {reason}.")
            continue
        missing = _device_missing(root) if platform == "android" and needs_device(step.argv) else None
        if missing is not None:
            outcomes.append(Outcome(step.name, BLOCKED, missing, None, None))
            say(f"{step.name}: blocked, because {missing}.")
            continue
        log = folder / f"{stamp}-{step.name}.log"
        bundle = folder / f"{stamp}-{step.name}.xcresult"
        argv = _with_bundle(step.argv, step.name, bundle) if platform == "ios" else step.argv
        limit = minutes if minutes is not None else DEFAULT_MINUTES[step.name]
        cleared = platform == "android" and step.name == "test" and clear_reports(root)
        say(f"{step.name}: running `{checksprofile.shell_line(step.argv)}`. The output goes to {log}.")
        code, seconds = _run(argv, repo, log, limit, ready.env)
        output = log.read_text(encoding="utf-8", errors="replace")
        if platform == "android":
            tests = junit_summary(root) if cleared else None
        else:
            tests = _xcresult_summary(bundle) if step.name == "test" and bundle.exists() else None
            shutil.rmtree(bundle, ignore_errors=True)
        status, summary = judge(step.name, code, output, repo, tests=tests, own=step.own, minutes=limit, platform=platform)
        selection = "selected steps" if only else "all configured steps"
        # Free-form arguments may contain credentials or prompt text.
        command = "custom command (arguments withheld)" if step.own else checksprofile.shell_line(step.argv)
        passed = passing_tests(tests, output) if step.name == "test" and status == PASSED else ()
        rows = tuple((tests or {}).get("assertions", ())) if platform == "android" else ()
        filtered = any(arg.startswith(("--tests", "-Pandroid.testInstrumentationRunnerArguments")) for arg in argv)
        complete = bool(rows and tests["complete"] and not filtered)
        outcomes.append(Outcome(step.name, status, summary, round(seconds), log, command, code, selection, passed, rows, complete))
        say(f"{step.name}: {status}{f'. {summary}' if summary else ''} ({round(seconds)} s)")
        if status == BLOCKED and step.name == "build":
            # A build that cannot run blocks what comes after it, for the same reason.
            reason = summary
        if status == FAILED and step.name == "build":
            skip_tests = True
        if step.name == "build" and status != FAILED:
            skip_tests = False
    return outcomes


# ------------------------------------------------------------------ record


def next_action(outcomes: list[Outcome]) -> str:
    statuses = [outcome.status for outcome in outcomes]
    if FAILED in statuses:
        return "Fix what failed, then run the checks again."
    if BLOCKED in statuses:
        reason = next(outcome.summary for outcome in outcomes if outcome.status == BLOCKED)
        return f"Repair what blocked the checks ({reason}), then run them again."
    if UNTESTED in statuses:
        return "Find out why a check could not tell its result, then run the checks again."
    return "Run the code analysis."


def held_task(repo: Path, address, key: str | None, *, exclusive_branch: bool = False):  # noqa: ANN001, ANN201
    """The task this machine holds in this repo: the one named, or the one the brief shows first. None when there is none."""
    from tugboat import brief, recordverify, recordstore, taskstart, taskstate

    now = brief.position(repo, address)
    if now is None:
        return None
    checked = recordverify.load(address)
    kept, _ = taskstate.within_window(checked.listing.records)
    by_task: dict[str, list] = {}
    for item in kept:
        if item.record["repo"].lower() == now.repo.lower():
            by_task.setdefault(recordstore.task_path(item.record["task"]), []).append(item)
    cutoff = taskstate.cutoff()
    states = [state for stored in by_task.values()
              if (state := taskstate.compute(stored, stored[0].record["task"], now.repo, evidence_cutoff=cutoff)) is not None]
    if key is not None:
        wanted = taskstart._task_of(key, address, repo)
        if exclusive_branch and any(s.task != wanted and s.branch == now.branch and s.claims for s in states):
            raise DataError("Multiple tasks share this branch. Use explicit paths without --key or --changes.")
        states = [state for state in states if state.task == wanted]
    mine = [shown for shown in brief.choose(states, now) if shown.mine]
    return (mine[0].state, now) if mine else None


def record(repo: Path, address, outcomes: list[Outcome], *, key: str | None = None, session: str | None = None, surface: str | None = None, candidate: str | None = None) -> str:  # noqa: ANN001
    """Record the results for the task this machine holds. Returns one sentence on what was recorded, or why nothing was."""
    from tugboat import recordcheck, teamcopy
    from tugboat.errors import TugError
    from tugboat.gitrun import GitError, git
    from tugboat.taskstart import _base_record

    if not outcomes:
        return "Nothing ran, so nothing was recorded."
    try:
        changed = git("status", "--porcelain", "--untracked-files=no", cwd=repo)
        commit = git("rev-parse", "HEAD", cwd=repo)
        branch = git("symbolic-ref", "--quiet", "--short", "HEAD", cwd=repo) if git("rev-parse", "--abbrev-ref", "HEAD", cwd=repo) != "HEAD" else None
    except GitError as error:
        return f"Not recorded: Git could not say where the repo stands ({error.reason})."
    if candidate and candidate != commit:
        return "Not recorded: the commit changed during the checks. Run tug checks run again."
    if changed:
        return "Not recorded: tracked files have changes that are not committed, and a result must describe a commit. Commit, then run the checks again."
    found = held_task(repo, address, key)
    if found is None:
        return "Not recorded: this machine holds no task in this repo. `tug task start` starts one."
    state, now = found
    app_state = teamcopy.read_state(repo)
    moment = datetime.now(timezone.utc)
    base = {**_base_record(records.REPORT, state.task, now.repo, state.platform, now.login or state.claims[0].author, now.machine, moment, contract=now.contract)}
    where = {"branch": branch, "commit": commit, "session": session, "surface": surface, "team_repo_revision": app_state["revision"]}

    from tugboat import agentlines

    taken = agentlines.take(repo)
    if taken.agent["produced"] and where["surface"] is None:
        # The lines were written in an agent tool: the event names it, as the format asks.
        where = {**where, "surface": taken.surface, "session": taken.session}

    from tugboat import taskreport
    from tugboat.strict_json import canonical_json

    names = next((item.passed_tests for item in outcomes if item.name == "test" and item.status == PASSED), ())
    index = sorted({taskreport.identity(name) for name in names})

    test = next((item for item in outcomes if item.name == "test" and item.assertions), None)
    artifact = None
    if test:
        artifact = {k: base[k] for k in ("id", "task", "repo")}
        artifact.update(commit=commit, assertions=list(test.assertions), complete=test.complete)
        if len(canonical_json(artifact)) > 8_000_000:
            artifact = None

    def summary(item, with_summaries):
        text = item.summary if with_summaries else None
        if item.name == "test" and artifact:
            text = f"{(text or '')[:800]} [assertions {taskreport.identity(artifact)}]".strip()
        if item.name == "test" and index:
            return f"{(text or '')[:900]} [test-index {taskreport.identity(index)}]".strip()
        return text

    def write(with_summaries: bool) -> None:
        report = {**base, **where, "report": records.CHECKS, "checks": [
            {"name": item.name, "status": item.status, "summary": summary(item, with_summaries), "seconds": item.seconds} for item in outcomes
        ]}
        stored = recordcheck.write(address, report)
        event = {
            **_base_record(records.EVENT, state.task, now.repo, state.platform, base["author"], now.machine, moment, contract=now.contract),
            **where,
            "step": records.CHECKS_RUN,
            "results": [{"name": item.name, "status": item.status, "summary": (item.summary[:297] + "...") if with_summaries and item.summary and len(item.summary) > 300 else (item.summary if with_summaries else None), "report": stored.record["id"]} for item in outcomes],
            "next_action": next_action(outcomes),
            "agent": taken.agent,
        }
        recordcheck.write(address, event)
        notes = []
        if artifact:
            try:
                folder = taskreport.directory(address, state.task, now.repo)
                taskreport.save(folder / (report["id"] + ".assertions.json"), canonical_json(artifact), once=True)
            except (OSError, TugError):
                notes.append("Assertion evidence unavailable. Repeat the test step.")
        if index:
            try:
                folder = taskreport.directory(address, state.task, now.repo)
                taskreport.save(folder / (report["id"] + ".tests.json"), canonical_json(index), once=True)
            except (OSError, TugError):
                notes.append("Named test evidence unavailable. Repeat the test step before verification.")
        for outcome in outcomes:
            if outcome.command:
                result = f"exit {outcome.exit_code}" if outcome.exit_code is not None else "timeout"
                log = outcome.log.name if outcome.log else "unavailable"
                notes.append(f"{outcome.name} · {outcome.selection} · {outcome.command} · {result} · log {log}")
        taskreport.refresh(address, report, repo=repo, notes=notes)

    try:
        write(True)
        note = ""
    except recordcheck.Refused:
        write(False)  # the output quoted something that looks like a secret: the results are kept without their words
        note = " The summaries were left out, because one held what looks like a secret; the logs on this machine have them."
    return f"Recorded for {state.task['key']} at commit {commit[:12]}: a checks report and a \"checks-run\" event, on this machine until they are published.{note}"
