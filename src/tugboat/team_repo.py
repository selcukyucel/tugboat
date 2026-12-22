"""Check a team repo folder, and write the starter layout into a new one."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable, Iterator
from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Any, NamedTuple

from tugboat import formats, frontmatter, note_evidence, signing
from tugboat.errors import DataError, TugError
from tugboat.strict_json import read_json_file
from tugboat.version import installed_version

MAX_MARKDOWN_BYTES = 512 * 1024
MARKER = "tugboat.json"
PROFILE = "profile.json"
GUIDE = "onboarding/README.md"
# Builder bundles, from contract version 2. Piper owns the files inside.
BUILDER = "builder"
# Folder READMEs explain a format. They are never read as a rule or a note.
SKIPPED_NAMES = frozenset({"README.md"})


class Problem(NamedTuple):
    path: str
    message: str
    level: str  # "error" or "warning"


class Report(NamedTuple):
    files_checked: int
    problems: list[Problem]

    @property
    def errors(self) -> list[Problem]:
        return [problem for problem in self.problems if problem.level == "error"]

    @property
    def warnings(self) -> list[Problem]:
        return [problem for problem in self.problems if problem.level == "warning"]


def read_markdown(path: Path) -> tuple[dict[str, Any], str]:
    try:
        with path.open("rb") as handle:
            raw = handle.read(MAX_MARKDOWN_BYTES + 1)
    except OSError as error:
        raise DataError(f"cannot be read: {error.strerror or error}") from error
    if len(raw) > MAX_MARKDOWN_BYTES:
        raise DataError(f"is larger than {MAX_MARKDOWN_BYTES} bytes")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise DataError("is not valid UTF-8") from error
    return frontmatter.parse(text)


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise DataError("cannot be read as text") from error


def _markdown_files(folder: Path) -> Iterator[Path]:
    if not folder.is_dir():
        return
    for current, folders, files in os.walk(folder, followlinks=False):
        folders.sort()
        for name in sorted(files):
            if name.endswith(".md") and name not in SKIPPED_NAMES:
                yield Path(current) / name


class _Checker:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.problems: list[Problem] = []
        self.files_checked = 0

    def rel(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()

    def error(self, path: Path | str, message: str) -> None:
        self.problems.append(Problem(path if isinstance(path, str) else self.rel(path), message, "error"))

    def warning(self, path: Path | str, message: str) -> None:
        self.problems.append(Problem(path if isinstance(path, str) else self.rel(path), message, "warning"))

    def attempt(self, path: Path, read: Callable[[], Any]) -> Any | None:
        """Run one check on one file. Record a problem instead of stopping."""
        self.files_checked += 1
        if path.is_symlink():
            self.error(path, "is a symbolic link. Links are not allowed in a team repo.")
            return None
        try:
            return read()
        except DataError as error:
            self.error(path, str(error))
            return None

    def json_file(self, name: str, validate: Callable[[object], dict[str, Any]], *, required: bool = True) -> dict[str, Any] | None:
        path = self.root / name
        if not path.exists() and not path.is_symlink():
            if required:
                self.error(name, "is missing")
            return None
        return self.attempt(path, lambda: validate(read_json_file(path)))

    def markdown(self, path: Path, validate: Callable[[dict[str, Any], str], dict[str, Any]]) -> dict[str, Any] | None:
        return self.attempt(path, lambda: validate(*read_markdown(path)))


def _bootstrap_history(check: _Checker) -> None:
    from tugboat import bootstrap_history as history

    base = check.root / history.ROOT
    if base.is_symlink() or (base.exists() and not base.is_dir()):
        check.error(base, "expected a bootstrap history directory")
    elif base.is_dir():
        for app in sorted(base.iterdir()):
            if app.is_symlink() or not app.is_dir():
                check.error(app, "expected an app history directory")
                continue
            records = []
            for path in sorted(app.iterdir()):
                name = check.rel(path)
                row = check.json_file(name, lambda value: history.check(value, name))
                if row:
                    records.append((name, row))
            try:
                history.check_chain(records)
            except DataError as error:
                check.error(app, str(error))


def check_team_repo(root: str | os.PathLike[str]) -> Report:
    """Check every file Tugboat reads in a team repo. Never raises for bad content."""
    base = Path(root)
    if not base.is_dir():
        raise TugError(f"{base} is not a folder")
    check = _Checker(base.resolve())
    root_path = check.root

    marker = check.json_file(MARKER, formats.validate_marker)
    if marker is None:
        if not check.problems or check.problems[-1].message == "is missing":
            check.problems[-1:] = [Problem(MARKER, "is missing. This folder is not a Tugboat team repo.", "error")]
        return Report(check.files_checked, check.problems)
    contract = formats.contract_of(marker)
    _bootstrap_history(check)

    def matches(name: str, document: dict[str, Any] | None, kind: str) -> dict[str, Any] | None:
        """A JSON file must have the version that the contract version gives it."""
        expected = f"tug.{kind}/{contract}"
        if document is not None and document["schema"] != expected:
            check.error(name, f'has "schema": "{document["schema"]}", and {MARKER} says contract version {contract}, which needs "{expected}"')
            return None
        return document

    profile = None
    if not (root_path / PROFILE).exists():
        check.warning(PROFILE, "is not there yet. `tug init` creates it.")
    else:
        profile = matches(PROFILE, check.json_file(PROFILE, formats.validate_profile), "profile")
    if profile:
        from tugboat import ciworkflows
        for key in profile["ci_features"]:
            feature = ciworkflows.FEATURES.get(key)
            if feature and not (root_path / feature.reusable).is_file():
                check.warning(feature.reusable, f"is not there, and the project profile selects the {feature.label}. The check in each app repo would fail.")
    matches("permissions/protected-paths.json", check.json_file("permissions/protected-paths.json", formats.validate_protected_paths), "protected-paths")
    check.json_file("permissions/ai-tools.json", formats.validate_ai_tools)
    from tugboat import decisionpolicy, delegation, radar, reviewplan, risks, waiting
    check.json_file(delegation.FILE, delegation.validate_hosts, required=False)
    check.json_file(reviewplan.FILE, reviewplan.validate, required=False)
    check.json_file(waiting.FILE, waiting.validate, required=False)
    check.json_file(radar.FILE, radar.validate, required=False)
    authority = check.json_file(decisionpolicy.FILE, lambda data: decisionpolicy.validate(data, profile), required=False)
    estate = matches("estate/estate.json", check.json_file("estate/estate.json", formats.validate_estate), "estate")
    if estate and profile:
        # A repo name that is typed wrong here makes every owner lookup in that repo come back empty.
        registered = {repo["github"].lower(): repo["platform"] for repo in profile["app_repos"]}
        for app in estate["apps"]:
            platform = registered.get(app["repo"].lower())
            if platform is None:
                check.warning("estate/estate.json", f"app '{app['id']}' names the repo {app['repo']}, which is not in the project profile")
            elif platform != app["platform"]:
                check.warning("estate/estate.json", f"app '{app['id']}' has platform {app['platform']}, and the project profile says {app['repo']} is {platform}")

    policies = root_path / "policies"
    ai_use = policies / "ai-use.md"
    if ai_use.exists() or ai_use.is_symlink():
        check.markdown(ai_use, formats.validate_ai_use)
    else:
        check.warning("policies/ai-use.md", "is not there. The team has no AI use policy.")
    scopes = formats.contract_scopes(contract)
    for folder in sorted(item for item in policies.iterdir() if item.is_dir()) if policies.is_dir() else ():
        if folder.name not in scopes:
            later = " The scope general needs contract version 2." if folder.name in formats.RULE_SCOPES else ""
            check.error(folder, f"is not a rule scope. Rules are kept for {', '.join(scopes)} only.{later}")
    rule_ids: dict[str, str] = {}
    rule_statuses: dict[str, str] = {}
    eligible = set()
    for scope in scopes:
        for path in _markdown_files(root_path / "policies" / scope):
            rule = check.markdown(path, lambda fields, body: formats.validate_rule(fields, body, contract=contract))
            if rule is None:
                continue
            if rule["scope"] != scope:
                check.error(path, f"has scope '{rule['scope']}' and must be in policies/{rule['scope']}/")
            if path.name != f"{rule['id']}.md":
                check.error(path, f"must be named {rule['id']}.md, after its id")
            if rule["id"] in rule_ids:
                check.error(path, f"uses rule id {rule['id']}, which {rule_ids[rule['id']]} already uses")
            else:
                rule_ids[rule["id"]] = check.rel(path)
                rule_statuses[rule["id"]] = rule["status"]
                if risks.eligible(rule):
                    eligible.add(rule["id"])
    if authority:
        for route in authority["rules"].values():
            for identifier, _ in route.get("exceptions", ()):
                if identifier not in eligible:
                    check.error(decisionpolicy.FILE, f"{identifier} is not an eligible adopted rule")

    from tugboat import retention

    check.json_file(retention.FILE, retention.validate, required=False)
    registered_repos = {repo["github"].lower() for repo in profile["app_repos"]} if profile else None
    evidence = check.json_file(note_evidence.FILE, note_evidence.validate, required=False)
    if evidence and registered_repos is not None:
        for repo in sorted(set(evidence["repos"]) - registered_repos):
            check.error(note_evidence.FILE, f"app repo {repo} is not registered in the project profile")
    for path in _markdown_files(root_path / "knowledge"):
        note = check.markdown(path, formats.validate_note)
        if note is not None and registered_repos is not None and note["repo"].lower() not in registered_repos:
            check.warning(path, f"is about the repo {note['repo']}, which is not in the project profile. No agent will load it.")
    from tugboat import note_conflicts

    conflicts = root_path / note_conflicts.SHARED_FOLDER
    if conflicts.is_symlink() or (conflicts.exists() and not conflicts.is_dir()):
        check.error(conflicts, "expected a note conflict directory")
    elif conflicts.is_dir():
        for path in sorted(conflicts.glob("*.json")):
            report = check.attempt(path, lambda: note_conflicts.validate_shared(
                read_json_file(path, max_bytes=note_conflicts.MAX_BYTES), path.stem))
            if report and registered_repos is not None and report["repo"].lower() not in registered_repos:
                check.error(path, "the conflict report names an unregistered app repo")

    decision_ids: dict[str, str] = {}
    for path in _markdown_files(root_path / "decisions"):
        decision = check.markdown(path, formats.validate_decision)
        if decision is None:
            continue
        if decision["repo"] and registered_repos is not None and decision["repo"].lower() not in registered_repos:
            check.warning(path, f"is about the repo {decision['repo']}, which is not in the project profile. No agent will get it.")
        if not path.name.startswith(decision["id"]):
            check.error(path, f"must have a file name that starts with {decision['id']}")
        if decision["id"] in decision_ids:
            check.error(path, f"uses id {decision['id']}, which {decision_ids[decision['id']]} already uses")
        else:
            decision_ids[decision["id"]] = check.rel(path)

    for path in _markdown_files(root_path / "agents"):
        agent = check.markdown(path, formats.validate_agent)
        if agent is None:
            continue
        if path.name != f"{agent['name']}.md":
            check.error(path, f"must be named {agent['name']}.md, after its name")
        for rule_id in agent["rules"]:
            if rule_id not in rule_ids:
                check.error(path, f"names rule {rule_id}, which is not in policies/")
            elif rule_statuses[rule_id] != "adopted":
                check.warning(path, f"names rule {rule_id}, which is an example. An example rule is not applied.")
        for platform in formats.platforms_of_rules(agent["rules"]):
            if profile and not any(repo["platform"] == platform for repo in profile["app_repos"]):
                check.warning(path, f"names only {platform} rules, and the project profile has no {platform} repo. No agent tool will get the definition.")

    from tugboat import promptcontracts

    adopted = {key for key, status in rule_statuses.items() if status == "adopted"}

    def check_skill(path: Path):
        fields, body = read_markdown(path)
        result = formats.validate_skill_header(fields)
        rendered = promptcontracts.override(fields, body, adopted=adopted)
        if rendered is None and (promptcontracts.ROOT / "skills" / result["name"]).is_dir():
            check.warning(path, "legacy skill override has no contract. Migrate to contract_version: 1 with rule IDs.")
        return result

    skills = root_path / "skills"
    if skills.is_dir():
        for folder in sorted(item for item in skills.iterdir() if item.is_dir()):
            path = folder / "SKILL.md"
            if not path.exists():
                check.error(folder, "has no SKILL.md")
                continue
            skill = check.attempt(path, lambda path=path: check_skill(path))
            if skill is None:
                continue
            if skill["name"] != folder.name:
                check.error(path, f"has name '{skill['name']}' and must be in a folder with that name")
            named = formats.rule_ids_named(path.read_text(encoding="utf-8"))
            if not named:
                check.warning(path, "names no rule ID. A skill names the rules it applies, such as IOS-001.")
            for rule_id in named:
                if rule_id not in rule_ids:
                    check.error(path, f"names rule {rule_id}, which is not in policies/")
                elif rule_statuses[rule_id] != "adopted":
                    check.warning(path, f"names rule {rule_id}, which is an example. An example rule is not applied.")
            for platform in formats.platforms_of_rules(named):
                if profile and not any(repo["platform"] == platform for repo in profile["app_repos"]):
                    check.warning(path, f"names only {platform} rules, and the project profile has no {platform} repo. No agent will get the skill.")

    builder = root_path / BUILDER
    if contract >= 2 and builder.is_dir():
        # Piper defines the files of a Builder bundle and checks them. Tugboat only refuses a link, as everywhere.
        for current, folders, files in os.walk(builder, followlinks=False):
            for name in sorted([*folders, *files]):
                if (Path(current) / name).is_symlink():
                    check.error(Path(current) / name, "is a symbolic link. Links are not allowed in a team repo.")

    signers = root_path / signing.SIGNERS_FILE
    if signers.exists() or signers.is_symlink():
        check.attempt(signers, lambda: signing.parse_signers(_read_text(signers)))
    else:
        check.warning(signing.SIGNERS_FILE, "is not there. Without the team's signing keys no task record can be verified. `tug signing propose` adds a key.")

    order = {"error": 0, "warning": 1}
    return Report(check.files_checked, sorted(check.problems, key=lambda problem: (order[problem.level], problem.path)))


# ------------------------------------------------------------ starter layout


def _starter_files(folder: Traversable, prefix: str = "") -> Iterator[tuple[str, Traversable]]:
    for item in sorted(folder.iterdir(), key=lambda entry: entry.name):
        if item.name.startswith(("__", ".")):
            continue
        # A folder cannot start with a dot inside the package, so ".github" is stored as "dot-github".
        name = "." + item.name[4:] if item.name.startswith("dot-") else item.name
        if item.is_dir():
            yield from _starter_files(item, f"{prefix}{name}/")
        else:
            yield f"{prefix}{name}", item


def starter_layout() -> dict[str, str]:
    """The starter files as {path: text}, with the tool's release tag filled in."""
    tag = installed_version().tag
    source = resources.files("tugboat").joinpath("starter")
    return {path: item.read_text(encoding="utf-8").replace("{{TUG_TAG}}", tag) for path, item in _starter_files(source)}


