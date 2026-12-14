"""Phase 7 accepts only merged work and checks reuse across independent local homes."""

import json
from unittest import mock

from test_bootstrap import BootstrapCase, CART, OLD, NEW
from test_init import TEAM, to_contract_2

from tugboat import bootstrap, paths, team_repo
from tugboat import bootstrap_coordination as coordination
from tugboat import bootstrap_history as ledger
from tugboat import bootstrap_source as source
from tugboat.errors import DataError
from tugboat.gitrun import GitError

A = CART+"Load.swift"
B = "Sources/Payment/Pay.swift"
RISK = "try! parse()\n"
APP = "acme/shop-ios"


class HistoryTests(BootstrapCase):
    def accept(self, run, *flags):
        old = set(self.proposals())
        self.cmd("propose", run, *(flags or ("--baseline-only",)), answers=["y"])
        branch, = set(self.proposals()) - old
        self.merge(branch)
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)

    def test_merged_coverage_reused_across_two_homes_and_repeat_is_distinct(self):
        self.commit({A: RISK, B: NEW})
        key = self.plan()
        run = self.start(key, "--limit", "1")
        self.cmd("resume", run, answers=["y"])
        self.cmd("review", run, answers=["ready", "Cart team", "y", "reject"])
        before = set(self.proposals())
        self.cmd("propose", run, answers=["n"])
        self.assertEqual(set(self.proposals()), before)
        self.accept(run, "--finding", source.digest([APP, A, False, "forced error handling"])[:16])
        name = ledger.location(APP, 1)
        data = json.loads((self.work/name).read_text())
        self.assertEqual(data["requester"], "pat-dev")
        self.assertEqual([e["kind"] for e in data["events"]], ["started", "paused", "resumed", "completed"])
        self.assertTrue(all(e["at"].endswith("Z") for e in data["events"]))
        self.assertNotIn(B, str(data))
        self.assertNotIn(RISK, str(data))
        for name in ("peer1", "peer2"):
            self.use_home(name)
            peer = self.tmp/(name+"-ios")
            self.git(self.tmp, "clone", "--quiet", str(self.ios), str(peer))
            self.git(peer, "remote", "set-url", "origin", "git@github.com:acme/shop-ios.git")
            self.ok(peer, "--yes", "--team-repo", TEAM)
            self.assertIn("Forced error handling", self.tug(peer, "notes", A)[1])
            self.assertFalse((peer / ".tugboat/team" / ledger.ROOT).exists())
            code, out, err = self.tug(peer, "bootstrap", "status")
            self.assertEqual(code, 0, err)
            self.assertIn("Accepted "+run, out)
            with mock.patch.object(bootstrap, "inspect_packet", side_effect=AssertionError("duplicate scan")):
                with mock.patch.object(self, "ios", peer):
                    other = self.plan()
                    self.assertIn("Accepted run "+run, self.cmd("start", other))
        self.use_home("home")
        again = self.start(self.plan(), "--repeat", "--limit", "1")
        self.assertNotEqual(run, again)
        self.cmd("cancel", again, answers=["y"])
        out = self.cmd("history")
        self.assertIn("Accepted "+run, out)
        self.assertIn("cancelled", out)
        self.assertNotIn("Accepted "+again, out)

    def test_selective_refresh_preserves_earlier_events_and_scope(self):
        self.commit({A: OLD, B: NEW})
        first = self.start(self.plan())
        self.accept(first)
        previous = (self.work/ledger.location(APP, 1)).read_bytes()
        self.commit({A: NEW})
        with mock.patch.object(bootstrap, "inspect_packet", wraps=bootstrap.inspect_packet) as inspect:
            second = self.start(self.plan())
            self.assertEqual([f["path"] for c in inspect.call_args_list for f in c.args[3]], [A])
        self.assertIn("carried forward", self.cmd("preview", second))
        self.accept(second)
        entry = json.loads((self.work/ledger.location(APP, 2)).read_text())
        self.assertEqual((entry["analysed"], entry["carried"]), (1, 2))
        self.assertEqual(entry["previous"], first)
        third = self.start(self.plan("--path", CART.rstrip("/")))
        self.accept(third)
        self.assertEqual(previous, (self.work/ledger.location(APP, 1)).read_bytes())
        out = self.cmd("status")
        self.assertIn("Accepted "+second+" · whole app", out)
        self.assertIn("Accepted "+third+" · Sources/Cart", out)
        self.assertNotIn("Accepted "+first, out)
        self.assertIn("Accepted "+first, self.cmd("history"))
        self.assertIn("Accepted run "+third, self.cmd("start", self.plan("--path", "Sources/Cart")))
        self.assertIn("Accepted run "+second, self.cmd("start", self.plan()))
        self.start(self.plan("--history", "0"))

    def test_unmerged_branch_and_reservation_do_not_count_as_acceptance(self):
        self.commit({A: RISK})
        key = self.plan()
        plan = bootstrap.load(next((paths.tug_home()/"bootstrap").rglob("plan-*.json")))
        ctx = source.context(self.ios)
        with coordination.coordinate(ctx, plan, True, False):
            self.assertIn("reserved", self.cmd("start", key, answers=["y"], code=1))
        self.assertFalse(any("tug/scan-" in name for name in self.proposals()))
        run = self.start(key, "--claim")
        self.assertFalse(any("tug/scan-" in name for name in self.proposals()))
        self.cmd("propose", run, "--baseline-only", answers=["y"])
        self.assertNotIn("Accepted "+run, self.cmd("history"))
        self.cmd("discard", run, answers=["y"])
        out = self.cmd("start", key, answers=["y"], code=1)
        self.assertIn("existing proposal branch", out)
        branch, = [name for name in self.proposals() if name.startswith("tug/bootstrap-")]
        review = dict(headRefName=branch, state="CLOSED", number=19, isCrossRepository=False)
        with mock.patch.object(coordination.signing, "gh_program", return_value="gh"), \
             mock.patch.object(coordination, "run_process", return_value=json.dumps([review])):
            out = self.cmd("history", "--remote")
            self.assertIn("closed without merge", out)
            self.assertIn("/pull/19", out)
            other = self.start(key)
        self.assertNotEqual(other, run)
        self.assertNotIn("Accepted "+run, self.cmd("history"))

    def test_offline_private_scan_and_failed_attempt(self):
        self.commit({A: RISK})
        key = self.plan()
        with mock.patch.object(coordination, "git", side_effect=GitError("ls-remote", "offline")):
            self.assertIn("Cannot reserve", self.cmd("start", key, "--claim", answers=["y"], code=1))
            with mock.patch.object(bootstrap, "inspect_packet", side_effect=DataError("broken packet")):
                out = self.cmd("start", key, answers=["y"], code=1)
                self.assertIn("Remote activity unknown", out)
        run = next((paths.tug_home()/"bootstrap").rglob("run-*.json"))
        key = bootstrap.load(run)["id"]
        self.assertIn("failed", self.cmd("history"))
        self.cmd("propose", key, "--baseline-only", code=1)
        self.cmd("resume", key, answers=["y"])
        self.accept(key)
        self.assertIn("resumed", self.cmd("history"))

    def test_contract_upgrade_corrupt_records_and_rewritten_history(self):
        self.commit({A: RISK})
        run = self.start(self.plan())
        self.accept(run)
        to_contract_2(self)
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        self.assertIn("Accepted "+run, self.cmd("history"))
        path = ledger.location(APP, 1)
        data = json.loads((self.work/path).read_text())
        for change in ({"extra": "unexpected"}, {"run": "bad"}, {"scope": "../outside"}, {"eligible": 0},
                       {"schema": "tug.bootstrap-history/2"}, {"events": []}, {"previous": run}):
            (self.work/path).write_text(json.dumps(dict(data, **change)))
            self.assertTrue(team_repo.check_team_repo(self.work).errors, change)
        self.push(path, json.dumps(dict(data, requester="another-person")))
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        self.assertIn("history changed", self.cmd("history", code=1))

    def test_scoped_guidance_change_and_dependency_change(self):
        self.commit({A: RISK, B: NEW})
        self.accept(self.start(self.plan()))
        self.push("knowledge/pay.md", "---\ntitle: Payment\nowner: Test\nrepo: acme/shop-ios\n"
                  'paths: ["Sources/Payment/**"]\nlast_verified: 2026-12-01\n---\n\nCheck totals.\n')
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        out = self.cmd("plan")
        self.assertIn("Changed team guidance", out)
        self.assertIn("Reassess Sources/Payment", out)
        self.assertNotIn("Reassess Sources/Cart", out)
        self.commit({"Sources/Package.resolved": "{}\n"})
        self.assertIn("Dependency files changed", self.cmd("plan"))

    def test_explicit_reassessment_keeps_the_edited_note_and_unrelated_notes(self):
        self.commit({A: RISK, B: RISK})
        run = self.start(self.plan())
        self.cmd("review", run, answers=["ready", "Cart team", "y", "ready", "Pay team", "y"])
        key = source.digest([APP, A, False, "forced error handling"])[:16]
        other = source.digest([APP, B, False, "forced error handling"])[:16]
        self.accept(run, "--finding", key, "--finding", other)
        path = f"knowledge/bootstrap/{key}.md"
        other_path = self.work/f"knowledge/bootstrap/{other}.md"
        untouched = other_path.read_bytes()
        self.push(path, (self.work/path).read_text()+"\nHuman advice stays here.\n")
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        self.commit({A: "\n"+RISK})
        refresh = self.start(self.plan())
        self.assertIn("To reassess", self.cmd("review", refresh, answers=[]))
        self.assertIn("No verified notes", self.cmd("propose", refresh))
        preview = self.cmd("review", refresh, "--finding", key, answers=["edit", "Exercise the failure path.", "y"])
        self.assertIn("Human advice stays here.", preview)
        self.accept(refresh, "--finding", key)
        text = (self.work/path).read_text()
        for part in ("Human advice stays here.", "L1-1", "L2-2", "Exercise the failure path.", "Cart team"):
            self.assertIn(part, text)
        self.assertEqual(untouched, other_path.read_bytes())

    def test_real_merge_commit_is_the_acceptance_and_legacy_drafts_have_no_invented_dates(self):
        self.commit({A: RISK})
        first = self.start(self.plan())
        path = next((paths.tug_home()/"bootstrap").rglob(f"run-{first}.json"))
        data = bootstrap.load(path)
        del data["events"]
        bootstrap.save(path, data)
        self.cmd("propose", first, "--baseline-only", code=1)
        self.cmd("review", first, answers=["ready", "Cart", "y"])
        self.assertIn("Notes only", self.cmd("propose", first, answers=["n"]))
        second = self.start(self.plan(), "--repeat")
        old = set(self.proposals())
        self.cmd("propose", second, "--baseline-only", answers=["y"])
        branch, = set(self.proposals()) - old
        self.git(self.work, "fetch", "-q", "origin", branch)
        self.git(self.work, "merge", "--no-ff", "-m", "Merge pull request #16 from acme/"+branch, "FETCH_HEAD")
        self.git(self.work, "push", "-q", "origin", "HEAD:main")
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        self.assertIn(self.git(self.work, "rev-parse", "HEAD"), self.cmd("history"))
        self.assertIn("/pull/16", self.cmd("history"))

    def test_unchanged_module_can_still_expose_a_mixed_approach(self):
        self.commit({A: OLD, B: OLD})
        self.accept(self.start(self.plan()))
        self.commit({A: NEW})
        run = self.start(self.plan())
        self.assertIn("unresolved", self.cmd("preview", run))
        self.assertIn("Blocked", self.cmd("review", run, answers=[]))
        self.assertIn("carried forward", self.cmd("preview", run))
        self.commit({A: OLD})
        self.assertIn("Changed history", self.cmd("plan"))

    def test_screened_input_does_not_cause_an_endless_scan_or_hide_missing_coverage(self):
        self.commit({A: RISK, B: "// generated by build\n"})
        self.accept(self.start(self.plan()))
        self.assertIn("excluded 2", self.cmd("history"))
        self.assertIn("Accepted run", self.cmd("start", self.plan()))
        self.commit({A: NEW})
        self.assertIn("Check the full scope", self.cmd("plan"))
