"""Knowledge capture: notes the agent proposes for what it had to discover.

The agent writes each proposed note as a draft in the app repo, under
`.tugboat/capture/knowledge/`. Git does not see that folder. The developer
accepts, edits, or drops each draft. The accepted ones go to the team repo
in one pull request, and a person merges it.

A dropped draft is remembered by its paths and text, even after a title change.
A draft that says something else is a new proposal.

Nothing here runs by itself. The developer asks for a capture, so coding
steps are not interrupted.
"""

from __future__ import annotations

import hashlib
import os
import re
from datetime import date
from pathlib import Path
from typing import Any, NamedTuple

from tugboat import apprepo, formats, frontmatter, globmatch, knowledge, note_conflicts, note_evidence, paths, teamcopy, teampr
from tugboat.address import TeamRepoAddress
from tugboat.errors import DataError, TugError
from tugboat.strict_json import canonical_json, pretty_json, read_json_file
from tugboat.validate import require_text

FOLDER = "capture"
STATE_FILE = "capture.json"
STATE_SCHEMA = "tug.capture/1"
NOTES = "knowledge"
DRAFTS = f"{apprepo.LOCAL_FOLDER}/{FOLDER}/{NOTES}"
MAX_DRAFT_BYTES = 512 * 1024
MAX_DRAFTS = 50
MAX_DROPPED = 500  # dropped proposals remembered for one repo. The oldest go first.
MAX_DROPPED_SHOWN = 20
_NAME_PART = re.compile(r"^[a-z0-9][a-z0-9._-]{0,79}$")

NEW, ACCEPTED, CHANGED, DROPPED, SAME, INVALID = "new", "accepted", "changed", "dropped", "same", "invalid"


class Draft(NamedTuple):
    name: str  # the note's path under knowledge/, such as auth/token-refresh.md
    status: str
    title: str | None  # None when the draft is not valid
    paths: tuple[str, ...]
    fingerprint: str | None
    replaces: bool  # the team repo has a note at this path, with other content
    problem: str | None  # why the draft is not valid
    review: tuple[str, ...] = ()
    content: str | None = None
    conflicts: tuple[str, ...] = ()
    declined: tuple[str, ...] = ()

    @property
    def approval(self) -> str | None:
        if not self.conflicts:
            return self.fingerprint
        return hashlib.sha256(canonical_json([self.fingerprint, list(self.conflicts)]).encode()).hexdigest()

    @property
    def team_path(self) -> str:
        return f"{NOTES}/{self.name}"

    @property
    def file(self) -> str:
        return f"{DRAFTS}/{self.name}"


class Outcome(NamedTuple):
    proposal: teampr.Proposal
    notes: tuple[Draft, ...]  # what went into the pull request
    left: tuple[Draft, ...]  # drafts kept for a later proposal or decision


def today() -> date:
    return date.today()


def drafts_folder(repo: Path) -> Path:
    return apprepo.local_folder(repo) / FOLDER / NOTES


def _digest(title: str, paths: list[str] | tuple[str, ...], body: str) -> str:
    parts = [" ".join(title.split()), "\n".join(sorted(paths)), " ".join(body.split())]
    return hashlib.sha256("\n\0".join(parts).encode("utf-8")).hexdigest()


def fingerprint(note: dict[str, Any]) -> str:
    """Acceptance includes the title. Duplicate detection omits it."""
    return _digest(note["title"], note["paths"], note["text"])


def _declined(note: dict, content: str, dropped: list[dict]) -> tuple[str, ...]:
    matches = []
    for entry in dropped:
        if "content" in entry:
            same = entry["content"] == content
        else:
            # Older versions included the title. Replay that digest with the saved title.
            if isinstance(entry.get("paths"), list) and sorted(note["paths"]) != sorted(map(str, entry["paths"])):
                continue
            same = entry["fingerprint"] == _digest(entry["title"], note["paths"], note["text"])
        if same:
            matches.append(entry["fingerprint"])
    return tuple(matches)


# ------------------------------------------------------------------- state


