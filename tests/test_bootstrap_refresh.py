"""Exercise private dependency comparisons through the Terminal scanner."""

import copy
import json
import re
from unittest.mock import patch

from test_bootstrap import BootstrapCase, CART, MODELS, NEW, TAG
from test_bootstrap_local import PrivateBootstrapFixture
from test_configlock import commit, write
from test_init import TEAM
from test_layerinit import InitFixture
from tugboat import apprepo, bootstrap, bootstrap_history, bootstrap_model, frontmatter, layers, locksource
from tugboat import bootstrap_refresh as refresh
from tugboat.errors import DataError
from tugboat.gitrun import git


class PrivateRefreshTests(PrivateBootstrapFixture):
    def setUp(self):
        super().setUp()
        write(self.app / "Sources/Payment/Pay.swift", "struct Pay {}\n")
        commit(self.app)
        self.inputs = self.app.parent / "evidence.json"
        self.dependencies = {
            "schema": refresh.INPUT_SCHEMA,
            "inputs": {
                "api": dict(kind="contract", revision="api-1", state="current"),
                "authority": dict(kind="requirement", revision="policy-1", state="current"),
                "interview": dict(kind="interview", revision="interview-1", owner="Cart", state="current"),
            },
            "findings": {
                "cart": dict(inputs=["api", "interview"], paths=["Sources/Cart/**"],
                             consumers=["project/ios/cart", "team/cart"]),
                "payment": dict(inputs=["api", "authority"], paths=["Sources/Payment/**"],
                                consumers=["project/ios/payment", "team/payments", "organisation/pricing"]),
                "other": dict(inputs=["authority"], paths=["Sources/Other/**"], consumers=["team/review"]),
            },
        }
        self.write_inputs()

    def write_inputs(self):
        self.inputs.write_text(json.dumps(self.dependencies))

    def baseline(self):
        run = self.start(self.plan(f"--history 0 --inputs {self.inputs}"))
        self.scan(f"accept {run}", confirm=True)
        return run

    def comparison(self, *extra):
        return self.scan("refresh --history 0 " + " ".join(extra))

    def test_changes_reach_only_dependent_findings_and_consumers(self):
        run = self.baseline()
        accepted = self.record(run).read_bytes()
        out = self.comparison()
        self.assertIn("Accepted inputs unchanged", out)
        self.assertNotIn("Finding ", out)
        save = self.comparison("--save")
        key = re.search(r"Plan ([a-f0-9]{16}) ", save)[1]
        with patch.object(bootstrap, "inspect_packet", side_effect=AssertionError("No work required")):
            self.assertIn("Accepted run " + run, self.scan(f"start {key}"))

        original = copy.deepcopy(self.dependencies)
        for name, affected, unaffected in [
            ("api", ("cart", "payment"), ("other",)),
            ("authority", ("payment", "other"), ("cart",)),
            ("interview", ("cart",), ("payment", "other")),
        ]:
            with self.subTest(input=name):
                self.dependencies = copy.deepcopy(original)
                self.dependencies["inputs"][name]["revision"] = "v2"
                self.write_inputs()
                out = self.comparison()
                for key in affected:
                    self.assertIn(f"Finding {key} · {name} · revision changed", out)
                    for consumer in self.dependencies["findings"][key]["consumers"]:
                        self.assertIn(f"Review {consumer}", out)
                for key in unaffected:
                    self.assertNotIn(f"Finding {key} ", out)

        self.dependencies = original
        self.write_inputs()
        write(self.app / "Sources/Cart/Load.swift", "struct Cart {}\n")
        commit(self.app)
        out = self.comparison("--save")
        self.assertIn("Reassess Sources/Cart", out)
        self.assertIn("Finding cart", out)
        self.assertNotIn("Finding payment", out)
        self.assertNotIn("Finding other", out)
        with patch.object(bootstrap, "inspect_packet", wraps=bootstrap.inspect_packet) as inspect:
            next_run = self.start(re.search(r"Plan ([a-f0-9]{16}) ", out)[1])
        self.assertEqual([f["path"] for call in inspect.call_args_list for f in call.args[3]],
                         ["Sources/Cart/Load.swift"])
        self.assertEqual(self.record(run).read_bytes(), accepted)
        self.assertIn(f"Baseline {run}", self.comparison())
        self.scan(f"accept {next_run}", confirm=True)
        self.assertIn(f"Baseline {next_run} · Accepted inputs unchanged", self.comparison())

    def test_tracked_contract_revision_and_availability_are_checked(self):
        contract = self.app / "contracts/pricing-api.json"
        write(contract, {"version": 1})
        commit(self.app)
        self.dependencies["inputs"]["api"]["location"] = "contracts/pricing-api.json"
        self.write_inputs()
        baseline = self.baseline()
        write(contract, {"version": 2})
        commit(self.app)
        out = self.comparison("--save")
        self.assertIn("api · source revision changed", out)
        self.assertEqual(set(re.findall(r"^  Finding (\S+)", out, re.M)), {"cart", "payment"})
        self.assertEqual(set(re.findall(r"^    Review (\S+)", out, re.M)),
                         {"project/ios/cart", "team/cart", "project/ios/payment", "team/payments", "organisation/pricing"})
        with patch.object(bootstrap, "inspect_packet", wraps=bootstrap.inspect_packet) as inspect:
            run = self.start(re.search(r"Plan ([a-f0-9]{16}) ", out)[1])
        self.assertEqual({f["path"] for call in inspect.call_args_list for f in call.args[3]},
                         {"Sources/Cart/Load.swift", "Sources/Payment/Pay.swift"})
        contract.unlink()
        contract.symlink_to("local-contract.json")
        commit(self.app)
        out = self.comparison("--save")
        self.assertIn("api · inaccessible", out)
        self.assertIn(f"Baseline {baseline}", out)
        key = re.search(r"Plan ([a-f0-9]{16}) ", out)[1]
        self.scan(f"start {key} --repeat", confirm=True, success=False)
        self.scan(f"accept {run}", confirm=True, success=False)

    def test_removed_dependency_cannot_disappear_into_accepted_baseline(self):
        baseline = self.baseline()
        del self.dependencies["inputs"]["api"]
        for finding in self.dependencies["findings"].values():
            if "api" in finding["inputs"]:
                finding["inputs"].remove("api")
        self.write_inputs()
        out = self.comparison("--save")
        self.assertIn("api · missing", out)
        key = re.search(r"Plan ([a-f0-9]{16}) ", out)[1]
        self.scan(f"start {key} --repeat", confirm=True, success=False)
        self.assertIn(f"Baseline {baseline}", self.comparison())
        self.assertIn("api · missing", self.comparison())

    def test_rename_with_edit_keeps_move_and_affected_finding(self):
        old, new = "Sources/Cart/Load.swift", "Sources/Cart/Renamed.swift"
        write(self.app / old, "".join(f"func example{i}() {{}}\n" for i in range(20)))
        commit(self.app)
        self.baseline()
        git("mv", old, new, cwd=self.app)
        with (self.app / new).open("a") as handle:
            handle.write("// Additional documentation.\n")
        commit(self.app)
        out = self.comparison()
        self.assertIn(f"Moved {old} to {new}", out)
        self.assertNotIn(f"Removed {old}", out)
        self.assertEqual(set(re.findall(r"^  Finding (\S+)", out, re.M)), {"cart"})

    def test_decision_fingerprint_changes_only_for_matching_dependencies(self):
        before = {"dependencies": copy.deepcopy(self.dependencies)}
        self.dependencies["inputs"]["authority"]["owner"] = "Compliance"
        after = {"dependencies": self.dependencies}
        cart = ("cart", "Sources/Cart/Load.swift")
        payment = ("payment", "Sources/Payment/Pay.swift")
        self.assertEqual(refresh.binding(before, *cart), refresh.binding(after, *cart))
        self.assertNotEqual(refresh.binding(before, *payment), refresh.binding(after, *payment))

    def test_moved_missing_revoked_and_due_inputs(self):
        run = self.baseline()
        git("mv", "Sources/Cart/Load.swift", "Sources/Cart/Renamed.swift", cwd=self.app)
        commit(self.app)
        out = self.comparison()
        self.assertIn("Moved Sources/Cart/Load.swift to Sources/Cart/Renamed.swift", out)
        self.assertIn(f"tug bootstrap preview {run}", out)

        for state in ("missing", "inaccessible", "revoked", "contradictory"):
            with self.subTest(state=state):
                self.dependencies["inputs"]["api"]["state"] = state
                self.write_inputs()
                out = self.comparison("--save")
                self.assertIn(f"api · {state}", out)
                self.assertNotIn("Finding other ", out)
                key = re.search(r"Plan ([a-f0-9]{16}) ", out)[1]
                self.scan(f"start {key} --repeat", success=False)
        self.dependencies["inputs"]["api"].update(state="current", review_by="2000-01-01")
        self.write_inputs()
        self.assertIn("api · review due", self.comparison())
        self.assertNotIn("Dependency review needed", self.scan("status"))
        self.assertIn("Dependency review needed", self.scan("status --reminders"))
        self.inputs.unlink()
        self.assertIn("dependency file is missing", self.comparison())

    def test_lock_pause_and_changed_policy_during_review(self):
        baseline = self.baseline()
        self.dependencies["inputs"]["authority"]["revision"] = "policy-2"
        self.write_inputs()
        key = re.search(r"Plan ([a-f0-9]{16}) ", self.comparison("--save"))[1]
        with bootstrap.scan_lock(self.record(baseline).parent):
            self.scan(f"start {key}", confirm=True, success=False)
        run = self.start(key, "--limit 1")
        with patch.object(bootstrap, "inspect_packet", side_effect=DataError("test failure")):
            self.scan(f"resume {run}", confirm=True, success=False)
        self.assertIn("failed", self.scan("history"))
        self.scan(f"resume {run}", confirm=True)
        self.dependencies["inputs"]["authority"]["revision"] = "policy-3"
        self.write_inputs()
        self.assertIn("Stale draft", self.scan(f"preview {run}"))
        self.scan(f"accept {run}", confirm=True, success=False)
        self.assertIn(f"Baseline {baseline}", self.comparison())


