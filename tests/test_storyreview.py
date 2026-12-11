import unittest

from tugboat import profile, storyreview, taskstate, trace
from tugboat.address import parse_team_repo_address
from tugboat.errors import DataError

from test_formats import PROFILE


class ReadinessTests(unittest.TestCase):
    def review(self, links, **extra):
        return storyreview.inspect(PROFILE, "SHOP-123", {"key": "SHOP-123", "links": links, **extra})

    def test_only_open_incoming_dependencies_are_gaps(self):
        report = self.review([
            {"key": "SHOP-1", "kind": "blocked-by", "state": "open"},
            {"key": "SHOP-2", "kind": "depends-on", "state": "unknown"},
            {"key": "SHOP-3", "kind": "blocked-by", "state": "done"},
            {"key": "SHOP-4", "kind": "blocks", "state": "open"},
            {"key": "SHOP-5", "kind": "related", "state": "open"},
            {"key": "SHOP-6", "kind": "depends-on", "state": "open"},
        ])
        self.assertIn("Open prerequisites: SHOP-1, SHOP-6.", report)
        self.assertIn("Unverified prerequisites: SHOP-2.", report)
        self.assertIn("SHOP-3 (done)", report)
        self.assertIn("Blocks: SHOP-4 (open)", report)
        self.assertIn("Related: SHOP-5 (open)", report)
        self.assertIn("unverified", self.review(None))
        self.assertNotIn("No open prerequisites", self.review(None))
        self.assertIn("No open prerequisites", self.review([]))

    def test_hierarchy_is_not_a_dependency(self):
        links = [{"key": f"SHOP-{n}", "kind": kind, "state": "open"}
                 for n, kind in enumerate(("epic", "parent", "subtask", "subtask"), 1)]
        report = self.review(links)
        self.assertIn("Epic: SHOP-1 (open)", report)
        self.assertIn("Parent: SHOP-2 (open)", report)
        self.assertIn("Subtask: SHOP-3 (open), SHOP-4 (open)", report)
        self.assertIn("No open prerequisites", report)

    def test_mapping_uses_only_configured_repositories(self):
        result = self.review([], labels=["repo:ios"], components=["Android"], repos=["acme/test-api"])
        self.assertIn("Candidates for ios: acme/shop-ios.", result)
        self.assertIn("Candidates for android: acme/shop-android.", result)
        self.assertIn("Outside the project profile: acme/test-api.", result)
        self.assertIn("Affected repositories: unclear", self.review([], components=["Android TV"]))
        self.assertIn("Named repository: acme/shop-ios", self.review([], repos=["Acme/SHOP-ios"]))
        extra = {**PROFILE["app_repos"][0], "github": "acme/delivery-ios"}
        multi = {**PROFILE, "app_repos": [*PROFILE["app_repos"], extra]}
        result = storyreview.inspect(multi, "SHOP-1", {"key": "SHOP-1", "links": [], "platforms": ["iOS"]})
        self.assertIn("acme/delivery-ios, acme/shop-ios. Confirm which apply.", result)

    def test_github_origin_is_distinct_from_affected_repositories(self):
        github = profile.with_choices(PROFILE, tracker="github-projects")
        key = "acme/shop-ios#4"
        result = storyreview.inspect(github, key, {
            "key": key, "links": [{"kind": "parent", "key": "acme/shop-android#3", "state": "unknown"}],
            "repos": ["acme/shop-android"],
        })
        self.assertIn("Issue repository: acme/shop-ios.", result)
        self.assertIn("Named repository: acme/shop-android.", result)
        self.assertIn("Parent: acme/shop-android#3 (unknown)", result)

    def test_untrusted_relationships_and_out_of_scope_inputs_are_refused(self):
        link = {"kind": "depends-on", "state": "open", "key": "SHOP-99"}
        for links in ([link, link], [{**link, "key": "SHOP-123"}], [{**link, "key": "acme/shop-ios#9"}],
                      [{**link, "kind": "delete"}], [{**link, "state": "ready"}], [{**link, "comment": "hi"}]):
            with self.subTest(links=links), self.assertRaises(DataError):
                self.review(links)
        with self.assertRaises(DataError):
            storyreview.inspect(profile.with_jira_projects(PROFILE, "APP"), "SHOP-1", {"key": "SHOP-1", "links": []})
        with self.assertRaises(DataError):
            storyreview.inspect(PROFILE, "SHOP-1", {"key": "SHOP-2", "links": []})
        with self.assertRaises(DataError):
            self.review([], repos=["../outsider"])


class TraceTests(unittest.TestCase):
    remote = parse_team_repo_address("https://github.com/acme/shop-ios")

    def test_jira_key_boundaries(self):
        for text in ("SHOP-123", "feature/shop-123-fee", "See https://example.atlassian.net/browse/SHOP-123"):
            self.assertEqual(trace.check(text, "SHOP-123", self.remote), "matches")
        for text in ("SHOP-1234", "OTHER-123", "SHOP-123abc", "MYSHOP-123"):
            self.assertNotEqual(trace.check(text, "SHOP-123", self.remote), "matches")

    def test_issue_numbers_are_scoped_to_the_application_repository(self):
        key = "acme/shop-ios#311"
        for text in ("Fixes #311", "Work on #311.", "ACME/shop-ios#311", "https://github.com/acme/shop-ios/issues/311"):
            self.assertEqual(trace.check(text, key, self.remote), "matches")
        self.assertEqual(trace.check("feature/#311-fee", key, self.remote, branch=True), "matches")
        self.assertEqual(trace.check("feature/issue-311-pay", key, self.remote, branch=True), "matches")
        self.assertEqual(trace.check("Fixes #311", "acme/shop-android#311", self.remote), "different story reference")
        for text in ("Fixes #3110", "acme/shop-android#311", "Merge pull request #311", "A change (#311)", "PR #311", "A change (#311)\n\nBody",
                     "https://github.com/acme/shop-ios/pull/311", "https://example.org/acme/shop-ios/issues/311"):
            self.assertNotEqual(trace.check(text, key, self.remote), "matches")


class CriteriaTests(unittest.TestCase):
    def test_the_digest_uses_the_same_comparison_as_task_history(self):
        original = taskstate.criteria_digest(["- [ ] One.", "Two"])
        self.assertEqual(original, taskstate.criteria_digest([" TWO ", "- [x] one"]))
        for texts in ([], ["One"], ["One", "Two", "Three"], ["One", "Two", "Two"], ["One", "Two dollars"]):
            self.assertNotEqual(original, taskstate.criteria_digest(texts))


if __name__ == "__main__":
    unittest.main()
