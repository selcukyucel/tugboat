"""Store and privacy checks: what a change does to what the App Store and Google Play see (REQ-G34M-35, D12).

Tugboat compares a candidate with its base and reads the files the stores
look at: on iOS the `Info.plist` files, the `INFOPLIST_KEY_` build settings
in `project.pbxproj`, the `*.entitlements` files, and the privacy manifests
(`PrivacyInfo.xcprivacy`); on Android the `AndroidManifest.xml` files and
the network security configuration under `res/xml/`. It also reads the SDKs
the change adds.

Each change that needs a person to do something outside the code, such as
update the App Store privacy details or the Play data safety form, is an
advisory finding of the code analysis. Nothing is blocked. Google Play's
data safety form is not in the repo, and a library can add permissions that
only the merged manifest of a build shows: each finding says what to check.
"""

from __future__ import annotations

import plistlib
import re
from pathlib import Path
from typing import Any, NamedTuple

from tugboat.gitrun import GitError, git

SKIPPED_FOLDERS = frozenset({"Pods", "Carthage", "node_modules", "build", ".build", "DerivedData", "vendor"})
CODE_SUFFIXES = (".swift", ".m", ".mm", ".c", ".h")
_USAGE_KEY = re.compile(r"^(?:NS\w+|NFCReader)UsageDescription$")
_PBX_USAGE = re.compile(r"\bINFOPLIST_KEY_((?:NS\w+|NFCReader)UsageDescription)\s*=")
_USES_PERMISSION = re.compile(r"<uses-permission(?:-sdk-23)?\b([^>]*)>", re.S)
_NAME = re.compile(r"""android:name\s*=\s*["']([^"']+)["']""")
_REMOVE = re.compile(r"""tools:node\s*=\s*["']remove["']""")
_CLEARTEXT = re.compile(r"""android:usesCleartextTraffic\s*=\s*["']true["']""")
_SERVICE_TYPE = re.compile(r"""android:foregroundServiceType\s*=\s*["']([^"']+)["']""")
_CLEARTEXT_CONFIG = re.compile(r"""cleartextTrafficPermitted\s*=\s*["']true["']""")

