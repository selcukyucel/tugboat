"""Plan a new application, product or organisation before there is code.

The interview keeps private answers on this machine. Proposals are read from the
answers each time, so changing one answer changes only what depends on it.
Nothing here writes guidance or configuration, approves anything or contacts a
server. A suggested template value stays a suggestion however often it is read.
"""

from __future__ import annotations

import argparse
import os
import shlex
import tempfile
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from tugboat import apprepo, bootstrap_source, checksprofile, layers, paths, prompts, team_repo
from tugboat.errors import DataError, TugError
from tugboat.gitrun import GitError, git
from tugboat.strict_json import parse_json, pretty_json, read_json_file
from tugboat.validate import validate_slug

SCHEMA = "tug.interview/1"
TEMPLATE_SCHEMA = "tug.interview-templates/1"
SCOPES = {
    "app": "One application",
    "product": "A product shared by several applications",
    "organisation": "Standards for an organisation",
}
# answered states. A suggestion is never a choice, and a choice is never an approval.
PROVISIONAL, APPROVED, SUGGESTED, UNKNOWN, SKIPPED = "provisional", "approved", "suggested", "unknown", "skipped"
STATES = (PROVISIONAL, APPROVED, SUGGESTED, UNKNOWN, SKIPPED)
LABELS = {PROVISIONAL: "provisional choice", APPROVED: "decided, not verified", SUGGESTED: "suggested example",
          UNKNOWN: "not known yet", SKIPPED: "skipped"}
WORDS = {"unknown": UNKNOWN, "skip": SKIPPED, "template": SUGGESTED}
RESOLUTIONS = ("keep", "change", "later")
MAX_TEXT = 500
MAX_FILES_SHOWN = 3
NOBODY = frozenset({"nobody", "no one", "noone", "none", "n/a", "na", "tbd", "?", "-"})
# Code cannot verify these. A person confirms them once code exists.
CONFIRMED_BY_PERSON = ("architecture", "test_command")
# (platform, files, dependency that shows it)
_DEPENDENCIES = (
    ("backend", "*package.json", '"(express|fastify|koa|hono|@nestjs/core)"[[:space:]]*:'),
    ("web", "*package.json", '"(react-dom|next|vue|svelte|@angular/core)"[[:space:]]*:'),
    ("backend", "*requirements*.txt", "^(django|Django|flask|Flask|fastapi)([^A-Za-z0-9_-]|$)"),
    ("backend", "*pyproject.toml", "[\"'](django|Django|flask|Flask|fastapi)([^A-Za-z0-9_-]|$)"),
    ("backend", "*go.mod", "github.com/(gin-gonic/gin|labstack/echo|gofiber/fiber|go-chi/chi)"),
    ("backend", "*pom.xml", "spring-boot"),
    ("backend", "*build.gradle*", "org.springframework.boot|io.ktor.server|ktor-server"),
    ("backend", "*Gemfile", "^[[:space:]]*gem [\"'](rails|sinatra)[\"']"),
    ("backend", "*Package.swift", "vapor/vapor"),
)


@dataclass(frozen=True)
class Question:
    id: str
    text: str
    why: str
    scopes: tuple[str, ...]
    kind: str = "text"  # text, one or many
    options: tuple[tuple[str, str], ...] = ()
    deeper: bool = False
    shared: bool = False  # a later interview can reuse the answer


