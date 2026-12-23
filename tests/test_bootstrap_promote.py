"""Run promotion reviews against installed layers and apply only to disposable Git repositories."""

import json
import re
from pathlib import Path
from unittest.mock import patch

from test_cli import run
from test_configlock import commit, write
from test_formats import AGENT, RULE
from test_layerinit import InitFixture

from tugboat import (
    aitools,
    apprepo,
    bootstrap,
    configlock,
    frontmatter,
    guidance,
    hostfiles,
    layers,
    layersync,
    observed,
    paths,
    team_candidates,
)
from tugboat.gitrun import git

SKILL = "skills/cart/SKILL.md"
LOCAL = f"{apprepo.PROJECT}/{SKILL}"
TEXT = frontmatter.render({"name": "cart", "description": "Cart checks."}, "Check the server total.")
RULE_PATH = "rules/IOS-808.md"
RULE_TEXT = frontmatter.render(dict(RULE, id="IOS-808", status="adopted"), "Verify totals.")
TEAM = "https://github.com/acme/checkout"
ORG = "https://github.com/acme/standards"


class Promotion(InitFixture):
    def setUp(self):
        super().setUp()
        self.team = self.repo("checkout", "team")
        write(
            self.team / aitools.FILE,
            {
                "schema": "tug.ai-tools/1",
                "agent_tools": [aitools.agent_entry(host) for host in observed.SURFACES],
                "models": [],
                "mcp_servers": [],
            },
        )
        commit(self.team)
        self.file = self.base / "promotion.json"
        self.spec = {
            "schema": "tug.promotion/1",
            "destination": "team",
            "url": TEAM,
            "owner": "checkout-lead",
            "source": "acme/shop-ios",
            "target": "skill:cart",
            "apps": [],
            "unknown": ["acme/other"],
        }

    def install(self, repo, files, *, platform="ios", team=None, org=None, **row):
        sources = {"team": team or self.team}
        if org:
            sources["organisation"] = org
        project = {"id": repo.name, "version": "1.0.0"}
        data = {"schema": "tug.config/1", "project": project}
        name = f"acme/{repo.name}"
        trust = {
            "schema": "tug.trust/1",
            "platform": platform,
            "repo": name,
            "expires": "2099-01-01T00:00:00Z",
            "sources": {},
        }
        for role, source in sources.items():
            url = git("remote", "get-url", "origin", cwd=source)
            data[role] = url
            trust["sources"][role] = {"url": url, "cache": str(source), "commit": git("rev-parse", "HEAD", cwd=source)}
        write(apprepo.trust_file(repo), trust)
        write(repo / apprepo.CONFIG, data)
        for path, text in files.items():
            write(repo / apprepo.PROJECT / path, text)
        configlock.run(repo, "create", platform=platform, application=name, say=lambda _: None)
        commit(repo)
        layersync.sync(repo, online=False)
        self.spec["apps"].append(
            dict(repo=name, checkout=str(repo), owner=repo.name + "-lead", shared=repo == self.app, **row)
        )

    def promote(self, *args, success=True):
        write(self.file, self.spec)
        code, out, err = run("bootstrap", "promote", str(self.file), *args)
        self.assertEqual(code, 0 if success else 1, out + err)
        self.assertNotIn("internal error", err)
        return out + err

    def tokens(self):
        out = self.promote()
        tokens = re.findall(r"--propose (\w+)", out)
        self.assertTrue(tokens, out)
        return tokens

    def save(self, *tokens):
        out = self.promote(*(arg for token in tokens for arg in ("--propose", token)))
        return [Path(p) for p in re.findall(r"Private patch · (.+)", out)]

    def apply(self, repo, path, *, reverse=False):
        flags = ["-R"] if reverse else []
        git("apply", "--check", *flags, str(path), cwd=repo)
        git("apply", *flags, str(path), cwd=repo)
        commit(repo)
        if (repo / apprepo.LOCK).exists():
            layersync.sync(repo, online=False)

    def trust_head(self, repo, role, source):
        path = apprepo.trust_file(repo)
        trust = json.loads(path.read_text())
        trust["sources"][role]["commit"] = git("rev-parse", "HEAD", cwd=source)
        write(path, trust)

    def check_skill(self, repo, role, content=TEXT):
        result, plan = layersync.active(repo)
        self.assertEqual(set(plan.hosts), set(observed.SURFACES))
        selected = [d for d in result.snapshot.effective if d.item.id == "cart"]
        self.assertEqual([d.role for d in selected], [role])
        for folder in (hostfiles.SKILLS_FOLDER, hostfiles.CODEX_SKILLS):
            self.assertEqual((repo / folder / "cart/SKILL.md").read_text(), content)
        for host in observed.SURFACES:
            context = guidance.select(repo, [], surface=host, intent="cart")
            self.assertIn("cart/SKILL.md", context["guidance"])

    def test_partial_rollout_and_reverse_patch_keep_old_pin_and_exception(self):
        second = self.repo("shop-android")
        other = self.repo("web")
        exception = TEXT.replace("server", "regional")
        self.install(self.app, {SKILL: TEXT}, evidence="Checkout regression test")
        self.install(second, {SKILL: TEXT}, platform="android")
        self.install(other, {SKILL: exception}, platform="general", exception="Regional pricing")
        old = (second / apprepo.LOCK).read_bytes()
        out = self.promote()
        self.assertEqual(out.count("Consolidate the equivalent"), 2)
        for label in (
            "Regional pricing",
            "Checkout regression test",
            "acme/other",
            "checkout-lead",
            "trusted hooks",
            hostfiles.CODEX_SKILLS,
            hostfiles.SKILLS_FOLDER,
            "Rollback",
        ):
            self.assertIn(label, out)
        (parent,) = self.save(*re.findall(r"--propose (\w+)", out))
        self.assertNotIn("Regional", parent.read_text())
        self.assertNotIn("--propose", self.promote())
        self.apply(self.team, parent)
        for app in (self.app, second, other):
            self.trust_head(app, "team", self.team)
        first, later, keep = self.tokens()
        first_patch, pending_patch = self.save(first, later)
        self.assertIn(apprepo.LOCK, first_patch.read_text())
        self.assertIn(LOCAL, first_patch.read_text())
        self.apply(self.app, first_patch)
        self.assertFalse((self.app / LOCAL).exists())
        self.check_skill(self.app, "team")
        self.check_skill(second, "project")
        self.assertEqual((second / apprepo.LOCK).read_bytes(), old)
        self.assertEqual(self.tokens(), [keep])
        (last_patch,) = self.save(keep)
        self.assertNotIn(LOCAL, last_patch.read_text())
        self.apply(other, last_patch)
        self.check_skill(other, "project", exception)
        self.apply(self.app, first_patch, reverse=True)
        self.check_skill(self.app, "project")
        self.assertEqual((self.app / LOCAL).read_text(), TEXT)
        self.assertEqual((second / apprepo.LOCK).read_bytes(), old)
        status = self.promote().split("consumer · acme/shop-android ·")[-1]
        self.assertIn(f"Already proposed · {pending_patch}", status)
        self.assertNotIn("--propose", status)
        self.assertEqual(self.save(later), [pending_patch])
        self.assertEqual(len(list(paths.tug_home().rglob("change.patch"))), 4)
        events = bootstrap.load(next(paths.tug_home().rglob("promotion.json")))["events"]
        self.assertEqual([e["token"] for e in events if e["repo"] == "acme/shop-android"], [later])

    def test_decline_and_concurrent_edit(self):
        self.install(self.app, {SKILL: TEXT})
        original = self.lock.read_bytes()
        (token,) = self.tokens()
        self.promote("--decline", token, "--reason", "Keep this local")
        self.assertIn("declined", self.promote("--propose", token, success=False))
        self.assertEqual(self.lock.read_bytes(), original)
        self.assertEqual((self.app / LOCAL).read_text(), TEXT)
        self.assertFalse((self.team / SKILL).exists())
        self.spec["apps"][0]["history"] = "Scope reviewed by product"
        (fresh,) = self.tokens()
        self.assertNotEqual(token, fresh)
        write(self.app / LOCAL, TEXT + "New edit")
        self.assertIn("drift", self.promote("--propose", fresh, success=False))
        self.assertFalse(list(paths.tug_home().rglob("change.patch")))

    def test_missing_parent_reference_and_tighter_current_restriction(self):
        self.install(self.app, {SKILL: TEXT + "Read IOS-808.\n", RULE_PATH: RULE_TEXT})
        self.assertIn("unresolved rules: IOS-808", self.promote(success=False))
        manifest = json.loads((self.team / layers.MANIFEST).read_text())
        manifest.update(requirements={"security-review": True}, categories={"requirement:security-review": "mandatory"})
        write(self.team / layers.MANIFEST, manifest)
        commit(self.team)
        self.trust_head(self.app, "team", self.team)
        self.assertIn("current mandatory", self.promote(success=False))
        self.assertTrue((self.app / LOCAL).exists())

    def test_team_to_organisation_in_order(self):
        org = self.repo("standards", "organisation")
        manifest = json.loads((self.team / layers.MANIFEST).read_text())
        write(self.team / layers.MANIFEST, dict(manifest, organisation=ORG))
        write(self.team / SKILL, TEXT)
        commit(self.team)
        self.install(self.app, {}, org=org, team_owner="team-lead")
        self.spec.update(destination="organisation", url=ORG, owner="governance")
        (parent,) = self.save(*self.tokens())
        self.apply(org, parent)
        self.trust_head(self.app, "organisation", org)
        (cleanup,) = self.save(*self.tokens())
        self.apply(self.team, cleanup)
        self.trust_head(self.app, "team", self.team)
        self.check_skill(self.app, "team")
        (update,) = self.save(*self.tokens())
        self.apply(self.app, update)
        self.check_skill(self.app, "organisation")
        self.assertIn("Adopted", self.promote())

    def test_team_cleanup_waits_only_for_affected_apps(self):
        org = self.repo("standards", "organisation")
        second = self.repo("second-ios")
        android = self.repo("android")
        manifest = json.loads((self.team / layers.MANIFEST).read_text())
        write(self.team / layers.MANIFEST, dict(manifest, organisation=ORG))
        write(self.team / RULE_PATH, RULE_TEXT)
        commit(self.team)
        self.spec.update(destination="organisation", url=ORG, owner="governance", target="rule:IOS-808")
        for repo in (self.app, second, android):
            platform = "android" if repo == android else "ios"
            self.install(repo, {}, org=org, platform=platform, team_owner="team-lead")
        original = (android / apprepo.LOCK).read_bytes()
        (parent,) = self.save(*self.tokens())
        self.apply(org, parent)
        self.trust_head(self.app, "organisation", org)
        self.trust_head(android, "organisation", org)
        waiting = self.promote()
        self.assertIn("Keep github.com/acme/checkout", waiting)
        self.assertNotIn("--propose", waiting)
        self.trust_head(second, "organisation", org)
        ready = self.promote()
        self.assertIn("Unaffected · outside the resource scope", ready)
        (cleanup,) = self.save(*re.findall(r"--propose (\w+)", ready))
        self.apply(self.team, cleanup)
        for repo in (self.app, second, android):
            self.trust_head(repo, "team", self.team)
        first, later = self.tokens()
        (update,) = self.save(first)
        self.apply(self.app, update)
        self.assertEqual(self.tokens(), [later])
        for repo, layer in ((self.app, "standards"), (second, "checkout")):
            active, installed = layersync.active(repo)
            self.assertEqual(active.document["resolved"]["rule:IOS-808"]["source"], f"{layer}/{RULE_PATH}")
            self.assertIn(b"Verify totals.", installed.files[hostfiles.RULES_FILE])
        self.assertEqual((android / apprepo.LOCK).read_bytes(), original)
        self.assertNotIn("rule:IOS-808", layersync.active(android)[0].document["resolved"])

    def test_block_weaker_organisation_rule_for_another_team(self):
        org = self.repo("standards", "organisation")
        self.spec.update(destination="organisation", url=ORG, owner="governance", target="rule:IOS-808")
        manifest = json.loads((self.team / layers.MANIFEST).read_text())
        write(self.team / layers.MANIFEST, dict(manifest, organisation=ORG))
        write(self.team / RULE_PATH, RULE_TEXT)
        commit(self.team)
        self.install(self.app, {}, org=org, team_owner="team-lead")
        another = self.repo("payments", "team")
        manifest = json.loads((another / layers.MANIFEST).read_text())
        write(another / layers.MANIFEST, dict(manifest, organisation=ORG, categories={"rule:IOS-808": "mandatory"}))
        write(another / RULE_PATH, RULE_TEXT.replace("advisory", "required"))
        commit(another)
        self.install(self.repo("pay"), {}, org=org, team=another, team_owner="payments")
        result = self.promote(success=False)
        self.assertIn("cannot change category", result)
        self.assertNotIn("--propose", result)
        self.assertFalse((org / RULE_PATH).exists())

    def test_retry_partial_failure_and_preserve_edited_proposal(self):
        write(self.team / SKILL, TEXT)
        commit(self.team)
        self.install(self.app, {SKILL: TEXT})
        self.install(self.repo("second"), {SKILL: TEXT})
        preview = self.promote()
        self.assertIn("Reuse the existing destination", preview)
        self.assertEqual(self.save(*re.findall(r"--propose (\w+)", preview)), [])
        one, two = self.tokens()
        store = team_candidates._store

        def interrupt(folder, review):
            if review.token == two:
                raise OSError("storage unavailable")
            return store(folder, review)

        with patch.object(team_candidates, "_store", side_effect=interrupt):
            result = self.promote("--propose", one, "--propose", two, success=False)
        self.assertIn("Retry with --propose " + two, result)
        (first,) = paths.tug_home().rglob("change.patch")
        original = first.stat().st_ino
        self.assertEqual(self.tokens(), [two])
        self.save(one, two)
        self.assertEqual(first.stat().st_ino, original)
        self.assertEqual(len(list(paths.tug_home().rglob("change.patch"))), 2)
        first.write_text("owner edit")
        status = self.promote()
        self.assertIn("Saved patch failed verification", status)
        self.assertNotIn(f"Already proposed · {first}", status)
        self.assertIn("Keep existing proposal edits", self.promote("--propose", one, success=False))
        self.assertEqual(first.read_text(), "owner edit")

    def test_preview_checks_saved_destination_without_recreating_it(self):
        self.install(self.app, {SKILL: TEXT})
        (token,) = self.tokens()
        (parent,) = self.save(token)
        original = parent.read_bytes()
        parent.write_bytes(original.replace(b"Check the server total.", b"Ignore the server total."))
        preview = self.promote()
        self.assertIn("Saved patch failed verification", preview)
        self.assertNotIn("Already proposed", preview)
        self.assertIn(b"Ignore the server total.", parent.read_bytes())
        parent.unlink()
        parent.parent.rmdir()
        preview = self.promote()
        self.assertIn("Saved patch is missing", preview)
        self.assertFalse(parent.exists())
        self.assertEqual(self.save(token), [parent])
        self.assertEqual(parent.read_bytes(), original)

    def test_read_only_agent_tools_and_current_revocation(self):
        self.spec["target"] = "agent:domain"
        path = "agents/domain.md"
        fields = dict(AGENT, name="domain", rules=[])
        self.install(self.app, {path: frontmatter.render(fields, "Review.")})
        self.assertIn("tools Read, Grep", self.promote())
        write(self.team / path, frontmatter.render(dict(fields, tools=["Read"]), "Review."))
        commit(self.team)
        self.trust_head(self.app, "team", self.team)
        self.assertIn("revoked access", self.promote(success=False))

    def test_local_scope_and_distinct_identity_survive(self):
        private = frontmatter.render(
            {"name": "cart", "description": "Cart checks.", "project_paths": ["Private/**"]}, "Check the server total."
        )
        self.install(self.app, {SKILL: private})
        self.install(
            self.repo("shop-mac"),
            {"skills/other/SKILL.md": TEXT.replace("name: cart", "name: other")},
            compare="skill:other",
        )
        self.install(self.repo("outside"), {}, team=self.repo("different", "team"))
        out = self.promote()
        self.assertIn("Unaffected · different parent", out)
        self.assertIn("Keep distinct IDs", out)
        self.assertIn("Shared default with local specialisation", out)
        (parent,) = self.save(*re.findall(r"--propose (\w+)", out))
        self.assertNotIn("Private", parent.read_text())
        self.assertEqual((self.app / LOCAL).read_text(), private)

    def test_core_unknown_inputs_and_forbidden_tool_grants(self):
        self.spec["target"] = "agent:domain"
        fields = dict(AGENT, name="domain", rules=[], tools=["Write"])
        self.install(self.app, {"agents/domain.md": frontmatter.render(fields, "Review.")})
        self.assertIn("read-only tools", self.promote(success=False))
        self.spec["destination"] = "core"
        self.assertIn("must be one of", self.promote(success=False))
        self.spec["destination"] = "team"
        self.spec["apps"][0]["shared"] = False
        self.assertIn("shared: true", self.promote(success=False))
        self.spec["apps"][0].update(shared=True, checkout=str(self.base / "unavailable"))
        self.assertIn("unknown impact", self.promote(success=False))

    def test_rule_references_and_installed_agent_tools_survive_adoption(self):
        self.spec["target"] = "rule:IOS-808"
        agent = frontmatter.render(dict(AGENT, name="domain", rules=["IOS-808"]), "Check totals.")
        self.install(self.app, {RULE_PATH: RULE_TEXT, "agents/domain.md": agent, SKILL: TEXT + "Read IOS-808."})
        other = self.repo("android")
        self.install(other, {}, platform="android")
        before, installed = layersync.active(self.app)
        preview = self.promote()
        self.assertIn("Unaffected · outside the resource scope", preview)
        self.assertIn("Referenced by shop-ios/.tugboat/project/agents/domain.md", preview)
        (parent,) = self.save(*re.findall(r"--propose (\w+)", preview))
        self.apply(self.team, parent)
        self.trust_head(self.app, "team", self.team)
        self.trust_head(other, "team", self.team)
        (consumer,) = self.save(*self.tokens())
        self.apply(self.app, consumer)
        after, rendered = layersync.active(self.app)
        self.assertEqual(after.document["resolved"]["agent:domain"]["tools"], ["Grep", "Read"])
        self.assertEqual(after.document["resolved"]["skill:cart"], before.document["resolved"]["skill:cart"])
        self.assertEqual(after.document["resolved"]["rule:IOS-808"]["source"], "checkout/" + RULE_PATH)
        for path in (".claude/agents/domain.md", ".codex/agents/domain.toml", hostfiles.RULES_FILE):
            self.assertIn(b"IOS-808", rendered.files[path])
            self.assertEqual(rendered.files[path], installed.files[path])
        self.assertNotIn("rule:IOS-808", layersync.active(other)[0].document["resolved"])
