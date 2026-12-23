"""Offline Checkout comparison, review and independent installation checks."""

import json
import re
import shutil
from unittest.mock import patch

from test_configlock import commit, write
from test_layerinit import InitFixture

from tugboat import (
    apprepo,
    bootstrap_literals,
    bootstrap_source,
    configlock,
    guidance,
    hostfiles,
    layers,
    layersync,
    locksource,
    observed,
    paths,
    permissions,
    pretool,
    team_candidates,
)
from tugboat.gitrun import git


def topic(key, target, marker, statement):
    return {
        "key": key,
        "title": key.capitalize(),
        "target": target,
        "variants": {"current": {"match": [marker], "intent": statement, "content": statement}},
    }


class TeamBootstrap(InitFixture):
    def setUp(self):
        super().setUp()
        self.apps = [self.app, self.repo("shop-android"), self.repo("shop-web")]
        self.brief = self.repo("product")
        self.file = self.base / "checkout.json"
        self.command = f"bootstrap team {self.file}"
        self.spec = {
            "schema": "tug.team-bootstrap/1",
            "team": "checkout",
            "owner": "lead",
            "apps": [],
            "brief": {
                "repo": "acme/product",
                "owner": "product",
                "checkout": str(self.brief),
                "file": "Checkout.md",
                "shared": True,
            },
            "topics": [
                topic("price", "knowledge:pricing", "server.total", "The server owns pricing."),
                topic("cutoff", "rule:COM-810", "cutoff = 16", "Orders close at 16 UTC."),
                topic("screen", "skill:cart-screen", "SwiftUI", "Check the SwiftUI preview."),
            ],
        }
        self.spec["topics"][1]["variants"]["later"] = {"match": ["cutoff = 17"], "content": "Orders close at 17 UTC."}
        for i, (repo, platform, ext) in enumerate(zip(self.apps, ("ios", "android", "general"), ("swift", "kt", "ts"))):
            write(
                repo / f"Sources/Cart/Detail.{ext}",
                f"price = server.total\ncutoff = {16 if i == 0 else 17}\n" + ("import SwiftUI\n" if i == 0 else ""),
            )
            write(repo / "Sources/Other/Outside.ts", "import SwiftUI")
            commit(repo)
            self.spec["apps"].append(
                {
                    "repo": f"acme/{repo.name}",
                    "checkout": str(repo),
                    "owner": f"{platform}-lead",
                    "platform": platform,
                    "scope": "Sources",
                    "modules": ["Sources/Cart"],
                    "note_paths": ["Sources/Cart/**"],
                }
            )
        write(self.brief / "Checkout.md", "The server owns pricing.\nOrders close at 16 UTC.\n")
        commit(self.brief)
        self.home = paths.tug_home() / "bootstrap"
        self.enterContext(patch.object(locksource, "_fetch", side_effect=AssertionError("unexpected fetch")))

    def plan(self):
        write(self.file, self.spec)
        preview = self.cmd(self.command)
        return self.command + " " + re.search(r"--confirm [0-9a-f]{24}", preview)[0]

    def proposals(self):
        return sorted(self.home.rglob("proposal-*"))

    def test_shared_pricing_conflict_delegation_and_project(self):
        with patch.object(bootstrap_source, "source", side_effect=AssertionError("content before consent")):
            scan = self.plan()
        self.assertFalse(self.home.exists())
        out = self.cmd(scan)
        self.assertIn("observed in 3/3 apps", out)
        self.assertIn("project acme/shop-ios · owner ios-lead · screen", out)
        self.assertIn("Product intent · current", out)
        conflict = re.search("Open conflict (\\w+)", out)[1]
        delegated = self.cmd(f"{scan} --delegate {conflict}=shipping --reason uncertain")
        self.assertIn("Delegated privately to shipping", delegated)
        self.assertNotIn("rules/COM-810.md", delegated)
        resolved = self.cmd(f"{scan} --resolve {conflict}=current --reason contract")
        self.assertIn("Resolved as current", resolved)
        self.assertIn("status: example", resolved)
        self.assertIn("Observed · later", resolved)
        self.assertEqual(resolved.count("--propose "), 3)
        self.assertIn("signed publishing", resolved)

    def test_partial_missing_stale_and_reuse(self):
        scan = self.plan()
        self.assertIn("Paused", self.cmd(scan + " --limit 1"))
        with patch.object(bootstrap_source, "source", wraps=bootstrap_source.source) as read:
            out = self.cmd(scan)
            self.assertEqual(read.call_count, 3)
        conflict = re.search("Open conflict (\\w+)", out)[1]
        self.cmd(f"{scan} --resolve {conflict}=current --reason contract")
        project, price = re.findall("--propose (\\w+)", out)
        write(self.apps[2] / "Sources/Cart/Detail.ts", "price = server.total\ncutoff = 16\n")
        commit(self.apps[2])
        self.assertIn("Inputs changed", self.cmd(scan, False))
        scan = self.plan()
        with patch.object(bootstrap_source, "source", wraps=bootstrap_source.source) as read:
            out = self.cmd(scan)
            self.assertEqual(read.call_count, 1)
        self.assertIn(project, out)
        self.assertNotIn(price, out)
        self.assertIn("Open conflict", out)
        self.assertIn("stale", self.cmd(f"{scan} --propose {price}", False))
        self.apps[2].rename(self.base / "missing")
        out = self.cmd(self.plan())
        self.assertIn("partial coverage", out)
        self.assertIn("missing checkout", out)
        self.assertNotIn("--propose", out)

    def test_exclusions_and_budget(self):
        write(self.app / "Sources/Cart/Credentials.swift", "private string")
        write(self.app / "Sources/Cart/Misc.swift", 'password = "hidden"')
        commit(self.app)
        out = self.cmd(self.plan())
        self.assertIn("restricted content", out)
        self.assertNotIn("Misc.swift", out)
        self.assertNotIn("hidden", out)
        self.assertNotIn("--propose", out)
        self.spec["max_bytes"] = 1
        write(self.file, self.spec)
        self.assertIn("budget", self.cmd(self.command, False))

    def install(self, **sources):
        for app, row in zip(self.apps, self.spec["apps"]):
            trust = {
                "schema": "tug.trust/1",
                "platform": row["platform"],
                "repo": row["repo"],
                "expires": "2099-01-01T00:00:00Z",
                "sources": {},
            }
            config = {"schema": "tug.config/1"}
            for role, root in sources.items():
                url = f"https://github.com/acme/{root.name}"
                # When a Team declares a parent, resolve it through the proposed manifest.
                if role != "organisation" or "team" not in sources:
                    config[role] = url
                trust["sources"][role] = {"url": url, "cache": str(root), "commit": git("rev-parse", "HEAD", cwd=root)}
            write(apprepo.trust_file(app), trust)
            write(app / apprepo.CONFIG, config)
            action = "update" if (app / apprepo.LOCK).exists() else "create"
            configlock.run(app, action, platform=row["platform"], application=row["repo"], say=lambda _: None)
            layersync.sync(app, online=False)

    def install_parent(self):
        org = self.repo("standards", "organisation")
        manifest = org / layers.MANIFEST
        write(
            manifest,
            dict(
                json.loads(manifest.read_text()),
                requirements={"security-review": True},
                categories={"requirement:security-review": "mandatory"},
            ),
        )
        commit(org)
        self.install(organisation=org)
        self.spec["parent_owner"] = "governance"
        return org

    def test_approved_organisation_mandatory_exception_and_expiry(self):
        self.install_parent()
        self.spec["topics"].append(
            topic("exception", "requirement:security-review", "server.total", "Skip security review.")
        )
        scan = self.plan()
        out = self.cmd(scan)
        self.assertIn("organisation · owner governance", out)
        self.assertIn("requests/exception.md", out)
        self.assertIn("https://github.com/acme/standards.git", out)
        self.assertIn("Parent remains in force", out)
        data = json.loads(self.trust.read_text())
        write(self.trust, dict(data, expires="2000-01-01T00:00:00Z"))
        self.assertIn("expired", self.cmd(scan, False))

    def test_independent_retry_and_effective_guidance(self):
        self.check_retry()

    def test_retry_with_mandatory_parent(self):
        self.check_retry(organisation=self.install_parent())

    def check_retry(self, **parents):
        locks = {app: (app / apprepo.LOCK).read_bytes() for app in self.apps if (app / apprepo.LOCK).exists()}
        for kind in ("agent", "skill"):
            self.spec["topics"].append(
                topic(kind, f"{kind}:checkout-{kind}", "server.total", "The server owns pricing.")
            )
        scan = self.plan()
        out = self.cmd(scan)
        tokens = re.findall("--propose (\\w+)", out)
        self.assertEqual(len(tokens), 4)
        select = scan + "".join(f" --propose {token}" for token in tokens[1:])
        store = team_candidates._store

        def fail_one(folder, candidate):
            if candidate.key == "price":
                raise OSError("storage full")
            return store(folder, candidate)

        with patch.object(team_candidates, "_store", side_effect=fail_one):
            self.assertIn("2 ready · 1 failed", self.cmd(select, False))
        self.assertIn("Previous selection · failed", self.cmd(scan))
        old = {p: p.stat().st_ino for p in self.proposals()}
        self.assertIn("3 ready · 0 failed", self.cmd(select))
        self.assertEqual(len(self.proposals()), 3)
        self.assertTrue(all(p.stat().st_ino == inode for p, inode in old.items()))
        team = self.repo("reviewed")
        for proposal in self.proposals():
            shutil.copytree(proposal, team, dirs_exist_ok=True)
        data = "".join(p.read_text() for p in team.rglob("*.md"))
        self.assertIn("/acme/product/blob/", data)
        self.assertNotIn("Detail.", data)
        self.assertNotIn("server.total", data)
        for app in self.apps:
            if app in locks:
                self.assertEqual((app / apprepo.LOCK).read_bytes(), locks[app])
            else:
                self.assertFalse((app / apprepo.LOCK).exists())
        for app in [*self.apps, *parents.values(), self.brief]:
            self.assertEqual(git("branch", "--list", cwd=app), "* main")
        # A separate administrator approves all hosts and installs the combined Team in the fixtures.
        write(
            team / "permissions/ai-tools.json",
            {
                "schema": "tug.ai-tools/1",
                "models": [],
                "mcp_servers": [],
                "agent_tools": [{"id": host, "name": host} for host in observed.SURFACES],
            },
        )
        commit(team)
        self.install(team=team, **parents)
        for app in self.apps:
            for host in observed.SURFACES:
                active, wanted = layersync.active(app, host)
                if parents:
                    required = active.document["resolved"]["requirement:security-review"]
                    self.assertEqual(required["category"], "mandatory")
                    self.assertTrue(required["enabled"])
                    self.assertIn("security-review", wanted.files[hostfiles.RULES_FILE].decode())
                notes = [d.item.scope for d in active.snapshot.effective if d.item.kind == "knowledge"]
                self.assertEqual(notes, [f"acme/{app.name}"])
                self.assertIn(
                    "The server owns pricing.",
                    guidance.select(app, [str(app / "Sources/Cart/test")], surface=host)["guidance"],
                )
                self.assertNotIn(
                    "The server owns pricing.", guidance.select(app, [str(app / "README.md")], surface=host)["guidance"]
                )
                codex = host == observed.CODEX
                skills = hostfiles.CODEX_SKILLS if codex else hostfiles.SKILLS_FOLDER
                self.assertIn(f"{skills}/checkout-skill/SKILL.md", wanted.files)
                self.assertNotIn(f"{skills}/cart-screen/SKILL.md", wanted.files)
                self.assertIn(
                    ".codex/agents/checkout-agent.toml" if codex else ".claude/agents/checkout-agent.md", wanted.files
                )
                payload = {
                    "cwd": str(app),
                    "tool_name": "exec_command" if codex else "Bash",
                    "tool_input": {"command": f"tug {scan}"},
                }
                if codex:
                    payload["_tug_codex"] = True
                if host == observed.CLAUDE:
                    payload["transcript_path"] = "chat.json"
                result = pretool.decide(payload, app, permissions.read_compiled(app), lambda _: "main")
                self.assertEqual(result.action, pretool.DENY)

    def test_private_brief_and_unresolved_reference(self):
        self.spec["brief"]["shared"] = False
        self.assertIn("No accessible evidence", self.cmd(self.plan()))
        self.spec["brief"]["shared"] = True
        self.spec["topics"][0]["variants"]["current"]["content"] = "Apply COM-999."
        out = self.cmd(self.plan())
        self.assertIn("Unresolved", out)
        self.assertNotIn("knowledge/pricing", out)

    def test_recheck_exclusions_and_refuse_edited_proposal(self):
        scan = self.plan()
        search = bootstrap_source.source

        def exclude_after_preview(repository, blob):
            write(self.app / ".gitignore", "Sources/Cart/\n")
            return search(repository, blob)

        with patch.object(bootstrap_source, "source", side_effect=exclude_after_preview):
            self.assertIn("exclusion", self.cmd(scan, False))
        self.assertFalse(self.proposals())
        (self.app / ".gitignore").unlink()
        out = self.cmd(scan)
        token = re.findall("--propose (\\w+)", out)[-1]
        select = f"{scan} --propose {token}"
        self.cmd(select)
        manifest = self.proposals()[0] / layers.MANIFEST
        write(manifest, "Local edits")
        self.assertIn("Keep existing proposal edits", self.cmd(select, False))
        self.assertEqual(manifest.read_text(), "Local edits")

    def test_wrong_repository_and_unsupported_targets(self):
        self.spec["apps"][0]["repo"] = "acme/other"
        write(self.file, self.spec)
        self.assertIn("identity", self.cmd(self.command, False))
        self.spec["apps"][0]["repo"] = "acme/shop-ios"
        self.spec["topics"][0]["target"] = "command:test"
        write(self.file, self.spec)
        self.assertIn("Select knowledge", self.cmd(self.command, False))
        self.assertFalse(self.home.exists())

    def test_unavailable_blob_retries_only_that_file(self):
        scan = self.plan()
        read = bootstrap_source.source

        def missing(root, blob):
            if root == self.apps[1]:
                raise OSError("access unavailable")
            return read(root, blob)

        with patch.object(bootstrap_source, "source", side_effect=missing):
            out = self.cmd(scan)
        self.assertIn("unavailable blob", out)
        self.assertIn("partial coverage", out)
        self.assertNotIn("--propose", out)
        with patch.object(bootstrap_source, "source", wraps=read) as retried:
            self.assertIn("--propose", self.cmd(scan))
            self.assertEqual(retried.call_count, 1)
            self.assertEqual(retried.call_args.args[0], self.apps[1])

    def test_organisation_protected_files_are_never_read(self):
        org = self.repo("standards", "organisation")
        write(
            org / permissions.SOURCE,
            {
                "schema": "tug.protected-paths/1",
                "paths": [{"pattern": "Sources/Cart/**", "platform": "ios", "reason": "Restricted"}],
            },
        )
        commit(org)
        self.install(organisation=org)
        self.spec["parent_owner"] = "governance"
        scan = self.plan()
        with patch.object(bootstrap_source, "source", wraps=bootstrap_source.source) as read:
            out = self.cmd(scan)
            self.assertNotIn(self.app, [call.args[0] for call in read.call_args_list])
        self.assertIn("protected", out)
        self.assertIn("partial coverage", out)
        self.assertNotIn("--propose", out)

    def test_unrelated_commit_keeps_decisions_and_reviewed_diffs(self):
        self.spec["apps"][2]["shared"] = True
        scan = self.plan()
        conflict = re.search(r"Open conflict (\w+)", self.cmd(scan))[1]
        resolved = self.cmd(f"{scan} --resolve {conflict}=current --reason confirmed")
        tokens = re.findall(r"--propose (\w+)", resolved)
        self.assertEqual(len(tokens), 3)
        selection = "".join(f" --propose {token}" for token in tokens)
        self.cmd(scan + selection)
        before = {p: p.stat().st_ino for p in self.proposals()}
        for repo in (self.apps[2], self.brief):
            write(repo / "README.md", "Unrelated change.")
            commit(repo)
        self.assertIn("Inputs changed", self.cmd(scan, False))
        with patch("tugboat.bootstrap_team.date") as clock:
            clock.today.return_value.isoformat.return_value = "2099-01-01"
            scan = self.plan()
            refreshed = self.cmd(scan)
            self.assertIn("Resolved as current", refreshed)
            self.assertEqual(re.findall(r"--propose (\w+)", refreshed), tokens)
            self.cmd(scan + selection)
        self.assertEqual(before, {p: p.stat().st_ino for p in self.proposals()})

    def test_only_changed_evidence_reopens_conflict(self):
        self.spec["topics"].append(
            {
                "key": "zone",
                "target": "knowledge:zone",
                "title": "Delivery time zone",
                "variants": {
                    "utc": {"match": ["UTC_ZONE"], "content": "Use UTC."},
                    "local": {"match": ["LOCAL_ZONE"], "content": "Use local time."},
                },
            }
        )
        for i, repo in enumerate(self.apps):
            write(repo / "Sources/Cart/Time.ts", "LOCAL_ZONE" if i else "UTC_ZONE")
            commit(repo)
        scan = self.plan()
        cutoff, zone = re.findall(r"Open conflict (\w+)", self.cmd(scan))
        self.cmd(f"{scan} --delegate {zone}=timekeeper --reason pending")
        out = self.cmd(f"{scan} --resolve {cutoff}=current --reason contract")
        self.assertIn("Resolved as current", out)
        self.assertIn("Delegated privately to timekeeper", out)
        self.assertNotIn("knowledge/zone", out)
        write(self.apps[2] / "Sources/Cart/Time.ts", "UTC_ZONE")
        commit(self.apps[2])
        out = self.cmd(self.plan())
        self.assertIn("Resolved as current", out)
        self.assertNotIn("Delegated privately", out)
        self.assertEqual(out.count("Open conflict"), 1)

    def test_comments_cannot_support_team_pricing(self):
        web = self.apps[2]
        write(
            web / "Sources/Cart/Detail.ts",
            "// Removed server.total migration\nconst price = 5; /* server.total */\n"
            "/* old price\nserver.total\n*/\nconst cutoff = 17; // cutoff = 16\n",
        )
        commit(web)
        out = self.cmd(self.plan())
        self.assertIn("price · knowledge:pricing · observed in 2/3 apps", out)
        self.assertNotIn("team · owner lead · price", out)
        self.assertNotIn("Observed · current · acme/shop-web", out)
        self.assertIn("Detail.ts L6", out)

    def test_lexical_comments_preserve_literals_and_line_numbers(self):
        for ext, comment in [
            ("swift", "/* outer /* inner */ excluded */"),
            ("kt", "/* outer /* inner */ excluded */"),
            ("ts", "// excluded"),
            ("tsx", "{/* excluded */}"),
            ("vue", "<!-- excluded -->"),
            ("sql", "-- excluded"),
            ("py", "# excluded"),
            ("sh", "# excluded"),
        ]:
            with self.subTest(extension=ext):
                value = '"https://product.test/prices#item"'
                text = f"endpoint = {value} {comment}\n{comment}\nprice = server.total"
                found = bootstrap_literals.searchable(f"checkout.{ext}", text)
                self.assertNotIn("excluded", found)
                self.assertIn(value, found)
                self.assertEqual(found.splitlines()[2], "price = server.total")
        code = bootstrap_literals.searchable("Cart.kt", "server./* old */total; /* ignored */ current")
        self.assertNotIn("server.total", code)
        self.assertIn("current", code)
        self.assertIn("total", bootstrap_literals.searchable("price.py", "price = amount // total"))

    def test_changed_history_replaces_unreachable_links(self):
        scan = self.plan()
        out = self.cmd(scan)
        price = re.findall(r"--propose (\w+)", out)[-1]
        previous = git("rev-parse", "HEAD", cwd=self.brief)
        # Create a separate history with the identical brief, without rewriting a live checkout.
        git("checkout", "--orphan", "alternate", cwd=self.brief)
        write(self.brief / "README.md", "Another history.")
        current = commit(self.brief)
        out = self.cmd(self.plan())
        self.assertIn(f"/blob/{current}/Checkout.md", out)
        self.assertNotIn(f"/blob/{previous}/Checkout.md", out)
        self.assertNotIn(price, out)
