"""Classification uses a labelled fixture, disposable Git sources and no network, model or host."""

import hashlib
import json
import os
import re
from pathlib import Path
from unittest.mock import patch

from test_bootstrap import CART, NEW, OLD, BootstrapCase
from test_cli import run
from test_configlock import commit, write
from test_decisions import record, team
from test_formats import DECISION, DECISION_BODY
from test_layerinit import InitFixture
from tugboat import apprepo, bootstrap, bootstrap_classify, capture, finding_routes, frontmatter, layers, locksource, paths, proposal_review
from tugboat.errors import DataError
from tugboat.gitrun import git

LABELS = json.loads(Path(__file__).with_name("finding-routes.json").read_text())["cases"]
NOTE = {"title": "Cart totals", "owner": "cart-owner", "repo": "acme/shop-ios", "paths": ["Sources/Cart/**"],
        "last_verified": "2026-01-01"}


class LayeredFixture(InitFixture):
    """A connected Organisation, Team and Project, with one mandatory requirement."""

    def setUp(self):
        super().setUp()
        for name, text in {
            "Sources/Cart/Cart.swift": "struct Cart {}\n", "Tests/CartTests.swift": "final class CartTests {}\n",
            "Scripts/checks.sh": "swiftlint\n", "docs/privacy.md": "Record consent before analytics.\n",
            "docs/process.md": "Lint, review, release.\n",
        }.items():
            write(self.app / name, text)
        commit(self.app)
        self.file = self.base / "findings.json"

    def connect(self):
        self.org, self.team = self.repo("standards"), self.repo("product")
        write(self.org / layers.MANIFEST, {
            "schema": "tug.layer/1", "id": "standards", "role": "organisation", "version": "1.0.0",
            "requirements": {"security-review": True}, "categories": {"requirement:security-review": "mandatory"}})
        write(self.team / layers.MANIFEST, {"schema": "tug.layer/1", "id": "product", "role": "team", "version": "1.0.0",
                                            "commands": {"test": ["make", "test"]}})
        write(self.team / "knowledge/cart.md", frontmatter.render(NOTE, "Totals include tax.\n"))
        write(self.team / "decisions/DEC-0001-callbacks.md",
              frontmatter.render(DECISION | {"title": "Callback requests", "status": "superseded"}, DECISION_BODY))
        for source in (self.org, self.team):
            commit(source)
        self.approve(organisation=self.org, team=self.team)
        self.cmd("init --layered --project shop --team-repo https://github.com/acme/product "
                 "--organisation https://github.com/acme/standards --yes")

    def finding(self, key="note", cites=(("code", "Sources/Cart/Cart.swift"),), **fields):
        head = git("rev-parse", "HEAD", cwd=self.app)
        return dict({"title": "Cart note", "observation": "The cart keeps one total."}, **fields, key=key, evidence=[
            dict(kind=kind, path=path, revision=head, sha256=hashlib.sha256((self.app / path).read_bytes()).hexdigest())
            for kind, path in cites])

    def save(self, *found):
        self.file.write_text(json.dumps({"schema": finding_routes.SCHEMA, "findings": list(found)}))

    def classify(self, flags="", success=True):
        return self.cmd(f"bootstrap classify --findings {self.file} {flags}", success)

    def rows(self):
        return {row["finding"]: row for row in json.loads(self.classify("--json"))["findings"]}

    def one(self, **fields):
        self.save(self.finding(**fields))
        return next(iter(self.rows().values()))

    def snapshot(self):
        return {str(p): p.read_bytes() for p in self.base.rglob("*") if p.is_file() and ".git" not in p.parts}


