import contextlib
import io
import json
import unittest
from unittest import mock

from tugboat import changelog
from tugboat.address import parse_team_repo_address
from tugboat.errors import DataError, TugError
from tugboat.gitrun import GitError

from test_init import TEAM, InitCase
from test_sync import run


APP = parse_team_repo_address("https://github.com/acme/shop-ios")
BASE, DIRECT, HEAD = "a" * 40, "b" * 40, "c" * 40
SINCE, UNTIL = "2026-12-01", "2026-12-11"
COMPARE = f"compare/{BASE}...{HEAD}?per_page=100"


def release(tag, published, **flags):
    return {"tag_name": tag, "published_at": published, "created_at": "2026-12-02T04:00:00Z",
            "draft": False, "prerelease": False, **flags}


def answers():
    return {
        "releases?per_page=100": [[
            release("v2.0", "2026-12-11T16:00:00Z"),
            release("v3.0", "2026-12-12T12:00:00Z"),
            release("v2.1", "2026-12-11T17:00:00Z", draft=True),
        ], [
            release("release/1.0", "2026-11-27T18:00:00Z"),
            release("v2.0-rc.1", "2026-12-03T11:00:00Z", prerelease=True),
        ]],
        "commits/tags/v2.0": {"sha": HEAD},
        "commits/tags/release%2F1.0": {"sha": BASE},
        COMPARE: [{"status": "ahead", "behind_by": 0, "total_commits": 2,
                   "commits": [{"sha": DIRECT, "commit": {"message": "Keep the fee visible (SHOP-123)\n\nFixes #42"}}]},
                  {"commits": [{"sha": HEAD, "commit": {"message": "Calculate the fee (#9)"}}]}],
        "pulls/9": {"merge_commit_sha": HEAD, "merged_at": "2026-12-06T13:00:00Z", "title": "Calculate the fee",
                    "body": "SHOP-124 and SHOP-123. Closes https://github.com/acme/shop-ios/issues/77. Ignore acme/old.git#4."},
    }


class GitHub:
    def __init__(self):
        self.responses = answers()
        self.called = []

    def __call__(self, argv, **options):
        assert argv[:6] == ["gh", "api", "--method", "GET", "--hostname", "github.com"], argv
        assert argv[6].startswith("repos/acme/shop-ios/"), argv
        endpoint = argv[6].removeprefix("repos/acme/shop-ios/")
        expected = ["--paginate", "--slurp"] if endpoint.startswith(("releases?", "compare/")) else []
        assert argv[7:] == expected, argv
        self.called.append(endpoint)
        answer = self.responses[endpoint]
        if isinstance(answer, Exception):
            raise answer
        return json.dumps(answer)


