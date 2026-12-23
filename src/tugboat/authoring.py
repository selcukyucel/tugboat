"""One resumable authoring plan for the menu, `tug author` and chat requests.

A plan stores choices and what they were confirmed against. Progress is read from
the files each time, so a saved plan is never proof that a step happened. Nothing
here reads application source, writes guidance, approves or connects a source.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shlex
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from tugboat import apprepo, detect, interview, layerauthor, layers, paths, prompts, recommendation, team_repo, teamcopy
from tugboat.errors import DataError, TugError
from tugboat.gitrun import GitError, git, local_only
from tugboat.layers import Role
from tugboat.strict_json import canonical_json, pretty_json, read_json_file

SCHEMA = "tug.authoring-plan/1"
ROLES = ("organisation", "team", "project")

GOALS = {
    "application": "One application",
    "product": "Knowledge shared by one product",
    "organisation": "Standards for the organisation",
    "environment": "A complete environment",
    "undecided": "Help me decide",
}
SUGGESTED = {
    "application": {"project": "Commands and conventions of one application live with its code."},
    "product": {"team": "Several applications of a product read the same knowledge and workflows."},
    "organisation": {"organisation": "Standards that apply across teams need one owner and one source."},
    "environment": {
        "organisation": "Common standards and tool policies apply to every team.",
        "team": "Product knowledge is shared between applications.",
        "project": "Each application keeps its own commands and guidance.",
    },
}
DECIDE = (
    ("application", "Only one application needs the guidance."),
    ("product", "Several applications of one product need the same knowledge."),
    ("organisation", "Several teams must follow the same standards."),
    ("environment", "All of these."),
)
INTENTS = {
    "create": "Create new guidance",
    "connect": "Connect guidance that already exists",
    "inspect": "Inspect guidance without changes",
    "migrate": "Migrate a Team installation to layers",
}
MATERIALS = {
    "code": "Code in this application",
    "documents": "Documents you name",
    "interview": "Questions about how you work",
    "templates": "Tugboat starter files",
}
READS = {
    "code": "Committed files of this application, only in the module you name.",
    "documents": "Only the files you name. Nothing is imported automatically.",
    "interview": "Only the answers you give.",
    "templates": "Tugboat starter files. Their examples stay inactive.",
}
EXCLUSIONS = ("Ignored, restricted, linked, generated and sensitive files stay excluded from code reading. "
              "Raw source never enters the plan.")
PROCEDURES = {"project": "project.md", "team": "team.md", "organisation": "organisation.md"}


class Choices(NamedTuple):
    goal: str
    intent: str
    sources: tuple[str, ...]
    materials: tuple[str, ...] = ()
    folders: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class Place:
    """Where the person is. `app` is set only inside an application checkout."""

    folder: Path
    app: Path | None
    source: tuple[str, str] | None = None  # (role, format) of a shared source checkout
    commit: str = ""


@dataclass(frozen=True)
class Step:
    id: str
    title: str
    done: bool = False
    command: str = ""
    needs: str = ""
    procedure: str = ""


def _git(folder: Path, *args: str) -> str:
    try:
        return git(*args, cwd=folder)
    except GitError:
        return ""


def place(start: str | os.PathLike[str] = ".") -> Place:
    folder = Path(start).resolve()
    top = _git(folder, "rev-parse", "--show-toplevel")
    if not top:
        return Place(folder, None)
    folder = Path(top)
    commit = _git(folder, "rev-parse", "--revs-only", "HEAD")
    if (folder / team_repo.MARKER).is_file():
        return Place(folder, None, ("team", layerauthor.TRADITIONAL), commit)
    manifest = folder / layers.MANIFEST
    if manifest.is_file():
        try:
            data = read_json_file(manifest)
            role = data.get("role") if isinstance(data, dict) else None
        except (DataError, OSError):
            role = None
        source = (role, layerauthor.LAYERED) if role in ("organisation", "team") else None
        return Place(folder, None, source, commit)
    return Place(folder, folder, None, commit)


def settle(where: Place, choices: Choices) -> Place:
    """An empty clone chosen for a shared source is not an application."""
    if where.app and str(where.folder) in dict(choices.folders).values():
        return Place(where.folder, None, commit=where.commit)
    return where


# ------------------------------------------------------------------- choices


def suggested(goal: str) -> tuple[str, ...]:
    return tuple(role for role in ROLES if role in SUGGESTED.get(goal, {}))


def unavailable(material: str, where: Place) -> str:
    """Why a material cannot be used yet, as the next thing to do. Empty when it can."""
    if material != "code":
        return ""
    if not where.app:
        return "Open an application repository to read code."
    if not where.commit:
        return "Commit the files you want read. This checkout has no commit."
    return ""


def check(choices: Choices, where: Place) -> Choices:
    """Reject choices that cannot work and normalise their order."""
    if choices.goal not in SUGGESTED:
        raise DataError("Choose a goal: " + ", ".join(SUGGESTED) + ".")
    if choices.intent not in INTENTS:
        raise DataError("Choose an intent: " + ", ".join(INTENTS) + ".")
    if set(choices.sources) - set(ROLES):
        raise DataError("Sources are organisation, team and project. Tugboat Core is read-only.")
    if set(choices.materials) - set(MATERIALS):
        raise DataError("Materials are " + ", ".join(MATERIALS) + ".")
    if choices.materials and choices.intent != "create":
        raise DataError("Only --intent create uses --material.")
    folders = dict(choices.folders)
    for role in folders:
        if role not in ("organisation", "team") or role not in choices.sources:
            raise DataError("Use --folder only for a selected organisation or team.")
    if where.source and where.source[0] in choices.sources:
        folders.setdefault(where.source[0], str(where.folder))
    checked = Choices(
        choices.goal, choices.intent,
        tuple(role for role in ROLES if role in choices.sources),
        tuple(name for name in MATERIALS if name in choices.materials),
        tuple((role, str(Path(folders[role]).expanduser().resolve())) for role in ROLES if role in folders),
    )
    for material in checked.materials:
        reason = unavailable(material, settle(where, checked))
        if reason:
            raise DataError(f"{MATERIALS[material]} is not available yet. {reason}")
    return checked


# ------------------------------------------------------------------- steps


def _lock_sources(where: Place) -> set[str]:
    if not where.app or not (where.app / apprepo.LOCK).is_file():
        return set()
    try:
        data = read_json_file(where.app / apprepo.LOCK)
        sources = data.get("sources") if isinstance(data, dict) else None
        found = set(sources) if isinstance(sources, dict) else set()
        if isinstance(data, dict) and apprepo.has_layered_config(where.app) and layers.read_application(where.app).project:
            found.add("project")
        return found
    except (TugError, OSError, UnicodeError):
        return set()


def _governed(where: Place) -> bool:
    """Shared guidance governs this checkout, so the private scan is not available."""
    if not where.app:
        return False
    if teamcopy.read_state(where.app):
        return True
    if apprepo.has_layered_config(where.app):
        app = layers.read_application(where.app)
        return bool(app.team or app.organisation or _lock_sources(where) - {"project"})
    return False


def _has_team(where: Place) -> bool:
    """A Team already serves this application, so a comparison cannot build a new one."""
    if not where.app:
        return False
    if teamcopy.read_state(where.app) or "team" in _lock_sources(where):
        return True
    return apprepo.has_layered_config(where.app) and bool(layers.read_application(where.app).team)


def _interview_command(scope: str) -> str:
    """Continue an interview of this kind, or pick a name that does not belong to another kind."""
    for name in ("default", scope):
        try:
            record = interview.load(name)
        except DataError:
            continue  # A damaged record keeps its name until the person discards it.
        if not record or record["scope"] == scope:
            option = "" if name == "default" else f"--name {name} "
            return f"tug bootstrap interview {option}--scope {scope}"
    return f"tug bootstrap interview --name NAME --scope {scope}"


def _gather(choices: Choices, where: Place) -> list[Step]:
    steps = []
    wide = "project" not in choices.sources
    team = wide and "team" in choices.sources
    organisation = choices.sources == ("organisation",)
    scope = "organisation" if "organisation" in choices.sources else "product" if "team" in choices.sources else "app"
    for material in choices.materials:
        if material == "templates":
            continue  # The create step writes them.
        command, procedure = "", "authoring.md"
        if organisation and material in ("code", "documents"):
            needs, procedure = ("Create and push the Organisation layer. Then run tug bootstrap organisation FILE with "
                                "the applications and documents you choose."), PROCEDURES["organisation"]
        elif material == "code":
            procedure = "discovery.md"
            if _governed(where):
                needs = "Ask your coding tool to bootstrap the module. It checks host access before reading."
            else:
                needs = "Run in Terminal, or ask your coding tool to bootstrap the module."
                command = "tug bootstrap plan --path MODULE --preview"
            if team and not _has_team(where):
                needs += (" That reads one application. With two or more applications of the product, compare them "
                          "with tug bootstrap team FILE.")
        elif material == "documents":
            needs = "Name the files you want to review. Run the command in Terminal from the application checkout."
            if where.app:
                command = "tug bootstrap import --path PATH"
        else:
            needs = "Say how you work. Mark what nobody has decided yet."
            command = _interview_command(scope)
        steps.append(Step(f"gather-{material}", f"Collect from {MATERIALS[material].lower()}",
                          command=command, needs=needs, procedure=procedure))
    return steps


def _create(role: str, choices: Choices, where: Place) -> Step:
    title = f"Create the {role.title()} files"
    if role == "project":
        step = Step("create-project", title, command="tug layer new project --preview", procedure=PROCEDURES[role])
        if not where.app:
            return Step(step.id, title, needs="Open the application repository and run tug author there.",
                        procedure=step.procedure)
        config = where.app / apprepo.CONFIG
        try:
            done = config.is_file() and layers.read_application(where.app).project is not None
        except TugError as error:
            return Step(step.id, title, needs=f"Repair {apprepo.CONFIG}. {error}", procedure=step.procedure)
        return Step(step.id, title, done, step.command, procedure=step.procedure)
    folder = dict(choices.folders).get(role)
    command = f"tug layer new {role} {shlex.quote(folder) if folder else 'FOLDER'} --preview"
    if not folder:
        return Step(f"create-{role}", title, command=command, procedure=PROCEDURES[role],
                    needs=f"Choose an empty folder or fresh clone, then add --folder {role}=PATH to this plan.")
    try:
        done = Path(folder).is_dir() and layerauthor.existing_format(Path(folder), role) is not None
    except (DataError, OSError) as error:
        return Step(f"create-{role}", title, needs=str(error), procedure=PROCEDURES[role])
    return Step(f"create-{role}", title, done, command, procedure=PROCEDURES[role])


def _connect(role: str, where: Place) -> Step:
    title = f"Connect {role.title()} to the application"
    step_id = f"connect-{role}"
    procedure = PROCEDURES[role]
    if not where.app:
        return Step(step_id, title, needs="Open the application repository and run tug author there.",
                    procedure=procedure)
    installed = _lock_sources(where)
    if role in installed:
        return Step(step_id, title, True, procedure=procedure)
    if teamcopy.read_state(where.app) and not apprepo.has_layered_config(where.app):
        return Step(step_id, title, command="tug init --migrate --preview", procedure=procedure,
                    needs="This checkout has a Team installation. Migrate it before adding layers.")
    if role == "project":
        return Step(step_id, title, command="tug init --layered --preview", procedure=procedure)
    if (where.app / apprepo.LOCK).is_file():
        command = "tug setup layers"
    elif role == "organisation":
        command = "tug init --organisation URL --preview"
    else:
        command = "tug init --layered --team-repo URL --preview"
    needs = "" if apprepo.trust_file(where.app).is_file() else (
        "Commit and push the source. Then ask an administrator to record its commit in tugboat-trust.json.")
    return Step(step_id, title, command=command, needs=needs, procedure=procedure)


def _inspect(role: str, choices: Choices, where: Place) -> Step:
    title = f"Inspect {role.title()} guidance"
    step_id = f"inspect-{role}"
    folder = dict(choices.folders).get(role)
    if folder:
        traditional = (Path(folder) / team_repo.MARKER).is_file()
        command = (f"tug team check {shlex.quote(folder)}" if traditional
                   else f"tug layer new {role} {shlex.quote(folder)} --preview")
    elif not where.app:
        return Step(step_id, title, needs=f"Open the source folder, or add --folder {role}=PATH.",
                    procedure=PROCEDURES[role])
    elif (where.app / apprepo.LOCK).is_file():
        command = "tug explain"
    else:
        command = "tug setup layers --check"
    return Step(step_id, title, command=command, procedure=PROCEDURES[role])


def steps(choices: Choices, where: Place) -> list[Step]:
    where = settle(where, choices)
    if choices.intent == "migrate":
        if where.app and teamcopy.read_state(where.app) and not apprepo.has_layered_config(where.app):
            return [Step("migrate", "Preview the move to layers", command="tug init --migrate --preview")]
        return [Step("migrate", "Preview the move to layers",
                     needs="This checkout has no Team installation to migrate. Choose --intent connect or inspect.")]
    if not choices.sources:
        return [Step("local", "Use Core without extra repositories", command="tug init --solo --preview",
                     done=bool(where.app and (where.app / apprepo.LOCK).is_file()),
                     needs="" if where.app else "Open the application repository and run tug author there.")]
    if choices.intent == "connect":
        return [_connect(role, where) for role in choices.sources]
    if choices.intent == "inspect":
        return [_inspect(role, choices, where) for role in choices.sources]
    created = [_create(role, choices, where) for role in choices.sources]
    gather = _gather(choices, where)
    if all(step.done for step in created):
        gather = [Step(s.id, s.title, True, procedure=s.procedure) for s in gather]
    connect = [_connect(role, where) for role in choices.sources]
    review = Step("review", "Review every file and commit it yourself",
                  done=all(step.done for step in connect),
                  needs="Keep only guidance your group has agreed. Tugboat does not commit or push.")
    return [*gather, *created, review, *connect]


# ------------------------------------------------------------------- the plan


def fingerprint(where: Place) -> dict[str, str]:
    """What a confirmation depends on. A change withdraws it for the affected steps."""
    def digest(path: Path | None) -> str:
        if not path or path.is_symlink() or not path.is_file():
            return ""
        return hashlib.sha256(path.read_bytes()).hexdigest()

    origin = detect.remote_address(where.folder) if (where.folder / ".git").exists() else None
    who = [origin.url if origin else "", _git(where.folder, "config", "user.email")]
    return {
        "identity": hashlib.sha256(canonical_json(who).encode()).hexdigest(),
        "commit": where.commit,
        "configuration": digest(where.folder / (apprepo.CONFIG if where.app else layers.MANIFEST)),
        "trust": digest(apprepo.trust_file(where.app)) if where.app else "",
    }


# Which steps each change affects, by the start of the step ID.
AFFECTS = {
    "identity": ("",),
    "commit": ("gather-code",),
    "configuration": ("connect-", "inspect-", "migrate"),
    "trust": ("connect-", "inspect-", "migrate"),
}


def stale(saved: dict[str, str], current: dict[str, str], planned: list[Step]) -> tuple[list[str], set[str]]:
    changed = [name for name in AFFECTS if saved.get(name, "") != current[name]]
    affected = {step.id for step in planned for name in changed
                if not step.done and step.id.startswith(AFFECTS[name])}
    return changed if affected else [], affected


def store(where: Place) -> Path:
    key = hashlib.sha256(str(where.folder).encode()).hexdigest()[:24]
    return paths.tug_home() / "authoring" / key / "plan.json"


def load(where: Place) -> tuple[Choices, dict[str, str]] | None:
    path = store(where)
    if not os.path.lexists(path):
        return None
    broken = f"The saved plan {path} cannot be read. Run tug author cancel, then plan again."
    if path.is_symlink():
        raise DataError(broken)
    try:
        data = read_json_file(path, max_bytes=16384)
        if data["schema"] != SCHEMA:
            raise DataError(broken)
        choices = Choices(data["goal"], data["intent"], tuple(data["sources"]), tuple(data["materials"]),
                          tuple((role, folder) for role, folder in data["folders"].items()))
        confirmed = {name: str(data["confirmed"][name]) for name in AFFECTS}
        if (choices.goal not in SUGGESTED or choices.intent not in INTENTS or set(choices.sources) - set(ROLES)
                or set(choices.materials) - set(MATERIALS) or set(dict(choices.folders)) - set(ROLES)
                or not all(isinstance(folder, str) for _, folder in choices.folders)):
            raise DataError(broken)
    except (KeyError, TypeError, AttributeError, OSError, DataError) as error:
        raise DataError(broken) from error
    return choices, confirmed


def save(where: Place, choices: Choices) -> None:
    path = store(where)
    data = {"schema": SCHEMA, "goal": choices.goal, "intent": choices.intent, "sources": list(choices.sources),
            "materials": list(choices.materials), "folders": dict(choices.folders),
            "confirmed": fingerprint(settle(where, choices))}
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        handle, temporary = tempfile.mkstemp(dir=path.parent)
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                stream.write(pretty_json(data))
            os.replace(temporary, path)
        finally:
            Path(temporary).unlink(missing_ok=True)
    except OSError as error:
        raise TugError(f"Cannot save the plan. {error}") from error


# ------------------------------------------------------------------- output


def preview(choices: Choices, where: Place) -> None:
    where = settle(where, choices)
    print(f"Plan — {INTENTS[choices.intent].lower()}: {GOALS[choices.goal].lower()}.")
    print(f"Folder — {where.folder}")
    for role in choices.sources:
        reason = SUGGESTED[choices.goal].get(role, "You added this source.")
        print(f"  {role.title()} — {reason}")
    for role in suggested(choices.goal):
        if role not in choices.sources:
            print(f"  {role.title()} — you removed this source.")
    if not choices.sources:
        print("  No extra source. Core comes with Tugboat.")
    if choices.intent == "create":
        if not choices.materials:
            print("Reading — nothing. Choose materials to collect guidance from.")
        for material in choices.materials:
            print(f"Reading — {READS[material]}")
        if "code" in choices.materials:
            print(f"Exclusions — {EXCLUSIONS}")
    else:
        print("Reading — Tugboat configuration of the selected sources. No application source.")
    print("Network and model — this plan uses neither. A coding tool sends what it reads to its model.")
    if choices.intent in ("connect", "migrate"):
        print("A connect or migrate preview can contact GitHub to check access.")
    print(f"Stored on this machine — {store(where)}")
    print("Writes now — only that plan. Each later command previews its own writes.")


def show(planned: list[Step], affected: set[str]) -> None:
    for number, step in enumerate(planned, start=1):
        state = "done" if step.done else "review again" if step.id in affected else "to do"
        print(f"{number}. [{state}] {step.title}")
        if step.done:
            continue
        if step.needs:
            print(f"   Needs: {step.needs}")
        if step.command:
            print(f"   Command: {step.command}")


def show_next(planned: list[Step], affected: set[str]) -> None:
    if affected:
        print("Next: run tug author resume to review the changes.")
        return
    step = next((item for item in planned if not item.done), None)
    if not step:
        print("Every step is complete. Run tug author plan to choose another goal.")
        return
    print(f"Next: {step.needs or step.command}")
    if step.procedure:
        print(f"Procedure: {step.procedure}")


def status(where: Place) -> int:
    saved = load(where)
    if not saved:
        print("No authoring plan for this folder. Run tug author to make one.")
        return 0
    choices, confirmed = saved
    planned = steps(choices, where)
    changed, affected = stale(confirmed, fingerprint(settle(where, choices)), planned)
    print(f"Plan — {INTENTS[choices.intent].lower()}: {GOALS[choices.goal].lower()}.")
    if changed:
        print("Changed since you confirmed this plan: " + ", ".join(changed) + ".")
    show(planned, affected)
    show_next(planned, affected)
    return 0


def _confirm_and_save(where: Place, choices: Choices) -> int:
    save(where, choices)
    planned = steps(choices, where)
    print("Plan saved.")
    show(planned, set())
    show_next(planned, set())
    return 0


def resume(where: Place, yes: bool = False) -> int:
    saved = load(where)
    if not saved:
        print("No authoring plan for this folder. Run tug author to make one.")
        return 0
    choices, confirmed = saved
    planned = steps(choices, where)
    changed, affected = stale(confirmed, fingerprint(settle(where, choices)), planned)
    if not changed:
        return status(where)
    print("Changed since you confirmed this plan: " + ", ".join(changed) + ".")
    preview(choices, where)
    show(planned, affected)
    if not yes:
        if not prompts.interactive():
            raise TugError("Review the changes. Repeat with --yes to confirm the plan again.")
        if not prompts.confirm("Confirm the plan with these changes?"):
            print("Cancelled. The saved plan is unchanged.")
            return 0
    return _confirm_and_save(where, choices)


def cancel(where: Place) -> int:
    path = store(where)
    if not os.path.lexists(path):
        print("No authoring plan for this folder.")
        return 0
    try:
        path.unlink()
    except OSError as error:
        raise TugError(f"Cannot remove the plan. {error}") from error
    print("Removed the plan. Files you created stay where they are.")
    return 0


# ------------------------------------------------------------------- guided


NAVIGATION = (("back", "Back"), ("cancel", "Cancel"))


def _ask_goal(choices: dict) -> str:
    goal = prompts.one("What is the guidance for?", [*GOALS.items(), ("cancel", "Cancel")])
    if goal == "undecided":
        goal = prompts.one("Who needs it?", [*DECIDE, *NAVIGATION])
        if goal == "back":
            return "stay"
    if goal == "cancel":
        return "cancel"
    if choices.get("goal") != goal:
        choices["goal"], choices["sources"] = goal, suggested(goal)
    return "next"


def _ask_sources(choices: dict) -> str:
    selected = choices["sources"]
    for role in ROLES:
        if role in selected:
            print(f"{role.title()} — {SUGGESTED[choices['goal']].get(role, recommendation.DESCRIPTIONS[Role(role)])}")
    options = [("continue", "Continue with " + (", ".join(selected) or "no extra source"))]
    options += [(role, ("Remove " if role in selected else "Add ") + role.title()) for role in ROLES]
    answer = prompts.one("Which sources?", [*options, *NAVIGATION], default="continue")
    if answer in ("back", "cancel"):
        return answer
    if answer == "continue":
        return "next"
    choices["sources"] = tuple(role for role in ROLES if (role in selected) != (role == answer))
    return "stay"


def _ask_materials(choices: dict, where: Place) -> str:
    if choices["intent"] != "create" or not choices["sources"]:
        choices["materials"] = ()
        return "next"
    available = [name for name in MATERIALS if not unavailable(name, where)]
    for name in MATERIALS:
        if name not in available:
            print(f"Not available yet — {MATERIALS[name]}. {unavailable(name, where)}")
    default = [name for name in choices.get("materials", ("templates",)) if name in available]
    choices["materials"] = tuple(prompts.many(
        "What should the guidance come from? Choose one or more.",
        [(name, MATERIALS[name]) for name in available], default=default, minimum=1))
    answer = prompts.one("Continue with these materials?", [("next", "Continue"), *NAVIGATION], default="next")
    return answer


def guided(start: str | os.PathLike[str] = ".", intents: tuple[str, ...] = tuple(INTENTS)) -> int:
    """Ask for goal, intent, sources and materials. Back returns one question."""
    with local_only():
        where = place(start)
        saved = load(where)
        if saved:
            status(where)
            action = prompts.one("You have a saved plan. What now?", [
                ("resume", "Resume it"), ("change", "Change its scope"),
                ("discard", "Cancel the plan"), ("leave", "Leave it")], default="resume")
            if action == "resume":
                return resume(where)
            if action == "discard":
                return cancel(where)
            if action == "leave":
                return 0
        if not where.commit:
            print("No code yet? Run tug bootstrap interview to start without code.")
        choices: dict = {}
        if saved:
            previous = saved[0]
            choices.update(goal=previous.goal, sources=previous.sources, materials=previous.materials,
                           folders=previous.folders)

        def ask_intent() -> str:
            if len(intents) == 1:
                choices["intent"] = intents[0]
                return "next"
            answer = prompts.one("What do you want to do?",
                                 [*((key, INTENTS[key]) for key in intents), *NAVIGATION])
            if answer in ("back", "cancel"):
                return answer
            choices["intent"] = answer
            return "next"

        questions = [lambda: _ask_goal(choices), ask_intent, lambda: _ask_sources(choices),
                     lambda: _ask_materials(choices, where)]
        index = 0
        while True:
            while index < len(questions):
                answer = questions[index]()
                if answer == "cancel":
                    print("Cancelled. No plan was changed.")
                    return 0
                index += {"next": 1, "back": -1}.get(answer, 0)
                index = max(index, 0)
            planned = check(Choices(choices["goal"], choices["intent"], choices["sources"], choices["materials"],
                                    tuple((role, folder) for role, folder in choices.get("folders", ())
                                          if role in choices["sources"])), where)
            preview(planned, where)
            answer = prompts.one("Save this plan?", [("save", "Save the plan"), *NAVIGATION], default="cancel")
            if answer == "save":
                return _confirm_and_save(where, planned)
            if answer == "cancel":
                print("Cancelled. No plan was changed.")
                return 0
            index = len(questions) - 1


# ------------------------------------------------------------------- command


def configure(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", metavar="ACTION")
    plan = actions.add_parser("plan", help="preview and save an authoring plan",
                              description="Preview what an authoring task reads and writes, then save the plan.")
    plan.add_argument("--goal", choices=tuple(GOALS), required=True)
    plan.add_argument("--intent", choices=tuple(INTENTS), default="create")
    plan.add_argument("--source", action="append", choices=(*ROLES, "none"),
                      help="replace the suggested sources. Repeat for several, or use none.")
    plan.add_argument("--material", action="append", choices=tuple(MATERIALS),
                      help="what create reads. Repeat for several (default: templates).")
    plan.add_argument("--folder", action="append", default=[], metavar="ROLE=PATH",
                      help="folder of a new or existing Organisation or Team source")
    plan.add_argument("--preview", action="store_true", help="show the plan without saving it")
    plan.add_argument("--yes", action="store_true", help="save the plan without a question")
    actions.add_parser("status", help="show the saved plan and its next step")
    again = actions.add_parser("resume", help="continue the saved plan and review what changed")
    again.add_argument("--yes", action="store_true", help="confirm the changes without a question")
    actions.add_parser("cancel", help="remove the saved plan. Created files stay.")


def _plan(args: argparse.Namespace, where: Place) -> int:
    if args.goal == "undecided":
        print("Choose the goal that fits, then run tug author plan --goal GOAL.")
        for goal, reason in DECIDE:
            print(f"  {goal} — {reason}")
        return 0
    if args.source and "none" in args.source and len(args.source) > 1:
        raise DataError("Use --source none alone.")
    sources = suggested(args.goal) if not args.source else tuple(r for r in args.source if r != "none")
    folders = []
    for value in args.folder:
        role, separator, folder = value.partition("=")
        if not separator or not folder:
            raise DataError("Use --folder ROLE=PATH.")
        folders.append((role, folder))
    materials = tuple(args.material or ())
    if args.intent == "create" and sources and not materials:
        materials = ("templates",)
    choices = check(Choices(args.goal, args.intent, sources, materials, tuple(folders)), where)
    preview(choices, where)
    if args.preview or not (args.yes or prompts.interactive()):
        show(steps(choices, where), set())
        print("Preview only. Nothing was saved. Repeat with --yes to save this plan.")
        return 0
    if not args.yes and not prompts.confirm("Save this plan?"):
        print("Cancelled. Nothing was saved.")
        return 0
    return _confirm_and_save(where, choices)


def run(args: argparse.Namespace) -> int:
    with local_only():
        where = place(".")
        if args.action == "plan":
            return _plan(args, where)
        if args.action == "resume":
            return resume(where, args.yes)
        if args.action == "cancel":
            return cancel(where)
        if args.action == "status" or not prompts.interactive():
            return status(where)
    return guided(".")
