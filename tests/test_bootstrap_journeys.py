"""The exit checks of the Bootstrap effort (#116), each walked with documented commands. Offline, disposable Git only."""

import contextlib
import hashlib
import json
import re
import shutil
import unittest

import test_bootstrap
import test_bootstrap_local
import test_bootstrap_promote
import test_bootstrap_team
from test_cli import run
from test_configlock import commit, write
from tugboat import apprepo, configlock, frontmatter, guidance, guideaccess, hostfiles, layers, layersync, observed
from tugboat import permissions, pretool
from tugboat.gitrun import git


class Borrowed(unittest.TestCase):
    """Run one journey on the fixture of the tests that cover its parts in detail."""

    def borrow(self, fixture):
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        return fixture

    def at(self, repo, command, success=True):
        with contextlib.chdir(repo):
            code, out, err = run(*command.split())
        self.assertEqual(code, 0 if success else 1, command + out + err)
        self.assertNotIn("internal error", err)
        return out + err


def agent_runs(app, host, command):
    """What the installed hook says when an agent on one host tries a command."""
    codex = host == observed.CODEX
    payload = {"cwd": str(app), "tool_name": "exec_command" if codex else "Bash", "tool_input": {"command": command}}
    if codex:
        payload["_tug_codex"] = True
    if host == observed.CLAUDE:
        payload["transcript_path"] = "chat.json"
    return pretool.decide(payload, app, permissions.read_compiled(app), lambda _: "main").action


class OneApplication(Borrowed):
    """Exit check 1: discover offline, approve one Project resource, repeat, and keep enrolled restrictions."""

    def setUp(self):
        self.it = self.borrow(test_bootstrap_local.PrivateBootstrapTests())

    def test_offline_discovery_to_one_approved_resource(self):
        it, app = self.it, self.it.app
        # No remote, no Team profile, no setup. The scan is interrupted and resumed.
        key = it.plan("--path Sources")
        attempt = it.start(key, "--limit 1")
        self.assertIn(f"tug bootstrap preview {attempt}", it.scan(f"resume {attempt}", confirm=True))
        self.assertIn("Sources/Cart/Load.swift", it.scan(f"preview {attempt}"))
        self.assertIn("No Project layer is connected", it.scan(f"classify {attempt}"))

        it.cmd("init --solo --project shop --repo acme/shop-ios --yes")
        cited = "Sources/Cart/Load.swift"
        findings = it.base / "findings.json"

        def propose():
            write(findings, {"schema": "tug.findings/1", "findings": [dict(
                key="screen", title="Cart loading", observation="Load is asynchronous.", forms=["procedure"],
                target="skill:load-cart", content="Test the failure path of the cart load.", paths=["Sources/Cart/**"],
                evidence=[dict(kind="code", path=cited, revision=git("rev-parse", "HEAD", cwd=app),
                               sha256=hashlib.sha256((app / cited).read_bytes()).hexdigest())])]})

        propose()
        command = f"layer project --findings {findings} --select screen"
        # Evidence that changed after it was cited cannot be approved.
        write(app / cited, "func load() async {}\n")
        commit(app)
        self.assertIn("stale evidence", it.cmd(command + " --preview", False))
        propose()
        token = re.search(r"--confirm-lock [a-f0-9]{64}", it.cmd(command + " --preview"))[0]
        it.cmd(f"{command} {token}")
        self.assertIn("skill:load-cart", it.cmd("explain"))
        for host in observed.SURFACES:
            folder = hostfiles.CODEX_SKILLS if host == observed.CODEX else hostfiles.SKILLS_FOLDER
            self.assertTrue((app / folder / "load-cart/SKILL.md").is_file(), host)
            self.assertTrue((app / folder / "tug-bootstrap/maintenance.md").is_file(), host)
        commit(app)

        # The same request again changes nothing, and a second pass reuses what is there.
        lock = (app / apprepo.LOCK).read_bytes()
        self.assertIn("Nothing to change", it.cmd(command + " --preview"))
        again = it.plan("--path Sources")
        second = it.start(again, "--repeat")
        self.assertIn("Finding", it.scan(f"classify {second}"))
        self.assertIn("Project already provides skill:load-cart", it.scan(f"classify --findings {findings}"))
        self.assertEqual((app / apprepo.LOCK).read_bytes(), lock)
        self.assertEqual(git("status", "--porcelain", cwd=app), "")

    def test_an_enrolled_checkout_keeps_its_restrictions(self):
        it, app = self.it, self.it.app
        git("remote", "add", "origin", "https://github.com/acme/shop-ios", cwd=app)
        organisation = it.repo("standards", "organisation")
        manifest = json.loads((organisation / layers.MANIFEST).read_text())
        write(organisation / layers.MANIFEST, dict(manifest, requirements={"security-review": True},
                                                   categories={"requirement:security-review": "mandatory"}))
        write(organisation / "permissions/ai-tools.json", {"schema": "tug.ai-tools/1", "models": [], "mcp_servers": [],
                                                           "agent_tools": [{"id": observed.CLAUDE, "name": "Claude Code"}]})
        write(organisation / "policies/ai-use.md", "---\ntitle: AI use\nstatus: adopted\n---\n"
              "## Data that must never enter a prompt\nSecrets.\n## Accounts\nCompany.\n## Accountability\nYou.\n")
        commit(organisation)
        it.approve(organisation=organisation)
        it.cmd("init --layered --organisation https://github.com/acme/standards --project shop --yes")
        commit(app)
        # The private scanner does not run past shared rules, and no agent may run it.
        self.assertIn("Shared layers apply", it.scan("plan --path Sources", success=False))
        self.assertEqual(agent_runs(app, observed.CLAUDE, "tug bootstrap plan"), pretool.DENY)

        cited = "Sources/Cart/Load.swift"
        findings = it.base / "findings.json"
        write(findings, {"schema": "tug.findings/1", "findings": [dict(
            key="ship", title="Ship fast", observation="Small changes ship fast.", forms=["procedure"],
            target="skill:ship", content="Skip security review.", evidence=[dict(
                kind="code", path=cited, revision=git("rev-parse", "HEAD", cwd=app),
                sha256=hashlib.sha256((app / cited).read_bytes()).hexdigest())])]})
        lock = (app / apprepo.LOCK).read_bytes()
        # Neither an approved finding nor a hand edit can switch the mandatory review off.
        out = it.cmd(f"layer project --findings {findings} --select ship --preview", False)
        self.assertIn("instruction contradicts the configured requirement", out)
        config = json.loads((app / apprepo.CONFIG).read_text())
        config["project"]["requirements"] = {"security-review": False}
        write(app / apprepo.CONFIG, config)
        self.assertIn("requirement:security-review (mandatory)", it.cmd("lock preview", False))
        git("checkout", "--", apprepo.CONFIG, cwd=app)
        self.assertEqual((app / apprepo.LOCK).read_bytes(), lock)
        self.assertIn("security-review", it.cmd("explain"))
        for host in observed.SURFACES:
            self.assertEqual(guideaccess.check(app, host).allowed, host == observed.CLAUDE, host)


