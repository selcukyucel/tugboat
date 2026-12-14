"""Bootstrap review uses real disposable team branches. Only a simulated human merges."""

import re
from datetime import date
from unittest import mock

from test_bootstrap import CART, NEW, OLD, BootstrapCase
from test_decisions import BODY, record, team
from test_init import IOS_FILES, TEAM

from tugboat import bootstrap, bootstrap_history, note_evidence, paths
from tugboat.strict_json import pretty_json

LOAD = CART + "Load.swift"
RISK = "try! parse()\n"
VERIFY = ["ready", "Cart team", "y"]


class ReviewTests(BootstrapCase):
    def scan(self, text=RISK):
        self.commit({LOAD: text})
        return self.start(self.plan("--path", CART.rstrip("/")))

    def ids(self, run):
        return re.findall(r"Finding ([a-f0-9]{16}) ", self.cmd("review", run, "--list"))

    def test_verified_bootstrap_note_carries_evidence_in_its_team_proposal(self):
        self.push(note_evidence.FILE, pretty_json(dict(schema=note_evidence.SCHEMA, repos=["acme/shop-ios"], notes={})))
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        run = self.scan()
        key, = self.ids(run)
        before = set(self.proposals())
        self.cmd("review", run, answers=["edit", "First reviewed explanation.", "Cart team", "y"])
        self.cmd("propose", run, answers=["y"])
        branch, = set(self.proposals()) - before
        name = f"bootstrap/{key}.md"
        self.assertIn(note_evidence.FILE, self.git(self.remote, "diff", "--name-only", "main", branch))
        self.merge(branch)
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        self.assertIn("First reviewed explanation.", self.tug(self.ios, "notes", "--show", name)[1])
        self.assertIn("Accepted run " + run, self.cmd("start", self.plan("--path", CART.rstrip("/"))))
        (self.ios / LOAD).write_text(NEW, encoding="utf-8")
        self.assertNotIn("Forced error handling", self.tug(self.ios, "notes", LOAD)[1])
        again = self.scan("// revised implementation\n" + RISK)
        self.assertIn(key, self.ids(again))
        self.cmd("review", again, "--finding", key, answers=["edit", "Second reviewed explanation.", "y"])
        before = set(self.proposals())
        self.cmd("propose", again, "--finding", key, answers=["y"])
        branch, = set(self.proposals()) - before
        self.merge(branch)
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        active = self.tug(self.ios, "notes", "--show", name)[1]
        self.assertIn("Second reviewed explanation.", active)
        self.assertNotIn("First reviewed explanation.", active)

    def test_selection_merge_distribution_and_human_edits(self):
        run = self.scan(OLD + RISK)
        first, second = self.ids(run)
        before = set(self.proposals())
        self.cmd("review", run, answers=["reject", "edit", "Check the failure callback.", "Cart team", "y"])
        self.assertIn("reject", self.cmd("review", run, "--list"))
        self.cmd("propose", run, "--finding", first, "--finding", second, code=1, answers=["y"])
        self.cmd("propose", run, code=1)
        self.cmd("propose", run, answers=["n"])
        self.assertEqual(set(self.proposals()), before)
        out = self.cmd("propose", run, answers=["y"])
        self.assertIn("Open it here", out)
        branch, = set(self.proposals()) - before
        path = f"knowledge/bootstrap/{second}.md"
        history = bootstrap_history.location("acme/shop-ios", 1)
        self.assertEqual(self.git(self.remote, "diff", "--name-only", "main", branch).splitlines(), [history, path])
        note = self.git(self.remote, "show", f"{branch}:{path}")
        for word in (LOAD, "Cart team", "Check the failure callback.", date.today().isoformat(),
                     "L2-2", self.git(self.ios, "rev-parse", "HEAD")):
            self.assertIn(word, note)
        for private in ("loadCart", "try!", run, "pat-dev", "actor", "audit"):
            self.assertNotIn(private, note)
        self.assertIn("absent from fetched main", self.cmd("status"))
        self.assertIn("No verified notes", self.cmd("propose", run, answers=[]))
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        self.assertNotIn("Forced error handling", self.tug(self.ios, "notes", LOAD)[1])
        self.merge(branch)
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        self.assertIn("matches fetched main", self.cmd("status"))
        self.assertIn("Forced error handling", self.tug(self.ios, "notes", LOAD)[1])
        self.assertNotIn("Forced error handling", self.tug(self.ios, "notes", "Other.swift")[1])
        with mock.patch.object(bootstrap, "inspect_packet", side_effect=AssertionError("no new scan")):
            for name in ("reader", "other"):
                self.use_home(name)
                peer = self.app(name+"-ios", IOS_FILES, "acme/shop-ios")
                self.ok(peer, "--yes", "--team-repo", TEAM)
                self.assertEqual((peer/".tugboat/team"/path).read_text().strip(), note)
                self.assertIn("Forced error handling", self.tug(peer, "notes", LOAD)[1])
        self.use_home("home")
        self.push(path, note.replace("Check the failure callback.", "Keep this human edit.") + "\n")
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        self.assertIn("different on fetched main", self.cmd("status"))
        again = self.start(self.plan("--path", "Sources"))
        self.assertIn("possible duplicate", self.cmd("review", again, answers=["reject"]))
        self.assertEqual(set(self.proposals()) - before, {branch})

    def test_remote_moved_during_review(self):
        run = self.scan()
        before = self.proposals()
        self.cmd("review", run, answers=VERIFY)
        self.push("README.md", "Team guidance changed\n")
        self.assertIn("team revision", self.cmd("propose", run, answers=["y"], code=1))
        self.assertEqual(before, self.proposals())
        self.cmd("review", run, code=1)
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        self.cmd("propose", run, code=1)

    def test_private_answers_and_split_by_path(self):
        self.commit({LOAD: OLD, CART+"B.swift": NEW})
        run = self.start(self.plan())
        self.assertIn("Blocked", self.cmd("review", run, answers=[]))
        self.cmd("clarify", run, answers=["unknown"])
        self.assertIn("Blocked", self.cmd("review", run, answers=[]))
        self.cmd("clarify", run, answers=["new", "async", "A private migration plan"])
        a, b = self.ids(run)
        self.cmd("review", run, answers=VERIFY + ["quit"])
        self.cmd("review", run, answers=VERIFY)
        out = self.cmd("propose", run, "--finding", b, answers=["n"])
        self.assertIn("callback", out)
        self.assertIn("No team preference", out)
        for private in ("private migration", "B.swift", a):
            self.assertNotIn(private, out)

    def test_decisions_conflicts_and_migration_scope(self):
        self.push(*team(record(1, "Cart choice", status="accepted", paths=("Sources/Cart/**",),
                               body=BODY.replace("Swift Testing for new unit tests.", "Use async for new cart requests."))))
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        run = self.scan(OLD+NEW)
        out = self.cmd("review", run, answers=VERIFY)
        for word in ("DEC-0001 (accepted)", "prefers async", "callback", "maintenance", "conversion"):
            self.assertIn(word, out)
        self.push(*team(record(2, "Other direction", status="accepted", paths=("Sources/Cart/**",),
                               body=BODY.replace("Swift Testing for new unit tests.", "Use callbacks for new cart requests."))))
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        run = self.start(self.plan())
        self.assertIn("conflicting guidance", self.cmd("review", run, answers=[]))
        self.assertIn("No verified notes", self.cmd("propose", run, answers=[]))

    def test_defer_decline_revisit_and_recheck_source(self):
        run = self.scan()
        key, = self.ids(run)
        self.cmd("review", run, answers=["defer"])
        self.cmd("review", run, answers=["ready", "Cart team", "n"])
        self.assertIn("No verified notes", self.cmd("propose", run))
        self.cmd("review", run, "--finding", key, answers=VERIFY)
        self.cmd("review", run, "--finding", key, answers=["reject"])
        self.cmd("review", run, answers=[])
        self.cmd("review", run, "--finding", key, answers=VERIFY)
        self.commit({LOAD: NEW})
        self.assertIn("source snapshot changed", self.cmd("propose", run, code=1, answers=["y"]))

    def test_partial_run_invalid_lines_and_changed_review(self):
        self.commit({LOAD: RISK, "Sources/Other/B.swift": RISK})
        run = self.start(self.plan("--path", "Sources"), "--limit", "1")
        self.cmd("review", run, code=1)
        self.cmd("resume", run, answers=["y"])
        self.cmd("review", run, answers=VERIFY+["reject"])
        packet = next((paths.tug_home()/"bootstrap").rglob(run+"-0.packet"))
        data = bootstrap.load(packet)
        row = data["files"][0]["rows"][0]
        row["risk"] = "Different risk."
        bootstrap.save(packet, data)
        self.assertIn("evidence or guidance changed", self.cmd("propose", run, code=1))
        row["end"] = 100
        bootstrap.save(packet, data)
        self.assertIn("cited source lines", self.cmd("review", run, code=1))
