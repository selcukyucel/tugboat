"""`tug bootstrap gaps`. Disposable Git sources, no network, model or host."""

import hashlib
import json
import re
import shlex
from datetime import date
from unittest.mock import patch

import test_bootstrap
import test_confirmation
import test_risks
from test_bootstrap_classify import NOTE, LayeredFixture
from test_configlock import commit, write
from test_formats import DECISION, DECISION_BODY
from test_taskstart import KEY
from tugboat import checkrun, checksprofile, cli, frontmatter, gaps, locksource, note_evidence, paths, risks, teamcopy
from tugboat.address import parse_team_repo_address

PAYMENT = "Sources/Payment/PaymentService.swift"
COMMAND = re.compile(r"\btug (.+?)(?=, then |, or |[.,](?:\s|$)| and | to | for | in |$)")


def found(data, category=None, area=None):
    return {(item["area"], item["subject"]): item for item in data["items"]
            if category in (None, item["category"]) and area in (None, item["area"])}


class GapsFixture(LayeredFixture):
    def data(self, flags="", success=True):
        return json.loads(self.cmd(f"bootstrap gaps --json {flags}", success))

    def add(self, name, text="struct Added {}\n"):
        write(self.app / name, text)
        commit(self.app)

    def change(self, source, name, text, *, install=True):
        """Publish a new shared revision and lock it."""
        write(source / name, text)
        commit(source)
        self.approve(organisation=self.org, team=self.team)
        self.cmd("lock update")
        if install:
            self.cmd("sync --offline")

    def check_every_item(self, data):
        for item in data["items"]:
            with self.subTest(item["subject"]):
                self.assertTrue(item["evidence"] or item["missing"])
                for field in ("checked", "why", "owner", "next_step", "layer", "repository"):
                    self.assertTrue(item[field], field)
        for area, row in data["areas"].items():
            self.assertLessEqual(row["met"], row["checked"], area)
        for layer, row in data["layer_totals"].items():
            self.assertLessEqual(row["met"], row["checked"], layer)
        self.assertEqual(sum(row["checked"] for row in data["layer_totals"].values()),
                         sum(row["checked"] for row in data["areas"].values()))
        for item in data["items"]:
            for command in COMMAND.findall(item["next_step"]):
                with self.subTest(command):
                    cli.build_parser().parse_args(shlex.split(command))
                    if data["mode"] == "layered":  # These refuse to run with shared layers.
                        self.assertNotRegex(command, "^(bootstrap plan|notes|setup)")


