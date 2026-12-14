"""Team policy for keeping published files at the tip of the records branch."""

from __future__ import annotations

from datetime import datetime

from tugboat import paths, taskstate, teamcopy
from tugboat.address import TeamRepoAddress
from tugboat.errors import DataError
from tugboat.gitrun import git
from tugboat.strict_json import parse_json
from tugboat.validate import require_exact_fields, require_int, require_object

FILE = "permissions/record-retention.json"
SCHEMA = "tug.record-retention/1"
DEFAULT_MONTHS = taskstate.WINDOW_MONTHS


def validate(value: object) -> dict:
    label = "task record retention policy"
    data = require_object(value, label)
    require_exact_fields(data, required=frozenset({"schema", "months"}), label=label)
    if data["schema"] != SCHEMA:
        raise DataError(f"expected {SCHEMA}")
    months = data["months"]
    if months is not None:
        months = require_int(months, "record retention months", minimum=DEFAULT_MONTHS, maximum=120)
    return {"schema": SCHEMA, "months": months}


def months_for(address: TeamRepoAddress) -> int | None:
    clone = paths.team_repo_clone(address)
    if not clone.is_dir():
        return DEFAULT_MONTHS
    revision = teamcopy.approved_revision(clone)
    entry = git("ls-tree", revision, "--", FILE, cwd=clone)
    if not entry:
        return DEFAULT_MONTHS
    if entry.split(maxsplit=1)[0] != "100644":
        raise DataError("the approved record retention policy must be a regular file")
    from tugboat import bootstrap_source

    try:
        raw = bootstrap_source.read(clone, "cat-file", "blob", f"{revision}:{FILE}", limit=4096)
        return validate(parse_json(raw.decode("utf-8")))["months"]
    except (UnicodeError, DataError) as error:
        raise DataError("the approved record retention policy is invalid. Run tug team check on the team repo") from error


def cutoff(months: int | None, now: datetime | None = None) -> datetime | None:
    return None if months is None else taskstate.cutoff(now, months=months)


def duration(months: int) -> str:
    return "six months" if months == DEFAULT_MONTHS else f"{months} months"
