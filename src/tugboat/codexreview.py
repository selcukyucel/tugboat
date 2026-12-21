"""One ephemeral Codex app-server thread per supervised review."""

from __future__ import annotations

import os
import subprocess
import tempfile
import threading
import tomllib
from pathlib import Path

from tugboat import analysis, observed, reviewworker
from tugboat.errors import DataError
from tugboat.strict_json import canonical_json, parse_json
from tugboat.validate import require_object

_DISABLED = ("shell_tool", "multi_agent", "multi_agent_v2", "hooks", "goals", "view_image", "image_generation")
_INFO = {"thread/status/changed", "thread/tokenUsage/updated", "account/rateLimits/updated",
         "item/agentMessage/delta", "item/reasoning/summaryTextDelta", "item/reasoning/summaryPartAdded",
         "item/reasoning/textDelta"}


def _thread(response, folder, model):
    thread = require_object(response.get("thread"), "Codex thread")
    sandbox = require_object(response.get("sandbox"), "Codex sandbox")
    if (sandbox.get("type") != "readOnly" or sandbox.get("networkAccess") is not False
            or response.get("approvalPolicy") != "never" or response.get("instructionSources") != []
            or response.get("modelProvider") != "openai" or response.get("model") != model
            or response.get("cwd") != folder or thread.get("cwd") != folder
            or thread.get("ephemeral") is not True or thread.get("turns") != []
            or any(thread.get(k) is not None for k in ("parentThreadId", "forkedFromId", "attachedToThreadId", "path"))
            or not isinstance(thread.get("id"), str) or not thread["id"]):
        raise DataError("Codex did not confirm a fresh, read-only review thread.")
    return thread["id"]


class _ClosedStream(DataError):
    pass


def _turn(receive, thread, turn, packet):
    """Check the event sequence as well as the terminal summary, which can omit tools."""
    started = supplied = False
    active = answer = None
    while True:
        try:
            method, params = receive()
        except _ClosedStream as error:
            if answer:
                raise reviewworker.Interrupted(require_object(parse_json(answer["text"]), "interrupted review")) from error
            raise
        if params.get("threadId", thread) != thread or params.get("turnId", turn) != turn:
            raise DataError("Codex changed the review thread or turn.")
        if method in _INFO:
            continue
        if params.get("threadId") != thread:
            raise DataError("Missing Codex review thread.")
        if method == "turn/started" and not started:
            info = require_object(params.get("turn"), "started turn")
            if info.get("id") != turn or info.get("status") != "inProgress" or info.get("items") != []:
                raise DataError("Unexpected Codex turn.")
            started = True
        elif started and method in ("item/started", "item/completed") and params.get("turnId") == turn:
            item = require_object(params.get("item"), "Codex item")
            kind = item.get("type")
            if kind not in ("userMessage", "reasoning", "agentMessage") or answer is not None:
                raise DataError("Codex attempted a tool or produced an extra item.")
            key = (kind, item.get("id"))
            expected_user = not supplied
            if not isinstance(key[1], str) or not key[1] or (kind == "userMessage") != expected_user:
                raise DataError("Unexpected Codex message order.")
            if method == "item/started" and active is None:
                active = key
            elif method == "item/completed" and active == key:
                active = None
                if kind == "userMessage":
                    content = item.get("content")
                    if not isinstance(content, list) or len(content) != 1 or not isinstance(content[0], dict) or (
                            content[0].get("type") != "text" or content[0].get("text") != packet):
                        raise DataError("Codex received different evidence.")
                    supplied = True
                elif kind == "agentMessage":
                    if item.get("phase") not in (None, "final_answer") or not isinstance(item.get("text"), str):
                        raise DataError("Expected one final Codex message.")
                    answer = item
            else:
                raise DataError("Unmatched Codex item.")
        elif method == "turn/completed" and answer and not active:
            info = require_object(params.get("turn"), "completed turn")
            items = info.get("items")
            if (info.get("id") != turn or info.get("status") != "completed" or info.get("error") is not None
                    or not isinstance(items, list) or any(not isinstance(i, dict) or i.get("type") not in
                    ("userMessage", "reasoning", "agentMessage") for i in items)
                    or [i for i in items if i["type"] == "agentMessage"] != [answer]):
                raise DataError("Codex did not confirm the final answer.")
            return require_object(parse_json(answer["text"]), "Codex review result")
        else:
            raise DataError("Unexpected or incomplete Codex review event.")