class CoreOnlyTests(GapsFixture):
    def test_healthy_core_only_project_has_no_gap_for_absent_layers(self):
        before = self.snapshot()
        with patch.object(locksource, "_fetch", side_effect=AssertionError("no network")):
            data = self.data()
            text = self.cmd("bootstrap gaps")
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(data["mode"], "core")
        self.assertEqual(data["counts"]["gap"], [])
        self.assertEqual({subject for area, subject in found(data, "unused", "layers")},
                         {"organisation", "team", "project"})
        self.assertNotIn("layers", data["areas"])  # Absent layers are in no denominator.
        # What was not looked at is never reported as fine.
        self.assertEqual(data["coverage"]["state"], "partial")
        self.assertIn(("findings", "code"), found(data, "unassessed"))
        self.check_every_item(data)
        self.assertIn("not a compliance certificate", text)

    def test_page_is_offline_escaped_and_outside_the_checkout(self):
        self.add("Sources/Payment/Pay<script>.swift")
        page = self.base / "gaps.html"
        self.cmd(f"bootstrap gaps --output {page}")
        html = page.read_text()
        self.assertTrue(html.startswith(gaps.MARKER))
        self.assertIn("Pay&lt;script&gt;.swift", html)
        self.assertNotIn("<script", html)
        self.assertNotIn(str(self.base), html)
        self.cmd(f"bootstrap gaps --output {page}")  # An earlier report can be replaced.
        self.cmd(f"bootstrap gaps --output {self.app / 'gaps.html'}", False)
        other = self.base / "notes.html"
        other.write_text("keep")
        self.cmd(f"bootstrap gaps --output {other}", False)
        self.assertEqual(other.read_text(), "keep")

    def test_sensitive_module_owner_and_tests(self):
        self.add(PAYMENT)
        data = self.data()
        self.check_every_item(data)
        self.assertEqual(data["counts"]["gap"], [])  # A file name alone confirms nothing.
        gap = found(data, "recommendation")
        self.assertIn(("ownership", "module:Sources/Payment"), gap)
        self.assertIn(("tests", "module:Sources/Payment"), gap)
        self.assertIn(PAYMENT, gap["ownership", "module:Sources/Payment"]["evidence"])

        saved = self.base / "before.json"
        saved.write_text(json.dumps(data))
        self.add(".github/CODEOWNERS", "* @acme/mobile\n/Sources/Payment/ @acme/payments\n")
        after = self.data(f"--compare {saved}")
        old, new = gap["ownership", "module:Sources/Payment"], found(data)
        self.assertNotIn(("ownership", "module:Sources/Payment"), found(after))
        self.assertIn(old["id"], after["comparison"]["resolved"])
        self.assertEqual(after["areas"]["ownership"], dict(data["areas"]["ownership"], met=1, recommendation=0))
        # The other findings keep their IDs. Only the accountable owner is now known.
        kept = found(after)
        self.assertEqual({key: item["id"] for key, item in kept.items()},
                         {key: item["id"] for key, item in new.items() if key[0] != "ownership"})
        self.assertEqual(kept["tests", "module:Sources/Payment"]["owner"], "@acme/payments")

        # A test file that names the module is not a passing run.
        self.add("Tests/PaymentServiceTests.swift")
        self.assertIn(("tests", "module:Sources/Payment"), found(self.data(), "unassessed"))

    def test_words_of_a_path_not_parts_of_words(self):
        for path, expected in (("src/authoring.py", []), ("src/address.py", []), ("Sources/OAuthClient.swift", ["authentication"]),
                               ("app/sign_in/View.kt", ["authentication"]), ("Sources/APIKeyStore.swift", ["secrets"]),
                               ("Sources/Checkout/Total.swift", ["payments"])):
            with self.subTest(path):
                self.assertEqual(gaps._suggested(path), [f"file names suggest {kind}" for kind in expected])

    def test_compare_refuses_other_files(self):
        saved = self.base / "before.json"
        saved.write_text(json.dumps({"schema": "tug.assessment/1"}))
        self.assertIn("tug.gaps/1", self.cmd(f"bootstrap gaps --compare {saved}", False))
        saved.write_text(json.dumps(dict(self.data(), app="acme/other")))
        self.assertIn("another application", self.cmd(f"bootstrap gaps --compare {saved}", False))

    def test_stale_and_missing_dependency_inputs(self):
        inputs = self.base / "inputs.json"
        write(inputs, {"schema": "tug.bootstrap-inputs/1", "findings": {}, "inputs": {
            "privacy": {"kind": "document", "state": "current", "location": "docs/privacy.md", "review_by": "2000-01-01",
                        "owner": "privacy-owner"},
            "contract": {"kind": "contract", "state": "current", "location": "docs/gone.md"},
            "process": {"kind": "document", "state": "current", "location": "docs/process.md"}}})
        gap = found(self.data(f"--inputs {inputs}"), "gap", "inputs")
        self.assertEqual({subject for _, subject in gap}, {"privacy", "contract"})
        self.assertEqual(gap["inputs", "privacy"]["owner"], "privacy-owner")
        self.assertIn("missing", gap["inputs", "contract"]["why"])