def _read_state(repo: Path) -> dict[str, Any]:
    empty: dict[str, Any] = {"schema": STATE_SCHEMA, "accepted": {}, "dropped": []}
    file = apprepo.local_folder(repo) / STATE_FILE
    if not file.is_file() or file.is_symlink():
        return empty
    try:
        data = read_json_file(file)
    except DataError:
        return empty
    if not isinstance(data, dict) or data.get("schema") != STATE_SCHEMA:
        return empty
    accepted = data.get("accepted")
    dropped = data.get("dropped")
    evidence = data.get("evidence")
    if isinstance(accepted, dict):
        empty["accepted"] = {name: mark for name, mark in accepted.items() if isinstance(name, str) and isinstance(mark, str)}
    if isinstance(dropped, list):
        empty["dropped"] = [
            entry
            for entry in dropped
            if isinstance(entry, dict) and isinstance(entry.get("fingerprint"), str) and isinstance(entry.get("title"), str)
        ]
    if isinstance(evidence, dict):
        saved = {}
        for name, entry in evidence.items():
            try:
                saved[note_evidence.note_name(name)] = note_evidence.validate_entry(entry)
            except DataError:
                continue
        if saved:
            empty["evidence"] = saved
    return empty


def _write_state(repo: Path, state: dict[str, Any]) -> None:
    folder = apprepo.local_folder(repo)
    folder.mkdir(exist_ok=True)
    state["dropped"] = state["dropped"][-MAX_DROPPED:]
    (folder / STATE_FILE).write_text(pretty_json(state), encoding="utf-8")


def dropped_before(repo: Path) -> list[dict[str, Any]]:
    """The proposals dropped in this repo on this machine, newest last."""
    return _read_state(repo)["dropped"]


# ------------------------------------------------------------------ drafts


def _name_problem(name: str) -> str | None:
    parts = name.split("/")
    if not name.endswith(".md") or parts[-1] == "README.md":
        return "a note is a .md file, and not a README.md"
    if len(parts) > 4:
        return "a note can be at most three folders deep"
    if not all(_NAME_PART.fullmatch(part) for part in parts):
        return "a note's folders and file name use small letters, digits, dots, and hyphens, such as auth/token-refresh.md"
    return None


def _read(file: Path, github: str | None) -> dict[str, Any]:
    with file.open("rb") as handle:
        raw = handle.read(MAX_DRAFT_BYTES + 1)
    if len(raw) > MAX_DRAFT_BYTES:
        raise DataError(f"is larger than {MAX_DRAFT_BYTES // 1024} KB")
    return _parse_draft(raw, github)


def _parse_draft(raw: bytes, github: str | None) -> dict[str, Any]:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise DataError("is not valid UTF-8") from error
    note = formats.validate_note(*frontmatter.parse(text))
    if github is None or note["repo"].lower() != github.lower():
        raise DataError(f"is about the repo {note['repo']}. A note captured here is about {github or 'this repo, which has no GitHub remote'}.")
    if note["last_verified"] > today().isoformat():
        raise DataError(f"has last_verified {note['last_verified']}, which is after today")
    return note


def scan(repo: Path, github: str | None) -> list[Draft]:
    """Every draft in the repo's capture folder, with where it stands."""
    folder = drafts_folder(repo)
    state = _read_state(repo)
    copy = teamcopy.copy_path(repo)
    drafts: list[Draft] = []
    if not folder.is_dir() or folder.is_symlink():
        return drafts
    for current, folders, files in os.walk(folder, followlinks=False):
        folders.sort()
        for file_name in sorted(files):
            file = Path(current) / file_name
            name = file.relative_to(folder).as_posix()
            if file_name.startswith("."):
                continue
            if len(drafts) >= MAX_DRAFTS:
                raise TugError(f"{DRAFTS}/ holds more than {MAX_DRAFTS} drafts. Drop or propose some first.")
            problem = "is a symbolic link" if file.is_symlink() else _name_problem(name)
            note = None
            if problem is None:
                try:
                    note = _read(file, github)
                except OSError as error:
                    problem = f"cannot be read: {error.strerror or error}"
                except DataError as error:
                    problem = str(error)
            if note is None:
                drafts.append(Draft(name, INVALID, None, (), None, False, problem))
                continue
            mark = fingerprint(note)
            approved = copy / NOTES / name
            replaces = False
            status = NEW
            if approved.is_file() and not approved.is_symlink():
                try:
                    original = _read(approved, github)
                except (OSError, DataError):
                    drafts.append(Draft(name, INVALID, None, (), None, False,
                                        "review the existing team note and repository scope before replacing it"))
                    continue
                same = fingerprint(original) == mark
                replaces = not same
                status = SAME if same else NEW
            content = _digest("", note["paths"], note["text"])
            declined = _declined(note, content, state["dropped"])
            drafts.append(Draft(name, status, note["title"], tuple(note["paths"]), mark, replaces, None,
                                content=content, declined=declined))
    return _compare(repo, github, drafts, state) if drafts else []


def _related(draft: Draft, title: str, paths: tuple[str, ...]) -> bool:
    # Hints only. Similar titles and overlapping paths cannot prove equivalence.
    if not draft.title or " ".join(draft.title.casefold().split()) != " ".join(title.casefold().split()):
        return False
    return any(globmatch.matches(a, b) or globmatch.matches(b, a) for a in draft.paths for b in paths)


