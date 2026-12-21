"""One private VS Code extension host and one Copilot model request per review."""

from __future__ import annotations

from contextlib import contextmanager
import os
import re
import subprocess
import tempfile
import time
import uuid
from importlib import resources
from pathlib import Path

from tugboat import analysis, frontmatter, observed, paths, reviewworker, sync, taskreport
from tugboat.errors import DataError
from tugboat.strict_json import canonical_json, parse_json, read_json_file
from tugboat.validate import require_exact_fields, require_object

_VENDOR = "copilot"


@contextmanager
def _profile(role, root):
    """Reuse only an explicitly prepared private sign-in directory for this role."""
    if not re.fullmatch("[a-z-]+", role):
        raise DataError("Invalid Copilot role.")
    base = paths.tug_home() / "copilot-profiles"
    profile = base / role
    if not profile.exists() and not profile.is_symlink():
        yield root
        return
    data, extensions = profile / "profile", profile / "extensions"
    for folder in (base, profile, data, extensions):
        if (folder.is_symlink() or not folder.is_dir() or folder.stat().st_uid != os.getuid()
                or folder.stat().st_mode & 0o022):
            raise DataError("Use a private, dedicated Copilot review profile.")
    if profile.stat().st_mode & 0o077:
        raise DataError("Restrict the Copilot review profile to its owner.")
    with sync.hold_lock(base / (role + ".lock"), 0) as held:
        # Chromium lock links usually point to a host/PID label, not a real file.
        if not held or os.path.lexists(data / "SingletonLock"):
            raise DataError("Close the active Copilot review profile before dispatch.")
        for entry in extensions.iterdir():
            if entry.is_symlink() or (entry.is_dir() and not re.fullmatch(
                    r"github\.copilot(?:-chat)?-[0-9][a-z0-9.\-]*", entry.name.lower())):
                raise DataError("The review profile must contain only Copilot extensions.")
        yield profile


def _command(binary, root, profile=None):
    profile = profile or root
    extension = root / "extension"
    extension.mkdir()
    manifest = {"name": "tugboat-review", "publisher": "tugboat", "version": "1.0.0",
                "engines": {"vscode": "^1.110.0"}, "main": "./worker.js", "activationEvents": ["onStartupFinished"]}
    (extension / "package.json").write_text(canonical_json(manifest), encoding="utf-8")
    (extension / "worker.js").write_bytes(resources.files("tugboat").joinpath("vscode", "worker.js").read_bytes())
    (root / "workspace").mkdir()
    return [str(binary), "--new-window", "--wait", "--user-data-dir", str(profile / "profile"),
            "--extensions-dir", str(profile / "extensions"), "--skip-welcome", "--skip-release-notes",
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

    def _execute(self, instructions, packet):
        header, _ = frontmatter.parse(instructions)
        return subscription_request(self.binary, self.model, header["name"], instructions, packet, analysis.LIMIT_MINUTES * 60)


def subscription_request(binary, model, role, instructions, packet, timeout):
    """Use a fresh workspace and explicit Copilot consent for each request."""
    if not binary.is_absolute() or not model or model.lower() == "auto":
        raise DataError("Specify an approved editor and Copilot model.")
    request = {"role": role, "model": model, "invocation": str(uuid.uuid4()),
               "instructions": instructions, "packet": packet,
               "expiresAt": int((time.time() + timeout) * 1000)}
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        (root / "request.json").write_bytes(canonical_json(request).encode("ascii"))
        env = {key: os.environ[key] for key in ("DISPLAY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR", "LANG", "SystemRoot")
               if key in os.environ}
        env.update(HOME=str(root), TMPDIR=str(root), PATH=os.defpath)
        interrupted = False
        try:
            with _profile(role, root) as profile:
                command = _command(binary, root) if profile == root else _command(binary, root, profile)
                subprocess.run(command, cwd=root, env=env, stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
                               timeout=timeout, check=True)
        except subprocess.TimeoutExpired:
            interrupted = True
        except (OSError, subprocess.SubprocessError) as error:
            raise DataError("The VS Code review process failed or timed out.") from error
        output = root / "response.json"
        if output.is_symlink():
            raise DataError("Unexpected VS Code response link.")
        data = read_json_file(output, max_bytes=2_000_000) if output.is_file() else None
        if role == "reviewer" and (data == {"error": "timeout"} or (interrupted and not output.exists())):
            partial = root / "partial.json"
            if partial.is_file() and not partial.is_symlink():
                data = read_json_file(partial, max_bytes=2_000_000)
                interrupted = True
        if data is None:
            raise DataError("VS Code closed without a verified review.")
        result = _result(data, request)
        if interrupted:
            raise reviewworker.Interrupted(result[2])
        return result
