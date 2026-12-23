import json
import re
import subprocess
import sys
from unittest.mock import patch

from test_configlock import commit, write
from test_layerauthor import snapshot
from test_layerinit import InitFixture
from tugboat import apprepo, hostfiles, layers, layersync, observed, permissions, pretool
from tugboat.gitrun import git


class ProjectFindings(InitFixture):
    def setUp(self):
        super().setUp()
        self.source = self.app / "Cart/Screen.swift"
        write(self.source, "struct CartView {}\n// Older screens use controllers\n")
        write(self.app / "Cart/Legacy.swift", "class CartController: UIViewController {}\n")
        write(self.app / "README.md", "make test\n")
        write(self.app / "Makefile", "test:\n\ttouch ran\n")
        revision = commit(self.app)

        def finding(key, form, target, path="Cart/Screen.swift", **values):
            evidence = dict(kind="document", revision=revision, path=path,
                            sha256=layersync.digest((self.app / path).read_bytes()))
            return dict(key=key, forms=[form], target=target, evidence=[evidence], title="Cart screen",
                        observation="Private scan detail", **values)

        self.rows = [
            finding("test", "command", "command:test", "README.md", command=["make", "test"]),
            finding("cart", "behaviour", "knowledge:cart", paths=["Cart/**"], owner="alice",
                    contrary=["Older screens use controllers."], content="Cart uses a view. Legacy screens differ."),
            finding("screen", "procedure", "skill:add-screen", content="Check adjacent screens first."),
            finding("rule", "constraint", "rule:GEN-001", content="Check the error state."),
            finding("agent", "role", "agent:cart-reader", content="Read Cart screens.", tools=["Read"]),
            finding("choice", "choice", "decision:DEC-0001", paths=["Cart/**"],
                    content="## Context\nCart\n## Options\nViews\n## Choice\nViews\n## Reason\nReuse"),
        ]
        self.rows[1]["evidence"].append(dict(kind="code", revision=revision, path="Cart/Legacy.swift",
                                             sha256=layersync.digest((self.app / "Cart/Legacy.swift").read_bytes())))
        self.file = self.base / "findings.json"
        self.save()
        self.command = f"layer project --findings {self.file} --select test --select cart --select screen"

    def save(self):
        write(self.file, dict(schema="tug.findings/1", findings=self.rows))

    def preview(self):
        out = self.cmd(self.command + " --preview")
        return re.search(r"--confirm-lock [a-f0-9]{64}", out)[0]

    def test_offline_selection_edit_and_repeat(self):
        git("remote", "remove", "origin", cwd=self.app)
        self.cmd("init --solo --project shop --repo acme/shop-ios --yes")
        before = snapshot(self.app)
        out = self.cmd(self.command + " --preview")
        self.assertIn("Cart/Legacy.swift", out)
        self.assertIn("Older screens use controllers.", out)
        token = re.search(r"--confirm-lock [a-f0-9]{64}", out)[0]
        self.assertEqual(snapshot(self.app), before)
        self.rows[1]["content"] = "Use views only for new Cart screens."
        self.save()
        self.cmd(self.command + " " + token, False)
        self.assertEqual(snapshot(self.app), before)
        self.cmd(self.command + " " + self.preview())
        out = self.cmd("explain")
        for target in ("command:test", "knowledge:cart", "skill:add-screen"):
            self.assertIn(target, out)
        self.assertNotIn("GEN-001", out)
        for host in observed.SURFACES:
            root = hostfiles.CODEX_SKILLS if host == observed.CODEX else hostfiles.SKILLS_FOLDER
            self.assertTrue((self.app / root / "add-screen/SKILL.md").exists())
            context = self.cmd(f"context Cart/Screen.swift --surface {host} --manifest")
            self.assertIn("only for new Cart", context)
            self.assertIn("knowledge/cart.md", context)
            manifest = json.loads(context)
            self.assertIsNone(manifest["selected"])
            self.assertIn(".tugboat/project/skills/add-screen/SKILL.md", manifest["guidance"])
            self.assertNotIn("Check adjacent screens first.", manifest["guidance"])
            self.assertIn((f"{root}/add-screen/SKILL.md", "included"),
                          [(row["source"], row["status"]) for row in manifest["sources"]])
            explicit = json.loads(self.cmd(f"context --surface {host} --intent add-screen --manifest"))
            self.assertEqual(explicit["selected"], "add-screen")
            self.assertIn(f"{root}/add-screen/SKILL.md", explicit["guidance"])
            payload = {"cwd": str(self.app), "tool_name": "exec_command" if host == observed.CODEX else "Bash",
                       "tool_input": {"command": "tug " + self.command + " " + token}}
            if host == observed.CODEX:
                payload["_tug_codex"] = True
            elif host == observed.CLAUDE:
                payload["transcript_path"] = "chat.json"
            check = pretool.decide(payload, self.app, permissions.read_compiled(self.app), lambda _: "main")
            self.assertEqual(check.action, pretool.DENY)
            payload["tool_input"]["command"] = "tug " + self.command + " --preview"
            check = pretool.decide(payload, self.app, permissions.read_compiled(self.app), lambda _: "main")
            self.assertEqual(check.action, pretool.ALLOW)
            procedure = (self.app / root / "tug-bootstrap/project.md").read_text()
            self.assertIn("Never execute discovered scripts", procedure)
            self.assertIn("tug layer project --findings", procedure)
        self.assertNotIn("knowledge:cart", self.cmd("explain --path Other.swift"))
        unrelated = self.cmd("context Other.swift")
        self.assertNotIn("only for new Cart", unrelated)
        self.assertNotIn("add-screen", unrelated)
        self.assertIn("Unknown intent", self.cmd("context --intent missing-screen", False))
        self.assertNotIn(b"Private scan detail", b"".join(snapshot(self.app).values()))
        self.assertFalse((self.app / "ran").exists())
        self.assertIn("Nothing to change", self.cmd(self.command))

    def test_mandatory_review_and_drafts(self):
        org = self.repo("standards", "organisation")
        path = org / layers.MANIFEST
        write(path, dict(json.loads(path.read_text()), requirements={"security-review": True},
                         categories={"requirement:security-review": "mandatory"}))
        commit(org)
        self.approve(organisation=org)
        self.cmd("init --layered --organisation https://github.com/acme/standards --project shop --yes")
        old = json.loads(self.config.read_text())
        self.command += " --select agent --select choice"
        self.cmd(self.command + " " + self.preview())
        self.assertEqual(json.loads(self.config.read_text())["organisation"], old["organisation"])
        self.assertIn("mandatory", self.cmd("explain requirement:security-review"))
        self.assertNotIn("## Choice", self.cmd("context Cart/Screen.swift"))
        self.assertIn("status: proposed", (self.app / apprepo.PROJECT / "decisions/DEC-0001.md").read_text())

    def test_rule_and_interruption(self):
        self.cmd("init --solo --project shop --yes")
        self.command += " --select rule"
        write(self.app / "personal", "keep")
        token = self.preview()
        before = snapshot(self.app)
        replace = layersync._replace

        def interrupt(path, raw, mode):
            if path == self.lock and raw != before[apprepo.LOCK]:
                raise KeyboardInterrupt
            replace(path, raw, mode)

        with patch.object(layersync, "_replace", interrupt):
            self.assertIn("tug: stopped.", self.cmd(self.command + " " + token, False))
        self.assertEqual(snapshot(self.app), before)
        self.cmd("doctor")
        self.cmd(self.command + " " + token)
        self.assertIn("GEN-001", self.cmd("explain"))

    def test_refusal_edits_and_ambiguity(self):
        self.cmd("init --solo --project shop --yes")
        before = snapshot(self.app)
        token = self.preview()
        self.cmd(self.command + " --confirm-lock no", False)
        self.rows.append(dict(self.rows[0], key="alternative", command=["make", "all"]))
        self.save()
        self.assertIn("Ambiguous", self.cmd(self.command, False))
        self.rows.pop()
        self.rows[0]["command"] = ["make", "test", "&&", "deploy"]
        self.save()
        self.assertIn("unresolved", self.cmd(self.command, False))
        self.rows[0]["command"] = ["make", "test"]
        self.save()
        self.assertEqual(snapshot(self.app), before)
        self.source.write_text("my edits")
        self.cmd(self.command + " " + token, False)
        self.assertEqual(self.source.read_text(), "my edits")
        self.assertEqual(self.lock.read_bytes(), before[apprepo.LOCK])

    def test_separate_policy_and_existing_edits(self):
        self.cmd("init --solo --project shop --yes")
        self.rows[0]["forms"] = ["protected-path"]
        self.save()
        before = snapshot(self.app)
        self.assertIn("permissions/protected-paths.json", self.cmd(self.command, False))
        self.rows[0]["forms"] = ["command"]
        self.rows[4]["tools"] = ["Bash"]
        self.save()
        self.assertIn("read-only", self.cmd(self.command + " --select agent", False))
        self.assertEqual(before, snapshot(self.app))
        token = self.preview()
        path = self.app / apprepo.PROJECT / "skills/add-screen/SKILL.md"
        write(path, "---\nname: add-screen\ndescription: My edits\n---\nKeep this.\n")
        before = snapshot(self.app)
        self.cmd(self.command + " " + token, False)
        self.assertEqual(before, snapshot(self.app))

    def test_process_exit_after_lock_write(self):
        self.cmd("init --solo --project shop --yes")
        token = self.preview()
        before = snapshot(self.app)
        script = """
import os, sys
from pathlib import Path
from tugboat import apprepo, cli, layersync
replace = layersync._replace
def interrupted(path, raw, mode):
    replace(path, raw, mode)
    if path == Path.cwd() / apprepo.LOCK:
        os._exit(99)
layersync._replace = interrupted
sys.exit(cli.main(sys.argv[1:]))
"""
        child = subprocess.run([sys.executable, "-c", script, *self.command.split(), *token.split()],
                               capture_output=True, timeout=30)
        self.assertEqual(child.returncode, 99, child.stderr)
        self.assertNotEqual(self.lock.read_bytes(), before[apprepo.LOCK])
        self.cmd("sync --offline")
        self.assertEqual(snapshot(self.app), before)
        layersync.active(self.app)

    def test_local_executable_must_be_present_executable_and_clean(self):
        readme = self.app / "README.md"
        script = self.app / "scripts/check"
        write(readme, "./scripts/check\n")
        write(script, "#!/bin/sh\ntouch ran\n")
        script.chmod(0o755)
        revision = commit(self.app)
        self.rows[0].update(command=["./scripts/check"])
        self.rows[0]["evidence"][0].update(revision=revision, sha256=layersync.digest(readme.read_bytes()))
        self.save()
        self.cmd("init --solo --project shop --yes")
        access = permissions.read_compiled(self.app)
        token = self.preview()
        original = script.read_bytes()
        for problem in ("missing", "non-executable", "edited", "symlink"):
            with self.subTest(problem=problem):
                script.unlink()
                if problem == "symlink":
                    script.symlink_to(readme)
                elif problem != "missing":
                    script.write_bytes(original if problem == "non-executable" else b"changed")
                    script.chmod(0o644 if problem == "non-executable" else 0o755)
                before = snapshot(self.app)
                self.assertIn("unresolved command", self.cmd(self.command + " " + token, False))
                self.assertEqual(snapshot(self.app), before)
                self.assertEqual(access, permissions.read_compiled(self.app))
                script.unlink(missing_ok=True)
                script.write_bytes(original)
                script.chmod(0o755)
        self.cmd(self.command + " " + token)
        self.assertFalse((self.app / "ran").exists())

    def test_declined_invalid_command_and_partial_cancellation(self):
        self.cmd("init --solo --project shop --yes")
        write(self.app / "personal.txt", "keep")
        git("add", "personal.txt", cwd=self.app)
        index = git("write-tree", cwd=self.app)
        before = snapshot(self.app)
        previous = self.preview()
        self.rows[0]["command"] = []
        self.rows[2]["paths"] = ["Cart/**"]
        self.save()
        self.cmd(self.command, False)
        self.command = f"layer project --findings {self.file} --select cart --select screen"
        token = self.preview()
        self.cmd(self.command + " " + previous, False)
        self.assertEqual(snapshot(self.app), before)
        self.assertEqual(git("write-tree", cwd=self.app), index)
        self.cmd(self.command + " " + token)
        self.assertNotIn("commands", json.loads(self.config.read_text())["project"])
        self.assertIn("add-screen", self.cmd("context Cart/New.swift"))
        self.assertNotIn("add-screen", self.cmd("context Other.swift"))
        self.assertEqual(git("write-tree", cwd=self.app), index)
        self.assertIn("Nothing to change", self.cmd(self.command))