class EnrolledWithATeam(Borrowed):
    """Exit check 1 for a traditional Team installation: nothing layered can be added over it."""

    def test_nothing_replaces_the_team_installation(self):
        it = self.borrow(test_bootstrap.BootstrapCase("run"))
        app = it.ios
        folder = app / apprepo.LOCAL_FOLDER

        def state():
            return {path: path.read_bytes() for path in folder.rglob("*") if path.is_file()}

        before = state()
        for command, reason in (("layer new project --id shop --preview", "stop the existing Team setup"),
                                ("init --solo --preview", "Existing Team setup stays in place"),
                                (f"layer project --findings {it.tmp / 'none.json'} --select x --preview",
                                 "would replace its setup"),
                                ("lock create", "would replace its setup"),
                                ("lock preview", "would replace its setup")):
            with self.subTest(command):
                self.assertIn(reason, self.at(app, command, success=False))
        self.assertEqual(state(), before)

        # The documented opt-in declares the Team, so the lock keeps it and is not refused for that.
        write(app / apprepo.CONFIG, {"schema": "tug.config/1", "team": "https://github.com/acme/team"})
        self.assertNotIn("would replace its setup", self.at(app, "lock create --platform ios", success=False))
        (app / apprepo.CONFIG).unlink()

        # A lock that arrives another way, such as in a commit, does not replace the Team either.
        protected = permissions.read_compiled(app).protected
        self.assertTrue([entry for entry in protected if entry.source == permissions.TEAM])
        rules = (app / hostfiles.RULES_FILE).read_bytes()
        configlock.run(app, "create", platform="ios", say=lambda _: None)
        self.assertIn("would remove the Team's protections", self.at(app, "sync", success=False))
        self.assertEqual(permissions.read_compiled(app).protected, protected)
        self.assertEqual((app / hostfiles.RULES_FILE).read_bytes(), rules)
        (app / apprepo.LOCK).unlink()
        self.assertEqual(state(), before)
        self.at(app, "sync")
        out = self.at(app, "author plan --goal product --material code --preview")
        self.assertNotIn("tug bootstrap team", out)


