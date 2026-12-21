import json
import os
from unittest import mock

from tugboat import aitools, hook, hostfiles, observed
from test_taskstart import StartCase, KEY, LISTED
from test_decisions import record, team
from test_init import to_contract_2
from test_knowledge import note
from test_rules import RuleCase, rule


class GuidanceTests(RuleCase):
    def setUp(self):
        super().setUp()
        flag = mock.patch.dict(os.environ, {"TUG_CONTEXT_ON_DEMAND": "0"})
        flag.start()
        self.addCleanup(flag.stop)

    def lookup(self, *args):
        code, out, err = self.tug(self.ios, "context", *args)
        self.assertEqual((code, err), (0, ""), out)
        return out

    def large_team(self):
        def module(i):
            return {1: "UI", 2: "Auth"}.get(i, f"M{i}")

        self.adopt(
            *(rule(f"COM-{i:03}", f"Global {i}", mode="required") for i in range(100, 200)),
            *(note(f"module{i}.md", f"Module {i} note", [f"{module(i)}/**"]) for i in range(150)),
            *(team(record(i, f"Choice {i}", paths=(f"{module(i)}/**",))) for i in range(1, 50)),
            team(record(50, "Shared choice", paths=(), repo=None)),
            *((f"skills/example-{i}/SKILL.md", f"---\nname: example-{i}\ndescription: Example {i}.\n---\n\nProcedure {i}.") for i in range(40)),
        )

    def test_large_team_expansion_and_rollback(self):
        self.large_team()
        original = self.instructions(self.ios)
        with mock.patch.dict(os.environ, {"TUG_CONTEXT_ON_DEMAND": "1"}):
            compact = self.instructions(self.ios)
        self.assertIn("tug context PATH...", compact)
        self.assertIn("COM-199", compact)
        self.assertNotIn("Module 1 note", compact)
        self.assertNotIn("Choice 1.", compact)
        ui = self.lookup("UI/View.swift")
        self.assertLess(len(compact.split()) + len(ui.split()), len(original.split()))
        self.assertIn("Shared choice", ui)
        self.assertIn("Choice 1)", ui)
        self.assertIn("Module 1 note", ui)
        self.assertNotIn("Module 2 note", ui)
        self.assertNotIn("Procedure", ui)
        expanded = json.loads(self.lookup("--manifest", "UI/View.swift", "Auth/"))
        self.assertIn("Module 2 note", expanded["guidance"])
        self.assertIn("Choice 2)", expanded["guidance"])
        self.assertEqual(expanded["guidance_bytes"], len(expanded["guidance"].encode()))
        self.assertIn("security-reviewer", expanded["guidance"])
        self.assertNotIn("security-reviewer", ui)
        sources = expanded["sources"]
        for folder, expected in (("policies", 100), ("knowledge", 150), ("decisions", 50)):
            self.assertEqual(sum(f"/{folder}/" in row["source"] for row in sources), expected)
        skills = [row for row in sources if "/skills/example-" in row["source"]]
        self.assertEqual(len(skills), 40)
        self.assertTrue(all(row["status"] == "excluded" for row in skills))
        self.assertNotIn("## The daily loop", compact)
        self.assertNotIn("tug task recover KEY", compact)
        self.assertEqual(self.lookup("--workflow", "development").count("## The daily loop"), 1)
        self.assertIn("tug task recover KEY", self.lookup("--workflow", "recovery"))
        self.assertTrue(all(f"COM-{i}" in compact for i in range(100, 200)))
        self.assertEqual(self.lookup("UI/View.swift"), ui)
        revision = self.adopt(note("module2.md", "Updated security guidance", ["Auth/**"]))
        restored = self.instructions(self.ios)
        self.assertIn("Module 1 note", restored)
        self.assertIn("## The daily loop", restored)
        fresh = self.lookup("Auth/Login.swift")
        self.assertIn(revision, fresh)
        self.assertIn("Updated security guidance", fresh)
        self.assertNotIn("Module 1 note", fresh)

    def test_missing_mandatory_policy_and_invalid_path(self):
        path, text = rule("COM-100", "Required policy", mode="required", body="Important " * 100 + "\n## Why\nSafety.\n## How to check\nReview.")
        self.adopt((path, text))
        self.instructions(self.ios)
        result = json.loads(self.lookup("--manifest", "View.swift"))
        self.assertIn("truncated", {row["status"] for row in result["sources"]})
        self.assertIn(path, result["guidance"])
        code, _, err = self.tug(self.ios, "context", "../outside")
        self.assertEqual(code, 1)
        self.assertIn("outside this repo", err)
        host = self.ios / ".claude/rules/tugboat.md"
        host.unlink()
        code, _, err = self.tug(self.ios, "context", "View.swift")
        self.assertEqual(code, 1)
        self.assertIn("host instructions", err)
        self.instructions(self.ios)
        (self.ios / ".tugboat/team" / path).unlink()
        code, out, err = self.tug(self.ios, "context", "View.swift")
        self.assertEqual(code, 1)
        self.assertIn(path, err)
        self.assertFalse(out)
        code, out, err = self.tug(self.ios, "context", "--manifest", "View.swift")
        self.assertEqual((code, err), (1, ""))
        self.assertIn(path, json.loads(out)["gaps"][0])

    def test_unverified_notes_remain_private_in_both_outputs(self):
        to_contract_2(self)
        policy = {"schema": "tug.note-evidence/1", "repos": ["acme/shop-ios"], "notes": {}}
        self.adopt(("knowledge/evidence.json", json.dumps(policy)),
                   note("sensitive.md", "Hidden advice", ["UI/**"]))
        self.instructions(self.ios)
        for args in ([], ["--manifest"]):
            code, out, err = self.tug(self.ios, "context", "UI/View.swift", *args)
            self.assertEqual((code, err), (1, ""), out)
            self.assertIn("withheld", out)
            self.assertNotIn("sensitive.md", out)
            self.assertNotIn("Hidden advice", out)

    def test_risk_guides_follow_review_scope_on_every_host(self):
        self.adopt((aitools.FILE, json.dumps({
            "schema": "tug.ai-tools/1", "agent_tools": [aitools.agent_entry(tool) for tool in observed.SURFACES],
            "models": [], "mcp_servers": [],
        })))
        self.instructions(self.ios)
        for surface in observed.SURFACES:
            data = json.loads(self.lookup("--surface", surface, "--role", "reviewer", "--manifest", "CheckoutView.swift"))
            included = {row["source"].split("#")[-1] for row in data["sources"]
                        if "investigation-v1.md#" in row["source"] and row["status"] == "included"}
            self.assertEqual(included, {"investigation", "payments", "ui"})
            self.assertIn("reconciliation", data["guidance"])
            self.assertIn("accessibility", data["guidance"])
        copy = self.lookup("--role", "acceptance-verifier", "Payments/Copy.strings")
        self.assertEqual(copy.count("Review guide v1"), 1)
        self.assertNotIn("Review guide v1", self.lookup("CheckoutView.swift"))

    def test_missing_and_changed_host_prompts(self):
        self.adopt((aitools.FILE, json.dumps({
            "schema": "tug.ai-tools/1", "agent_tools": [aitools.agent_entry(tool) for tool in observed.SURFACES],
            "models": [], "mcp_servers": [],
        })))
        self.instructions(self.ios)
        for surface in observed.SURFACES:
            path = hostfiles.CODEX_SKILLS if surface == observed.CODEX else hostfiles.SKILLS_FOLDER
            data = json.loads(self.lookup("--surface", surface, "--manifest", "--intent", "review-change"))
            self.assertEqual(data["layout"], path)
            self.assertIn("tug-analyse-code", data["contracts"])
            self.assertEqual(data["selected"], "tug-analyse-code")
            self.assertIn("security-reviewer", self.lookup("--surface", surface, "--role", "security-reviewer"))
        (self.ios / ".claude/skills/tug-analyse-code/SKILL.md").unlink()
        agent = self.ios / ".claude/agents/reviewer.md"
        agent.unlink()
        agent.write_text("changed")
        code, out, err = self.tug(self.ios, "context", "--manifest", "UI/View.swift")
        self.assertEqual((code, err), (1, ""))
        gaps = " ".join(json.loads(out)["gaps"])
        self.assertIn("tug-analyse-code is missing", gaps)
        self.assertIn("reviewer differs from the approved prompt", gaps)
        self.assertIn(".agents/skills", self.lookup("--surface", "codex", "UI/View.swift"))

    @mock.patch.dict(os.environ, {"TUG_CONTEXT_ON_DEMAND": "1"})
    def test_late_write_adds_security_without_changing_permissions(self):
        from test_estate import MAP

        self.adopt(("estate/estate.json", json.dumps(MAP)), note("security.md", "Credential handling", ["Auth/**"]))
        compact = self.instructions(self.ios)
        self.assertNotIn("@sam", compact)
        self.assertIn("@sam", self.lookup("Sources/Checkout/Payments/Price.swift"))
        def write(name):
            return hook.pre_tool_use(json.dumps({"cwd": str(self.ios), "session_id": "direct",
                "transcript_path": "/tmp/chat", "tool_name": "Write", "tool_input": {"file_path": name, "content": "line"}}))
        self.assertNotIn("security-reviewer", write("UI/View.swift"))
        auth = json.loads(write("Auth/Login.swift"))["hookSpecificOutput"]
        self.assertIn("security-reviewer", auth["additionalContext"])
        self.assertIn("Credential handling", auth["additionalContext"])
        self.assertNotIn("permissionDecision", auth)
        protected = write(".tugboat/team/profile.json")
        with mock.patch.dict(os.environ, {"TUG_CONTEXT_ON_DEMAND": "0"}):
            self.assertEqual(protected, write(".tugboat/team/profile.json"))
        self.assertIn("permissionDecision", protected)

    def test_scope_expansion_rename_and_new_files(self):
        self.adopt(note("auth.md", "Auth scope", ["Auth/**"]), note("ui.md", "UI scope", ["UI/**"]))
        self.instructions(self.ios)
        for name in ("UI", "Auth"):
            (self.ios / name).mkdir()
        (self.ios / "UI/View.swift").write_text("view")
        self.git(self.ios, "add", "UI/View.swift")
        self.git(self.ios, "commit", "-qm", "View")
        (self.ios / "UI/View.swift").rename(self.ios / "Auth/View.swift")
        for staged in (False, True):
            if staged:
                self.git(self.ios, "add", "-A")
            data = json.loads(self.lookup("--changes", "--manifest"))
            self.assertIn("Auth scope", data["guidance"])
            self.assertIn("UI scope", data["guidance"])
            self.assertIn("security-reviewer", data["guidance"])
        self.assertNotIn("Auth scope", self.lookup("UI/View.swift"))