ALL = tuple(SCOPES)
APPS = ("app", "product")
QUESTIONS = (
    Question("team", "Who works on it?", "A solo maintainer needs no separate approver or owner.", APPS, "one",
             (("solo", "Only me"), ("team", "One team"), ("teams", "Several teams"))),
    Question("platforms", "Which platforms do you intend to build for?",
             "Platforms decide which rules and questions apply.", ALL, "many",
             (("ios", "iOS"), ("android", "Android"), ("web", "Web"), ("backend", "Backend")), shared=True),
    Question("boundaries", "What does the product do, and what is outside it?",
             "Boundaries decide which knowledge belongs to it.", ("product",)),
    Question("ios_ui", "How will the iOS screens be built?",
             "An iOS interface choice becomes a decision record.", APPS, "one",
             (("swiftui", "SwiftUI"), ("uikit", "UIKit"), ("both", "Both"))),
    Question("android_ui", "How will the Android screens be built?",
             "An Android interface choice becomes a decision record.", APPS, "one",
             (("compose", "Jetpack Compose"), ("views", "XML views"), ("both", "Both"))),
    Question("tooling", "Which coding tools will you use?", "Tools decide which hooks and skills to check.", ALL,
             "many", (("claude-code", "Claude Code"), ("codex", "Codex"), ("copilot-cli", "GitHub Copilot CLI"),
                      ("copilot-vscode", "GitHub Copilot in VS Code")), shared=True),
    Question("test_command", "Which command runs the tests? Name it only if you know it.",
             "A project command is added only after code shows that it works.", ("app",)),
    Question("release_review", "Who reviews a release before it ships?",
             "Release review becomes a proposed rule.", ALL, "one",
             (("one", "One reviewer"), ("two", "Two reviewers"), ("none", "No review yet")), shared=True),
    Question("sensitive_data", "Which sensitive data will it handle?",
             "Sensitive data needs an accountable owner. Tugboat states no legal duty.", ALL, "many",
             (("personal", "Personal details"), ("payment", "Payment data"), ("health", "Health data"),
              ("none", "None of these")), shared=True),
    Question("owner", "Who approves changes to this guidance?",
             "A proposal stays pending without an owner.", ALL),
    Question("security_owner", "Who is accountable for the sensitive data?",
             "The sensitive data proposal stays pending without an owner.", ALL, shared=True),
    Question("architecture", "Which other architecture choice have you made?",
             "A stated choice becomes a decision record.", APPS, deeper=True),
    Question("done", "When is a change finished?", "A definition of done becomes a proposed rule.", ALL, deeper=True),
)
BY_ID = {question.id: question for question in QUESTIONS}


# ------------------------------------------------------------------- record


def templates() -> tuple[str, dict]:
    data = parse_json(resources.files("tugboat").joinpath("interview-templates.json").read_text(encoding="utf-8"))
    if data.get("schema") != TEMPLATE_SCHEMA:
        raise DataError("Unsupported interview templates. Check the Tugboat installation.")
    return data["version"], data["scopes"]


def store(name: str) -> Path:
    return paths.tug_home() / "interviews" / (validate_slug(name, "interview name") + ".json")


def new_record(name: str, scope: str, parent: str | None = None) -> dict:
    return {"schema": SCHEMA, "name": name, "scope": scope, "templates": templates()[0], "parent": parent,
            "folder": None, "deeper": False, "answers": {}, "resolutions": {}}


def _text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_TEXT or not value.isprintable():
        raise DataError(f"{label}: write one line of at most {MAX_TEXT} characters")
    return value.strip()


def _value(question: Question, value: object):
    if question.kind == "text":
        return _text(value, question.id)
    allowed = [option for option, _ in question.options]
    if question.kind == "one":
        if value not in allowed:
            raise DataError(f"{question.id}: choose one of {', '.join(allowed)}")
        return value
    if not isinstance(value, list) or set(value) - set(allowed) or (len(value) > 1 and "none" in value):
        raise DataError(f"{question.id}: choose from {', '.join(allowed)}. none cannot be combined")
    return [option for option in allowed if option in value]


def load(name: str) -> dict | None:
    path = store(name)
    if not os.path.lexists(path):
        return None
    broken = f"The saved interview {path} cannot be read. Run tug bootstrap interview discard --name {name}."
    if path.is_symlink():
        raise DataError(broken)
    try:
        data = read_json_file(path, max_bytes=65536)
        if (set(data) != set(new_record(name, "app")) or data["schema"] != SCHEMA or data["name"] != name
                or data["scope"] not in SCOPES):
            raise DataError(broken)
        for key, answer in data["answers"].items():
            question = BY_ID[key]
            if answer["state"] not in STATES:
                raise DataError(broken)
            if "value" in answer:
                _value(question, answer["value"])
        if data["parent"] is not None:
            validate_slug(data["parent"], "interview name")
    except (KeyError, TypeError, AttributeError, OSError, DataError) as error:
        raise DataError(broken) from error
    return data