class LayeredGapTests(GapsFixture):
    def test_layered_findings_are_stable_and_change_nothing(self):
        self.connect()
        self.add(PAYMENT)
        before = self.snapshot()
        with patch.object(locksource, "_fetch", side_effect=AssertionError("no network")):
            data = self.data()
            self.assertEqual(data, self.data())
        self.assertEqual(self.snapshot(), before)
        self.check_every_item(data)
        self.assertEqual(data["layers"]["declared"], ["organisation", "team", "project"])
        self.assertEqual(set(data["layers"]["locked"]), {"organisation", "team"})
        # A configured review stays visible when it is guidance only and no host was shown to work.
        self.assertIn(("controls", "agent:security-reviewer"), found(data, "gap"))
        self.assertIn(("tests", "module:Sources/Payment"), found(data, "recommendation"))
        self.assertIn(("reviewers", "agent:security-reviewer"), found(data, "unassessed"))
        command = found(data, "unassessed", "verification")["verification", "command:test"]
        self.assertEqual((command["layer"], command["control"]), ("team", "check"))
        self.assertIn(("knowledge", "verification"), found(data, "unassessed"))
        self.assertIn("Team owner", data["owners"])

    def test_policy_declared_module_without_owner_or_test_is_a_gap(self):
        self.connect()
        self.add("Sources/Ledger/Ledger.swift")
        self.change(self.org, "permissions/protected-paths.json", json.dumps({
            "schema": "tug.protected-paths/1",
            "paths": [{"pattern": "Sources/Ledger/**", "platform": "any", "reason": "Money moves here."}]}))
        gap = found(self.data(), "gap")
        for area in ("ownership", "tests"):
            item = gap[area, "module:Sources/Ledger"]
            self.assertEqual(item["priority"], 1)
            self.assertIn("organisation protected path Sources/Ledger/**", item["why"])

    def test_stale_and_unfinished_guidance(self):
        self.connect()
        write(self.team / "knowledge/gone.md", frontmatter.render(
            NOTE | {"title": "Old cart", "paths": ["Sources/OldCart/**"]}, "It was removed.\n"))
        self.change(self.team, "decisions/DEC-0002-store.md", frontmatter.render(
            DECISION | {"id": "DEC-0002", "title": "Store", "status": "proposed", "paths": ["Sources/Cart/**"]},
            DECISION_BODY))
        data = self.data()
        note = found(data, "gap", "knowledge")["knowledge", "knowledge:gone"]
        self.assertEqual(note["owner"], "cart-owner")
        self.assertIn("Sources/OldCart/**", " ".join(note["evidence"]))
        self.assertIn(("decisions", "decision:DEC-0002"), found(data, "recommendation"))
        self.change(self.team, "decisions/DEC-0003-legacy.md", frontmatter.render(
            DECISION | {"id": "DEC-0003", "title": "Legacy", "status": "accepted", "paths": ["Sources/Legacy/**"],
                        "repo": "acme/shop-ios"}, DECISION_BODY))
        data = self.data()
        stale = found(data, "gap", "decisions")["decisions", "decision:DEC-0003"]
        self.assertIn("Sources/Legacy/**", " ".join(stale["evidence"]))
        self.check_every_item(data)

        # A commit that touches none of them changes no finding.
        saved = self.base / "before.json"
        saved.write_text(json.dumps(data))
        self.add("docs/unrelated.md", "Nothing to do with it.\n")
        after = self.data(f"--compare {saved}")["comparison"]
        self.assertEqual((after["changed"], after["new"], after["resolved"]), ([], [], []))

    def test_accepted_decision_whose_files_changed_later(self):
        self.connect()
        for number, day in (("0002", "2000-01-01"), ("0003", date.today().isoformat())):
            self.change(self.team, f"decisions/DEC-{number}-cart.md", frontmatter.render(
                DECISION | {"id": f"DEC-{number}", "title": "Cart", "date": day, "paths": ["Sources/Cart/**"]},
                DECISION_BODY))
        advice = found(self.data(), "recommendation", "decisions")
        self.assertEqual([subject for _, subject in advice], ["decision:DEC-0002"])
        self.assertIn("Sources/Cart/Cart.swift", advice["decisions", "decision:DEC-0002"]["evidence"])

    def test_note_evidence_marks_a_changed_source_as_unverified(self):
        self.connect()
        text = (self.team / "knowledge/cart.md").read_bytes()
        entry = note_evidence.snapshot(self.app, ["Sources/Cart/Cart.swift"], hashlib.sha256(text).hexdigest())
        self.change(self.team, note_evidence.FILE, json.dumps(
            {"schema": note_evidence.SCHEMA, "repos": ["acme/shop-ios"], "notes": {"cart.md": entry}}))
        data = self.data()
        self.assertEqual(data["areas"]["knowledge"], dict(data["areas"]["knowledge"], checked=1, met=1))
        self.add("Sources/Cart/Cart.swift", "struct Cart { let total = 0 }\n")
        stale = found(self.data(), "gap", "knowledge")["knowledge", "knowledge:cart"]
        self.assertIn("needs verification", stale["why"])

    def test_required_rule_without_a_check_and_copied_guidance(self):
        self.connect()
        rule = frontmatter.render(
            {"id": "COM-001", "title": "Review copy", "scope": "company", "mode": "required", "status": "adopted"},
            "Read every user-facing string.\n")
        write(self.org / "knowledge/release.md", frontmatter.render(NOTE | {"title": "Release"}, "Tag, then ship.\n"))
        write(self.team / "knowledge/shipping.md", frontmatter.render(NOTE | {"title": "Shipping"}, "Tag, then ship.\n"))
        commit(self.team)
        self.change(self.org, "rules/COM-001.md", rule)
        data = self.data()
        advice = found(data, "recommendation")
        self.assertEqual(advice["controls", "rule:COM-001"]["control"], "guidance")
        copies = [item for (area, _), item in advice.items() if area == "duplication"]
        self.assertEqual([sorted(item["evidence"]) for item in copies],
                         [["product/knowledge/shipping.md", "standards/knowledge/release.md"]])

    def test_conflicting_guidance_names_both_sources(self):
        self.connect()
        write(self.team / "tugboat-layer.json", {
            "schema": "tug.layer/1", "id": "product", "role": "team", "version": "1.0.1",
            "requirements": {"security-review": False}})
        commit(self.team)
        self.approve(organisation=self.org, team=self.team)
        data = self.data()
        conflict = found(data, "gap", "conflicts")["conflicts", "requirement:security-review"]
        self.assertEqual(conflict["evidence"], ["standards/tugboat-layer.json", "product/tugboat-layer.json"])
        self.assertEqual(conflict["layer"], "team")
        self.assertEqual(data["coverage"]["state"], "unknown")
        self.assertIn(("layers", "guidance"), found(data, "unassessed"))
        self.check_every_item(data)

    def test_missing_access_is_unknown_coverage(self):
        self.connect()
        self.trust.unlink()
        data = self.data()
        self.assertEqual(data["coverage"]["state"], "unknown")
        self.assertIn(("layers", "shared"), found(data, "unassessed"))
        self.assertEqual(data["layers"]["effective"], [])
        self.assertIn("requirements", data["unread"])
        self.check_every_item(data)
        self.assertEqual(data["items"], self.data()["items"])

    def test_lock_and_installation_drift(self):
        self.connect()
        healthy = self.data()
        saved = self.base / "before.json"
        saved.write_text(json.dumps(healthy))
        self.assertNotIn("layers", {area for area, _ in found(healthy, "gap")})
        rules = self.app / ".claude/rules/tugboat.md"
        original = rules.read_text()
        rules.chmod(0o600)
        rules.write_text("edited\n")
        self.assertIn(("layers", "installation"), found(self.data(), "gap"))
        rules.write_text(original)

        write(self.app / ".tugboat/config.yaml",
              (self.app / ".tugboat/config.yaml").read_text() + "\n")
        data = self.data(f"--compare {saved}")
        self.assertIn(("layers", "lock"), found(data, "gap"))
        self.assertIn("requirements", data["areas"])  # What the lock would become is still assessed.

        (self.app / ".tugboat/tugboat.lock").unlink()
        data = self.data()
        self.assertIn(("layers", "lock"), found(data, "gap"))
        self.assertEqual(data["coverage"]["state"], "unknown")

    def test_configured_reviewer_that_no_host_may_run(self):
        self.connect()
        self.change(self.org, "permissions/ai-tools.json", json.dumps({
            "schema": "tug.ai-tools/1", "agent_tools": [{"id": "other-tool", "name": "Other"}], "models": [],
            "mcp_servers": []}), install=False)  # Sync itself refuses a lock that no host may use.
        data = self.data()
        item = found(data, "gap", "reviewers")["reviewers", "agent:security-reviewer"]
        self.assertEqual(item["missing"], "No approved coding host.")

    def test_findings_file_and_partial_scope(self):
        self.connect()
        self.save(self.finding("one", title="Cart totals are cached", forms=["behaviour"]))
        data = self.data(f"--findings {self.file}")
        uncovered = found(data, "recommendation", "findings")["findings", "finding:one"]
        self.assertIn("Sources/Cart/Cart.swift", " ".join(uncovered["evidence"]))
        self.assertIn(("findings", "scope"), found(data, "unassessed"))
        self.assertNotIn("findings", data["unread"])
        self.cmd("bootstrap gaps --findings missing.json", False)


