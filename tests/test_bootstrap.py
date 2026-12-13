"""Bootstrap scenarios use disposable checkouts, local Git remotes and a simulated local model."""

import json
import re
import stat
import unittest
from unittest import mock

from test_decisions import BODY, record, team
from test_taskstart import StartCase

from tugboat import bootstrap, hook, paths, sync
from tugboat import bootstrap_findings as findings
from tugboat import bootstrap_model as model
from tugboat import bootstrap_source as source
from tugboat.errors import DataError

OLD = "func loadCart(completion: @escaping (Int) -> Void) {}\n"
NEW = "func loadCart() async throws -> Int { 1 }\n"
CART = "Sources/Cart/"
TAG = "example:1"
MODELS = {"models": [{"name": TAG, "digest": "a"*64, "details": {"format": "gguf"}}]}


def report():
    return dict(kind="trap", title="Price may be cached", case="", variant="", line=1, end=1,
                observation="The price comes from a cache.", interpretation="Check freshness.",
                risk="The value may be stale.", action="Verify the timestamp.", check="Test offline.")


class BootstrapCase(StartCase):
    def cmd(self, *args, answers=None, code=0):
        result, out, err = self.tug(self.ios, "bootstrap", *args, answers=answers)
        self.assertEqual(result, code, (out, err))
        self.assertNotIn("internal error", err)
        return out + err

    def commit(self, files):
        for name, content in files.items():
            target = self.ios / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content)
        self.git(self.ios, "add", "Sources")
        self.git(self.ios, "commit", "-qm", "test snapshot")
        return self.git(self.ios, "rev-parse", "HEAD")

    def plan(self, *args):
        return re.search(r"Plan ([0-9a-f]{16}) ", self.cmd("plan", *args))[1]

    def start(self, key, *args):
        return re.search(r"Run ([0-9a-f]{16})\n", self.cmd("start", key, *args, answers=["y"]))[1]


