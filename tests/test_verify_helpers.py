"""Pushing a record to the stand-in for GitHub by hand, signed with a given key, as another machine would."""

import os

from tugboat import recordstore, records
from tugboat.strict_json import pretty_json


def push_signed(case, record, key):
    seed = case.tmp / "seed-by-hand"
    if not seed.exists():
        branches = case.git(case.remote, "branch", "--list", "records")
        if branches:
            case.git(case.tmp, "clone", "--quiet", "--branch", "records", os.fspath(case.remote), os.fspath(seed))
        else:
            case.git(case.tmp, "init", "--quiet", "-b", "records", os.fspath(seed))
            case.git(seed, "remote", "add", "origin", os.fspath(case.remote))
    checked = records.validate_record(record)
    path = recordstore.record_path(checked)
    (seed / path).parent.mkdir(parents=True, exist_ok=True)
    (seed / path).write_text(pretty_json(checked), encoding="utf-8")
    case.git(seed, "add", "-A")
    case.git(seed, "-c", "gpg.format=ssh", "-c", f"user.signingkey={key}", "commit", "-S", "--quiet", "-m", "by hand")
    case.git(seed, "push", "--quiet", "origin", "records")
    return path