def save(record: dict) -> None:
    path = store(record["name"])
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        handle, temporary = tempfile.mkstemp(dir=path.parent)
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                stream.write(pretty_json(record))
            os.replace(temporary, path)
        finally:
            Path(temporary).unlink(missing_ok=True)
    except OSError as error:
        raise TugError(f"Cannot save the interview. {error}") from error


# ------------------------------------------------------------------- answers


def _inherited(record: dict) -> dict[str, tuple[str, dict]]:
    """Shared answers of the earlier interviews, nearest first."""
    found, seen, name = {}, {record["name"]}, record["parent"]
    while name and name not in seen:
        seen.add(name)
        earlier = load(name)
        if not earlier:
            break
        for key, answer in earlier["answers"].items():
            if BY_ID[key].shared and "value" in answer:
                found.setdefault(key, (name, answer))
        name = earlier["parent"]
    return found


def _known(record: dict) -> dict[str, dict]:
    answers = {key: answer for key, (_, answer) in _inherited(record).items()}
    answers.update(record["answers"])
    return answers


def applies(question: Question, record: dict, answers: dict[str, dict]) -> bool:
    if record["scope"] not in question.scopes or (question.deeper and not record["deeper"]):
        return False

    def value(key):
        return answers.get(key, {}).get("value")

    platforms = value("platforms") or []
    solo = record["scope"] != "organisation" and value("team") == "solo"
    if question.id == "ios_ui":
        return "ios" in platforms
    if question.id == "android_ui":
        return "android" in platforms
    if question.id == "owner":
        return not solo
    if question.id == "security_owner":
        sensitive = value("sensitive_data") or []
        return not solo and bool(sensitive) and sensitive != ["none"]
    return True


def current(record: dict) -> dict[str, dict]:
    """The answers that count now. An answer whose question no longer applies is kept but ignored."""
    answers = _known(record)
    return {question.id: answers[question.id] for question in QUESTIONS
            if question.id in answers and applies(question, record, answers)}


def pending_questions(record: dict) -> list[Question]:
    answers = _known(record)
    return [question for question in QUESTIONS
            if question.id not in answers and applies(question, record, answers)]


def answer(record: dict, key: str, given: str, reference: str | None = None) -> None:
    """Record one answer. `given` is a word such as unknown, or the value itself."""
    question = BY_ID.get(key)
    if not question:
        raise DataError(f"Unknown question {key}. Questions are " + ", ".join(BY_ID) + ".")
    if record["scope"] not in question.scopes:
        raise DataError(f"{key} is not asked for {record['scope']}.")
    given = given.strip()
    state = WORDS.get(given.lower())
    if state and reference is not None:
        raise DataError(f"{key}: a reference needs an answer of your own, not {given.lower()}.")
    if key in ("owner", "security_owner") and given.lower().strip(" .") in NOBODY:
        raise DataError(f"{key}: name a person or group. Say unknown if nobody is accountable yet.")
    if state == SUGGESTED:
        suggestion = templates()[1][record["scope"]].get(key)
        if not suggestion:
            raise DataError(f"No template suggests an answer for {key}. Answer, skip or say unknown.")
        record["answers"][key] = {"state": SUGGESTED, "value": _value(question, suggestion)}
        return
    if state:
        record["answers"][key] = {"state": state}
        return
    value = [item for item in given.replace(" ", "").split(",") if item] if question.kind == "many" else given
    entry = {"state": PROVISIONAL, "value": _value(question, value)}
    if reference is not None:
        entry = {"state": APPROVED, "value": entry["value"], "reference": _text(reference, f"{key} reference")}
    record["answers"][key] = entry
    if question.deeper:
        record["deeper"] = True


