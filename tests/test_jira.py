import io
import json
import unittest
from unittest import mock

from tugboat import acceptance, changelog, formats, jira, pretool, profile, stories
from tugboat.errors import DataError

from test_changelog import APP, GitHub, SINCE, UNTIL
from test_formats import PROFILE
from test_knowledge import GITHUB_TOKEN
from test_sync import run
from test_tracker_comment import JIRA_COMMENT, decide


def doc(*blocks):
    return {"type": "doc", "version": 1, "content": list(blocks)}


def text(words):
    return {"type": "text", "text": words}


def paragraph(words):
    return {"type": "paragraph", "content": [text(words)]}


def heading(words):
    return {"type": "heading", "attrs": {"level": 2}, "content": [text(words)]}


class ProjectTests(unittest.TestCase):
    def test_selection_is_optional_in_both_profiles_and_survives_criteria_changes(self):
        v2 = {**PROFILE, "schema": "tug.profile/2", "minimum_versions": {"tugboat": "0.60.0"}}
        del v2["minimum_tool_version"]
        for original in (PROFILE, v2):
            with self.subTest(schema=original["schema"]):
                self.assertEqual(formats.validate_profile(original), original)
                self.assertTrue(stories.jql(original["tracker"]).startswith("assignee"))
                scoped = profile.with_jira_projects(original, "SHOP,app2")
                self.assertEqual(profile.with_jira_projects(scoped, "all"), original)
                changed = profile.with_criteria_source(scoped, kind="section", name="Acceptance")
                self.assertEqual(changed["tracker"]["jira_projects"], ["APP2", "SHOP"])
                self.assertEqual(profile.with_choices(changed, tracker="github-projects")["tracker"],
                                 {"kind": "github-projects", "criteria_source": None})

    def test_invalid_input_cannot_expand_the_search(self):
        for value in ("", "SHOP,", "shop,SHOP", "SHOP-1", 'SHOP") OR project in ("HR', "A", "１SHOP"):
            with self.subTest(value=value), self.assertRaises(DataError):
                profile.with_jira_projects(PROFILE, value)
        github = profile.with_choices(PROFILE, tracker="github-projects")
        with self.assertRaises(DataError):
            profile.with_jira_projects(github, "SHOP")
        with self.assertRaises(DataError):
            formats.validate_profile({**github, "tracker": {**github["tracker"], "jira_projects": ["SHOP"]}})
        with self.assertRaises(DataError):
            stories.jql(github["tracker"])

    def test_release_lookup_excludes_unrelated_jira_keys(self):
        github = GitHub()
        github.responses["pulls/9"]["body"] = "SHOP-124 and SHOPX-777"
        with mock.patch("tugboat.changelog.run_process", side_effect=github):
            data = changelog.collect("gh", APP, "jira", SINCE, UNTIL, jira_projects=["SHOP"])
        self.assertEqual([c["story_refs"] for c in data["releases"][0]["changes"]], [["SHOP-123"], ["SHOP-124"]])


class DocumentTests(unittest.TestCase):
    def extract(self, value, kind):
        source = {"kind": kind, "name": "Acceptance criteria"}
        words = jira.criteria_text(json.dumps(value), kind)
        return acceptance.extract(words, source)[0]

    def test_heading_and_tasks_keep_word_order_and_ignore_check_state(self):
        tasks = {"type": "taskList", "content": [
            {"type": "taskItem", "attrs": {"state": "DONE"}, "content": [
                text("Show "), {**text("fee"), "marks": [{"type": "strong"}]}, text(".")]},
            {"type": "taskItem", "attrs": {"state": "TODO"}, "content": [text("Round up.")]},
        ]}
        value = doc(paragraph("Intro"), heading("Acceptance criteria"), tasks, heading("Other"), paragraph("Ignore"))
        for kind in ("task-list", "section"):
            self.assertEqual(self.extract(value, kind), ["Show fee.", "Round up."])

    def test_bold_section_keeps_mixed_paragraphs_and_bullets(self):
        title = paragraph("Acceptance criteria")
        title["content"][0]["marks"] = [{"type": "strong"}]
        bullet = {"type": "bulletList", "content": [{"type": "listItem", "content": [paragraph("Two.")]}]}
        value = doc(title, paragraph("One."), bullet, heading("Notes"), paragraph("Ignore."))
        self.assertEqual(self.extract(value, "section"), ["One.", "Two."])

    def test_field_keeps_paragraphs_lists_and_nested_items(self):
        inside = {"type": "bulletList", "content": [{"type": "listItem", "content": [paragraph("Three.")]}]}
        outer = {"type": "orderedList", "content": [{"type": "listItem", "content": [
            paragraph("Two."), paragraph("More detail."), inside]}]}
        self.assertEqual(self.extract(doc(paragraph("One."), outer), "field"), ["One.", "Two. More detail.", "Three."])
        self.assertEqual(jira.criteria_text("{panel}Plain text{panel}", "field"), "{panel}Plain text{panel}")
        self.assertEqual(jira.criteria_text("1. First\n2. Second", "field"), "1. First\n2. Second")

    def test_invalid_documents_never_become_a_criterion(self):
        for value in ({"fields": {}}, {**doc(), "version": True}, doc({"type": "unsupported"}),
                      doc({"type": "paragraph", "content": "bad"}), doc({"type": "heading", "attrs": {"level": 7}})):
            with self.subTest(value=value), self.assertRaises(DataError):
                self.extract(value, "field")
        with self.assertRaises(DataError):
            jira.criteria_text('{"type":"doc","type":"doc"}', "section")

    def test_local_comment_conversion_and_confirmation(self):
        with mock.patch("sys.stdin", io.StringIO("## QA check\n- Show fee\n- Ask @pat\nDone")):
            code, out, err = run("stories", "comment-adf")
        self.assertEqual((code, err), (0, ""))
        body = json.loads(out)
        self.assertEqual([b["type"] for b in body["content"]], ["heading", "bulletList", "paragraph"])
        self.assertEqual(jira.document_text(body), "## QA check\n\n- Show fee\n\n- Ask @pat\n\nDone")
        tool, args = JIRA_COMMENT
        payload = {**args, "commentBody": body}
        decision = decide(tool, payload)
        self.assertEqual(decision.action, pretool.DENY)
        self.assertIn("Manual posting only", decision.reason)
        self.assertNotIn("QA check", decision.reason)
        self.assertEqual(decide(tool, payload, "copilot").action, pretool.DENY)

    def test_unsafe_comments_are_denied_even_across_formatting_boundaries(self):
        tool, args = JIRA_COMMENT
        with self.assertRaises(DataError):
            jira.comment_document(GITHUB_TOKEN)
        parts = [text(GITHUB_TOKEN[:10]), text(GITHUB_TOKEN[10:])]
        for body in (doc({"type": "paragraph", "content": parts}), doc({"type": "unknown"})):
            decision = decide(tool, {**args, "commentBody": body})
            self.assertEqual(decision.action, pretool.DENY)
            self.assertNotIn(GITHUB_TOKEN, decision.reason)


if __name__ == "__main__":
    unittest.main()
