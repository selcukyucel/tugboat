import contextlib
import itertools
import json
from pathlib import Path

from test_configlock import write, commit
from test_formats import DECISION, DECISION_BODY
from test_layerinit import InitFixture
from test_taskstart import KEY, TEAM, StartCase
from tugboat import apprepo, configevidence, frontmatter, layers, layersync, localtasks, observed
from tugboat import hostfiles, paths, records, reviewplan, taskreport, teamcopy
from tugboat.gitrun import git


class EvidenceTests(InitFixture):
    def payments(self):
        self.org = self.repo("standards", "organisation")
        self.team = self.repo("product", "team")
        org = self.org / layers.MANIFEST
        team = self.team / layers.MANIFEST
        write(org, dict(json.loads(org.read_text()), requirements={"security-review": True},
                        categories={"requirement:security-review": "mandatory"}))
        write(team, dict(json.loads(team.read_text()), requirements={"domain-review": True},
                         commands={"test": ["make", "test"]}))
        write(self.team / "decisions/DEC-0001.md", frontmatter.render(
            dict(DECISION, paths=["Payments/**"]), DECISION_BODY + "Private detail /Users/alice/secret"))
        commit(self.org)
        commit(self.team)
        self.cmd("init --solo --project shop --platform ios --yes")
        data = json.loads(self.config.read_text())
        data["project"]["commands"] = {"test": ["swift", "test"], "lint": ["/Users/alice/private", "private-argument"]}
        write(self.config, data)
        self.approve(organisation=self.org, team=self.team)
        self.cmd("init --layered --team-repo https://github.com/acme/product --organisation https://github.com/acme/standards --yes")

    def test_restore_committed_lock_then_require_new_policy(self):
        org = self.repo("standards", "organisation")
        manifest = org / layers.MANIFEST
        data = json.loads(manifest.read_text())
        data["commands"] = {"test": ["make", "test-old"]}
        write(manifest, data)
        commit(org)
        self.approve(organisation=org)
        self.cmd("init --organisation https://github.com/acme/standards --yes")
        original = commit(self.app)
        lock = self.lock.read_bytes()
        snapshot = json.loads(self.cmd("explain --json"))["locked"]
        self.cmd("task start HIST-1")
        run = localtasks._events(self.app)[0]["id"]

        # A new default must not change a checkout of the original application commit.
        data["commands"]["test"] = ["make", "test-new"]
        write(manifest, data)
        commit(org)
        self.approve(organisation=org)
        self.cmd("init --layered --yes")
        commit(self.app)
        rules = self.app / hostfiles.RULES_FILE
        self.assertIn("test-new", rules.read_text())
        git("switch", "--detach", original, cwd=self.app)
        self.cmd("sync --offline")
        self.assertEqual(json.loads(self.cmd("explain --json"))["locked"], snapshot)
        self.assertIn("test-old", rules.read_text())
        self.assertNotIn("test-new", rules.read_text())
        installed = rules.read_bytes()

        # The same commit must fail activation after a mandatory change.
        data.update(requirements={"audit": True}, categories={"requirement:audit": "mandatory"})
        write(manifest, data)
        revision = commit(org)
        self.approve(organisation=org)
        for command in ("lock frozen", "sync --offline", "task start HIST-2"):
            self.assertIn("current mandatory", self.cmd(command, False))
        history = json.loads(self.cmd(f"explain --task HIST-1 --run {run} --json"))
        self.assertEqual(history["recorded"], snapshot)
        self.assertEqual(history["current"]["revisions"]["organisation"], revision)
        self.assertTrue(history["current"]["items"]["requirement:audit"]["value"])
        self.assertEqual(self.lock.read_bytes(), lock)
        self.assertEqual(rules.read_bytes(), installed)
        self.assertEqual([event["id"] for event in localtasks._events(self.app)], [run])

    def test_payment_history(self):
        self.payments()
        before = self.lock.read_bytes()
        result = json.loads(self.cmd("explain --path Payments/Card.swift --json --platform ios --repo acme/shop-ios"))
        self.assertEqual(before, self.lock.read_bytes())
        items = result["locked"]["items"]
        self.assertEqual(items["requirement:security-review"]["layer"], "organisation")
        self.assertEqual(items["requirement:domain-review"]["layer"], "team")
        self.assertEqual(items["command:test"]["value"], ["swift", "test"])
        self.assertEqual(items["command:test"]["previous_values"], [["make", "test"]])
        self.assertTrue(items["command:test"]["overridden"][0].startswith("product/"))
        self.assertIn("decision:DEC-0001", items)
        self.assertNotIn("decision:DEC-0001", self.cmd("explain --path Other/File"))
        self.cmd("task start PAY-1 --local --path Payments/Card.swift")
        self.cmd("task release PAY-1 --local --reason done --next review")
        run = localtasks._events(self.app)[-1]["id"]
        org = self.org / layers.MANIFEST
        updated = json.loads(org.read_text())
        updated["requirements"]["security-review"] = False
        write(org, updated)
        write(self.org / reviewplan.FILE, {"schema": reviewplan.SCHEMA, "always": False, "paths": ["Payments/**"]})
        revision = commit(self.org)
        self.approve(organisation=self.org, team=self.team)
        self.cmd("lock frozen", False)
        history = json.loads(self.cmd(f"explain --task PAY-1 --local --run {run} --json"))
        self.assertEqual(history["recorded"], result["locked"])
        self.assertEqual(history["current"]["revisions"]["organisation"], revision)
        self.assertFalse(history["current"]["items"]["requirement:security-review"]["value"])
        self.assertIn("organisation path policy matched", history["current"]["security_review"])
        self.cmd("init --layered --yes")
        self.assertEqual(history, json.loads(self.cmd(f"explain --task PAY-1 --local --run {run} --json")))
        page = Path(self.cmd(f"task report PAY-1 --local --run {run}").splitlines()[-1]).read_text()
        for value in (result["locked"]["snapshot"], revision, "security-review = True", "security-review = False",
                      "decision:DEC-0001", "Current restrictions", "organisation path policy matched"):
            self.assertIn(value, page)
        for value in ("Private detail", "/Users/alice", "private-argument", "Payments/Card.swift"):
            self.assertNotIn(value, page + json.dumps(history))
        folder = configevidence.local_folder(self.app, "PAY-1")
        (folder / f"{run}.configuration.json").unlink()
        self.assertIsNone(json.loads(self.cmd(f"explain --task PAY-1 --local --run {run} --json"))["recorded"])

    def test_each_resume_uses_its_own_scope_and_discards_sensitive_paths(self):
        self.payments()
        self.cmd("task start PAY-2 --path Payments/Card.swift")
        self.cmd("task release PAY-2 --reason pause --next review")
        self.cmd("task resume PAY-2 --path Sources/View.swift")
        self.cmd("task release PAY-2 --reason pause --next review")
        secret = "ghp_" + "b" * 36
        self.cmd(f"task resume PAY-2 --path Payments/Card.swift --path Sources/{secret}")
        events = localtasks._events(self.app)
        folder = configevidence.local_folder(self.app, "PAY-2")
        self.assertNotIn(secret, (folder / f"{events[-1]['id']}.configuration.json").read_text())

        def current(event):
            return json.loads(self.cmd(f"explain --task PAY-2 --run {event['id']} --json"))["current"]["security_review"]

        self.assertIn("payments", current(events[1]))
        self.assertNotIn("payments", current(events[3]))
        self.assertIn("The change scope is unknown.", current(events[-1]))

    def test_local_notes_are_private_in_new_and_legacy_history(self):
        self.cmd("init --solo --yes")
        self.cmd("task start PRIVATE")
        secret = "ghp_" + "a" * 36
        path = "/Users/example/private"
        output = self.cmd(f"task release PRIVATE --reason {secret} --next {path}")
        events = localtasks._events(self.app)
        for value in (secret, path):
            self.assertNotIn(value, output + events[-1]["note"])
        events[-1]["note"] = secret
        events[0]["note"] = f'Check "{path}"'
        write(localtasks._file(self.app), events)
        output = self.cmd("task report PRIVATE")
        html = Path(output.splitlines()[-1]).read_text()
        for value in (secret, path):
            self.assertNotIn(value, output + html)
        self.assertIn("[redacted]", output)

    def test_safe_custom_target_and_private_arguments(self):
        self.payments()
        data = json.loads(self.config.read_text())
        data["project"]["commands"]["test"] = ["make", "test-payments"]
        write(self.config, data)
        self.cmd("init --layered --yes")
        locked = json.loads(self.cmd("explain --json"))["locked"]["items"]
        self.assertEqual(locked["command:test"]["value"], ["make", "test-payments"])
        self.assertIn("redacted", locked["command:lint"]["value"])
        self.cmd("task start CUSTOM")
        html = Path(self.cmd("task report CUSTOM").splitlines()[-1]).read_text()
        self.assertIn("test-payments", html)
        self.assertNotIn("private-argument", html)

    def test_rejected_override(self):
        self.payments()
        data = json.loads(self.config.read_text())
        data["project"].update(requirements={"security-review": False},
                               categories={"requirement:security-review": "mandatory"})
        write(self.config, data)
        rules = self.app / hostfiles.RULES_FILE
        before = self.lock.read_bytes(), rules.read_bytes()
        self.cmd("init --layered --yes", False)
        self.cmd("sync --offline", False)
        self.assertEqual((self.lock.read_bytes(), rules.read_bytes()), before)
        rejection = json.loads(self.cmd("explain requirement:security-review --json", False))
        self.assertIn("standards/", rejection["conflict"]["inherited"])
        self.assertIn("shop/", rejection["conflict"]["rejected"])
        self.assertIn("restore", rejection["error"])
        self.assertTrue(rejection["current"]["items"]["requirement:security-review"]["value"])

        data["project"]["requirements"]["security-review"] = None
        write(self.config, data)
        rejection = json.loads(self.cmd("explain --json", False))
        self.assertEqual(rejection["conflict"]["reason"], "invalid override")
        self.assertIn("shop/", rejection["conflict"]["rejected"])

    def test_tool_exclusion_and_disabled_hooks_are_separate(self):
        org = self.repo("standards", "organisation")
        write(org / "permissions/ai-tools.json", {"schema": "tug.ai-tools/1", "models": [], "mcp_servers": [],
              "agent_tools": [{"id": observed.CLAUDE, "name": "Claude Code"}]})
        commit(org)
        self.cmd("init --solo --platform ios --yes")
        self.approve(organisation=org)
        self.cmd("init --organisation https://github.com/acme/standards --yes")
        write(self.app / layersync.SETTINGS, {"disableAllHooks": True})
        result = json.loads(self.cmd("explain --json"))["locked"]
        self.assertEqual(result["hosts"], [observed.CLAUDE])
        self.assertEqual(set(result["policy_exclusions"]), set(observed.SURFACES) - {observed.CLAUDE})
        self.assertEqual(result["hook_trust"], "unverified")
        self.assertIn("disableAllHooks", " ".join(result["gaps"]))

    def test_legacy_and_damaged_evidence(self):
        self.cmd("init --solo --yes")
        self.cmd("task start LEGACY")
        event = localtasks._events(self.app)[0]
        folder = configevidence.local_folder(self.app, "LEGACY")
        path = folder / f"{event['id']}.configuration.json"
        write(path, {"evidence": {}})
        run = event.pop("id")
        self.assertIn("Recorded configuration — unknown", self.cmd(f"explain --task LEGACY --run {run}"))
        write(localtasks._file(self.app), [event])
        page = Path(self.cmd("task report LEGACY").splitlines()[-1]).read_text()
        self.assertIn("Recorded configuration — unknown", page)

    def test_optional_layers(self):
        for organisation, team, project in itertools.product((False, True), repeat=3):
            with self.subTest(organisation=organisation, team=team, project=project), contextlib.ExitStack() as stack:
                case = InitFixture()
                stack.callback(case.doCleanups)
                case.setUp()
                command = "init --solo --platform ios --yes"
                if project:
                    command += " --project shop"
                case.cmd(command)
                sources = {}
                attach = "init --layered --yes"
                if organisation:
                    sources["organisation"] = case.repo("standards", "organisation")
                    attach += " --organisation https://github.com/acme/standards"
                if team:
                    sources["team"] = case.repo("product", "team")
                    attach += " --team-repo https://github.com/acme/product"
                if sources:
                    case.approve(**sources)
                    case.cmd(attach)
                data = json.loads(case.cmd("explain --json"))["locked"]
                expected = ["core", *sources] + (["project"] if project else [])
                self.assertEqual(data["active"], expected)
                self.assertEqual(set(data["omitted"]), set(layers.Role) - set(expected))


