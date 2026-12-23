"""Read-only preflight for chat discovery. Never inspect application source."""
from pathlib import Path

from tugboat import aitools, aiuse, apprepo, formats, frontmatter, hostfiles, layersync, observed, syncgate, teamcopy
from tugboat.errors import TugError
from tugboat.strict_json import parse_json, read_json_file


def unknown(source: str, reason: str, repair: str = "Repair the reported source and run tug sync.") -> aitools.Eligibility:
    return aitools.Eligibility("unknown", source, reason, repair)


def policies(files: dict[str, dict[str, bytes]], surface: str, *, shared: bool,
             model: str | None = None, mcp: tuple[str, ...] | None = None) -> aitools.Eligibility:
    """Intersect registers; require adopted policies for every shared source.

    Model and MCP IDs describe the current session, not a grant of permission.
    Runtime account, retention and server identity still need host verification.
    """
    registers = {}
    requirements = []
    for role, content in files.items():
        source = f"{role}/{aitools.FILE}"
        if aitools.FILE in content:
            try:
                registers[source] = aitools.Register(formats.validate_ai_tools(parse_json(content[aitools.FILE].decode())))
            except (TugError, UnicodeError) as error:
                return unknown(source, str(error))
        policy_source = f"{role}/{aiuse.FILE}"
        if aiuse.FILE not in content:
            return unknown(policy_source, "The shared source has no AI use policy.",
                           "Request an adopted AI use policy through review, then run tug sync.")
        try:
            policy = formats.validate_ai_use(*frontmatter.parse(content[aiuse.FILE].decode()))
        except (TugError, UnicodeError) as error:
            return unknown(policy_source, str(error))
        if policy["status"] != "adopted":
            return unknown(policy_source, "The AI use policy is not adopted.",
                           "Request policy adoption through review, then run tug sync.")
        requirements.append({"kind": "source-policy", "source": policy_source, "text": policy["text"]})
    access = aitools.eligibility(registers, surface, shared=shared)
    if not access.allowed:
        return access
    for source, register in registers.items():
        for group, selected in (("models", None if model is None else (model,)), ("mcp_servers", mcp)):
            entries = register.entries[group]
            if not entries:
                continue
            permitted = {entry["id"] for entry in entries}
            requirements.append({"kind": group, "source": source, "permitted_ids": sorted(permitted)})
            if selected is None:
                option = "--model MODEL_ID" if group == "models" else "--mcp SERVER_ID or --no-mcp"
                return unknown(source, f"Current {group} access is unknown.",
                               f"Identify the current session {group}. Run tug guide-access --surface {surface} {option}.")._replace(requirements=tuple(requirements))
            if not set(selected) <= permitted:
                return aitools.Eligibility("denied", source, f"The register excludes the current {group}.",
                                           "Use an approved session or request a reviewed register change.", tuple(requirements))
    return access._replace(requirements=tuple(requirements))


def layer_access(repo, result, surface, *, model=None, mcp=None):
    incomplete = syncgate.problem(repo)
    if incomplete:
        return unknown(incomplete["source"], incomplete["reason"], "Run tug sync successfully before discovery.")
    return policies(result.policies, surface, shared=bool(result.document["sources"]), model=model, mcp=mcp)


def check(repo: Path, surface: str, *, model: str | None = None,
          mcp: tuple[str, ...] | None = None) -> aitools.Eligibility:
    source = apprepo.CONFIG + " and " + apprepo.LOCK if apprepo.has_layered_config(repo) else '.tugboat/team/'
    try:
        incomplete = syncgate.problem(repo)
        if incomplete:
            return unknown(incomplete["source"], incomplete["reason"], "Run tug sync successfully before discovery.")
        if surface not in observed.SURFACES:
            return aitools.eligibility({}, surface)
        if apprepo.has_layered_config(repo):
            # Check independent trust first, so an expired approval names its real source.
            from tugboat import locksource
            source = str(apprepo.trust_file(repo))
            document = read_json_file(repo / apprepo.LOCK)
            locksource.trusted_sources(repo, document["platform"], document["repo"], {})
            source = apprepo.CONFIG + " and " + apprepo.LOCK
            result, _ = layersync.active(repo)
            return layer_access(repo, result, surface, model=model, mcp=mcp)
        from tugboat import doctor, guidance, paths, sync
        from tugboat.address import parse_team_repo_address
        state = teamcopy.read_state(repo)
        if not state:
            return unknown(source, "No verified Team copy exists.")
        address = parse_team_repo_address(state["team_repo"])
        latest = sync.read_state(address)
        if not latest["last_success_at"] or latest["last_error"]:
            return unknown(address.url, "The latest Team sync is unavailable or failed.")
        failures = [item for item in doctor.check_copy(repo, address, state) if item.result != doctor.PASSED]
        if failures:
            return unknown(source, failures[0].text)
        content = {}
        # Verify policy bytes against the approved commit, not just their presence.
        from tugboat.gitrun import git
        for name in (aiuse.FILE, aitools.FILE):
            file = teamcopy.copy_path(repo) / name
            listing = git("ls-tree", state["revision"], "--", name, cwd=paths.team_repo_clone(address))
            if listing:
                source = f"{teamcopy.copy_path(repo)}/{name}"
                approved = listing.split()[2]
                if (any(parent.is_symlink() for parent in (file, *file.parents) if parent.is_relative_to(teamcopy.copy_path(repo)))
                        or not file.is_file()
                        or git("hash-object", "--no-filters", str(file), cwd=repo) != approved):
                    return unknown(source, "The policy copy differs from the approved revision.", "Run tug sync --force.")
                content[name] = file.read_bytes()
        source = str(teamcopy.copy_path(repo))
        guidance._check_copy(repo, state, address)
        access = policies({".tugboat/team": content}, surface, shared=True, model=model, mcp=mcp)
        if not access.allowed:
            return access
        units, problems = hostfiles.desired_units(repo, address)
        if problems:
            return unknown(source, "; ".join(problems))
        for unit in units:
            for name, data in unit.files.items():
                source = name
                path = repo / name
                if not hostfiles.safe_target(repo, name) or not path.is_file() or path.read_bytes() != data:
                    return unknown(name, "The installed file is missing or changed.")
        return access
    except (TugError, OSError, UnicodeError, KeyError, TypeError) as error:
        return unknown(source, str(error))


def describe(access: aitools.Eligibility, surface: str) -> str:
    return f"Guide access ({surface}): {access.status}. Source: {access.source}. {access.reason} {access.repair}".strip()
