"""Read published GitHub releases and render a change log with tracker references."""

from __future__ import annotations

import re
from datetime import date, datetime, timezone
from typing import Any
from urllib.parse import quote

from tugboat import formats, records, reportpage, secretscan
from tugboat.address import TeamRepoAddress, parse_team_repo_address
from tugboat.errors import DataError, TugError
from tugboat.gitrun import GitError, run_process
from tugboat.strict_json import parse_json
from tugboat.validate import (
    canonical_timestamp, require_bool, require_choice, require_exact_fields, require_int, require_list,
    require_object, require_text, require_unique, validate_date, validate_repo_ref,
)

SCHEMA = "tug.change-log/1"
MAX_RELEASES = 200
MAX_CHANGES = 2000
MAX_REFERENCES = 200
_JIRA = re.compile(r"\b[A-Z][A-Z0-9_]{1,19}-[1-9][0-9]{0,8}\b")
_REPO = r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}"
_ISSUE = r"[1-9][0-9]{0,8}"
_REPO_ISSUE = re.compile(rf"(?<![\w./-])({_REPO}#{_ISSUE})(?!\w)")
_CLOSE_ISSUE = re.compile(rf"\b(?:close[sd]?|fix(?:es|ed)?|resolve[sd]?)\s+#({_ISSUE})(?!\w)", re.I)
_MERGE = re.compile(rf"^Merge pull request #({_ISSUE})\b")
_SQUASH = re.compile(rf"\(#({_ISSUE})\)$")


def dates(since: str | None, until: str | None) -> tuple[str, str]:
    last = validate_date(until, "until") if until is not None else datetime.now(timezone.utc).date().isoformat()
    if since is None:
        first_day = max(date.min.toordinal(), date.fromisoformat(last).toordinal() - 29)
        first = date.fromordinal(first_day).isoformat()
    else:
        first = validate_date(since, "since")
    if first > last:
        raise DataError("since must be on or before until")
    return first, last


def _api(program: str, address: TeamRepoAddress, endpoint: str, *, paginated: bool = False) -> Any:
    args = [program, "api", "--method", "GET", "--hostname", address.host, f"repos/{address.slug}/{endpoint}"]
    if paginated:
        args += ["--paginate", "--slurp"]
    return parse_json(run_process(args, action="gh", timeout=30.0))


def _releases(program: str, address: TeamRepoAddress) -> list[dict[str, str]]:
    pages = _api(program, address, "releases?per_page=100", paginated=True)
    releases = []
    for page in require_list(pages, "release pages", maximum=1000):
        for raw in require_list(page, "release page", maximum=100):
            release = require_object(raw, "release")
            if require_bool(release.get("draft"), "release draft") or require_bool(release.get("prerelease"), "release prerelease"):
                continue
            if release.get("published_at") is not None:
                tag = records._line(release.get("tag_name"), "release tag", 255)
                if secretscan.find(tag):
                    raise DataError("a release tag contains a possible secret")
                releases.append({
                    "tag": tag,
                    "published_at": canonical_timestamp(release["published_at"], "release publication time"),
                })
    require_unique([release["tag"] for release in releases], "release tags")
    return sorted(releases, key=lambda release: datetime.fromisoformat(release["published_at"]))


def _revision(program: str, address: TeamRepoAddress, tag: str, cache: dict[str, str]) -> str:
    if tag not in cache:
        raw = _api(program, address, f"commits/tags/{quote(tag, safe='')}")
        cache[tag] = records._revision(require_object(raw, "tag commit").get("sha"), "tag commit")
    return cache[tag]


def _references(text: str, tracker: str, address: TeamRepoAddress) -> list[str]:
    if tracker == "jira":
        return sorted(set(_JIRA.findall(text)))
    if tracker == "github-projects":
        issue_urls = re.findall(rf"https://{re.escape(address.host)}/({_REPO})/issues/({_ISSUE})(?!\w)", text, re.I)
        keys = [f"{repo}#{number}" for repo, number in issue_urls]
        keys += _REPO_ISSUE.findall(text)
        keys += [f"{address.slug}#{number}" for number in _CLOSE_ISSUE.findall(text)]
        refs = set()
        for key in keys:
            try:
                refs.add(_key(key, tracker))
            except DataError:
                continue
        return sorted(refs)
    return []


def _safe_title(text: str) -> str:
    return "Title omitted because it contains a possible secret." if secretscan.find(text) else text


