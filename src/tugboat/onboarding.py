"""Personal onboarding. No preference is used for identity, access or decisions."""

from __future__ import annotations

import contextlib
import os
import tempfile
from pathlib import Path
from typing import NamedTuple

from tugboat import apprepo, paths, prompts, team_repo, teamcopy
from tugboat.address import TeamRepoAddress, parse_team_repo_address
from tugboat.errors import DataError, TugError
from tugboat.gitrun import git, local_only
from tugboat.strict_json import pretty_json, read_json_file

ACTIVITIES = {
    "product": "Review a story or clarify a requirement",
    "developer": "Develop a change",
    "qa": "Check a build or review test evidence",
    "manager": "Review delivery risks and blockers",
    "designer": "Review a design",
    "explore": "Explore the project",
}
ROLES = {"product": "Product", "developer": "Developer", "qa": "QA", "manager": "Manager or delivery lead", "designer": "Designer"}
SCHEMA = "tug.onboarding/1"


class Preferences(NamedTuple):
    activity: str
    roles: tuple[str, ...]
    custom: str = ""


def _name(text: str) -> str:
    if not 1 <= len(text) <= 50 or not text[0].isalpha() or not all(c.isalnum() or c in " -_&" for c in text):
        raise DataError("Use a role name of up to 50 letters, numbers, spaces, hyphens, underscores or &.")
    return text


def _file(address: TeamRepoAddress, account: str) -> Path:
    return paths.tug_home() / "onboarding" / address.host / address.owner.lower() / address.name.lower() / (account.lower() + ".json")


def _load(path: Path) -> Preferences | None:
    if path.is_symlink():
        return None
    try:
        data = read_json_file(path)
        if not isinstance(data, dict) or data.get("schema") != SCHEMA:
            return None
        activity, roles, custom = data.get("activity"), data.get("roles"), data.get("custom", "")
        if not isinstance(activity, str) or activity not in ACTIVITIES or not isinstance(roles, list):
            return None
        if not all(isinstance(role, str) and role in ROLES for role in roles) or len(set(roles)) != len(roles):
            return None
        if not isinstance(custom, str) or not (roles or custom):
            return None
        return Preferences(activity, tuple(roles), _name(custom) if custom else "")
    except (OSError, DataError):
        return None


def _save(path: Path, prefs: Preferences) -> None:
    if not prefs.roles and not prefs.custom:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(pretty_json({"schema": SCHEMA, "activity": prefs.activity, "roles": list(prefs.roles), "custom": prefs.custom}))
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


def _account(address: TeamRepoAddress | None) -> str | None:
    from tugboat import brief

    if address:
        with contextlib.suppress(TugError, OSError):
            return brief.signing_account(address)
    return None


def _context(start: str | os.PathLike[str], team: str | None) -> tuple[TeamRepoAddress | None, bool]:
    """Look for a local team without fetching anything or preparing an app."""
    address = parse_team_repo_address(team) if team else None
    try:
        repo = apprepo.find_app_repo(start)
    except TugError:
        if not address:
            with contextlib.suppress(TugError):
                root = Path(git("rev-parse", "--show-toplevel", cwd=Path(start)))
                if (root / team_repo.MARKER).is_file():
                    address = parse_team_repo_address(git("remote", "get-url", "origin", cwd=root))
        return address, False
    state = teamcopy.read_state(repo)
    if state and not address:
        with contextlib.suppress(DataError):
            address = parse_team_repo_address(state["team_repo"])
    return address, True


def has_guide(address: TeamRepoAddress) -> bool | None:
    """Inspect only the last fetched team revision. None means no local evidence."""
    clone = paths.team_repo_clone(address)
    if (clone / ".git").exists():
        with contextlib.suppress(TugError):
            revision = teamcopy.approved_revision(clone)
            return git("ls-tree", revision, "--", team_repo.GUIDE, cwd=clone).startswith("100")
    return None


ENVIRONMENTS = (
    ("independent", "I work independently."),
    ("application", "We share one application repository."),
    ("repositories", "We share guidance across several repositories."),
    ("standards", "We manage standards across multiple teams."),
    ("join", "I am joining a project that already uses Tugboat."),
    ("explore", "I just want to explore."),
    ("custom", "I want to choose the setup myself."),
)
NAVIGATION = (("back", "Back"), ("cancel", "Cancel"))
SETUP_GUIDE = "https://github.com/selcukyucel/tugboat/blob/main/docs/layered-setup.md"
SUGGESTIONS = {
    "independent": ("Core", "Work offline without a shared repository.", "tug init --solo --preview"),
    "application": ("Core and Project", "Keep shared guidance in the application repository.",
                    "tug init --solo --project NAME --preview"),
    "repositories": ("Core and Team", "Share product guidance across applications.",
                     "tug init --layered --team-repo URL --preview"),
    "standards": ("Core and Organisation", "Share standards across teams.",
                  "tug init --organisation URL --preview"),
}


