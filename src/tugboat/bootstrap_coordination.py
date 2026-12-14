"""Check remote work after confirmation. An optional lease lasts for one scan invocation."""

from __future__ import annotations

import re
from contextlib import contextmanager
from secrets import token_hex

from tugboat import bootstrap_source as source
from tugboat import signing
from tugboat.errors import DataError, TugError
from tugboat.gitrun import GitError, git, run_process
from tugboat.strict_json import parse_json

HEADS = "refs/heads/"


def token(plan: dict) -> str:
    return source.digest(plan["app"])[:10] + "-" + source.digest(plan["scope"])[:10]


def proposal_name(plan: dict) -> str:
    return f"bootstrap-{token(plan)}-{plan.get('sequence', 0)}"


def reviews(ctx: dict, branch: str | None = None) -> dict[str, dict] | None:
    """GitHub review states are informative. Only local main proves acceptance."""
    program = signing.gh_program()
    if not program:
        return None
    cmd = [program, "pr", "list", "--repo", ctx["team"], "--base", "main", "--state", "all",
           "--limit", "100", "--json", "number,headRefName,state,reviewDecision,isCrossRepository"]
    if branch:
        cmd.extend(["--head", branch])
    try:
        rows = parse_json(run_process(cmd, action="read team reviews", timeout=15))
    except TugError:
        return None
    if not isinstance(rows, list):
        return None
    result = {}
    prefix = "tug/bootstrap-" + source.digest(ctx["app"])[:10] + "-"
    for row in rows:
        if not isinstance(row, dict) or row.get("isCrossRepository") is not False:
            continue
        name = row.get("headRefName")
        if (not isinstance(name, str) or not re.fullmatch(prefix + r"[0-9a-f]{10}-[0-9]+-[0-9]{8}-[0-9]{6}(-[0-9]+)?", name)
                or type(row.get("number")) is not int or row.get("state") not in ("OPEN", "MERGED", "CLOSED")):
            continue
        result.setdefault(name, row)
    return result


def show_reviews(ctx: dict) -> None:
    items = reviews(ctx)
    if items is None:
        print("GitHub review status unknown. Check gh access to the team repository.")
        return
    print("Bootstrap reviews among the last 100 team pull requests. Run tug sync to refresh accepted history.")
    for name, row in items.items():
        state = {"OPEN": "open", "MERGED": "merged", "CLOSED": "closed without merge"}[row["state"]]
        if state == "open" and row.get("reviewDecision") in ("APPROVED", "CHANGES_REQUESTED", "REVIEW_REQUIRED"):
            state += " · " + row["reviewDecision"].lower().replace("_", " ")
        print(f"  {name} · {state} · https://{ctx['team']}/pull/{row['number']}")


@contextmanager
def coordinate(ctx: dict, plan: dict, claim: bool, repeat: bool):
    clone = ctx["clone"]
    ref = HEADS + "tug/scan-" + token(plan)
    prefix = HEADS + "tug/" + proposal_name(plan) + "-"
    try:
        listing = git("ls-remote", "origin", HEADS+"main", ref, prefix+"*", cwd=clone, timeout=15)
    except GitError:
        if claim:
            raise DataError("Cannot reserve this scope. Check team access and retry.") from None
        print("Remote activity unknown. This scan is private and has no shared reservation.")
    else:
        refs = {name: sha for sha, name in (line.split("\t") for line in listing.splitlines())}
        if refs.get(HEADS+"main") != ctx["revision"]:
            raise DataError("Team revision changed. Run tug sync and plan again.")
        if ref in refs:
            raise DataError(f"Another scan reserved this scope on {ref[len(HEADS):]}. Check with the team.")
        for name in refs:
            if name.startswith(prefix):
                branch = name[len(HEADS):]
                review = (reviews(ctx, branch) or {}).get(branch)
                if review and review["state"] == "CLOSED":
                    continue
                print(f"Check the existing proposal branch {branch} on {ctx['team']}.")
                if not repeat:
                    raise DataError("Review the pending branch first. Use --repeat only for a separate scan.")
    if not claim:
        yield
        return

    # A unique empty commit prevents late cleanup from deleting somebody else's reservation.
    base = ctx["revision"]
    tree = git("rev-parse", base+"^{tree}", cwd=clone)
    oid = git("-c", "user.useConfigOnly=true", "commit-tree", tree, "-p", base, "-m",
              "Temporary bootstrap reservation " + token_hex(12), cwd=clone)
    try:
        git("push", "--quiet", f"--force-with-lease={ref}:", "origin", f"{oid}:{ref}", cwd=clone)
    except GitError as error:
        raise DataError(f"Cannot reserve {ref[len(HEADS):]}. Check team access and concurrent scans.") from error
    print(f"Reserved {ref[len(HEADS):]} for this invocation.")
    try:
        yield
    finally:
        try:
            git("push", "--quiet", f"--force-with-lease={ref}:{oid}", "origin", f":{ref}", cwd=clone)
        except GitError:
            print(f"Check the temporary branch {ref[len(HEADS):]} with the team. Release could not be confirmed.")
