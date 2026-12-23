"""The offline review page and the choices it exports. Disposable Git sources, no network, model or host."""

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from test_bootstrap_classify import LABELS, LayeredFixture
from test_configlock import commit, write
from tugboat import assessment, paths, prompts

SCRIPT = Path(assessment.__file__).with_name("report_assets") / "assessment.js"
EMBEDDED = re.compile(r'<script type="application/json" id="assessment">(.*?)</script>', re.S)


class AssessmentFixture(LayeredFixture):
    def setUp(self):
        super().setUp()
        self.page = self.base / "report.html"
        self.review = self.base / "review.json"

    def data(self, flags=""):
        return json.loads(self.cmd(f"bootstrap report --findings {self.file} --json {flags}"))

    def items(self):
        return {item["key"]: item for item in self.data()["items"]}

    def report(self, success=True):
        return self.cmd(f"bootstrap report --findings {self.file} --output {self.page}", success)

    def export(self, *decisions, app=None):
        data = self.data()
        inputs = {item["key"]: item["inputs"] for item in data["items"]}
        rows = [dict({"inputs": inputs.get(row["key"], "0"), "rationale": "Checked"}, **row) for row in decisions]
        write(self.review, {"schema": assessment.CHOICES_SCHEMA, "app": app or data["app"],
                            "assessment": data["id"], "decisions": rows})

    def apply(self, flags="", success=True):
        return self.cmd(f"bootstrap apply-review --findings {self.file} --review {self.review} {flags}", success)

    def confirm(self, success=True):
        preview = self.apply(success=success)
        token = re.search(r"--confirm ([a-f0-9]{64})", preview)[1]
        return preview, self.apply("--confirm " + token, success)

    def reconciles(self, data):
        keys = [item["key"] for item in data["items"]]
        counts = data["counts"]
        self.assertEqual(counts["discovered"], keys)
        grouped = [key for name in assessment.GROUPS for key in counts[name]]
        self.assertCountEqual(grouped, keys)
        self.assertLessEqual(set(counts["undecided"]), set(counts["blocked"] + counts["proposed"]))