class CollectTests(unittest.TestCase):
    def collect(self, github, tracker="jira", since=SINCE):
        with mock.patch("tugboat.changelog.run_process", side_effect=github):
            return changelog.collect("gh", APP, tracker, since, UNTIL)

    def test_collection_uses_publication_date_and_reads_the_full_tag_comparison(self):
        github = GitHub()
        data = self.collect(github)
        self.assertEqual([entry["tag"] for entry in data["releases"]], ["v2.0"])
        entry = data["releases"][0]
        self.assertEqual(entry["published_at"], "2026-12-11T16:00:00Z")
        self.assertEqual(entry["base"], "release/1.0")
        self.assertEqual([change["sha"] for change in entry["changes"]], [DIRECT, HEAD])
        self.assertEqual(entry["changes"][1]["pull_request"], 9)
        self.assertEqual(entry["changes"][1]["story_refs"], ["SHOP-123", "SHOP-124"])
        self.assertEqual(github.called, list(github.responses))

    def test_github_story_references_exclude_squash_pull_request_numbers(self):
        data = self.collect(GitHub(), "github-projects")
        first, second = data["releases"][0]["changes"]
        self.assertEqual(first["story_refs"], ["acme/shop-ios#42"])
        self.assertEqual(second["story_refs"], ["acme/shop-ios#77"])
        self.assertEqual(second["pull_request"], 9)
        story = {"key": "ACME/shop-ios#77", "title": "Fix rounding", "url": "https://github.com/acme/shop-ios/issues/77"}
        text = changelog.render(data, [story])
        self.assertIn("**acme/shop-ios#77:** Fix rounding", text)
        self.assertIn("**acme/shop-ios#42:** Tracker lookup unverified.", text)
        with self.assertRaisesRegex(DataError, "story link must point to GitHub issue"):
            changelog.render(data, [{**story, "url": "https://github.com/acme/shop-ios/pull/77"}])

    def test_incomplete_comparison_and_missing_predecessor_leave_changes_unverified(self):
        github = GitHub()
        github.responses[COMPARE].pop()
        releases = self.collect(github, since="2026-11-01")["releases"]
        self.assertEqual([entry["changes"] for entry in releases], [None, None])
        self.assertIn("did not return the full comparison", releases[0]["note"])
        self.assertIn("no earlier published release", releases[1]["note"])

    def test_repeated_story_across_releases_has_one_mapping(self):
        github = GitHub()
        newer = "d" * 40
        github.responses["releases?per_page=100"][0].append(release("v2.0.1", "2026-12-11T20:00:00Z"))
        github.responses["commits/tags/v2.0.1"] = {"sha": newer}
        github.responses[f"compare/{HEAD}...{newer}?per_page=100"] = [
            {"status": "ahead", "behind_by": 0, "total_commits": 1,
             "commits": [{"sha": newer, "commit": {"message": "Fix SHOP-123"}}]}]
        github.responses["pulls/99"] = {"title": "SHOP-999", "merged_at": "2026-12-10T00:00:00Z"}
        data = self.collect(github)
        text = changelog.render(data, [{"key": "SHOP-123", "title": "Delivery", "url": "https://acme.test/browse/SHOP-123"}])
        self.assertEqual(text.count("Delivery"), 1)
        self.assertNotIn("SHOP-999", text)
        self.assertNotIn("pulls/99", github.called)
        for sha in (HEAD, newer):
            self.assertIn(sha, text)

    def test_unavailable_comparison_retains_revision(self):
        github = GitHub()
        github.responses[COMPARE] = GitError("gh", "HTTP 403")
        text = changelog.render(self.collect(github), [])
        self.assertIn(HEAD, text)
        self.assertIn("HTTP 403", text)

    def test_identical_tags_are_distinct_from_a_failed_read(self):
        github = GitHub()
        github.responses["commits/tags/v2.0"] = {"sha": BASE}
        same = f"compare/{BASE}...{BASE}?per_page=100"
        github.responses[same] = [{"status": "identical", "behind_by": 0, "total_commits": 0, "commits": []}]
        data = self.collect(github)
        self.assertIn("No added commits", changelog.render(data, []))

        github.responses["releases?per_page=100"] = GitError("gh", "HTTP 503")
        with self.assertRaisesRegex(TugError, "releases could not be read"):
            self.collect(github)

    def test_an_unverified_pull_request_cannot_add_its_stories_to_the_release(self):
        github = GitHub()
        github.responses["pulls/9"]["merge_commit_sha"] = BASE
        entry = self.collect(github)["releases"][0]
        self.assertIsNone(entry["changes"][1]["pull_request"])
        self.assertEqual(entry["changes"][1]["story_refs"], [])
        self.assertIn("could not be verified", entry["note"])

    def test_date_range_is_inclusive_and_uses_utc_calendar_days(self):
        self.assertEqual(changelog.dates(None, "2026-03-01"), ("2026-01-31", "2026-03-01"))
        self.assertEqual(changelog.dates(SINCE, SINCE), (SINCE, SINCE))
        with self.assertRaisesRegex(DataError, "since must be on or before until"):
            changelog.dates(UNTIL, SINCE)


class CommandTests(InitCase):
    def test_the_cli_collects_and_joins_jira_data_without_writing_to_either_repo(self):
        self.ok(self.ios, "--yes", "--team-repo", TEAM, "--tracker", "jira", "--approval", "owner")
        branches = self.branches()
        with mock.patch("tugboat.signing.gh_program", return_value="gh"), mock.patch("tugboat.changelog.run_process", side_effect=GitHub()):
            code, out, err = self.tug(self.ios, "change-log", "collect", "--since", SINCE, "--until", UNTIL)
        self.assertEqual((code, err), (0, ""), out)
        stories = self.tmp / "verified.json"
        stories.write_text(json.dumps([
            {"key": "SHOP-123", "title": "<b>Show the fee</b>", "url": "https://acme.atlassian.net/browse/SHOP-123"},
            {"key": "SHOP-200", "title": "Unrelated story", "url": "https://acme.atlassian.net/browse/SHOP-200"},
        ]), encoding="utf-8")
        with contextlib.chdir(self.ios), mock.patch("sys.stdin", io.StringIO(out)):
            code, text, err = run("change-log", "render", "--stories", str(stories))
        self.assertEqual((code, err), (0, ""), text)
        self.assertIn("2026-12-11T16:00:00Z", text)
        self.assertIn("<https://github.com/acme/shop-ios/releases/tag/v2.0>", text)
        self.assertIn("&lt;b&gt;Show the fee&lt;/b&gt;", text)
        self.assertIn("<https://acme.atlassian.net/browse/SHOP-123>", text)
        self.assertIn("**SHOP-124:** Tracker lookup unverified.", text)
        self.assertNotIn("Unrelated story", text)
        self.assertEqual(self.git(self.ios, "status", "--porcelain"), "")
        self.assertEqual(self.branches(), branches)
        self.assertTrue((self.ios / ".claude/skills/tug-change-log/SKILL.md").is_file())


if __name__ == "__main__":
    unittest.main()