def _changes(program: str, address: TeamRepoAddress, tracker: str, base: str, head: str, published: str) -> tuple[list[dict[str, Any]], bool]:
    raw = _api(program, address, f"compare/{base}...{head}?per_page=100", paginated=True)
    pages = [require_object(page, "comparison page") for page in require_list(raw, "comparison pages", minimum=1, maximum=100)]
    first = pages[0]
    behind = require_int(first.get("behind_by"), "comparison commits behind", minimum=0, maximum=2**31 - 1)
    if first.get("status") not in ("ahead", "identical") or behind:
        raise DataError("the preceding release tag is not an ancestor of this release tag")
    total = require_int(first.get("total_commits"), "comparison commit count", minimum=0, maximum=MAX_CHANGES)
    commits = [
        require_object(item, "commit")
        for page in pages
        for item in require_list(page.get("commits"), "comparison commits", maximum=100)
    ]
    shas = [records._revision(commit.get("sha"), "commit ID") for commit in commits]
    if len(shas) != total or len(set(shas)) != total or (base != head and head not in shas):
        raise DataError("GitHub did not return the full comparison")
    found = []
    partial = False
    publication_time = datetime.fromisoformat(published)
    for sha, commit in zip(shas, commits):
        message = require_object(commit.get("commit"), "commit details").get("message")
        if not isinstance(message, str):
            raise DataError("GitHub did not return the commit message")
        title = reportpage.clean(message).partition("\n")[0].strip() or "Untitled commit"
        pr_hint = _MERGE.match(title) or _SQUASH.search(title)
        pr_number = None
        evidence = message
        if pr_hint:
            try:
                pr = require_object(_api(program, address, f"pulls/{pr_hint[1]}"), "pull request")
                merged = canonical_timestamp(pr.get("merged_at"), "pull request merge time")
                if pr.get("merge_commit_sha") == sha and datetime.fromisoformat(merged) <= publication_time:
                    pr_number = int(pr_hint[1])
                    evidence += "\n" + "\n".join(text for text in (pr.get("title"), pr.get("body")) if isinstance(text, str))
                else:
                    partial = True
            except (DataError, GitError):
                partial = True
        refs = _references(evidence, tracker, address)
        if len(refs) > MAX_REFERENCES:
            raise DataError(f"a commit has more than {MAX_REFERENCES} tracker references")
        found.append({"sha": sha, "title": _safe_title(title)[:300], "pull_request": pr_number, "story_refs": refs})
    return found, partial


def collect(program: str, address: TeamRepoAddress, tracker: str, since: str, until: str, *, jira_projects: list[str] | None = None) -> dict[str, Any]:
    if not program:
        raise TugError("GitHub CLI (gh) is needed to read releases. Install it and sign in to GitHub.")
    try:
        releases = _releases(program, address)
    except (DataError, GitError) as error:
        raise TugError(f"GitHub releases could not be read: {error}") from error
    selected = [(index, release) for index, release in enumerate(releases) if since <= release["published_at"][:10] <= until]
    if len(selected) > MAX_RELEASES:
        raise TugError(f"this range contains more than {MAX_RELEASES} releases. Use a shorter date range.")
    revisions: dict[str, str] = {}
    entries = []
    for index, release in reversed(selected):
        earlier = releases[index - 1] if index else None
        base_tag = earlier["tag"] if earlier else None
        changes, note = None, None
        head = None
        try:
            head = _revision(program, address, release["tag"], revisions)
            if earlier is None:
                note = "Included changes unverified. GitHub lists no earlier published release for comparison."
            elif earlier["published_at"] == release["published_at"]:
                note = "Included changes unverified. The release and its comparison release have the same publication time."
            else:
                base = _revision(program, address, earlier["tag"], revisions)
                changes, partial = _changes(program, address, tracker, base, head, release["published_at"])
                if tracker == "jira" and jira_projects:
                    for change in changes:
                        change["story_refs"] = [key for key in change["story_refs"] if key.partition("-")[0] in jira_projects]
                if partial:
                    note = "Some pull request references in commit titles could not be verified."
        except (DataError, GitError) as error:
            reason = error.reason if isinstance(error, GitError) else str(error)
            source = "comparison" if head else "tag revision"
            note = f"Included changes unverified. GitHub {source}: {reason}."
        entries.append({**release, "revision": head, "base": base_tag, "changes": changes, "note": note})
    return {"schema": SCHEMA, "host": address.host, "repo": address.slug, "tracker": tracker,
            "since": since, "until": until, "releases": entries}


def _key(value: object, tracker: str) -> str:
    if tracker == "github-projects" and isinstance(value, str):
        value = value.lower()
    return records._task({"key": value, "tracker": tracker}, "story")["key"]


