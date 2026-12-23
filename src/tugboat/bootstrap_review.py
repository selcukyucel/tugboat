"""Turn selected local evidence into scoped notes. Team approval stays in GitHub."""

from __future__ import annotations

import argparse
import hashlib
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from tugboat import formats, frontmatter, note_evidence, note_watches, prompts, teampr
from tugboat import bootstrap_coordination as coordination
from tugboat import bootstrap_findings as findings
from tugboat import bootstrap_history as ledger
from tugboat import bootstrap_model as model
from tugboat import bootstrap_source as source
from tugboat.errors import DataError
from tugboat.strict_json import pretty_json

OPTIONS = [
    ("ready", "Verify for a team proposal"),
    ("edit", "Write a replacement summary and verify it"),
    ("reject", "Reject locally"),
    ("defer", "Defer for later"),
    ("quit", "Stop here"),
]


@dataclass(frozen=True)
class Candidate:
    key: str
    path: str
    title: str
    summary: str
    evidence: str
    fingerprint: str
    warning: str
    blocked: str
    existing: dict | None = None

    @property
    def destination(self) -> str:
        return f"knowledge/bootstrap/{self.key}.md"

    def render(self, plan: dict, choice: dict, *, replace_previous: bool = False) -> str:
        owner = choice["owner"]
        if not model.wording(owner) or len(owner) > 100 or "](" in owner:
            raise DataError("Use a plain owner name or account of at most 100 characters.")
        summary = choice.get("edit") or self.summary
        if choice.get("edit"):
            check_edit(summary)
        fields = dict(title=self.title, owner=owner, repo=plan["app"], paths=[self.path],
                      last_verified=choice["verified"])
        body = f"{summary}\n\n{self.evidence}\n\nSource commit " + plan["commit"] + "."
        if self.existing:
            if owner != self.existing["owner"]:
                raise DataError("Update note ownership separately.")
            if not replace_previous:
                body = self.existing["text"] + f"\n\n## Reassessment on {choice['verified']}\n\n" + body
        formats.validate_note(fields, body)
        return frontmatter.render(fields, body)


def check_edit(text: str) -> None:
    if not model.wording(text) or "](" in text:
        raise DataError("Use up to 240 characters of plain text without code, links or sensitive details.")


def direction(group: dict, answer: dict) -> tuple[str, str]:
    """A private answer can resolve a question locally. It cannot authorise a team preference."""
    category = group["category"]
    if category in ("conflicting guidance", "incomplete guidance", "review scope"):
        return "", "Resolve the team guidance or its scope first."
    if not group["mixed"]:
        return "Check the caller and test this behaviour before changing it.", ""
    target = group["target"]
    if category == "new work":
        advice = f"The cited guidance prefers {target} for new work in scope."
    elif category == "migration":
        advice = f"The cited guidance describes migration to {target}. Check the conversion scope."
    elif category == "experiment":
        advice = "Check the pilot scope before selecting an approach for new work."
    elif category == "coexistence":
        advice = "Both approaches have support. Check the conditions for each use."
    elif answer.get("choice", "unknown") == "unknown":
        return "", "Use tug bootstrap clarify for this run before review."
    else:
        advice = "Confirm the approach for new work separately. No team preference follows from this observation."
    return (advice + " Preserve existing behaviour during maintenance. Check the agreed trigger before conversion. "
            "Test both entry points where the approaches meet."), ""