class TeamEvidenceTests(StartCase):
    def test_migrated_handover_retains_activation_evidence(self):
        state = teamcopy.read_state(self.ios)
        approval = dict(schema="tug.trust/1", platform="ios", repo="acme/shop-ios", expires="2099-01-01T00:00:00Z",
                        sources={"team": dict(url=TEAM, cache=str(paths.team_repo_clone(self.address)), commit=state["revision"])})
        write(apprepo.trust_file(self.ios), approval)

        def command(*args):
            code, out, err = self.tug(self.ios, *args)
            self.assertEqual(code, 0, out + err)
            return out

        command("init", "--migrate", "--yes")
        command("task", "start", KEY, "--path", "Payments/Card.swift")
        start = next(r for r in self.mine() if r.get("step") == records.STARTED)
        saved = json.loads(command("explain", "--task", KEY, "--run", start["id"], "--json"))
        self.assertIn("payments", saved["recorded"]["security_review"])
        command("task", "release", KEY, "--reason", "done", "--next", "Check /Users/example/private")
        handover = next(r for r in self.mine() if records.kind_of(r) == records.HANDOVER)
        replay = json.loads(command("explain", "--task", KEY, "--run", handover["id"], "--json"))
        self.assertEqual(saved["recorded"], replay["recorded"])
        self.assertIn("payments", replay["current"]["security_review"])
        command("task", "report", KEY, "--run", handover["id"])
        folder = taskreport.directory(self.address, handover["task"], handover["repo"])
        page = (folder / "selected.html").read_text()
        self.assertIn(saved["recorded"]["snapshot"], page)
        self.assertNotIn("Payments/Card.swift", page)
        self.assertNotIn("/Users/example/private", page)