class ReportTests(AssessmentFixture):
    def test_empty_assessment(self):
        self.connect()
        self.save()
        data = self.data()
        self.reconciles(data)
        self.assertEqual(data["counts"]["discovered"], [])
        self.report()
        self.assertIn("tugboat assessment report", self.page.read_text())

    def test_mixed_layers_reconcile_and_match_the_cli(self):
        self.connect()
        self.save(*(self.finding(cites=case["cites"], **case["finding"]) for case in LABELS))
        data = self.data()
        self.reconciles(data)
        self.assertEqual(data, self.data())
        for name in ("duplicate", "blocked", "proposed"):
            self.assertTrue(data["counts"][name], name)
        self.assertTrue({"organisation", "team", "project"} <= {item["layer"] for item in data["items"]})
        self.assertEqual(data["coverage"]["state"], "partial")

        # The page, the JSON and classify describe the same findings.
        out = self.report()
        html = self.page.read_text()
        self.assertEqual(json.loads(EMBEDDED.search(html)[1]), data)
        routes = {row["finding"]: row for row in json.loads(self.classify("--json"))["findings"]}
        for item in data["items"]:
            row = routes[item["key"]]
            self.assertEqual((item["status"], item["type"], item["layer"], item["action"], item["destination"]),
                             (row["status"], row["type"], row["layer"], row["action"], row["destination"]))
        for name, keys in data["counts"].items():
            self.assertIn(f"  {name} {len(keys)}", out)

        items = {item["key"]: item for item in data["items"]}
        self.assertIn("Bash", " ".join(items["reviewer-shell"]["permissions"]))
        self.assertIn("own review", items["signing-files"]["permissions"][0])
        self.assertTrue(items["lint-skill"]["blocked_by"])
        self.assertNotIn(str(self.base), html)

    def test_large_assessment(self):
        self.connect()
        self.save(*(self.finding(f"note-{n}", title=f"Separate subject {n}", forms=["behaviour"]) for n in range(200)))
        data = self.data()
        self.reconciles(data)
        self.assertEqual(len(data["counts"]["undecided"]), 200)

    def test_page_is_inert_and_loads_nothing(self):
        self.connect()
        hostile = '</script><script>fetch("https://evil.invalid")</script><img src=x onerror=alert(1)><!--'
        self.save(self.finding("evil", title=hostile[:140], observation=hostile, content=hostile,
                               forms=["behaviour"], contrary=[hostile]))
        self.report()
        html = self.page.read_text()
        self.assertNotIn("<img", html)
        self.assertEqual(html.count("<script"), 2)
        self.assertEqual(html.count("</script>"), 2)
        self.assertEqual(json.loads(EMBEDDED.search(html)[1])["items"][0]["observation"], hostile)
        policy = re.search(r'Content-Security-Policy" content="([^"]+)"', html)[1]
        self.assertIn("default-src 'none'", policy)
        for tag, kind in (("style", "style-src"), ("script", "script-src")):
            body = re.search(rf"<{tag}>(.*?)</{tag}>", html, re.S)[1]
            digest = base64.b64encode(hashlib.sha256(body.encode()).digest()).decode()
            self.assertIn(f"{kind} 'sha256-{digest}'", policy)
        # Nothing on the page refers to another file or address, and the script uses no network or markup sink.
        self.assertIsNone(re.search(r"<(?:link|iframe|object|embed|form)\b|\s(?:src|action)=[\"']", html.split("<noscript>")[0]))
        script = SCRIPT.read_text()
        for word in ("fetch(", "XMLHttpRequest", "WebSocket", "sendBeacon", "innerHTML", "outerHTML", "eval(",
                     "insertAdjacentHTML", "document.write", "http:", "https:"):
            self.assertNotIn(word, script)

    def test_shared_titles_hold_no_path_of_any_machine(self):
        self.connect()
        titles = ("See /Users/someoneelse/project/notes", r"Build from C:\Users\pat\app", f"Copy of {self.app}/a",
                  "Logs under ~/private", "Read/write order")
        self.save(*(self.finding(f"note-{n}", title=title, forms=["behaviour"]) for n, title in enumerate(titles)))
        self.assertEqual([item["shared_title"] for item in self.data()["items"]], ["[redacted]"] * 4 + ["Read/write order"])

    def test_writes_only_its_own_private_file(self):
        self.connect()
        self.save(self.finding(forms=["behaviour"]))
        before = self.snapshot()
        self.data()
        self.assertEqual(self.snapshot(), before)
        out = self.cmd(f"bootstrap report --findings {self.file}")
        target = Path(re.search(r"browser: (.+)", out)[1])
        self.assertTrue(target.is_relative_to(paths.tug_home().resolve()))
        self.assertEqual(os.stat(target).st_mode & 0o077, 0)
        self.report()
        self.report()  # An earlier report is replaced.

        other = self.base / "other.html"
        write(other, "keep me")
        link = self.base / "link.html"
        link.symlink_to(self.page)
        for target, reason in ((self.app / "report.html", "outside the application"), (other, "not an earlier report"),
                               (link, "symbolic link")):
            out = self.cmd(f"bootstrap report --findings {self.file} --output {target}", False)
            self.assertIn(reason, out)
        self.assertEqual(other.read_text(), "keep me")
        self.assertFalse((self.app / "report.html").exists())

    def test_partial_scan(self):
        write(self.app / "Sources/Cart/Load.swift", "func load() {\n    try! parse()\n}\n")
        write(self.app / "Sources/Generated/G.swift", "struct G {}\n")
        commit(self.app)
        self.cmd("init --solo --platform ios --yes")
        with patch.object(prompts, "interactive", return_value=True), patch.object(prompts, "confirm", return_value=True):
            key = re.search(r"Plan ([0-9a-f]{16}) ", self.cmd("bootstrap plan --path Sources"))[1]
            attempt = re.search(r"Run ([0-9a-f]{16})", self.cmd(f"bootstrap start {key}"))[1]
        data = json.loads(self.cmd(f"bootstrap report {attempt} --json"))
        self.reconciles(data)
        self.assertEqual((data["run"], data["coverage"]["state"]), (attempt, "partial"))
        self.assertIn("in Sources", data["coverage"]["notes"][0])
        self.assertEqual([(item["origin"], item["editable"]) for item in data["items"]], [("scan", False)])
        item = data["items"][0]
        write(self.review, {"schema": assessment.CHOICES_SCHEMA, "app": data["app"], "assessment": data["id"],
                            "decisions": [{"key": item["key"], "inputs": item["inputs"], "choice": "investigate",
                                           "rationale": "Ask the owner", "content": "New text"}]})
        command = f"bootstrap apply-review {attempt} --review {self.review}"
        self.assertIn("no proposed text to edit", self.cmd(command, False))


