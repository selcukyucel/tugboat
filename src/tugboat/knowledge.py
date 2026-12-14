"""The knowledge base: notes about the code, found by the paths they cover.

A note is one Markdown file under `knowledge/` in the team repo. Its header
names an owner, the app repo and the code paths it covers, and the day
someone last checked it against the code.

By default, the instruction file carries an index of paths, titles and
files. With the evidence policy enabled, the file directs the agent to live
lookup. The command `tug notes <path>...` names the notes that cover the
paths of a task.

A note that fails its check is not in the index. That includes a note that
holds a secret pattern or a raw chat transcript.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import NamedTuple

from tugboat import apprepo, formats, frontmatter, globmatch, note_conflicts, note_evidence, teamcopy
from tugboat.errors import DataError

FOLDER = "knowledge"
COPY = f"{apprepo.LOCAL_FOLDER}/{teamcopy.COPY_FOLDER}"
MAX_NOTE_BYTES = 512 * 1024
MAX_LISTED = 30  # notes named in the instruction file. The rest are counted, and `tug notes` finds them.
MAX_PROBLEMS = 3  # notes that were not loaded, named one by one. The rest are counted.
SKIPPED_NAMES = frozenset({"README.md"})
CAPTURE_ADVICE = (
    "Do not stop the work to write a note. When the developer asks to capture what was learned, use the skill `tug-capture-notes`: "
    "it drafts notes for what you had to find out, and the developer accepts, edits, or drops each one."
)


class Note(NamedTuple):
    file: str  # the note's file, relative to the app repo
    title: str
    owner: str
    repo: str  # the app repo the note is about, as owner/name
    paths: tuple[str, ...]
    last_verified: str
    sha256: str


class Knowledge(NamedTuple):
    notes: tuple[Note, ...]  # every note that passed its check, for any repo
    problems: tuple[str, ...]  # notes that were not loaded, and why


class Match(NamedTuple):
    note: Note
    given: tuple[str, ...]  # the asked paths this note covers


def _read(copy: Path, name: str) -> tuple[Note, str]:
    raw = note_evidence.read_file(copy, name, MAX_NOTE_BYTES)
    note = formats.validate_note(*frontmatter.parse(raw.decode("utf-8")))
    return Note(f"{COPY}/{name}", note["title"], note["owner"], note["repo"],
                tuple(note["paths"]), note["last_verified"], hashlib.sha256(raw).hexdigest()), note["text"]


def load(repo: Path, *, hide_problem_paths: bool = False) -> Knowledge:
    """Read every note from the app repo's copy of the team repo."""
    copy = teamcopy.copy_path(repo)
    folder = copy / FOLDER
    notes: list[Note] = []
    failed: list[str] = []
    if folder.is_dir() and not folder.is_symlink():
        for current, folders, files in os.walk(folder, followlinks=False):
            folders.sort()
            for file_name in sorted(files):
                file = Path(current) / file_name
                if not file_name.endswith(".md") or file_name in SKIPPED_NAMES or file.is_symlink():
                    continue
                name = file.relative_to(copy).as_posix()
                try:
                    notes.append(_read(copy, name)[0])
                except (OSError, UnicodeDecodeError, DataError) as error:
                    if hide_problem_paths:
                        failed.append("a knowledge note could not be loaded. Use `tug notes --inspect` for details")
                    else:
                        reason = "is not valid UTF-8" if isinstance(error, UnicodeDecodeError) else str(error)
                        failed.append(f"the note {name} was not loaded: {reason}")
    problems = failed[:MAX_PROBLEMS]
    if len(failed) > MAX_PROBLEMS:
        problems.append(f"{len(failed) - MAX_PROBLEMS} more notes were not loaded. `tug team check` on the team repo names each one")
    return Knowledge(tuple(notes), tuple(problems))


def notes_of(notes: tuple[Note, ...], github: str | None) -> list[Note]:
    """The notes about one app repo, named as owner/name."""
    return [note for note in notes if github and note.repo.lower() == github.lower()]


def evidence_for(repo: Path, github: str | None) -> tuple[dict | None, str | None]:
    """None uses existing note delivery. An empty map still requires verification."""
    try:
        manifest = note_evidence.load(teamcopy.copy_path(repo))
    except DataError as error:
        return {}, str(error)
    if manifest is not None and (github is None or github.lower() in manifest["repos"]):
        return manifest["notes"], None
    return None, None


def name_of(note: Note) -> str:
    return note.file.removeprefix(f"{COPY}/{FOLDER}/")


def criteria_watch_notice(repo: Path, github: str, task: dict, digest: str | None) -> str | None:
    entries, _ = evidence_for(repo, github)
    unverified = {}
    for name, entry in (entries or {}).items():
        watch = entry.get("tracker_inputs", {})
        if watch.get("task") == task and "criteria" in watch and watch["criteria"] != digest:
            unverified[name] = entry["note_sha256"]
    if not unverified:
        return None
    count = sum(unverified.get(name_of(note)) == note.sha256 for note in notes_of(load(repo).notes, github))
    if count:
        return f"Knowledge notes: {count} evidence {'entry needs' if count == 1 else 'entries need'} review for these criteria. Use `tug notes --inspect`."
    return None


