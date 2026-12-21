"""Local HTML development records for Tugboat tasks."""

from datetime import datetime, timezone
from hashlib import sha256
from html import escape
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

from tugboat import secretscan
from tugboat.errors import TugError
from tugboat.taskstate import TaskState

STAGES = ("requested", "planned", "in-progress", "implemented", "verified", "reviewed", "completed")


def folder(repo: Path, state: TaskState) -> Path:
    identity = json.dumps([state.repo, state.task], sort_keys=True)
    return repo / ".tugboat" / "visual" / sha256(identity.encode()).hexdigest()


def _write(path: Path, content: str) -> None:
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(content)
            file.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def _safe(text: str) -> str:
    if secretscan.find(text) or secretscan.looks_like_transcript(text):
        raise TugError("Remove sensitive data or chat history from the visual entry.")
    return escape(text)


def _append(directory: Path, stage: str, note: str, *, author="Unknown", candidate="Unknown", evidence=()) -> None:
    note = note.strip()
    if not note or len(note) > 4000:
        raise TugError("give a note between 1 and 4000 characters.")
    at = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    event = {"stage": stage, "note": note, "author": author, "candidate": candidate,
             "evidence": sorted(set(evidence))}
    latest = max(directory.glob("*.json"), default=None)
    if latest:
        previous = _read(latest)
        previous.pop("at", None)
        if previous == event:
            return
    event["at"] = at
    _write(directory / f"{at.replace(':', '')}-{uuid4().hex}.json", json.dumps(event))


def _read(path):
    if path.is_symlink():
        raise TugError("A visual entry cannot be a symbolic link.")
    try:
        event = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(event, dict) or event.get("stage") not in STAGES:
            raise ValueError
        return event
    except ValueError as exc:
        raise TugError(f"Invalid visual record entry {path.name}.") from exc


def start(directory: Path, note: str, **metadata) -> None:
    _safe(note)
    if not note.strip() or len(note.strip()) > 4000:
        raise TugError("give a note between 1 and 4000 characters.")
    try:
        directory.mkdir(parents=True)
    except FileExistsError as exc:
        raise TugError("this task already has a visual record. Run `tug visual update`.") from exc
    _append(directory, "requested", note, **metadata)


def update(directory: Path, stage: str, note: str, **metadata) -> None:
    require_started(directory)
    _safe(note)
    _append(directory, stage, note, **metadata)


def require_started(directory: Path) -> None:
    if directory.is_symlink() or not directory.is_dir():
        raise TugError("this task has no visual record. Run `tug visual start --note TEXT`.")


def render(directory: Path, state: TaskState, *, stages: set[str] | None = None, view=None) -> str:
    require_started(directory)
    events = []
    seen = set()
    for path in sorted(directory.glob("*.json"), reverse=True):
        try:
            event = _read(path)
            if stages is not None and event["stage"] not in stages:
                continue
            identity = json.dumps(event, sort_keys=True)
            if identity in seen:
                continue
            seen.add(identity)
            stage, at, note = (_safe(event[key]) for key in ("stage", "at", "note"))
            author = _safe(event.get("author", "Unknown"))
            candidate = _safe(event.get("candidate", "Unknown"))
            links = ", ".join(_safe(value) for value in event.get("evidence", []))
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise TugError(f"could not read visual record entry {path.name}.") from exc
        label = "Reported human review" if stage == "reviewed" else "Reported progress"
        evidence_ids = f"<p>Evidence IDs · {links}</p>" if links else ""
        events.append(f"<details><summary>{label} · {stage} · {at}</summary>"
                      f"<p>{author} · Candidate {candidate}</p><p>{note}</p>{evidence_ids}</details>")
    evidence = ""
    if stages is None:
        rows = []
        results = state.results
        if view:
            results = [*(view.reports["checks"] or []), view.reports["analysis"], view.reports["acceptance"]]
            rows.append(f"<li>Candidate · {escape(view.commit)}</li>")
            rows.append(f"<li>Independent verification · {escape(view.verification or 'unavailable')}</li>")
            if "acceptance" not in view.missing:
                from tugboat import records

                verification = view.verification_by_id
                rows.extend(f"<li>{escape(item['text'])} · {records.qa_status(item, verification)}</li>" for item in view.criteria)
        for result in results:
            if result is None:
                continue
            status = "Stale" if result.stale else result.status.capitalize()
            reason = ", ".join(result.stale)
            label = "Author assessment" if result.name == "acceptance" else result.name
            rows.append(f"<li>{escape(label)} · {escape(status)} {escape(reason)}</li>")
        evidence = "<h2>Observed verification</h2>" + (
            "<ul>" + "".join(rows) + "</ul>" if rows else "<p>No check results are recorded.</p>"
        )
    title = escape(str((state.story or {}).get("title") or state.task.get("key") or "Task"))
    if stages is not None:
        title = "Selected development notes"
    generated = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return f"""<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} · Development record</title>
<style>
body {{font: 1rem/1.6 system-ui, sans-serif; max-width: 48rem; margin: 2rem auto; padding: 0 1rem}}
details {{border-block-start: 1px solid #888; padding: .75rem 0}}
summary {{cursor: pointer}}
p, summary, li {{white-space: pre-wrap; overflow-wrap: anywhere}}
</style>
<main>
<h1>{title}</h1>
<p>Development record generated {generated}.</p>
{evidence}
<h2>Updates</h2>
<p>Notes cannot verify work, grant approval or mark a task complete.</p>
{"".join(events) or "<p>No updates match this selection.</p>"}
</main>
</html>
"""


def refresh(repo: Path, view) -> Path | None:
    state = view.state
    directory = folder(repo, state)
    if directory.is_symlink() or not directory.is_dir():
        return None
    page = directory / "index.html"
    _write(page, render(directory, state, view=view))
    return page