# Runtime ("dangerous") permissions: the app must ask for each, and the data safety form may need to name the data.
DANGEROUS = frozenset(
    "android.permission." + name
    for name in (
        "READ_CALENDAR WRITE_CALENDAR CAMERA READ_CONTACTS WRITE_CONTACTS GET_ACCOUNTS ACCESS_FINE_LOCATION ACCESS_COARSE_LOCATION "
        "RECORD_AUDIO READ_PHONE_STATE READ_PHONE_NUMBERS CALL_PHONE ANSWER_PHONE_CALLS ADD_VOICEMAIL USE_SIP BODY_SENSORS "
        "RECEIVE_WAP_PUSH RECEIVE_MMS READ_EXTERNAL_STORAGE WRITE_EXTERNAL_STORAGE ACCESS_MEDIA_LOCATION ACTIVITY_RECOGNITION "
        "BLUETOOTH_SCAN BLUETOOTH_CONNECT BLUETOOTH_ADVERTISE UWB_RANGING NEARBY_WIFI_DEVICES POST_NOTIFICATIONS READ_MEDIA_IMAGES "
        "READ_MEDIA_VIDEO READ_MEDIA_AUDIO READ_MEDIA_VISUAL_USER_SELECTED"
    ).split()
)
# Permissions Google Play restricts: the Play Console needs a declaration, or the app is refused.
RESTRICTED = frozenset(
    "android.permission." + name
    for name in (
        "ACCESS_BACKGROUND_LOCATION BODY_SENSORS_BACKGROUND READ_SMS SEND_SMS RECEIVE_SMS READ_CALL_LOG WRITE_CALL_LOG "
        "PROCESS_OUTGOING_CALLS QUERY_ALL_PACKAGES MANAGE_EXTERNAL_STORAGE REQUEST_INSTALL_PACKAGES SYSTEM_ALERT_WINDOW "
        "SCHEDULE_EXACT_ALARM USE_EXACT_ALARM USE_FULL_SCREEN_INTENT REQUEST_IGNORE_BATTERY_OPTIMIZATIONS BIND_ACCESSIBILITY_SERVICE "
        "BIND_VPN_SERVICE"
    ).split()
) | {"com.google.android.gms.permission.AD_ID"}
# SDKs known to collect data, matched by a word in the package's name or address. The list is short, and a match can be wrong.
DATA_SDKS = (
    "firebase", "crashlytics", "googleanalytics", "google-mobile-ads", "googlemobileads", "play-services-ads", "play-services-analytics",
    "play-services-measurement", "facebook", "fbsdk", "adjust", "appsflyer", "amplitude", "mixpanel", "sentry", "onesignal", "embrace",
    "braze", "segment", "datadog", "newrelic", "bugsnag", "instabug", "revenuecat", "branch-sdk", "io.branch",
)
# Apple's required-reason APIs, by the names code uses for them. A match by name can be wrong both ways.
REASON_APIS = {
    "NSPrivacyAccessedAPICategoryUserDefaults": ("user defaults", re.compile(r"\b(?:NS)?UserDefaults\b|@AppStorage\b")),
    "NSPrivacyAccessedAPICategoryFileTimestamp": ("file timestamps", re.compile(
        r"\b(?:NSFileCreationDate|NSFileModificationDate|creationDateKey|contentModificationDateKey|attributesOfItem|getattrlist)\b|\b[fl]?stat\(")),
    "NSPrivacyAccessedAPICategorySystemBootTime": ("system boot time", re.compile(r"\b(?:systemUptime|mach_absolute_time)\b")),
    "NSPrivacyAccessedAPICategoryDiskSpace": ("disk space", re.compile(
        r"\b(?:volumeAvailableCapacity\w*|volumeTotalCapacity\w*|NSFileSystemFreeSize|NSFileSystemSize|systemFreeSize|statv?fs)\b")),
    "NSPrivacyAccessedAPICategoryActiveKeyboards": ("active keyboards", re.compile(r"\bactiveInputModes\b")),
}
IOS_PRIVACY = "App Store Connect, App Privacy"
PLAY_FORM = "the Play Console data safety form"


class Item(NamedTuple):
    severity: str | None  # high, medium, or low for a finding; None when it is only reported
    path: str
    title: str
    detail: str


# ------------------------------------------------------------------ reading


def _skipped(path: str) -> bool:
    return any(part in SKIPPED_FOLDERS for part in path.split("/")[:-1])


def _show(repo: Path, revision: str, path: str) -> str | None:
    try:
        return git("show", f"{revision}:{path}", cwd=repo)
    except GitError:
        return None


def _plist(text: str | None) -> dict[str, Any] | None:
    if text is None:
        return None
    try:
        data = plistlib.loads(text.encode("utf-8"))
    except Exception:  # noqa: BLE001 - plistlib raises several kinds for a file it cannot read
        return {}
    return data if isinstance(data, dict) else {}


def _words(key: str) -> str:
    """NSLocationWhenInUseUsageDescription -> "location when in use"."""
    core = key.removeprefix("NS").removesuffix("UsageDescription")
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", core).lower()


# ------------------------------------------------------------------------ iOS


def _usage_keys(path: str, text: str | None) -> set[str]:
    if text is None:
        return set()
    if path.endswith(".pbxproj"):
        return set(_PBX_USAGE.findall(text))
    data = _plist(text) or {}
    return {key for key in data if isinstance(key, str) and _USAGE_KEY.match(key)}


