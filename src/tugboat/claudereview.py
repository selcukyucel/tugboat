"""Claude Code review worker for a trusted supervisor, never for the app CLI.

The supervisor supplies its own approved inputs and authenticated identities.
Run this worker separately from the publisher. It needs no signing key.
"""

from __future__ import annotations

import subprocess
import tempfile
import uuid

from tugboat import analysis, observed, reviewworker, subscriptions
from tugboat.errors import DataError
from tugboat.strict_json import parse_json
from tugboat.validate import require_object

_OPTIONS = ("-p", "--safe-mode", "--restricted", "--disable-slash-commands", "--strict-mcp-config",
            "--tools", "", "--no-session-persistence", "--output-format", "stream-json", "--verbose")


def _result(stream, session, *, interrupted=False):
    """Accept only one tool-free turn from this session, with a matching final message."""
    initialized = False
    text = final = None
    for line in stream.splitlines():
        event = require_object(parse_json(line), "Claude event")
        kind, subtype = event.get("type"), event.get("subtype")
        if final is not None or event.get("session_id") != session or event.get("parent_tool_use_id") is not None:
            raise DataError("Unexpected session or extra review event.")
        if kind == "system" and subtype == "ui_invalidate":
            continue
        if kind == "system" and subtype == "init" and not initialized:
            if event.get("apiKeySource") not in (None, "none"):
                raise DataError("Claude Code reported a non-subscription credential.")
            if event.get("tools") != [] or event.get("mcp_servers") != []:
                raise DataError("The review worker did not confirm an empty tool inventory.")
            initialized = True
        elif kind == "assistant" and initialized and text is None:
            message = require_object(event.get("message"), "assistant message")
            blocks = message.get("content")
            if not isinstance(blocks, list) or not blocks or any(
                not isinstance(block, dict) or block.get("type") != "text" or not isinstance(block.get("text"), str)
                for block in blocks
            ):
                raise DataError("Expected only review text from Claude Code.")
            text = "".join(block["text"] for block in blocks)
        elif kind == "result" and text and subtype == "success":
            if (event.get("is_error") is not False or type(event.get("num_turns")) is not int or event["num_turns"] != 1
                    or event.get("permission_denials") != [] or event.get("result") != text
                    or not isinstance(event.get("uuid"), str) or not event["uuid"]):
                raise DataError("Claude Code did not confirm a single successful review.")
            final = (event["uuid"], require_object(parse_json(text), "review result"))
        else:
            raise DataError("Unrecognized or out-of-order Claude Code event.")
    if interrupted and text:
        raise reviewworker.Interrupted(require_object(parse_json(text), "interrupted review"))
    if not final:
        raise DataError("Claude Code did not finish the review.")
    return final


def _launch(binary, session, instructions, packet):
    if not binary.is_absolute():
        raise DataError("The host must configure a Claude Code executable and authentication.")
    with tempfile.TemporaryDirectory() as folder:
        env = subscriptions.session_env(folder)
        env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
        subscriptions.check_session(binary, observed.CLAUDE, env, folder)
        try:
            proc = subprocess.run(
                [str(binary), *_OPTIONS, "--session-id", session, "--system-prompt", instructions],
                input=packet.encode(), cwd=folder, env=env, capture_output=True,
                timeout=60 * analysis.LIMIT_MINUTES, start_new_session=True,
            )
        except subprocess.TimeoutExpired as error:
            if error.stdout and len(error.stdout) <= 2_000_000:
                try:
                    _result(error.stdout.decode("utf-8"), session, interrupted=True)
                except UnicodeDecodeError:
                    pass
            raise DataError("The Claude Code worker timed out.") from error
        except OSError as error:
            raise DataError("The Claude Code worker failed to start or timed out.") from error
    if proc.returncode or len(proc.stdout) > 2_000_000:
        raise DataError("The Claude Code worker failed or exceeded the output limit.")
    try:
        return proc.stdout.decode("utf-8")
    except UnicodeDecodeError as error:
        raise DataError("Invalid Claude Code event encoding.") from error


class Supervisor(reviewworker.ReviewWorker):
    surface = observed.CLAUDE

    def _execute(self, instructions, packet):
        session = str(uuid.uuid4())
        stream = _launch(self.binary, session, instructions, packet)
        invocation, result = _result(stream, session)
        return session, invocation, result
