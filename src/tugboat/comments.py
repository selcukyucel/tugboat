"""Prepare tracker comments locally. Only a trusted host adapter can run a post."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from time import monotonic
from typing import Any, Callable, Protocol

from tugboat import aitools, apprepo, formats, jira, observed, onboarding_progress, secretscan, setup, storyreview, sync, teamcopy
from tugboat.errors import DataError, TugError
from tugboat.strict_json import MAX_BYTES, canonical_json, read_json_file

MANUAL = "Manual posting only. Use tug stories comment-draft with the full story key. Do not try another write route."


@dataclass(frozen=True)
class Capability:
    team: bool
    installed: bool
    enforced: bool
    confirmation: bool
    context: str | None
    started: datetime | None

    def report(self) -> str:
        def status(value: bool) -> str:
            return "yes" if value else "unverified or unavailable"

        return (f"Tracker comments — team approval: {status(self.team)}, hooks installed: {status(self.installed)}, "
                f"session check: {status(self.enforced)}, account-bound confirmation: {status(self.confirmation)}.")


def capability(repo: Path, surface: str, session: str | None, *, prompt: bool = False) -> Capability:
    """A probe or a tracker read alone cannot establish permission to post."""
    from tugboat.doctor import STALE_DAYS

    register = aitools.load(repo)
    team = bool(not register.problem and register.entries and register.entries["agent_tools"] and not register.excludes(surface))
    try:
        installed = setup._configured(repo, surface) == "Hooks configured"
        context = onboarding_progress.evidence(repo, surface) if installed else None
    except (OSError, TugError, ValueError):
        installed, context = False, None
    events = observed.read(repo).get(surface, {})
    attempt, previous = observed.mark(events, "setup_started")
    start, owner = observed.mark(events, "session_start")
    check, caller = observed.mark(events, "command_check")
    now = datetime.now(timezone.utc)
    enforced = bool(
        context and session and session == owner == caller and start and check
        and now - timedelta(days=STALE_DAYS) <= start <= check <= now
        and (not attempt or (start > attempt and session != previous))
        and events["session_start"].get("sync_ok") is True
        and events["session_start"].get("context") == events["command_check"].get("context") == context
    )
    return Capability(team, installed, enforced, surface == observed.CLAUDE and prompt is True, context, start)


@dataclass(frozen=True)
class Draft:
    key: str
    text: str
    adf: str | None  # immutable final JSON, including formatting
    # Rendering ADF can lose whitespace. Retain only the sanitised source in memory.
    source: str | None = field(default=None, repr=False)


def prepare(profile: dict[str, Any], key: str, body: str, *, adf: bool = False) -> Draft:
    key = storyreview.scoped_key(profile, key)
    if (not body.strip() or jira._UNSAFE.search(body) or len(body.encode("utf-8")) > MAX_BYTES
            or secretscan.looks_like_transcript(body)):
        raise DataError("Supply readable comment text without chat transcripts.")
    findings = secretscan.find(body)
    if any(item.kind == "private key" for item in findings):
        raise DataError("Remove the entire private key before preparing a comment.")
    if findings:
        hidden = {item.line for item in findings}
        body = "\n".join("[redacted]" if i in hidden else line for i, line in enumerate(body.splitlines(), 1))
    if not adf:
        return Draft(key, body, None)
    if profile["tracker"]["kind"] != "jira":
        raise DataError("Only Jira accepts ADF comments.")
    document = jira.comment_document(body)
    visible = jira.document_text(document)
    if secretscan.find(visible):
        raise DataError("Remove possible secrets from the converted comment.")
    return Draft(key, visible, canonical_json(document), body)


def _valid(repo: Path, draft: Draft) -> bool:
    """Rebuild from the synced profile. Never silently change a submitted payload."""
    if type(draft) is not Draft or not isinstance(draft.text, str) or not isinstance(draft.key, str):
        return False
    source = draft.text if draft.adf is None else draft.source
    if not isinstance(source, str) or (draft.adf is not None and not isinstance(draft.adf, str)):
        return False
    path = teamcopy.copy_path(repo) / "profile.json"
    try:
        if path.is_symlink() or path.parent.is_symlink() or apprepo.local_folder(repo).is_symlink():
            return False
        profile = formats.validate_profile(read_json_file(path))
        return prepare(profile, draft.key, source, adf=draft.adf is not None) == draft
    except (OSError, TugError):
        return False


@dataclass(frozen=True)
class Post:
    session: str
    account: str
    site: str
    draft: Draft
    action: str = "add-comment"


@dataclass(frozen=True, eq=False)
class Prompt:
    """The trusted UI returns this exact instance only for a fresh affirmative answer."""

    post: Post


class Connection(Protocol):
    """Trusted host methods. current() returns None without verified write access."""

    def current(self) -> Post | None: ...
    def add_comment(self, post: Post) -> bool: ...
    def contains(self, post: Post) -> bool | None:
        """Return False only after verifying absence. Incomplete reads return None."""
        ...


def deliver(repo: Path, surface: str, session: str, draft: Draft, connection: Connection | None = None,
            confirm: Callable[[Prompt], Prompt | None] | None = None) -> str:
    """Ask synchronously through trusted UI. Never accept an approval from CLI or tracker data."""
    outcome = "manual"
    if connection is not None and confirm is not None and _valid(repo, draft):
        state = capability(repo, surface, session, prompt=True)
        if state.team and state.installed and state.enforced and state.confirmation:
            # Serialise the read and write across processes in this checkout.
            outcome = "uncertain"
            lock = apprepo.local_folder(repo) / "comment.lock"
            try:
                if not lock.is_symlink():
                    with sync._lock(lock, wait=0) as held:
                        if held:
                            outcome = _attempt(repo, surface, session, draft, connection, confirm, state)
            except OSError:
                outcome = "uncertain"
    observed.record_hook(repo, surface, "comment_" + outcome, None)
    return outcome


def _attempt(repo: Path, surface: str, session: str, draft: Draft, connection: Connection,
             confirm: Callable[[Prompt], Prompt | None], state: Capability) -> str:
    try:
        request = connection.current()
    except OSError:
        return "manual"
    if (not request or request.session != session or request.action != "add-comment" or request.draft != draft
            or not request.account.strip() or not request.site.strip()):
        return "manual"
    # Read on every attempt, including after a restart or a lost reply.
    # Neither an error nor an incomplete read establishes absence.
    match = connection.contains(request)
    if match is not False:
        return "found" if match is True else "uncertain"
    prompt = Prompt(request)
    expires = monotonic() + observed.FRESH.total_seconds()
    try:
        if confirm(prompt) is not prompt:
            return "denied"
    except OSError:
        return "denied"
    try:
        current = connection.current()
    except OSError:
        return "changed"
    if (current != request or not _valid(repo, draft) or capability(repo, surface, session, prompt=True) != state
            or monotonic() >= expires):
        return "changed"
    try:
        if connection.add_comment(request) is True:
            return "posted"
    except OSError:
        pass
    # A lost reply may follow a successful write. Never issue a second write.
    try:
        if connection.contains(request) is True:
            return "found"
    except OSError:
        pass
    return "uncertain"