def _info_plist(path: str, before: str | None, after: str | None) -> list[Item]:
    items = []
    old, new = _usage_keys(path, before), _usage_keys(path, after)
    for key in sorted(new - old):
        tracking = key == "NSUserTrackingUsageDescription"
        items.append(Item(
            "medium" if tracking else "low", path, f"The app will ask for {_words(key)} ({key})",
            ("The app will ask the user for permission to track them across other companies' apps and websites. "
             f"In {IOS_PRIVACY}, the data used to track must be declared, and the privacy manifest must say NSPrivacyTracking."
             if tracking else
             f"Check that the text says why the app needs it, and, when the app collects the data, update {IOS_PRIVACY}."),
        ))
    for key in sorted(old - new):
        items.append(Item(None, path, f"The app no longer asks for {_words(key)} ({key})", f"{IOS_PRIVACY} may now name data the app does not collect."))
    if path.endswith(".pbxproj"):
        return items
    was, now = _plist(before) or {}, _plist(after) or {}
    modes = set(now.get("UIBackgroundModes") or []) - set(was.get("UIBackgroundModes") or [])
    for mode in sorted(str(mode) for mode in modes):
        items.append(Item("low", path, f"Adds the background mode {mode}",
                          "App Review checks that the app uses it for what it is for. Say why in the review notes when it is not clear."))
    for flag in ("NSAllowsArbitraryLoads", "NSAllowsArbitraryLoadsInWebContent", "NSAllowsArbitraryLoadsForMedia"):
        if _ats(now).get(flag) is True and _ats(was).get(flag) is not True:
            items.append(Item("medium", path, f"Turns off App Transport Security ({flag})",
                              "Connections without TLS are allowed. App Review asks for a reason. Prefer an exception for one domain."))
    for domain in sorted(_insecure_domains(now) - _insecure_domains(was)):
        items.append(Item("low", path, f"Allows plain HTTP to {domain}", "An App Transport Security exception. Check that the domain cannot serve HTTPS."))
    return items


def _ats(data: dict[str, Any]) -> dict[str, Any]:
    found = data.get("NSAppTransportSecurity")
    return found if isinstance(found, dict) else {}


def _insecure_domains(data: dict[str, Any]) -> set[str]:
    domains = _ats(data).get("NSExceptionDomains")
    if not isinstance(domains, dict):
        return set()
    return {str(name) for name, value in domains.items() if isinstance(value, dict) and value.get("NSExceptionAllowsInsecureHTTPLoads") is True}


def _entitlements(path: str, before: str | None, after: str | None) -> list[Item]:
    old, new = set(_plist(before) or {}), set(_plist(after) or {})
    return [
        Item("low", path, f"Adds the entitlement {key}",
             "The capability must be on the app's identifier in the Apple Developer account and in its provisioning profile. "
             "Some, such as HealthKit or Family Controls, need App Review notes or Apple's approval.")
        for key in sorted(str(key) for key in new - old)
    ]


def _manifest_parts(data: dict[str, Any]) -> tuple[bool, set[str], set[str], set[str]]:
    def values(key: str, field: str) -> set[str]:
        found = data.get(key)
        return {str(item.get(field)) for item in found if isinstance(item, dict) and item.get(field)} if isinstance(found, list) else set()

    domains = data.get("NSPrivacyTrackingDomains")
    return (
        data.get("NSPrivacyTracking") is True,
        {str(domain) for domain in domains} if isinstance(domains, list) else set(),
        values("NSPrivacyCollectedDataTypes", "NSPrivacyCollectedDataType"),
        values("NSPrivacyAccessedAPITypes", "NSPrivacyAccessedAPIType"),
    )


def _privacy_manifest(path: str, before: str | None, after: str | None) -> list[Item]:
    if after is None:
        return [Item("medium", path, "Removes a privacy manifest",
                     "App Store Connect refuses an upload whose code uses a required-reason API that no privacy manifest declares. "
                     "Check that another manifest covers what this one declared.")]
    was = _manifest_parts(_plist(before) or {}) if before is not None else (False, set(), set(), set())
    now = _manifest_parts(_plist(after) or {})
    items = [] if before is not None else [Item(None, path, "Adds a privacy manifest", "Good. What it declares is listed below.")]
    if now[0] and not was[0]:
        items.append(Item("medium", path, "The privacy manifest now says the app tracks (NSPrivacyTracking)",
                          f"The app must ask through App Tracking Transparency before it tracks, and {IOS_PRIVACY} must say so."))
    for domain in sorted(now[1] - was[1]):
        items.append(Item("low", path, f"Adds the tracking domain {domain}", "iOS blocks connections to it until the user allows tracking."))
    for kind in sorted(now[2] - was[2]):
        items.append(Item("low", path, f"Declares a new collected data type: {kind.removeprefix('NSPrivacyCollectedDataType')}",
                          f"Update {IOS_PRIVACY} to match."))
    for category in sorted(now[3] - was[3]):
        items.append(Item(None, path, f"Declares the required-reason API {category.removeprefix('NSPrivacyAccessedAPICategory')}",
                          "Check that the reason code fits what the app does."))
    return items


