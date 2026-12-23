"""Save the choices exported from the assessment page.

The file comes from a browser, so each choice is a proposed edit. Its ID,
inputs, fields and destination are checked again here, and a choice that fails
is refused on its own. Nothing is saved until the exact preview is confirmed.
"""

from __future__ import annotations

import argparse
from dataclasses import replace
from pathlib import Path
from typing import NamedTuple

from tugboat import assessment, bootstrap, layerauthor, proposal_review
from tugboat import bootstrap_classify as classify
from tugboat import bootstrap_source as source
from tugboat import finding_routes as routes
from tugboat.errors import EXIT_ERROR, EXIT_OK, DataError
from tugboat.strict_json import parse_json, pretty_json, read_json_file
from tugboat.validate import (
    require_choice,
    require_exact_fields,
    require_list,
    require_object,
    require_text,
    utc_now,
)

MAX_INPUT = 4 * 1024 * 1024
MAX_DECISIONS = 2000
CORRECTIONS = frozenset({"kind", "layer", "owner", "destination"})


class Change(NamedTuple):
    finding: routes.Finding  # with the edited text, if any
    before: routes.Finding
    choice: str
    correction: dict[str, str]
    rationale: str
    inputs: str

    @property
    def edited(self) -> bool:
        return self.finding.content != self.before.content


def decisions(path: Path, app: str) -> dict[str, dict]:
    """Check the envelope. A file for another application is refused as a whole."""
    document = require_object(read_json_file(path, max_bytes=MAX_INPUT), "review")
    require_exact_fields(document, required=frozenset({"schema", "app", "assessment", "decisions"}), label="review")
    if document["schema"] != assessment.CHOICES_SCHEMA:
        raise DataError(f"Use the file exported from the report, with schema {assessment.CHOICES_SCHEMA}.")
    if document["app"] != app:
        raise DataError("These choices belong to another application.")
    rows = {}
    for item in require_list(document["decisions"], "decisions", maximum=MAX_DECISIONS):
        row = require_object(item, "decision")
        key = require_text(row.get("key"), "finding key", 80)  # scan findings use a digest as their key
        if key in rows:
            raise DataError(f"The review lists '{key}' more than once.")
        rows[key] = row
    return rows


def _words(value: object, label: str) -> str:
    text = require_text(value, label, 300)
    if not text.isprintable() or source.sensitive(text):
        raise DataError(f"Use a short plain {label} without contact details or secrets.")
    return text


def check(row: dict, finding: routes.Finding, context: routes.Context) -> Change:
    """One exported choice against the findings and guidance as they are now."""
    require_exact_fields(row, required=frozenset({"key", "inputs", "choice", "rationale"}),
                         optional=frozenset({"correction", "content"}), label=f"decision {finding.key}")
    choice = require_choice(row["choice"], "choice", frozenset(classify.CHOICES))
    rationale = _words(row["rationale"], "rationale")
    given = require_object(row.get("correction", {}), "correction")
    require_exact_fields(given, required=frozenset(), optional=CORRECTIONS, label="correction")
    correction = {name: _words(value, name) for name, value in given.items()}
    if choice == "decline" and (correction or "content" in row):
        raise DataError("Decline the finding without a correction or an edit.")
    fresh = routes.recommend(finding, context)
    if row["inputs"] != routes.inputs(fresh):
        raise DataError("The finding or what it was compared with changed. Make a new report and review it again.")
    edited = finding
    if "content" in row and row["content"] != finding.content:
        if assessment.is_scanned(finding):
            raise DataError("A scan finding has no proposed text to edit. Add the finding to a findings file.")
        text = require_text(row["content"], "content", 20_000)
        if any(not c.isprintable() and c not in "\n\t" for c in text) or source.sensitive(text):
            raise DataError("Proposed text must be plain text without secrets, contact details or chat text.")
        edited = replace(finding, content=text)
    result = routes.recommend(edited, context, correction)
    if edited is not finding and not assessment.editable(result):
        raise DataError(f"Edit a {result.kind} in the findings file.")
    # A saved choice is matched against the recommendation without its correction.
    return Change(edited, finding, choice, correction, rationale, routes.inputs(routes.recommend(edited, context)))


