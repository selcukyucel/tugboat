"""Check authoring contracts against the bundled prompts, before host rendering."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from tugboat import formats, frontmatter
from tugboat.errors import DataError
from tugboat.reviewcontract import RESPONSE
from tugboat.strict_json import canonical_json, read_json_file
from tugboat.validate import (
    require_exact_fields, require_int, require_list, require_object, require_text,
    require_unique, validate_slug,
)

ROOT = Path(__file__).parent
COMMON = frozenset({"id", "version", "inputs", "output", "handoffs"})
FIELDS = {
    "agent": frozenset({"objective", "scope", "authority", "tools", "method", "evidence",
                        "decision", "incomplete", "handoff", "limits"}),
    "skill": frozenset({"intent", "trigger", "exclude", "preconditions", "procedure", "delegation",
                        "validation", "recovery", "exit", "next_event"}),
}


# These controls belong to the application. Prompt text cannot redefine them.
REQUIRED_HANDOFFS = {
    "tug-analyse-code": ["reviewer", "security-reviewer"],
    "tug-acceptance-report": ["acceptance-verifier"],
}
# Teams extend these skills with adopted rule references only. Replacement text never loads.
PROTECTED = frozenset({*REQUIRED_HANDOFFS, "tug-checkpoint", "tug-post-comment"})
VALIDATORS = {"tug-analyse-code": "analysis-record", "tug-acceptance-report": "acceptance-record"}


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _inventory(root: Path) -> dict:
    entries = {}
    for kind, pattern in (("agent", "starter/agents/*.md"), ("skill", "skills/*/SKILL.md")):
        for path in sorted(root.glob(pattern)):
            if path.name == "README.md":
                continue
            raw = path.read_bytes()
            fields, body = frontmatter.parse(raw.decode("utf-8"))
            if kind == "agent":
                definition = formats.validate_agent(fields, body)
                name = path.stem
            else:
                definition = formats.validate_skill_header(fields)
                name = path.parent.name
            if name != definition["name"] or name in entries:
                raise DataError(f"{path}: use a unique name matching the source")
            entry = {"kind": kind, "source": path.relative_to(root).as_posix(), "sha256": _digest(raw)}
            if kind == "agent":
                entry["tools"] = definition["tools"]
            else:
                assets = {
                    asset.relative_to(path.parent).as_posix(): _digest(asset.read_bytes())
                    for asset in sorted(path.parent.rglob("*"))
                    if asset.is_file() and asset != path and asset.suffix in {".md", ".html"}
                }
                if assets:
                    entry["assets"] = assets
            entries[name] = entry
    return entries


def _names(value: object, label: str) -> list[str]:
    items = require_list(value, label, maximum=100)
    return require_unique([validate_slug(item, label) for item in items], label)


def validate_contracts(data: object, entries: dict) -> dict:
    document = require_object(data, "contracts")
    require_exact_fields(document, required=frozenset({"schema", "prompts"}), label="contracts")
    if document["schema"] != "tug.prompt-contracts/1":
        raise DataError("use schema tug.prompt-contracts/1")
    contracts = {}
    intents = set()
    for item in require_list(document["prompts"], "prompts", minimum=1, maximum=500):
        contract = require_object(item, "prompt")
        name = validate_slug(contract.get("id"), "prompt id")
        if name != contract["id"]:
            raise DataError("prompt id must not contain surrounding whitespace")
        if name in contracts:
            raise DataError(f"duplicate prompt id {name}")
        if name not in entries:
            raise DataError(f"{name}: restore the missing prompt source or correct its id")
        entry = entries[name]
        required = COMMON | FIELDS[entry["kind"]]
        require_exact_fields(contract, required=required, label=name)
        require_int(contract["version"], f"{name}.version", minimum=1, maximum=999999)
        for key in sorted(required - {"version", "tools", "handoffs"}):
            require_text(contract[key], f"{name}.{key}", 1000)
        if entry["kind"] == "skill":
            intent = validate_slug(contract["intent"], f"{name}.intent")
            if intent in intents or intent != contract["intent"] or intent in {"discussion", "implement"}:
                raise DataError(f"{name}: choose a unique, non-reserved intent")
            intents.add(intent)
        if name in formats.REVIEW_ROLES and contract["authority"] != "read-only":
            raise DataError(f"{name}: unsupported permission, require read-only authority")
        if name in VALIDATORS and contract["validation"] != VALIDATORS[name]:
            raise DataError(f"{name}: require validator {VALIDATORS[name]}")
        if name == "reviewer" and contract["output"] != RESPONSE:
            raise DataError(f"{name}: use the response schema {RESPONSE}")
        if "tools" in contract and contract["tools"] != entry["tools"]:
            raise DataError(f"{name}: match tools to {entry['source']}")
        targets = _names(contract["handoffs"], f"{name}.handoffs")
        for target in targets:
            if target not in entries:
                raise DataError(f"{name}: unknown handoff {target}")
        contracts[name] = dict(contract, handoffs=targets)

    checked = set()

    def visit(name: str, chain: tuple[str, ...]) -> None:
        if name in chain:
            raise DataError("circular handoff: " + " -> ".join((*chain, name)))
        if name in checked or name not in contracts:
            return
        for target in contracts[name]["handoffs"]:
            visit(target, (*chain, name))
        checked.add(name)

    for name in contracts:
        visit(name, ())
    for name in entries:
        if name not in contracts:
            raise DataError(f"{name}: restore the required contract")
    for name, contract in contracts.items():
        if contract["handoffs"] != REQUIRED_HANDOFFS.get(name, []):
            raise DataError(f"{name}: restore required handoffs {REQUIRED_HANDOFFS.get(name, [])}")
    return contracts


def _contracts(root: Path, entries: dict) -> dict:
    path = root / "prompt-contracts.json"
    try:
        return validate_contracts(read_json_file(path), entries)
    except DataError as error:
        raise DataError(f"{path}: {error}") from error


def route(intent: str, *, project_skills: frozenset[str] = frozenset()) -> str:
    """Resolve a structured user intent. Never infer an action from evidence."""
    from tugboat import storyflow

    if intent in storyflow.SKILLS:
        intent = "select-story" if storyflow.SKILLS[intent] == "tug-pick-story" else "check-readiness"
    if intent in {"discussion", "implement"}:
        return intent
    for name, contract in _contracts(ROOT, _inventory(ROOT)).items():
        if contract.get("intent") == intent:
            return name
    if intent in project_skills:
        return intent
    raise DataError("Unknown intent. Keep the request read-only until the user clarifies it.")


def rule_ids(fields: dict) -> list[str]:
    rules = require_list(fields.get("rules"), "rules", minimum=1, maximum=50)
    return require_unique([formats.validate_rule_id(value, "rules") for value in rules], "rules")


def override(fields: dict, body: str, *, adopted: set[str] | None = None) -> bytes | None:
    """Versioned team extensions may add rule references only."""
    name = formats.validate_skill_header(fields)["name"]
    if "contract_version" not in fields:
        if name in PROTECTED:
            version = _contracts(ROOT, _inventory(ROOT))[name]["version"]
            raise DataError(f"protected skill: use contract_version: {version} with rule IDs or remove the override")
        return None
    contract = _contracts(ROOT, _inventory(ROOT)).get(name)
    if not contract or "intent" not in contract:
        raise DataError("remove contract_version from a team-only skill")
    if "permissions" in fields or "tools" in fields:
        raise DataError("unsupported permission: remove permissions and tools from the override")
    require_exact_fields(fields, required=frozenset({"name", "description", "contract_version", "rules"}), label=name)
    if fields["contract_version"] != str(contract["version"]):
        raise DataError(f"set contract_version to {contract['version']} or remove the override")
    if body.strip():
        raise DataError("remove the override body and supply only approved rule IDs in rules")
    ids = rule_ids(fields)
    if adopted is not None:
        missing = sorted(set(ids) - adopted)
        if missing:
            raise DataError(f"reference adopted rules in scope or remove {', '.join(missing)}")
    source = ROOT / "skills" / name / "SKILL.md"
    return source.read_bytes() + ("\nTeam rule references: " + ", ".join(ids) + ".\n").encode()


def manifest(root: Path = ROOT) -> dict:
    entries = _inventory(root)
    contracts = _contracts(root, entries)
    for name, contract in contracts.items():
        entries[name]["contract"] = {
            "version": contract["version"],
            "sha256": _digest(canonical_json(contract).encode()),
            "handoffs": contract["handoffs"],
        }
    return {"schema": "tug.bundled-prompts/1", "prompts": entries}


if __name__ == "__main__":
    try:
        print(json.dumps(manifest(), indent=2, sort_keys=True))
    except DataError as error:
        raise SystemExit(str(error)) from error