class ApplyReviewTests(AssessmentFixture):
    def setUp(self):
        super().setUp()
        self.connect()
        self.save(self.finding("screens", title="Screen steps", forms=["procedure"], content="Check the list first."),
                  self.finding("cart", title="Totals", forms=["behaviour"]),
                  self.finding("later", title="Slow reload", forms=["behaviour"]),
                  self.finding("make", target="command:lint", command=["make", "lint"]),
                  self.finding("tool", target="command:lint", command=["swiftlint"]))

    def test_round_trip_keeps_other_choices(self):
        self.classify("--finding later --choice defer --rationale Earlier")
        self.export({"key": "screens", "choice": "accept", "correction": {"layer": "team"}},
                    {"key": "cart", "choice": "investigate"})
        before = self.snapshot()
        preview = self.apply()
        self.assertEqual(self.snapshot(), before)
        self.assertIn("Choice · none → accept", preview)
        self.assertIn("Layer · project → team", preview)
        self.assertIn("Destination · .tugboat/project/skills/screens/SKILL.md → skills/screens/SKILL.md", preview)
        self.assertIn("Nothing was saved", preview)
        self.assertEqual([(r["choice"], r["layer"]) for r in self.rows().values()][:2],
                         [(None, "project"), (None, "project")])
        self.assertIn("wrong", self.apply("--confirm " + "0" * 64, False))
        _, out = self.confirm()
        self.assertIn("Saved 2 choices privately", out)
        rows = self.rows()
        self.assertEqual((rows["screens"]["choice"], rows["screens"]["layer"]), ("accept", "team"))
        self.assertEqual((rows["cart"]["choice"], rows["later"]["choice"]), ("investigate", "defer"))
        items = self.items()
        self.assertEqual(items["screens"]["correction"], {"layer": "team"})
        self.assertNotIn("screens", self.data()["counts"]["undecided"])
        self.assertIn("cart", self.data()["counts"]["undecided"])
        self.assertIn("Nothing to save", self.apply())
        # Only private storage changed.
        changed = {name for name, raw in self.snapshot().items() if before.get(name) != raw}
        self.assertEqual({Path(name).name for name in changed} - {"review.json"}, {"routes.json"})

    def test_refusals_leave_valid_choices(self):
        self.export(
            {"key": "screens", "choice": "accept", "correction": {"destination": "../../.git/hooks/SKILL.md"}},
            {"key": "cart", "choice": "accept", "correction": {"layer": "core"}},
            {"key": "later", "choice": "defer"},
            {"key": "make", "choice": "accept"},
            {"key": "tool", "choice": "accept", "tools": ["Bash"]},
            {"key": "absent", "choice": "accept"})
        preview, out = self.confirm(success=False)
        for words in ("Refused screens", "Refused cart", "Refused make · It is blocked", "Refused tool",
                      "Refused absent · Unknown finding"):
            self.assertIn(words, preview)
        self.assertIn("Saved 1 choices", out)
        self.assertEqual({key: row["choice"] for key, row in self.rows().items() if row["choice"]}, {"later": "defer"})

        # Declining one side releases the other within the same review.
        self.export({"key": "make", "choice": "accept"}, {"key": "tool", "choice": "decline"})
        self.confirm()
        self.assertEqual((self.rows()["make"]["choice"], self.rows()["make"]["status"]), ("accept", "ready"))

    def test_bad_envelope_and_inside_checkout(self):
        self.export({"key": "cart", "choice": "defer"}, app="acme/other")
        self.assertIn("another application", self.apply(success=False))
        self.export({"key": "cart", "choice": "defer"}, {"key": "cart", "choice": "accept"})
        self.assertIn("more than once", self.apply(success=False))
        write(self.review, {"schema": assessment.CHOICES_SCHEMA, "decisions": []})
        self.assertIn("missing", self.apply(success=False))
        for row, reason in (
            (dict(choice="publish"), "choice"), (dict(choice="accept", rationale="Ask pat@example.invalid"), "contact"),
            (dict(choice="decline", correction={"owner": "me"}), "without a correction"),
            (dict(choice="accept", correction={"tools": "Bash"}), "unknown fields"),
        ):
            with self.subTest(reason):
                self.export({"key": "cart", **row})
                self.assertIn(reason, self.apply(success=False))
        self.assertFalse(any(row["choice"] for row in self.rows().values()))

    def test_stale_evidence_refuses_only_the_dependent_choice(self):
        write(self.app / "Sources/Other.swift", "struct Other {}\n")
        commit(self.app)
        self.save(self.finding("cart", title="Totals", forms=["behaviour"]),
                  self.finding("other", title="Other type", forms=["behaviour"], cites=[("code", "Sources/Other.swift")]))
        self.export({"key": "cart", "choice": "accept"}, {"key": "other", "choice": "accept"})
        token = re.search(r"--confirm ([a-f0-9]{64})", self.apply())[1]
        write(self.app / "Sources/Cart/Cart.swift", "struct Cart { let total: Int }\n")
        commit(self.app)
        self.assertIn("Preview again", self.apply("--confirm " + token, False))
        preview, _ = self.confirm(success=False)
        self.assertIn("Refused cart · The finding or what it was compared with changed", preview)
        self.assertEqual({key: row["choice"] for key, row in self.rows().items()}, {"cart": None, "other": "accept"})

    def test_preview_names_the_proposals_and_approvals_it_would_change(self):
        cited = dict(kind="code", path="Sources/Cart/Cart.swift", revision="a" * 40, sha256="0" * 64)
        proposal = dict(
            key="screens", source="acme/shop-ios", source_revision="a" * 40, observation="Screens repeat.",
            content="Check the list first.", evidence=[cited], coverage=["Cart"], exceptions=[],
            confidence_rationale="One module.", owner="alice", resource_kind="skill", destination="skills/screens/SKILL.md",
            validation="passed", adoption="proposed", enforcement="advisory", inheritance="default")
        write(self.base / "proposal.json", proposal)
        store = self.base / "private" / "store.json"
        self.cmd(f"proposal --store {store} import {self.base / 'proposal.json'}")
        self.export({"key": "screens", "choice": "accept", "correction": {"owner": "bob"}},
                    {"key": "cart", "choice": "accept", "correction": {"owner": "bob"}})
        before = self.snapshot()
        preview = self.apply(f"--store {store}")
        self.assertIn("will change and need validation and review again.\n", preview)
        self.assertNotIn("approval will be removed", preview)
        self.assertIn("Saving also changes private proposals: 1. Approvals removed: 0.", preview)
        self.assertEqual(self.snapshot(), before)
        token = re.search(r"--confirm ([a-f0-9]{64})", preview)[1]

        # An approval granted after the preview is not removed without a new one.
        state = json.loads(store.read_text())
        next(iter(state["findings"].values()))["approval"] = {"owner": "alice"}
        store.write_text(json.dumps(state))
        self.assertIn("Preview again", self.apply(f"--store {store} --confirm {token}", False))
        preview = self.apply(f"--store {store}")
        self.assertIn("Its earlier approval will be removed.", preview)
        self.assertIn("Approvals removed: 1.", preview)
        token = re.search(r"--confirm ([a-f0-9]{64})", preview)[1]
        self.assertIn("The earlier approval no longer applies.", self.apply(f"--store {store} --confirm {token}"))
        item = next(iter(json.loads(store.read_text())["findings"].values()))
        self.assertEqual((item["approval"], item["proposal"]["owner"]), (None, "bob"))

    def test_edited_text_reaches_the_findings_file(self):
        edited = "Check the list and the empty state first."
        self.export({"key": "screens", "choice": "accept", "content": edited},
                    {"key": "make", "choice": "defer", "content": "rm -rf"})
        before = self.file.read_bytes()
        preview = self.apply(success=False)
        self.assertIn("-Check the list first.", preview)
        self.assertIn("+" + edited, preview)
        self.assertIn("Edit a command in the findings file", preview)
        self.assertEqual(self.file.read_bytes(), before)
        _, out = self.confirm(success=False)
        rows = {row["key"]: row for row in json.loads(self.file.read_text())["findings"]}
        self.assertEqual(rows["screens"]["content"], edited)
        self.assertNotIn("content", rows["make"])
        self.assertEqual(self.rows()["screens"]["choice"], "accept")
        self.assertEqual(self.items()["screens"]["proposed"], edited)
        self.assertIn("tug layer project --findings FILE --select screens --preview", out)

        inside = self.app / "findings.json"
        shutil.copy(self.file, inside)
        self.file = inside
        self.export({"key": "screens", "choice": "accept", "content": "Another."})
        self.assertIn("outside the application checkout", self.apply(success=False))


