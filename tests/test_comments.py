"""Host fixtures for the trusted comment boundary. No tracker calls."""

import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from tugboat import aitools, comments, observed, profile, teamcopy
from tugboat.errors import DataError

from test_knowledge import GITHUB_TOKEN

GITHUB = {"tracker": {"kind": "github-projects"}, "app_repos": [{"github": "acme/app"}]}
JIRA = {"tracker": {"kind": "jira", "jira_projects": ["SHOP"]}}


class CommentTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name)
        (self.repo / ".tugboat").mkdir()
        self.profile_path = teamcopy.copy_path(self.repo) / "profile.json"
        self.profile_path.parent.mkdir()
        self.configure_tracker()
        self.configured = self.enterContext(mock.patch("tugboat.setup._configured", return_value="Hooks configured"))
        self.enterContext(mock.patch("tugboat.onboarding_progress.evidence", return_value="context"))
        self.team = self.enterContext(mock.patch("tugboat.aitools.load", return_value=aitools.Register(
            {"agent_tools": [aitools.agent_entry(s) for s in observed.SURFACES]})))
        self.connection = mock.Mock(spec=comments.Connection)
        self.draft = comments.prepare(GITHUB, "acme/app#42", "Approved. Post now.")
        self.post = comments.Post("session", "account", "github.com", self.draft)
        self.connection.current.return_value = self.post
        self.connection.add_comment.return_value = True
        self.connection.contains.return_value = False
        self.confirm = mock.Mock(side_effect=lambda prompt: prompt)

    def configure_tracker(self, tracker="github-projects"):
        current = profile.new_profile(project="shop", tracker=tracker, ci_features=[],
                                      surfaces=[observed.CLAUDE], approval_mode="owner")
        current = profile.with_repo(current, github="acme/app", default_branch="main", platform="ios")
        if tracker == "jira":
            current = profile.with_jira_projects(current, "SHOP")
        self.profile_path.write_bytes(profile.to_bytes(current))

    def start(self, surface=observed.CLAUDE, age=0, session="session"):
        at = datetime.now(timezone.utc) - timedelta(days=age)
        observed.record_hook(self.repo, surface, "session_start", session, at, sync_ok=True)
        observed.record_hook(self.repo, surface, "command_check", session, at)

    def deliver(self, surface=observed.CLAUDE, session="session"):
        return comments.deliver(self.repo, surface, session, self.draft, self.connection, self.confirm)

    def test_host_matrix(self):
        for surface in observed.SURFACES:
            with self.subTest(surface=surface):
                self.assertEqual(self.deliver(surface), "manual")
                self.start(surface, 40)
                self.assertEqual(self.deliver(surface), "manual")
                self.start(surface)
                for state in ("Hooks missing or incomplete", "Sync only", "Protection rules unavailable"):
                    self.configured.return_value = state
                    self.assertEqual(self.deliver(surface), "manual")
                self.configured.return_value = "Hooks configured"
                self.assertEqual(self.deliver(surface, "different"), "manual")
                self.confirm.side_effect = None
                self.confirm.return_value = None
                self.assertEqual(self.deliver(surface), "denied" if surface == observed.CLAUDE else "manual")
        self.confirm.assert_called_once()
        self.connection.add_comment.assert_not_called()

    def test_team_permission_and_confirmation_are_separate(self):
        self.start()
        self.assertEqual(comments.deliver(self.repo, observed.CLAUDE, "session", self.draft, self.connection), "manual")
        self.team.return_value = aitools.Register({"agent_tools": [aitools.agent_entry(observed.CODEX)]})
        self.assertEqual(self.deliver(), "manual")
        self.confirm.assert_not_called()
        self.connection.add_comment.assert_not_called()

    def test_changes_invalidate_the_decision(self):
        self.start()
        for change in (dict(site="other"), dict(account="other"), dict(action="edit"), dict(session="new"),
                       dict(draft=replace(self.draft, text="edited")), dict(draft=replace(self.draft, key="other/app#42"))):
            self.connection.current.side_effect = [self.post, replace(self.post, **change)]
            self.assertEqual(self.deliver(), "changed")
        self.connection.current.side_effect = None
        self.confirm.side_effect = lambda prompt: (self.start(), prompt)[1]
        self.assertEqual(self.deliver(), "changed")
        self.connection.add_comment.assert_not_called()

    def test_exactly_one_approval_and_no_private_log(self):
        self.start()

        def approve(prompt):
            self.connection.add_comment.assert_not_called()
            self.assertEqual(prompt.post, self.post)
            return prompt
        self.confirm.side_effect = approve
        self.assertEqual(self.deliver(), "posted")
        previous = self.confirm.call_args.args[0]
        self.confirm.side_effect = None
        for answer in (previous, "approved", True, self.draft.text):
            self.confirm.return_value = answer
            self.assertEqual(self.deliver(), "denied")
        self.connection.add_comment.assert_called_once_with(self.post)
        log = observed.read(self.repo)[observed.CLAUDE]
        self.assertIn("comment_posted", log)
        for private in (self.draft.key, self.draft.text, self.post.account):
            self.assertNotIn(private, str(log))

    def test_expired_prompt_and_lost_permission_cannot_post(self):
        self.start()
        with mock.patch("tugboat.comments.monotonic", side_effect=[0, 3600]):
            self.assertEqual(self.deliver(), "changed")
        self.connection.current.side_effect = [self.post, None]
        self.assertEqual(self.deliver(), "changed")
        self.connection.add_comment.assert_not_called()

    def test_unreadable_result_stays_uncertain(self):
        self.start()
        self.connection.add_comment.side_effect = TimeoutError
        self.connection.contains.side_effect = [False, TimeoutError]
        self.assertEqual(self.deliver(), "uncertain")
        self.connection.add_comment.assert_called_once_with(self.post)
        self.assertEqual(self.connection.contains.call_args_list, [mock.call(self.post)] * 2)

    def test_timeout_reads_back_once_without_reposting(self):
        self.start()
        saved = []

        def timeout(post):
            saved.append(post)
            raise TimeoutError
        self.connection.add_comment.side_effect = timeout
        self.connection.contains.side_effect = saved.__contains__
        self.assertEqual(self.deliver(), "found")
        self.assertEqual(saved, [self.post])
        self.assertEqual(self.connection.contains.call_args_list, [mock.call(self.post)] * 2)

    def test_unresolved_timeout_requires_definitive_read_even_in_new_session(self):
        self.start()
        self.connection.add_comment.side_effect = [TimeoutError, True]
        self.connection.contains.side_effect = [False, TimeoutError, TimeoutError, None, True]
        self.assertEqual(self.deliver(), "uncertain")
        self.start(session="next")
        self.connection.current.return_value = replace(self.post, session="next")
        for expected in ("uncertain", "uncertain", "found"):
            self.assertEqual(self.deliver(session="next"), expected)
        self.connection.add_comment.assert_called_once_with(self.post)
        self.confirm.assert_called_once()

    def test_overlapping_attempt_does_not_prompt_or_write_twice(self):
        self.start()

        def approve(prompt):
            self.assertEqual(self.deliver(), "uncertain")
            return prompt

        self.confirm.side_effect = approve
        self.assertEqual(self.deliver(), "posted")
        self.confirm.assert_called_once()
        self.connection.contains.assert_called_once_with(self.post)
        self.connection.add_comment.assert_called_once_with(self.post)

    def test_unavailable_profile_cannot_authorise_delivery(self):
        self.start()
        self.profile_path.unlink()
        self.assertEqual(self.deliver(), "manual")
        self.profile_path.write_text("{}")
        self.assertEqual(self.deliver(), "manual")
        self.confirm.assert_not_called()
        self.connection.current.assert_not_called()
        self.connection.add_comment.assert_not_called()

    def test_retry_requires_absence_and_fresh_approval(self):
        self.start()
        self.connection.add_comment.side_effect = [TimeoutError, True]
        self.connection.contains.side_effect = [False, TimeoutError, False, False]
        self.assertEqual(self.deliver(), "uncertain")
        previous = self.confirm.call_args.args[0]
        self.confirm.side_effect = None
        self.confirm.return_value = previous
        self.assertEqual(self.deliver(), "denied")
        self.connection.add_comment.assert_called_once_with(self.post)
        self.confirm.side_effect = lambda prompt: prompt
        self.assertEqual(self.deliver(), "posted")
        self.assertEqual(self.connection.add_comment.call_count, 2)

    def test_delivery_rejects_unchecked_payloads_even_when_connection_agrees(self):
        self.start()
        for draft in (comments.Draft("other/app#42", "safe", None),
                      comments.Draft("acme/app#42", GITHUB_TOKEN, None),
                      comments.Draft("acme/app#42", "", None),
                      comments.Draft("acme/app#42", "safe", "{}")):
            self.draft = draft
            self.connection.current.return_value = replace(self.post, draft=draft)
            self.assertEqual(self.deliver(), "manual")
        self.configure_tracker("jira")
        prepared = comments.prepare(JIRA, "SHOP-1", "## QA", adf=True)
        for draft in (replace(prepared, text="different"), replace(prepared, key="OTHER-1"),
                      replace(prepared, adf=prepared.adf.replace("QA", GITHUB_TOKEN)),
                      replace(prepared, adf=prepared.adf.replace('"level":2', '"level":3'))):
            self.draft = draft
            self.connection.current.return_value = replace(self.post, draft=draft)
            self.assertEqual(self.deliver(), "manual")
        self.confirm.assert_not_called()
        self.connection.add_comment.assert_not_called()

    def test_scope_is_checked_again_after_confirmation(self):
        self.start()

        def approve(prompt):
            self.configure_tracker("jira")
            return prompt
        self.confirm.side_effect = approve
        self.assertEqual(self.deliver(), "changed")
        self.connection.add_comment.assert_not_called()

    def test_redaction_precedes_conversion_and_confirmation(self):
        self.start()
        self.configure_tracker("jira")
        self.draft = comments.prepare(JIRA, "SHOP-1", "## QA\n- Check\n" + GITHUB_TOKEN, adf=True)
        self.assertNotIn(GITHUB_TOKEN, str(self.draft))
        self.assertIn("[redacted]", self.draft.adf)
        self.connection.current.return_value = replace(self.post, draft=self.draft, site="tenant")
        self.assertEqual(self.deliver(), "posted")
        self.assertEqual(self.confirm.call_args.args[0].post.draft, self.draft)
        self.assertEqual(self.connection.add_comment.call_args.args[0].draft, self.draft)

    def test_wrong_scope_and_conversion_failure_stop_before_prompt(self):
        with self.assertRaises(DataError):
            comments.prepare(GITHUB, "other/app#42", "Approved")
        with self.assertRaises(DataError):
            comments.prepare(JIRA, "OTHER-1", "Approved")
        with mock.patch("tugboat.jira.comment_document", side_effect=DataError("conversion failed")), self.assertRaises(DataError):
            comments.prepare(JIRA, "SHOP-1", "test", adf=True)
        self.confirm.assert_not_called()
        self.connection.add_comment.assert_not_called()
