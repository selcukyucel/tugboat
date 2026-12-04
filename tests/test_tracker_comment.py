import os
import unittest
from unittest import mock

from tugboat import pretool

from test_knowledge import GITHUB_TOKEN
from test_pretool import HookCommandTests


def decide(tool, tool_input, surface="claude"):
    payload = {"tool_name": tool, "tool_input": tool_input, "cwd": "/tmp"}
    if surface == "claude":
        payload["transcript_path"] = "/tmp/t.jsonl"
    return pretool.decide(payload, mock.Mock(), mock.Mock(), lambda folder: None)


GITHUB_COMMENT = ("mcp__github__add_issue_comment", {"owner": "acme", "repo": "shop-ios", "issue_number": 311, "body": "Gap list:\n- no acceptance criteria"})
JIRA_COMMENT = ("mcp__atlassian__addCommentToJiraIssue", {"cloudId": "x", "issueIdOrKey": "SHOP-123", "commentBody": "QA handoff: see the checks."})


class NameTests(unittest.TestCase):
    def test_tools_are_sorted_by_what_they_do_to_the_tracker(self):
        for action, names in (
            (pretool.COMMENT, ("mcp__github__add_issue_comment", "mcp__github__update_issue_comment", "mcp__atlassian__addCommentToJiraIssue", "jira_add_comment", "github-mcp-server-add_issue_comment")),
            (pretool.TRACKER_WRITE, (
                "mcp__github__issue_write", "mcp__github__sub_issue_write", "mcp__github__assign_copilot_to_issue", "mcp__github__delete_issue_comment",
                "mcp__atlassian__transitionJiraIssue", "mcp__atlassian__editJiraIssue", "mcp__atlassian__createJiraIssue", "mcp__atlassian__addWorklogToJiraIssue",
                "jira_transition_issue", "jira_update_issue", "mcp__github__update_project_item", "mcp__github__projects_write",
            )),
            (pretool.TRACKER_READ, (
                "mcp__github__list_issues", "mcp__github__issue_read", "mcp__github__search_issues", "mcp__github__get_issue_comments", "mcp__github__list_issue_types",
                "mcp__atlassian__getJiraIssue", "mcp__atlassian__searchJiraIssuesUsingJql", "mcp__atlassian__getTransitionsForJiraIssue", "mcp__atlassian__lookupJiraAccountId",
            )),
            (None, ("Write", "Edit", "Bash", "Read", "mcp__github__create_pull_request", "mcp__github__add_comment_to_pending_review", "mcp__atlassian__createConfluencePage")),
        ):  # fmt: skip
            for name in names:
                with self.subTest(name=name):
                    self.assertEqual(pretool.tracker_action(name), action)
        self.assertEqual(pretool.tracker_action("mcp__github__issue"), pretool.TRACKER_UNKNOWN)
        # A read reaches the check as before: not at all.
        self.assertIsNone(pretool.kind_of("mcp__github__list_issues"))
        self.assertEqual(pretool.kind_of("mcp__github__add_issue_comment"), "tracker")


class DecideTests(unittest.TestCase):
    def test_each_comment_is_asked_about_on_claude_code_and_shows_where_it_goes(self):
        asked = decide(*GITHUB_COMMENT)
        self.assertEqual(asked.action, pretool.ASK)
        self.assertEqual(asked.reason, 'Tugboat: this posts one comment on acme/shop-ios#311 in the tracker, where the team reads it. The developer confirms each comment. It begins: "Gap list: - no acceptance criteria"')
        self.assertIn("one comment on SHOP-123", decide(*JIRA_COMMENT).reason)

    def test_on_copilot_no_comment_is_posted_by_the_agent(self):
        for tool, tool_input in (GITHUB_COMMENT, JIRA_COMMENT):
            refused = decide(tool, tool_input, "copilot")
            self.assertEqual(refused.action, pretool.DENY)
            self.assertIn("cannot ask the developer to confirm each comment", refused.reason)
            self.assertIn("they post it themselves", refused.reason)

    def test_a_transition_an_assignment_or_a_field_change_is_denied_everywhere(self):
        for tool, tool_input in (
            ("mcp__atlassian__transitionJiraIssue", {"issueIdOrKey": "SHOP-123", "transition": {"id": "31"}}),
            ("mcp__github__issue_write", {"method": "update", "owner": "acme", "repo": "shop-ios", "issue_number": 311, "assignees": ["pat-dev"]}),
            ("mcp__atlassian__editJiraIssue", {"issueIdOrKey": "SHOP-123", "fields": {"labels": ["x"]}}),
            ("mcp__github__update_project_item", {"item_id": 1, "field": "Status", "value": "Done"}),
        ):
            for surface in ("claude", "copilot"):
                with self.subTest(tool=tool, surface=surface):
                    refused = decide(tool, tool_input, surface)
                    self.assertEqual(refused.action, pretool.DENY)
                    self.assertIn("The agent writes comments to the tracker and nothing else", refused.reason)

    def test_a_comment_with_a_secret_is_denied_and_the_secret_is_not_repeated(self):
        tool, tool_input = GITHUB_COMMENT
        refused = decide(tool, {**tool_input, "body": f"The CI token is {GITHUB_TOKEN}"})
        self.assertEqual(refused.action, pretool.DENY)
        self.assertIn("what would be sent to the tracker", refused.reason)
        self.assertNotIn(GITHUB_TOKEN, refused.reason)

    def test_a_tracker_tool_whose_name_says_nothing_is_asked_about_or_denied(self):
        self.assertEqual(decide("mcp__github__issue", {}).action, pretool.ASK)
        self.assertEqual(decide("mcp__github__issue", {}, "copilot").action, pretool.DENY)