def shown(question: Question, entry: dict) -> str:
    if "value" not in entry:
        return LABELS[entry["state"]]
    labels, value = dict(question.options), entry["value"]
    values = value if isinstance(value, list) else [value]
    text = ", ".join(str(labels.get(item, item)) for item in values) or "none chosen"
    note = f" per {entry['reference']}" if entry.get("reference") else ""
    return f"{text} ({LABELS[entry['state']]}{note})"


# ------------------------------------------------------------------- proposals


@dataclass(frozen=True)
class Proposal:
    title: str
    kind: str
    layer: str
    question: str
    entry: dict
    owner: str | None

    @property
    def status(self) -> str:
        if not self.owner:
            suggestion = f"{LABELS[SUGGESTED]}, " if self.entry["state"] == SUGGESTED else ""
            return suggestion + "pending, no owner"
        return LABELS[self.entry["state"]]


_LAYER = {"app": "project", "product": "team", "organisation": "organisation"}
# question: (title, resource kind)
_PROPOSED = {
    "boundaries": ("Product boundaries", "knowledge"),
    "ios_ui": ("iOS interface approach", "decision"),
    "android_ui": ("Android interface approach", "decision"),
    "architecture": ("Architecture choice", "decision"),
    "test_command": ("Test command", "command"),
    "release_review": ("Release review", "rule"),
    "sensitive_data": ("Handling of sensitive data", "rule"),
    "done": ("Definition of done", "rule"),
}


def owner_of(record: dict, key: str, answers: dict[str, dict]) -> str | None:
    if record["scope"] != "organisation" and answers.get("team", {}).get("value") == "solo":
        return "you"
    who = answers.get("security_owner" if key == "sensitive_data" else "owner", {})
    return who.get("value") if who.get("state") in (PROVISIONAL, APPROVED) else None


def proposals(record: dict) -> list[Proposal]:
    answers, found = current(record), []
    for key, (title, kind) in _PROPOSED.items():
        entry = answers.get(key)
        if not entry or "value" not in entry or entry["value"] in (["none"], [], "none"):
            continue
        found.append(Proposal(title, kind, _LAYER[record["scope"]], key, entry, owner_of(record, key, answers)))
    return found


def setup_steps(record: dict) -> list[str]:
    name, scope = record["name"], record["scope"]
    if scope == "app":
        solo = current(record).get("team", {}).get("value") == "solo"
        steps = ["Create the application repository if it does not exist."]
        steps.append("Run tug init --solo --preview in it. Add shared sources later, when someone else needs them."
                     if solo else "Run tug layer new project --id NAME --preview in it.")
        return steps
    if scope == "product":
        return ["Run tug layer new team FOLDER --id NAME --format layered --preview for a new empty repository.",
                "Add a Project in each application when it has its own commands.",
                "When two applications have code, compare one feature with tug bootstrap team FILE."]
    return ["Run tug layer new organisation FOLDER --id NAME --preview for a new empty repository.",
            f"Plan each team later: tug bootstrap interview --name TEAM --scope product --from {name}",
            "With existing applications or standards documents, assess them with tug bootstrap organisation FILE."]


def show(record: dict) -> None:
    answers, inherited = current(record), _inherited(record)
    print(f"Interview {record['name']} — {SCOPES[record['scope']].lower()}. Templates {record['templates']}.")
    print("Answers")
    for key, entry in answers.items():
        source = f" [from {inherited[key][0]}]" if key in inherited and key not in record["answers"] else ""
        print(f"  {key}: {shown(BY_ID[key], entry)}{source}")
    found = proposals(record)
    print("Proposed resources" if found else "Proposed resources — none yet.")
    for item in found:
        print(f"  {item.layer.capitalize()} {item.kind}: {item.title} — {item.status}. "
              f"Owner: {item.owner or 'unknown'}")
    open_keys = [key for key, entry in answers.items() if entry["state"] == UNKNOWN]
    open_keys += [question.id for question in pending_questions(record)]
    if open_keys:
        print("Unanswered decisions: " + ", ".join(open_keys))
    print("Minimum useful setup")
    for number, step in enumerate(setup_steps(record), 1):
        print(f"  {number}. {step}")
    if not record["deeper"]:
        print(f"Optional questions: tug bootstrap interview --name {record['name']} --deeper")
    print("Nothing is active. These answers stay private until you write and review the files.")


