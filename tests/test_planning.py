import unittest

from tugboat import refinement, relatedbugs, stories, storyreport
from tugboat.errors import DataError

from test_formats import PROFILE
from test_stories import JIRA
from test_storyreport import GITHUB, LINK, SPRINT, TEAM

KEY = "SHOP-1"
PLAN = {"key": KEY, "title": "Delivery fee", "description": "Show the fee at checkout.",
        "criteria": "- iOS shows the total.\n- Android shows the total.\n- Include tax.",
        "links": [], "platforms": ["iOS", "Android"], "components": ["Checkout", "Tax"]}
FILE = {"repo": "acme/shop-ios", "path": "Shop/Fee.swift"}
SEARCH = {"key": KEY, "title": "Delivery fee at checkout", "components": ["Checkout"],
          "files": [FILE], "links": [LINK], "complete": True}
BUG = {"key": "SHOP-2", "issue_type": "Bug", "title": "Total mismatch", "state": "done"}


class SprintTests(unittest.TestCase):
    def render(self, *items, **extra):
        data = {"tracker": "jira", "user": "pat", "board": "Mobile", "complete": True, "stories": list(items), **extra}
        return storyreport.render(TEAM, PROFILE, "sprint", data, day="2026-12-12")

    def test_fractional_points_and_remaining_budget(self):
        report = self.render({**SPRINT, "points": 0.1}, {**SPRINT, "key": "SHOP-2", "category": "done", "points": 0.2},
                             {**SPRINT, "key": "SHOP-3", "points": 0}, {**SPRINT, "key": "SHOP-4", "assignees": [], "points": 9},
                             capacity=1)
        self.assertIn("assigned 0.3 | completed 0.2 | remaining 0.1", report)
        self.assertIn("Unallocated capacity: 0.7", report)
        self.assertIn("Capacity after completed work: 0.8", report)
        self.assertNotIn("Missing estimates", report)

    def test_partial_or_missing_estimates_never_imply_available_capacity(self):
        for report in (self.render(SPRINT, capacity=10), self.render({**SPRINT, "points": 2}, complete=False, capacity=10),
                       self.render({**SPRINT, "sprints": None}, capacity=10)):
            self.assertIn("unverified", report)
            self.assertNotIn("Unallocated capacity", report)
        overloaded = self.render(SPRINT, {**SPRINT, "key": "SHOP-2", "points": 5}, capacity=3)
        self.assertIn("Missing estimates: SHOP-1", overloaded)
        self.assertIn("exceeds capacity by 2 points", overloaded)

    def test_missing_board_suppresses_sprint_budget_and_end_but_keeps_issue_deadlines(self):
        for scope in ({}, {"board": None}, {"board": "unknown"}, {"board": "Unverified"}):
            data = {"tracker": "jira", "user": "pat", "complete": True, "capacity": 10, "end": "2026-12-10",
                    "stories": [{**SPRINT, "points": 0, "due": "2026-12-11"}], **scope}
            result = storyreport.render(TEAM, PROFILE, "sprint", data, day="2026-12-12", sprint="Next")
            self.assertIn("Sprint capacity unverified", result)
            self.assertIn("Sprint deadline unverified", result)
            self.assertIn("overdue since 2026-12-11", result)
            self.assertNotIn("Unallocated capacity", result)
            self.assertNotIn("sprint deadline passed", result)

    def test_multiple_active_sprints_do_not_share_a_deadline_or_capacity(self):
        also = {"name": "Another", "state": "active"}
        story = {**SPRINT, "points": 4, "sprints": [*SPRINT["sprints"], also]}
        report = self.render(story, capacity=1, end="2026-12-10")
        self.assertIn("assigned 4", report)
        self.assertIn("Select one active sprint", report)
        self.assertNotIn("At risk", report)

    def test_only_unfinished_issues_get_deadline_risks(self):
        issue = {**SPRINT, "due": "2026-12-11", "links": [LINK]}
        report = self.render(issue, end="2026-12-14")
        for reason in ("At risk: blocked", "overdue since 2026-12-11", "two calendar days or less"):
            self.assertIn(reason, report)
        for category in ("done", None):
            self.assertNotIn("At risk", self.render({**issue, "category": category}, end="2026-12-10"))
        self.assertIn("after sprint end", self.render({**SPRINT, "due": "2026-12-25"}, end="2026-12-20"))
        self.assertIn("sprint deadline passed", self.render(SPRINT, end="2026-12-11"))
        self.assertIn("due soon", self.render({**SPRINT, "due": "2026-12-12"}))

    def test_invalid_dates_and_estimates(self):
        for n in (True, -1, "5", [], float("inf"), float("nan")):
            with self.assertRaises(DataError):
                self.render({**SPRINT, "points": n})
            with self.assertRaises(DataError):
                self.render(SPRINT, capacity=n)
        with self.assertRaises(DataError):
            self.render(SPRINT, end="2026-02-30")
        with self.assertRaises(DataError):
            self.render({**SPRINT, "due": "tomorrow"})

    def test_estimate_stays_in_the_local_list(self):
        saved = stories.check({**JIRA, "stories": [{**JIRA["stories"][0], "points": 0}]}, "jira")
        restored = stories._from_json(stories._to_json(saved))
        self.assertIn("[points: 0]", stories.render(restored, list(restored.stories)))
        self.assertNotIn("points", restored.stories[0].record["story"])