class LayeredRefreshTests(InitFixture):
    def scan(self, command, *, confirm=False, success=True):
        with patch("tugboat.prompts.interactive", return_value=confirm), \
                patch("tugboat.prompts.confirm", return_value=confirm):
            return self.cmd("bootstrap " + command, success)

    def test_locked_organisation_requirement_refreshes_only_its_consumers(self):
        organisation = self.repo("standards", "organisation")
        manifest = organisation / layers.MANIFEST
        contents = json.loads(manifest.read_text())
        contents.update(requirements={"approval": True, "support": True},
                        categories={"requirement:approval": "default", "requirement:support": "mandatory"})
        write(manifest, contents)
        commit(organisation)
        self.approve(organisation=organisation)
        self.cmd("init --organisation https://github.com/acme/standards --project shop --yes")
        write(self.app / "Sources/Cart/Load.swift", "try! parse()\n")
        write(self.app / "Sources/Other/Load.swift", "struct Other {}\n")
        for name, requirement, path in (("cart-review", "approval", "Cart"), ("support-review", "support", "Other")):
            write(self.app / apprepo.PROJECT / f"skills/{name}/SKILL.md",
                  frontmatter.render(dict(name=name, description="Review the module.",
                                          project_paths=[f"Sources/{path}/**"], requirements={requirement: True}),
                                     "Check the review evidence."))
        commit(self.app)
        self.cmd("lock update")
        self.cmd("sync --offline")
        with patch.object(locksource, "_fetch", side_effect=AssertionError("Refresh must stay offline")), \
                patch.object(bootstrap_model, "request", side_effect=AssertionError("No model request expected")):
            initial = self.scan("refresh --history 0 --save")
            key = re.search(r"Plan ([a-f0-9]{16}) ", initial)[1]
            run = re.search(r"Run ([a-f0-9]{16})", self.scan(f"start {key}", confirm=True))[1]
            self.scan(f"accept {run}", confirm=True)
            self.assertIn("Accepted inputs unchanged", self.scan("refresh --history 0"))
            self.scan(f"propose {run}", success=False)

            contents["categories"]["requirement:approval"] = "mandatory"
            write(manifest, contents)
            commit(organisation)
            self.approve(organisation=organisation)
            self.scan("refresh --history 0", success=False)
            self.cmd("lock update")
            self.cmd("sync --offline")
            out = self.scan("refresh --history 0 --save")
            self.assertIn("organisation/requirement/approval · revision changed", out)
            self.assertEqual(set(re.findall(r"^  Finding (\S+)", out, re.M)), {"project/skill/cart-review"})
            self.assertEqual(set(re.findall(r"^    Review (\S+)", out, re.M)), {"project/skill/cart-review"})
            self.assertIn("Reassess Sources/Cart", out)
            self.assertNotIn("Reassess Sources/Other", out)
            self.assertIn("Dependency review needed", self.scan("status --reminders"))
            self.scan(f"accept {run}", confirm=True, success=False)
            key = re.search(r"Plan ([a-f0-9]{16}) ", out)[1]
            with patch.object(bootstrap, "inspect_packet", wraps=bootstrap.inspect_packet) as inspect:
                new_run = re.search(r"Run ([a-f0-9]{16})", self.scan(f"start {key}", confirm=True))[1]
            self.assertEqual({f["path"] for call in inspect.call_args_list for f in call.args[3]},
                             {"Sources/Cart/Load.swift"})
            self.scan(f"accept {new_run}", confirm=True)
            self.assertIn("Accepted inputs unchanged", self.scan("refresh --history 0"))