class SessionTests(StartCase):
    def compact(self, session, surface):
        payload = {"cwd": str(self.ios), "session_id": session, "source": "compact"}
        if surface == "claude-code":
            payload["transcript_path"] = "/tmp/example"
        return json.loads(hook.session_start(json.dumps(payload)))["additionalContext"]

    @mock.patch.dict(os.environ, {"TUG_CONTEXT_ON_DEMAND": "1"})
    def test_host_switch_policy_change_and_isolated_compaction(self):
        from tugboat import stories

        other = {**LISTED["stories"][0], "key": "acme/shop-ios#312", "title": "Private second task"}
        stories.save(self.address, stories.check({**LISTED, "stories": [*LISTED["stories"], other]}, "github-projects", ["acme/shop-ios"]))
        first = ("--session", "one", "--surface", "claude-code")
        self.assertEqual(self.start_cli(KEY, *first)[0], 0)
        self.assertEqual(self.start_cli(other["key"], "--session", "two", "--surface", "claude-code")[0], 0)
        for session, expected, absent in (("one", KEY, other["key"]), ("two", other["key"], KEY)):
            text = self.compact(session, "claude-code")
            self.assertIn(expected, text)
            self.assertNotIn(absent, text)
        self.assertNotIn(KEY, self.compact("one", "copilot-cli"))
        self.assertNotIn(KEY, self.compact("unknown", "claude-code"))
        self.git(self.work, "pull", "--quiet", "--ff-only", "origin", "main")
        revision = self.push(*rule("COM-104", "Changed policy", mode="required"))
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        self.assertIn("Changed policy", (self.ios / hostfiles.RULES_FILE).read_text())
        code, out, err = self.tug(self.ios, "task", "resume", KEY, "--session", "three", "--surface", "copilot-cli")
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("Host: copilot-cli", out)
        self.assertIn(revision, out)
        text = self.compact("three", "copilot-cli")
        self.assertIn(revision, text)
        self.assertNotIn(other["key"], text)

        (self.ios / "Shop/Auth.swift").write_text("let login = true")
        self.git(self.ios, "add", "Shop/Auth.swift")
        self.git(self.ios, "commit", "-qm", "Auth change")
        text = self.compact("two", "claude-code")
        self.assertIn("Multiple tasks share this branch", text)
        self.assertNotIn("security-reviewer", text)

    @mock.patch.dict(os.environ, {"TUG_CONTEXT_ON_DEMAND": "1"})
    def test_compaction_rechecks_committed_content_for_new_security_scope(self):
        self.assertEqual(self.start_cli(KEY, "--session", "one", "--surface", "claude-code")[0], 0)
        self.assertNotIn("security-reviewer", self.compact("one", "claude-code"))
        (self.ios / "Shop/App.swift").write_text("let login = true")
        self.git(self.ios, "commit", "-qam", "Add login")
        self.assertIn("security-reviewer", self.compact("one", "claude-code"))
