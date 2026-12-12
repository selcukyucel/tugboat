"""Local question commands and summaries for checkpoints and handovers."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tugboat import brief, confirmation, decisionstate, profile, questionstate, reassessment, recordcheck, records, recordstore, recordverify, risks, stories, storyreview, taskstate, teamcopy, waiting
from tugboat.address import TeamRepoAddress
from tugboat.errors import DataError, TugError
from tugboat.taskstart import _base_record


def _write(address: TeamRepoAddress, parent: dict[str, Any], contract: int, event: dict[str, Any]) -> str:
    report = _base_record(records.REPORT, parent["task"], parent["repo"], parent["platform"], parent["author"],
                          parent["machine"], datetime.now(timezone.utc), contract=contract)
    report.update({field: parent[field] for field in ("branch", "commit", "session", "surface", "team_repo_revision")})
    report["schema"] = records.write_schema(records.REPORT, contract, records.QUESTION)
    report["report"] = records.QUESTION
    report["question"] = {"question_id": report["id"], **event}
    return recordcheck.write(address, report).record["question"]["question_id"]


def remember(address: TeamRepoAddress, parent: dict[str, Any], contract: int,
             items: tuple[questionstate.Question, ...] | None = None) -> None:
    """Carry unresolved work forward separately. Never copy an answer as an approval."""
    if items is None:
        items = taskstate.load(address, parent["task"], parent["repo"], commit=parent["commit"]).questions
    for item in items:
        if item.status not in questionstate.CLOSED and item.details:
            _write(address, parent, contract, {**item.details, "action": "summary", "conflict": questionstate._state(item.events, False).status == "conflict"})


def _show(item: questionstate.Question) -> list[str]:
    lines = [f"{item.key} {item.identifier} ({item.status})"]
    if item.details:
        data = item.details
        lines.extend([data["text"], f"Owner: {data['owner']}", f"Scope: {data['scope']}", f"Reason: {data['reason']}",
                      "Repositories: " + ", ".join(data["repos"])])
        if not any(event["question"]["action"] == "open" for event in item.events):
            lines.append("Only a summary remains. The original opening is unavailable.")
    else:
        lines.append("The original question is unavailable. Its answer cannot establish closure.")
    for event in item.events:
        q = event["question"]
        lines.append(f"{event['at']} {event['author']} {q['action']} {event['id']}" +
                     (f" — {q['answer']}" if "answer" in q else ""))
    if reminder := waiting.reminder(item):
        lines.append(reminder)
    lines.extend(item.decision_lines)
    lines.append("A reported answer grants no approval.")
    return lines


def run(repo: Path, address: TeamRepoAddress, args: argparse.Namespace, *, draft: object | None = None) -> str:
    current = profile.load(address, read_only=True).profile
    now = brief.position(repo, address)
    entry = profile.find_repo(current, now.repo) if current and now else None
    if not entry or not current or not now:
        raise TugError("questions require a configured app repository")
    tracker = current["tracker"]["kind"]
    if tracker == "none":
        raise TugError("questions require Jira or GitHub Projects")
    key = storyreview.scoped_key(current, args.key) if args.key else None
    task = {"tracker": tracker, "key": key} if key else None
    checked = recordverify.load(address)
    kept, expired = taskstate.within_window(checked.listing.records)
    gaps = questionstate.gaps(checked)
    partial = checked.listing.cut_short or bool(gaps if not task else recordstore.task_path(task).casefold() in gaps)
    items = questionstate.compute(kept, now.repo, task=task, partial=checked.listing.cut_short, incomplete=gaps)
    export = getattr(args, "proposal", None)
    if args.action not in confirmation.ACTIONS and export is None:
        items = decisionstate.apply(address, items, kept, checked, now.repo, now.commit, repo)
    if not task:
        scoped = []
        for item in items:
            try:
                storyreview.scoped_key(current, item.key)
            except DataError:
                continue
            scoped.append(item)
        items = scoped
    notes = ["Local history only. Other machines must publish before `tug sync` can retrieve their answers."]
    if partial:
        notes.append("Partial history. Some records could not be read or verified. Run `tug sync`.")
    if expired:
        notes.append("Records older than six months were excluded. Missing history cannot establish closure.")
    if questionstate.expiring(items):
        notes.append("Some question history expires within 30 days. Review it before the next handover.")
    if args.action == "list":
        shown = [item for item in items if args.all or item.status not in questionstate.CLOSED]
        lines = [f"{len(shown)} {'question' if len(shown) == 1 else 'questions'} shown for {now.repo}."]
        now_utc = datetime.now(timezone.utc)
        for item in sorted(shown, key=lambda q: waiting.priority(q, now_utc)):
            info = f"{item.details['owner']} — {item.details['text']}" if item.details else "Missing question"
            lines.append(f"{item.key} {item.identifier} ({item.status}) {info}")
            if reminder := waiting.reminder(item, now_utc):
                lines.append("  " + reminder)
        return "\n".join([*lines, *notes])

    assert task is not None
    if args.action == "open":
        saved = stories.load(address)
        found = stories.find(saved, key) if saved and saved.tracker == tracker else None
        if found:
            task = dict(found.task)
        else:
            state = taskstate.compute(kept, task, now.repo)
            if not state or not state.step:
                raise TugError("open a question for a saved story or an existing task. Refresh the story list with `tug-pick-story`.")
        repos = {now.repo.casefold(): entry["github"]}
        for slug in args.repo:
            other = profile.find_repo(current, slug)
            if not other:
                raise TugError("an affected repository is outside this project")
            repos[slug.casefold()] = other["github"]
        event = {"action": "open", "text": args.text, "owner": args.owner, "reason": args.reason,
                 "scope": args.scope, "repos": sorted(repos.values())}
    else:
        selected = next((item for item in items if item.identifier == args.identifier), None)
        if not selected:
            raise TugError("no matching question in the last six months for this story and repository. Run `tug sync` to check shared history.")
        if export is not None:
            from tugboat.strict_json import pretty_json

            review = decisionstate.Review(address, selected, now.repo, now.commit, kept, checked, partial, repo)
            for vote in review.history:
                if vote["id"] == export:
                    return pretty_json(vote["decision"]["proposal"]).rstrip()
            raise TugError("no verified response with that ID in the current repository and team revision")
        if args.action in confirmation.ACTIONS:
            return _decide(repo, address, now, selected, args, draft, kept, checked, partial)
        if args.action == "review":
            from tugboat import decisionpolicy, paths

            inputs = reassessment.Inputs(address, repo, selected.events[0]["task"], now.repo, now.commit, kept, checked,
                                          partial, now.team_repo_revision)
            preview = decisionpolicy.review(paths.team_repo_clone(address), selected, args.decision_type, draft,
                                             partial=partial, inputs=inputs)
            reports = []
            history = selected.decision_lines
            if draft:
                proposal = decisionpolicy.proposal(draft)
                if selected.decided_proposal and selected.decided_proposal != decisionstate.digest(proposal):
                    history = ("Different proposal. The existing decision does not apply to these terms.", *history[1:])
                for i, c in enumerate(proposal["conditions"], 1):
                    if c["repo"] != now.repo.casefold() or "check" not in c:
                        continue
                    for stored in kept:
                        r = stored.record
                        if (stored.path in checked.published and r.get("report") == records.CHECKS and r["task"] == selected.events[0]["task"]
                                and r["repo"].casefold() == c["repo"] and r["commit"] == c["commit"]
                                and r["team_repo_revision"] == now.team_repo_revision):
                            for result in r["checks"]:
                                if result["name"] == c["check"]:
                                    reports.append(f"Condition {i} report {r['id']}: {result['name']} {result['status']} by {r['author']}.")
            return "\n".join([preview, *reports, *history, *notes])
        if args.action == "show":
            return "\n".join([*_show(selected), *notes])
        if selected.status != "open" or not selected.details:
            raise TugError(f"this question is {selected.status}. Review its history before making another decision.")
        task = selected.events[0]["task"]
        event = {"action": "respond", "question_id": selected.identifier, "repos": selected.details["repos"], "answer": args.answer}

    author = now.login or args.login
    if not author or (now.login and args.login and now.login.casefold() != args.login.casefold()):
        raise TugError("use the signing account for this machine, or pass --login ACCOUNT when no signing account is configured")
    if not now.commit or not now.team_repo_revision:
        raise TugError("a question requires an app commit and a synced team revision")
    parent = {**now._asdict(), "task": task, "author": author, "platform": entry["platform"], "session": None, "surface": None}
    identifier = _write(address, parent, teamcopy.contract(repo, address), event)
    message = "Opened question" if args.action == "open" else "Recorded an answer to"
    return (f"{message} {task['key']} {identifier} on this machine. No approval was granted.\n"
            "Use `tug records publish` to share it." + ("\n" + notes[1] if partial else ""))


def _decide(repo: Path, address: TeamRepoAddress, now: brief.Now, selected: questionstate.Question,
            args: argparse.Namespace, draft: object, kept: list[recordstore.Stored], checked: recordverify.Checked, partial: bool) -> str:
    from tugboat import decisionpolicy
    from tugboat.gitrun import git

    if not now.login or not now.commit:
        raise TugError("personal confirmation requires a team signing account and an app commit")
    review = decisionstate.Review(address, selected, now.repo, now.commit, kept, checked, partial, repo)
    if now.team_repo_revision != review.revision:
        raise TugError("the app has an older team revision. Run `tug sync` before deciding")
    proposal = decisionpolicy.proposal(draft)
    if proposal["question_id"] != selected.identifier:
        raise TugError("the proposal names a different question")
    if any(r["decision"]["proposal"]["type"] != proposal["type"] for r in review.history):
        raise TugError("a different decision type is already in use for this question")
    record = _base_record(records.REPORT, review.opening["task"], now.repo, now.platform, now.login, now.machine,
                          datetime.now(timezone.utc), contract=now.contract)
    record.update(schema=records.write_schema(records.REPORT, now.contract, records.DECISION), report=records.DECISION,
                  team_repo_revision=review.revision, branch=now.branch, commit=now.commit, session=None, surface=None)
    event = {"action": args.action, "opening": confirmation.digest(review.opening), "proposal": proposal,
             "role": args.role, "reason": args.reason, "seen": review.seen}
    if args.action == "evidence":
        report = next((r for r in review.checks if r["id"] == args.report), None)
        if not report:
            raise TugError("a matching published check report is required")
        event.update(condition=args.condition, report_id=args.report, check=args.check, report_hash=confirmation.digest(report))
    elif args.action == "delegate":
        event.update(to=args.to)
    elif args.action == "escalate":
        event.update(to=review.policy["roles"].get(args.role, {}).get("escalate_to"))
        if not event["to"]:
            raise TugError("the policy has no escalation route for this role")
    elif args.action == "defer":
        event.update({"until": args.until} if args.until is not None else {"event": args.event})
    elif args.action == "withdraw":
        event.update(response=args.response)
    else:
        event.update(choice=args.choice)
        if getattr(args, "via", None) is not None:
            event.update(via=args.via)
    if "watch" in proposal:
        record["schema"] = records.schema_name(records.REPORT, records.WATCHED_VERSION[now.contract])
        if event.get("choice") in ("approve", "reject"):
            event["basis"] = review.inputs.snapshot(proposal["watch"])
    if "exception" in proposal:
        record["schema"] = records.schema_name(records.REPORT, records.EXCEPTION_VERSION[now.contract])
        if event.get("choice") == "approve":
            event["failure_hash"], finding = risks.evidence(review.inputs, proposal["exception"])
    d = record["decision"] = confirmation.validate(event, record)
    rule = review.authorize(record)
    if args.action in ("delegate", "escalate", "defer") and review.outcome()[0] in ("approved", "rejected", "risk-accepted"):
        raise TugError("this proposal is already decided. Withdraw the prior response before changing its review")
    lines = [f"Team: {address.host}/{address.slug}   Account: {now.login}   Role: {d['role']}",
             f"Story: {selected.key}   Question: {selected.identifier}   Type: {proposal['type']}",
             selected.details["text"], f"Scope: {selected.details['scope']}", f"Team revision: {review.revision}",
             f"Proposal: {proposal['terms']}", f"Reason for proposal: {proposal['reason']}",
             "Proposed repositories: " + ", ".join(proposal["repos"])]
    if "exception" in proposal:
        lines.append(risks.details(proposal["exception"]))
        if "failure_hash" in d:
            lines.append(f"Failure: {finding}. Accepting this risk leaves the result failed. It grants no release approval.")
    for name in proposal.get("watch", []):
        lines.append(f"Watch {name}: {d.get('basis', {}).get(name, 'no approval')}")
    for i, c in enumerate(proposal["conditions"], 1):
        lines.append(f"Condition {i} for {c['repo']} at {c['commit']}: {c['role']} must verify {c['evidence']} "
                     f"({c.get('check', 'reviewer selects the check')}).")
    lines.extend(f"Reported by {r['author']} ({r['id']}): {r['question']['answer']}" for r in review.answers)
    lines.extend(review.notes)
    if args.action == "resolve":
        if set(args.addresses) != review.addresses or len(args.addresses) != len(review.addresses):
            raise TugError("use --addresses ID once for each reported answer, review and previous resolution in this repository")
        review.require_reviews(proposal, rule, review.seen)
        lines.append("Addresses: " + ", ".join(sorted(review.addresses)))
    if args.action == "evidence":
        if not any(r["decision"]["proposal"] == proposal and r["decision"]["choice"] == "approve" for r in review.votes):
            raise TugError("evidence needs a published approval for the exact proposal")
        report = review.check_report(d)
        lines.append(f"Report {report['id']} from {report['author']}: {d['check']} passed. Confirm condition {d['condition']}.")
    lines.extend([f"This action applies only to {now.repo}. Current commit: {now.commit}.",
                  f"Action: {decisionstate.action_text(d)}   Reason: {d['reason']}"])
    confirmation.sign(address, review.clone, record, review.signers, "\n".join(lines))
    if teamcopy.approved_revision(review.clone) != review.revision or git("rev-parse", "HEAD", cwd=repo) != now.commit:
        raise TugError("the team revision or app commit changed during confirmation. Review again")
    if "basis" in d or "failure_hash" in d:
        task = review.opening["task"]
        fresh = recordverify.load(address, task)
        history, _ = taskstate.within_window(fresh.listing.records)
        incomplete = fresh.listing.cut_short or bool(questionstate.gaps(fresh))
        inputs = reassessment.Inputs(address, repo, task, now.repo, now.commit, history, fresh, incomplete, review.revision)
        if incomplete or ("basis" in d and inputs.snapshot(proposal["watch"]) != d["basis"]):
            raise TugError("watched inputs changed during confirmation. Review again")
        if "failure_hash" in d and risks.evidence(inputs, proposal["exception"])[0] != d["failure_hash"]:
            raise TugError("failure evidence changed during confirmation. Review again")
    if recordcheck.prepare(record) != record:
        raise TugError("the decision changed during validation. No record was written")
    recordcheck.write(address, record)
    return f"Signed {args.action} {record['id']} locally. Run `tug records publish` to share it. Only verified shared decisions count."