def _exchange(server, folder, model, instructions, packet):
    remaining = 8_000_000

    def send(method, params, number=None):
        message = {"method": method, "params": params}
        if number is not None:
            message["id"] = number
        server.stdin.write(canonical_json(message).encode() + b"\n")
        server.stdin.flush()

    def receive(number=None, thread_id=None):
        nonlocal remaining
        while True:
            line = server.stdout.readline(remaining + 1)
            remaining -= len(line)
            if not line:
                raise _ClosedStream("Codex timed out or stopped.")
            if remaining < 0:
                raise DataError("Codex timed out, stopped or exceeded the review output limit.")
            event = require_object(parse_json(line.decode()), "Codex event")
            if "id" in event:
                if number is None or type(event["id"]) is not int or event["id"] != number or "method" in event or "error" in event:
                    raise DataError("Codex rejected the request or requested a tool or approval.")
                return require_object(event.get("result"), "Codex response")
            method, params = event.get("method"), require_object(event.get("params"), "Codex notification")
            if method == "remoteControl/status/changed" and params.get("status") == "disabled":
                continue
            if number is None:
                return method, params
            if number == 3 and method == "thread/started":
                started = require_object(params.get("thread"), "started Codex thread")
                if started.get("id") == thread_id and started.get("ephemeral") is True:
                    continue
            if number == 3 and method == "warning" and params.get("threadId") == thread_id:
                # Custom providers can lack model metadata. Never ignore policy warnings.
                if str(params.get("message")).startswith("Model metadata for "):
                    continue
            raise DataError("Unexpected Codex notification during startup.")

    send("initialize", {"clientInfo": {"name": "tug_review", "version": "1"}}, 1)
    receive(1)
    send("initialized", {})
    send("account/read", {"refreshToken": False}, 4)
    account = receive(4).get("account")
    if not isinstance(account, dict) or account.get("type") != "chatgpt":
        raise DataError("Sign in to Codex with ChatGPT in the isolated review profile.")
    send("thread/start", {"cwd": folder, "ephemeral": True, "approvalPolicy": "never", "sandbox": "read-only",
                          "model": model, "modelProvider": "openai", "developerInstructions": instructions}, 2)
    thread = _thread(receive(2), folder, model)
    send("turn/start", {"threadId": thread, "input": [{"type": "text", "text": packet}]}, 3)
    reply = require_object(receive(3, thread).get("turn"), "Codex turn")
    turn = reply.get("id")
    if (not isinstance(turn, str) or not turn or reply.get("items") != []
            or reply.get("status") != "inProgress" or reply.get("error") is not None):
        raise DataError("Codex did not start an empty review turn.")
    return thread, turn, _turn(receive, thread, turn, packet)


class Supervisor(reviewworker.ReviewWorker):
    surface = observed.CODEX

    def __init__(self, binary: Path, repo: Path, implementer: dict, actors: dict[str, str], *, model: str, profile: Path | None = None):
        super().__init__(binary, repo, implementer, actors)
        if not binary.is_absolute() or not model:
            raise DataError("Configure the approved Codex executable and model.")
        self.model = model
        self.profile = profile or Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))

    def _instructions(self, role, definition):
        try:
            agent = tomllib.loads(definition)
        except tomllib.TOMLDecodeError as error:
            raise DataError("Invalid Codex agent definition.") from error
        if agent.get("name") != role or agent.get("sandbox_mode") != "read-only" or not agent.get("developer_instructions"):
            raise DataError("Expected a read-only Codex role.")
        return agent["developer_instructions"]

    def _execute(self, instructions, packet):
        # The app server cannot ignore user configuration. Require a clean sign-in profile.
        skills = self.profile / "skills"
        if (not self.profile.is_absolute() or not self.profile.is_dir()
                or (skills.exists() and (skills.is_symlink() or any(p.name != ".system" for p in skills.iterdir())))
                or any(path.name in {"config.toml", "AGENTS.md", "AGENTS.override.md", "hooks.json",
                                     "plugins", "rules", "agents", "memories"}
                       or path.name.endswith(".config.toml") for path in self.profile.iterdir())):
            raise DataError("Use an isolated Codex sign-in profile without custom settings or instructions.")
        with tempfile.TemporaryDirectory() as home:
            folder = str(Path(home).resolve())
            env = {"PATH": os.defpath, "HOME": folder, "CODEX_HOME": str(self.profile)}
            command = [str(self.binary), "app-server", "--strict-config", "--listen", "stdio://",
                       "-c", 'web_search="disabled"',
                       "-c", "project_doc_max_bytes=0"]
            for feature in _DISABLED:
                command.extend(("--disable", feature))
            try:
                with subprocess.Popen(command, cwd=folder, env=env, stdin=subprocess.PIPE,
                                      stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as server:
                    timer = threading.Timer(analysis.LIMIT_MINUTES * 60, server.kill)
                    timer.start()
                    try:
                        return _exchange(server, folder, self.model, instructions, packet)
                    finally:
                        timer.cancel()
                        server.kill()
            except (OSError, UnicodeError) as error:
                raise DataError("Could not run the Codex review worker.") from error
