"""Supervise one offline Copilot CLI process and one signed-in Copilot request per role."""

from __future__ import annotations

import os
import re
import secrets
import subprocess
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from tugboat import analysis, delegation, frontmatter, observed, paths, reviewworker, teamcopy, vscodereview
from tugboat.address import parse_team_repo_address
from tugboat.errors import DataError, TugError
from tugboat.strict_json import canonical_json, parse_json
from tugboat.validate import require_object

_OPTIONS = ("--no-auto-update", "--output-format", "json", "--stream", "off", "--disable-builtin-mcps",
            "--no-ask-user", "--no-bash-env", "--no-custom-instructions", "--excluded-tools=view,grep,glob,skill,sql",
            "--deny-tool=shell", "--deny-tool=write", "--deny-tool=read", "--deny-tool=url")
_EVENTS = ("user.message", "assistant.turn_start", "model.call_start", "model.call_finished",
           "assistant.message", "model.call_final_result", "assistant.turn_end", "assistant.idle", "result")


def _check_request(request, model, instructions, packet):
    """Only a fresh prompt with the expected role and no available tools may reach the provider."""
    messages = request.get("messages")
    if (request.get("model") != model or request.get("tools", []) != [] or request.get("functions", []) != []
            or not isinstance(messages, list) or len(messages) != 2):
        raise DataError("Copilot requested tools, changed models or supplied extra messages.")
    system, user = (require_object(item, "Copilot message") for item in messages)
    if (system.get("role") != "system" or not isinstance(system.get("content"), str)
            or instructions.strip() not in system["content"] or user.get("role") != "user"
            or not isinstance(user.get("content"), str)
            or re.sub(r"^<current_datetime>[^<>]+</current_datetime>\s*", "", user["content"]) != packet):
        raise DataError("Copilot changed the approved instructions or evidence.")


class _Bridge(ThreadingHTTPServer):
    # Close the handler before inspecting its response, including on a CLI timeout.
    daemon_threads = False


class _Provider(BaseHTTPRequestHandler):
    """Private loopback bridge. Never forward CLI headers, tool definitions or conversation history."""

    timeout = 10

    def log_message(self, *args):
        pass

    def do_POST(self):
        server = self.server
        with server.lock:
            if self.path != server.route + "/chat/completions" or server.called:
                server.failed = True
                self.send_error(403)
                return
            server.called = True
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 8_000_000:
                raise DataError("Invalid provider request size.")
            raw = self.rfile.read(size)
            if len(raw) != size:
                raise DataError("Incomplete Copilot request.")
            request = require_object(parse_json(raw.decode()), "Copilot request")
            _check_request(request, server.model, server.instructions, server.packet)
            # The CLI sees only the loopback URL. VS Code owns consent and subscription access.
            remaining = server.deadline - time.monotonic()
            if remaining <= 0:
                raise DataError("Copilot review deadline expired.")
            session, invocation, response = vscodereview.subscription_request(
                server.editor, server.model, server.role, server.instructions, server.packet, remaining)
            reviewworker._claim(("context", session), ("invocation", invocation))
            server.answer = canonical_json(require_object(response, "provider review"))
            if len(server.answer) > 1_000_000:
                raise DataError("Review result exceeds the size limit.")
            body = canonical_json({
                "id": server.call_id, "model": server.model, "object": "chat.completion",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": server.answer}, "finish_reason": "stop"}],
            }).encode()
        except reviewworker.Interrupted as error:
            server.partial = error.response
            server.failed = True
            self.send_error(400)
            return
        except Exception:
            # Keep provider errors and review data out of the CLI transcript.
            server.failed = True
            self.send_error(400)
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _result(stream, session, model, packet, call_id, answer):
    rows = []
    servers = tools = False
    for line in stream.splitlines():
        event = require_object(parse_json(line), "Copilot event")
        kind = event.get("type")
        if event.get("sessionId", session) != session:
            raise DataError("Copilot changed the review session.")
        if not rows and kind in {"session.skills_loaded", "session.info", "session.mcp_servers_loaded", "session.tools_updated"}:
            data = require_object(event.get("data"), "Copilot initialization")
            if kind == "session.mcp_servers_loaded":
                entries = data.get("servers")
                if servers or not isinstance(entries, list) or any(
                        not isinstance(item, dict) or item.get("status") != "disabled" for item in entries):
                    raise DataError("Copilot did not disable every MCP server.")
                servers = True
            elif kind == "session.tools_updated":
                if tools or data != {"model": model}:
                    raise DataError("Unexpected Copilot tools or model.")
                tools = True
            elif kind == "session.info" and data.get("infoType") != "configuration":
                raise DataError("Unexpected Copilot configuration.")
            continue
        if len(rows) >= len(_EVENTS) or kind != _EVENTS[len(rows)]:
            raise DataError("Unexpected Copilot event, tool request or extra turn.")
        rows.append(require_object(event if kind == "result" else event.get("data"), "Copilot event data"))
    if not servers or not tools or len(rows) != len(_EVENTS):
        raise DataError("Incomplete Copilot review.")
    user, start, call, finished, reply, final, end, _, result = rows
    interaction = start.get("interactionId")
    if (not isinstance(interaction, str) or not interaction or not user.get("messageId")
            or any(item.get("interactionId") != interaction for item in (user, finished, reply))
            or any(item.get("turnId") != "0" for item in (user, start, call, finished, reply, end))
            or any(item.get("model") != model for item in (call, reply, final))
            or user.get("content") != packet or reply.get("originatingMessageId") != user["messageId"]
            or reply.get("apiCallId") != call_id or reply.get("content") != answer or reply.get("toolRequests") != []
            or finished.get("outcome") != "success" or finished.get("containsBuiltInFileEditRequest") is not False
            or final.get("result") != "success" or final.get("isByok") is not True
            or result.get("sessionId") != session or result.get("exitCode") != 0
            or require_object(result.get("usage"), "Copilot usage").get("codeChanges") != {
                "linesAdded": 0, "linesRemoved": 0, "filesModified": []}):
        raise DataError("Copilot did not confirm one unchanged, tool-free review.")
    return session, interaction, require_object(parse_json(answer), "review result")