class ProjectHandoffTests(AssessmentFixture):
    """The first end-to-end use: a reviewed finding becomes the Project diff that `tug layer project` shows."""

    def test_reviewed_text_is_the_applied_text(self):
        self.cmd("init --solo --project shop --repo acme/shop-ios --yes")
        self.save(self.finding("screen", target="skill:add-screen", forms=["procedure"], content="Check first."))
        self.assertIn("Would add skill:add-screen", self.items()["screen"]["lock"])
        self.export({"key": "screen", "choice": "accept", "content": "Check adjacent screens first."})
        self.confirm()
        command = f"layer project --findings {self.file} --select screen"
        preview = self.cmd(command + " --preview")
        self.assertIn("+Check adjacent screens first.", preview)
        self.cmd(command + " " + re.search(r"--confirm-lock [a-f0-9]{64}", preview)[0])
        applied = self.app / ".tugboat/project/skills/add-screen/SKILL.md"
        self.assertIn("Check adjacent screens first.", applied.read_text())
        item = self.items()["screen"]
        self.assertEqual((item["group"], item["status"]), ("covered", "ready"))
        self.assertIn("already in effect", item["lock"])


# Enough of a document to run the page. It refuses a child that a browser would print as "[object ...]".
DOCUMENT = """
const input = JSON.parse(require('fs').readFileSync(0));
let focused = null;
class Element {
  constructor(tagName) { this.tagName = tagName; this.children = []; this.dataset = {}; this.listeners = {}; this.hidden = false; }
  append(...found) {
    for (const child of found) {
      if (typeof child !== "string" && !(child instanceof Element)) throw new Error("Not a node or text: " + String(child));
      this.children.push(child);
    }
  }
  replaceChildren(...found) { this.children = []; this.append(...found); }
  addEventListener(name, listener) { this.listeners[name] = listener; }
  setAttribute(name, value) { if (name === "data-count") this.dataset.count = value; else this[name] = value; }
  querySelectorAll() { return []; }
  focus() { focused = this; }
  fire(name) { this.listeners[name]({ target: this, preventDefault() {} }); }
}
const all = (node) => [node, ...node.children.filter((child) => child instanceof Element).flatMap(all)];
const root = new Element("main");
global.window = { localStorage: { getItem: () => null, setItem() {}, removeItem() {} } };
global.document = { createElement: (tag) => new Element(tag), addEventListener() {},
  getElementById: (id) => id === "app" ? root : { textContent: JSON.stringify(input) } };
"""