def _stories(given: object, tracker: str, host: str) -> dict[str, tuple[str, str]]:
    found = {}
    for value in require_list(given, "tracker stories", maximum=10000):
        story = require_object(value, "tracker story")
        require_exact_fields(story, required=frozenset({"key", "title", "url"}), label="tracker story")
        key = _key(story["key"], tracker)
        if key in found:
            raise DataError(f"tracker stories list {key!r} more than once")
        title = _safe_title(records._line(story["title"], "story title", 300))
        url = records._link(story["url"], "story link")
        if secretscan.find(url):
            raise DataError("a story link contains a possible secret")
        if tracker == "github-projects":
            repo, _, number = key.partition("#")
            if url.lower().rstrip("/") != f"https://{host}/{repo}/issues/{number}":
                raise DataError(f"the story link must point to GitHub issue {key}")
        found[key] = title, url
    return found


def render(given: object, story_data: object) -> str:
    data = require_object(given, "change log")
    require_exact_fields(data, required=frozenset({"schema", "host", "repo", "tracker", "since", "until", "releases"}), label="change log")
    if data["schema"] != SCHEMA:
        raise DataError(f"change log schema must be {SCHEMA}")
    host = require_text(data["host"], "GitHub host", 253)
    repo = validate_repo_ref(data["repo"], "GitHub repo")
    address = parse_team_repo_address(f"https://{host}/{repo}")
    if address.host != host or address.slug != repo:
        raise DataError("change log must name one GitHub host and repo")
    web = f"https://{host}/{repo}"
    tracker = require_choice(data["tracker"], "tracker", formats.TRACKERS)
    since, until = dates(require_text(data["since"], "since", 10), require_text(data["until"], "until", 10))
    stories = _stories(story_data, tracker, host)
    referenced: set[str] = set()
    blocks: list[reportpage.Block] = [
        reportpage.Heading(1, f"Change log for {repo}"),
        reportpage.Text(f"GitHub releases published {since} through {until} (UTC)."),
    ]
    releases = require_list(data["releases"], "releases", maximum=MAX_RELEASES)
    if not releases:
        blocks.append(reportpage.Text("GitHub lists no published stable releases in this range."))
    for value in releases:
        entry = require_object(value, "release entry")
        require_exact_fields(entry, required=frozenset({"tag", "published_at", "base", "changes", "note"}), optional=frozenset({"revision"}), label="release entry")
        tag = records._line(entry["tag"], "release tag", 255)
        published = canonical_timestamp(entry["published_at"], "release publication time")
        if not since <= published[:10] <= until:
            raise DataError("a release is outside the change log date range")
        facts: list[tuple[str, str | reportpage.Link]] = [("Published", published), ("Release", reportpage.Link(f"{web}/releases/tag/{quote(tag, safe='')}"))]
        revision = records._revision(entry["revision"], "release revision") if entry.get("revision") is not None else "unverified"
        facts.append(("Revision", revision))
        if entry["base"] is not None:
            base = records._line(entry["base"], "comparison tag", 255)
            facts.append(("Compared with", base))
        blocks.extend((reportpage.Heading(2, tag), reportpage.Facts(tuple(facts))))
        if entry["note"] is not None:
            blocks.append(reportpage.Text(require_text(entry["note"], "release note", 1000)))
        if entry["changes"] is None:
            if entry["note"] is None:
                blocks.append(reportpage.Text("Included changes unverified."))
            continue
        rows = []
        for raw in require_list(entry["changes"], "included changes", maximum=MAX_CHANGES):
            item = require_object(raw, "included change")
            require_exact_fields(item, required=frozenset({"sha", "title", "pull_request", "story_refs"}), label="included change")
            sha = records._revision(item["sha"], "commit ID")
            title = _safe_title(records._line(item["title"], "commit title", 300))
            number = item["pull_request"]
            pr = f"#{require_int(number, 'pull request number', minimum=1, maximum=999999999)}" if number is not None else ""
            keys = [_key(key, tracker) for key in require_list(item["story_refs"], "story references", maximum=MAX_REFERENCES)]
            referenced.update(keys)
            rows.append((sha[:12], title, pr, ", ".join(dict.fromkeys(keys)) or "No story mapping"))
        if rows:
            blocks.append(reportpage.Table(("Commit", "Change", "Pull request", "Story references"), tuple(rows)))
        else:
            blocks.append(reportpage.Text("No added commits between these release tags."))
    if referenced:
        blocks.append(reportpage.Heading(2, "Referenced stories"))
        for key in sorted(referenced):
            if key in stories:
                title, url = stories[key]
                blocks.append(reportpage.Facts(((key, title), ("Tracker link", reportpage.Link(url)))))
            else:
                blocks.append(reportpage.Facts(((key, "Tracker lookup unverified."),)))
    return reportpage.to_markdown(blocks)