class TeamGapTests(test_bootstrap.BootstrapCase):
    def data(self, *args):
        return json.loads(self.cmd("gaps", "--json", *args))

    def save(self, files):
        for name, text in files.items():
            write(self.ios / name, text)
            self.git(self.ios, "add", "-f", name)
        self.git(self.ios, "commit", "-qm", "change")

    def profile(self, test=("make", "test")):
        self.save({checksprofile.FILE: {"schema": checksprofile.SCHEMA, "platform": "ios", "ios": {
            "project": "Shop.xcodeproj", "scheme": "Shop", "test_target": "ShopTests",
            "destination": "platform=iOS Simulator,name=iPhone 16"},
            "commands": {step: None for step in checksprofile.STEPS} | {"test": list(test)}}})

    def record(self, name, status="passed"):
        checkrun.record(self.ios, self.address, [checkrun.Outcome(name, status, None, 3, None)])

    def test_unreadable_records_are_unknown_not_missing(self):
        def files():
            return {str(p): p.read_bytes() for p in self.tmp.rglob("*") if p.is_file() and ".git" not in p.parts}

        self.profile()
        before = files()
        data = self.data()  # Nothing was recorded or fetched on this machine.
        self.assertEqual(files(), before)
        self.assertEqual(data["mode"], "team")
        self.assertEqual(found(data, "gap", "verification"), {})
        self.assertIn(("verification", "records"), found(data, "unassessed"))
        self.assertIn(("verification", "command:test"), found(data, "unassessed"))
        self.assertIn(("exceptions", "risk exceptions"), found(data, "unassessed"))

        clone = paths.team_repo_clone(parse_team_repo_address(teamcopy.read_state(self.ios)["team_repo"]))
        clone.rename(self.tmp / "moved-clone")
        data = self.data()
        self.assertEqual(data["coverage"]["state"], "unknown")
        self.assertEqual(found(data, "gap", "verification"), {})

    def test_a_pass_holds_until_the_profile_or_the_code_changes(self):
        self.save({"Sources/Cart/Cart.swift": "struct Cart {}\n"})
        self.profile()
        self.assertEqual(self.start_cli(KEY)[0], 0)
        self.record("lint")
        self.assertIn(("verification", "command:test"), found(self.data(), "gap"))
        self.record("test")
        self.assertNotIn(("verification", "command:test"), found(self.data()))
        self.save({"docs/notes.md": "Only words.\n"})
        self.assertNotIn(("verification", "command:test"), found(self.data()))
        self.save({"Sources/Cart/Cart.swift": "struct Cart { let total = 0 }\n"})
        older = found(self.data(), "recommendation")["verification", "command:test"]
        self.assertIn("Sources/Cart/Cart.swift", older["evidence"])
        self.record("test")
        self.profile(("make", "check"))
        changed = found(self.data(), "gap")["verification", "command:test"]
        self.assertIn("profile changed", changed["why"])

    def test_module_tests_count_only_while_the_files_are_those_that_ran(self):
        policy = self.work / "permissions/protected-paths.json"
        write(policy, {"schema": "tug.protected-paths/1", "paths": [
            {"pattern": "Sources/Ledger/**", "platform": "any", "reason": "Money moves here."}]})
        self.git(self.work, "add", "permissions")
        self.git(self.work, "commit", "-qm", "protect the ledger")
        self.git(self.work, "push", "-q", "origin", "HEAD:main")
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        self.save({"Sources/Ledger/Ledger.swift": "struct Ledger {}\n", "Tests/LedgerTests.swift": "final class A {}\n"})
        self.profile()
        self.assertEqual(self.start_cli(KEY)[0], 0)
        self.record("test")
        module = ("tests", "module:Sources/Ledger")
        self.assertNotIn(module, found(self.data()))
        self.save({"Sources/Ledger/Ledger.swift": "struct Ledger { let total = 0 }\n"})
        stale = found(self.data(), "unassessed")[module]
        self.assertIn("changed after the last passing run", stale["why"])

    def test_partial_scan(self):
        self.commit({test_bootstrap.CART + "A.swift": test_bootstrap.OLD, "Sources/Other/B.swift": test_bootstrap.NEW})
        key = self.start(self.plan("--path", "Sources/Cart"))
        scanned = self.data(key)
        self.assertIn("Sources/Cart", " ".join(found(scanned, "unassessed")["findings", "scope"]["evidence"]))
        self.assertEqual(scanned["coverage"]["state"], "partial")


