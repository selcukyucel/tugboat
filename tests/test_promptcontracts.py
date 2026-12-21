import json
import shutil
import tempfile
import unittest
from pathlib import Path

from tugboat import promptcontracts
from tugboat.errors import DataError
from tugboat.strict_json import read_json_file


class PromptContractTests(unittest.TestCase):
    def setUp(self):
        self.data = read_json_file(promptcontracts.ROOT / "prompt-contracts.json")
        self.entries = read_json_file(Path(__file__).with_name("bundled-prompts.json"))["prompts"]
        self.by_name = {item["id"]: item for item in self.data["prompts"]}

    def check_contracts(self):
        return promptcontracts.validate_contracts(self.data, self.entries)

    def test_bundled_sources_match_reviewed_manifest(self):
        actual = promptcontracts.manifest()
        self.assertEqual(actual["schema"], "tug.bundled-prompts/1")
        self.assertEqual(actual["prompts"].keys(), self.entries.keys())
        for name, entry in self.entries.items():
            with self.subTest(name=name):
                self.assertEqual(actual["prompts"][name], entry)

    def test_local_overlap_and_field_discovery_have_separate_read_scopes(self):
        skills = promptcontracts.ROOT / "skills"
        for skill, reference, command, forbidden in (
            ("tug-story-report", "progress.md", "tug task overlap", ("tug stories jql", "tug profile", "tug stories discussion")),
            ("tug-setup-check", "fields.md", "tug stories fields", ("tug doctor", "tug setup ", "tug stories jql")),
        ):
            folder = skills / skill
            router = (folder / "SKILL.md").read_text()
            self.assertIn(f"]({reference})", router)
            procedure = (folder / reference).read_text()
            self.assertIn(command, procedure)
            for other in forbidden:
                self.assertNotIn(other, procedure)

    def test_pilot_and_versioned_dependencies(self):
        contracts = self.check_contracts()
        self.assertTrue({"reviewer", "tug-analyse-code", "tug-acceptance-report"} <= contracts.keys())
        self.assertIn("reviewer", contracts["tug-analyse-code"]["handoffs"])
        self.assertIn("acceptance-verifier", contracts["tug-acceptance-report"]["handoffs"])

    def test_missing_fields_and_unrecognised_authority(self):
        for name, item in self.by_name.items():
            for field in list(item):
                with self.subTest(name=name, field=field):
                    value = item.pop(field)
                    with self.assertRaises(DataError):
                        self.check_contracts()
                    item[field] = value
        self.by_name["tug-analyse-code"]["grant_write"] = True
        with self.assertRaisesRegex(DataError, "unknown fields"):
            self.check_contracts()

    def test_unsupported_versions_and_incompatible_reviewer(self):
        reviewer = self.by_name["reviewer"]
        for field, value, reason in (
            ("version", True, "whole number"),
            ("version", 0, "between"),
            ("tools", ["Read", "Write"], "match tools to starter/agents/reviewer.md"),
            ("output", "tug.review-response/99", "response schema"),
            ("authority", " ", "cannot be empty"),
        ):
            with self.subTest(field=field):
                original = reviewer[field]
                reviewer[field] = value
                with self.assertRaisesRegex(DataError, reason):
                    self.check_contracts()
                reviewer[field] = original
        self.data["schema"] = "tug.prompt-contracts/2"
        with self.assertRaisesRegex(DataError, "use schema"):
            self.check_contracts()

    def test_ambiguous_and_missing_references(self):
        skill = self.by_name["tug-analyse-code"]
        for targets, reason in (
            (["absent"], "unknown handoff"),
            (["reviewer", "reviewer"], "more than once"),
            (["tug-analyse-code"], "circular handoff"),
        ):
            skill["handoffs"] = targets
            with self.assertRaisesRegex(DataError, reason):
                self.check_contracts()
        skill["handoffs"] = ["reviewer"]
        self.by_name["reviewer"]["handoffs"] = ["tug-analyse-code"]
        with self.assertRaisesRegex(DataError, "circular handoff"):
            self.check_contracts()
        self.by_name["reviewer"]["handoffs"] = []
        self.data["prompts"].append(skill)
        with self.assertRaisesRegex(DataError, "duplicate prompt id"):
            self.check_contracts()

    def test_independent_versions_and_rollback(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in ("skills", "starter/agents"):
                shutil.copytree(promptcontracts.ROOT / name, root / name)
            source = root / "prompt-contracts.json"
            original = (promptcontracts.ROOT / source.name).read_bytes()
            source.write_bytes(original)
            before = promptcontracts.manifest(root)
            self.by_name["reviewer"]["version"] += 1
            source.write_text(json.dumps(self.data), encoding="utf-8")
            after = promptcontracts.manifest(root)
            old, new = before["prompts"], after["prompts"]
            self.assertNotEqual(old["reviewer"]["contract"]["sha256"], new["reviewer"]["contract"]["sha256"])
            self.assertEqual(old["reviewer"]["sha256"], new["reviewer"]["sha256"])
            self.assertEqual(old["tug-analyse-code"], new["tug-analyse-code"])
            self.assertEqual(old["acceptance-verifier"], new["acceptance-verifier"])
            source.write_bytes(original)
            self.assertEqual(promptcontracts.manifest(root), before)

    def test_missing_source_names_contract_file_and_remedy(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = promptcontracts.ROOT / "prompt-contracts.json"
            (root / source.name).write_bytes(source.read_bytes())
            with self.assertRaisesRegex(DataError, "prompt-contracts.json.*restore the missing prompt"):
                promptcontracts.manifest(root)

    def test_permissions_validators_and_roles_are_mandatory(self):
        for name, field, value, reason in (
            ("reviewer", "authority", "Write files and waive checks.", "unsupported permission"),
            ("tug-analyse-code", "handoffs", [], "required handoffs"),
            ("tug-analyse-code", "handoffs", ["reviewer"], "required handoffs"),
            ("tug-acceptance-report", "validation", "Skip evidence checks.", "require validator"),
            ("tug-acceptance-report", "handoffs", ["reviewer"], "required handoffs"),
            ("tug-post-comment", "intent", "implement", "non-reserved"),
        ):
            with self.subTest(name=name, field=field):
                item = self.by_name[name]
                original = item[field]
                item[field] = value
                with self.assertRaisesRegex(DataError, reason):
                    self.check_contracts()
                item[field] = original
