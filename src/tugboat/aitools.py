"""The AI tool register: the team's list of approved agent tools, models, and MCP servers.

The register is `permissions/ai-tools.json` in the team repo. It changes
only through a pull request there. This module reads it from the app repo's
copy of the approved revision, hands it to the agent, and answers whether a
configured MCP server is on the list.

One rule for all three groups: a group with entries is the whole list, and
anything else in that group is not approved. An empty group means the team
has not made that list yet, so nothing in it is checked.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import urlsplit

from tugboat import apprepo, formats, observed, teamcopy
from tugboat.errors import DataError
from tugboat.strict_json import parse_json, read_json_file

FILE = "permissions/ai-tools.json"
COPY_PATH = f"{apprepo.LOCAL_FOLDER}/{teamcopy.COPY_FOLDER}/{FILE}"
GROUPS = (("agent_tools", "Agent tools"), ("models", "Models"), ("mcp_servers", "MCP servers"))


class Register(NamedTuple):
    entries: dict[str, Any] | None  # the checked register. None when there is none to use.
    problem: str | None = None  # why it could not be read

    def lists_codex(self) -> bool:
        return bool(self.entries and self.entries["agent_tools"]) and not self.excludes(observed.CODEX)

    def excludes(self, surface: str) -> bool:
        tools = self.entries["agent_tools"] if self.entries else []
        return bool(tools) and not any(tool["id"] == surface for tool in tools)


class Eligibility(NamedTuple):
    status: str
    source: str
    reason: str
    repair: str
    requirements: tuple[dict, ...] = ()

    @property
    def allowed(self) -> bool:
        return self.status == "eligible"


def eligibility(registers: dict[str, Register], surface: str, *, shared: bool = True) -> Eligibility:
    """Resolve host access independently of headings, hook trust and model access."""
    if surface not in observed.SURFACES:
        return Eligibility("unknown", "host", "Unknown coding host.", "Select a supported host.")
    explicit = not shared
    for source, register in registers.items():
        if register.problem:
            return Eligibility("unknown", source, register.problem, "Repair the register and run tug sync.")
        if register.excludes(surface):
            return Eligibility("denied", source, "The register excludes this host.",
                               "Request a reviewed register change, then run tug sync.")
        explicit |= register.lists_codex()
    if surface == observed.CODEX and not explicit:
        return Eligibility("unknown", FILE, "Shared sources require explicit Codex approval.",
                           "Request a reviewed Codex register entry, then run tug sync.")
    return Eligibility("eligible", ", ".join(registers) or "local rules", "Host scope permits this host.", "")


def agent_entry(surface: str) -> dict[str, str]:
    if surface not in observed.NAMES:
        raise DataError("Unknown coding tool.")
    return {"id": surface, "name": observed.NAMES[surface]}


def with_agent(text: str, surface: str) -> str:
    """Extend a restricted list without changing other permissions or restricting an empty list."""
    data = parse_json(text)
    if not Register(formats.validate_ai_tools(data)).excludes(surface):
        raise DataError("The agent tool list does not exclude this tool. Nothing was changed.")
    data["agent_tools"].append(agent_entry(surface))
    formats.validate_ai_tools(data)
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def load(repo: Path) -> Register:
    """Read the register from the app repo's copy of the team repo."""
    file = teamcopy.copy_path(repo) / FILE
    if file.is_symlink() or not file.is_file():
        return Register(None)
    try:
        return Register(formats.validate_ai_tools(read_json_file(file)))
    except DataError as error:
        return Register(None, f"the AI tool register {FILE} was not loaded: {str(error).replace(str(file), FILE)}")


def approval_warning(surface: str) -> str:
    """Use only built-in names and commands in the developer's notification."""
    return (
        f"{observed.NAMES[surface]} is not approved by your team. Hook setup and sync do not grant approval. "
        f"Run tug setup {surface} in Terminal to request team approval. Type 'request' when prompted."
    )