# ------------------------------------------------------------------- evidence


def _matching(repo: Path, commit: str, pattern: str, spec: str) -> list[str]:
    try:
        out = git("grep", "-I", "-l", "-E", pattern, commit, "--", spec, cwd=repo)
    except GitError as error:
        if error.returncode == 1:  # no match
            return []
        raise
    found = [line.partition(":")[2] for line in out.splitlines()]
    return [path for path in found if bootstrap_source.clean_path(path)]


def evidence(repo: Path) -> dict[str, dict[str, list[str]]] | None:
    """What the committed files show, as {question: {value: files}}. None without a commit."""
    try:
        commit = git("rev-parse", "--verify", "--quiet", "HEAD", cwd=repo).strip()
    except GitError:
        return None
    names = [name for name, *_ in bootstrap_source.tree(repo, commit) if bootstrap_source.clean_path(name)]
    found: dict[str, dict[str, list[str]]] = {"platforms": {}, "ios_ui": {}, "android_ui": {}}

    def add(question, value, files):
        if files:
            found[question][value] = sorted(files)

    used: dict[str, set[str]] = {}
    for platform, spec, pattern in _DEPENDENCIES:
        used.setdefault(platform, set()).update(_matching(repo, commit, pattern, spec))
    ios_ui = _matching(repo, commit, "^[[:space:]]*import (SwiftUI|UIKit)([^A-Za-z0-9_]|$)", "*.swift")
    server_swift = any(path.endswith("Package.swift") for path in used["backend"])
    add("platforms", "ios", ios_ui if server_swift else [n for n in names if n.endswith(".swift")])
    add("platforms", "android", [n for n in names if n.rsplit("/", 1)[-1] == "AndroidManifest.xml"])
    for platform, files in used.items():
        add("platforms", platform, list(files))
    add("ios_ui", "swiftui", _matching(repo, commit, "^[[:space:]]*import SwiftUI([^A-Za-z0-9_]|$)", "*.swift"))
    add("ios_ui", "uikit", _matching(repo, commit, "^[[:space:]]*import UIKit([^A-Za-z0-9_]|$)", "*.swift"))
    add("android_ui", "compose", _matching(repo, commit, r"^[[:space:]]*import androidx\.compose\.", "*.kt"))
    add("android_ui", "views", [n for n in names if "/res/layout" in f"/{n}" and n.endswith(".xml")])
    return found


@dataclass(frozen=True)
class Difference:
    question: str
    planned: str
    seen: str
    value: object  # the answer that would match the code
    files: tuple[str, ...]

    @property
    def key(self) -> str:
        return f"{self.question}:{self.planned}:{self.seen}"

    @property
    def unchecked(self) -> bool:
        return self.question in CONFIRMED_BY_PERSON


def differences(record: dict, found: dict) -> list[Difference]:
    """Code that contradicts a choice. Missing code is not a contradiction."""
    answers, result = current(record), []
    for key, values in found.items():
        planned = answers.get(key, {}).get("value")
        if not planned:
            continue
        if key == "platforms":
            extra = [value for value in values if value not in planned]
            value = [option for option, _ in BY_ID[key].options if option in planned or option in extra]
        else:
            extra = [] if planned == "both" else [value for value in values if value != planned]
            value = "both" if planned in values else (extra[0] if len(extra) == 1 else "both")
        if extra:
            files = sorted({path for item in extra for path in values[item]})
            result.append(Difference(key, ",".join(planned) if isinstance(planned, list) else planned,
                                     ",".join(extra), value, tuple(files)))
    return result


def confirmations(record: dict) -> list[Difference]:
    answers = current(record)
    return [Difference(key, answers[key]["value"], "", None, ())
            for key in CONFIRMED_BY_PERSON if "value" in answers.get(key, {})]


def open_differences(record: dict, repo: Path) -> list[Difference] | None:
    """What still needs a decision: contradictions, then choices that code cannot verify."""
    found = evidence(repo)
    if found is None:
        return None
    items = differences(record, found) + confirmations(record)
    return [item for item in items if record["resolutions"].get(item.key) != "keep"]


