import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from tugboat import records, stories
from tugboat.errors import DataError

from test_init import TEAM, InitCase

GITHUB = {
    "tracker": "github-projects",
    "user": "pat-dev",
    "stories": [
        {"key": "acme/shop-ios#311", "title": "Show the delivery fee", "url": "https://github.com/acme/shop-ios/issues/311", "epic": "Checkout", "milestone": "2.9", "status": "open"},
        {"key": "acme/shop-ios#400", "title": "Rounding for yen", "url": "https://github.com/acme/shop-ios/issues/400", "epic": "Checkout", "milestone": "3.0", "status": "open"},
        {"key": "acme/shop-android#12", "title": "Fee row on Android", "url": "https://github.com/acme/shop-android/issues/12", "epic": None, "milestone": "2.9", "status": "open"},
        {"key": "pat-dev/side-project#1", "title": "Not this project", "url": "https://github.com/pat-dev/side-project/issues/1", "epic": None, "milestone": None, "status": "open"},
    ],
}
JIRA = {
    "tracker": "jira",
    "user": "pat@example.invalid",
    "stories": [
        {"key": "SHOP-123", "title": "Show the delivery fee", "url": "https://acme.atlassian.net/browse/SHOP-123", "epic": "Checkout", "milestone": "2.9", "status": "In Progress"},
    ],
}
REPOS = ["acme/shop-ios", "acme/shop-android"]


class CheckTests(unittest.TestCase):
    def test_a_jira_story_and_a_github_issue_give_task_records_of_the_same_shape(self):
        github = stories.check(GITHUB, "github-projects", REPOS).stories[0].record
        jira = stories.check(JIRA, "jira").stories[0].record
        self.assertEqual(github, {"task": {"tracker": "github-projects", "key": "acme/shop-ios#311"}, "story": {"title": "Show the delivery fee", "url": "https://github.com/acme/shop-ios/issues/311", "epic": "Checkout", "milestone": "2.9"}})
        self.assertEqual(jira, {"task": {"tracker": "jira", "key": "SHOP-123"}, "story": {"title": "Show the delivery fee", "url": "https://acme.atlassian.net/browse/SHOP-123", "epic": "Checkout", "milestone": "2.9"}})
        for record in (github, jira):
            self.assertEqual(set(record), {"task", "story"})
            self.assertEqual(set(record["task"]), {"tracker", "key"})
            self.assertEqual(set(record["story"]), {"title", "url", "epic", "milestone"})
            # It is exactly what the first event of a task holds.
            self.assertEqual(records._task(record["task"], "task"), record["task"])
            self.assertEqual(records._story(record["story"], "story"), record["story"])

    def test_issues_of_repos_outside_the_profile_are_left_out_and_counted(self):
        saved = stories.check(GITHUB, "github-projects", REPOS)
        self.assertEqual([story.task["key"] for story in saved.stories], ["acme/shop-ios#311", "acme/shop-ios#400", "acme/shop-android#12"])
        self.assertEqual(saved.left_out, 1)

    def test_what_the_agent_hands_over_is_checked(self):
        for name, data, tracker, message in (
            ("another tracker", JIRA, "github-projects", "the stories are from Jira, and this project's tracker is GitHub Projects"),
            ("a bad Jira key", {**JIRA, "stories": [{**JIRA["stories"][0], "key": "shop 123"}]}, "jira", "key must be a Jira issue key"),
            ("a link with a sign-in", {**JIRA, "stories": [{**JIRA["stories"][0], "url": "https://me:pw@acme.atlassian.net/x"}]}, "jira", "must be an https address with no sign-in"),
            ("a title of two lines", {**JIRA, "stories": [{**JIRA["stories"][0], "title": "a\nb"}]}, "jira", "title must be one line"),
            ("a field nobody defined", {**JIRA, "stories": [{**JIRA["stories"][0], "assignee": "pat"}]}, "jira", "has unknown fields: assignee"),
            ("a key twice", {**JIRA, "stories": JIRA["stories"] * 2}, "jira", "must not repeat|duplicate|more than once"),
            ("too many", {**JIRA, "stories": [{**JIRA["stories"][0], "key": f"SHOP-{n}"} for n in range(1, 302)]}, "jira", "between 0 and 300 items"),
        ):
            with self.subTest(name=name), self.assertRaisesRegex(DataError, message):
                stories.check(data, tracker)