def _saved_form(change: Change) -> dict:
    return dict(inputs=change.inputs, choice=change.choice, correction=change.correction, rationale=change.rationale)


def evaluate(rows: dict[str, dict], gathered: classify.Gathered,
             saved: dict) -> tuple[dict[str, Change], dict[str, str], list[str], dict]:
    """The changes to save, the refused choices with reasons, the unchanged IDs, and every judged result."""
    context, _, findings, proposals, _ = gathered
    by_key = {finding.key: finding for finding in findings}
    changes, refused, unchanged = {}, {}, []
    for key, row in rows.items():
        if key not in by_key:
            refused[key] = "Unknown finding."
            continue
        try:
            change = check(row, by_key[key], classify.own_context(context, proposals, key))
        except DataError as error:
            refused[key] = str(error)
            continue
        previous = saved.get(classify._identity(change.finding), {})
        if not change.edited and all(previous.get(name) == value for name, value in _saved_form(change).items()):
            unchanged.append(key)
        else:
            changes[key] = change
    while True:
        edited = [changes[f.key].finding if f.key in changes else f for f in findings]
        proposed = saved | {classify._identity(c.finding): _saved_form(c) for c in changes.values()}
        results, _ = classify.judge(edited, context, proposed, proposals)
        judged = {r.finding.key: r for r in results}
        # Conflicts depend on the whole set, so an acceptance is checked after every other choice applies.
        stuck = [key for key, change in changes.items()
                 if change.choice == "accept" and judged[key].status in (routes.BLOCKED, routes.DUPLICATE)]
        if not stuck:
            return changes, refused, unchanged, judged
        for key in stuck:
            refused[key] = f"It is {judged[key].status}. Resolve or decline the finding it depends on first."
            del changes[key]


def _edited_document(path: Path, repo: Path, changes: dict[str, Change]) -> bytes:
    """The private findings file with the reviewed text."""
    if path.is_symlink() or path.resolve().is_relative_to(repo.resolve()):
        raise DataError("To save edited text, keep the findings file outside the application checkout.")
    document = read_json_file(path, max_bytes=classify.MAX_INPUT)
    for row in document["findings"]:
        change = changes.get(row["key"])
        if change and change.edited:
            row["content"] = change.finding.content
    raw = pretty_json(document).encode()
    if len(raw) > classify.MAX_INPUT:
        raise DataError("The findings file would be too large. Shorten the edited text.")
    return raw


class Revision(NamedTuple):
    """One exported private proposal that saving a choice would also change."""

    values: dict[str, str]
    identifier: str
    approved: bool


def _revisions(store: Path | None, app: str, changes: dict[str, Change], judged: dict) -> dict[str, Revision]:
    found = {}
    for key, change in changes.items():
        values = dict(resource_kind=change.correction.get("kind"), owner=change.correction.get("owner"),
                      destination=change.correction.get("destination")
                      or (judged[key].destination if {"kind", "layer"} & change.correction.keys() else None),
                      content=change.finding.content if change.edited else None)
        values = {name: value for name, value in values.items() if value}
        if planned := proposal_review.planned_revision(store, app, key, values):
            found[key] = Revision(values, *planned)
    return found