def assess(repo: Path, notes: list[Note], evidence: dict) -> dict[Note, str | None]:
    problems: dict[Note, str | None] = {}
    reviewed = {}
    github = notes[0].repo if notes else None
    conflicts = note_conflicts.active(repo, github, {(name_of(note), note.sha256) for note in notes})
    for note in notes:
        entry = evidence.get(name_of(note))
        conflict = conflicts.get((name_of(note), note.sha256))
        if conflict:
            problems[note] = conflict
        elif entry is None or entry["note_sha256"] != note.sha256:
            problems[note] = "unverified note version"
        else:
            reviewed[note] = entry
    if reviewed:
        from tugboat import note_watches

        checkout = note_evidence.Checkout(repo, {path for entry in reviewed.values() for path in entry["files"]})
        inputs = note_watches.Review(repo, github, checkout.commit) if github and checkout.commit else None
        for note, entry in reviewed.items():
            reason = checkout.problem(entry["files"]) or (inputs.problem(entry) if inputs else None)
            problems[note] = f"needs verification because {reason}" if reason else None
    return problems


def text_of(repo: Path, selected: Note) -> str:
    try:
        note, body = _read(teamcopy.copy_path(repo), f"{FOLDER}/{name_of(selected)}")
    except (OSError, UnicodeError, DataError) as error:
        raise DataError("the knowledge note could not be read") from error
    if note.sha256 != selected.sha256:
        raise DataError("the note changed during lookup. Run the command again")
    return body


def _covers(note: Note, path: str, is_folder: bool) -> bool:
    test = globmatch.reaches if is_folder else globmatch.matches
    return any(test(pattern, path) for pattern in note.paths)


def matching(notes: list[Note], paths: list[tuple[str, bool]]) -> list[Match]:
    """The notes that cover at least one of the paths, each note once, in file order.

    Each path comes with a flag: True when it is a folder. A file is covered
    by a note whose pattern matches it. A folder is also covered by a note
    about something inside it, because a task on a folder touches its files.
    """
    found = []
    for note in notes:
        given = tuple(path for path, is_folder in paths if _covers(note, path, is_folder))
        if given:
            found.append(Match(note, given))
    return found


def _paths_words(note: Note) -> str:
    return ", ".join(f"`{path}`" for path in note.paths)


def note_line(match: Match) -> str:
    note = match.note
    return f"- {note.title}: {note.file} (covers {', '.join(match.given)}; owner {note.owner}; last verified {note.last_verified})"


def render(knowledge: Knowledge, github: str | None) -> str:
    """The part of the instruction file that says which notes exist for this repo, and for which paths."""
    lines = ["## Knowledge notes", ""]
    notes = notes_of(knowledge.notes, github)
    if not notes:
        lines += [
            "The team repo has no knowledge note about this repo, so there is none to read. "
            "A note for another repo does not apply here.",
            "",
            CAPTURE_ADVICE,
        ]
        return "\n".join(lines) + "\n"
    count = "1 note" if len(notes) == 1 else f"{len(notes)} notes"
    lines += [
        f"The team repo has {count} about this repo. This is the index: the code paths a note covers, its title, and its file.",
        "",
    ]
    for note in notes[:MAX_LISTED]:
        lines.append(f"- {_paths_words(note)}: {note.title.rstrip('.')}. File: `{note.file}` (last verified {note.last_verified})")
    if len(notes) > MAX_LISTED:
        lines.append(f"- and {len(notes) - MAX_LISTED} more, not listed here. `tug notes <path>` finds them too.")
    lines += [
        "",
        "Before you read or change code for a task, run `tug notes <path>...` with the files or folders of the task. "
        "It names the notes that cover them. Read those notes. Do not read the other notes.",
        "A note says what was true on its last-verified day. When a note and the code disagree, the code is right: "
        "tell the developer that the note is out of date, and name its owner.",
        "",
        CAPTURE_ADVICE,
    ]
    return "\n".join(lines) + "\n"


def render_evidence_policy() -> str:
    return (
        "## Knowledge notes\n\n"
        "Before using a knowledge note, run `tug notes <path>...` for the files or folders of the current task. "
        "Run `tug notes --show <name>` to read a listed note after a fresh evidence check. "
        "Use these commands for notes. Do not read archived note files. "
        "Look up relevant notes again after a code change, sync or fresh tracker read.\n"
        "If you find a contradiction in a committed app file, report it with "
        "`tug notes --report-conflict NOTE FILE --reason TEXT`. Describe the discrepancy in one line. "
        "Tell the developer the report ID and correct any earlier reliance on that note. "
        "If a note conflicts with an adopted rule, tell the developer which note and rule you found.\n\n"
        f"{CAPTURE_ADVICE}\n"
    )