def _declared_categories(repo: Path, revision: str) -> set[str]:
    found: set[str] = set()
    for path in git("ls-tree", "-r", "--name-only", revision, cwd=repo).splitlines():
        if path.endswith(".xcprivacy") and not _skipped(path):
            found |= _manifest_parts(_plist(_show(repo, revision, path)) or {})[3]
    return found


def _reason_apis(repo: Path, base: str, head: str, paths: list[str]) -> list[Item]:
    code = [path for path in paths if path.endswith(CODE_SUFFIXES) and not _skipped(path)
            and not any(part.endswith("Tests") for part in path.split("/")[:-1])]
    if not code:
        return []
    used: dict[str, str] = {}  # category -> the first file that uses it
    current = None
    for line in git("diff", "--no-color", "-U0", "--no-renames", "--no-ext-diff", "--src-prefix=a/", "--dst-prefix=b/", base, head, "--", *code, cwd=repo, timeout=60.0).splitlines():
        if line.startswith("+++ "):
            current = line[6:] if line.startswith("+++ b/") else None
        elif line.startswith("+") and current:
            for category, (_, pattern) in REASON_APIS.items():
                if category not in used and pattern.search(line):
                    used[category] = current
    if not used:
        return []
    declared = _declared_categories(repo, head)
    return [
        Item("medium", path, f"The change uses a required-reason API ({REASON_APIS[category][0]}) that no privacy manifest declares",
             f"Declare {category} with its reason in the app's PrivacyInfo.xcprivacy, or App Store Connect refuses the upload. "
             "Tugboat matched the API by its name, so this can be wrong.")
        for category, path in sorted(used.items())
        if category not in declared
    ]


# -------------------------------------------------------------------- Android


def _permissions(text: str | None) -> set[str]:
    if text is None:
        return set()
    found = set()
    for attributes in _USES_PERMISSION.findall(text):
        name = _NAME.search(attributes)
        if name and not _REMOVE.search(attributes):
            found.add(name.group(1))
    return found


def _service_types(text: str | None) -> set[str]:
    return {kind for value in _SERVICE_TYPE.findall(text or "") for kind in value.split("|") if kind}


def _android_manifest(path: str, before: str | None, after: str | None) -> list[Item]:
    items = []
    old, new = _permissions(before), _permissions(after)
    for name in sorted(new - old):
        short = name.rsplit(".", 1)[-1]
        if short.startswith("FOREGROUND_SERVICE_"):
            items.append(Item(None, path, f"Adds the permission {short}", "The foreground service type it is for needs a declaration in the Play Console."))
        elif name in RESTRICTED:
            items.append(Item("medium", path, f"Adds the permission {short}, which Google Play restricts",
                              f"The Play Console needs a declaration for it before the release, and {PLAY_FORM} may change."))
        elif name in DANGEROUS:
            items.append(Item("low", path, f"Adds the runtime permission {short}",
                              f"The app must ask the user for it. When the app collects or shares the data, update {PLAY_FORM}."))
        else:
            items.append(Item(None, path, f"Adds the permission {short}", "A normal permission: the user is not asked."))
    for name in sorted(old - new):
        items.append(Item(None, path, f"Removes the permission {name.rsplit('.', 1)[-1]}", f"{PLAY_FORM.capitalize()} may now name data the app does not collect."))
    if after is not None and _CLEARTEXT.search(after) and not _CLEARTEXT.search(before or ""):
        items.append(Item("medium", path, "Allows plain HTTP for the whole app (usesCleartextTraffic)",
                          "Prefer a network security configuration that allows it for one domain only."))
    for kind in sorted(_service_types(after) - _service_types(before)):
        items.append(Item("low", path, f"Adds a foreground service of type {kind}",
                          "The Play Console needs a declaration of each foreground service type, with a video when it asks for one."))
    return items


