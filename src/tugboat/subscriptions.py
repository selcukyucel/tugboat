"""Check host sign-in without reading, copying or passing provider credentials."""

import os
import subprocess

from tugboat.errors import DataError
from tugboat.strict_json import parse_json
from tugboat.validate import require_object


def session_env(directory):
    # Keep the OS sign-in and keychain context. Never inherit provider keys or endpoint overrides.
    env = {key: os.environ[key] for key in ("HOME", "USER", "LOGNAME", "SystemRoot") if key in os.environ}
    env.update(PATH=os.defpath, TMPDIR=directory)
    return env


def _status(command, env, directory):
    try:
        return subprocess.run(command, stdin=subprocess.DEVNULL, cwd=directory, env=env,
                              capture_output=True, timeout=10, check=True, start_new_session=True)
    except (OSError, subprocess.SubprocessError) as error:
        raise DataError("Could not verify the signed-in account. Check the host sign-in.") from error


def check_session(binary, host, env, directory):
    if host == "claude-code":
        status = _status([str(binary), "--safe-mode", "--restricted", "auth", "status", "--json"],
                         env, directory)
        auth = require_object(parse_json(status.stdout.decode()), "sign-in")
        if (auth.get("loggedIn") is not True or auth.get("authMethod") != "claude.ai"
                or auth.get("apiProvider") != "firstParty" or auth.get("apiKeySource")
                or auth.get("subscriptionType") not in ("pro", "max", "ultra", "team", "enterprise")):
            raise DataError("Expected a Claude subscription.")
    elif host == "codex":
        status = _status([str(binary), "login", "status"], env, directory)
        if (status.stdout + status.stderr).strip() != b"Logged in using ChatGPT":
            raise DataError("Expected ChatGPT sign-in.")
    else:
        raise DataError("Unsupported native host.")