class BootstrapTests(BootstrapCase):
    def test_pinned_snapshot_private_draft_and_no_publication(self):
        sha = self.commit({CART+"Load.swift": OLD + "try! parse()\n", CART+"Token.swift": "User: email\nAssistant: no\n",
                           "Sources/Generated/G.swift": OLD, CART+"Config.swift": 'let password = "never store this"',
                           CART+"Binary.swift": "a\x00b"})
        (self.ios / (CART+"Link.swift")).symlink_to("Load.swift")
        self.git(self.ios, "add", "Sources")
        self.git(self.ios, "commit", "-qm", "link")
        pinned = self.git(self.ios, "rev-parse", "HEAD")
        before = self.proposals()
        with mock.patch.object(model, "request", side_effect=AssertionError("no AI")), \
             mock.patch.object(source, "source", side_effect=AssertionError("no reads in plan")):
            key = self.plan("--path", "Sources")
        self.commit({CART+"Load.swift": NEW})
        (self.ios / (CART+"Load.swift")).write_text("local edits")
        (self.ios / (CART+"Other.swift")).write_text("untracked")
        original = self.git(self.ios, "status", "--porcelain")
        run = self.start(key)
        out = self.cmd("preview", run)
        for word in ("Forced error handling", "L2-2", "callback", pinned, "link or submodule", "restricted content", "partial"):
            self.assertIn(word, out)
        for word in (sha, "untracked", "local edits", "never store this", "User:"):
            self.assertNotIn(word, out)
        for file in (paths.tug_home() / "bootstrap").rglob("*"):
            if file.is_file():
                text = file.read_text()
                self.assertNotIn("try! parse()", text)
                self.assertNotIn("never store this", text)
                self.assertNotIn("User:", text)
                self.assertEqual(stat.S_IMODE(file.stat().st_mode) & 0o077, 0)
        self.assertEqual(original, self.git(self.ios, "status", "--porcelain"))
        self.assertEqual(self.proposals(), before)

    def test_pause_resume_duplicate_and_cancel(self):
        self.commit({CART+"One.swift": OLD, "Sources/Other/Two.swift": NEW})
        key = self.plan()
        self.cmd("start", key, code=1)
        self.cmd("start", key, answers=["n"])
        self.assertNotIn("Run ", self.cmd("status"))
        run = self.start(key, "--limit", "1")
        self.assertIn("paused", self.cmd("status"))
        self.assertIn("partial", self.cmd("preview", run))
        self.cmd("start", key, code=1)
        self.cmd("resume", run, answers=["y"])
        self.assertIn("previewable", self.cmd("status"))
        self.assertIn("Existing attempt", self.cmd("start", key))
        other = self.start(key, "--repeat", "--limit", "1")
        self.assertNotEqual(other, run)
        self.cmd("cancel", other, answers=["y"])
        self.cmd("resume", other, answers=["y"], code=1)
        self.cmd("discard", other, answers=["y"])
        self.assertNotIn(other, self.cmd("status"))
        self.assertIn(run, self.cmd("status"))

    def test_migration_replacement_history_and_local_answer(self):
        self.commit({CART+n+".swift": OLD for n in "ABC"})
        rev = self.commit({CART+"A.swift": NEW})
        self.commit({CART+"B.swift": NEW})
        self.commit({CART+"C.swift": OLD + "// recent maintenance\n"})
        run = self.start(self.plan("--path", "Sources", "--history", "4"))
        out = self.cmd("preview", run)
        self.assertIn("Earlier history unknown", out)
        self.assertIn("callback → async in 2 paths", out)
        for word in ("possible migration", "callback → async", rev[:12], "no single default", "clarify"):
            self.assertIn(word, out)
        self.cmd("clarify", run, answers=["new", "async", "Only new cart operations"])
        self.cmd("clarify", run, answers=[])
        clarified = self.cmd("preview", run)
        self.assertIn("Only new cart operations", clarified)
        self.assertIn("use async within the proposed scope", clarified)
        self.commit({CART+"D.swift": OLD})
        mixed = self.cmd("preview", self.start(self.plan()))
        self.assertIn("Later use of callback needs review", mixed)
        self.assertNotIn("possible migration", mixed)
        self.commit({CART+"B.swift": OLD})
        out = self.cmd("preview", self.start(self.plan()))
        self.assertIn("async → callback", out)
        self.assertIn("unresolved", out)
        self.assertNotIn("Only new cart", out)
        self.assertNotIn("possible migration", self.cmd("preview", self.start(self.plan("--history", "1"))))

    def test_decision_scope_and_team_revision_change(self):
        self.commit({CART+"Bridge.swift": OLD+NEW, "Sources/Payments/Bridge.swift": OLD+NEW})
        for n, state, text in [(1, "accepted", "Use async for new cart requests."),
                               (2, "proposed", "Migrate from async to callbacks."),
                               (3, "superseded", "Migrate from callbacks to async.")]:
            self.push(*team(record(n, "Cart choice", status=state, paths=("Sources/Cart/**",),
                                   body=BODY.replace("Swift Testing for new unit tests.", text))))
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        key = self.plan("--path", "Sources")
        run = self.start(key)
        out = self.cmd("preview", run)
        self.assertIn("Sources/Cart · Operation loadCart · new work", out)
        self.assertIn("DEC-0001 (accepted)", out)
        self.assertNotIn("DEC-0002", out)
        self.assertNotIn("DEC-0003", out)
        self.assertIn("Sources/Payments · Operation loadCart · unresolved", out)
        self.push(*team(record(4, "Other choice", paths=("Sources/Cart/**",),
                               body=BODY.replace("Swift Testing for new unit tests.", "Use callbacks for new requests."))))
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        self.assertIn("changed", self.cmd("start", key, "--repeat", answers=["y"], code=1))
        out = self.cmd("preview", run)
        self.assertIn("Stale draft", out)
        self.assertIn("conflicting guidance", out)

    def test_reject_bad_scope_non_interactive_agent_and_other_account(self):
        self.cmd("plan", "--commit", "--help-me", code=2)
        self.cmd("plan", "--path", "../unsafe", code=1)
        self.cmd("plan", "--history", "-1", code=1)
        self.cmd("preview", "../unsafe", code=1)
        self.cmd("plan", "--model", "unknown", code=1)
        key = self.plan()
        with mock.patch("tugboat.brief.signing_account", return_value="different"):
            self.cmd("start", key, answers=["y"], code=1)
        with sync.hold_lock(next((paths.tug_home()/"bootstrap").rglob("plan-*.json")).parent/"scan.lock", 0):
            self.assertIn("active", self.cmd("start", key, code=1))
        result = hook.pre_tool_use(json.dumps({"cwd": str(self.ios), "tool_name": "Bash",
                                              "tool_input": {"command": f"tug bootstrap start {key}"}}))
        self.assertEqual(json.loads(result)["permissionDecision"], "deny")

    def test_interruption_and_resume_only_reads_missing_packets(self):
        self.commit({CART+"A.swift": "import Foundation\n"+OLD, "Sources/Other/B.swift": NEW})
        key = self.plan("--path", "Sources", "--history", "0")
        original = bootstrap.inspect_packet
        calls = []

        def interrupt(repo, ctx, plan, batch, guide):
            calls.append(batch[0]["path"])
            if len(calls) == 2:
                raise KeyboardInterrupt
            return original(repo, ctx, plan, batch, guide)

        with mock.patch.object(bootstrap, "inspect_packet", side_effect=interrupt):
            out = self.cmd("start", key, answers=["y"], code=1)
            run = re.search(r"Run ([a-f0-9]{16})\n", out)[1]
            self.assertIn("paused", self.cmd("status"))
            self.cmd("resume", run, answers=["y"])
        self.assertEqual(calls, [CART+"A.swift", "Sources/Other/B.swift", "Sources/Other/B.swift"])
        self.assertIn("Foundation", self.cmd("preview", run))

    def test_cancellation_ignores_in_flight_packet(self):
        key = self.plan()
        original = bootstrap.inspect_packet

        def stop(*args):
            rows = original(*args)
            path = next((paths.tug_home()/"bootstrap").rglob("run-*.json"))
            run = bootstrap.load(path)
            bootstrap.save(path.parent / (run["id"]+".cancel"), {"at": bootstrap.now()})
            return rows

        with mock.patch.object(bootstrap, "inspect_packet", side_effect=stop):
            run = self.start(key)
        self.assertIn("cancelled", self.cmd("status"))
        self.assertNotIn("Shop/App.swift", self.cmd("preview", run))

    def test_local_model_invalid_evidence_recovery_and_digest_change(self):
        self.commit({CART+"Request.swift": NEW + '// comment not for model\nlet id = "literal"\n'})
        self.push("policies/ai-use.md", (self.work / "policies/ai-use.md").read_text().replace("status: example", "status: adopted"))
        self.push("permissions/ai-tools.json", json.dumps(dict(schema="tug.ai-tools/1",
                  agent_tools=[dict(id="ollama",name="Local")], models=[dict(id="sample",name=TAG)], mcp_servers=[])))
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        item = report()
        item["end"] = 999
        def reply(endpoint, payload=None):
            if endpoint == "tags":
                return MODELS
            self.assertNotIn("literal", payload["prompt"])
            self.assertNotIn("comment not", payload["prompt"])
            return dict(done=True, done_reason="stop", model=TAG, response=json.dumps(dict(findings=[item])))
        with mock.patch.object(model, "request", side_effect=reply):
            plan = self.plan("--model", "sample", "--path", "Sources")
            failed = self.cmd("start", plan, answers=["y"], code=1)
            run = re.search(r"Run ([a-f0-9]{16})\n", failed)[1]
            self.assertIn("failed", self.cmd("status"))
            item["end"] = 1
            with mock.patch.dict(MODELS["models"][0], digest="b"*64):
                self.cmd("resume", run, answers=["y"], code=1)
            self.cmd("resume", run, answers=["y"])
            self.assertIn("Price may be cached", self.cmd("preview", run))
        with mock.patch.object(model, "request", side_effect=AssertionError("no model calls in review")):
            out = self.cmd("review", run, answers=["reject", "ready", "Cart team", "y"])
            self.assertIn("local model suggestion", out)
            proposal = self.cmd("propose", run, answers=["n"])
            self.assertIn("Price may be cached", proposal)
            for private in ("literal", "comment not for model", TAG, "Operation loadCart", run):
                self.assertNotIn(private, proposal)