class RefinementTests(unittest.TestCase):
    def review(self, **changes):
        return refinement.review(PROFILE, KEY, {**PLAN, **changes}, split=True)

    def test_split_one_dimension_and_account_for_shared_criteria(self):
        report = self.review(links=[{**LINK, "kind": "subtask"}])
        self.assertIn("Check existing subtasks before splitting: SHOP-2", report)
        self.assertIn("iOS — Delivery fee (criteria 1)", report)
        self.assertIn("Android — Delivery fee (criteria 2)", report)
        self.assertIn("cover criteria 3", report)
        self.assertNotIn("- Tax", report)
        self.assertIn("- Checkout", self.review(platforms=["Android"]))

    def test_distinguish_missing_and_unknown_inputs(self):
        self.assertIn("Missing acceptance criteria", self.review(criteria=""))
        self.assertIn("Acceptance criteria unverified", self.review(criteria=None))
        self.assertIn("Missing description", self.review(description=""))
        self.assertIn("Description unverified", self.review(description=None))
        self.assertIn("unconfigured", refinement.review({**PROFILE, "tracker": {"kind": "jira"}}, KEY, PLAN))
        self.assertIn("Keep one story", self.review(platforms=["iOS"], components=[], criteria="Show the fee."))
        self.assertIn("Criterion 2 —", self.review(platforms=[], components=[]))

    def test_conflicts_vague_language_duplicates_and_prerequisites(self):
        report = self.review(criteria="- Must show the fee.\n- Must not show the fee.\n- Respond quickly.\n- TBD", links=[LINK])
        for text in ("Possible conflict", "quickly", "placeholder", "Prerequisite SHOP-2 is open"):
            self.assertIn(text, report)
        self.assertNotIn("Proposed subtasks", report)
        self.assertIn("repeat the same requirement", self.review(criteria="- Show fee\n- SHOW FEE."))

    def test_github_task_list_and_jira_rich_text(self):
        gh = {**GITHUB, "tracker": {"kind": "github-projects", "criteria_source": {"kind": "task-list", "name": "body"}}}
        key = "acme/shop-ios#3"
        result = refinement.review(gh, key, {"key": key, "title": "Fee", "description": "- [ ] Include tax.\n- Ignore me"})
        self.assertIn("1. Include tax.", result)
        self.assertNotIn("Ignore me", result)
        doc = {"version": 1, "type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "Include tax."}]}]}
        self.assertIn("1. Include tax.", self.review(criteria=doc))

    def test_refuse_mismatched_or_ambiguous_inputs(self):
        for change in ({"key": "SHOP-2"}, {"platforms": ["IOS", "ios"]}, {"criteria": 1}, {"title": "a\nb"}):
            with self.assertRaises(DataError):
                self.review(**change)


class RelatedBugTests(unittest.TestCase):
    def find(self, *bugs, **extra):
        return relatedbugs.find(PROFILE, KEY, {**SEARCH, "bugs": list(bugs), **extra})

    def test_rank_links_files_components_and_titles(self):
        text = self.find({**BUG, "key": "SHOP-3", "components": ["CHECKOUT"]},
                           {**BUG, "key": "SHOP-4", "files": [FILE]}, BUG,
                           {**BUG, "key": "SHOP-5", "title": "Checkout delivery fee"})
        order = [text.index(key) for key in ("SHOP-2", "SHOP-4", "SHOP-3", "SHOP-5")]
        self.assertEqual(order, sorted(order))
        for evidence in ("direct issue link", "same file", "component checkout", "title terms", "(done)"):
            self.assertIn(evidence, text)

    def test_no_self_match_unverified_defect_or_cross_repository_path(self):
        report = self.find({**BUG, "key": KEY}, {**BUG, "issue_type": "Story"},
                           {**BUG, "key": "SHOP-3", "files": [{**FILE, "repo": "acme/shop-android"}]}, complete=False)
        self.assertIn("Partial search", report)
        self.assertIn("Excluded 1", report)
        self.assertIn("No supported match", report)

    def test_github_label_and_reverse_link(self):
        key = "acme/shop-ios#55"
        bug = {"key": "acme/shop-android#2", "title": "Rounding error", "labels": ["Bug"],
               "links": [{"key": key, "kind": "related", "state": "open"}]}
        result = relatedbugs.find(GITHUB, key, {"key": key, "title": "Delivery fee", "complete": True, "bugs": [bug]})
        self.assertIn("acme/shop-android#2 (unknown)", result)
        self.assertIn("direct issue link", result)

    def test_reject_invalid_data_and_outside_scope(self):
        with self.assertRaises(DataError):
            self.find(BUG, BUG)
        for change in ({"labels": False}, {"files": [{**FILE, "path": "../outside"}]}, {"files": [{**FILE, "repo": "other/repo"}]}):
            with self.assertRaises(DataError):
                self.find({**BUG, **change})
        scoped = {**PROFILE, "tracker": {"kind": "jira", "jira_projects": ["SHOP"]}}
        with self.assertRaises(DataError):
            relatedbugs.find(scoped, KEY, {**SEARCH, "bugs": [{**BUG, "key": "OTHER-1"}]})