class ShellTests(unittest.TestCase):
    def test_tracker_commands_in_a_shell_follow_the_same_rules(self):
        for command, action in (
            ("gh issue comment 311 --body 'Gap list'", pretool.COMMENT),
            ("cd app && gh issue comment 311 -R acme/shop-ios --body-file gap.md", pretool.COMMENT),
            ("gh api repos/acme/shop-ios/issues/311/comments -f body=hi", pretool.COMMENT),
            ("jira issue comment add SHOP-123 'QA handoff'", pretool.COMMENT),
            ("acli jira workitem comment create --key SHOP-123 --body hi", pretool.COMMENT),
            ("gh issue edit 311 --add-assignee pat-dev", pretool.TRACKER_WRITE),
            ("gh issue close 311", pretool.TRACKER_WRITE),
            ("gh issue comment 311 --edit-last --body x", pretool.TRACKER_WRITE),
            ("gh project item-edit --id X --field-id Y --single-select-option-id Z", pretool.TRACKER_WRITE),
            ("gh api -X PATCH repos/acme/shop-ios/issues/311 -f state=closed", pretool.TRACKER_WRITE),
            ("gh api graphql -f query='mutation { closeIssue(input: {}) { clientMutationId } }'", pretool.TRACKER_WRITE),
            ("jira issue move SHOP-123 'In Review'", pretool.TRACKER_WRITE),
            ("jira issue assign SHOP-123 pat", pretool.TRACKER_WRITE),
            ("acli jira workitem transition --key SHOP-123 --status Done", pretool.TRACKER_WRITE),
            ("gh issue view 311 --comments", None),
            ("gh issue list --assignee @me", None),
            ("gh api repos/acme/shop-ios/issues/311/comments", None),
            ("gh pr comment 12 --body hi", None),
            ("jira issue view SHOP-123", None),
            ("echo 'gh issue close 311'", None),
        ):
            with self.subTest(command=command):
                self.assertEqual(pretool.shell_tracker_action(command), action)

    def test_a_shell_comment_is_asked_about_and_a_shell_transition_denied(self):
        self.assertEqual(decide("Bash", {"command": "gh issue comment 311 --body hi"}).action, pretool.ASK)
        self.assertEqual(decide("Bash", {"command": "gh issue comment 311 --body hi"}, "copilot").action, pretool.DENY)
        self.assertEqual(decide("Bash", {"command": "jira issue move SHOP-123 Done"}).action, pretool.DENY)
        self.assertEqual(decide("Bash", {"command": "gh issue view 311"}).action, pretool.ALLOW)


class HookTests(HookCommandTests):
    """The whole hook, as the agent tools call it, in an app repo that is set up."""

    def test_the_hook_asks_about_a_comment_and_denies_a_transition(self):
        tool, tool_input = GITHUB_COMMENT
        code, output, _ = self.call({"hook_event_name": "PreToolUse", "cwd": os.fspath(self.ios), "tool_name": tool, "tool_input": tool_input, "transcript_path": "/x.jsonl"})
        self.assertEqual((code, output["hookSpecificOutput"]["permissionDecision"]), (0, "ask"))
        code, output, _ = self.call({"hook_event_name": "PreToolUse", "cwd": os.fspath(self.ios), "tool_name": "mcp__atlassian__transitionJiraIssue", "tool_input": {"issueIdOrKey": "SHOP-1"}})
        self.assertEqual(output["permissionDecision"], "deny")
        code, output, _ = self.call({"hook_event_name": "PreToolUse", "cwd": os.fspath(self.ios), "tool_name": "mcp__github__list_issues", "tool_input": {"owner": "acme"}})
        self.assertEqual((code, output), (0, None))  # a read passes at once


del HookCommandTests  # its own tests run in test_pretool

if __name__ == "__main__":
    unittest.main()