class BoundaryTests(unittest.TestCase):
    def test_local_model_rejects_cloud_aliases_and_empty_approval_lists(self):
        register = dict(agent_tools=[dict(id="ollama")], models=[])
        guide = dict(policy=True, register=register)
        with mock.patch.object(model, "request", side_effect=AssertionError("unexpected network")):
            with self.assertRaises(DataError):
                model.resolve(guide, "test")
            register["models"].append(dict(id="test", name="example:cloud"))
            with self.assertRaises(DataError):
                model.resolve(guide, "test")
        self.assertFalse(model.packet("/* secret\n some comment */\nfunc load()"))
        self.assertTrue(source.sensitive("**User:** please do it"))

    def test_reject_untrusted_reports(self):
        for change in (dict(line=0), dict(line=True), dict(end=55), dict(title="User: chat"), dict(action="git push now"),
                       dict(action="x\nnext"), dict(extra=True), dict(check=""), dict(case=None,kind="variant")):
            with self.subTest(change=change), self.assertRaises(DataError):
                model.validate(dict(findings=[dict(report(), **change)]), {"1": "func price() { }"})

    def test_advisory_coexistence_and_pilot_never_direct_conversion(self):
        for text, expected in [("Keep both async and callback styles.", "coexistence"),
                               ("Use async for a pilot only.", "experiment"),
                               ("Migrate from callbacks to async.", "migration")]:
            rule = dict(id="IOS-003", text=text, mode="advisory")
            refs = findings.authority(dict(decisions=[], rules=[rule]), "file.swift", ["async", "callback"])
            self.assertEqual(refs[0][:2], ("IOS-003 (advisory)", expected))