class LayeredTests(LayeredFixture):
    def test_labelled_findings(self):
        self.connect()
        self.save(*(self.finding(cites=case["cites"], **case["finding"]) for case in LABELS))
        before = self.snapshot()
        with patch.object(locksource, "_fetch", side_effect=AssertionError("no network")):
            rows = self.rows()
            text = self.classify()
        self.assertEqual(self.snapshot(), before)
        for case in LABELS:
            with self.subTest(case["finding"]["key"]):
                row = rows[case["finding"]["key"]]
                self.assertEqual({name: row[name] for name in case["label"]}, case["label"])
                # Popularity and documents never raise these. Only an owner can.
                self.assertEqual((row["adoption"], row["enforcement"]), ("proposed", "advisory"))
                self.assertEqual(row["certain"], row["status"] in ("ready", "duplicate", "separate policy"))
                self.assertTrue(row["reasons"] or row["questions"] or row["conflicts"])
        self.assertEqual([key for key, row in rows.items() if row["inheritance"] == "mandatory"], ["privacy-consent"])

        clash = rows["skip-security"]["conflicts"][0]
        self.assertEqual(clash["sources"], ["standards/tugboat-layer.json", "Scripts/checks.sh (finding skip-security)"])
        self.assertEqual(rows["lint-guide"]["conflicts"], rows["lint-script"]["conflicts"])
        self.assertEqual(rows["lint-guide"]["conflicts"][0]["sources"],
                         ["docs/process.md (finding lint-guide)", "Scripts/checks.sh (finding lint-script)"])
        self.assertEqual(rows["lint-skill"]["blocked_by"], ["lint-guide", "lint-script"])
        self.assertEqual(rows["release-steps"]["blocked_by"], ["skip-security"])
        self.assertIn("would gain Bash", rows["reviewer-shell"]["conflicts"][0]["reason"])
        self.assertEqual(rows["signing-files"]["destination"], "permissions/protected-paths.json")
        self.assertEqual(rows["repeated-everywhere"]["alternatives"], ["rule"])
        self.assertEqual(rows["privacy-consent"]["destination"], "rules/COM-NNN.md")
        self.assertIn("covers acme/shop-ios, not acme/shop-android", rows["other-app-note"]["conflicts"][0]["reason"])
        self.assertIn("covers acme/shop-ios only", " ".join(rows["shared-note"]["questions"]))
        self.assertIn("about android", " ".join(rows["android-screens"]["questions"]))
        self.assertEqual(rows["own-analysis"]["conflicts"][0]["sources"],
                         ["core/skills/tug-analyse-code/SKILL.md", "docs/process.md (finding own-analysis)"])

        # The Terminal explanation carries every answer the reviewer needs.
        section = text.split("Finding skip-security")[1].split("\nFinding ")[0]
        for words in ("Source · code Scripts/checks.sh at", "Contrary evidence · none recorded", "Affects · acme/shop-ios",
                      "Closest resource · requirement:security-review (Organisation, inherited)", "Owner · application maintainer",
                      "standards/tugboat-layer.json and Scripts/checks.sh", "contradictory values"):
            self.assertIn(words, section)
        self.assertIn("reach, not agreement", text.split("Finding repeated-everywhere")[1].split("\nFinding ")[0])
        self.assertIn("Nothing was written", text)

    def test_choices_survive_reruns_and_only_matching_inputs(self):
        self.connect()
        self.save(self.finding("a", forms=["behaviour"]), self.finding("b", title="Other note", forms=["behaviour"]))
        first = self.rows()
        choose = "--finding a --choice accept --rationale Checked"
        self.classify(choose + " --owner cart-team")
        self.classify("--finding b --choice decline --rationale Obvious")
        saved = self.rows()
        self.assertEqual([(r["choice"], r["owner"]) for r in saved.values()],
                         [("accept", "cart-team"), ("decline", first["b"]["owner"])])
        self.assertEqual(list(first), list(saved))

        # An unrelated commit keeps the choice. Its evidence has the same content.
        write(self.app / "Sources/Other.swift", "struct Other {}\n")
        commit(self.app)
        self.save(self.finding("b", title="Other note", forms=["behaviour"]), self.finding("a", forms=["behaviour"]))
        self.assertEqual(self.rows()["a"], saved["a"] | {"source": self.rows()["a"]["source"]})

        # Changed evidence asks for a new review. An old citation no longer supports the finding.
        write(self.app / "Sources/Cart/Cart.swift", "struct Cart { let total: Int }\n")
        commit(self.app)
        row = self.rows()["a"]
        self.assertEqual((row["choice"], row["status"]), ("changed", "needs review"))
        self.assertIn("not verified", row["source"][0])
        self.save(self.finding("a", forms=["behaviour"]))
        row = self.rows()["a"]
        self.assertEqual((row["choice"], row["owner"]), ("changed", first["a"]["owner"]))
        self.assertIn("Review it again", self.classify())

    def test_declining_one_side_resolves_a_conflict(self):
        self.connect()
        self.save(self.finding("make", target="command:lint", command=["make", "lint"]),
                  self.finding("tool", target="command:lint", command=["swiftlint"]),
                  self.finding("steps", title="Lint steps", forms=["procedure"], references=["tool"]))
        out = self.classify("--finding tool --choice accept --rationale Mine", False)
        self.assertIn("Resolve or decline", out)
        self.assertFalse((paths.tug_home() / "bootstrap").exists() and list((paths.tug_home() / "bootstrap").rglob("routes.json")))
        self.classify("--finding make --choice decline --rationale Unused")
        rows = self.rows()
        self.assertEqual((rows["tool"]["status"], rows["steps"]["status"]), ("ready", "ready"))
        self.classify("--finding tool --choice accept --rationale Mine")

    def test_corrections_run_every_check_again(self):
        self.connect()
        self.save(self.finding("screens", title="Screen steps", forms=["procedure"]),
                  self.finding("cart", target="knowledge:cart", content="Totals exclude tax."),
                  self.finding("off", target="requirement:security-review", enabled=False),
                  self.finding("core", target="skill:tug-analyse-code"),
                  self.finding("tools", title="Tool register", forms=["ai-tools"]))
        choose = "--choice accept --rationale Checked "
        self.classify("--finding screens " + choose + "--layer team")
        row = self.rows()["screens"]
        self.assertEqual((row["layer"], row["destination"]), ("team", "skills/screens/SKILL.md"))
        self.classify("--finding screens " + choose + "--destination skills/new-screen/SKILL.md")
        self.assertEqual(self.rows()["screens"]["destination"], "skills/new-screen/SKILL.md")
        self.assertEqual(self.rows()["screens"]["layer"], "team")
        self.classify("--finding screens " + choose + "--layer project")
        self.assertEqual(self.rows()["screens"]["destination"], ".tugboat/project/skills/screens/SKILL.md")
        for flags, reason in (
            ("screens " + choose + "--destination ../SKILL.md", "destination"),
            ("screens " + choose + "--destination .tugboat/project/notes.txt", "would not load"),
            ("screens " + choose + "--type command", "explicit target"),
            ("off " + choose + "--layer team", "Resolve or decline"),
            ("off " + choose + "--type rule", "cannot change"),
            ("cart " + choose + "--layer project", "Resolve or decline"),
            ("core " + choose + "--layer project", "already provides"),
            ("tools " + choose + "--layer project", "separate review"),
            ("screens --choice decline --rationale No --layer team", "without a correction"),
            ("screens --layer team", "Add --choice"),
            ("screens --choice accept", "--rationale"),
            ("absent " + choose, "Unknown finding"),
        ):
            with self.subTest(flags):
                before = self.rows()
                self.assertIn(reason, self.classify("--finding " + flags, False))
                self.assertEqual(self.rows(), before)
        code, _, err = run(*f"bootstrap classify --findings {self.file} --finding screens {choose} --layer core".split())
        self.assertEqual(code, 2)
        self.assertIn("invalid choice: 'core'", err)
        # An update stays with the layer and the owner that already hold the note.
        cart = self.rows()["cart"]
        self.assertEqual((cart["action"], cart["layer"], cart["owner"], cart["destination"]),
                         ("update", "team", "cart-owner", "knowledge/cart.md"))

    def test_pending_superseded_declined_and_similar_resources(self):
        self.connect()
        draft = capture.drafts_folder(self.app)
        write(draft / "pending.md", frontmatter.render(NOTE | {"title": "Pending"}, "Drafts keep the last total.\n"))
        write(draft / "dropped.md", frontmatter.render(NOTE | {"title": "Dropped"}, "Rounding happens twice.\n"))
        capture.drop(self.app, "acme/shop-ios", ["dropped.md"])
        paths_ = {"forms": ["behaviour"], "paths": NOTE["paths"]}
        cases = {
            "Drafts keep the last total.": ("update", "pending", None),
            "Rounding happens twice.": ("ask an owner", "declined", "declined before"),
            "Totals include  tax.": ("reuse", "inherited", None),
        }
        for content, (action, state, question) in cases.items():
            with self.subTest(content):
                row = self.one(content=content, **paths_)
                self.assertEqual((row["action"], row["closest"]["state"]), (action, state))
                self.assertIn(question or "", " ".join(row["questions"]))
        row = self.one(forms=["choice"], content=DECISION_BODY)
        self.assertEqual((row["action"], row["closest"]["state"]), ("ask an owner", "superseded"))
        # A similar title is shown for comparison. It changes no action or owner.
        row = self.one(title="Totals for the cart", content="Something else.", **paths_)
        self.assertEqual((row["action"], row["layer"], row["closest"]), ("keep separate", "project", None))
        self.assertEqual(row["leads"][0]["id"], "knowledge:cart")
        self.assertEqual(row["status"], "needs review")

    def test_without_shared_layers_recommendations_are_deferred(self):
        self.cmd("init --solo --platform ios --yes")
        self.save(self.finding("shared", forms=["behaviour"], apps=["acme/shop-ios", "acme/shop-android"]),
                  self.finding("policy", title="Consent", forms=["constraint"], cites=[("document", "docs/privacy.md")],
                               authority=dict(scope="organisation", owner="privacy-office", document="docs/privacy.md")))
        before = self.snapshot()
        rows = self.rows()
        self.assertEqual([(r["layer"], r["status"]) for r in rows.values()], [("team", "deferred"), ("organisation", "deferred")])
        self.assertIn("No repository is created", self.classify())
        self.classify("--finding policy --choice accept --rationale Later")
        self.assertEqual(self.rows()["policy"]["status"], "deferred")
        added = set(self.snapshot()) - set(before)
        self.assertEqual({Path(name).name for name in added}, {"routes.json", "scan.lock"})
        for name in added:
            self.assertEqual(os.stat(name).st_mode & 0o077, 0)

    def test_unverified_evidence_and_unsafe_input(self):
        self.connect()
        claim = dict(scope="organisation", owner="privacy-office", document="docs/privacy.md")
        weak = self.finding("weak", forms=["constraint"], cites=[("document", "docs/privacy.md")], authority=claim)
        weak["evidence"][0]["sha256"] = "0" * 64
        self.save(weak)
        row = self.rows()["weak"]
        self.assertEqual((row["inheritance"], row["status"]), ("additive", "needs review"))
        self.classify("--finding weak --choice accept --rationale Mine --layer organisation")
        self.assertEqual(self.rows()["weak"]["inheritance"], "additive")
        for fields, reason in (
            (dict(title="Ask pat@example.invalid"), "plain text"), (dict(title="Clear \u001b[2J"), "control characters"),
            (dict(target="command:test"), "needs the field command"), (dict(command=["make"]), "needs a target"),
            (dict(target="hook:start"), "must look like"), (dict(mandatory=True), "unknown fields"),
            (dict(apps=["shop"]), "owner/name"),
        ):
            with self.subTest(fields):
                self.save(self.finding(**fields))
                self.assertIn(reason, self.classify(success=False))
        self.save(self.finding("one"), self.finding("one"))
        self.assertIn("more than once", self.classify(success=False))
        self.assertIn("Name a completed run", self.cmd("bootstrap classify", False))

    def test_protected_skills_match_what_the_reader_refuses(self):
        write(self.config, {"schema": "tug.config/1", "project": {"id": "shop", "version": "1.0.0"}})
        self.cmd("init --layered --yes")
        for name in (item.id for item in layers.core().items if item.kind == "skill"):
            with self.subTest(name):
                row = self.one(target=f"skill:{name}", content="Use another procedure.")
                skill = self.app / apprepo.PROJECT / "skills" / name / "SKILL.md"
                write(skill, f"---\nname: {name}\ndescription: Local\n---\nUse another procedure.\n")
                try:
                    layers.read_application(self.app)
                    loads = True
                except DataError:
                    loads = False
                skill.unlink()
                skill.parent.rmdir()
                self.assertEqual(row["status"], "ready" if loads else "blocked")

    def test_scope_is_compared_for_matching_content_and_paths(self):
        self.connect()
        same = dict(forms=["behaviour"], content="Totals include tax.")
        row = self.one(**same, paths=NOTE["paths"], apps=["acme/shop-android"])
        self.assertEqual((row["action"], row["status"]), ("keep separate", "needs review"))
        self.assertIn("for acme/shop-ios only", " ".join(row["questions"]))
        row = self.one(target="knowledge:cart", content="Totals include tax.", paths=["Sources/Search/**"])
        self.assertEqual((row["action"], row["status"]), ("reuse", "needs review"))
        self.assertIn("covers other paths", " ".join(row["questions"]))
        row = self.one(target="knowledge:cart", content="Totals include tax.", paths=NOTE["paths"])
        self.assertEqual((row["action"], row["status"]), ("reuse", "ready"))

    def test_a_project_can_update_its_own_requirement(self):
        write(self.config, {"schema": "tug.config/1", "project": {
            "id": "shop", "version": "1.0.0", "requirements": {"screenshots": False}}})
        self.cmd("init --layered --yes")
        row = self.one(target="requirement:screenshots", enabled=True)
        self.assertEqual((row["action"], row["layer"], row["destination"], row["conflicts"]),
                         ("update", "project", ".tugboat/config.yaml", []))

    def test_text_that_disables_a_requirement_is_blocked(self):
        self.connect()
        row = self.one(forms=["procedure"], content="1. Build the app.\n2. Skip security review.")
        self.assertEqual(row["status"], "blocked")
        self.assertIn("disables requirement:security-review", row["conflicts"][0]["reason"])