def _network_config(path: str, before: str | None, after: str | None) -> list[Item]:
    if after is not None and _CLEARTEXT_CONFIG.search(after) and not _CLEARTEXT_CONFIG.search(before or ""):
        return [Item("medium", path, "The network security configuration allows plain HTTP (cleartextTrafficPermitted)",
                     "Check that it is for named domains only, and that each cannot serve HTTPS.")]
    return []


# ----------------------------------------------------------------------- SDKs


def _data_sdk(name: str, location: str | None) -> bool:
    text = f"{name} {location or ''}".lower()
    return any(word in text for word in DATA_SDKS)


def _sdks(repo: Path, base: str, head: str) -> list[Item]:
    from tugboat import depcheck

    items = []
    for dependency in depcheck.added(repo, base, head):
        android = dependency.ecosystem == "maven"
        form = PLAY_FORM if android else IOS_PRIVACY
        if _data_sdk(dependency.name, dependency.location):
            where = "its documentation" if android else "its own privacy manifest"
            items.append(Item("low", dependency.path, f"Adds {dependency.name}, an SDK known to collect data",
                              f"Update {form} for what it collects: {where} says what that is."))
        else:
            extra = " A library can also add permissions that only the merged manifest of a build shows." if android else ""
            items.append(Item(None, dependency.path, f"Adds {dependency.name}", f"Check whether it collects data, for {form}.{extra}"))
    return items


# ---------------------------------------------------------------------- check


def check(repo: Path, base: str, head: str = "HEAD") -> list[Item]:
    """What the change from base to head does to what the stores see. Raises GitError when the revisions cannot be read."""
    paths = [path for path in git("diff", "--name-only", "--no-renames", base, head, cwd=repo).splitlines() if path and not _skipped(path)]
    items: list[Item] = []
    for path in paths:
        name = path.rsplit("/", 1)[-1]
        reader = None
        if name == "Info.plist" or name.endswith("-Info.plist") or name == "project.pbxproj":
            reader = _info_plist
        elif name.endswith(".entitlements"):
            reader = _entitlements
        elif name.endswith(".xcprivacy"):
            reader = _privacy_manifest
        elif name == "AndroidManifest.xml":
            reader = _android_manifest
        elif "/res/xml/" in f"/{path}" and name.endswith(".xml"):
            reader = _network_config
        if reader is not None:
            items += reader(path, _show(repo, base, path), _show(repo, head, path))
    items += _reason_apis(repo, base, head, paths)
    items += _sdks(repo, base, head)
    return items


def findings(items: list[Item]) -> list[dict[str, Any]]:
    """The code analysis findings, in the format of its report."""
    return [
        {"severity": item.severity, "title": f"Store and privacy: {item.title}"[:200], "detail": item.detail, "path": item.path, "line": None, "rule": None}
        for item in items
        if item.severity is not None
    ]


def describe(items: list[Item]) -> list[str]:
    lines = []
    for item in items:
        mark = f"finding ({item.severity})" if item.severity else "reported"
        lines.append(f"- {item.path}: {item.title}. {item.detail} [{mark}]")
    return lines


def render() -> str:
    """The part of the instruction file about the stores."""
    return (
        "## Store and privacy\n\n"
        "When you add a permission, a usage description, an entitlement, a background mode, a foreground service, or an SDK, "
        "or change a privacy manifest, tell the developer: the App Store privacy details or the Play data safety form may need an update. "
        "When code you add uses a required-reason API, such as UserDefaults, declare it in the app's PrivacyInfo.xcprivacy. "
        "`tug store check` lists what a change does to what the stores see. The code analysis reports the same.\n"
    )