class DependencyHistoryTests(BootstrapCase):
    def test_unchanged_refresh_does_not_contact_model(self):
        self.commit({CART + "Request.swift": NEW})
        policy = (self.work / "policies/ai-use.md").read_text().replace("status: example", "status: adopted")
        self.push("policies/ai-use.md", policy)
        self.push("permissions/ai-tools.json", json.dumps(dict(schema="tug.ai-tools/1",
                  agent_tools=[dict(id="ollama", name="Local")], models=[dict(id="sample", name=TAG)], mcp_servers=[])))
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)

        def reply(endpoint, payload=None):
            if endpoint == "tags":
                return MODELS
            return dict(done=True, done_reason="stop", model=TAG, response='{"findings":[]}',
                        prompt_eval_count=7, eval_count=2)

        with patch.object(bootstrap_model, "request", side_effect=reply):
            run = self.start(self.plan("--model", "sample"))
        self.assertIn("7 input", self.cmd("preview", run))
        self.assertIn("2 output", self.cmd("preview", run))
        prior = set(self.proposals())
        self.cmd("propose", run, "--baseline-only", answers=["y"])
        branch, = set(self.proposals()) - prior
        self.merge(branch)
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        with patch.object(bootstrap_model, "request", side_effect=AssertionError("No model call expected")):
            out = self.cmd("refresh", "--model", "sample", "--save")
            self.assertIn("Accepted inputs unchanged", out)
            key = re.search(r"Plan ([a-f0-9]{16}) ", out)[1]
            self.assertIn("Accepted run " + run, self.cmd("start", key))

    def test_contract_change_blocks_a_ready_note_without_publication(self):
        code, contract = CART + "Load.swift", CART + "pricing-api.json"
        self.commit({code: "try! parse()\n", contract: '{"version":1}\n'})
        private = self.ios.parent / "contract-inputs.json"
        private.write_text(json.dumps({
            "schema": refresh.INPUT_SCHEMA,
            "inputs": {"api": dict(kind="contract", state="current", location=contract)},
            "findings": {"cart": dict(inputs=["api"], paths=["Sources/Cart/**"], consumers=["team/cart"])},
        }))
        run = self.start(self.plan("--inputs", str(private)))
        listing = self.cmd("review", run, "--list")
        finding = re.search(r"Finding ([a-f0-9]{16})", listing)[1]
        self.cmd("review", run, "--finding", finding, answers=["ready", "Cart owner", "y"])
        self.assertIn(" · ready · ", self.cmd("review", run, "--list"))
        before = set(self.proposals())
        self.commit({contract: '{"version":2}\n'})
        out = self.cmd("propose", run, "--finding", finding, code=1)
        self.assertIn("Dependency inputs changed", out)
        self.assertEqual(set(self.proposals()), before)

    def test_shared_status_keeps_private_graph_out_of_git(self):
        self.commit({CART + "Load.swift": "try! parse()\n"})
        private = self.ios.parent / "inputs.json"
        private.write_text(json.dumps({
            "schema": refresh.INPUT_SCHEMA,
            "inputs": {"internal-interview": dict(kind="interview", state="current", revision="private-version")},
            "findings": {"internal-cart": dict(inputs=["internal-interview"], paths=["Sources/Cart/**"],
                                               consumers=["team/internal-cart"])},
        }))
        run = self.start(self.plan("--inputs", str(private)))
        prior = set(self.proposals())
        self.cmd("propose", run, "--baseline-only", answers=["y"])
        branch, = set(self.proposals()) - prior
        self.merge(branch)
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        public = (self.work / bootstrap_history.location("acme/shop-ios", 1)).read_text()
        self.assertEqual(json.loads(public)["schema"], bootstrap_history.DEPENDENCY_SCHEMA)
        self.assertNotIn("internal-", public)
        self.assertNotIn("private-version", public)
        self.assertNotIn(str(private), public)
        self.assertIn("Accepted inputs unchanged", self.cmd("refresh"))
        original = private.read_text()
        private.write_text(original.replace("private-version", "changed"))
        self.cmd("propose", run, "--baseline-only", code=1)
        self.assertEqual((self.work / bootstrap_history.location("acme/shop-ios", 1)).read_text(), public)

        self.use_home("peer")
        peer = self.tmp / "peer-ios"
        self.git(self.tmp, "clone", "-q", str(self.ios), str(peer))
        self.git(peer, "remote", "set-url", "origin", "git@github.com:acme/shop-ios.git")
        self.ok(peer, "--yes", "--team-repo", TEAM)
        with patch.object(self, "ios", peer):
            out = self.cmd("refresh", "--save")
            self.assertIn("accepted dependency records are unavailable", out)
            key = re.search(r"Plan ([a-f0-9]{16}) ", out)[1]
            self.cmd("start", key, code=1)