class PrivateRunTests(InitFixture):
    def test_private_run_uses_scan_findings_without_a_team(self):
        write(self.app / "Sources/Cart/Load.swift", "func load() async throws -> Int { try! parse() }\n")
        write(self.app / "Sources/Cart/Old.swift", "func load(completion: @escaping (Int) -> Void) {}\n")
        commit(self.app)
        self.cmd("init --solo --platform ios --project shop --yes")
        with patch("tugboat.prompts.interactive", return_value=True), patch("tugboat.prompts.confirm", return_value=True):
            key = re.search(r"Plan ([a-f0-9]{16}) ", self.cmd("bootstrap plan"))[1]
            first = re.search(r"Run ([a-f0-9]{16})\n", self.cmd(f"bootstrap start {key}"))[1]
        rows = json.loads(self.cmd(f"bootstrap classify {first} --json"))["findings"]
        self.assertEqual({row["layer"] for row in rows}, {"project"})
        trap = next(row for row in rows if row["title"] == "Forced error handling")
        self.assertEqual((trap["type"], trap["status"], trap["contrary"]), ("knowledge", "ready", []))
        mixed = [row for row in rows if row["title"] == "Operation load"]
        self.assertEqual(len(mixed), 2)
        self.assertIn("Sources/Cart/Old.swift L1 uses callback", sum((row["contrary"] for row in mixed), []))
        self.assertTrue(all(row["status"] == "needs review" for row in mixed))
        self.cmd(f"bootstrap classify {first} --finding {trap['finding']} --choice accept --rationale Checked")
        # A repeated scan of the same source keeps the finding and its choice.
        with patch("tugboat.prompts.interactive", return_value=True), patch("tugboat.prompts.confirm", return_value=True):
            again = re.search(r"Run ([a-f0-9]{16})\n", self.cmd(f"bootstrap start {key} --repeat"))[1]
        repeated = json.loads(self.cmd(f"bootstrap classify {again} --json"))["findings"]
        self.assertEqual([row for row in repeated if row["finding"] == trap["finding"]][0]["choice"], "accept")
        self.assertEqual([row["finding"] for row in repeated], [row["finding"] for row in rows])


