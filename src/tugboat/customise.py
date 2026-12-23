"""Keyboard setup for a new checkout. Keep answers only for this visit."""

from contextlib import nullcontext
from dataclasses import dataclass, field

from tugboat import apprepo, cli, guided, initstate, layerinit, prompts, recommendation
from tugboat.address import parse_team_repo_address
from tugboat.errors import TugError
from tugboat.gitrun import local_only
from tugboat.layers import Role

OPTIONAL = (Role.PROJECT, Role.TEAM, Role.ORGANISATION)
NAVIGATION = [("back", "Back"), ("cancel", "Cancel")]


@dataclass
class Visit:
    answers: dict[str, str] = field(default_factory=dict)
    selections: dict[str, frozenset[Role]] = field(default_factory=dict)


def _sources():
    print("Enter the SSH or HTTPS address of an approved repository for each shared source.")
    print("Team guidance supplies shared instructions. It does not connect an existing Team installation.")
    print("For an existing Team installation, use tug init --team-repo URL separately.")
    print("To prepare a source, put tugboat-layer.json at the root of a separate repository.")
    print("Set schema to tug.layer/1. Include id, version and role (team or organisation).")
    print("Ask your administrator to approve its address and commit in tugboat-trust.json.")
    print("Setup does not create or push repositories.")
    print("To create the files of a new source from a preview, run tug layer new.")
    print("Source format — " + recommendation.SOURCE_GUIDE)
    print("All setup choices — " + recommendation.GUIDE + "#choose-a-mode")
    for selected in recommendation.INITIAL.values():
        print(f"  {recommendation.name(selected)} — {recommendation.preview_command(selected)}")


def _details(selected, answers):
    shared = selected & recommendation.SHARED
    command = ["init", "--layered" if shared else "--solo"]
    if len(selected) > 1:
        print("Type :back to change sources or :cancel to leave setup. Press Enter to reuse a shown answer.")
    for role in OPTIONAL:
        if role not in selected:
            continue
        project = role == Role.PROJECT
        label = "Project identifier" if project else f"Approved {role.title()} repository address"
        check = guided.project_identifier if project else parse_team_repo_address
        value = prompts.text(label, default=answers.get(role),
                             check=lambda text: None if text in (":back", ":cancel") else check(text))
        if value in (":back", ":cancel"):
            return value[1:]
        answers[role] = value
        flag = "--team-repo" if role == Role.TEAM else "--" + role.value
        command.extend([flag, value])
    if Role.PROJECT in selected and not shared:
        platform = prompts.one("Project platform", [
            ("general", "General"), ("ios", "iOS"), ("android", "Android"), *NAVIGATION
        ], default=answers.get("platform", "general"))
        if platform in ("back", "cancel"):
            return platform
        answers["platform"] = platform
        if platform != "general":
            command.extend(["--platform", platform])
    return cli.build_parser().parse_args(command)


def _resolved(result):
    print(f"Application — {result.document['repo'] or 'local checkout'}")
    print(f"Platform — {result.document['platform']}")
    for previous, current in result.snapshot.replacements:
        print(f"{current.item.kind}:{current.item.id} — {current.path} replaces {previous.path}.")
    for definition in result.snapshot.effective:
        if definition.role != Role.CORE:
            item = definition.item
            value = (" enabled" if item.enabled else " disabled") if item.kind == "requirement" else ""
            print(f"Effective {item.category} {item.kind}:{item.id}{value} — {definition.path}")


def run(start, environment: str, selected: frozenset[Role], visit: Visit) -> str | int:
    with local_only():
        repo = apprepo.find_app_repo(start)
    while True:
        provisioned = initstate.require_fresh(repo, allow_approval=True)
        recommendation.describe(selected, provisioned=provisioned, custom=True)
        print("Core stays selected. Later sources can replace defaults and add guidance. Mandatory requirements still apply.")
        shared = bool(selected & recommendation.SHARED)
        if shared:
            print("Team guidance does not connect an existing Team installation. Choose help to prepare a repository.")
            print("Preview uses the approved application and platform. Account checks can refresh the cache even if you cancel.")
        options = [(role.value, ("Remove " if role in selected else "Add ") + role.title()
                    + " — " + recommendation.DESCRIPTIONS[role]) for role in OPTIONAL]
        action = prompts.one("Customise setup", [
            *options, ("preview", "Review details and preview changes"),
            ("help", "Connect or prepare a shared source"), *NAVIGATION
        ])
        if action in ("back", "cancel"):
            visit.selections[environment] = selected
            return action
        if action == "help":
            _sources()
            continue
        if action != "preview":
            selected = selected.symmetric_difference({Role(action)})
            continue
        if provisioned and not shared:
            print("Select the approved shared sources. Local setup cannot remove approval.")
            continue
        args = _details(selected, visit.answers)
        if args == "back":
            continue
        if args == "cancel":
            return "cancel"
        decision = None

        def confirm(result):
            nonlocal decision
            _resolved(result)
            label = "Install and enrol this checkout with the listed sources" if shared else "Install these changes"
            decision = prompts.one("Apply this preview?", [("apply", label), *NAVIGATION], default="cancel")
            return decision == "apply"

        initstate.require_fresh(repo, allow_approval=shared)
        with local_only():
            guided.warn_ignored(repo, Role.PROJECT in selected, manifest=shared)
        try:
            with nullcontext() if shared else local_only():
                status = layerinit.run(args, guided_repo=repo, confirm=confirm)
        except TugError as error:
            if decision is not None:
                raise
            raise TugError(f"{error}\nCheck the selected sources, approvals and conflicting definitions. "
                           "Run tug init again to preview corrections.") from error
        if decision == "back":
            continue
        return "cancel" if decision == "cancel" else status