class ExceptionTests(test_confirmation.DecisionCase):
    def data(self):
        code, out, err = self.tug(self.ios, "bootstrap", "gaps", "--json")
        self.assertEqual((code, err), (0, ""), out)
        return json.loads(out)

    def test_only_an_exception_in_effect_is_accepted(self):
        test_risks.RiskTests.prepare(self)
        self.decide()
        subject = ("exceptions", f"{KEY} IOS-004 check:qa")
        self.assertNotIn("Risk accepted", self.show())  # Signed and not yet published.
        data = self.data()
        self.assertEqual(found(data, "exception"), {})
        self.assertIn(subject, found(data, "unassessed"))

        self.share()
        self.assertIn("(risk-accepted)", self.show())
        files = {str(p): p.read_bytes() for p in self.tmp.rglob("*") if p.is_file() and ".git" not in p.parts}
        active = found(self.data(), "exception")[subject]
        self.assertEqual({str(p): p.read_bytes() for p in self.tmp.rglob("*") if p.is_file() and ".git" not in p.parts}, files)
        self.assertEqual(active["owner"], "Lee")
        self.assertIn(self.item["expires"], active["why"])
        self.git(self.ios, "commit", "--quiet", "--allow-empty", "-m", "Candidate B")
        self.assertIn("current commit is a different one", found(self.data(), "exception")[subject]["why"])

        with patch.object(risks, "today", return_value=self.item["expires"]):
            expired = found(self.data(), "gap", "exceptions")[subject]
        self.assertEqual(expired["priority"], 1)
        self.git(self.ios, "reset", "--quiet", "--hard", self.sha)

        checkrun.record(self.ios, self.address, [checkrun.Outcome("qa", "failed", "A second failure.", 4, None)])
        self.share()
        self.assertIn("Exception inactive", self.show())
        data = self.data()
        self.assertEqual(found(data, "exception"), {})
        self.assertIn("failure evidence changed", found(data, "gap")[subject]["why"])

        checkrun.record(self.ios, self.address, [checkrun.Outcome("qa", "passed", None, 3, None)])
        self.assertEqual(found(self.data(), area="exceptions"), {})

    def test_decision_that_needs_reassessment(self):
        self.update_policy()
        self.open_for_review()
        self.draft["watch"] = ["commit"]
        self.file.write_text(json.dumps(self.draft))
        self.decide()
        self.share()
        self.assertIn("(approved)", self.show())
        data = self.data()
        self.assertEqual(found(data, area="approvals"), {})
        self.assertEqual(data["areas"]["approvals"]["met"], 1)
        self.git(self.ios, "commit", "--quiet", "--allow-empty", "-m", "Candidate B")
        stale = found(self.data(), "gap", "approvals")["approvals", f"{KEY} {self.identifier}"]
        self.assertIn("Review required", stale["why"])
        self.assertEqual(stale["owner"], "Product")