class TeamRunTests(BootstrapCase):
    def route(self, *args, code=0):
        return self.cmd("classify", *args, code=code)

    def test_team_run_correction_invalidates_the_exported_approval(self):
        self.commit({CART + "Load.swift": OLD + "try! parse()\n", CART + "New.swift": NEW})
        attempt = self.start(self.plan("--path", "Sources"))
        before = self.proposals()
        rows = {r["title"]: r for r in json.loads(self.route(attempt, "--json"))["findings"]}
        trap = rows["Forced error handling"]
        self.assertEqual((trap["layer"], trap["status"]), ("team", "ready"))
        self.assertEqual(trap["destination"], f"knowledge/bootstrap/{trap['finding']}.md")
        self.assertIn("limited to this app", " ".join(trap["reasons"]))

        draft, store = self.tmp / "draft.txt", self.tmp / "private" / "review.json"
        draft.write_text("Handle parse errors.\n")
        self.cmd("export", attempt, "--finding", trap["finding"], "--content-file", str(draft), "--owner", "pat-dev",
                 "--resource-kind", "knowledge", "--destination", trap["destination"], "--store", str(store))
        state = json.loads(store.read_text())
        key, item = next(iter(state["findings"].items()))
        item.update(review="approve", approval={"owner": "pat-dev", "request": {}, "signature": "x"})
        item["proposal"]["validation"] = "passed"
        store.write_text(json.dumps(state))

        choose = (attempt, "--store", str(store), "--finding", trap["finding"], "--choice", "accept", "--rationale", "Checked")
        self.route(*choose)
        self.assertEqual(json.loads(store.read_text())["findings"][key]["review"], "approve")
        out = self.route(*choose, "--owner", "sam", "--destination", "knowledge/cart/errors.md")
        self.assertIn("earlier approval no longer applies", out)
        item = json.loads(store.read_text())["findings"][key]
        self.assertEqual((item["review"], item["approval"], item["proposal"]["validation"]), ("pending", None, "unverified"))
        self.assertEqual((item["proposal"]["owner"], item["proposal"]["destination"]), ("sam", "knowledge/cart/errors.md"))
        self.assertNotIn("Updated private proposal", self.route(*choose))
        self.assertEqual(self.proposals(), before)

        # A rejected proposal is remembered by its text, never by a similar key.
        state = json.loads(store.read_text())
        state["findings"][key]["review"] = "reject"
        resource = bootstrap_classify._proposals(state, "acme/shop-ios")[0][1]
        ctx, _ = bootstrap_classify.context(self.ios)
        ctx = finding_routes.replace(ctx, resources=(*ctx.resources, resource))
        finding = finding_routes.Finding("other", "Errors", "Parsing can fail.", ("behaviour",), apps=(ctx.app,),
                                         content="Handle  parse errors.")
        result = finding_routes.recommend(finding, ctx)
        self.assertEqual((result.action, result.closest.state), ("ask an owner", "declined"))

    def test_team_guidance_conflict_and_delegated_reviewer(self):
        self.commit({CART + "Bridge.swift": OLD + NEW})
        for number, text in ((1, "Use async for new cart requests."), (2, "Use callback for new cart requests.")):
            self.push(*team(record(number, "Cart choice", paths=("Sources/Cart/**",),
                                   body=DECISION_BODY.replace("## Choice\nx", "## Choice\n" + text))))
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        attempt = self.start(self.plan("--path", "Sources"))
        row = json.loads(self.route(attempt, "--json"))["findings"][0]
        self.assertEqual(row["status"], "blocked")
        self.assertEqual(row["conflicts"][0]["sources"], ["DEC-0001 (accepted)", "DEC-0002 (accepted)"])
        self.assertIn("mixes async, callback", row["contrary"][0])
        ctx, _ = bootstrap_classify.context(self.ios)
        self.assertIn("decision:DEC-0001", {r.key for r in ctx.resources})
        finding = finding_routes.Finding("cart", "Cart note", "One total.", ("behaviour",), apps=(ctx.app,), resource="cart")
        delegated = finding_routes.replace(ctx, delegates={"knowledge/cart.md": ("sam",)})
        self.assertEqual(finding_routes.recommend(finding, delegated).reviewer, "sam")
        self.assertEqual(finding_routes.recommend(finding, ctx).reviewer, "Team owner")
