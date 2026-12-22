"""Follow CHECKOUT-42 as static Markdown and verify its examples against the resolver."""

import re
import unittest
from dataclasses import replace

from test_readme_start import README, REPOSITORY, ROOT
from tugboat import layers, resolution, team_repo
from tugboat.layers import Category, Item, Layer, Role

GUIDE = ROOT / "src/tugboat/starter" / team_repo.GUIDE
CHOICES = {
    "solo": ("solo-app", Role.PROJECT, "estimate flag", "no shared approval",
             "#start-without-a-team", "Release", "Retest the corrected screen"),
    "team": ("team", Role.TEAM, "mobile formatter", "grants no approval",
             "/blob/main/docs/layered-setup.md#attach-or-change-a-shared-source", "Release", "Compare both apps"),
    "organisation": ("organisation", Role.PROJECT, "missing independent review", "rejects the conflicting override",
                     "/blob/main/docs/layered-setup.md#use-organisation-without-team", "Security review", "Remove the override"),
}


def links(text):
    return re.findall(r"\[([^\]]+)\]\(([^)]+)\)", text)


class WalkthroughTests(unittest.TestCase):
    def setUp(self):
        guide = GUIDE.read_text(encoding="utf-8")
        self.example = guide.split("## Explore\n")[1].split("\n## For maintainers")[0]
        parts = re.split(r"^#{3,4} (.+)$", self.example, flags=re.M)
        self.chooser = parts[0]
        self.sections = {title.lower().replace(" ", "-"): text for title, text in zip(parts[1::2], parts[2::2])}
        self.assertEqual(len(self.sections), 12)
        self.assertEqual(len(parts), 25)

    def test_static_entries_and_choices(self):
        public = "src/tugboat/starter/" + team_repo.GUIDE + "#explore"
        entries = [label for label, url in links(README.read_text(encoding="utf-8")) if url == public]
        self.assertTrue(entries)
        self.assertTrue(all("fictional" in label for label in entries))
        self.assertIn("Fictional walkthrough", self.chooser)
        self.assertIn("CHECKOUT-42", self.chooser)
        self.assertIn("Tab", self.chooser)
        self.assertIn("Enter", self.chooser)
        self.assertEqual([url for _, url in links(self.chooser)],
                         ["#fictional-" + case[0] for case in CHOICES.values()])
        # Exclude raw HTML, embedded resources, reference links and automatic URLs.
        self.assertNotRegex(self.example, r"(?m)<|!\[|^\s*\[.+\]:|\]\[|(?<!\()https?://")
        for title, section in self.sections.items():
            self.assertTrue(title.startswith("fictional-"))
            self.assertIn(("Restart", "#explore"), links(section))
            for label, target in links(section):
                if not target.startswith("#"):
                    self.assertTrue(label.startswith("Real setup"))
                    self.assertTrue(title.endswith("-report"))

    def test_six_routes_and_report_evidence(self):
        for name, (entry, glossary, label, review, setup, blocked, remedy) in CHOICES.items():
            with self.subTest(scenario=name):
                scenario = self.sections["fictional-" + entry]
                self.assertIn("Project defines `swift test`", scenario)
                self.assertIn(f"{glossary.title()} glossary", scenario)
                self.assertIn("Estimated", scenario)
                prefix = "#fictional-" + name
                self.assertEqual([url for _, url in links(scenario)],
                                 [prefix + "-label", prefix + "-review", "#explore"])
                for suffix, expected in (("-label", label), ("-review", review)):
                    outcome = self.sections[f"fictional-{name}{suffix}"]
                    self.assertIn(expected, outcome)
                    self.assertEqual([url for _, url in links(outcome)], [prefix + "-report", "#explore"])
                report = self.sections[f"fictional-{name}-report"]
                self.assertIn("CHECKOUT-42 · Build 184", report)
                self.assertEqual([url for _, url in links(report)], [REPOSITORY + setup, "#explore"])
                rows = [line.strip("|").split("|") for line in report.splitlines() if line.startswith("|")][2:]
                self.assertEqual(len(rows), 4)
                results = {}
                for row in rows:
                    check, result, reason, action = (cell.strip() for cell in row)
                    self.assertTrue(reason and action)
                    results[check] = result
                self.assertEqual(results, {"Confirmed fee": "Passed", "Estimate label": "Failed",
                                           blocked: "Blocked", "Pricing offline": "Untested"})
                self.assertIn(remedy, report)
        self.assertIn("cannot remove this requirement", self.sections["fictional-organisation-review"])

    def test_sources_and_mandatory_review(self):
        # Resolve in memory. No command execution, repository, task or approval is needed.
        test = Item("test", "command", "project", layers.CONFIG, "1.0.0", Category.DEFAULT, command=("swift", "test"))
        terms = Item("payments", "knowledge", "all", "knowledge/payments.md", "1.0.0", Category.ADDITIVE,
                     content="Estimated")
        review = Item("security-review", "requirement", "all", layers.MANIFEST, "1.0.0", Category.MANDATORY,
                      enabled=True)
        for name, (_, glossary, *_) in CHOICES.items():
            with self.subTest(scenario=name):
                inventory = [layers.core()]
                project = Layer(Role.PROJECT, "shop", "1.0.0", (test,) if name == "team" else (test, terms))
                if name == "team":
                    inventory.append(Layer(Role.TEAM, "payments", "1.0.0", (terms,)))
                if name == "organisation":
                    inventory.append(Layer(Role.ORGANISATION, "standards", "1.0.0", (review,)))
                resolved = resolution.resolve([*inventory, project], platform="ios", repo=None)
                sources = {(d.item.kind, d.item.id): d.role for d in resolved.effective}
                self.assertEqual(sources["command", "test"], Role.PROJECT)
                self.assertEqual(sources["knowledge", "payments"], glossary)
                if name != "organisation":
                    self.assertNotIn(("requirement", "security-review"), sources)
                    continue
                self.assertEqual(sources["requirement", "security-review"], Role.ORGANISATION)
                override = replace(review, source=layers.CONFIG, enabled=False)
                conflict = replace(project, items=(*project.items, override))
                with self.assertRaisesRegex(layers.Conflict, "contradictory requirements"):
                    resolution.resolve([*inventory, conflict], platform="ios", repo=None)
