import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_cli import run
from tugboat import apprepo, finding_routes, interview
from tugboat.gitrun import git


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class InterviewTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        patcher = patch.dict(os.environ, {"TUG_HOME": str(self.base / "home")})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.app = self.base / "app"
        self.app.mkdir()
        git("init", "-q", cwd=self.app)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.app)

    def cmd(self, *words, code=0):
        found, out, err = run("bootstrap", "interview", *words)
        self.assertEqual(found, code, out + err)
        self.assertNotIn("internal error", err)
        return out + err

    def give(self, *answers, scope="app", name="default", extra=()):
        options = [part for value in answers for part in ("--answer", value)]
        return self.cmd("--name", name, "--scope", scope, *options, *extra)

    def commit(self, **files):
        for name, text in files.items():
            write(self.app / name.replace("__", "/").replace("_dot_", "."), text)
        git("add", "-A", cwd=self.app)
        git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "code", cwd=self.app)

    def interactive(self, replies, *words):
        with patch("tugboat.prompts.interactive", return_value=True), patch("builtins.input", side_effect=replies):
            return self.cmd(*words)

    def test_founder_without_a_stack_gets_no_invented_requirements(self):
        out = self.give("team=solo", "platforms=unknown", "test_command=skip", "release_review=skip",
                        "sensitive_data=unknown")
        self.assertIn("Proposed resources — none yet", out)
        self.assertIn("Unanswered decisions: platforms, sensitive_data", out)
        record = interview.load("default")
        self.assertNotIn("ios_ui", interview.current(record))
        self.assertNotIn("owner", [q.id for q in interview.pending_questions(record)])

    def test_unknown_owner_leaves_a_proposal_pending_and_backtracking_is_local(self):
        out = self.give("team=team", "platforms=ios,android", "ios_ui=swiftui", "android_ui=compose",
                        "release_review=two", "owner=unknown")
        self.assertIn("iOS interface approach — pending, no owner", out)
        self.cmd("--answer", "owner=ana")
        self.cmd("--answer", "platforms=android")
        record = interview.load("default")
        self.assertEqual([p.question for p in interview.proposals(record)], ["android_ui", "release_review"])
        self.cmd("--answer", "platforms=ios,android")
        self.assertIn("ios_ui", interview.current(interview.load("default")))

    def test_templates_stay_suggestions_and_references_are_not_verified(self):
        self.give("team=solo", "release_review=template")
        for _ in range(2):
            self.assertIn("Release review — suggested example", self.cmd("show"))
        self.assertEqual(json.loads(self.cmd("export"))["findings"], [])
        self.cmd("--answer", "release_review=two", "--decided", "release_review=charter section 2")
        self.assertIn("decided, not verified per charter section 2", self.cmd("show"))
        self.assertIn("No template", self.cmd("--answer", "test_command=template", code=1))

    def test_export_is_accepted_by_finding_classification(self):
        self.give("team=solo", "platforms=ios", "ios_ui=uikit", "test_command=swift test")
        rows = finding_routes.finding_rows(json.loads(self.cmd("export")))
        parsed = [finding_routes.parse_finding(row, "acme/shop") for row in rows.values()]
        self.assertEqual({f.target for f in parsed}, {None, "command:test"})

    def test_organisation_before_team_reuses_shared_answers(self):
        out = self.give("platforms=ios", "tooling=codex", "release_review=two", "sensitive_data=payment",
                        "owner=ana", "security_owner=sec", scope="organisation", name="acme")
        self.assertIn("tug layer new organisation", out)
        out = self.give("team=teams", scope="product", name="shop", extra=("--from", "acme"))
        self.assertIn("release_review: Two reviewers (provisional choice) [from acme]", out)
        asked = [q.id for q in interview.pending_questions(interview.load("shop"))]
        self.assertNotIn("platforms", asked)
        self.assertIn("owner", asked)  # the Team owner is never assumed from the Organisation

    def test_interrupted_interview_resumes_and_back_changes_one_answer(self):
        out = self.interactive(["1", "1", "1", "stop"], "--name", "mine")
        self.assertIn("Saved. Continue", out)
        self.assertEqual(set(interview.load("mine")["answers"]), {"team", "platforms"})
        # ios_ui is next. Go back into the earlier session and choose Android instead.
        self.interactive(["back", "2", "stop"], "--name", "mine")
        record = interview.load("mine")
        self.assertEqual(record["answers"]["platforms"]["value"], ["android"])
        self.assertEqual(record["answers"]["team"]["value"], "solo")
        self.assertNotIn("ios_ui", interview.current(record))
        self.interactive(["unknown", "back", "3", "stop"], "--name", "mine")
        self.assertEqual(interview.load("mine")["answers"]["android_ui"]["value"], "both")
        self.assertFalse((self.app / apprepo.CONFIG).exists())

    def test_first_code_contradicting_the_plan_needs_a_decision(self):
        self.give("team=solo", "platforms=ios", "ios_ui=swiftui")
        self.assertIn("No commit yet", self.cmd("check", str(self.app)))
        self.cmd("handoff", str(self.app), code=1)
        self.cmd("handoff", str(self.app), "--yes")
        self.commit(View_dot_swift="import UIKit\n")
        out = self.cmd("check", code=1)
        self.assertIn("ios_ui: planned swiftui, code also shows uikit", out)
        self.assertEqual(interview.load("default")["answers"]["ios_ui"]["value"], "swiftui")
        self.assertEqual(len(interview.attached(self.app)), 1)
        self.assertIn("No open differences", self.cmd("check", "--resolve", "ios_ui=keep"))
        self.assertEqual(sorted(p.name for p in self.app.iterdir()), [".git", "View.swift"])

    def test_change_resolution_updates_the_answer(self):
        self.give("team=solo", "platforms=ios")
        self.commit(app__src__main__AndroidManifest_dot_xml="<manifest/>\n")
        self.cmd("check", str(self.app), code=1)
        self.cmd("check", str(self.app), "--resolve", "platforms=change")
        self.assertEqual(interview.load("default")["answers"]["platforms"]["value"], ["ios", "android"])

    def test_backend_code_and_unverifiable_choices_need_a_decision(self):
        out = self.give("team=solo", "platforms=ios", "architecture=No backend of our own")
        self.assertIn("Linked this interview", out)
        self.commit(server__package_dot_json='{"dependencies": {"express": "1"}}\n',
                    server__index_dot_js='require("express")\n')
        found, out, err = run("bootstrap", "plan", "--preview")
        self.assertEqual(found, 0, out + err)
        self.assertIn("2 choice(s) to decide", out)
        out = self.cmd("check", code=1)
        self.assertIn("platforms: planned ios, code also shows backend", out)
        self.assertIn("architecture: planned No backend of our own. Code cannot verify", out)
        self.assertIn("then check again", self.cmd("check", "--resolve", "architecture=change", code=1))
        self.cmd("check", "--resolve", "platforms=change", "--resolve", "architecture=keep")
        self.cmd("--answer", "architecture=One small service")
        self.assertIn("One small service", self.cmd("check", code=1))

    def test_swift_server_is_not_taken_for_an_ios_application(self):
        self.give("team=solo", "platforms=backend")
        self.commit(Package_dot_swift='// https://github.com/vapor/vapor\n', Server_dot_swift="import Vapor\n")
        self.assertIn("No open differences", self.cmd("check"))

    def test_suggestions_nobody_and_references_are_not_taken_as_decisions(self):
        out = self.give("team=team", "release_review=template")
        self.assertIn("suggested example, pending, no owner", out)
        self.assertIn("name a person", self.cmd("--answer", "owner=Nobody", code=1))
        self.assertIn("answer of your own", self.cmd("--answer", "owner=unknown", "--decided", "owner=charter", code=1))
        self.assertNotIn("owner", interview.load("default")["answers"])

    def test_without_a_terminal_it_names_the_next_question_and_discards_on_request(self):
        self.assertIn("name --scope", self.cmd(code=1))
        self.assertIn("--answer team=VALUE", self.cmd("--scope", "app"))
        self.cmd("discard", code=1)
        self.cmd("discard", "--yes")
        self.assertIsNone(interview.load("default"))


if __name__ == "__main__":
    unittest.main()