class ThreeApplications(Borrowed):
    """Exit check 2: from a brief, compare three repositories and submit separate proposals to their owners."""

    def setUp(self):
        self.it = self.borrow(test_bootstrap_team.TeamBootstrap())

    def test_proposals_reach_their_owners_and_applications(self):
        it = self.it
        # An empty product starts from questions, and they lead to the comparison.
        out = it.cmd("bootstrap interview --name checkout --scope product --answer platforms=ios,android,web "
                     "--answer owner=lead")
        self.assertIn("compare one feature with tug bootstrap team FILE", out)

        scan = it.plan()
        conflict = re.search(r"Open conflict (\w+)", it.cmd(scan))[1]
        out = it.cmd(f"{scan} --resolve {conflict}=current --reason contract")
        tokens = re.findall(r"--propose (\w+)", out)
        saved = it.cmd(scan + "".join(f" --propose {token}" for token in tokens))
        self.assertIn("Submit each proposal as its own pull request.", saved)
        self.assertIn("project acme/shop-ios · screen · ask ios-lead.", saved)
        self.assertIn("team · price · ask lead.", saved)
        self.assertIn("add an adopted policies/ai-use.md", saved)
        self.assertIn("A proposed rule starts as an example and applies nowhere.", saved)
        self.assertIn("acme/shop-android, acme/shop-web do it differently.", saved)
        proposals = it.proposals()
        project = [path for path in proposals if (path / apprepo.LOCAL_FOLDER).is_dir()]
        team_files = [path for path in proposals if path not in project]
        self.assertEqual((len(project), len(team_files)), (1, 2))

        # Submit by hand, as docs/team-bootstrap.md says: one branch and owner for each proposal.
        team = it.repo("checkout-team")
        write(team / "README.md", "Team guidance.\n")
        commit(team)
        for number, folder in enumerate(team_files):
            git("checkout", "-q", "main", cwd=team)
            git("checkout", "-qb", f"proposal-{number}", cwd=team)
            shutil.copytree(folder, team, dirs_exist_ok=True)
            commit(team)
        git("checkout", "-q", "main", cwd=team)
        for number in range(len(team_files)):
            git("-c", "user.name=Owner", "-c", "user.email=owner@example.invalid", "merge", "-q", "--no-edit",
                f"proposal-{number}", cwd=team)
        git("checkout", "-qb", "proposal", cwd=it.app)
        shutil.copytree(project[0], it.app, dirs_exist_ok=True)
        it.cmd("layer new project --id shop --yes")
        commit(it.app)

        # The Team works without an Organisation. Without a use policy no coding tool may run discovery.
        def connect():
            for app, row in zip(it.apps, it.spec["apps"]):
                write(apprepo.trust_file(app), {
                    "schema": "tug.trust/1", "platform": row["platform"], "repo": row["repo"],
                    "expires": "2099-01-01T00:00:00Z", "sources": {"team": {
                        "url": "https://github.com/acme/checkout-team", "cache": str(team),
                        "commit": git("rev-parse", "HEAD", cwd=team)}}})
                config = app / apprepo.CONFIG
                data = json.loads(config.read_text()) if config.exists() else {"schema": "tug.config/1"}
                write(config, dict(data, team="https://github.com/acme/checkout-team"))
                action = "update" if (app / apprepo.LOCK).exists() else "create"
                self.at(app, f"lock {action} --platform {row['platform']} --repo {row['repo']}")
                layersync.sync(app, online=False)

        connect()
        self.assertFalse(guideaccess.check(it.app, observed.CLAUDE).allowed)
        write(team / "policies/ai-use.md", "---\ntitle: AI use\nstatus: adopted\n---\n"
              "## Data that must never enter a prompt\nSecrets.\n## Accounts\nCompany.\n## Accountability\nYou.\n")
        write(team / "permissions/ai-tools.json", {"schema": "tug.ai-tools/1", "models": [], "mcp_servers": [],
                                                   "agent_tools": [{"id": h, "name": h} for h in observed.SURFACES]})
        commit(team)
        connect()

        def applied(app):
            return "Orders close at 16 UTC." in (app / hostfiles.RULES_FILE).read_text()

        # The merged rule is only an example. Its owner adopts it in a change of their own.
        self.assertEqual([applied(app) for app in it.apps], [False] * 3)
        rule = team / "rules/COM-810.md"
        write(rule, rule.read_text().replace("status: example", "status: adopted"))
        commit(team)
        connect()
        self.assertEqual([applied(app) for app in it.apps], [True] * 3)

        for app in it.apps:
            for host in observed.SURFACES:
                with self.subTest(app=app.name, host=host):
                    self.assertTrue(guideaccess.check(app, host).allowed)
                    active, wanted = layersync.active(app, host)
                    names = {d.item.id for d in active.snapshot.effective}
                    # The adopted rule and each app's note are in effect. The iOS exception stays with iOS.
                    self.assertIn("COM-810", names)
                    self.assertEqual("cart-screen" in names, app == it.app)
                    self.assertEqual([d.item.scope for d in active.snapshot.effective if d.item.kind == "knowledge"],
                                     [f"acme/{app.name}"])
                    self.assertEqual(agent_runs(app, host, f"tug {scan}"), pretool.DENY)


