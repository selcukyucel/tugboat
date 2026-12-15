"""Local opt-in updates. A worker waits for the sync process to exit before installing."""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from tugboat import paths, prompts, sync, update
from tugboat.errors import DataError, TugError
from tugboat.strict_json import read_json_file, pretty_json

RETRY_SECONDS = 3600


def setting_file() -> Path:
    return paths.tug_home() / "auto-update.json"


def preference() -> bool | None:
    """The saved choice for this installation. None means no valid choice was saved."""
    try:
        data = read_json_file(setting_file())
        if (isinstance(data, dict) and set(data) == {"schema", "enabled"}
                and data["schema"] == "tug.auto-update/1" and type(data["enabled"]) is bool):
            return data["enabled"]
    except (DataError, OSError):
        pass
    return None


def enabled() -> bool:
    return preference() is True


def offer_onboarding() -> None:
    """Ask once per machine during interactive developer onboarding."""
    if not prompts.interactive():
        return
    saved = preference()
    if saved is not None:
        state, command = ("enabled", "--no-auto") if saved else ("disabled", "--auto")
        print(f"Automatic updates are {state} on this machine. Run tug update {command} to change this setting.")
        return
    uv = update.find_uv()
    if not uv or not update.installed_by_uv(uv):
        print("Automatic updates require Tugboat installed with uv tool install. You can continue onboarding with manual updates.")
        return
    print("Automatic Tugboat updates are disabled.")
    print("If enabled, Tugboat can install new releases after a successful sync command exits.")
    print("This setting applies to your Tugboat installation across all projects on this machine.")
    choice = prompts.confirm("Enable automatic Tugboat updates on this machine?")
    try:
        configure(choice)
    except (TugError, OSError) as error:
        print(f"Automatic update setup could not finish. {error}")
        print("You can continue onboarding. Run tug update --auto to try again later.")


def configure(choice: bool | None) -> int:
    if choice is not None:
        if choice:
            uv = update.find_uv()
            if not uv or not update.installed_by_uv(uv):
                raise TugError("Automatic updates require Tugboat installed with uv tool install.")
        target = setting_file()
        target.parent.mkdir(parents=True, exist_ok=True)
        handle, temporary = tempfile.mkstemp(dir=target.parent, prefix="auto-update-", suffix=".tmp")
        try:
            with os.fdopen(handle, "w") as file:
                file.write(pretty_json({"schema": "tug.auto-update/1", "enabled": choice}))
            os.replace(temporary, target)
        finally:
            with contextlib.suppress(OSError):
                os.unlink(temporary)
    print("Automatic updates are " + ("enabled" if enabled() else "disabled") + " on this machine.")
    print("Run tug update --no-auto to disable them. Run tug update --auto to enable them.")
    if choice:
        print("The next successful sync can queue an update. Installation starts after the sync command exits.")
    log = paths.tug_home() / "auto-update.log"
    if log.is_file():
        print(log.read_text(encoding="utf-8")[-4000:].strip())
    return 0


def schedule() -> str:
    if not enabled():
        return ""
    try:
        attempted = paths.tug_home() / "auto-update-attempt"
        if attempted.exists() and 0 <= time.time() - attempted.stat().st_mtime < RETRY_SECONDS:
            return "Automatic update was attempted recently. Run tug update --auto-status to check the result."
        subprocess.Popen(
            [sys.executable, "-m", "tugboat.autoupdate", str(os.getpid())],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            cwd=paths.tug_home(), start_new_session=True,
        )
    except OSError:
        return "Automatic update could not start. Run tug update to retry."
    return "Automatic update queued after this sync command exits. Run tug update --auto-status to check the result."


def worker(parent: int) -> None:
    # Bound the wait. A sync launched from a long-lived Python process must not leave a worker forever.
    for _ in range(120):
        try:
            os.kill(parent, 0)
        except ProcessLookupError:
            break
        time.sleep(0.5)
    else:
        return
    with sync.hold_lock(paths.tug_home() / "auto-update.lock", 0) as held:
        if not held or not enabled():
            return
        attempted = paths.tug_home() / "auto-update-attempt"
        if attempted.exists() and 0 <= time.time() - attempted.stat().st_mtime < RETRY_SECONDS:
            return
        attempted.touch()
        # update.run rechecks the fixed release source and the installation path under the shared install lock.
        with (paths.tug_home() / "auto-update.log").open("w", encoding="utf-8") as log:
            with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
                print("Automatic update attempt at " + time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()), flush=True)
                try:
                    code = update.run()
                    print("Automatic update finished." if code == 0 else "Automatic update needs attention. Run tug update.")
                except Exception as error:
                    print(f"Automatic update failed. Run tug update to retry. {error}")


if __name__ == "__main__":
    worker(int(sys.argv[1]))
