"""Read-only setup choices for a fresh application checkout."""

from __future__ import annotations

import os

from tugboat import apprepo, initstate, layerinit, layersync, prompts
from tugboat.layers import Role

GUIDE = "https://github.com/selcukyucel/tugboat/blob/main/docs/layered-setup.md"
SOURCE_GUIDE = "https://github.com/selcukyucel/tugboat/blob/main/docs/team-repo-contract.md#configuration-sources-and-piper-compatibility"
INITIAL = {
    "independent": frozenset({Role.CORE}),
    "application": frozenset({Role.CORE, Role.PROJECT}),
    "repositories": frozenset({Role.CORE, Role.TEAM}),
    "standards": frozenset({Role.CORE, Role.ORGANISATION}),
}
SHARED = frozenset({Role.TEAM, Role.ORGANISATION})
DESCRIPTIONS = {
    Role.CORE: "Tugboat maintainers ship Core with the CLI so you can work offline.",
    Role.ORGANISATION: "Your engineering organisation maintains common standards and tool policies across teams.",
    Role.TEAM: "Your product team maintains shared knowledge and workflows for several applications.",
    Role.PROJECT: "Application maintainers keep commands and guidance with the code so everyone uses the same project settings.",
}


def name(selected: frozenset[Role]) -> str:
    names = [role.title() for role in DESCRIPTIONS if role in selected]
    if len(names) == 1:
        return names[0]
    return ", ".join(names[:-1]) + " and " + names[-1]


def preview_command(selected: frozenset[Role]) -> str:
    args = ["tug", "init"]
    if not selected & SHARED:
        args.append("--solo")
    if Role.TEAM in selected:
        args.extend(["--layered", "--team-repo", "TEAM_URL" if SHARED <= selected else "URL"])
    if Role.ORGANISATION in selected:
        args.extend(["--organisation", "ORG_URL" if SHARED <= selected else "URL"])
    if Role.PROJECT in selected:
        args.extend(["--project", "NAME"])
    return " ".join([*args, "--preview"])


def describe(selected: frozenset[Role], *, provisioned: bool = False, custom: bool = False) -> None:
    shared = selected & SHARED
    label = "Selected setup" if custom else "Recommended setup"
    print(f"{label} — {name(selected)}.")
    # Only the installer reads the approved Team manifest and resolves its parent.
    count = "1 or 2" if shared == {Role.TEAM} else str(len(shared))
    print(f"Extra Git repositories: {count}")
    print("Review only. Changing choices does not install files or contact a remote.")
    for role, description in DESCRIPTIONS.items():
        if role in selected and (not custom or role == Role.CORE):
            print(f"  {role.title()} — {description}")
    if not custom and Role.PROJECT not in selected:
        print("You can add Project for application commands and guidance.")
    if shared == {Role.ORGANISATION}:
        print("Team is optional. Add it for shared product knowledge.")
    if shared == {Role.TEAM}:
        print("Team uses one repository. A parent Organisation requires a second approved repository.")
        print("The preview confirms the count after checking the approved sources.")
    tracked = [apprepo.LOCK]
    if len(selected) > 1:
        tracked.append(apprepo.CONFIG)
    if Role.PROJECT in selected:
        tracked.append(apprepo.PROJECT + "/ (if present)")
    print("Track in Git after review — " + ", ".join(tracked))
    print("Generated host files, caches, settings and task records stay on this machine.")
    layerinit.capabilities()
    print(layersync.REVIEW_LIMIT)
    if shared:
        if provisioned:
            print("Local approval file found. Preview checks each address, revision and tool policy.")
        else:
            print("Missing local approval. You can start locally now or obtain approval for the shared sources.")
            print("Ask your administrator for tugboat-trust.json in the Git common directory.")
        print("An account-based preview contacts GitHub to check access and can download revisions into a local cache.")
        print("A trusted local cache allows an offline preview.")
        print("A failed account check blocks offline reuse until an online check succeeds.")
    elif provisioned:
        print("Local approval file found. Select the approved shared sources before preview.")
    else:
        print("You can preview this setup offline without a Git remote, tracker or signing key.")


def _next_steps(selected: frozenset[Role]) -> None:
    if selected & SHARED:
        section = "#attach-or-change-a-shared-source" if Role.TEAM in selected else "#use-organisation-without-team"
        print("Connect approved sources — " + GUIDE + section)
        print("Prepare a new shared repository and its tugboat-layer.json with tug layer new — " + GUIDE + "#create-a-new-source")
        print("Replace each URL placeholder with the approved repository address before running the preview.")
    if Role.PROJECT in selected:
        print("Replace NAME with your project identifier, for example shop.")
    print(f"Preview with `{preview_command(selected)}`.")


def review(start: str | os.PathLike[str], environment: str,
           selected: frozenset[Role] | None = None) -> str | frozenset[Role]:
    selected = selected or INITIAL[environment]
    while True:
        provisioned = initstate.require_fresh(start, allow_approval=True)
        describe(selected, provisioned=provisioned)
        actions = [("continue", "Continue to preview instructions"), ("change", "Change the recommendation"),
                   ("learn", "Learn about layers"), ("back", "Back"), ("cancel", "Cancel")]
        if provisioned:
            actions[0] = ("custom", "Customise sources and preview approved setup")
            if selected & SHARED:
                actions.append(("continue", "Show the preview command only"))
        elif selected & SHARED:
            actions.append(("local", "Start locally without shared sources"))
        else:
            core = ("solo", "Start locally")
            project = ("project", "Keep project guidance in this repository")
            first, other = (project, core) if Role.PROJECT in selected else (core, project)
            actions = [first, *actions[1:], other, ("continue", "Show the preview command only")]
        if not provisioned:
            actions.append(("custom", "Customise sources and preview setup"))
        action = prompts.one("What would you like to do?", actions, default=actions[0][0])
        if action == "custom":
            return selected
        if action == "continue":
            initstate.require_fresh(start, allow_approval=bool(selected & SHARED))
            if selected & SHARED and not provisioned:
                print("After approval, run tug init again and select the same answer to preview the approved setup.")
            _next_steps(selected)
            return "done"
        if action == "change":
            choices = [(role.value, ("Remove " if role in selected else "Add ") + role.title())
                       for role in (Role.PROJECT, Role.TEAM, Role.ORGANISATION)]
            choice = prompts.one("Which source would you like to change?",
                                 [*choices, ("back", "Back"), ("cancel", "Cancel")])
            if choice == "cancel":
                return "cancel"
            if choice != "back":
                selected = selected.symmetric_difference({Role(choice)})
        elif action == "learn":
            for role, description in DESCRIPTIONS.items():
                print(f"{role.title()} — {description}")
            print("Tugboat reads these layers in order. Later layers cannot weaken mandatory rules.")
            print("Use a separate Git repository for each shared layer. Project stays in the application repository.")
            print("Setup choices — " + GUIDE + "#choose-a-mode")
        elif action == "local":
            selected = selected - SHARED
        else:
            return action
