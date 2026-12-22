"""`tug hook`: what the agent tools call.

Two events. At session start the repo is synced and the agent gets the
report: whatever goes wrong there is reported in one line, and the session
goes on. Before a tool call the action is checked: whatever goes wrong
there denies the action, because a check that failed has not passed.

The module imports little at the top. The check before a tool call runs on
every tool call, so it must start fast.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from tugboat import apprepo, teamcopy
from tugboat.address import parse_team_repo_address
from tugboat.errors import DataError, TugError
from tugboat.strict_json import parse_json

MAX_INPUT_BYTES = 1024 * 1024
# Claude Code documents 10,000 characters for session-start text. Stay well under it.
MAX_CONTEXT = 9000
EVENTS = ("session-start", "pre-tool-use", "pre-compact")
EXIT_DENY = 2  # both Claude Code and Copilot block the action on this exit code
REPAIR_COMMAND = "tug sync"


def _payload(raw: str) -> dict:
    try:
        value = parse_json(raw) if raw.strip() else {}
    except DataError:
        return {}
    return value if isinstance(value, dict) else {}


def context_output(text: str, *, system_message: str = "") -> str:
    """Text for the agent, in the one shape both Claude Code and Copilot accept.

    Claude Code reads `hookSpecificOutput.additionalContext`. Copilot reads the
    top-level `additionalContext`. Each tool was seen to take its own field and
    ignore the other, so the text arrives once.
    """
    if len(text) > MAX_CONTEXT:
        text = text[: MAX_CONTEXT - 40].rstrip() + "\n[The report was cut short here.]"
    output = {"additionalContext": text, "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}
    if system_message:
        output["systemMessage"] = system_message
    return json.dumps(output, ensure_ascii=False)


def session_identity(payload: dict) -> tuple[str, str] | None:
    """Use an exact host-provided identity. Missing or invalid IDs cannot bind a chat."""
    from tugboat import observed

    session = payload.get("session_id")
    if not isinstance(session, str) or not session.strip() or len(session) > observed.MAX_SESSION:
        return None
    if session != session.strip() or any(ord(char) < 32 or ord(char) == 127 for char in session):
        return None
    if session == "unknown":
        return None
    if payload.get("_tug_codex") and (payload.get("agent_id") or payload.get("subagent_id")):
        return None  # A child can receive its parent's session ID.
    return session, observed.surface_of(payload)


def session_context(payload: dict) -> str:
    identity = session_identity(payload)
    if identity is None:
        return "This chat has no usable session ID. Automatic task checkpoints are disabled."
    session, surface = identity
    if surface == "codex":
        return (
            f"Codex task identity (data): session={json.dumps(session)}, surface=\"codex\". "
            "Only on an explicit task start or resume, pass this session ID as --session with --surface codex. "
            "Never infer a claim from this report."
        )
    return (
        f"This chat's task identity (data): session={json.dumps(session)}, surface={json.dumps(surface)}.\n"
        "Use this identity only when the user requests a task start or resume. It starts no work."
    )


def _session_task(repo: Path, address, payload: dict):  # noqa: ANN001, ANN201
    """Find this chat's latest explicit start/resume, never the machine's default task."""
    from datetime import datetime

    from tugboat import brief, recordverify, taskstate

    identity = session_identity(payload)
    if identity is None:
        return None
    session, surface = identity
    now = brief.position(repo, address)
    if now is None or now.login is None:
        return None
    kept, _ = taskstate.within_window(recordverify.load(address).listing.records)
    local = [item for item in kept if item.record["repo"].lower() == now.repo.lower()]
    binding = taskstate.session_binding(local, now.login, now.machine, session, surface)
    if binding is None or binding["branch"] != now.branch:
        return None
    state = taskstate.compute(local, binding["task"], now.repo, evidence_cutoff=taskstate.cutoff())
    if state is None:
        return None
    bound_at = datetime.fromisoformat(binding["at"].replace("Z", "+00:00"))
    if not any(
        brief.this_machine_holds(claim, now)
        and datetime.fromisoformat(claim.at.replace("Z", "+00:00")) <= bound_at
        for claim in state.claims
    ):
        return None  # released, or taken up again after this chat's binding
    return state, now


def pre_compact(raw: str) -> str | None:
    """Save a checkpoint only for the task explicitly started or resumed in this chat.

    Returns the path of the record, or None when there was nothing to save.
    No network: the state is worked out from the records on this machine.
    The record is written even when publishing would hold it back, because
    nobody is there to write it again; it stays on the machine.
    """
    payload = _payload(raw)
    cwd = payload.get("cwd")
    start = cwd if isinstance(cwd, str) and os.path.isabs(cwd) and os.path.isdir(cwd) else os.getcwd()
    try:
        repo: Path = apprepo.find_app_repo(start)
        if apprepo.lock_required(repo):
            return None
        app_state = teamcopy.read_state(repo)
    except TugError:
        return None
    if app_state is None:
        return None
    from datetime import datetime, timezone

    from tugboat import recordcheck, records, taskstate
    from tugboat.gitrun import GitError, git
    from tugboat.taskstart import _base_record

    address = parse_team_repo_address(app_state["team_repo"])
    found = _session_task(repo, address, payload)
    if found is None:
        return None
    state, now = found
    if payload.get("_tug_codex") and now.contract < 2:
        return None
    try:
        saved = taskstate.checkpoint_state(state)
    except TugError:
        return None  # a task that was only claimed has no step to save
    try:
        commit = git("rev-parse", "HEAD", cwd=repo, timeout=5.0)
        branch = git("symbolic-ref", "--quiet", "--short", "HEAD", cwd=repo, timeout=5.0) if git("rev-parse", "--abbrev-ref", "HEAD", cwd=repo, timeout=5.0) != "HEAD" else None
    except GitError:
        return None
    if branch != now.branch:
        return None
    identity = session_identity(payload)
    if identity is None:
        return None
    session, surface = identity
    event = {
        **_base_record(records.EVENT, state.task, now.repo, state.platform, now.login or state.claims[0].author, now.machine, datetime.now(timezone.utc), contract=now.contract),
        "branch": branch,
        "commit": commit,
        "session": session,
        "surface": surface,
        "team_repo_revision": app_state["revision"],
        "step": records.CHECKPOINT,
        "results": [],
        "next_action": state.next_action or "Read the task brief, then go on with the task.",
        "agent": {"produced": False, "files": []},
        "state": saved,
    }
    from tugboat import questions

    saved_path = recordcheck.write(address, event, keep=True).path
    from tugboat import observed

    observed.record_hook(repo, surface, "checkpoint_saved", session)
    questions.remember(address, event, now.contract)
    return saved_path


def _locked_context(repo: Path, payload: dict) -> str:
    from tugboat import layersync, observed

    try:
        report = layersync.sync(repo, online=False, surface=observed.surface_of(payload))
    except (TugError, OSError) as error:
        return context_output(f"Configuration lock failed. Stop affected actions. {error}")
    return context_output(report + "\nRead .claude/rules/tugboat.md before acting. Run tug context PATH for task guidance.")


def after_compaction(payload: dict) -> str:
    """The task brief again, right after the agent tool compacted the conversation. No sync: the session synced at its start."""
    cwd = payload.get("cwd")
    start = cwd if isinstance(cwd, str) and os.path.isabs(cwd) and os.path.isdir(cwd) else os.getcwd()
    try:
        repo: Path = apprepo.find_app_repo(start)
        if apprepo.lock_required(repo):
            return _locked_context(repo, payload)
        state = teamcopy.read_state(repo)
        if state is None:
            return ""
    except TugError:
        return ""
    try:
        from tugboat import guidance

        task_brief = guidance.session_brief(repo, parse_team_repo_address(state["team_repo"]), payload)
    except Exception as error:  # noqa: BLE001 - a hook must not break the session
        task_brief = f"Tugboat could not work out the task brief: {type(error).__name__}: {error}. `tug status` shows more."
    if not task_brief:
        return context_output(f"The conversation was compacted. Continue the user's request.\n\n{session_context(payload)}")
    return context_output(f"The conversation was compacted. Tugboat gives the task brief again.\n\n{session_context(payload)}\n\n{task_brief}")


def session_start(raw: str) -> str:
    """Sync this repo and return the report for the agent. Returns "" outside a Tugboat repo."""
    payload = _payload(raw)
    if payload.get("source") == "compact":
        return after_compaction(payload)
    cwd = payload.get("cwd")
    start = cwd if isinstance(cwd, str) and os.path.isabs(cwd) and os.path.isdir(cwd) else os.getcwd()
    try:
        repo: Path = apprepo.find_app_repo(start)
        if apprepo.lock_required(repo):
            return _locked_context(repo, payload)
        state = teamcopy.read_state(repo)
        if state is None:
            return ""  # not a repo Tugboat was set up in: say nothing
    except TugError:
        return ""
    try:
        apprepo.require_legacy_action(repo)
    except DataError as error:
        return context_output(str(error))
    from datetime import datetime, timezone

    from tugboat import observed

    started = datetime.now(timezone.utc)
    sync_ok = False
    surface = observed.surface_of(payload)
    notice = system_message = ""
    try:
        from tugboat import appsync  # heavy, and only needed at session start

        address = parse_team_repo_address(state["team_repo"])
        result = appsync.run(repo, address, quick=True)
        report = appsync.render(result, codex=False)
        notice, system_message = appsync.session_approval(result, surface)
        update_notice, update_message = appsync.session_update(result, surface)
        notice = "\n".join(text for text in (notice, update_notice) if text)
        system_message = "\n".join(text for text in (system_message, update_message) if text)
        sync_ok = result.rules_synced
    except Exception as error:  # noqa: BLE001 - a hook must not break the session
        report = f"Tugboat could not sync at session start: {type(error).__name__}: {error}\nWork continues. Run `tug sync` to see more."
    observed.record_hook(repo, surface, "session_start", payload.get("session_id"), started, sync_ok=sync_ok)
    try:
        from tugboat import guidance

        task_brief = guidance.session_brief(repo, parse_team_repo_address(state["team_repo"]), payload)
    except Exception as error:  # noqa: BLE001 - a hook must not break the session
        task_brief = f"Tugboat could not work out the task brief: {type(error).__name__}: {error}. `tug status` shows more."
    identity = session_context(payload)
    if payload.get("_tug_codex"):
        try:
            version = teamcopy.contract(repo, parse_team_repo_address(state["team_repo"]))
        except TugError:
            version = None
        if version != 2:
            identity = "Codex task checkpoints require contract 2. Omit --session and --surface here."
    return context_output(session_text(report, task_brief, identity, notice=notice), system_message=system_message)


def session_text(report: str, task_brief: str, identity: str = "", *, notice: str = "") -> str:
    """The sync report and, after it, the task brief. When both do not fit, the sync report is cut: the brief is what a new session cannot get elsewhere."""
    head = "Tugboat sync report, from the start of this session:\n"
    if notice:
        head += notice + "\n"
    tail = f"\nTeam rules and knowledge are in `{apprepo.LOCAL_FOLDER}/{teamcopy.COPY_FOLDER}/`. `.claude/rules/tugboat.md` says how to use them."
    if identity:
        tail += f"\n{identity}"
    if task_brief:
        tail += f"\n\n{task_brief}"
    room = MAX_CONTEXT - len(head) - len(tail)
    if len(report) > room:
        note = "\n[The sync report was cut short here. `tug sync` prints all of it.]"
        report = report[: max(room - len(note), 0)].rstrip() + note
    return head + report + tail


def decision_output(action: str, reason: str) -> str:
    """An "ask" or a "deny" in the shapes the agent tools read.

    Claude Code reads the decision under `hookSpecificOutput`. Copilot was
    seen to obey a deny that carries the fields at the top level as well,
    and to show its reason. An "ask" is only ever sent to Claude Code.
    """
    nested = {"hookEventName": "PreToolUse", "permissionDecision": action, "permissionDecisionReason": reason}
    output: dict = {"hookSpecificOutput": nested}
    if action == "deny":
        output = {"permissionDecision": action, "permissionDecisionReason": reason, **output}
    return json.dumps(output, ensure_ascii=False)


def is_check_command(command: str, arguments: tuple[str, str] = ("doctor", "observe")) -> bool:
    """Recognise a local probe without treating a draft as a doctor check."""
    if arguments[0] not in command:
        return False
    import shlex

    try:
        words = shlex.split(command)
    except ValueError:
        return False
    return any(os.path.basename(word) == "tug" and words[index + 1 : index + 3] == list(arguments) for index, word in enumerate(words))


def _current_branch(folder: str) -> str | None:
    from tugboat.gitrun import GitError, git

    try:
        return git("symbolic-ref", "--quiet", "--short", "HEAD", cwd=Path(folder), timeout=3.0) or None
    except (GitError, OSError):
        return None


def pre_tool_use(raw: str) -> str:
    """Check one tool call. Returns what to print: "" to allow, or an "ask" or "deny" decision.

    Raises for anything it cannot check. The caller turns that into a denial.
    """
    from tugboat import permissions, pretool

    payload = parse_json(raw)
    if not isinstance(payload, dict):
        raise DataError("the agent tool sent something that is not a JSON object")
    if pretool.kind_of(payload.get("tool_name")) is None:
        return ""  # not a tool that writes or runs a command
    cwd = payload.get("cwd")
    start = cwd if isinstance(cwd, str) and os.path.isabs(cwd) and os.path.isdir(cwd) else os.getcwd()
    try:
        repo: Path = apprepo.find_app_repo(start)
    except TugError:
        return ""  # not in an app repo: nothing of Tugboat's to guard
    current = None
    locked = apprepo.lock_required(repo)
    try:
        if locked:
            from tugboat import layersync, observed

            current = layersync.active(repo, observed.surface_of(payload))
            compiled = current[1].compiled
        else:
            apprepo.require_legacy_action(repo)
            if teamcopy.read_state(repo) is None:
                return ""
            compiled = permissions.read_compiled(repo)
    except TugError as error:
        return decision_output("deny", str(error))
    if compiled is None:
        tool_input = payload.get("tool_input")
        command = tool_input.get("command") if isinstance(tool_input, dict) else None
        if isinstance(command, str) and command.strip() == REPAIR_COMMAND:
            return ""  # the one command that rebuilds the list must not be held up by its absence
        raise DataError(f"the list of protected paths for this repo ({permissions.COMPILED}) is missing or cannot be read. Run `{REPAIR_COMMAND}`")
    decision = pretool.decide(payload, repo, compiled, _current_branch, compiled.shared_branches)
    from tugboat import observed

    observed.record_hook(repo, observed.surface_of(payload), "command_check", payload.get("session_id"))
    if decision.action != pretool.ALLOW:
        if pretool.tracker_action(payload.get("tool_name")) == pretool.COMMENT:
            observed.record_hook(repo, observed.surface_of(payload), "comment_denied", None)
        return decision_output(decision.action, decision.reason)
    if pretool.kind_of(payload.get("tool_name")) == "write":
        from tugboat import agentlines, hostfiles

        # Counted only once the write is allowed. A denied or asked-about write is not the agent's code.
        agentlines.note(repo, start, observed.surface_of(payload), payload.get("session_id"), payload.get("tool_input"))
        if locked or hostfiles.on_demand():
            # Advice only. The permission decision above is final, including on Codex.
            from tugboat import guidance

            try:
                files, _ = pretool.write_parts(payload.get("tool_input"))
                targets = [os.path.join(start, path) for path in files if pretool.repo_relative(repo, start, path)]
                if targets:
                    message = guidance.refresh(repo, files=targets, surface=observed.surface_of(payload), current=current)
                    if len(message) > MAX_CONTEXT:
                        message = "Guidance exceeds the hook limit. Stop and run `tug context PATH...` for all affected paths."
                    return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": message}})
            except Exception:  # A failed guidance lookup must never make an authorisation decision.
                return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                   "additionalContext": "Guidance unavailable. Stop and run `tug context PATH...`."}})
    tool_input = payload.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else tool_input
    if isinstance(command, str) and is_check_command(command, ("stories", "comment-draft")):
        observed.record_hook(repo, observed.surface_of(payload), "draft_probe", payload.get("session_id"))
    if isinstance(command, str) and is_check_command(command):
        # The setup check inside a session looks for this mark: it shows that this hook runs in this agent tool.
        observed.record_hook(repo, observed.surface_of(payload), "probe", payload.get("session_id"))
    return ""


def _codex_input(raw: str, event: str) -> str:
    """Identify Codex from the installed command, never from a transcript filename."""
    payload = parse_json(raw)
    names = {"session-start": "SessionStart", "pre-compact": "PreCompact", "pre-tool-use": "PreToolUse"}
    if not isinstance(payload, dict) or payload.get("hook_event_name") != names[event]:
        raise DataError("unexpected Codex hook event")
    cwd = payload.get("cwd")
    if not isinstance(cwd, str) or not os.path.isabs(cwd) or not os.path.isdir(cwd):
        raise DataError("Codex did not supply a usable working directory")
    if event == "pre-tool-use":
        name, args = payload.get("tool_name"), payload.get("tool_input")
        if not isinstance(name, str) or not name or "tool_input" not in payload:
            raise DataError("missing Codex tool call")
        if name in ("Bash", "apply_patch"):
            command = args.get("command") if isinstance(args, dict) else None
            if not isinstance(command, str) or not command.strip():
                raise DataError("Codex did not provide the command to check")
            if name == "apply_patch":
                from tugboat import pretool

                if "*** Begin Patch" not in command or not pretool.write_parts(command)[0]:
                    raise DataError("could not determine which files the Codex patch changes")
    payload["_tug_codex"] = True
    return json.dumps(payload, ensure_ascii=False)


def main(event: str, *, codex: bool = False) -> int:
    if event == "pre-tool-use":
        # Nothing may escape from here: an error is a denial, with exit code 2.
        try:
            raw = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
            if len(raw) > MAX_INPUT_BYTES:
                raise DataError("the tool call is too large to check")
            text = raw.decode("utf-8")
            output = pre_tool_use(_codex_input(text, event) if codex else text)
            if codex and output:
                decision = json.loads(output)["hookSpecificOutput"]
                # Codex treats "ask" as an error and can continue the action.
                if "permissionDecision" in decision:
                    decision["permissionDecision"] = "deny"
                output = json.dumps({"hookSpecificOutput": decision})
        except BaseException as error:  # noqa: BLE001 - a check that failed has not passed
            if isinstance(error, KeyboardInterrupt | SystemExit):
                raise
            if codex:
                print("Tugboat could not verify this Codex action. Check the project hooks and run tug sync.", file=sys.stderr)
                return EXIT_DENY
            reason = f"Tugboat could not check this action, so it was not allowed: {type(error).__name__}: {error}. Tell the developer. `{REPAIR_COMMAND}` rebuilds Tugboat's files."
            # A "deny" answer carries the reason on every agent tool. Copilot was seen to drop the text of an exit code 2.
            # The exit code is the fallback, for when even the answer cannot be printed.
            try:
                print(decision_output("deny", reason))
                sys.stdout.flush()
                return 0
            except Exception:  # noqa: BLE001
                print(reason, file=sys.stderr)
                return EXIT_DENY
        if output:
            print(output)
        return 0
    raw = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)[:MAX_INPUT_BYTES].decode("utf-8", "replace") if not sys.stdin.isatty() else ""
    if codex:
        try:
            raw = _codex_input(raw, event)
        except (DataError, OSError, ValueError):
            print("Tugboat skipped an invalid Codex event.", file=sys.stderr)
            return 0
    if event == "session-start":
        output = session_start(raw)
        if codex and output:
            data = json.loads(output)
            data.pop("additionalContext", None)
            output = json.dumps(data)
        if output:
            print(output)
        return 0
    if event == "pre-compact":
        # Never blocks the compaction: whatever happens, the answer is "go on".
        try:
            pre_compact(raw)
        except Exception:  # noqa: BLE001 - a checkpoint that cannot be saved must not stop the agent tool
            pass
        return 0
    return 2