def _show(changes: dict[str, Change], refused: dict[str, str], unchanged: list[str], judged: dict,
          gathered: classify.Gathered, saved: dict, revisions: dict[str, Revision]) -> None:
    current, _ = classify.judge(gathered.findings, gathered.context, saved, gathered.proposals)
    earlier = {result.finding.key: result for result in current}
    for key, change in changes.items():
        result, before = judged[key], earlier[key]
        previous = saved.get(classify._identity(change.before), {}).get("choice", "none")
        print(f"\nFinding {key} · {change.finding.title} · {result.status}")
        print(f"  Choice · {previous} → {change.choice}")
        for label, old, new in (("Type", before.kind, result.kind), ("Layer", before.layer, result.layer),
                                ("Owner", before.owner, result.owner),
                                ("Destination", before.destination, result.destination)):
            print(f"  {label} · {old} → {new}" if old != new else f"  {label} · {new}")
        print(f"  Rationale · {change.rationale}")
        if revision := revisions.get(key):
            print(f"  Private proposal · {revision.identifier} will change and need validation and review again."
                  + (" Its earlier approval will be removed." if revision.approved else ""))
        if change.edited:
            print("  Proposed text")
            print(layerauthor._diff(key, change.before.content.rstrip("\n") + "\n", change.finding.content.rstrip("\n") + "\n"), end="")
    for key, reason in refused.items():
        print(f"\nRefused {key} · {reason}")
    if unchanged:
        print(f"\nAlready saved · {', '.join(unchanged)}")


def run(repo: Path, args: argparse.Namespace) -> int:
    gathered = classify.gather(repo, args)
    rows = decisions(args.review, gathered.context.app)
    folder = classify.choices_folder(repo, create=args.confirm is not None)
    if args.confirm is None:
        return _apply(repo, args, gathered, rows, folder)  # A preview creates no storage.
    with bootstrap.scan_lock(folder) as locked:
        if not locked:
            raise DataError("Another private Bootstrap command is active. Try again when it finishes.")
        return _apply(repo, args, gathered, rows, folder)


def _apply(repo: Path, args: argparse.Namespace, gathered: classify.Gathered, rows: dict, folder: Path) -> int:
    saved = classify._saved(folder)
    changes, refused, unchanged, judged = evaluate(rows, gathered, saved)
    document = None
    if any(change.edited for change in changes.values()):
        document = _edited_document(args.findings, repo, changes)
    revisions = _revisions(args.store, gathered.context.app, changes, judged)
    print(f"Review of {len(rows)} exported choices for {gathered.context.app}")
    _show(changes, refused, unchanged, judged, gathered, saved, revisions)
    code = EXIT_ERROR if refused else EXIT_OK
    if not changes:
        print("\nNothing to save.")
        return code
    token = routes.digest([
        sorted((key, _saved_form(c), c.finding.content) for key, c in changes.items()), sorted(refused), saved,
        args.findings.read_bytes().hex() if document else None, sorted(revisions.items())])
    if args.confirm is None:
        if document:
            print(f"\nThe edited text would also replace the text in {args.findings.name}.")
        if revisions:
            print(f"\nSaving also changes private proposals: {len(revisions)}. "
                  f"Approvals removed: {sum(r.approved for r in revisions.values())}.")
        print(f"\nPreview only. Nothing was saved. To save {len(changes)}, repeat with --confirm {token}")
        return code
    if args.confirm != token:
        raise DataError("The preview changed or the digest is wrong. Preview again. Nothing was saved.")
    if document:
        proposal_review.save(args.findings, parse_json(document.decode()))
    now = utc_now()
    saved = saved | {classify._identity(c.finding): dict(_saved_form(c), at=now) for c in changes.values()}
    bootstrap.save(folder / classify.FILE, dict(choices=saved))
    print(f"\nSaved {len(changes)} choices privately. No guidance, repository or permission changed.")
    _follow_up(args, gathered.context.app, changes, judged, revisions)
    return code


def _follow_up(args: argparse.Namespace, app: str, changes: dict[str, Change], judged: dict,
               revisions: dict[str, Revision]) -> None:
    for key, revision in revisions.items():
        if outcome := proposal_review.revise(args.store, app, key, revision.values):
            print(f"Updated private proposal {outcome[0]}. It needs validation and review again."
                  + (" The earlier approval no longer applies." if outcome[1] else ""))
    project = [key for key, change in changes.items()
               if change.choice == "accept" and judged[key].layer == routes.PROJECT
               and judged[key].action != routes.REUSE and not assessment.is_scanned(change.finding)]
    if project and args.findings:
        print("To preview the Project files and lock difference, run tug layer project --findings FILE "
              + " ".join(f"--select {key}" for key in project) + " --preview")