class Supervisor(reviewworker.ReviewWorker):
    surface = observed.COPILOT_CLI

    def __init__(self, binary: Path, repo: Path, implementer: dict, actors: dict[str, str], *, model: str, editor: Path | None = None):
        super().__init__(binary, repo, implementer, actors)
        if not binary.is_absolute() or not isinstance(model, str) or not model or model == "auto":
            raise DataError("Configure the approved Copilot CLI and model.")
        self.model = model
        self.editor = editor

    def run(self, scope, role, definition, material):
        # Recheck the trusted local policy before any evidence reaches either application.
        try:
            address = parse_team_repo_address(scope.get("team"))
            revision = teamcopy.approved_revision(paths.team_repo_clone(address))
            if scope.get("revision") != revision:
                raise DataError("The team policy changed. Prepare a fresh review.")
            delegation._host_key(address, revision, self.surface)
        except (TugError, OSError) as error:
            raise reviewworker.ManualReviewRequired(
                self.surface, "Cannot verify current approval for Copilot CLI and VS Code.") from error
        return super().run(scope, role, definition, material)

    def _instructions(self, role, definition):
        header, _ = frontmatter.parse(definition)
        if header.get("name") != role or set(header.get("tools", "").split(", ")) - {"Read", "Grep", "Glob"}:
            raise DataError("Expected a read-only Copilot role.")
        return definition

    def _execute(self, instructions, packet):
        header, _ = frontmatter.parse(instructions)
        return subscription_request(self.binary, self.editor, self.model, header["name"], instructions, packet,
                                    analysis.LIMIT_MINUTES * 60)


def subscription_request(binary, editor, model, role, instructions, packet, timeout):
    if editor is None or not editor.is_absolute():
        raise reviewworker.ManualReviewRequired(observed.COPILOT_CLI, "The isolated VS Code Copilot bridge is unavailable.")
    if not re.fullmatch(r"[a-z-]+", role) or not binary.is_absolute() or not model or model.lower() == "auto":
        raise DataError("Configure the approved Copilot CLI, role and model.")
    _, body = frontmatter.parse(instructions)
    session = str(uuid.uuid4())
    with tempfile.TemporaryDirectory() as home, _Bridge(("127.0.0.1", 0), _Provider) as server:
        root = Path(home)
        app = root / "app"
        agents = app / ".claude/agents"
        agents.mkdir(parents=True)
        (agents / f"{role}.md").write_text(instructions, encoding="utf-8")
        server.route = "/" + secrets.token_hex(24)
        server.model, server.instructions, server.packet = model, body, packet
        server.editor, server.role = editor, role
        server.deadline = time.monotonic() + timeout
        server.partial = None
        server.call_id = "chatcmpl-" + uuid.uuid4().hex
        server.lock = threading.Lock()
        server.called = server.failed = False
        server.answer = None
        env = {"PATH": str(binary.parent) + os.pathsep + os.defpath, "HOME": home,
               "COPILOT_HOME": str(root / "config"), "COPILOT_CACHE_HOME": str(root / "cache"),
               "COPILOT_AUTO_UPDATE": "false", "COPILOT_DISABLE_LOGIN_SHELL_ENV": "1", "COPILOT_OFFLINE": "true",
               "COPILOT_PROVIDER_TYPE": "openai", "COPILOT_PROVIDER_WIRE_API": "completions",
               "COPILOT_PROVIDER_BASE_URL": f"http://127.0.0.1:{server.server_port}{server.route}"}
        command = [str(binary), *_OPTIONS, "--session-id", session, "--model", model, "--agent", role]
        service = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        service.start()
        timed_out = False
        try:
            proc = subprocess.run(command, cwd=app, env=env, input=packet.encode(), capture_output=True,
                                  timeout=timeout, start_new_session=True)
        except subprocess.TimeoutExpired:
            timed_out = True
        except OSError as error:
            raise DataError("Copilot CLI could not start or timed out.") from error
        finally:
            server.shutdown()
            service.join()
            server.server_close()
        if server.partial is not None:
            raise reviewworker.Interrupted(server.partial)
        if timed_out:
            if server.answer and not server.failed:
                raise reviewworker.Interrupted(parse_json(server.answer))
            raise DataError("Copilot CLI timed out.")
        if proc.returncode or server.failed or not server.answer or len(proc.stdout) > 8_000_000:
            raise DataError("Copilot CLI did not complete one verified request through the signed-in VS Code bridge.")
        try:
            return _result(proc.stdout.decode(), session, model, packet, server.call_id, server.answer)
        except UnicodeDecodeError as error:
            raise DataError("Invalid Copilot event encoding.") from error