def _has_guide_link(readme: str) -> bool:
    """Look for a direct Markdown link outside code examples and comments."""
    text = formats.outside_code_fences(readme)
    text = re.sub(r"<!--.*?(?:-->|\Z)", "", text, flags=re.S)
    text = re.sub(r"(?<!`)(`++).*?(?<!`)\1(?!`)", " ", text, flags=re.S)
    link = re.compile(rf"(?<![!\\])\[[^\[\]\n]+\]\((?:\./)?{re.escape(GUIDE)}(?:#[^)\s]+)?\)")
    return any(link.search(line) for line in text.splitlines() if not line.startswith(("    ", "\t")))


def guide_changes(tree: Path) -> dict[str, bytes]:
    """Prepare only the two documentation changes from the fresh proposal worktree."""
    root = tree / "README.md"
    guide = tree / GUIDE
    if root.is_symlink() or guide.parent.is_symlink() or guide.is_symlink():
        raise TugError("The guide or README path is a symbolic link. Nothing was proposed.")
    if guide.exists():
        raise TugError(f"{GUIDE} already exists. Keep the team's guide and review it in GitHub.")
    if guide.parent.exists() and not guide.parent.is_dir():
        raise TugError("The onboarding path is already in use. Nothing was proposed.")
    if root.exists() and (not root.is_file() or root.stat().st_size > MAX_MARKDOWN_BYTES):
        raise TugError("The team README is not a regular Markdown file within the size limit.")
    original = root.read_bytes() if root.exists() else b""
    try:
        readme = original.decode("utf-8")
    except UnicodeDecodeError as error:
        raise TugError("The team README is not UTF-8. Nothing was proposed.") from error
    files = starter_layout()
    changes = {GUIDE: files[GUIDE].encode()}
    if not _has_guide_link(readme):
        link = next(line for line in files["README.md"].splitlines() if f"]({GUIDE})" in line)
        changes["README.md"] = original + (b"\n\n" if original else b"") + link.encode() + b"\n"
    if any(len(data) > MAX_MARKDOWN_BYTES for data in changes.values()):
        raise TugError("The guide would exceed the Markdown size limit. Nothing was proposed.")
    return changes


def new_team_repo(target: str | os.PathLike[str], *, agent_tools: list[str] | None = None) -> list[str]:
    """Write the starter layout into an empty folder. An existing .git folder is fine."""
    folder = Path(target)
    if folder.exists() and not folder.is_dir():
        raise TugError(f"{folder} is not a folder")
    if folder.is_dir():
        present = sorted(item.name for item in folder.iterdir() if item.name != ".git")
        if present:
            raise TugError(f"{folder} is not empty (found {present[0]}). The starter layout is only written into an empty folder.")
    files = starter_layout()
    if agent_tools is not None:
        from tugboat import aitools

        if not agent_tools:
            raise TugError("Select at least one approved coding tool. An empty list would remove all tool restrictions.")
        register = json.loads(files[aitools.FILE])
        entries = [aitools.agent_entry(tool) for tool in agent_tools]
        if register["agent_tools"] != entries:
            register["agent_tools"] = entries
            formats.validate_ai_tools(register)
            files[aitools.FILE] = json.dumps(register, indent=2, ensure_ascii=False) + "\n"
    for path, text in files.items():
        destination = folder / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(text, encoding="utf-8")
    return sorted(files)