def _compare(repo: Path, github: str | None, drafts: list[Draft], state: dict) -> list[Draft]:
    approved = knowledge.notes_of(knowledge.load(repo).notes, github)
    targets = {draft.name for draft in drafts if draft.replaces}
    versions = {(knowledge.name_of(n), n.sha256) for n in approved if knowledge.name_of(n) in targets}
    digests = {}
    reports = note_conflicts.active_reports(repo, github, versions)
    conflicts = {name: tuple(sorted(ids)) for (name, _), ids in reports.items()}
    result = []
    for draft in drafts:
        if draft.status in (INVALID, SAME):
            result.append(draft)
            continue
        draft = draft._replace(conflicts=conflicts.get(draft.name, ()))
        was = state["accepted"].get(draft.name)
        if draft.declined:
            draft = draft._replace(status=DROPPED)
        elif was == draft.approval:
            draft = draft._replace(status=ACCEPTED)
        elif was is not None:
            draft = draft._replace(status=CHANGED)
        hints = []
        if draft.conflicts and draft.status != ACCEPTED:
            hints.append("Owner review required. Check `tug notes --conflicts` before accepting this correction.")
            hints.extend(f"Conflict: {key}" for key in draft.conflicts)
        for note in approved:
            name = knowledge.name_of(note)
            if name == draft.name:
                continue
            if name not in digests and sorted(note.paths) == sorted(draft.paths):
                digests[name] = _digest("", note.paths, knowledge.text_of(repo, note))
            identical = digests.get(name) == draft.content
            if identical or _related(draft, note.title, note.paths):
                hints.append(f"Review {name} with {note.owner}. Prefer updating it to adding another note.")
            if identical:
                draft = draft._replace(status=SAME)
        for other in drafts:
            if other.name == draft.name or not other.title or other.declined or other.status == SAME:
                continue
            if draft.content == other.content or _related(draft, other.title, other.paths):
                hints.append(f"Compare the pending draft {other.name} before acceptance.")
        for prior in state["dropped"]:
            paths = prior.get("paths")
            if isinstance(paths, list) and all(isinstance(path, str) for path in paths) and _related(draft, prior["title"], tuple(paths)):
                hints.append("A related note was declined. Check for new evidence before offering a change.")
                break
        result.append(draft._replace(review=tuple(hints)))
    return result


def _clean_name(given: str) -> str:
    name = given.replace("\\", "/")
    for prefix in (f"{DRAFTS}/", f"./{DRAFTS}/", f"{NOTES}/"):
        if name.startswith(prefix):
            name = name[len(prefix) :]
    return name


def _pick(drafts: list[Draft], given: list[str]) -> list[Draft]:
    by_name = {draft.name: draft for draft in drafts}
    picked = []
    for item in given:
        name = _clean_name(item)
        if name not in by_name:
            raise TugError(f"there is no draft named {name} in {DRAFTS}/. `tug capture status` lists the drafts.")
        if by_name[name] not in picked:
            picked.append(by_name[name])
    return picked


def _prune(folder: Path, stop: Path) -> None:
    while folder != stop and folder.is_dir() and not any(folder.iterdir()):
        folder.rmdir()
        folder = folder.parent


def _remove(repo: Path, draft: Draft) -> None:
    file = drafts_folder(repo) / draft.name
    if file.is_file() or file.is_symlink():
        file.unlink()
    _prune(file.parent, apprepo.local_folder(repo))


