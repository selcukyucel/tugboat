"""Local HTML development records for Tugboat tasks."""

from datetime import datetime, timezone
from hashlib import sha256
from html import escape
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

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


def _append(directory: Path, stage: str, note: str) -> None:
    note = note.strip()
    if not note or len(note) > 4000:
        raise TugError("give a note between 1 and 4000 characters.")
    at = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    event = {"stage": stage, "note": note, "at": at}
    _write(directory / f"{at.replace(':', '')}-{uuid4().hex}.json", json.dumps(event))


def start(directory: Path, note: str) -> None:
    if not note.strip() or len(note.strip()) > 4000:
        raise TugError("give a note between 1 and 4000 characters.")
    try:
        directory.mkdir(parents=True)
    except FileExistsError as exc:
        raise TugError("this task already has a visual record. Run `tug visual update`.") from exc
    _append(directory, "requested", note)


def update(directory: Path, stage: str, note: str) -> None:
    require_started(directory)
    _append(directory, stage, note)


def require_started(directory: Path) -> None:
    if not directory.is_dir():
        raise TugError("this task has no visual record. Run `tug visual start --note TEXT`.")


def render(directory: Path, state: TaskState, *, stages: set[str] | None = None) -> str:
    require_started(directory)
    events = []
    for path in sorted(directory.glob("*.json"), reverse=True):
        try:
            event = json.loads(path.read_text(encoding="utf-8"))
            if stages is not None and event["stage"] not in stages:
                continue
            stage, at, note = (escape(event[key]) for key in ("stage", "at", "note"))
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise TugError(f"could not read visual record entry {path.name}.") from exc
        events.append(f"<details><summary>{stage.capitalize()} · {at}</summary><p>{note}</p></details>")
    evidence = ""
    if stages is None:
        rows = []
        for result in state.results:
            status = "Stale" if result.stale else result.status.capitalize()
            reason = ", ".join(result.stale)
            rows.append(f"<li>{escape(result.name)} · {escape(status)} {escape(reason)}</li>")
        evidence = "<h2>Recorded checks</h2>" + (
            "<ul>" + "".join(rows) + "</ul>" if rows else "<p>No check results are recorded.</p>"
        )
    title = escape(str((state.story or {}).get("title") or state.task.get("key") or "Task"))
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
{"".join(events) or "<p>No updates match this selection.</p>"}
</main>
</html>
"""


def refresh(repo: Path, state: TaskState) -> Path | None:
    directory = folder(repo, state)
    if not directory.is_dir():
        return None
    page = directory / "index.html"
    _write(page, render(directory, state))
    return page


def current(repo, address, state: TaskState, now) -> TaskState:
    from tugboat import acceptance, paths, taskstate

    return taskstate.compute(
        state.history, state.task, now.repo,
        observed=acceptance.observation(repo, state.task), commit=now.commit,
        team_repo_revision=now.team_repo_revision,
        rules_changed=taskstate.rules_changed_in(paths.team_repo_clone(address), now.platform, state.task["key"]),
        same_content=taskstate.same_content_in(repo), evidence_cutoff=taskstate.cutoff(),
    ) or state
