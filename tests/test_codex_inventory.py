import json
import tomllib
from unittest import mock

from tugboat import agentdefs, aitools, analysis, doctor, formats, hostfiles, observed, remove, team_repo
from test_hostfiles import HostCase, SKILL


class CodexInventoryTests(HostCase):
    def approve(self, *tools):
        self.push(aitools.FILE, json.dumps({
            "schema": "tug.ai-tools/1", "agent_tools": [aitools.agent_entry(tool) for tool in tools],
            "models": [], "mcp_servers": [],
        }))

    def test_review_roles_are_read_only_and_missing_roles_are_reported(self):
        self.approve(*observed.SURFACES)
        self.apply()
        checks = doctor.check_inventory(self.app, self.address)
        for name in observed.NAMES.values():
            self.assertTrue(any(f"{name}: missing review roles" in check.text for check in checks))
        starter = team_repo.starter_layout()
        for role in formats.REVIEW_ROLES:
            path = f"agents/{role}.md"
            self.push(path, starter[path])
        self.assertEqual(self.apply().problems, ())
        for role in formats.REVIEW_ROLES:
            spec = tomllib.loads((self.app / f".codex/agents/{role}.toml").read_text())
            self.assertEqual(spec["sandbox_mode"], "read-only")
            for surface in observed.SURFACES:
                self.assertTrue(analysis.reviewer_digest(self.app, surface, role))
        self.assertFalse(any("missing review roles" in check.text for check in doctor.check_inventory(self.app, self.address)))

    def test_platform_filters_and_custom_agent(self):
        self.add_agent_and_skill()
        self.approve(observed.CODEX)
        self.push("skills/new-screen/SKILL.md", SKILL + "Apply IOS-001.\n")
        self.push("agents/auditor.md", '---\nname: auditor\ndescription: Inspect files.\ntools: ["Read"]\nrules: []\n---\nRead "files".\n')
        with mock.patch.object(hostfiles, "repo_entry", return_value={"platform": "android", "default_branch": "main"}):
            self.assertEqual(self.apply().problems, ())
        for root in (hostfiles.SKILLS_FOLDER, hostfiles.CODEX_SKILLS):
            self.assertFalse((self.app / root / "new-screen").exists())
        self.assertFalse((self.app / analysis.REVIEWER).exists())
        self.assertFalse((self.app / ".codex/agents/reviewer.toml").exists())
        self.assertTrue((self.app / agentdefs.INSTALLED / "auditor.md").exists())
        auditor = tomllib.loads((self.app / ".codex/agents/auditor.toml").read_text())
        self.assertIn('Read "files".', auditor["developer_instructions"])

    def test_tracked_files_survive_approval_removal(self):
        self.approve(observed.CODEX)
        self.apply()
        path = ".agents/skills/tug-options/SKILL.md"
        self.git(self.app, "add", "-f", path)
        self.approve(observed.CLAUDE)
        self.assertTrue(self.apply().problems)
        self.assertTrue((self.app / path).is_file())
        self.assertNotIn(path, hostfiles.read_manifest(self.app))

    def test_shared_inventory_and_revocation(self):
        self.add_agent_and_skill()
        self.push("skills/tug-options/SKILL.md", SKILL.replace("new-screen", "tug-options"))
        self.approve(observed.CODEX, observed.CLAUDE)
        self.assertEqual(self.apply().problems, ())
        self.assertFalse(self.apply().changed)
        self.assertEqual(self.status(), "")
        def files(root):
            return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}
        skills = self.app / hostfiles.CODEX_SKILLS
        self.assertEqual(files(skills), files(self.app / hostfiles.SKILLS_FOLDER))
        self.assertIn("Steps.", (skills / "tug-options/SKILL.md").read_text())
        self.assertTrue((skills / "new-screen/template.swift").is_file())
        path = ".codex/agents/reviewer.toml"
        reviewer = self.app / path
        agent = tomllib.loads(reviewer.read_text())
        self.assertEqual(agent["name"], "reviewer")
        self.assertIn("IOS-001", agent["developer_instructions"])
        self.assertIn("read-only", agent["developer_instructions"])
        self.assertTrue(analysis.reviewer_installed(self.app, observed.CODEX))
        self.assertIn(path, remove.read_plan(self.app).generated)
        reviewer.chmod(0o644)
        reviewer.write_text("user edit")
        self.assertFalse(analysis.reviewer_installed(self.app, observed.CODEX))
        self.assertNotIn(path, remove.read_plan(self.app).generated)
        self.approve(observed.CLAUDE)
        self.assertTrue(self.apply().problems)
        self.assertEqual(reviewer.read_text(), "user edit")
        self.assertFalse(skills.exists())
        self.assertTrue(analysis.reviewer_installed(self.app, observed.CLAUDE))

    def test_collision_and_symlink_are_left_alone(self):
        self.add_agent_and_skill()
        self.approve(observed.CODEX)
        skill = self.app / ".agents/skills/new-screen/SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("mine")
        (self.app / ".codex").symlink_to(self.work, target_is_directory=True)
        report = self.apply()
        self.assertTrue(report.problems)
        self.assertEqual(skill.read_text(), "mine")
        self.assertFalse(skill.with_name("template.swift").exists())
        self.assertFalse((self.work / "agents/reviewer.toml").exists())
        self.assertFalse(analysis.reviewer_installed(self.app, observed.CODEX))
        checks = doctor.check_inventory(self.app, self.address)
        self.assertTrue(any(c.result == doctor.FAILED and "reviewer.toml" in c.text for c in checks))
        self.assertTrue(any(c.result == doctor.UNTESTED and "Discovery" in c.text for c in checks))