def attached(folder: Path) -> list[dict]:
    """The interviews handed over to this folder. A broken file is skipped."""
    base = paths.tug_home() / "interviews"
    records = []
    for path in sorted(base.glob("*.json")) if base.is_dir() else ():
        try:
            record = load(path.stem)
        except (TugError, OSError):
            continue
        if record and record["folder"] == str(folder.resolve()):
            records.append(record)
    return records


def notice(repo: Path) -> None:
    """At the first code discovery, say when the code no longer matches a plan."""
    for record in attached(repo):
        try:
            count = len(open_differences(record, repo) or ())
        except (TugError, OSError):
            continue
        if count:
            print(f"Interview {record['name']} has {count} choice(s) to decide against the committed code. "
                  f"Review: tug bootstrap interview check --name {record['name']}")


# ------------------------------------------------------------------- findings


_FORMS = {"knowledge": "behaviour", "decision": "choice", "rule": "constraint", "command": "command"}


def findings(record: dict) -> dict:
    """Chosen answers as tug.findings/1. Suggestions and pending owners are left out."""
    rows = []
    for item in proposals(record):
        if item.entry["state"] == SUGGESTED or not item.owner:
            continue
        question = BY_ID[item.question]
        row = {"key": f"interview-{item.question.replace('_', '-')}", "title": item.title,
               "observation": f"{question.text} {shown(question, item.entry)}", "forms": [_FORMS[item.kind]],
               "evidence": []}
        if item.owner != "you":
            row["owner"] = item.owner[:100]
        if item.kind == "command":
            try:
                words = shlex.split(item.entry["value"])
                checksprofile.validate_command(words, "test command")
            except (ValueError, DataError):
                continue
            row.update(target="command:test", command=words)
        rows.append(row)
    return {"schema": "tug.findings/1", "findings": rows}


# ------------------------------------------------------------------- questions


def _ask(record: dict, question: Question) -> str:
    """One question. Returns next, back or stop."""
    print(f"\n{question.text}\nWhy: {question.why}")
    for number, (_, label) in enumerate(question.options, 1):
        print(f"  {number}. {label}")
    suggestion = templates()[1][record["scope"]].get(question.id)
    extra = ""
    if suggestion:
        print("Template suggests: " + shown(question, {"state": SUGGESTED, "value": suggestion}))
        extra = ", template"
    how = {"one": "Type a number", "many": "Type numbers separated by commas", "text": "Type your answer"}
    for _ in range(prompts.MAX_TRIES):
        given = prompts.text(f"{how[question.kind]}, or unknown, skip{extra}, back, stop")
        if given.lower() in ("back", "stop"):
            return given.lower()
        if question.options and given.lower() not in WORDS:
            parts = [part for part in given.replace(",", " ").split()]
            values = [option for option, _ in question.options]
            parts = [values[int(p) - 1] if p.isdecimal() and 0 < int(p) <= len(values) else p for p in parts]
            given = ",".join(parts)
        try:
            answer(record, question.id, given)
            return "next"
        except DataError as error:
            print(f"That will not do: {error}.")
    raise TugError("Stopped. Your earlier answers are saved.")


def interview(record: dict) -> bool:
    """Ask what is still open, saving after each answer. False when the person stops."""
    answered = current(record)  # earlier sessions can be revisited with back
    history = [key for key in answered if key in record["answers"]]
    queue: list[Question] = []
    while True:
        question = queue.pop() if queue else next(iter(pending_questions(record)), None)
        if not question:
            return True
        result = _ask(record, question)
        if result == "stop":
            save(record)
            print(f"Saved. Continue with tug bootstrap interview --name {record['name']}")
            return False
        if result == "back":
            if not history:
                print("This is the first question.")
                queue.append(question)
                continue
            previous = history.pop()
            queue += [question, BY_ID[previous]] if previous != question.id else [question]
            record["answers"].pop(previous, None)
            save(record)
            continue
        history.append(question.id)
        save(record)
        # A skipped or changed earlier answer can make a queued question irrelevant.
        queue = [item for item in queue if item.id not in record["answers"]
                 and applies(item, record, _known(record))]


