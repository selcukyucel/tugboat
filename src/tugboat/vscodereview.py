"""One private VS Code extension host and one Copilot model request per review."""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import time
import uuid
from importlib import resources
from pathlib import Path

from tugboat import analysis, frontmatter, observed, reviewworker, taskreport
from tugboat.errors import DataError
from tugboat.strict_json import canonical_json, parse_json, read_json_file
from tugboat.validate import require_exact_fields, require_object

_VENDOR = "copilot"


def _command(binary, root):
    extension = root / "extension"
    extension.mkdir()
    manifest = {"name": "tugboat-review", "publisher": "tugboat", "version": "1.0.0",
                "engines": {"vscode": "^1.110.0"}, "main": "./worker.js", "activationEvents": ["onStartupFinished"]}
    (extension / "package.json").write_text(canonical_json(manifest), encoding="utf-8")
    (extension / "worker.js").write_bytes(resources.files("tugboat").joinpath("vscode", "worker.js").read_bytes())
    (root / "workspace").mkdir()
    return [str(binary), "--new-window", "--wait", "--user-data-dir", str(root / "profile"),
            "--extensions-dir", str(root / "extensions"), "--skip-welcome", "--skip-release-notes",
            f"--extensionDevelopmentPath={extension}", str(root / "workspace")]


def _result(response, request):
    data = require_object(response, "VS Code response")
    if data.get("error") == "cancelled":
        raise DataError("The operator cancelled the Copilot review.")
    if "error" in data:
        raise DataError("Unverified Copilot review. Check model access, consent and the response format.")
    require_exact_fields(data, required=frozenset({"digest", "session", "invocation", "model", "vendor", "text"}),
                         label="VS Code response")
    try:
        size = len(data["text"].encode("utf-8")) if isinstance(data["text"], str) else None
    except UnicodeEncodeError as error:
        raise DataError("Invalid Unicode in the VS Code response.") from error
    if (data["digest"] != taskreport.identity(request) or data["invocation"] != request["invocation"]
            or data["model"] != request["model"] or data["vendor"] != _VENDOR
            or not isinstance(data["session"], str) or not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,160}", data["session"])
            or size is None or size > 1_000_000):
        raise DataError("The VS Code session, model, request or output could not be verified.")
    return data["session"], data["invocation"], require_object(parse_json(data["text"]), "Copilot result")


class Supervisor(reviewworker.ReviewWorker):
    surface = observed.COPILOT_VSCODE

    def __init__(self, binary: Path, repo: Path, implementer: dict, actors: dict[str, str], *, model: str):
        super().__init__(binary, repo, implementer, actors)
        if not binary.is_absolute() or not isinstance(model, str) or not model.strip() or model != model.strip() or model.lower() == "auto":
            raise DataError("Configure an absolute VS Code executable path and an explicit Copilot model ID.")
        self.model = model

    def _instructions(self, role, definition):
        header, _ = frontmatter.parse(definition)
        if header.get("name") != role or set(header.get("tools", "").split(", ")) - {"Read", "Grep", "Glob"}:
            raise DataError("Expected a read-only VS Code role.")
        return definition

    def _execute(self, api_key, instructions, packet):
        if api_key is not None:
            raise DataError("Use VS Code's Copilot authentication. Do not supply an API key.")
        header, _ = frontmatter.parse(instructions)
        request = {"role": header["name"], "model": self.model, "invocation": str(uuid.uuid4()),
                   "instructions": instructions, "packet": packet,
                   "expiresAt": int(time.time() * 1000) + analysis.LIMIT_MINUTES * 60_000}
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            (root / "request.json").write_bytes(canonical_json(request).encode("ascii"))
            env = {key: os.environ[key] for key in ("DISPLAY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR", "LANG", "SystemRoot")
                   if key in os.environ}
            env.update(HOME=str(root), TMPDIR=str(root), PATH=os.defpath)
            interrupted = False
            try:
                subprocess.run(_command(self.binary, root), cwd=root, env=env, stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
                               timeout=60 * analysis.LIMIT_MINUTES, check=True)
            except subprocess.TimeoutExpired:
                interrupted = True
            except (OSError, subprocess.SubprocessError) as error:
                raise DataError("The VS Code review process failed or timed out.") from error
            output = root / "response.json"
            if output.is_symlink() or not output.is_file():
                raise DataError("VS Code closed without a verified review.")
            result = _result(read_json_file(output, max_bytes=2_000_000), request)
            if interrupted:
                raise reviewworker.Interrupted(result[2])
            return result