def candidates(plan: dict, run: dict, files: list[dict], history: dict, guide: dict) -> Iterator[Candidate]:
    # Split by exact file, but keep overlapping variants and the full decision context together.
    groups = {(path, g["case"].casefold()): g for g in findings.groups(files, history, guide) for path in g["paths"]}
    for file in files:
        path = file["path"]
        buckets = defaultdict(list)
        for row in file["rows"]:
            title = row["case"] if "variant" in row else row["title"]
            buckets["variant" in row, title.casefold()].append(row)
        for (variant, name), rows in buckets.items():
            row = rows[0]
            key = source.digest([plan["app"], path, variant, name])[:16]
            title = row["case"] if variant else row["title"]
            comparison = findings.compare(guide, path, title)
            blocked = ""
            evidence = []
            answer = {}
            if variant:
                group = groups[path, name]
                answer = run["answers"].get(group["key"], {})
                summary, blocked = direction(group, answer)
                if group["refs"]:
                    evidence.append("Applicable guidance · " + ", ".join(group["refs"]))
                if group["mixed"]:
                    comparison += " · " + group["category"]
                    if answer and answer["choice"] != "unknown":
                        comparison += f" · private answer {answer['choice']} {answer.get('target', '')} {answer['scope']}"
            else:
                summary = (f"Observation · {row['observation']}\n\nInterpretation · {row['interpretation']}\n\n"
                           f"Possible risk · {row['risk']}\n\nSafer action · {row['action']}\n\nCheck · {row['check']}")
            if any(r.get("model") for r in rows):
                comparison += " · local model suggestion"
            existing = guide.get("bootstrap_notes", {}).get(f"knowledge/bootstrap/{key}.md")
            if existing:
                if existing["paths"] != [path] or existing["title"] != title:
                    blocked = "The team changed the note title or scope. Review it separately."
                elif any(not c.isprintable() and c not in "\n\t" for c in existing["text"]):
                    blocked = "Review the existing text separately."
            elif comparison.startswith("possible duplicate") and not blocked:
                blocked = "Compare the existing team note. This proposal cannot replace it."
            if any(not model.wording(value) or "](" in value for r in rows for value in r.values()
                   if isinstance(value, str)):
                blocked = "Review the source wording privately. It cannot be shared as a team note."
            if len(path) > 300 or path != path.strip() or any(x in path for x in "[]`") or len(title) > 150:
                blocked = "The title or path cannot be safely rendered as a team note."
            for item in rows:
                first = item["line"]
                last = item.get("end", first)
                marker = item.get("variant", title)
                tag = source.digest([file["blob"], path, first, last])[:12]
                evidence.append(f"- {marker} · `{path}` L{first}-{last} · {tag}")
            citations = "\n".join(evidence)
            if len(summary) + len(citations) > 19_800:
                blocked = "The evidence exceeds the team note size limit."
            inputs = [run["id"], plan["id"], key, rows, summary, citations, answer]
            if existing:
                inputs.append(existing["blob"])
            yield Candidate(key, path, title, summary, citations, source.digest(inputs), comparison, blocked, existing)


def verify_sources(repo: Path, plan: dict, files: list[dict]) -> None:
    from tugboat.bootstrap_refresh import verify_dependencies

    head = source.revision(repo, "HEAD")
    verify_dependencies(repo, plan, revision=head)
    if plan.get("window") and ledger.window(repo, plan) != plan["window"]:
        raise DataError("History changed since the scan. Plan again.")
    items, excluded = source.inventory(repo, plan["commit"], plan["scope"])
    if (source.digest([items, excluded]) != plan["tree"] or len(items) != len(files)
            or (head != plan["commit"] and source.inventory(repo, head, plan["scope"])[0] != items)):
        raise DataError("The source snapshot changed. Plan a new run.")
    for file, item in zip(files, items):
        if any(file[k] != v for k, v in item.items()):
            raise DataError("A packet does not match the pinned snapshot.")
        if file["rows"]:
            text, reason = source.source(repo, file["blob"])
            size = len(text.splitlines())
            if reason or file["reason"] or any(not 1 <= r["line"] <= r.get("end", r["line"]) <= size for r in file["rows"]):
                raise DataError("Cannot verify the cited source lines. Plan a new run.")


def decide(note: Candidate, previous: dict, plan: dict, ctx: dict, *, replace_previous: bool) -> dict | None:
    if note.existing:
        print(f"Previous guidance · verified {note.existing['last_verified']} by {note.existing['owner']}")
        print(note.existing["text"])
        if replace_previous:
            print("The verified text will replace this version. Git preserves the previous text for review.")
        else:
            print("A new dated section will follow the previous text. Check for conflicts before verifying.")
    print(previous.get("edit") or note.summary)
    print(note.evidence)
    action = prompts.one("What should happen to this finding?", OPTIONS, default="defer")
    if action == "quit":
        return None
    choice = dict(fingerprint=note.fingerprint, state=action)
    if action in ("reject", "defer"):
        return choice
    if action == "edit":
        choice["edit"] = prompts.text("Replacement summary", default=previous.get("edit"), check=check_edit)
    elif previous.get("edit"):
        choice["edit"] = previous["edit"]
    choice.update(owner=note.existing["owner"] if note.existing else
                  prompts.text("Agreed note owner", default=previous.get("owner") or ctx["account"]),
                  verified=date.today().isoformat())
    content = note.render(plan, choice, replace_previous=replace_previous)
    print(content)
    if prompts.confirm("Did you verify this note, its scope and the cited lines today with the agreed owner?"):
        choice.update(state="ready", digest=source.digest(content))
    else:
        choice = dict(state="defer", fingerprint=note.fingerprint)
    return choice