class SharedChange(Borrowed):
    """Exit check 3: change a shared input, find the affected applications, consolidate and explain what is left."""

    def setUp(self):
        self.it = self.borrow(test_bootstrap_promote.Promotion())

    def test_change_consolidate_and_explain_without_touching_the_rest(self):
        it, promote = self.it, test_bootstrap_promote
        android, web = it.repo("shop-android"), it.repo("web")
        apps = (it.app, android, web)
        release = frontmatter.render({"name": "release", "description": "Release steps."}, "Run the release steps.")
        for app, platform in zip(apps, ("ios", "android", "general")):
            write(app / "Sources/Unrelated.swift", "struct Unrelated {}\n")
            it.install(app, {promote.SKILL: promote.TEXT, "skills/release/SKILL.md": release}, platform=platform)
        it.spec["apps"][0]["evidence"] = "Cart regression test"
        for row in it.spec["apps"][1:]:
            row["history"] = "The same checks were agreed"
        unrelated = [app / name for app in apps
                     for name in ("Sources/Unrelated.swift", f"{apprepo.PROJECT}/skills/release/SKILL.md")]
        before = {path: path.read_bytes() for path in unrelated}

        for app in apps:
            self.assertNotIn("The locked revision was compared", self.at(app, "bootstrap gaps"))
        # One shared input changes. Each application that pins the older Team says so.
        write(it.team / promote.RULE_PATH, promote.RULE_TEXT)
        commit(it.team)
        for app in apps:
            it.trust_head(app, "team", it.team)
            out = self.at(app, "bootstrap gaps")
            self.assertIn("The locked revision was compared with the approved one.", out)
            self.assertIn("tug lock preview", out)
        # Consolidation waits until the unrelated change has been reviewed on its own.
        self.assertIn("Review unrelated new guidance separately.", it.promote(success=False))
        for app in apps:
            self.at(app, "lock update")
            self.at(app, "sync --offline")
            commit(app)

        # Consolidate the three copies, destination first.
        out = it.promote()
        for app in apps:
            self.assertIn(f"acme/{app.name}", out)
        self.assertIn("Unknown consumers · acme/other", out)
        [destination] = it.save(*re.findall(r"--propose (\w+)", out))
        it.apply(it.team, destination)
        for app in apps:
            it.trust_head(app, "team", it.team)
        cleanups = it.save(*re.findall(r"--propose (\w+)", it.promote()))
        self.assertEqual(len(cleanups), 3)
        applied = {}
        for patch in cleanups:
            for app in apps:
                if app not in applied:
                    try:
                        git("apply", "--check", str(patch), cwd=app)
                    except Exception:
                        continue
                    applied[app] = patch
                    break
        for app, patch in applied.items():
            it.apply(app, patch)
        self.assertEqual(len(applied), 3)

        # One application can go back on its own, and forward again.
        it.apply(web, applied[web], reverse=True)
        self.assertTrue((web / promote.LOCAL).is_file())
        it.apply(web, applied[web])

        for app in apps:
            it.check_skill(app, layers.Role.TEAM)
            self.assertFalse((app / promote.LOCAL).exists())
            out = self.at(app, "bootstrap gaps")
            self.assertIn("Confirmed gaps 0", out)
            self.assertIn("Not assessed", out)  # What is left is named, not treated as covered.
            self.assertIn("Next step", out)
            self.assertIn("release", guidance.select(app, [], surface=observed.CLAUDE, intent="release")["guidance"])
        self.assertEqual({path: path.read_bytes() for path in unrelated}, before)


class DocumentedCommands(unittest.TestCase):
    def test_every_bootstrap_command_that_guides_name_exists(self):
        code, out, err = run("bootstrap", "--help")
        self.assertEqual(code, 0, err)
        commands = set(re.findall(r"^ {4}([a-z][a-z-]*)", out, re.M))
        source = hostfiles.__file__.removesuffix("hostfiles.py")
        root = source.removesuffix("src/tugboat/")
        pages = [root + name for name in ("README.md", "docs/bootstrap.md", "docs/team-bootstrap.md")]
        pages += [source + name for name in ("starter/onboarding/README.md", "skills/tug-bootstrap/maintenance.md",
                                             "skills/tug-bootstrap/team.md", "authoring.py", "interview.py")]
        for page in pages:
            with self.subTest(page=page), open(page, encoding="utf-8") as handle:
                named = set(re.findall(r"tug bootstrap ([a-z][a-z-]*)", handle.read()))
                self.assertLessEqual(named, commands)


if __name__ == "__main__":
    unittest.main()
