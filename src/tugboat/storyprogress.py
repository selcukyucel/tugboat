"""Local progress for an explicit tracker development request. Never store issue text."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from secrets import token_hex

from tugboat import acceptance, checkrun, formats, paths, storychanges, storyflow, sync, taskreport, teamcopy, trackercheck
from tugboat.errors import DataError
from tugboat.gitrun import git
from tugboat.storyflow import digest
from tugboat.strict_json import canonical_json, read_json_file
from tugboat.validate import require_exact_fields, require_object


def _save(path, state):
    taskreport.save(path, canonical_json(state))


@contextmanager
def _locked(repo, address, key):
    common = git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=repo)
    folder = paths.stories_file(address).with_suffix(".flows")
    path = folder / (digest(common, key) + ".json")
    with sync.hold_lock(path.with_suffix(".lock"), 30) as held:
        if not held:
            raise DataError("Another story operation is active. Retry this request.")
        state = dict(require_object(read_json_file(path), "story progress")) if path.exists() else {}
        yield path, state


def _event(key, state):
    return storyflow.route(state["intent"], key=key, request=state["request"], **state["facts"])


def _check(state, intent, request):
    if not state or state.get("intent") != intent or request not in ("current", state.get("request")):
        raise DataError("No matching story request. Check the key, intent and request ID.")


def _location(repo, checkout, branch, *, worktree=False):
    if not worktree and checkout in ("current", "switch"):
        target = repo.resolve()
    else:
        target = Path(checkout).expanduser().resolve()
    return {"path": str(target), "branch": branch, "switch": not worktree and checkout == "switch"}


def _criteria(profile, story, field):
    source = profile["tracker"].get("criteria_source")
    if not source:
        return None, None
    if source["kind"] != "field":
        return source, story.get("description") if story.get("complete", True) else None
    if field is None:
        return source, None
    field = require_object(field, "criteria field")
    require_exact_fields(field, required=frozenset({"id", "name", "value"}), label="criteria field")
    metadata = trackercheck._fields([{"id": field["id"], "name": field["name"]}])
    if not trackercheck._configured(source, metadata, False)[0]:
        raise DataError("Unverified criteria field ID. Resolve the configured source with tug-criteria-source.")
    return source, field["value"]


def _compare(repo, address, key, state, path, data):
    """Checkpoint each comparison separately. A retry skips completed reads."""
    held = checkrun.held_task(repo, address, key)
    if not held or held[1].branch != state["branch"]:
        raise DataError("The task is no longer active on this branch. Resume it first.")
    profile = formats.validate_profile(read_json_file(teamcopy.copy_path(repo) / "profile.json"))
    if profile["tracker"]["kind"] != held[0].task["tracker"]:
        raise DataError("The current tracker differs from the task.")
    facts = state["facts"]
    # Invalid new evidence must not leave a previous plan eligible for editing.
    facts.pop("compared", None)
    state["unverified"] = True
    if state.pop("running", None):
        state["pending"] = True
    _save(path, state)
    item = require_object(data, "story evidence")
    require_exact_fields(item, required=frozenset({"story", "discussion"}), optional=frozenset({"field"}), label="story evidence")
    story = require_object(item["story"], "story")
    discussion = require_object(item["discussion"], "discussion")
    source, value = _criteria(profile, story, item.get("field"))
    criteria = None
    if value is not None:
        text = value if isinstance(value, str) else canonical_json(require_object(value, "criteria document"))
        criteria, notes = acceptance.tracker_criteria(held[0].task, source, text)
        if notes:
            raise DataError("The criteria location differs from the configured source. Resolve it before continuing.")
    reports = []
    parts = state.setdefault("parts", {})
    for name, raw in (("story", story), ("discussion", discussion), ("criteria", [source, criteria])):
        stamp = digest(raw, facts["policy"])
        if parts.get(name) == stamp:
            continue
        # A lost response after a baseline write must never turn a change into an implicit approval.
        state["running"] = name
        facts.pop("approved", None)
        _save(path, state)
        changed = []
        if name == "story":
            reports.append(storychanges.compare(address, profile, key, story, changes=changed))
        elif name == "discussion":
            reports.append(storychanges.discussion(address, profile, key, discussion, changes=changed))
        elif criteria is None:
            acceptance.unavailable(repo, held[0].task)
            reports.append("Unverified criteria. The last complete comparison is unchanged.")
        else:
            reports.append(acceptance.compare(repo, held[0], criteria, source=source, changes=changed))
        if changed:
            state["pending"] = True
        parts[name] = stamp
        del state["running"]
        _save(path, state)

    unavailable = (criteria is None or not discussion["complete"] or not story.get("complete", True)
                   or any(story.get(name) is None for name in storychanges.FIELDS)
                   or any(link["state"] == "unknown" for link in story["links"]))
    state["unverified"] = unavailable
    facts["evidence"] = digest(parts)
    facts["compared"] = _event(key, state).revision
    facts["scope"] = "unavailable" if unavailable else "unchanged"
    if state.get("pending"):
        facts["scope"] = "changed"
    return reports


def advance(repo, address, key, args, evidence):
    intent = storyflow.ALIASES.get(args.intent, args.intent)
    if not key or intent not in ("start", "resume"):
        raise DataError("Saved requests need a task key and start or resume intent.")
    if args.active or args.compared or args.scope or args.policy:
        raise DataError("Saved requests use task records, local comparisons and the synced policy.")
    policy = teamcopy.read_state(repo)["revision"]
    with _locked(repo, address, key) as (path, state):
        previous = state.get("facts", {})
        if args.request == "new":
            state = {"intent": intent, "request": token_hex(16), "origin": str(repo.resolve()),
                     "facts": {"policy": policy}, "pending": bool(state.get("pending") or state.get("running"))}
        else:
            _check(state, intent, args.request)
        facts = state["facts"]
        if args.request == "current" and any((args.checked, args.readiness, args.decision, args.approved,
                                               args.checkout, args.branch, args.source, evidence is not None)):
            raise DataError("Use the returned request ID to update this request.")
        if args.checkout:
            if intent == "start" and (args.checkout == "switch" or (args.checkout != "current" and not args.branch)):
                raise DataError("For start, use current or give a worktree folder with --branch NAME.")
            if intent == "resume" and args.branch:
                raise DataError("Resume uses the recorded branch.")
            location = _location(repo, args.checkout, args.branch)
            if facts.get("active") and location != state["location"]:
                raise DataError("Resume in the requested checkout before changing location.")
            state["location"] = location
            facts["checkout"] = digest(location)
        elif args.branch:
            raise DataError("Specify --checkout current or a worktree path with --branch.")
        source = digest(args.source) if args.source else facts.get("source", "")
        if policy != facts["policy"] or source != facts.get("source", ""):
            for name in ("checked", "readiness", "decision", "decided", "compared", "approved", "scope"):
                facts.pop(name, None)
            facts.update(policy=policy, source=source)
            # Reuse only verified assessments. A previous developer decision belongs to its old request.
            if (args.request == "new" and intent == "start" and source and source == previous.get("source")
                    and policy == previous.get("policy") and previous.get("readiness") in ("ready", "gap", "blocked")):
                facts.update(checked=_event(key, state).revision, readiness=previous["readiness"])
            _save(path, state)
        if facts.get("active") and str(repo.resolve()) != state["location"]["path"]:
            raise DataError("Continue in the task checkout: " + state["location"]["path"])
        if facts.get("active") and (git("branch", "--show-current", cwd=repo) or None) != state["branch"]:
            raise DataError("The branch changed. Resume in the task checkout.")
        event = _event(key, state)
        reports = []
        if sum(bool(v) for v in (args.readiness, args.decision, args.approved, evidence is not None)) > 1:
            raise DataError("Submit one story event at a time.")
        if args.readiness:
            if event.next_event != "assess" or args.checked != event.revision:
                raise DataError("Stale or unexpected readiness result.")
            facts.update(checked=args.checked, readiness=args.readiness)
        elif args.decision:
            if event.next_event != "decide" or args.decided != event.revision:
                raise DataError("Stale or unexpected gap decision.")
            facts.update(decision=args.decision, decided=args.decided)
        elif evidence is not None:
            if event.next_event not in ("compare", "confirm-scope", "plan"):
                raise DataError("Compare only after start or resume in the task checkout.")
            reports = _compare(repo, address, key, state, path, evidence)
        elif args.approved:
            if event.next_event != "confirm-scope" or args.approved != event.revision:
                raise DataError("The approval does not match the current scope.")
            facts["approved"] = args.approved
            state["pending"] = False
        result = _event(key, state)
        question = digest(result.next_event, result.revision) if result.owner == "developer" else None
        prompt = bool(question and question != state.get("question"))
        state["question"] = question
        _save(path, state)
        return {**asdict(result), "prompt": prompt, "request": state["request"], "location": state.get("location"),
                "reports": reports, "unverified": state.get("unverified", False)}


@contextmanager
def activation(repo, address, key, args):
    """Guard the existing commands with the selected request and actual destination."""
    if not args.request:
        yield
        return
    with _locked(repo, address, key) as (path, state):
        _check(state, args.action, args.request)
        if args.request == "current" or _event(key, state).next_event != args.action:
            raise DataError("This task command is not the next story event.")
        if state["facts"]["policy"] != teamcopy.read_state(repo)["revision"] or state["origin"] != str(repo.resolve()):
            raise DataError("The checkout or policy changed. Refresh the story flow.")
        checkout = args.worktree or ("switch" if getattr(args, "checkout", False) else "current")
        location = _location(repo, checkout, getattr(args, "branch", None), worktree=bool(args.worktree))
        if location != state["location"]:
            raise DataError("The task command differs from the selected checkout or branch.")
        yield
        target = Path(location["path"])
        state["branch"] = git("branch", "--show-current", cwd=target) or None
        state["facts"]["active"] = True
        _save(path, state)
