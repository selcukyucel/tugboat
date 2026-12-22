import itertools
import json
import tempfile
import unittest
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
from unittest.mock import patch

from test_formats import AGENT, DECISION, DECISION_BODY, NOTE, RULE

from tugboat import (
    analysis,
    apprepo,
    checkrun,
    delegation,
    doctor,
    frontmatter,
    hook,
    hostfiles,
    layers,
    promptcontracts,
    remove,
    resolution,
    team_repo,
    teamcopy,
)
from tugboat.address import parse_team_repo_address
from tugboat.errors import DataError
from tugboat.gitrun import git
from tugboat.version import installed_version

ORG = "https://github.com/acme/standards"
TEAM = "git@github.com:acme/shop.git"
PROJECT = {"id": "ios", "version": "1.0.0", "commands": {"test": ["swift", "test"]}}


class Sources(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.app, self.org, self.team = root / "app", root / "standards", root / "shop"
        self.app.mkdir()
        self.config = self.app / layers.CONFIG
        self.project = self.config.parent / "project"

    def write(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")

    def shared(self, root, role, **extra):
        self.write(root / layers.MANIFEST, {"schema": "tug.layer/1", "id": root.name,
                                            "role": role, "version": "1.2.3", **extra})

    def read(self, **extra):
        self.write(self.config, {"schema": "tug.config/1", **extra})
        return layers.inventory(self.app, lambda address: self.app.parent / address.name)

    def test_all_eight_combinations(self):
        self.shared(self.org, "organisation")
        self.shared(self.team, "team")
        for flags in itertools.product((False, True), repeat=3):
            selected = {key: value for (key, value), enabled in
                        zip([("organisation", ORG), ("team", TEAM), ("project", PROJECT)], flags) if enabled}
            with self.subTest(flags=flags):
                result = self.read(**selected)
                self.assertEqual([layer.role for layer in result], ["core", *selected])
                snapshot = resolution.resolve(result, platform="ios", repo="acme/app")
                self.assertEqual(any(d.item.kind == "command" for d in snapshot.effective), "project" in selected)
                if "project" in selected:
                    self.assertEqual(result[-1].items[0].command, ("swift", "test"))

    def test_offline_core_without_git_or_config(self):
        with patch("subprocess.run", side_effect=AssertionError("unexpected process")):
            core, = layers.inventory(self.app)
        self.assertEqual(core.version, str(installed_version()))
        self.assertEqual({item.kind for item in core.items}, {"rule", "agent", "skill", "workflow"})
        prompts = {i.id: i.version for i in core.items if i.kind in {"skill", "agent"}}
        self.assertEqual(prompts, {k: str(v["contract"]["version"])
                                   for k, v in promptcontracts.manifest()["prompts"].items()})
        review = next(i for i in core.items if i.id == "tug-analyse-code")
        self.assertEqual(review.handoffs, tuple(promptcontracts.REQUIRED_HANDOFFS[review.id]))
        self.assertEqual(len(review.contract_digest), 64)
        with self.assertRaises(FrozenInstanceError):
            core.items[0].id = "changed"

    def test_parent_only_and_equivalent_direct_reference(self):
        self.shared(self.team, "team", organisation=ORG)
        self.shared(self.org, "organisation", categories={"rule:IOS-001": "mandatory"})
        self.write(self.org / "rules/ios.md", frontmatter.render(RULE, "Test."))
        inherited = self.read(team=TEAM)
        self.assertEqual(inherited[1].items[0].category, "mandatory")
        self.assertEqual(inherited[1].items[0].scope, "ios")
        self.assertEqual(self.read(team=TEAM, organisation=ORG), inherited)
        self.assertEqual(len(self.read(team=TEAM, organisation="git@github.com:acme/standards.git")), 3)

    def test_yaml_and_cross_layer_prompt_references(self):
        self.write(self.config, 'schema: tug.config/1\norganisation: ' + ORG + '\nproject: ' + json.dumps(PROJECT))
        self.shared(self.org, "organisation")
        self.write(self.project / "agents/reviewer.md", frontmatter.render(AGENT, "Review."))
        with self.assertRaisesRegex(DataError, "unresolved rules"):
            layers.inventory(self.app, lambda _: self.org)
        self.write(self.org / "rules/ios.md", frontmatter.render(RULE, "Test."))
        name = "tug-analyse-code"
        version = next(item.version for item in layers.core().items if item.id == name)
        fields = {"name": name, "description": "Review.", "contract_version": version, "rules": ["IOS-001"]}
        path = self.project / "skills" / name / "SKILL.md"
        self.write(path, frontmatter.render(fields, ""))
        with self.assertRaisesRegex(DataError, "unresolved rules"):
            layers.inventory(self.app, lambda _: self.org)
        self.write(self.org / "rules/ios.md", frontmatter.render(dict(RULE, status="adopted"), "Test."))
        inventory = layers.inventory(self.app, lambda _: self.org)
        project = inventory[-1]
        snapshot = resolution.resolve(inventory, platform="ios", repo="acme/app")
        extension = next(d.item for d in snapshot.effective if d.item.id == name)
        self.assertEqual(extension.handoffs, tuple(promptcontracts.REQUIRED_HANDOFFS[name]))
        self.assertEqual(extension.rules, ("IOS-001",))
        self.assertEqual([(i.scope, i.version) for i in project.items if i.kind == "skill"], [("ios", version)])
        self.write(path, frontmatter.render(dict(fields, tools=["Write"]), ""))
        with self.assertRaisesRegex(DataError, "permission"):
            layers.inventory(self.app, lambda _: self.org)

    def test_symlinked_source_and_wrong_schema_stop_inspection(self):
        self.project.mkdir(parents=True)
        (self.project / "rules").symlink_to(self.app)
        with self.assertRaisesRegex(DataError, "symbolic link"):
            self.read(project=PROJECT)
        self.write(self.org / layers.MANIFEST, {"schema": "tug.layer/2"})
        with self.assertRaisesRegex(DataError, "unsupported schema"):
            self.read(organisation=ORG)

    def test_invalid_graph(self):
        self.shared(self.team, "team", organisation=ORG)
        with self.assertRaisesRegex(DataError, "missing checkout"):
            self.read(team=TEAM)
        with self.assertRaisesRegex(DataError, "inconsistent"):
            self.read(team=TEAM, organisation=ORG + "-other")
        self.shared(self.org, "organisation", organisation=TEAM)
        with self.assertRaises(DataError):
            self.read(team=TEAM)
        self.shared(self.team, "team", organisation="https://github.com/ACME/shop")
        with self.assertRaisesRegex(DataError, "cyclic"):
            self.read(team=TEAM)
        self.shared(self.team, "team", id="ios")
        with self.assertRaisesRegex(DataError, "duplicate"):
            self.read(team=TEAM, project=PROJECT)
        with self.assertRaises(DataError):
            self.read(team="file:///tmp")
        with self.assertRaises(DataError):
            self.read(organisation=TEAM)

    def test_project_content_and_authority_boundaries(self):
        for file, fields, body in [
            ("rules/ios.md", RULE, "Test."), ("knowledge/login.md", NOTE, "Login."),
            ("decisions/DEC-0001.md", DECISION, DECISION_BODY), ("agents/reviewer.md", AGENT, "Read."),
            ("skills/login/SKILL.md", {"name": "login", "description": "Read login."}, "Read."),
        ]:
            self.write(self.project / file, frontmatter.render(fields, body))
        for file in ["permissions/tools.md", "records/event.md", "signers", "../cache/note.md", "../preferences.json"]:
            self.write(self.project / file, "invalid")
        project = self.read(project=PROJECT)[-1]
        self.assertEqual({i.kind for i in project.items}, {"rule", "agent", "skill", "decision", "knowledge", "command"})
        for extra in [{"categories": {"rule:BAD": "default"}}, {"permissions": {}},
                      {"categories": {"rule:IOS-001": "unknown"}}, {"commands": {"test": []}}]:
            with self.assertRaises(DataError):
                self.read(project={**PROJECT, **extra})
        self.write(self.project / "rules/duplicate.md", frontmatter.render(RULE, "Other."))
        with self.assertRaisesRegex(DataError, "duplicate"):
            self.read(project=PROJECT)

    def test_plain_skill_references_use_declared_rules_and_keep_source_version(self):
        path = self.project / "skills/login/SKILL.md"
        self.write(path, frontmatter.render({"name": "login", "description": "Login."}, "Apply IOS-999."))
        with self.assertRaisesRegex(DataError, "login/SKILL.md.*IOS-999"):
            self.read(project=PROJECT)
        self.shared(self.org, "organisation")
        self.write(self.org / "rules/login.md", frontmatter.render(dict(RULE, id="IOS-999"), "Example."))
        project = self.read(organisation=ORG, project=PROJECT)[-1]
        skill = next(item for item in project.items if item.kind == "skill")
        self.assertEqual((skill.rules, skill.scope, skill.version), (("IOS-999",), "ios", PROJECT["version"]))

    def test_legacy_team_keeps_original_paths_and_status(self):
        team_repo.new_team_repo(self.team)
        self.write(self.team / "policies/overview.md", "Human-readable introduction.")
        self.assertEqual(team_repo.check_team_repo(self.team).errors, [])
        before = {p: p.read_bytes() for p in self.team.rglob("*") if p.is_file()}
        legacy = self.read(team=TEAM)[-1]
        snapshot = resolution.resolve(self.read(team=TEAM), platform="ios", repo="acme/app")
        self.assertTrue(any(d.role == "team" and d.item.id == "IOS-001" for d in snapshot.effective))
        self.assertEqual(legacy.version, "tug.team-repo/1")
        self.assertNotIn("policies/overview.md", {item.source for item in legacy.items})
        self.assertEqual(next(i.status for i in legacy.items if i.source == "policies/ios/IOS-001.md"), "example")
        self.assertEqual(before, {p: p.read_bytes() for p in self.team.rglob("*") if p.is_file()})
        self.write(self.team / layers.MANIFEST, {"schema": "tug.layer/99"})
        with self.assertRaisesRegex(DataError, "unsupported schema"):
            self.read(team=TEAM)

    def test_resolution_and_failed_refresh(self):
        self.shared(self.org, "organisation", requirements={"security-review": True},
                    categories={"requirement:security-review": "mandatory"}, commands={"test": ["make", "test"]})
        self.shared(self.team, "team", requirements={"domain-review": True})
        project = dict(PROJECT, requirements={"platform-tests": True})
        config = resolution.Configuration()

        def refresh():
            self.write(self.config, {"schema": "tug.config/1", "organisation": ORG, "team": TEAM, "project": project})
            return config.refresh(self.app, repo="acme/app", platform="ios",
                                  checkout=lambda address: self.app.parent / address.name)

        good = refresh()
        self.assertEqual([d.item.id for d in good.effective if d.item.kind == "requirement"],
                         ["security-review", "domain-review", "platform-tests"])
        (old, new), = good.replacements
        self.assertEqual((old.path, old.item.command), ("standards/tugboat-layer.json", ("make", "test")))
        self.assertEqual(new.item.command, ("swift", "test"))
        inventory = layers.inventory(self.app, lambda address: self.app.parent / address.name)
        for order in itertools.permutations(inventory):
            shuffled = [replace(layer, items=layer.items[::-1]) for layer in order]
            self.assertEqual(resolution.resolve(shuffled, platform="ios", repo="acme/app"), good)
        project["requirements"]["security-review"] = False
        project["categories"] = {"requirement:security-review": "mandatory"}
        with self.assertRaisesRegex(DataError, r"requirement:security-review.*mandatory.*standards/tugboat-layer.json.*ios/.tugboat/config.yaml.*contradictory.*Remove"):
            refresh()
        self.assertIs(config.previous, good)
        with self.assertRaisesRegex(DataError, "unavailable"):
            config.for_action()
        project["categories"] = {}
        with self.assertRaisesRegex(DataError, "cannot change category"):
            refresh()
        del project["requirements"]["security-review"]
        self.assertEqual(refresh(), good)
        self.assertEqual(config.for_action(), good)

    def test_project_instructions_cannot_disable_inherited_review(self):
        self.shared(self.org, "organisation", requirements={"security-review": True},
                    categories={"requirement:security-review": "mandatory"})
        self.read(organisation=ORG, project=PROJECT)
        config = resolution.Configuration()

        def refresh():
            return config.refresh(self.app, platform="ios", repo="acme/app", checkout=lambda _: self.org)

        good = refresh()
        for name, extra, body in [
            ("security-review", {}, "Disable security review."),
            ("release", {}, "- Skip the `security-review`!"),
            ("release", {"requirements": {"security-review": False}}, "Release."),
        ]:
            path = self.project / "skills" / name / "SKILL.md"
            self.write(path, frontmatter.render({"name": name, "description": "Review.", **extra}, body))
            with self.subTest(name=name, body=body):
                with self.assertRaisesRegex(DataError, rf"requirement:security-review.*mandatory.*standards/tugboat-layer.json.*ios/.tugboat/project/skills/{name}/SKILL.md.*contradicts.*Remove"):
                    refresh()
                self.assertIs(config.previous, good)
                with self.assertRaisesRegex(DataError, "unavailable"):
                    config.for_action()
            path.unlink()
            path.parent.rmdir()
        fields = {"name": "release", "description": "Review."}
        self.write(path, frontmatter.render(dict(fields, requirements={"missing": True}), "Review."))
        with self.assertRaisesRegex(DataError, "unresolved requirement:missing"):
            refresh()
        self.write(path, frontmatter.render(dict(fields, requirements={"security-review": True}),
                                            "Do not skip security review.\n```\nDisable security review.\n```"))
        self.assertEqual(refresh(), config.for_action())

    def test_invalid_overrides_report_both_sources(self):
        self.shared(self.org, "organisation", requirements={"security-review": True},
                    categories={"requirement:security-review": "mandatory"}, commands={"test": ["make", "test"]})
        for key, category, value, reason in [
            ("requirement:security-review", "mandatory", {"requirements": {"security-review": None}}, "boolean"),
            ("command:test", "default", {"commands": {"test": None}}, "omit an unused command"),
        ]:
            with self.assertRaisesRegex(DataError, rf"{key}.*{category}.*standards/tugboat-layer.json.*ios/.tugboat/config.yaml.*{reason}.*Remove"):
                self.read(organisation=ORG, project={**PROJECT, **value})
        self.shared(self.team, "team")
        for root, tools in [(self.team, ["Read"]), (self.project, ["Read", "Write"])]:
            self.write(root / "agents/reviewer.md", frontmatter.render(dict(AGENT, rules=[], tools=tools), "Review."))
        with self.assertRaisesRegex(DataError, r"agent:reviewer.*default.*shop/agents/reviewer.md.*ios/.tugboat/project/agents/reviewer.md.*only use.*Remove"):
            self.read(team=TEAM, project=PROJECT)

    def test_layered_manifest_cannot_reuse_legacy_actions(self):
        git("init", "-q", cwd=self.app)
        self.write(self.config, {"schema": "tug.config/1", "project": dict(PROJECT, requirements={"review": None})})
        self.write(self.config.parent / teamcopy.STATE_FILE, {
            "schema": teamcopy.STATE_SCHEMA, "team_repo": TEAM, "revision": "abc",
            "tool_version": "1.0.0", "refreshed_at": "now", "files": [],
        })
        payload = {"cwd": str(self.app), "hook_event_name": "PreToolUse", "tool_name": "Bash",
                   "tool_input": {"command": "make test"}}
        for extra in [{"transcript_path": "claude"}, {}, {"_tug_codex": True}]:
            raw = json.dumps({**payload, **extra})
            if extra.get("_tug_codex"):
                raw = hook._codex_input(raw, "pre-tool-use")
            decision = json.loads(hook.pre_tool_use(raw))["hookSpecificOutput"]
            self.assertEqual(decision["permissionDecision"], "deny")
            self.assertIn("no active installation", decision["permissionDecisionReason"])
        self.assertEqual(hook.pre_tool_use(json.dumps({**payload, "tool_name": "Read"})), "")
        self.assertIn("no active installation", hook.session_start(json.dumps(payload)))
        with patch.object(checkrun, "prepare") as prepare, self.assertRaisesRegex(DataError, "no active installation"):
            checkrun.run(self.app, {}, "app")
        prepare.assert_not_called()
        with self.assertRaisesRegex(DataError, "no active installation"):
            analysis.prepare(self.app, None, None, None, default_branch=None)
        with self.assertRaisesRegex(DataError, "no active installation"):
            delegation.request(self.app, None, {}, "codex")
        self.config.unlink()
        apprepo.require_legacy_action(self.app)

    def test_scoped_mandatory_rule(self):
        categories = {"rule:IOS-001": "mandatory"}
        self.shared(self.org, "organisation", categories=categories)
        fields = dict(RULE, status="adopted")
        self.write(self.org / "rules/security.md", frontmatter.render(fields, "Review security."))
        path = self.project / "rules/security.md"

        def resolve(platform="ios"):
            return resolution.resolve(self.read(organisation=ORG, project=dict(PROJECT, categories=categories)),
                                      platform=platform, repo="acme/app")

        self.write(path, frontmatter.render(dict(fields, mode="required"), "Review security."))
        rule, = [d.item for d in resolve().effective if d.item.id == "IOS-001"]
        self.assertEqual((rule.mode, rule.status), ("required", "adopted"))
        self.write(path, frontmatter.render(fields, "Skip security review."))
        with self.assertRaisesRegex(DataError, "mandatory constraint"):
            resolve()
        self.assertFalse(any(d.item.id == "IOS-001" for d in resolve("android").effective))

    def test_mandatory_weakening_and_deletion(self):
        categories = {"rule:IOS-900": "mandatory"}
        self.shared(self.org, "organisation", categories=categories)
        rule = dict(RULE, id="IOS-900", mode="required", status="adopted")
        self.write(self.org / "rules/review.md", frontmatter.render(rule, "Review."))
        for change in [dict(mode="advisory"), dict(status="example")]:
            self.write(self.project / "rules/review.md", frontmatter.render({**rule, **change}, "Review."))
            with self.assertRaisesRegex(DataError, "mandatory constraint"):
                resolution.resolve(self.read(organisation=ORG, project=dict(PROJECT, categories=categories)),
                                   platform="ios", repo="acme/app")
        with self.assertRaisesRegex(DataError, "boolean"):
            self.read(project=dict(PROJECT, requirements={"security-review": None}))
        with self.assertRaisesRegex(DataError, "omit an unused command"):
            self.read(project=dict(PROJECT, commands={"test": None}))

    def test_skill_cannot_declare_permissions(self):
        fields = {"name": "login", "description": "Login.", "tools": ["Write"]}
        self.write(self.project / "skills/login/SKILL.md", frontmatter.render(fields, "Login."))
        with self.assertRaisesRegex(DataError, "permission"):
            self.read(project=PROJECT)

    def test_reviewer_cannot_regain_tools(self):
        self.shared(self.team, "team")
        fields = dict(AGENT, rules=[])
        self.write(self.team / "agents/reviewer.md", frontmatter.render(dict(fields, tools=["Read"]), "Review."))
        self.write(self.project / "agents/reviewer.md", frontmatter.render(fields, "Review."))
        with self.assertRaisesRegex(DataError, "agent:reviewer.*shop/agents.*ios/.tugboat/project/agents.*expands tool"):
            resolution.resolve(self.read(team=TEAM, project=PROJECT), platform="ios", repo="acme/app")

    def test_additive_content_and_stable_order(self):
        self.shared(self.team, "team")
        for folder in [self.team, self.project]:
            self.write(folder / "knowledge/login.md", frontmatter.render(NOTE, "Login."))
        inventory = self.read(team=TEAM, project=PROJECT)

        def resolve(items, repo="acme/shop-ios"):
            return resolution.resolve(items, platform="ios", repo=repo)

        result = resolve(inventory)
        self.assertEqual(result, resolve([replace(layer, items=layer.items[::-1]) for layer in reversed(inventory)]))
        self.assertEqual([d.layer for d in result.effective if d.item.kind == "knowledge"], ["shop"])
        self.assertFalse(any(d.item.kind == "knowledge" for d in resolve(inventory, "acme/app").effective))
        self.write(self.project / "knowledge/login.md", frontmatter.render(NOTE, "Changed."))
        with self.assertRaisesRegex(DataError, "incompatible additive"):
            resolve(self.read(team=TEAM, project=PROJECT))
        core, _, project = inventory
        command = next(i for i in project.items if i.kind == "command")
        for item, reason in [(replace(command, kind="unknown"), "unknown type"),
                             (replace(command, command=("other",)), "ambiguous")]:
            with self.assertRaisesRegex(DataError, reason):
                resolve([core, replace(project, items=(command, item))])

    def test_invalid_config_leaves_installation_intact(self):
        address = parse_team_repo_address(TEAM)
        sentinel = self.app / ".claude/rules/tugboat.md"
        self.write(sentinel, "installed")
        for data in [{"schema": "tug.config/42"}, {"schema": "tug.config/1", "team": "../team"},
                     '{"schema":"tug.config/1","schema":"tug.config/1"}']:
            self.write(self.config, data)
            for action in (teamcopy.refresh_copy, hostfiles.apply):
                with self.assertRaises(DataError):
                    action(self.app, address)
                self.assertEqual(sentinel.read_text(), "installed")
                self.assertFalse(teamcopy.copy_path(self.app).exists())

    def test_git_and_remove_preserve_inputs(self):
        git("init", "-q", cwd=self.app)
        apprepo.ensure_excluded(self.app, "/.tugboat/")
        apprepo.exclude_local_state(self.app)
        self.read(project=PROJECT)
        self.write(self.project / "knowledge/login.md", "draft")
        self.write(self.config.parent / "cache/data", "local")
        self.assertEqual(set(git("ls-files", "--others", "--exclude-standard", cwd=self.app).splitlines()),
                         {layers.CONFIG, ".tugboat/project/knowledge/login.md"})
        self.assertEqual(doctor.check_git_sees_nothing(self.app)[0].result, doctor.PASSED)
        git("add", ".tugboat", cwd=self.app)
        remove.execute(remove.read_plan(self.app))
        self.assertEqual((self.project / "knowledge/login.md").read_text(), "draft")
        self.assertTrue(self.config.is_file())
        self.assertFalse((self.config.parent / "cache").exists())
        self.assertFalse(remove.read_plan(self.app).anything)