def accept(repo: Path, github: str | None, names: list[str], *, sources: list[str] | None = None,
           watches: dict | None = None, reviewed_conflicts: list[str] | None = None) -> list[Draft]:
    """The developer accepted these drafts as they are now. A later edit must be accepted again."""
    picked = _pick(scan(repo, github), names)
    for draft in picked:
        if draft.status == INVALID:
            raise TugError(f"{draft.name} is not valid, so it cannot be accepted: {draft.problem}. Nothing was accepted.")
        if draft.status == SAME:
            raise TugError(f"the team repo already has {draft.name} with this content, so there is nothing to accept. Nothing was accepted.")
    state = _read_state(repo)
    evidence = state.get("evidence", {})
    if reviewed_conflicts or any(d.conflicts for d in picked):
        if len(picked) != 1 or set(reviewed_conflicts or []) != set(picked[0].conflicts) or not sources:
            raise TugError("review the conflict with the owner. Accept one correction with --evidence and "
                           "--reviewed-conflict ID for each current report. Nothing was accepted.")
    if watches and any(watches.values()) and not sources:
        raise TugError("add --evidence for the app files that support the watched note")
    if sources:
        if len(picked) != 1:
            raise TugError("accept one draft at a time when recording evidence")
        manifest = note_evidence.load(teamcopy.copy_path(repo))
        if not github or not manifest or not note_evidence.enabled(manifest, github):
            raise TugError("this app needs an approved note evidence policy. Run tug sync to check the team copy")
        draft, = picked
        raw = _reviewed_draft(repo, github, draft)
        evidence[draft.name] = note_evidence.reviewed_snapshot(repo, github, sources, hashlib.sha256(raw).hexdigest(),
                                                             prior=manifest["notes"].get(draft.name), **(watches or {}))
    for draft in picked:
        state["accepted"][draft.name] = draft.approval
        if not sources:
            evidence.pop(draft.name, None)
        # The developer took it after all, so it is no longer a dropped proposal.
        state["dropped"] = [entry for entry in state["dropped"] if entry["fingerprint"] not in draft.declined]
    if evidence:
        state["evidence"] = evidence
    else:
        state.pop("evidence", None)
    _write_state(repo, state)
    return picked


def drop(repo: Path, github: str | None, names: list[str]) -> list[Draft]:
    """The developer does not want these. The drafts are removed and their content is remembered."""
    drafts = scan(repo, github)
    picked = _pick(drafts, names)
    state = _read_state(repo)
    known = {entry["fingerprint"] for entry in state["dropped"]}
    for draft in picked:
        for other in drafts:
            if other.name == draft.name or (draft.content and other.content == draft.content):
                state["accepted"].pop(other.name, None)
                state.get("evidence", {}).pop(other.name, None)
        if draft.fingerprint and not draft.declined and draft.fingerprint not in known:
            state["dropped"].append(
                {"fingerprint": draft.fingerprint, "content": draft.content, "name": draft.name, "title": draft.title, "paths": list(draft.paths), "date": today().isoformat()}
            )
            known.add(draft.fingerprint)
        _remove(repo, draft)
    _write_state(repo, state)
    return picked


def ready_to_propose(drafts: list[Draft], name: str | None) -> list[Draft]:
    candidates = _pick(drafts, [name]) if name is not None else drafts
    for draft in candidates:
        if draft.conflicts and draft.status == CHANGED:
            raise TugError(f"{draft.name} has changed conflict reports. Review with the owner and accept again.")
    if name is not None:
        draft, = candidates
        if draft.status != ACCEPTED:
            raise TugError(f"{draft.name} is not accepted as it is now. Review and accept it before proposing it.")
        return [draft]
    notes = [draft for draft in drafts if draft.status == ACCEPTED]
    if len({draft.content for draft in notes}) != len(notes):
        raise TugError("two accepted drafts have the same content. Select one with --note or remove the duplicate")
    if not notes:
        changed = [draft.name for draft in drafts if draft.status == CHANGED]
        hint = f" {', '.join(changed)} changed after it was accepted: accept it again." if changed else ""
        raise TugError(f"no draft is accepted, so there is nothing to propose.{hint} `tug capture status` lists the drafts.")
    return notes


def _reviewed_draft(repo: Path, github: str | None, draft: Draft) -> bytes:
    try:
        raw = note_evidence.read_file(drafts_folder(repo), draft.name, MAX_DRAFT_BYTES)
    except OSError as error:
        raise DataError(f"{draft.name} could not be read. Review the draft again") from error
    if fingerprint(_parse_draft(raw, github)) != draft.fingerprint:
        raise DataError(f"{draft.name} changed. Review and accept it again")
    return raw


def _with_evidence(repo: Path, address: TeamRepoAddress, github: str | None, changes: dict[str, bytes | None],
                   evidence: dict) -> tuple[str, dict[str, str]]:
    from tugboat import bootstrap_source, note_watches

    state = teamcopy.read_state(repo)
    if not state or state["team_repo"] != address.url:
        raise DataError("run tug sync before proposing reviewed evidence")
    clone = paths.team_repo_clone(address)
    base = state["revision"]
    policy = note_evidence.approved(clone, base, github)
    if policy is None:
        raise DataError("this app needs an approved note evidence policy. Run tug sync to check the team copy")
    manifest, blob = policy
    checkout = note_evidence.Checkout(repo, {p for entry in evidence.values() for p in entry["files"]})
    inputs = note_watches.Review(repo, github, checkout.commit) if github and checkout.commit else None
    rechecks = {note_evidence.FILE: blob}
    for path, raw in changes.items():
        entry = evidence.get(path.removeprefix(f"{NOTES}/"))
        if entry:
            if raw is None or hashlib.sha256(raw).hexdigest() != entry["note_sha256"]:
                raise DataError(f"{path} changed. Review and accept it with evidence again")
            problem = checkout.problem(entry["files"]) or (inputs.problem(entry) if inputs else None)
            if problem:
                raise DataError(f"{path} needs review because {problem}. Review and accept it with evidence again")
        for previous, mode, oid, _ in bootstrap_source.tree(clone, base, path):
            if previous == path and mode == "100644":
                rechecks[path] = oid
    changes[note_evidence.FILE] = note_evidence.updated_manifest(manifest, evidence)
    return base, rechecks


