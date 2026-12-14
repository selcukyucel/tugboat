import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import mock

from tugboat import acceptance, note_evidence, recordstore, recordverify
from tugboat.strict_json import pretty_json

from test_decisions import record, team
from test_knowledge import note
from test_records import CHECKS_REPORT
from test_rules import RuleCase
from test_taskstate import made

APP = "acme/shop-ios"
FILE = "Shop/App.swift"
NAME = "login.md"
STORY = {"tracker": "github-projects", "key": f"{APP}#311"}
SOURCE = {"kind": "task-list", "name": "Acceptance criteria"}


class NoteWatchTests(RuleCase):
    def cmd(self, *args, code=0):
        result, out, err = self.tug(self.ios, "notes", *args)
        self.assertEqual(result, code, (out, err))
        return out + err

    def commit(self, file, text):
        target = self.ios / file
        target.parent.mkdir(exist_ok=True, parents=True)
        target.write_text(text, encoding="utf-8")
        self.git(self.ios, "add", file)
        return self.git(self.ios, "commit", "-qm", f"Update {file}")

    def publish(self, entries):
        self.adopt((note_evidence.FILE, pretty_json({"schema": note_evidence.SCHEMA, "repos": [APP], "notes": entries})))
        self.instructions(self.ios)

    def test_dependency_and_team_decision_changes_withhold_only_affected_note(self):
        other_path = "Sources/Menu/Menu.swift"
        self.commit(other_path, "let menu = 1\n")
        self.commit("Shop/Package.swift", "// dependency setup\n")
        self.adopt(note(NAME, "Login path", [FILE]), note("menu.md", "Menu path", [other_path]))
        self.instructions(self.ios)
        entries = json.loads(self.cmd("--snapshot", NAME, FILE))
        entries.update(json.loads(self.cmd("--snapshot", "menu.md", other_path)))
        self.publish(entries)
        self.assertIn("Login path", self.cmd(FILE))
        self.assertIn("Menu path", self.cmd(other_path))

        (self.ios / "Shop/Package.swift").write_text("// unsaved change\n", encoding="utf-8")
        self.assertIn("watched input could not be verified", self.cmd("--show", NAME, code=1))
        self.assertIn("Menu path", self.cmd(other_path))
        self.git(self.ios, "restore", "--", "Shop/Package.swift")

        self.commit("Shop/Package.resolved", '{"pins":[]}\n')
        self.assertIn("dependency manifests or lockfiles changed", self.cmd("--show", NAME, code=1))
        self.assertIn("Menu path", self.cmd(other_path))
        self.git(self.ios, "switch", "--quiet", "--detach", "HEAD^")

        self.adopt(team(record(1, "New login choice", paths=("Shop/**",))))
        self.instructions(self.ios)
        self.assertIn("applicable team rules or accepted decisions changed", self.cmd("--show", NAME, code=1))
        self.assertIn("Menu path", self.cmd(other_path))

    def test_tracker_read_invalidates_criteria_and_review_deadline_is_effective(self):
        self.assertEqual(self.tug(self.ios, "profile", "set-criteria", "--kind", SOURCE["kind"],
                                  "--name", SOURCE["name"], "--yes")[0], 0)
        self.merge()
        self.adopt(note(NAME, "Login path", [FILE]))
        self.instructions(self.ios)
        state = SimpleNamespace(task=STORY, history=())
        acceptance.compare(self.ios, state, ["Retry a request three times."], source=SOURCE)
        entries = json.loads(self.cmd("--snapshot", NAME, "--story", STORY["key"], "--criteria", FILE))
        self.publish(entries)
        self.assertIn("Login path", self.cmd(FILE))
        self.assertIn(f"acceptance criteria for {STORY['key']}", self.cmd("--inspect", FILE))
        acceptance.compare(self.ios, state, ["- [x] Retry a request three times."], source=SOURCE)
        self.assertIn("Login path", self.cmd(FILE))
        acceptance.compare(self.ios, state, ["Do not retry."], source=SOURCE)
        self.assertIn("the watched acceptance criteria changed", self.cmd("--show", NAME, code=1))
        refreshed = json.loads(self.cmd("--snapshot", NAME, "--review-by", "2000-01-01", FILE))
        self.assertNotEqual(refreshed[NAME]["tracker_inputs"]["criteria"], entries[NAME]["tracker_inputs"]["criteria"])
        acceptance.unavailable(self.ios, STORY)
        self.assertIn("watched input could not be verified", self.cmd("--show", NAME, code=1))
        self.publish(refreshed)
        self.assertIn("the review date is due", self.cmd("--show", NAME, code=1))

    def test_a_watched_passing_check_requires_published_evidence_and_rechecks_new_results(self):
        self.adopt(note(NAME, "Login path", [FILE]))
        self.instructions(self.ios)
        commit = self.git(self.ios, "rev-parse", "HEAD")
        today = datetime.now(timezone.utc).date().isoformat()
        passing = made(CHECKS_REPORT, 5, day=today, task=STORY, repo=APP, commit=commit)
        failed = made(CHECKS_REPORT, 6, day=today, task=STORY, repo=APP, commit=commit,
                      checks=[{"name": "build", "status": "failed", "summary": "Build failed.", "seconds": 5}])
        args = ("--snapshot", NAME, "--story", STORY["key"], "--check", "build", FILE)
        with mock.patch.object(recordverify, "load") as read:
            read.return_value = recordverify.Checked(recordstore.Listing((passing,), ()), ())
            self.assertIn("needs a published passing result", self.cmd(*args, code=1))
            read.return_value = recordverify.Checked(read.return_value.listing, (), frozenset({passing.path}))
            entries = json.loads(self.cmd(*args))
        self.publish(entries)
        with mock.patch.object(recordverify, "load") as read:
            read.return_value = recordverify.Checked(recordstore.Listing((passing,), ()), (), frozenset({passing.path}))
            self.assertIn("Login path", self.cmd(FILE))
            read.return_value = recordverify.Checked(recordstore.Listing((passing, failed), ()), (), frozenset({passing.path}))
            self.assertIn("watched check changed", self.cmd("--show", NAME, code=1))