@unittest.skipUnless(shutil.which("node"), "requires Node.js")
class PageLogicTests(AssessmentFixture):
    """The counts, filters, links and export of the page, run without a browser."""

    def node(self, body, setup="const input = JSON.parse(require('fs').readFileSync(0));"):
        program = f"{setup}\nconst core = require({json.dumps(str(SCRIPT))});\n{body}"
        done = subprocess.run([shutil.which("node"), "-e", program], input=json.dumps(self.given), capture_output=True,
                              text=True, timeout=30, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def test_every_card_renders_and_links_show_hidden_findings(self):
        self.connect()
        self.save(*(self.finding(cites=case["cites"], **case["finding"]) for case in LABELS))
        self.given = self.data()
        result = self.node("""
const nodes = () => all(root);
for (const details of nodes().filter((n) => n.tagName === "details")) { details.open = true; details.fire("toggle"); }
const item = input.items.find((entry) => entry.blocked_by.length);
const card = (key) => nodes().find((n) => n.id === "item-" + key);
const links = all(card(item.key)).filter((n) => n.tagName === "a");
const target = card(links[0].children[0]);
const search = nodes().find((n) => n.type === "search");
search.value = item.key; search.fire("input");
const hiddenBefore = target.hidden;
links[0].fire("click");
const details = all(target).find((n) => n.tagName === "details");
process.stdout.write(JSON.stringify({
  links: links.map((n) => n.children[0]), waits: item.blocked_by, hiddenBefore, hidden: target.hidden, open: details.open,
  focused: focused === all(details).find((n) => n.tagName === "summary"),
  message: nodes().find((n) => n.role === "status").textContent,
}));
""", DOCUMENT)
        self.assertEqual(result["links"], result["waits"])
        self.assertEqual((result["hiddenBefore"], result["hidden"], result["open"], result["focused"]), (True, False, True, True))
        self.assertEqual(result["message"], f"Cleared the filters to show {result['waits'][0]}.")

    def test_counts_filters_and_export_round_trip(self):
        self.connect()
        self.save(*(self.finding(cites=case["cites"], **case["finding"]) for case in LABELS),
                  self.finding("screens", title="Screen steps", forms=["procedure"], content="Check the list."),
                  self.finding("elsewhere", title="Copy from /Users/someoneelse/app", forms=["behaviour"]))
        data = self.data()
        self.given = data
        result = self.node("""
const items = input.items, drafts = {};
const screens = items.find((item) => item.key === "screens");
const whole = core.counts(items, drafts);
const team = items.filter((item) => core.matches(item, {layer: "team"}, drafts));
drafts.screens = Object.assign(core.newDraft(screens), {choice: "accept", content: "Check the list twice."});
const missing = core.exportReview(input, drafts).missing;
drafts.screens.choice = "";
const unchosen = core.exportReview(input, drafts).unchosen;
const kept = core.unpack(input, JSON.parse(JSON.stringify(core.pack(input, drafts)))).screens.content;
drafts.screens.choice = "accept";
drafts.screens.rationale = "Checked";
drafts.screens.correction = {layer: "team", owner: ""};
const review = core.exportReview(input, drafts).review;
const restored = core.importReview(input, review);
const changed = core.importReview(input, Object.assign({}, review, {decisions: [Object.assign({}, review.decisions[0], {inputs: "0"})]}));
process.stdout.write(JSON.stringify({
  whole, after: core.counts(items, drafts), team: core.counts(team, drafts), teamKeys: team.map((item) => item.key),
  search: items.filter((item) => core.matches(item, {search: "screen STEPS"}, drafts)).map((item) => item.key),
  decided: items.filter((item) => core.matches(item, {decision: "accept"}, drafts)).map((item) => item.key),
  bulk: items.filter((item) => !core.bulkRefusal(item, "accept")).map((item) => item.status),
  missing, unchosen, kept, review, restored, changed, summary: core.summary(input, drafts),
}));
""")
        self.assertEqual(result["whole"], data["counts"])
        self.assertEqual(result["team"]["discovered"], result["teamKeys"])
        self.assertCountEqual(sum((result["team"][name] for name in assessment.GROUPS), []), result["teamKeys"])
        self.assertEqual(set(data["counts"]["undecided"]) - set(result["after"]["undecided"]), {"screens"})
        self.assertIn("screens", result["search"])
        self.assertLess(len(result["search"]), len(data["items"]) / 2)
        self.assertEqual(result["decided"], ["screens"])
        self.assertEqual(set(result["bulk"]), {"ready"})
        self.assertEqual((result["missing"], result["unchosen"]), (["screens"], ["screens"]))
        self.assertEqual(result["kept"], "Check the list twice.")
        self.assertEqual(result["restored"]["drafts"]["screens"]["content"], "Check the list twice.")
        self.assertEqual(result["changed"], {"drafts": {}, "skipped": ["screens"]})
        self.assertIn("- elsewhere · [redacted] · ", result["summary"])
        for hidden in ("Sources/", "/Users/someoneelse", "Check the list", "Checked", "application maintainer"):
            self.assertNotIn(hidden, result["summary"])

        # The exported file is what the CLI accepts.
        write(self.review, result["review"])
        _, out = self.confirm()
        self.assertIn("Saved 1 choices", out)
        self.assertEqual(self.items()["screens"]["layer"], "team")


if __name__ == "__main__":
    unittest.main()