def recommend(environment: str) -> None:
    """Explain a starting point without loading sources or applying a configuration."""
    name, reason, command = SUGGESTIONS[environment]
    print(f"Recommended setup — {name}. {reason}")
    if environment == "application":
        print("Replace NAME with your project identifier, for example shop.")
    if environment in ("repositories", "standards"):
        print("Replace URL with an independently approved repository address. The preview can contact GitHub.")
    print(f"Preview with `{command}`.")
    print(f"Setup guide — {SETUP_GUIDE}")


def environment() -> str:
    """Return a route. The answer is never stored as a role or an approval."""
    from tugboat import readiness

    choice = prompts.one("How will you use Tugboat?", [*ENVIRONMENTS, *NAVIGATION])
    if choice in SUGGESTIONS:
        recommend(choice)
    elif choice == "explore":
        readiness.reader(None, "explore")
    elif choice == "custom":
        print("Choose a setup. Replace NAME with a project identifier and URL with an approved repository address.")
        print("Shared source previews can contact GitHub.")
        for name, _, command in SUGGESTIONS.values():
            print(f"  {name} — {command}")
        print("Existing Team installation — tug init --team-repo URL")
        print(f"All setup choices — {SETUP_GUIDE}#choose-a-mode")
    return choice


def join() -> str:
    print("This checkout has no Tugboat configuration.")
    print("Ask a teammate for the application repository and branch. Open that checkout and run tug init there.")
    return prompts.one("Do you have an existing Team repository?", [
        ("connect", "Connect to an existing Team repository"),
        ("checkout", "Leave setup to find the application checkout"),
        *NAVIGATION,
    ], default="checkout")


def choose(start: str | os.PathLike[str], team: str | None, *, installed: bool = False) -> int | None:
    """Return an exit code for readers and returning users. None starts app setup."""
    from tugboat import onboarding_progress, readiness

    with local_only():
        address, in_app = _context(start, team)
        account = _account(address)
        prefs = _load(_file(address, account)) if address and account else None
        progress = onboarding_progress.load(apprepo.find_app_repo(start), address) if address and in_app else None
    suggested = [prefs.activity, *prefs.roles] if prefs else []
    order = dict.fromkeys([*suggested, *ACTIVITIES])
    print(f"Welcome to {address.slug}." if address else "Welcome to Tugboat.")
    options = [(key, ACTIVITIES[key]) for key in order]
    default = prefs.activity if prefs else ("developer" if in_app else "explore")
    if installed:
        options.append(("check", "Check this Team installation (tug init --check)"))
    if prefs or progress:
        options.append(("resume", f"Resume — {ACTIVITIES[default]}"))
        if progress and default == "developer":
            default = "resume"
    if installed and default == "developer":
        default = "check"
    question = "What do you want to do?" if installed else "What do you want to do first?"
    activity = prompts.one(question, options, default=default)
    if activity == "check":
        return readiness.run(start, team, "developer", None, resume=False)
    if activity == "resume":
        return readiness.run(start, team, None, None, resume=True)
    if activity == "developer":
        if not in_app:
            raise TugError("Open the app repository in Terminal and run tug init there. Choose Explore to read the team guide.")
        return None
    personalise(address, activity)
    readiness.reader(address, activity)
    return 0


def personalise(address: TeamRepoAddress | None, activity: str) -> None:
    account = _account(address)
    path = _file(address, account) if address and account else None
    saved = _load(path) if path else None
    if account and address:
        from tugboat import decisionpolicy

        print(f"Local preferences for @{account} in {address.slug}. Type none to clear them.")
        if not saved:
            with contextlib.suppress(TugError, OSError):
                roles = decisionpolicy.suggest_roles(paths.team_repo_clone(address), account)
                if roles:
                    print("Team role suggestions: " + ", ".join(roles))
    else:
        print("No registered account found. Your choices apply only to this visit.")
    print("Roles personalise guidance. They grant no permissions.")
    options = [*ROLES.items(), ("custom", "Other team role")]
    default = list(saved.roles) if saved else []
    if saved and saved.custom:
        options.append(("keep", saved.custom))
        default.append("keep")
    choices = prompts.many("Which roles describe your work? Select several or type none to skip.", options, default=default)
    custom = saved.custom if saved and "keep" in choices else ""
    if "custom" in choices:
        custom = prompts.text("Team role name", check=_name)
    prefs = Preferences(activity, tuple(key for key in choices if key in ROLES), custom)
    if path and saved != prefs:
        try:
            _save(path, prefs)
        except OSError:
            print("Could not save the preferences. You can continue with this visit.")
    labels = [ROLES[key] for key in prefs.roles]
    if custom:
        labels.append(custom)
    if labels:
        print("Your roles: " + ", ".join(labels))
    for role in prefs.roles:
        if role != activity:
            print(f"Also available for {ROLES[role]} — {ACTIVITIES[role]}.")


def example(activity: str) -> None:
    example = {
        "product": "The story requires a delivery fee before payment. Ask Product whether an estimate is acceptable.",
        "qa": "Build 184 passed the exact fee check. The label failed. Test the offline case next.",
        "manager": "A missing label blocks release. Check the fix owner and the next review date.",
        "designer": "Compare an estimate with a confirmed fee. Check the screen reader announcement.",
        "explore": "Follow the checkout story from the requirement to the test results.",
    }
    print("Example only — " + example[activity])