# ------------------------------------------------------------------- command


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("step", nargs="?", default="ask",
                        choices=("ask", "show", "handoff", "check", "export", "discard"))
    parser.add_argument("folder", nargs="?", help="for handoff: the folder that will hold the files")
    parser.add_argument("--name", default="default", help="which saved interview (default: %(default)s)")
    parser.add_argument("--scope", choices=tuple(SCOPES), help="what the interview is about")
    parser.add_argument("--from", dest="parent", metavar="NAME", help="reuse shared answers of an earlier interview")
    parser.add_argument("--answer", action="append", default=[], metavar="QUESTION=VALUE",
                        help="answer without a prompt. VALUE can be unknown, skip or template")
    parser.add_argument("--decided", action="append", default=[], metavar="QUESTION=REFERENCE",
                        help="name who or what approved an --answer. Tugboat does not verify it")
    parser.add_argument("--deeper", action="store_true", help="also ask the optional questions")
    parser.add_argument("--resolve", action="append", default=[], metavar="QUESTION=keep|change|later",
                        help="for check: what to do about a difference")
    parser.add_argument("--yes", action="store_true", help="confirm a handoff or discard without a question")


def _pairs(values: list[str], option: str) -> dict[str, str]:
    result = {}
    for value in values:
        key, separator, given = value.partition("=")
        if not separator or not given or key in result:
            raise DataError(f"Use {option} QUESTION=VALUE once for each question.")
        result[key] = given
    return result


def _open(args: argparse.Namespace) -> dict:
    record = load(args.name)
    if record:
        if args.scope and args.scope != record["scope"]:
            raise DataError(f"Interview {args.name} is about {record['scope']}. Choose another --name.")
        if args.parent and args.parent != record["parent"]:
            raise DataError(f"Interview {args.name} already exists. --from applies to a new one.")
        return record
    scope = args.scope
    if not scope:
        if not prompts.interactive():
            raise TugError("Start without code: name --scope app, product or organisation.")
        print("Start without code. You can say unknown, skip, go back or stop at any time.")
        scope = prompts.one("What are you planning?", list(SCOPES.items()))
    if args.parent and not load(args.parent):
        raise DataError(f"No saved interview {args.parent}.")
    return new_record(validate_slug(args.name, "interview name"), scope, args.parent)


def _link(record: dict) -> None:
    """Remember the application an interview runs in, so that its code is compared later."""
    if record["scope"] != "app" or record["folder"]:
        return
    try:
        top = Path(git("rev-parse", "--show-toplevel", cwd=Path.cwd()).strip()).resolve()
    except GitError:
        return
    if (top / layers.MANIFEST).exists() or (top / team_repo.MARKER).exists():
        return
    record["folder"] = str(top)
    print(f"Linked this interview to {top}. Change it with tug bootstrap interview handoff FOLDER.")


def _ask_step(args: argparse.Namespace) -> int:
    record = _open(args)
    given, decided = _pairs(args.answer, "--answer"), _pairs(args.decided, "--decided")
    if set(decided) - set(given):
        raise DataError("Each --decided needs an --answer for the same question.")
    record["deeper"] = record["deeper"] or args.deeper
    # Record them in question order, so that a later one can depend on an earlier one.
    for key in sorted(given, key=lambda item: list(BY_ID).index(item) if item in BY_ID else -1):
        answer(record, key, given[key], decided.get(key))
    _link(record)
    save(record)
    if not given and prompts.interactive() and not interview(record):
        return 0
    show(record)
    remaining = pending_questions(record)
    if remaining and not prompts.interactive():
        question = remaining[0]
        choices = " | ".join(value for value, _ in question.options) or "text"
        print(f"Next question: {question.text} Why: {question.why}\n"
              f"Answer with --answer {question.id}=VALUE ({choices}, unknown, skip)")
    return 0


def _required(args: argparse.Namespace) -> dict:
    record = load(args.name)
    if not record:
        raise TugError(f"No saved interview {args.name}. Run tug bootstrap interview.")
    return record


