"""Read-only sprint, stand-up and release reports from fresh tracker evidence."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any, NamedTuple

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
    if kind == "release":
        fields.update({"evidence", "repos", "fix_versions" if tracker == "jira" else "milestone"})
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


def _sprint(issues: list[Issue], sprint: str | None) -> list[str]:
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
    for issue in issues:
        line = issue.label
        if issue.done is None:
            line += " — completion unverified"
        if issue.blockers:
            line += " — blocked by " + ", ".join(issue.blockers)
        if issue.uncertain:
            line += " — dependencies unverified"
        lines.append(line)
    return lines


def _commits(repo: Path, profile: dict[str, Any], yesterday: date, keys: dict[str, str]) -> list[str]:
    """Use committer time for the local day, and author email for attribution."""
    remote = detect.remote_address(repo)
    if not remote or remote.slug.casefold() not in {r["github"].casefold() for r in profile["app_repos"]}:
        return ["Git activity unverified for this repository."]
    start = datetime.combine(yesterday, time.min).astimezone()
    end = datetime.combine(yesterday + timedelta(days=1), time.min).astimezone()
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


def _standup(issues: list[Issue], profile: dict[str, Any], repo: Path, today: date, user: str) -> list[str]:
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
                if mine and at.astimezone().date() == yesterday:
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
    work.extend(_commits(repo, profile, yesterday, {i.key.casefold(): i.title for i in issues}))
    lines = [f"Yesterday ({yesterday}, local time)", *dict.fromkeys(work),
             f"Today ({today}, suggested from workflow)", *(plan or ["No verified active or ready work."]),
             "Blockers", *(blockers or ["None confirmed."])]
    if unknown:
        lines.append("Unverified: " + ", ".join(unknown))
    return lines


def _release_evidence(issue: Issue, repos: set[str], reports: dict[tuple[str, str, str], str]) -> list[str]:
    """Only verified approvals and passing QA on the candidate count. A QA handoff is context."""
    gaps = []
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
                             optional=frozenset({"approved_commit", "qa_commit", "qa"}), label="repository evidence")
        repo = validate_repo_ref(entry["repo"], "repository").casefold()
        if repo not in repos or repo in seen:
            raise DataError("each evidence repository must be in the profile and appear once per story")
        seen.add(repo)
        sha = {name: records._revision(entry[name], name) if entry.get(name) is not None else None
               for name in ("commit", "approved_commit", "qa_commit")}
        qa = entry.get("qa")
        if qa is not None:
            qa = require_choice(qa, "QA result", frozenset({"passed", "failed", "blocked", "untested"}))
        candidate = sha["commit"]
        if not candidate:
            gaps.append(f"{repo} commit, review and QA unverified")
            continue
        if sha["approved_commit"] != candidate:
            gaps.append(f"{repo} review " + ("for another commit" if sha["approved_commit"] else "unverified"))
        if sha["qa_commit"] != candidate:
            if sha["qa_commit"]:
                gaps.append(f"{repo} QA for another commit")
            elif qa in ("failed", "blocked"):
                gaps.append(f"{repo} QA {qa}, revision unverified")
            elif reports.get((issue.key.casefold(), repo, records.QA_PACK)) == candidate:
                gaps.append(f"{repo} QA handoff recorded, result unverified")
            else:
                gaps.append(f"{repo} QA unverified")
        elif qa != "passed":
            gaps.append(f"{repo} QA {qa or 'unverified'}")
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
        expected = {repo for key, repo, _ in reports if key == issue.key.casefold() and repo in repos}
    for repo in sorted(expected - seen):
        gaps.append(f"{repo} missing commit, review and QA evidence")
    return gaps


def _release(address: TeamRepoAddress, profile: dict[str, Any], issues: list[Issue], version: str, complete: bool) -> list[str]:
    repos = {r["github"].casefold() for r in profile["app_repos"]}
    reports = {}
    listing = recordstore.read_all(address)
    for stored in listing.records:
        record = stored.record
        if record.get("report") in (records.PULL_REQUEST, records.QA_PACK) and record["task"]["tracker"] == profile["tracker"]["kind"]:
            reports[record["task"]["key"].casefold(), record["repo"].casefold(), record["report"]] = record["commit"]
    lines = [f"Release {one_line(version, 200)} — advisory evidence check"]
    if listing.cut_short or listing.unreadable:
        lines.append("Local record history is incomplete.")
        if any(i.raw.get("repos") is None for i in issues):
            complete = False
    passed = 0
    for issue in issues:
        gaps = _release_evidence(issue, repos, reports)
        if not gaps:
            passed += 1
        lines.append(issue.label + " — " + (", ".join(gaps) if gaps else "evidence complete"))
        for entry in issue.raw.get("evidence") or []:
            if entry["commit"]:
                lines.append(f"  {entry['repo'].strip()} candidate {entry['commit'].strip()[:12]}")
        for (key, repo, kind), sha in reports.items():
            if key == issue.key.casefold():
                lines.append(f"  Recorded {kind} in {repo} at {sha[:12]}")
    lines.append(f"Stories with complete evidence: {passed}/{len(issues)}.")
    if not complete or not issues:
        lines.append("Release readiness unverified. Coverage is incomplete or empty.")
    elif passed != len(issues):
        lines.append("Release has outstanding gaps.")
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
    require_exact_fields(given, required=frozenset(required), label="story report")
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
    if unknown or not complete:
        lines.append("Partial report. Totals cover verified matches only.")
    if unknown:
        lines.append("Membership unverified: " + ", ".join(unknown))
    if kind == "sprint":
        lines.extend(_sprint(selected, sprint))
    elif kind == "standup":
        today = date.fromisoformat(validate_date(day, "date")) if day is not None else date.today()
        if today == date.min or repo is None:
            raise DataError("stand-up requires an app repository and a date with a preceding day")
        lines.extend(_standup(selected, profile, repo, today, user))
    else:
        lines.extend(_release(address, profile, selected, version, complete and not unknown))
    return "\n".join(lines)