def propose(repo: Path, github: str | None, address: TeamRepoAddress, *, task: str | None = None, name: str | None = None) -> Outcome:
    """Open one team repo pull request with the chosen note or all accepted drafts."""
    drafts = scan(repo, github)
    notes = ready_to_propose(drafts, name)
    label = None
    if task is not None:
        label = require_text(task, "the task", 100)
        if "\n" in label:
            raise TugError("the task must be one line")
    about = github or "this repo"
    if len(notes) == 1:
        title = f"{'Update' if notes[0].replaces else 'Add'} a knowledge note: {notes[0].title}"[:150]
    else:
        title = f"Add {len(notes)} knowledge notes about {about}"
    lines = [f"Knowledge notes about {about}, proposed by an agent for what it had to find out, and accepted by the developer."]
    if label:
        lines.append(f"Task: {label}")
    lines.append("")
    for draft in notes:
        lines.append(f"- {'Changes' if draft.replaces else 'Adds'} `{draft.team_path}`: {draft.title}. Covers {', '.join(f'`{path}`' for path in draft.paths)}.")
    lines += ["", "Check each note against the code before merging."]
    changes: dict[str, bytes | None] = {draft.team_path: _reviewed_draft(repo, github, draft) for draft in notes}
    saved = _read_state(repo).get("evidence", {})
    evidence = {draft.name: saved[draft.name] for draft in notes if draft.name in saved}
    base = rechecks = None
    if evidence:
        base, rechecks = _with_evidence(repo, address, github, changes, evidence)
        lines += ["", "Check the recorded app commit and exact evidence paths for each note with an evidence entry."]
    proposal = teampr.propose(address, title=title, body="\n".join(lines), changes=changes,
                              name=f"notes-{label}" if label else "notes", create_at=base, rechecks=rechecks)
    state = _read_state(repo)
    for draft in notes:
        state["accepted"].pop(draft.name, None)
        state.get("evidence", {}).pop(draft.name, None)
        _remove(repo, draft)
    _write_state(repo, state)
    return Outcome(proposal, tuple(notes), tuple(draft for draft in drafts if draft not in notes))


# ------------------------------------------------------------------ report

_STATUS_WORDS = {
    NEW: "new. Not accepted and not dropped yet",
    ACCEPTED: "accepted. It goes into the next pull request",
    CHANGED: "changed after it was accepted. Accept it again, or drop it",
    DROPPED: "dropped before with the same content. Do not offer it again. Remove the draft",
    SAME: "the team repo already has this note with the same content. Remove the draft",
}


def draft_line(draft: Draft) -> str:
    if draft.status == INVALID:
        return f"- {draft.name}: not valid. {draft.problem}"
    words = _STATUS_WORDS[draft.status]
    replaces = " It changes a note that is in the team repo." if draft.replaces else ""
    return f"- {draft.name}: {words}.{replaces} \"{draft.title}\" (covers {', '.join(draft.paths)})"


def render_status(repo: Path, drafts: list[Draft]) -> str:
    lines = []
    if drafts:
        lines.append(f"Drafts in {DRAFTS}/:")
        for draft in drafts:
            lines.append(draft_line(draft))
            lines.extend(f"  {hint}" for hint in draft.review)
    else:
        lines.append(f"No draft note. A draft is a note file under {DRAFTS}/, such as {DRAFTS}/auth/token-refresh.md.")
    dropped = dropped_before(repo)
    if dropped:
        lines += ["", "Dropped before in this repo. Do not write these again:"]
        for entry in reversed(dropped[-MAX_DROPPED_SHOWN:]):
            listed = entry.get("paths")
            paths = listed if isinstance(listed, list) else []
            lines.append(f"- \"{entry['title']}\" (covers {', '.join(str(path) for path in paths) or 'no path recorded'})")
        if len(dropped) > MAX_DROPPED_SHOWN:
            lines.append(f"- and {len(dropped) - MAX_DROPPED_SHOWN} older ones.")
    return "\n".join(lines)