def _handoff(record: dict, args: argparse.Namespace) -> int:
    if not args.folder:
        raise TugError("Name the folder: tug bootstrap interview handoff FOLDER")
    folder = Path(args.folder).expanduser().resolve()
    if not folder.is_dir():
        raise DataError(f"{folder} is not a folder. Create the repository first.")
    show(record)
    print(f"Hand this interview over to {folder}. No file is written there.")
    if not args.yes:
        if not prompts.interactive():
            raise TugError("Review the plan. Repeat with --yes to hand it over.")
        if not prompts.confirm("Hand it over?"):
            print("Cancelled.")
            return 0
    record["folder"] = str(folder)
    save(record)
    print("Handed over. After you commit code there, run tug bootstrap interview check in that folder.")
    return 0


def _check(record: dict, args: argparse.Namespace) -> int:
    try:
        repo = apprepo.find_app_repo(args.folder or record["folder"] or ".")
    except TugError as error:
        raise TugError(f"Open the application repository to compare. {error}") from error
    choices = _pairs(args.resolve, "--resolve")
    if set(choices.values()) - set(RESOLUTIONS):
        raise DataError("Resolve with " + ", ".join(RESOLUTIONS) + ".")
    found = open_differences(record, repo)
    if found is None:
        print("No commit yet. There is no code to compare with the plan.")
        return 0
    by_question = {item.question: item for item in found}
    if set(choices) - set(by_question):
        raise DataError("No open difference for: " + ", ".join(sorted(set(choices) - set(by_question))))
    for key, choice in choices.items():
        if choice == "change" and by_question[key].unchecked:
            raise DataError(f"Give the new choice with --answer {key}=VALUE, then check again.")
    for key, choice in choices.items():
        item = by_question[key]
        record["resolutions"][item.key] = choice
        if choice == "change":
            record["answers"][key] = {"state": PROVISIONAL, "value": item.value}
    if choices:
        save(record)
        found = open_differences(record, repo)
    answers = current(record)
    compared = [key for key, values in evidence(repo).items() if "value" in answers.get(key, {})]
    print("Compared with code: " + (", ".join(compared) or "nothing, the plan has no platform or interface choice"))
    if not found:
        print("No open differences between the plan and the committed code.")
        return 0
    print("Decide these. Code alone does not change the plan.")
    for item in found:
        later = " (deferred)" if record["resolutions"].get(item.key) == "later" else ""
        if item.unchecked:
            print(f"  {item.question}: planned {item.planned}. Code cannot verify this. Does it still hold?{later}")
            choice = "keep|later"
        else:
            print(f"  {item.question}: planned {item.planned}, code also shows {item.seen}{later}")
            for path in item.files[:MAX_FILES_SHOWN]:
                print(f"    {path}")
            choice = "keep|change|later"
        print(f"    tug bootstrap interview check --name {record['name']} --resolve {item.question}={choice}")
    return 1


def run(args: argparse.Namespace) -> int:
    if args.folder and args.step not in ("handoff", "check"):
        raise TugError("Only handoff and check take a folder.")
    if (args.answer or args.decided or args.deeper or args.scope or args.parent) and args.step != "ask":
        raise TugError("Answer questions without a step name.")
    if args.resolve and args.step != "check":
        raise TugError("--resolve applies to check.")
    if args.step == "ask":
        return _ask_step(args)
    if args.step == "discard":
        path = store(args.name)
        if not os.path.lexists(path):
            print("No saved interview with that name.")
            return 0
        if not args.yes and not (prompts.interactive() and prompts.confirm(f"Delete interview {args.name}?")):
            raise TugError("Nothing was deleted. Repeat with --yes to delete it.")
        path.unlink()
        print("Deleted the interview.")
        return 0
    record = _required(args)
    if args.step == "show":
        show(record)
        return 0
    if args.step == "export":
        print(pretty_json(findings(record)), end="")
        return 0
    if args.step == "handoff":
        return _handoff(record, args)
    return _check(record, args)
