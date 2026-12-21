"""Read-only sprint, stand-up and release reports from fresh tracker evidence."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, NamedTuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from tugboat import detect, records, recordstore, stories, storyreview, trace
from tugboat.address import TeamRepoAddress
from tugboat.brief import one_line
from tugboat.errors import DataError
from tugboat.gitrun import GitError, git
from tugboat.validate import (
    canonical_timestamp, require_bool, require_choice, require_exact_fields, require_list,
    require_object, require_unique, validate_date, validate_repo_ref,
)


class Issue(NamedTuple):
    key: str
    title: str
    label: str
    phase: str
    done: bool | None
    blockers: list[str]
    uncertain: bool
    details: dict[str, Any]
    raw: dict[str, Any]


def _issue(profile: dict[str, Any], raw: object, kind: str) -> Issue:
    tracker = profile["tracker"]["kind"]
    item = require_object(raw, "report story")
    fields = {"title", "category", "phase", "links", "blocked"}
    if kind == "sprint":
        fields.update({"points", "due"})
    if kind == "release":
        fields.update({"assignees", "evidence", "repos", "fix_versions" if tracker == "jira" else "milestone"})
    else:
        fields.update({"assignees", "sprints" if kind == "sprint" else "activity"})
    require_exact_fields(item, required=frozenset({"key", "status"}), optional=frozenset(fields), label="report story")
    key = storyreview.scoped_key(profile, item["key"])
    status = records._line(item["status"], "status", 60) if item["status"] is not None else None
    details = stories._details(item, key)
    phase = stories.workflow(status, details, tracker)
    done = phase == "done"
    if not done and "category" not in details and not (tracker == "github-projects" and (status or "").casefold() == "open"):
        done = None
    title = key
    if item.get("title") is not None:
        title += " " + one_line(records._line(item["title"], "title", 500), 90)
    label = f"{title} [{one_line(status or 'unknown', 60)} / {phase}]"
    links = storyreview.relationships(key, tracker, item.get("links"))
    prerequisites = links["blocked-by"] + links["depends-on"] if links else []
    blockers = [other for other, state in prerequisites if state == "open"]
    flagged = item.get("blocked") is not None and require_bool(item["blocked"], "blocked")
    if phase == "blocked" or flagged:
        blockers.append("tracker flag")
    uncertain = links is None or any(state == "unknown" for _, state in prerequisites)
    return Issue(key, title, label, phase, done, blockers, uncertain, details, dict(item))


def _assigned(issue: Issue, user: str, tracker: str) -> bool | None:
    if issue.raw.get("assignees") is None:
        return None
    names = records._lines(issue.raw["assignees"], "assignees", maximum=100, length=200)
    if tracker == "github-projects":
        return user.casefold() in {name.casefold() for name in names}
    return user in names


def _active(issue: Issue, sprint: str | None) -> bool | None:
    if "sprints" not in issue.details:
        return None
    states = [s["state"] for s in issue.details["sprints"] if sprint is None or s["name"].casefold() == sprint.casefold()]
    if "active" in states:
        return True
    return None if None in states else False


def _number(value: Decimal) -> str:
    return format(value.normalize(), "f")


def _sprint(issues: list[Issue], sprint: str | None, *, capacity: Decimal | None, end: date | None,
            today: date, complete: bool) -> list[str]:
    done = sum(i.done is True for i in issues)
    remaining = sum(i.done is False for i in issues)
    blocked = sum(i.done is False and bool(i.blockers) for i in issues)
    names = sorted({s["name"] for i in issues for s in i.details["sprints"] if s["state"] == "active"})
    label = one_line(sprint or ", ".join(names), 200)
    heading = f"Active sprint: {label}" if names else "No verified active sprint matches."
    if sprint and not names:
        heading = f"Sprint filter: {label}. {heading}"
    lines = [heading,
             f"Assigned {len(issues)} | Completed {done} | Remaining {remaining} | Blocked among remaining {blocked} | Status unverified {len(issues) - done - remaining}"]
    # A personal budget and deadline describe a single iteration, never a mixture of boards.
    if not sprint and len({name.casefold() for name in names}) != 1:
        if capacity is not None or end is not None:
            lines.append("Capacity and deadline unverified. Select one active sprint with --sprint.")
        capacity = end = None
    totals = {True: Decimal(0), False: Decimal(0), None: Decimal(0)}
    missing = []
    for issue in issues:
        if "points" in issue.details:
            totals[issue.done] += Decimal(str(issue.details["points"]))
        else:
            missing.append(issue.key)
    total = sum(totals.values(), Decimal(0))
    lines.append(f"Known points: assigned {_number(total)} | completed {_number(totals[True])} | remaining {_number(totals[False])} | status unverified {_number(totals[None])}")
    if missing:
        lines.append("Missing estimates: " + ", ".join(missing))
    if capacity is None or not issues:
        lines.append("Sprint capacity unverified.")
    else:
        lines.append(f"Personal sprint capacity: {_number(capacity)} points.")
        if total > capacity:
            lines.append(f"At risk: known work exceeds capacity by {_number(total - capacity)} points.")
        elif not complete or missing:
            lines.append("Spare capacity unverified. The assignment list or estimates are incomplete.")
        else:
            lines.append(f"Unallocated capacity: {_number(capacity - total)} points.")
        if complete and not missing and done + remaining == len(issues):
            lines.append(f"Capacity after completed work: {_number(max(Decimal(0), capacity - totals[True]))} points.")
    if end is None:
        lines.append("Sprint deadline unverified.")
    else:
        lines.append(f"Sprint ends {end}. Assessment date {today}.")
    for issue in issues:
        line = issue.label
        if "points" in issue.details:
            line += f" — {issue.details['points']} points"
        if issue.done is None:
            line += " — completion unverified"
        if issue.blockers:
            line += " — blocked by " + ", ".join(issue.blockers)
        if issue.uncertain:
            line += " — dependencies unverified"
        due = issue.raw.get("due")
        deadline = date.fromisoformat(validate_date(due, "due")) if due is not None else None
        risks = []
        if issue.done is False:
            if issue.blockers:
                risks.append("blocked")
            if deadline and deadline < today:
                risks.append(f"overdue since {deadline}")
            if deadline and end and deadline > end:
                risks.append(f"due {deadline} after sprint end")
            if end and end < today:
                risks.append("sprint deadline passed")
            elif end and (end - today).days <= 2:
                risks.append("unfinished with two calendar days or less left")
            if deadline and 0 <= (deadline - today).days <= 2 and (not end or deadline < end):
                risks.append(f"due soon on {deadline}")
        if risks:
            line += " — At risk: " + ", ".join(risks)
        lines.append(line)
    return lines


def _commits(repo: Path, profile: dict[str, Any], yesterday: date, keys: dict[str, str], zone: ZoneInfo | None) -> list[str]:
    """Use committer time for the local day, and author email for attribution."""
    remote = detect.remote_address(repo)
    if not remote or remote.slug.casefold() not in {r["github"].casefold() for r in profile["app_repos"]}:
        return ["Git activity unverified for this repository."]
    start = datetime.combine(yesterday, time.min, tzinfo=zone).astimezone()
    end = datetime.combine(yesterday + timedelta(days=1), time.min, tzinfo=zone).astimezone()
    try:
        identity = git("var", "GIT_AUTHOR_IDENT", cwd=repo)
        email = identity.rpartition("<")[2].partition(">")[0].strip().casefold()
        log = git("log", "--no-show-signature", "--no-merges", "--format=%H%x00%ae%x00%B", "-z",
                  f"--since-as-filter={start.isoformat()}", f"--until={int(end.timestamp()) - 1}",
                  "--max-count=501", "HEAD", cwd=repo)
    except GitError:
        return ["Git activity unverified. Check the local history and Git author email."]
    if not email:
        return ["Git author unverified."]
    fields = log.rstrip("\0").split("\0") if log else []
    entries = list(zip(fields[::3], fields[1::3], fields[2::3]))
    lines = []
    for sha, author, message in entries[:500]:
        if author.casefold() != email:
            continue
        refs = trace.references(message.strip(), profile["tracker"]["kind"], remote)
        matched = sorted(keys[ref] for ref in refs if ref in keys)
        lines.append(f"Commit {sha[:12]} — " + (", ".join(matched) or "no matching story in the report"))
    if not lines:
        lines.append("No matching author commits found on the current branch.")
    if len(entries) > 500:
        lines.append("Partial Git history. Checked the newest 500 non-merge commits for this day.")
    return lines


def _standup(issues: list[Issue], profile: dict[str, Any], repo: Path, today: date, user: str, zone: ZoneInfo | None) -> list[str]:
    yesterday = today - timedelta(days=1)
    tracker = profile["tracker"]["kind"]
    work, plan, blockers, unknown = [], [], [], []
    for issue in issues:
        activity = issue.raw.get("activity")
        if activity is None:
            unknown.append(issue.key + " activity")
        else:
            for raw in require_list(activity, "activity", maximum=100):
                event = require_object(raw, "activity event")
                require_exact_fields(event, required=frozenset({"at", "actor", "action"}), label="activity event")
                actor = records._line(event["actor"], "actor", 200)
                at = datetime.fromisoformat(canonical_timestamp(event["at"], "activity time"))
                action = require_choice(event["action"], "action", frozenset({"started", "updated", "commented", "reviewed", "completed", "reopened"}))
                mine = actor.casefold() == user.casefold() if tracker == "github-projects" else actor == user
                if mine and at.astimezone(zone).date() == yesterday:
                    work.append(f"{issue.title} — {action}")
        if issue.done:
            continue
        if issue.uncertain:
            unknown.append(issue.key + " dependencies")
        if issue.blockers:
            blockers.append(issue.title + " — " + ", ".join(issue.blockers))
        elif issue.done is None or issue.phase == "unknown":
            unknown.append(issue.key + " workflow")
        elif not issue.uncertain and issue.phase in ("ready", "development", "review", "qa"):
            plan.append(issue.label)
    work.extend(_commits(repo, profile, yesterday, {i.key.casefold(): i.title for i in issues}, zone))
    lines = [f"Yesterday ({yesterday}, {zone or 'local time'})", *dict.fromkeys(work),
             f"Today ({today}, suggested from workflow)", *(plan or ["No verified active or ready work."]),
             "Blockers", *(blockers or ["None confirmed."])]
    if unknown:
        lines.append("Unverified: " + ", ".join(unknown))
    return lines


def _waiting_questions(address: TeamRepoAddress, repo: Path, issues: list[Issue]) -> list[str]:
    from tugboat import brief, decisionstate, questionstate, recordverify, taskstate, waiting

    keys = {i.key.casefold() for i in issues if not i.done}
    if not keys or not recordstore.folder(address).is_dir():
        return []
    now = brief.position(repo, address)
    if not now:
        return []
    checked = recordverify.load(address)
    kept, _ = taskstate.within_window(checked.listing.records)
    questions = questionstate.compute(kept, now.repo, partial=checked.listing.cut_short, incomplete=questionstate.gaps(checked))
    selected = [q for q in questions if q.key.casefold() in keys]
    reviewed = decisionstate.apply(address, selected, kept, checked, now.repo, now.commit, repo)
    lines = []
    for q in reviewed:
        if reminder := waiting.reminder(q):
            owner = q.details["owner"] if q.details else "unknown owner"
            scope = q.details["scope"] if q.details else "unknown scope"
            lines.append(f"{q.key} — {owner}, {scope}. {reminder}")
            if q.decision_lines:
                lines.append(q.decision_lines[0])
    return ["Waiting for review (local records)", *lines] if lines else []


def _release_evidence(issue: Issue, repos: set[str],
                      reports: dict[tuple[str, str, str], dict[str, Any]]) -> tuple[list[str], list[str]]:
    """Only verified approvals and passing QA on the candidate count. A QA handoff is context."""
    gaps, details = [], []
    if issue.done is not True:
        gaps.append("unfinished" if issue.done is False else "completion unverified")
    if issue.blockers:
        gaps.append("blocked by " + ", ".join(issue.blockers))
    if issue.uncertain:
        gaps.append("dependencies unverified")
    given = issue.raw.get("evidence")
    evidence = require_list(given, "release evidence", maximum=100) if given is not None else []
    if not evidence:
        gaps.append("commit, review and QA unverified")
    seen = set()
    for raw in evidence:
        entry = require_object(raw, "repository evidence")
        require_exact_fields(entry, required=frozenset({"repo", "commit"}),
                             optional=frozenset({"review", "approved_commit", "qa_commit", "qa", "checks", "checks_commit"}), label="repository evidence")
        repo = validate_repo_ref(entry["repo"], "repository").casefold()
        if repo not in repos or repo in seen:
            raise DataError("each evidence repository must be in the profile and appear once per story")
        seen.add(repo)
        sha = {name: records._revision(entry[name], name) if entry.get(name) is not None else None
               for name in ("commit", "approved_commit", "qa_commit", "checks_commit")}
        qa = entry.get("qa")
        if qa is not None:
            qa = require_choice(qa, "QA result", frozenset({"passed", "failed", "blocked", "untested"}))
        candidate = sha["commit"]
        review = entry.get("review")
        if review is not None:
            require_choice(review, "review", frozenset({"approved", "changes-requested", "pending", "dismissed"}))
        checks = entry.get("checks")
        if checks is not None:
            require_choice(checks, "checks", records.RESULT_STATUSES)
        if not candidate:
            gaps.append(f"{repo} commit, review and QA unverified")
            continue
        if review != "approved":
            gaps.append(f"{repo} review {review or 'unverified'}")
        if sha["checks_commit"] != candidate:
            gaps.append(f"{repo} checks " + ("for another commit" if sha["checks_commit"] else "unverified"))
        elif checks != records.PASSED:
            gaps.append(f"{repo} checks {checks or 'unverified'}")
        if sha["approved_commit"] != candidate and (review == "approved" or sha["approved_commit"]):
            gaps.append(f"{repo} review " + ("for another commit" if sha["approved_commit"] else "unverified"))
        if sha["qa_commit"] != candidate:
            if sha["qa_commit"]:
                gaps.append(f"{repo} QA for another commit")
            elif qa in ("failed", "blocked"):
                gaps.append(f"{repo} QA {qa}, revision unverified")
            elif reports.get((issue.key.casefold(), repo, records.QA_PACK), {}).get("commit") == candidate:
                gaps.append(f"{repo} QA handoff recorded, result unverified")
            else:
                gaps.append(f"{repo} QA unverified")
        elif qa != "passed":
            gaps.append(f"{repo} QA {qa or 'unverified'}")
        local = reports.get((issue.key.casefold(), repo, records.PULL_REQUEST))
        if local and local["commit"] != candidate:
            gaps.append(f"{repo} candidate differs from the recorded PR head. Refresh PR status")
            details.append(f"  {repo} candidate {candidate[:12]} conflicts with PR head {local['commit'][:12]}")
            continue
        if local and checks == records.PASSED and sha["checks_commit"] == candidate:
            result = records.BLOCKED if local.get("checks_error") else records.overall(
                [check["status"] for check in local.get("ci_checks", [])])
            if result != records.PASSED:
                gaps.append(f"{repo} recorded PR checks {result}. Refresh PR status")
                checks = None
        if review == "approved" and sha["approved_commit"] != candidate:
            review = None
        if sha["checks_commit"] != candidate:
            checks = None
        if sha["qa_commit"] != candidate:
            qa = None
        details.append(f"  {repo} candidate {candidate[:12]} | review {review or 'unverified'}"
                       f" | checks {checks or 'unverified'} | QA {qa or 'unverified'}")
    # The tracker can name affected repositories independently of the supplied evidence.
    # Without that list, flag missing evidence for repositories with local PR or QA records.
    if issue.raw.get("repos") is not None:
        names = require_list(issue.raw["repos"], "affected repositories", maximum=100)
        expected = {validate_repo_ref(name, "affected repository").casefold() for name in names}
        if not expected:
            gaps.append("affected repositories unverified")
        if not expected.issubset(repos):
            raise DataError("affected repositories must be in the project profile")
        if seen - expected:
            gaps.append("evidence outside the listed affected repositories")
    else:
        gaps.append("affected repositories unverified")
        expected = {repo for key, repo, _ in reports if key == issue.key.casefold() and repo in repos}
    for repo in sorted(expected - seen):
        gaps.append(f"{repo} missing commit, review and QA evidence")
    return gaps, details


def _release(address: TeamRepoAddress, profile: dict[str, Any], issues: list[Issue], version: str, complete: bool,
             checkout: Path | None = None) -> list[str]:
    repos = {r["github"].casefold() for r in profile["app_repos"]}
    reports = {}
    listing = recordstore.read_all(address)
    # The store orders observations by time. Only the latest linked PR applies per story and repo.
    for stored in listing.records:
        record = stored.record
        if record.get("report") in (records.PULL_REQUEST, records.QA_PACK) and record["task"]["tracker"] == profile["tracker"]["kind"]:
            reports[record["task"]["key"].casefold(), record["repo"].casefold(), record["report"]] = record
    from tugboat import recordverify, risks

    checked = None
    if any("exception" in s.record["decision"]["proposal"] for s in listing.records if s.record.get("report") == records.DECISION):
        checked = recordverify.load(address, listing=listing)
    lines = [f"Release {one_line(version, 200)} — advisory evidence check"]
    if listing.cut_short or listing.unreadable:
        lines.append("Local record history is incomplete.")
        complete = False
    passed = 0
    for issue in issues:
        gaps, details = _release_evidence(issue, repos, reports)
        if issue.raw.get("assignees") is None:
            owners = "assignees unverified"
            gaps.append("assignment coverage missing")
        else:
            owners = ", ".join(records._lines(issue.raw["assignees"], "assignees", maximum=100, length=200)) or "unassigned"
        decisions = []
        if checked:
            task = {"tracker": profile["tracker"]["kind"], "key": issue.key}
            for entry in issue.raw.get("evidence") or []:
                slug = entry["repo"].strip().casefold()
                decisions.extend(risks.lines(address, task, slug, entry["commit"], checkout=checkout, checked=checked, gaps=gaps))
        if not gaps:
            passed += 1
        lines.append(issue.label + f" ({owners}) — " + (", ".join(gaps) if gaps else "evidence complete"))
        lines.extend(details)
        lines.extend("  " + line for line in decisions)
        for (key, repo, kind), report in reports.items():
            if key == issue.key.casefold():
                lines.append(f"  Recorded {kind} in {repo} at {report['commit'][:12]}")
    lines.append(f"Stories with complete evidence: {passed}/{len(issues)}.")
    if not complete or not issues:
        lines.append("Release readiness unverified. Coverage is incomplete or empty.")
    elif passed != len(issues):
        lines.append("Release has outstanding gaps. Release readiness unverified.")
    else:
        lines.append("All supplied checks passed. Release approval remains with the team.")
    return lines


def render(address: TeamRepoAddress, profile: dict[str, Any], kind: str, data: object, *,
           sprint: str | None = None, version: str | None = None, repo: Path | None = None, day: str | None = None) -> str:
    require_choice(kind, "report", frozenset({"sprint", "standup", "release"}))
    given = require_object(data, "story report")
    required = {"tracker", "complete", "stories"}
    if kind != "release":
        required.add("user")
    optional = frozenset({"capacity", "end"}) if kind == "sprint" else frozenset()
    if kind != "release":
        optional |= {"board", "timezone"}
    require_exact_fields(given, required=frozenset(required), optional=optional, label="story report")
    tracker = profile["tracker"]["kind"]
    if given["tracker"] != tracker or tracker not in stories.TRACKER_NAMES:
        raise DataError("the report must use the project's tracker")
    complete = require_bool(given["complete"], "complete")
    user = records._line(given["user"], "user", 200) if kind != "release" else ""
    if kind == "release":
        version = records._line(version, "release", 200)
    if sprint is not None:
        sprint = records._line(sprint, "sprint", 200)
    issues = [_issue(profile, raw, kind) for raw in require_list(given["stories"], "stories", maximum=stories.MAX_STORIES)]
    require_unique([i.key.casefold() for i in issues], "story keys")
    selected, unknown = [], []
    for issue in issues:
        if kind == "release":
            if tracker == "jira":
                versions = issue.details.get("fix_versions")
            else:
                name = issue.raw.get("milestone")
                versions = [records._line(name, "milestone", 200)] if name is not None else None
            matches = None if versions is None else version.casefold() in {v.casefold() for v in versions}
        else:
            matches = _assigned(issue, user, tracker)
            if kind == "sprint" and matches:
                matches = _active(issue, sprint)
        if matches is None:
            unknown.append(issue.key)
        elif matches:
            selected.append(issue)
    lines = [f"Assigned to {one_line(user, 100)}"] if user else []
    if kind != "release":
        board = records._line(given["board"], "board", 200) if given.get("board") is not None else "unverified"
        zone = None
        if given.get("timezone") is not None:
            try:
                zone = ZoneInfo(records._line(given["timezone"], "timezone", 100))
            except (ZoneInfoNotFoundError, ValueError) as error:
                raise DataError("use an IANA timezone such as Europe/London") from error
        current = datetime.now(zone).date()
        today = date.fromisoformat(validate_date(day, "date")) if day is not None else current
        lines.append(f"Board: {board}. Assessment date {today} ({zone or 'local time'}).")
    if unknown or not complete:
        lines.append("Partial report. Totals cover verified matches only.")
    if unknown:
        lines.append("Membership unverified: " + ", ".join(unknown))
    if kind == "sprint":
        end = date.fromisoformat(validate_date(given["end"], "end")) if given.get("end") is not None else None
        capacity = stories.points(given["capacity"], "capacity") if given.get("capacity") is not None else None
        if board.casefold() in {"unverified", "unknown"}:
            if capacity is not None or end is not None:
                lines.append("Provide one verified board for sprint capacity and deadline checks.")
            capacity = end = None
        lines.extend(_sprint(selected, sprint, capacity=capacity, end=end, today=today, complete=complete and not unknown))
    elif kind == "standup":
        if today == date.min or repo is None:
            raise DataError("stand-up requires an app repository and a date with a preceding day")
        lines.extend(_standup(selected, profile, repo, today, user, zone))
        if today == current:
            lines.extend(_waiting_questions(address, repo, selected))
    else:
        lines.extend(_release(address, profile, selected, version, complete and not unknown, repo))
    return "\n".join(lines)
