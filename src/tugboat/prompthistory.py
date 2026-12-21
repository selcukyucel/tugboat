"""Local observations of installed prompts. Never use observations as approval."""

from __future__ import annotations

import hashlib
import re
import sys
from pathlib import Path

from tugboat import agentdefs, formats, frontmatter, hostfiles, promptcontracts, teamcopy
from tugboat.errors import DataError, TugError
from tugboat.strict_json import pretty_json, read_json_file
from tugboat.taskreport import directory, identity, save

SCHEMA = "tug.prompt-run/1"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def snapshot(repo: Path, record: dict, surface: str | None) -> dict:
    """Compare rendered bytes with both the sync manifest and installed content."""
    codex = surface == "codex"
    skills = hostfiles.CODEX_SKILLS if codex else hostfiles.SKILLS_FOLDER
    agents = hostfiles.CODEX_AGENTS if codex else hostfiles.AGENTS_FOLDER
    copy = teamcopy.copy_path(repo)
    state = teamcopy.read_state(repo)
    if not state or state["revision"] != record["team_repo_revision"]:
        raise DataError("The team revision changed before prompt capture.")
    installed = hostfiles.read_manifest(repo)
    definitions = {a.name: a for a in agentdefs.load(repo, record.get("platform")).agents}
    platform = record.get("platform")
    entries = {}
    for name, spec in promptcontracts.manifest()["prompts"].items():
        contract = spec.get("contract")
        if spec["kind"] == "agent":
            path = f"{agents}/{name}.{'toml' if codex else 'md'}"
            source = f"agents/{name}.md"
            agent = definitions.get(name)
            if not agent:
                entries[name] = {"status": "missing", "source": source}
                continue
            raw = (copy / source).read_bytes()
            generated = (agent.codex_text() if codex else agent.installed_text()).encode()
            origin = "team"
            if _sha(raw) != spec["sha256"]:
                contract = None
        else:
            path = f"{skills}/{name}/SKILL.md"
            source = spec["source"]
            team = copy / source
            raw = generated = (promptcontracts.ROOT / source).read_bytes()
            origin = "bundled"
            if team.is_file() and not team.is_symlink() and not team.parent.is_symlink():
                try:
                    extension = team.read_bytes()
                    fields, body = frontmatter.parse(extension.decode())
                    rendered = promptcontracts.override(fields, body)
                    wanted = (formats.platforms_of_rules(promptcontracts.rule_ids(fields))
                              if rendered is not None else formats.skill_platforms(extension.decode()))
                    if platform not in formats.PLATFORMS or not wanted or platform in wanted:
                        if rendered is not None:
                            raw, generated, origin = extension, rendered, "team-extension"
                        else:
                            raw = generated = extension
                            contract, origin = None, "legacy-team"
                except (OSError, UnicodeError, DataError):
                    entries[name] = {"status": "missing", "source": source}
                    continue
        status = "missing"
        digest = None
        if path in installed and hostfiles.safe_target(repo, path) and (repo / path).is_file():
            digest = _sha((repo / path).read_bytes())
            status = "matched" if digest == installed.get(path) == _sha(generated) else "mismatch"
        entry = {"status": status, "source": source, "origin": origin, "source_sha256": _sha(raw),
                 "path": path, "rendered_sha256": digest, "contract": contract}
        if origin == "team-extension":
            entry["base_sha256"] = spec["sha256"]
        entries[name] = entry
    data = {"schema": SCHEMA, "record": identity(record), "team_revision": state["revision"],
            "surface": surface, "layout": skills, "prompts": entries}
    path = hostfiles.RULES_FILE
    if hostfiles.safe_target(repo, path) and (repo / path).is_file():
        raw = (repo / path).read_bytes()
        if _sha(raw) == installed.get(path):
            data["instructions"] = {"words": len(raw.decode().split()), "bytes": len(raw), "sha256": _sha(raw)}
    return data


def capture(repo: Path, address, record: dict, surface: str | None = None) -> None:
    """Keep historical fingerprints separate from shared records and raw prompt text."""
    try:
        data = snapshot(repo, record, surface or record.get("surface"))
        folder = directory(address, record["task"], record["repo"])
        save(folder / f"{record['id']}.prompts.json", pretty_json({"sha256": identity(data), "manifest": data}), once=True)
    except (OSError, TugError, UnicodeError, KeyError) as error:
        print(f"Prompt history unavailable for {record['id']} ({type(error).__name__}).", file=sys.stderr)


def replay(folder: Path, record: dict) -> dict | None:
    """Rebuild from local metadata only. A checksum detects damage, not authorship."""
    path = folder / f"{record['id']}.prompts.json"
    if path.is_symlink() or not path.is_file():
        return None
    try:
        saved = read_json_file(path)
        if not isinstance(saved, dict) or not isinstance(saved.get("manifest"), dict):
            return None
        data = saved["manifest"]
        if (data.get("schema") != SCHEMA or data.get("record") != identity(record)
                or data.get("team_revision") != record.get("team_repo_revision")
                or saved.get("sha256") != identity(data) or not isinstance(data.get("prompts"), dict)):
            return None
        if "instructions" in data:
            sizes = data["instructions"]
            if not isinstance(sizes, dict) or any(type(sizes.get(key)) is not int or sizes[key] < 0 for key in ("words", "bytes")):
                return None
        for name, entry in data["prompts"].items():
            if not re.fullmatch(r"[a-z][a-z0-9-]{0,59}", name) or not isinstance(entry, dict):
                return None
            if entry.get("status") not in ("missing", "matched", "mismatch"):
                return None
            contract = entry.get("contract")
            if contract is not None and (not isinstance(contract, dict) or type(contract.get("version")) is not int):
                return None
        return data
    except DataError:
        return None
