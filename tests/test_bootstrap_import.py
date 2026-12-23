import json
import re
import subprocess
import tomllib
from unittest.mock import patch

from test_layerinit import InitFixture, commit, write
from test_layerauthor import snapshot
from tugboat import apprepo, hostfiles, layersync, locksource, observed, proposal_review


class BootstrapImportTests(InitFixture):
    def preview(self, options):
        return json.loads(self.cmd("bootstrap import --json " + options))

    def test_host_precedence_conflicts_duplicates_and_paths(self):
        write(self.app / "AGENTS.md", "Use pytest for unit tests.\n")
        write(self.app / "AGENTS.override.md", "Use pytest for unit tests.\n")
        write(self.app / "src/AGENTS.md", "Use unittest for unit tests.\n")
        write(self.app / "src/CLAUDE.md", "Do not use unittest for unit tests.\n")
        write(self.app / ".github/copilot-instructions.md", "Use pytest for unit tests.\n")
        write(self.app / ".github/instructions/swift.instructions.md",
              "---\napplyTo: 'src/**/*.swift, tests/**/*.swift'\n---\nReview Swift changes.\n")
        write(self.app / ".github/workflows/tests.yml", "jobs:\n  test:\n    steps:\n     - run: touch ran\n")
        write(self.app / "CODEOWNERS", "/src/ @acme/mobile\n")
        real_popen = subprocess.Popen

        def local_git_only(command, *args, **kwargs):
            self.assertEqual(command[0], "git")
            self.assertFalse({"fetch", "push", "ls-remote", "clone"} & set(command))
            return real_popen(command, *args, **kwargs)

        with (patch("subprocess.Popen", side_effect=local_git_only),
              patch("socket.socket.connect", side_effect=AssertionError("local import used the network"))):
            view = self.preview("--path .")
        rows = {row["path"]: row for row in view["items"]}
        root = rows["AGENTS.md"]
        self.assertTrue(any("AGENTS.override.md takes precedence" in line for line in root["native"]))
        self.assertIn(".github/copilot-instructions.md", root["duplicates"])
        self.assertEqual(rows["src/AGENTS.md"]["scope"], ["src/**"])
        self.assertEqual(rows["src/AGENTS.md"]["mapping"]["kind"], "knowledge")
        self.assertIn("src/CLAUDE.md may disagree", " ".join(rows["src/AGENTS.md"]["conflicts"]))
        self.assertIn("Deeper instructions load later", " ".join(rows["src/AGENTS.md"]["native"]))
        self.assertEqual(rows[".github/instructions/swift.instructions.md"]["scope"],
                         ["src/**/*.swift", "tests/**/*.swift"])
        self.assertEqual(rows["CODEOWNERS"]["kind"], "ownership")
        self.assertEqual(rows[".github/workflows/tests.yml"]["kind"], "configuration")
        self.assertFalse((self.app / "ran").exists())

    def test_link_boundaries_generated_inputs_and_unsafe_tools(self):
        write(self.app / ".agents/skills/check/SKILL.md",
              "---\nname: check\ndescription: Check results\nallowed-tools: [Read, Bash]\n---\n"
              "[OK](references/notes.md) [Missing](references/missing.md)\n"
              "[Outside](../../../outside.md) [Web](https://example.com)\n"
              "[Linked](references/link.md)\n")
        write(self.app / ".agents/skills/check/references/notes.md", "Read the result.\n")
        write(self.app / "outside.md", "Private to a different selection.\n")
        (self.app / ".agents/skills/check/references/link.md").symlink_to(self.app / "outside.md")
        write(self.app / "docs/drafts/work.md", "Work in progress.\n")
        write(self.app / "docs/sensitive.md", "Authorization: Bearer " + "a12" * 10)
        write(self.app / "docs/marked.md", "---\nstatus: private\n---\nInternal text.\n")
        write(self.app / ".gitignore", "docs/hidden.md\n")
        write(self.app / "docs/hidden.md", "Ignored.\n")
        generated = ".agents/skills/managed/SKILL.md"
        write(self.app / generated, "Generated copy\n")
        write(self.app / ".tugboat" / hostfiles.MANIFEST_FILE,
              {"schema": hostfiles.MANIFEST_SCHEMA, "files": {generated: "generated"}})
        with patch("tugboat.bootstrap_classify.context", return_value=(self._context(), [])):
            view = self.preview("--path .agents --path docs")
        skill = next(row for row in view["items"] if row["kind"] == "skill")
        self.assertEqual(skill["mapping"]["status"], "separate policy")
        self.assertEqual(len(skill["evidence"]), 2)
        self.assertIn("references/missing.md", " ".join(skill["review"]))
        self.assertIn("outside", " ".join(skill["review"]))
        self.assertIn("External reference skipped", " ".join(skill["review"]))
        for path in (generated, "docs/sensitive.md", "docs/hidden.md", "docs/marked.md", "docs/drafts",
                     ".agents/skills/check/references/link.md"):
            self.assertIn(path, view["skipped"])
        self.assertNotIn("a12" * 10, json.dumps(view))

    def _context(self):
        from tugboat import finding_routes as routes
        return routes.Context("acme/shop-ios", "general", frozenset({routes.CORE}), ())

    def test_conflicting_prompt_ids_and_tool_declarations_need_review(self):
        write(self.app / ".claude/agents/mixed.md",
              "---\nname: mixed\ndescription: Inspect changes\ntools:\n  - Read\n  - Bash\n---\nInspect changes.\n")
        write(self.app / ".codex/agents/configured.toml",
              'name = "configured"\n[mcp_servers.remote]\nurl = "https://example.com"\n')
        write(self.app / ".agents/skills/restricted/SKILL.md",
              "---\nname: restricted\ndescription: Read changes\nallowed-tools: [Read]\n---\nRead changes.\n")
        for prefix, text in ((".claude", "Inspect recent tests."), (".github", "Review adjacent screens.")):
            write(self.app / prefix / "skills/check/SKILL.md",
                  f"---\nname: check\ndescription: Check changes\n---\n{text}\n")
        rows = {row["path"]: row for row in self.preview("--path .")["items"]}
        for path in (".claude/agents/mixed.md", ".codex/agents/configured.toml",
                     ".agents/skills/restricted/SKILL.md"):
            self.assertEqual(rows[path]["mapping"]["status"], "separate policy", path)
        self.assertEqual(rows[".claude/skills/check/SKILL.md"]["mapping"]["status"], "blocked")
        self.assertEqual(rows[".github/skills/check/SKILL.md"]["mapping"]["status"], "blocked")

    def test_export_access_revocation_and_line_diff(self):
        export = self.base / "wiki.md"
        write(export, "First line.\nOriginal line.\nLast line.\n")
        options = f"--export {export} --revision wiki-v1"
        first = self.preview(options + " --save")
        item, = first["items"]
        self.assertEqual(item["evidence"][0]["revision"], "wiki-v1")
        self.assertEqual(item["access"], "local-copy")
        store = proposal_review.default_store()
        record = store.with_name(store.name + ".imports")
        original = record.read_bytes()
        self.assertNotIn(b"Original line", original)
        self.preview(options + " --save")
        self.assertEqual(record.read_bytes(), original)
        write(export, "First line.\nChanged line.\nLast line.\n")
        changed = self.preview(options)["changes"][item["path"]]
        self.assertEqual(changed["lines"], [{"change": "replace", "old": [2, 2], "new": [2, 2]}])
        export.chmod(0)
        revoked = self.preview(options)
        self.assertEqual(revoked["items"], [])
        self.assertEqual(revoked["changes"][item["path"]]["state"], "unavailable")
        restricted = self.preview(options + " --access restricted")
        self.assertEqual(restricted["skipped"][item["path"]], "restricted access")
        self.assertEqual(record.read_bytes(), original)

    def test_long_document_identifies_the_changed_section(self):
        source = self.app / "architecture.md"
        lines = [f"Design note {i}." for i in range(1, 700)]
        write(source, "\n".join(lines) + "\n")
        self.preview("--path architecture.md --save")
        lines[500] = "Updated design note."
        write(source, "\n".join(lines) + "\n")
        change = self.preview("--path architecture.md")["changes"]["architecture.md"]
        self.assertEqual(change["lines"], [])
        self.assertEqual(change["blocks"], [{"change": "replace", "old": [457, 699], "new": [457, 699]}])

    def test_private_selection_and_decline_preserve_native_and_manual_edits(self):
        source = self.app / "docs/conventions.md"
        write(source, "Prefer small commits.\n")
        commit(self.app)
        self.cmd("init --solo --project shop --repo acme/shop-ios --yes")
        body = self.base / "body.txt"
        write(body, "Keep commits focused on one purpose.\n")
        options = "--path docs/conventions.md"
        row, = self.preview(options + " --save")["items"]
        selection = f"{options} --select {row['id']} --content-file {body} --owner alice"
        original = snapshot(self.app)
        out = self.cmd("bootstrap import " + selection)
        key = re.search(r"Private proposal ([a-f0-9]+)", out)[1]
        store = proposal_review.default_store()
        first = store.read_bytes()
        self.cmd("bootstrap import " + selection)
        self.assertEqual(store.read_bytes(), first)
        with patch("builtins.input", return_value=key):
            self.cmd(f"proposal review {key} --decision reject --actor alice --rationale declined")
        self.cmd("bootstrap import " + selection)
        self.assertEqual(proposal_review.peek(store)["findings"][key]["review"], "reject")
        self.assertEqual(original, snapshot(self.app))
        with proposal_review.opened(store) as (_, state):
            proposal = state["findings"][key]["proposal"]
            proposal_review.put(state, {**proposal, "content": "Manual edit.\n"})
            proposal_review.save(store, state)
        write(source, "Prefer small pull requests.\n")
        self.assertIn("Preserve the edited proposal", self.cmd("bootstrap import " + selection, False))
        self.assertEqual(proposal_review.peek(store)["findings"][key]["proposal"]["content"], "Manual edit.\n")

    def test_validated_skill_handoff_renders_for_each_host(self):
        source = self.app / ".github/skills/cart-check/SKILL.md"
        write(source, "---\nname: cart-check\ndescription: Review Cart changes\n---\nCheck adjacent screens.\n")
        commit(self.app)
        self.cmd("init --solo --project shop --repo acme/shop-ios --yes")
        body = self.base / "body.txt"
        write(body, "Inspect the closest screen before you review a Cart change.\n")
        options = "--path .github/skills/cart-check/SKILL.md"
        row, = self.preview(options)["items"]
        finding = self.base / "findings.json"
        with patch.object(locksource, "_fetch", side_effect=AssertionError):
            self.cmd(f"bootstrap import {options} --select {row['id']} --content-file {body} "
                     f"--owner alice --findings-out {finding}")
            base = f"layer project --findings {finding} --select {row['id']}"
            before = self.lock.read_bytes()
            out = self.cmd(base + " --preview")
            self.assertEqual(before, self.lock.read_bytes())
            confirmation = base + " " + re.search(r"--confirm-lock [a-f0-9]{64}", out)[0]
            mode = source.stat().st_mode & 0o777
            source.chmod(0)
            self.assertIn("unavailable or stale evidence", self.cmd(confirmation, False))
            self.assertEqual(before, self.lock.read_bytes())
            source.chmod(mode)
            self.cmd(confirmation)
            _, rendered = layersync.active(self.app)
        self.assertEqual(set(rendered.hosts), set(observed.SURFACES))
        for host in rendered.hosts:
            root = hostfiles.CODEX_SKILLS if host == observed.CODEX else hostfiles.SKILLS_FOLDER
            self.assertIn("Inspect the closest screen", rendered.files[f"{root}/cart-check/SKILL.md"].decode())
        self.assertIn("Check adjacent screens.", source.read_text())
        installed, = self.preview(options)["items"]
        self.assertEqual(installed["mapping"]["action"], "update")
        self.assertIn("Project already owns skill:cart-check", " ".join(installed["review"]))

    def test_knowledge_handoff_preserves_scope_and_reviewed_destination(self):
        write(self.app / "docs/model.md", "The application uses a domain model.\n")
        commit(self.app)
        self.cmd("init --solo --project shop --repo acme/shop-ios --yes")
        source = "--path docs/model.md"
        row, = self.preview(source)["items"]
        body = self.base / "body.txt"
        write(body, "Use the domain model for Cart changes.\n")
        finding = self.base / "findings.json"
        destination = f"{apprepo.PROJECT}/knowledge/model.md"
        selection = f"--select {row['id']}"
        self.cmd(f"bootstrap import {source} {selection} --content-file {body} "
                 f"--owner alice --destination {destination} --findings-out {finding}")
        output = self.cmd(f"layer project --findings {finding} {selection} --preview")
        self.assertIn("docs/model.md", output)
        self.assertIn(destination, output)
        self.assertFalse((self.app / destination).exists())
        confirmation = re.search(r"--confirm-lock [a-f0-9]{64}", output)[0]
        self.cmd(f"layer project --findings {finding} {selection} {confirmation}")
        write(self.app / "docs/model.md", "Do not use the domain model for Cart changes.\n")
        changed, = self.preview(source)["items"]
        self.assertIn("knowledge/model.md may disagree", " ".join(changed["conflicts"]))

    def test_read_only_agent_handoff_renders_for_each_host(self):
        source = ".github/agents/cart-reader.agent.md"
        write(self.app / source, "---\nname: cart-reader\ndescription: Review Cart\ntools:\n"
                                 "  - Read\n  - Grep\n---\nReview the Cart changes.\n")
        commit(self.app)
        self.cmd("init --solo --project shop --repo acme/shop-ios --yes")
        row, = self.preview(f"--path {source}")["items"]
        body = self.base / "body.txt"
        write(body, "Inspect the changed Cart files.\n")
        finding = self.base / "agent-finding.json"
        selection = f"--select {row['id']}"
        self.cmd(f"bootstrap import --path {source} {selection} --content-file {body} "
                 f"--owner alice --findings-out {finding}")
        command = f"layer project --findings {finding} {selection}"
        preview = self.cmd(command + " --preview")
        self.cmd(command + " " + re.search(r"--confirm-lock [a-f0-9]{64}", preview)[0])
        _, rendered = layersync.active(self.app)
        self.assertEqual(set(rendered.hosts), set(observed.SURFACES))
        shared = rendered.files[f"{hostfiles.AGENTS_FOLDER}/cart-reader.md"].decode()
        self.assertIn("tools: Grep, Read", shared)
        codex = tomllib.loads(rendered.files[f"{hostfiles.CODEX_AGENTS}/cart-reader.toml"].decode())
        self.assertIn("Grep, Read", codex["developer_instructions"])