def approval(register: Register, surface: str) -> str:
    """Describe only the agent tool entry. Hook trust, model access and AI policy are separate."""
    name = observed.NAMES[surface]
    label = "Codex bootstrap" if surface == observed.CODEX else f"{name} approval"
    access = eligibility({FILE: register}, surface)
    if access.status == "unknown" and not register.problem:
        return f"{label}: no agent tool restrictions in the register. {access.reason} {access.repair}"
    if register.problem:
        return f"{label}: cannot check approval. Repair {FILE} in the team repo and run tug sync."
    tools = register.entries["agent_tools"] if register.entries else []
    if not tools:
        status = "no agent tool restrictions in the register"
    elif not register.excludes(surface):
        status = "the team lists Codex as an approved agent tool" if surface == observed.CODEX else "approved by the team"
    else:
        prefix = "Codex bootstrap: " if surface == observed.CODEX else "Team approval: "
        message = prefix + approval_warning(surface)
        if surface == observed.CODEX:
            message += (
                f' Maintainers can propose adding {{"id":"codex","name":"Codex"}} to agent_tools in {FILE} '
                "through a team repo pull request. After review and merge, run tug sync and start a new Codex chat."
            )
        return message
    return f"{label}: {status}. Check the team's AI policy and model list."


def codex_bootstrap(register: Register, *, show_skill: bool = False) -> str:
    message = approval(register, observed.CODEX)
    if show_skill and eligibility({FILE: register}, observed.CODEX).allowed:
        message += ' For "Bootstrap the project", follow .agents/skills/tug-bootstrap/SKILL.md on request only.'
    return message


def match_server(register: dict[str, Any], *, url: str | None = None, command: list[str] | None = None) -> dict[str, Any] | None:
    """The register entry that approves one configured MCP server. None when no entry does.

    A remote server is known by the host of its URL. A local server is known
    by a word of its command line: the program, or a package it runs. A
    version after the package name, as in `name@1.2.3`, is ignored. The name
    a developer gave the server in their settings is not used: anyone can
    call any server "github".
    """
    host = (urlsplit(url).hostname or "").lower() if url else ""
    words = set()
    for word in command or []:
        words.add(word)
        if "@" in word[1:]:
            words.add(word[: word.index("@", 1)])
    for entry in register["mcp_servers"]:
        if host and host in entry.get("hosts", ()):
            return entry
        if words.intersection(entry.get("commands", ())):
            return entry
    return None


def _names(entries: list[dict[str, Any]], *, servers: bool = False) -> str:
    parts = []
    for entry in entries:
        known_by = ", ".join([*entry.get("hosts", ()), *entry.get("commands", ())]) if servers else ""
        parts.append(f"{entry['name']} ({known_by})" if known_by else entry["name"])
    return "; ".join(parts)


def render(register: Register) -> str:
    """The part of the instruction file that hands the register to the agent."""
    lines = ["## Approved AI tools", ""]
    if register.entries is None:
        lines.append(f"No list of approved AI tools is in use. Not loaded: {register.problem}." if register.problem else "The team repo has no list of approved AI tools.")
        lines.append(codex_bootstrap(register))
        return "\n".join(lines) + "\n"
    lines += [f"The team's list of approved AI tools is `{COPY_PATH}`, from the team repo revision named above.", ""]
    for group, label in GROUPS:
        entries = register.entries[group]
        if entries:
            lines.append(f"- {label}: {_names(entries, servers=group == 'mcp_servers')}")
        else:
            lines.append(f"- {label}: the team has not made this list yet, so nothing is ruled out here.")
    lines += [
        "",
        "A list above is the whole list. Do not add, set up, or suggest an agent tool, a model, or an MCP server that is not on it.",
        "A new one is a pull request in the team repo, which a person approves. You cannot approve one.",
        "",
        codex_bootstrap(register),
    ]
    return "\n".join(lines) + "\n"