class ListTests(unittest.TestCase):
    def setUp(self):
        self.saved = stories.check(GITHUB, "github-projects", REPOS)._replace(retrieved_at="2026-12-03T09:00:00Z")
        self.now = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)

    def test_the_list_shows_its_age_and_each_story_with_epic_and_milestone(self):
        text = stories.render(self.saved, list(self.saved.stories), self.now)
        self.assertEqual(
            text,
            "Assigned stories of pat-dev in GitHub Projects, read 3 hours ago (3 December 2026, 09:00 UTC).\n"
            "3 stories.\n"
            "1. acme/shop-ios#311 - Show the delivery fee [epic: Checkout] [milestone: 2.9] [status: open]\n"
            "2. acme/shop-ios#400 - Rounding for yen [epic: Checkout] [milestone: 3.0] [status: open]\n"
            "3. acme/shop-android#12 - Fee row on Android [milestone: 2.9] [status: open]",
        )
        old = stories.render(self.saved, list(self.saved.stories), self.now + timedelta(days=2))
        self.assertIn("read 2 days ago (3 December 2026, 09:00 UTC). It is older than 24 hours: ask the agent to read the tracker again.", old)

    def test_the_developer_can_filter_by_epic_milestone_and_repo(self):
        def keys(**filters):
            return [story.task["key"] for story in stories.choose(self.saved, **filters)]

        self.assertEqual(keys(milestone="2.9"), ["acme/shop-ios#311", "acme/shop-android#12"])
        self.assertEqual(keys(epic="checkout"), ["acme/shop-ios#311", "acme/shop-ios#400"])
        self.assertEqual(keys(epic="checkout", milestone="3"), ["acme/shop-ios#400"])
        self.assertEqual(keys(repo="android"), ["acme/shop-android#12"])
        shown = stories.render(self.saved, stories.choose(self.saved, epic="nothing"), self.now)
        self.assertTrue(shown.endswith("0 of 3 shown.\nNo story matches."))
        self.assertEqual(stories.epics_and_milestones(self.saved), (["Checkout"], ["2.9", "3.0"]))

    def test_text_from_the_tracker_is_shown_as_one_clean_line(self):
        hostile = {**GITHUB, "stories": [{**GITHUB["stories"][0], "title": "Fee \u202eshown " + "x" * 280}]}
        saved = stories.check(hostile, "github-projects", REPOS)._replace(retrieved_at="2026-12-03T09:00:00Z")
        line = stories.render(saved, list(saved.stories), self.now).splitlines()[2]
        self.assertNotIn("\u202e", line)  # a mark that turns the text around is taken out
        self.assertTrue(line.startswith("1. acme/shop-ios#311 - Fee shown xxx") and "..." in line)  # and a long title is cut
        with self.assertRaisesRegex(DataError, "control characters"):
            stories.check({**GITHUB, "stories": [{**GITHUB["stories"][0], "title": "Fee\x1b[31m"}]}, "github-projects", REPOS)


class CommandTests(InitCase):
    def setUp(self):
        super().setUp()
        self.ok(self.ios, "--yes", "--team-repo", TEAM, "--tracker", "github-projects", "--approval", "owner")
        self.merge()
        self.add_android_to_profile()

    def add_android_to_profile(self):
        self.android = self.app("android", {"settings.gradle.kts": 'include(":app")\n', "app/src/main/AndroidManifest.xml": "<manifest/>\n"}, "acme/shop-android")
        self.ok(self.android, "--yes", "--team-repo", TEAM)
        self.merge()

    def stories_cli(self, *argv, stdin=None):
        if stdin is not None:
            given = self.tmp / "stories.json"
            given.write_text(stdin, encoding="utf-8")
            argv = (*argv, "--file", os.fspath(given))
        return self.tug(self.ios, "stories", *argv)

    def test_the_agent_saves_the_list_and_the_developer_lists_filters_and_shows(self):
        code, out, err = self.stories_cli("save", stdin=json.dumps(GITHUB))
        self.assertEqual((code, err), (0, ""), out)
        self.assertEqual(out, "Kept 3 assigned stories of pat-dev, read just now. 1 more are in repos that are not in the project profile, and were left out.\nEpics: Checkout\nMilestones: 2.9, 3.0\n")
        code, out, err = self.stories_cli("list", "--milestone", "2.9")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("read just now", out)
        self.assertIn("2 of 3 shown.\n1. acme/shop-ios#311", out)
        code, out, err = self.stories_cli("show", "ACME/shop-ios#311")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out)["task"], {"tracker": "github-projects", "key": "acme/shop-ios#311"})
        code, _, err = self.stories_cli("show", "acme/shop-ios#999")
        self.assertEqual(code, 1)
        self.assertIn("is not among the kept stories", err)

    def test_with_the_network_off_the_kept_list_shows_its_age(self):
        self.stories_cli("save", stdin=json.dumps(GITHUB))
        os.rename(self.remote, self.tmp / "unplugged.git")  # the team repo cannot be reached either
        later = datetime.now(timezone.utc) + timedelta(hours=30)
        with mock.patch("tugboat.stories.datetime") as clock:
            clock.now.return_value = later
            clock.fromisoformat = datetime.fromisoformat
            code, out, err = self.stories_cli("list")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("read 1 day ago", out)
        self.assertIn("It is older than 24 hours: ask the agent to read the tracker again.", out)
        self.assertIn("3 stories.", out)

    def test_a_list_from_the_wrong_tracker_is_refused_and_nothing_is_kept(self):
        code, _, err = self.stories_cli("save", stdin=json.dumps(JIRA))
        self.assertEqual(code, 1)
        self.assertIn("the stories were not kept: the stories are from Jira, and this project's tracker is GitHub Projects", err)
        code, _, err = self.stories_cli("list")
        self.assertIn("no assigned stories are kept on this machine yet. The skill `tug-pick-story` reads them", err)


if __name__ == "__main__":
    unittest.main()