def status(ctx: dict, run: dict) -> None:
    choices = run.get("reviews", {})
    if choices:
        print("  Local review · " + ", ".join(f"{n} {s}" for s, n in Counter(c["state"] for c in choices.values()).items()))
    for proposal in run.get("proposals", []):
        print(f"  Submitted · {proposal['link']}")
        for key in proposal["keys"]:
            path = f"knowledge/bootstrap/{key}.md"
            result = "absent from fetched main"
            for name, mode, blob, size in source.tree(ctx["clone"], ctx["revision"], path):
                if name == path:
                    result = "different on fetched main"
                    if mode == "100644" and size <= teampr.MAX_FILE_BYTES:
                        data = source.read(ctx["clone"], "cat-file", "blob", blob)
                        if source.digest(data.decode("utf-8", "replace")) == choices[key]["digest"]:
                            result = "matches fetched main"
            print(f"    {key} · {result}")


def process(repo: Path, ctx: dict, plan: dict, run: dict, files: list[dict], history: dict,
            args: argparse.Namespace, save: Callable[[], None]) -> None:
    guide = source.guidance(ctx)
    if guide["problems"]:
        raise DataError("Resolve team guidance errors before review.")
    verify_sources(repo, plan, files)
    policy = note_evidence.approved(ctx["clone"], plan["revision"], ctx["app"])
    choices = run.setdefault("reviews", {})
    requested = set(args.finding or [])
    notes = [n for n in candidates(plan, run, files, history, guide) if not requested or n.key in requested]
    if requested - {n.key for n in notes}:
        raise DataError("Unknown finding. Check tug bootstrap review with --list.")
    baseline_only = args.action == "propose" and args.baseline_only
    if baseline_only and requested:
        raise DataError("Select notes or --baseline-only separately.")
    if not notes and not baseline_only:
        print("No findings to review.")
        print(f"To request review of the scan alone, run tug bootstrap propose {run['id']} --baseline-only.")
        return
    print(f"App {ctx['app']} · commit {plan['commit']} · scope {plan['scope'] or 'whole app'}")
    print(f"Team {ctx['team']} · reviewed revision {plan['revision']}")
    print("Local answers stay private. Use a separate decision review for new team preferences.")
    if args.action == "propose":
        propose(repo, ctx, plan, run, [] if baseline_only else notes, files, bool(requested), save, policy=policy)
        return
    interactive = prompts.interactive() and not args.list
    for note in notes:
        previous = choices.get(note.key, {})
        state = previous.get("state", "unreviewed")
        if state != "submitted" and previous.get("fingerprint") != note.fingerprint:
            previous, state = {}, "unreviewed"
        print(f"Finding {note.key} · {state} · {note.title} · {note.path} · {note.warning}")
        if note.blocked:
            print("  Blocked · " + note.blocked)
        elif note.existing and not requested:
            print(f"  To reassess this note, run tug bootstrap review {run['id']} --finding {note.key}.")
        elif interactive and state != "submitted" and (requested or state in ("defer", "unreviewed")):
            choice = decide(note, previous, plan, ctx, replace_previous=policy is not None)
            if choice is None:
                break
            choices[note.key] = choice
            save()
    print("No team files changed. Only verified notes can go to team review.")
    if interactive:
        print(f"To preview the submission, run tug bootstrap propose {run['id']}.")
    else:
        print(f"Run tug bootstrap review {run['id']} in Terminal to make local choices.")


def propose(repo: Path, ctx: dict, plan: dict, run: dict, notes: list[Candidate], files: list[dict],
            explicit: bool, save: Callable[[], None], *, policy: tuple[dict, str] | None) -> None:
    choices = run["reviews"]
    changes = {}
    keys = []
    evidence = {}
    blobs = {file["path"]: file["blob"] for file in files}
    head = source.revision(repo, "HEAD") if policy else None
    watches = note_watches.Review(repo, ctx["app"], head) if head else None
    baseline = note_watches.Review(repo, ctx["app"], plan["commit"]) if head and plan["commit"] != head else None
    for note in notes:
        choice = choices.get(note.key, {})
        if choice.get("state") != "ready":
            if explicit:
                raise DataError(f"{note.key} is not ready. Check tug bootstrap status and review the selection.")
            continue
        if note.blocked or choice["fingerprint"] != note.fingerprint:
            raise DataError(f"Review {note.key} again. Its evidence or guidance changed.")
        content = note.render(plan, choice, replace_previous=policy is not None)
        if source.digest(content) != choice["digest"]:
            raise DataError(f"Review {note.key} again. Its wording changed.")
        raw = content.encode()
        changes[note.destination] = raw
        if watches and policy:
            name = note.destination.removeprefix("knowledge/")
            entry = watches.snapshot({
                "note_sha256": hashlib.sha256(raw).hexdigest(),
                "commit": plan["commit"],
                "files": {note.path: blobs[note.path]},
            }, prior=policy[0]["notes"].get(name))
            if baseline and entry["dependencies"] != baseline.committed_dependency_digest([note.path]):
                raise DataError("Dependencies changed since the scan. Plan a new run.")
            evidence[name] = entry
        keys.append(note.key)
    if not changes and notes:
        status(ctx, run)
        print("No verified notes awaiting submission.")
        return
    include_history = bool(run.get("events")) and not run.get("proposals")
    if not notes and not include_history:
        raise DataError("Only a new completed scan can propose a baseline. Check tug bootstrap history.")
    maximum = teampr.MAX_FILES - int(include_history) - int(bool(evidence))
    if len(changes) > maximum:
        raise DataError(f"Select up to {maximum} notes with repeated --finding options.")
    count = len(changes)
    title = f"Review {count} bootstrap note{'s' if count != 1 else ''} for {ctx['app']}"
    body = (f"Check the cited lines at {ctx['app']} commit {plan['commit']}. "
            "Review scope, owners, risks, tests and any exceptions against current team decisions. "
            "These notes apply only to their listed files. They establish no policy or migration requirement.")
    if include_history:
        name, data = ledger.proposal(repo, ctx, plan, run, files, keys)
        changes[name] = data
        if not notes:
            title = f"Review the bootstrap baseline for {ctx['app']}"
        body += (f" Review scan {run['id']} against team revision {plan['revision']}. "
                 "Check for newer baselines and changed guidance before merging. Merging accepts the scan for its recorded scope.")
        print("This proposal includes shared scan history. Check the requester, scope, dates and coverage.")
    else:
        print("Notes only. This submission does not create a shared baseline.")
    existing = {note.destination: note.existing["blob"] for note in notes if note.existing and note.key in keys}
    if evidence and policy:
        manifest, blob = policy
        changes[note_evidence.FILE] = note_evidence.updated_manifest(manifest, evidence)
        existing[note_evidence.FILE] = blob
    print(title, body, sep="\n")
    for path, data in changes.items():
        print(path, pretty_json(evidence) if path == note_evidence.FILE else data.decode(), sep="\n")
    if not prompts.interactive():
        raise DataError("Confirm the exact proposal in Terminal. Nothing was sent.")
    if not prompts.confirm(f"Push this proposal to {ctx['team']} and request team review?"):
        print("Nothing was sent.")
        return
    verify_sources(repo, plan, files)
    if evidence:
        current = note_watches.Review(repo, ctx["app"], source.revision(repo, "HEAD"))
        for entry in evidence.values():
            if problem := current.problem(entry):
                raise DataError(f"Review this bootstrap submission again because {problem}.")
    proposal = teampr.propose(ctx["address"], title=title, body=body, changes=changes,
                              name=coordination.proposal_name(plan), create_at=plan["revision"], rechecks=existing)
    print(teampr.render(proposal))
    for key in keys:
        choices[key]["state"] = "submitted"
    run.setdefault("proposals", []).append(dict(keys=keys, commit=proposal.commit, branch=proposal.branch,
                                                link=proposal.pull_request or proposal.open_link))
    save()
    print("After team review and merge, run tug sync to receive the notes.")
