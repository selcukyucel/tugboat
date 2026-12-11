import copy
import unittest

from tugboat import formats
from tugboat.errors import DataError

PROFILE = {
    "schema": "tug.profile/1",
    "project": "shop",
    "app_repos": [
        {"github": "acme/shop-ios", "default_branch": "main", "platform": "ios"},
        {"github": "acme/shop-android", "default_branch": "release/1.x", "platform": "android"},
    ],
    "tracker": {"kind": "jira", "criteria_source": {"kind": "field", "name": "Acceptance Criteria"}},
    "ci_features": ["secret-scan"],
    "surfaces": ["claude-code", "copilot-cli"],
    "approval_mode": "teammate",
    "minimum_tool_version": "0.2.0",
    "frameworks": [],
}
ESTATE = {
    "schema": "tug.estate/1",
    "apps": [
        {
            "id": "shop-ios",
            "name": "Shop for iOS",
            "platform": "ios",
            "repo": "acme/shop-ios",
            "owner": "ios-team",
            "environments": ["dev", "production"],
            "modules": [{"id": "checkout", "owner": "@pat", "paths": ["Sources/Checkout/**"]}],
        }
    ],
}
RULE = {"id": "IOS-001", "title": "New unit tests use Swift Testing", "scope": "ios", "mode": "advisory", "status": "example"}
NOTE = {"title": "Token refresh", "owner": "@pat", "repo": "acme/shop-ios", "paths": ["Sources/Auth/**"], "last_verified": "2026-11-13"}
DECISION = {"id": "DEC-0001", "title": "Use Swift Testing", "date": "2026-11-13", "status": "accepted", "paths": []}
DECISION_BODY = "## Context\nc\n\n## Options\no\n\n## Choice\nx\n\n## Reason\nr\n"
AGENT = {"name": "reviewer", "description": "Reads and reports.", "tools": ["Read", "Grep"], "rules": ["IOS-001"]}


def changed(base, **changes):
    """A deep copy of base with top-level fields replaced. A value of ... removes the field."""
    result = copy.deepcopy(base)
    for key, value in changes.items():
        if value is ...:
            result.pop(key)
        else:
            result[key] = value
    return result


class Cases(unittest.TestCase):
    def refuse(self, validate, cases):
        for name, (data, message) in cases.items():
            with self.subTest(name=name), self.assertRaisesRegex(DataError, message):
                validate(*data) if isinstance(data, tuple) else validate(data)


class JsonFormatTests(Cases):
    def test_marker(self):
        for version in (1, 2):
            marker = {"schema": f"tug.team-repo/{version}"}
            self.assertEqual(formats.validate_marker(marker), marker)
            self.assertEqual(formats.contract_of(marker), version)
        self.refuse(
            formats.validate_marker,
            {
                "newer schema": ({"schema": "tug.team-repo/3"}, 'must have "schema": "tug.team-repo/1" or "tug.team-repo/2".*A newer tug wrote it'),
                "another file": ({"schema": "tug.profile/1"}, 'must have "schema"'),
                "extra field": ({"schema": "tug.team-repo/1", "x": 1}, "unknown fields: x"),
                "a list": ([], "must be a JSON object"),
            },
        )

    def test_profile_is_accepted_and_returned_unchanged(self):
        self.assertEqual(formats.validate_profile(copy.deepcopy(PROFILE)), PROFILE)

    def test_profile_accepts_no_repos_yet_and_no_criteria_source_yet(self):
        profile = changed(PROFILE, app_repos=[], tracker={"kind": "github-projects", "criteria_source": None}, approval_mode="owner")
        self.assertEqual(formats.validate_profile(profile)["tracker"]["criteria_source"], None)

    def test_profile_refusals(self):
        repo = PROFILE["app_repos"][0]
        self.refuse(
            formats.validate_profile,
            {
                "missing field": (changed(PROFILE, surfaces=...), "profile is missing fields: surfaces"),
                "unknown field": (changed(PROFILE, colour="blue"), "profile has unknown fields: colour"),
                "wrong schema": (changed(PROFILE, schema="tug.profile/9"), 'must have "schema": "tug.profile/1"'),
                "bad tracker": (changed(PROFILE, tracker={"kind": "trello", "criteria_source": None}), "tracker kind must be one of"),
                "no surface": (changed(PROFILE, surfaces=[]), "surfaces must have between 1 and 3 items"),
                "unknown surface": (changed(PROFILE, surfaces=["xcode"]), "surfaces item must be one of"),
                "surface twice": (changed(PROFILE, surfaces=["claude-code", "claude-code"]), "lists 'claude-code' more than once"),
                "unknown ci feature": (changed(PROFILE, ci_features=["ai-tagging"]), "ci_features item must be one of"),
                "bad approval": (changed(PROFILE, approval_mode="nobody"), "approval_mode must be one of"),
                "bad version": (changed(PROFILE, minimum_tool_version="0.2"), "minimum_tool_version must look like 1.2.3"),
                "bad framework": (changed(PROFILE, frameworks=["eu-ai-act"]), "frameworks item must be one of"),
                "repo as url": (changed(PROFILE, app_repos=[changed(repo, github="https://github.com/acme/shop")]), "written as owner/name"),
                "repo with .git": (changed(PROFILE, app_repos=[changed(repo, github="acme/shop.git")]), "written as owner/name"),
                "backend platform": (changed(PROFILE, app_repos=[changed(repo, platform="backend")]), "platform must be one of"),
                "branch with ..": (changed(PROFILE, app_repos=[changed(repo, default_branch="a..b")]), "not a valid branch name"),
                "repo twice": (changed(PROFILE, app_repos=[repo, changed(repo, github="ACME/shop-ios")]), "more than once"),
                "project not a slug": (changed(PROFILE, project="My Shop"), "project must be lowercase words"),
            },
        )

    def test_protected_paths(self):
        good = {"schema": "tug.protected-paths/1", "paths": [{"pattern": "**/*.p12", "platform": "ios", "reason": "Signing."}]}
        self.assertEqual(formats.validate_protected_paths(copy.deepcopy(good)), good)
        entry = good["paths"][0]
        self.refuse(
            formats.validate_protected_paths,
            {
                "absolute": (changed(good, paths=[changed(entry, pattern="/etc/**")]), "relative pattern"),
                "leaves the repo": (changed(good, paths=[changed(entry, pattern="../other/**")]), "relative pattern"),
                "bad double star": (changed(good, paths=[changed(entry, pattern="src/**.p12")]), r"'\*\*' only as a whole path part"),
                "no reason": (changed(good, paths=[changed(entry, reason=" ")]), "reason cannot be empty"),
                "bad platform": (changed(good, paths=[changed(entry, platform="web")]), "platform must be one of"),
                "same entry twice": (changed(good, paths=[entry, entry]), "more than once"),
            },
        )

    def test_ai_tools(self):
        good = {
            "schema": "tug.ai-tools/1",
            "agent_tools": [{"id": "claude-code", "name": "Claude Code"}],
            "models": [],
            "mcp_servers": [{"id": "github", "name": "GitHub MCP server", "note": "PRs."}],
        }
        self.assertEqual(formats.validate_ai_tools(copy.deepcopy(good)), good)
        self.refuse(
            formats.validate_ai_tools,
            {
                "missing group": (changed(good, models=...), "missing fields: models"),
                "id twice": (changed(good, agent_tools=good["agent_tools"] * 2), "more than once"),
                "unknown entry field": (changed(good, models=[{"id": "m", "name": "M", "url": "x"}]), "unknown fields: url"),
            },
        )

    def test_estate(self):
        self.assertEqual(formats.validate_estate(copy.deepcopy(ESTATE)), ESTATE)
        self.assertEqual(formats.validate_estate({"schema": "tug.estate/1", "apps": []})["apps"], [])
        app = ESTATE["apps"][0]
        module = app["modules"][0]
        self.refuse(
            formats.validate_estate,
            {
                "backend app": (changed(ESTATE, apps=[changed(app, platform="backend")]), "platform must be one of"),
                "module without paths": (changed(ESTATE, apps=[changed(app, modules=[changed(module, paths=[])])]), "paths must have between 1 and 50"),
                "module twice": (changed(ESTATE, apps=[changed(app, modules=[module, module])]), "more than once"),
                "app twice": (changed(ESTATE, apps=[app, app]), "more than once"),
                "no owner": (changed(ESTATE, apps=[changed(app, owner=...)]), "missing fields: owner"),
            },
        )


PROFILE_2 = {
    **changed(PROFILE, schema="tug.profile/2", minimum_tool_version=...),
    "minimum_versions": {"piper": "0.2.0", "tugboat": "0.53.0"},
}
PROFILE_2["frameworks"] = PROFILE_2.pop("frameworks")  # the field order of a written profile


class ContractTwoFormatTests(Cases):
    def test_a_version_2_profile_holds_what_piper_needs(self):
        repo = {"github": "acme/shop-api", "default_branch": "main", "platform": "general"}
        profile = changed(PROFILE_2, app_repos=[*PROFILE["app_repos"], repo], tracker={"kind": "none", "criteria_source": None}, surfaces=["claude-code", "codex"])
        self.assertEqual(formats.validate_profile(copy.deepcopy(profile)), profile)
        self.assertEqual(list(formats.validate_profile(profile)), list(profile))

    def test_each_tool_has_its_own_minimum(self):
        self.assertEqual(formats.minimum_tugboat(formats.validate_profile(PROFILE)), "0.2.0")
        self.assertEqual(formats.minimum_tugboat(formats.validate_profile(PROFILE_2)), "0.53.0")
        self.assertIsNone(formats.minimum_tugboat(formats.validate_profile(changed(PROFILE_2, minimum_versions={"piper": "0.2.0"}))))
        self.assertIsNone(formats.minimum_tugboat(formats.validate_profile(changed(PROFILE_2, minimum_versions={}))))

    def test_version_2_values_are_refused_in_a_version_1_profile_and_the_other_way_round(self):
        repo = PROFILE["app_repos"][0]
        self.refuse(
            formats.validate_profile,
            {
                "general in 1": (changed(PROFILE, app_repos=[changed(repo, platform="general")]), "platform must be one of"),
                "codex in 1": (changed(PROFILE, surfaces=["codex"]), "surfaces item must be one of"),
                "no tracker in 1": (changed(PROFILE, tracker={"kind": "none", "criteria_source": None}), "tracker kind must be one of"),
                "minimum_versions in 1": ({**PROFILE, "minimum_versions": {}}, "unknown fields: minimum_versions"),
                "minimum_tool_version in 2": ({**PROFILE_2, "minimum_tool_version": "0.2.0"}, "unknown fields: minimum_tool_version"),
                "unknown tool": (changed(PROFILE_2, minimum_versions={"cursor": "1.0.0"}), "unknown fields: cursor"),
                "a version that is no release": (changed(PROFILE_2, minimum_versions={"piper": "0.1.0.dev0"}), "piper must look like 1.2.3"),
                "a criteria source with no tracker": (changed(PROFILE_2, tracker={"kind": "none", "criteria_source": {"kind": "field", "name": "AC"}}), "must be null when the tracker is none"),
                "a newer profile": (changed(PROFILE_2, schema="tug.profile/3"), "A newer tug wrote it"),
            },
        )

    def test_protected_paths_and_the_estate_map_take_general_from_version_2(self):
        paths = {"schema": "tug.protected-paths/2", "paths": [{"pattern": "deploy/**", "platform": "general", "reason": "Deploys."}]}
        self.assertEqual(formats.validate_protected_paths(copy.deepcopy(paths)), paths)
        estate = changed(ESTATE, schema="tug.estate/2", apps=[changed(ESTATE["apps"][0], platform="general")])
        self.assertEqual(formats.validate_estate(copy.deepcopy(estate)), estate)
        self.refuse(formats.validate_protected_paths, {"general in 1": (changed(paths, schema="tug.protected-paths/1"), "platform must be one of")})
        self.refuse(formats.validate_estate, {"general in 1": (changed(estate, schema="tug.estate/1"), "platform must be one of")})

    def test_general_rules_need_contract_version_2(self):
        rule = {"id": "GEN-001", "title": "Log no request bodies", "scope": "general", "mode": "required", "status": "adopted"}
        self.assertEqual(formats.validate_rule(dict(rule), "Never log a request body.", contract=2)["scope"], "general")
        self.refuse(lambda fields, body: formats.validate_rule(fields, body, contract=1), {"general in 1": ((dict(rule), "x"), "scope must be one of")})
        self.assertEqual(formats.rule_ids_named("Applies GEN-001 and IOS-002."), ["GEN-001", "IOS-002"])
        self.assertEqual(formats.platforms_of_rules(["GEN-001", "COM-001"]), frozenset({"general"}))


class MarkdownFormatTests(Cases):
    def test_a_feature_flag_rule_names_sensitive_paths_in_either_mode(self):
        body = '## Feature flag paths\n\n["Sources/Payments/**"]'
        for mode in ("advisory", "required"):
            self.assertEqual(formats.validate_rule(changed(RULE, mode=mode), body)["feature_flag_paths"], ["Sources/Payments/**"])
        self.refuse(formats.validate_rule, {"outside repo": ((RULE, body.replace("Sources/Payments/**", "../Outside")), "relative pattern")})

    def test_a_rule_can_list_paths_that_the_ci_guardrail_forbids_adding(self):
        body = '## Forbidden added paths\n\n["**/src/**/*.java"]'
        parsed = formats.validate_rule(changed(RULE, mode="required"), body)
        self.assertEqual(parsed["forbidden_added_paths"], ["**/src/**/*.java"])
        self.assertEqual(formats.validate_rule(RULE, f"```markdown\n{body}\n```")["forbidden_added_paths"], [])
        self.refuse(
            formats.validate_rule,
            {
                "outside repo": ((RULE, body.replace("**/src/**/*.java", "../outside")), "relative pattern"),
                "duplicate section": ((RULE, f"{body}\n\n{body}"), "may appear only once"),
            },
        )

    def test_a_change_size_limit_is_optional_positive_and_advisory(self):
        body = "Keep changes small.\n\n## Change-size limit\n\n500\n\n## Why\n\nReview is easier."
        for contract in (1, 2):
            self.assertEqual(formats.validate_rule(dict(RULE), body, contract=contract)["change_size_limit"], 500)
        for fence in ("```", "~~~"):
            example = f"## Example\n\n{fence}markdown\n## Change-size limit\n\n1\n{fence}"
            self.assertIsNone(formats.validate_rule(dict(RULE), example)["change_size_limit"])
            self.assertEqual(formats.validate_rule(dict(RULE), f"{example}\n\n{body}")["change_size_limit"], 500)
        self.refuse(
            formats.validate_rule,
            {
                "zero": ((dict(RULE), body.replace("500", "0")), "with a whole number"),
                "no limit": ((dict(RULE), "## Change-size limit"), "with a whole number"),
                "duplicate": ((dict(RULE), body + "\n\n## Change-size limit\n\n200"), "must have one"),
                "required": ((changed(RULE, mode="required"), body), "must be advisory"),
            },
        )

    def test_rule(self):
        rule = formats.validate_rule(dict(RULE), "\nUse Swift Testing.\n")
        self.assertEqual((rule["id"], rule["mode"], rule["text"]), ("IOS-001", "advisory", "Use Swift Testing."))
        self.refuse(
            formats.validate_rule,
            {
                "bad id": ((changed(RULE, id="ios-1"), "x"), "must look like COM-001"),
                "id and scope differ": ((changed(RULE, scope="android"), "x"), "does not match scope 'android'"),
                "backend scope": ((changed(RULE, scope="backend"), "x"), "scope must be one of"),
                "bad mode": ((changed(RULE, mode="blocking"), "x"), "mode must be one of"),
                "bad status": ((changed(RULE, status="draft"), "x"), "status must be one of"),
                "no text": ((dict(RULE), "  \n"), "rule has no text under its header"),
                "extra field": ((changed(RULE, severity="high"), "x"), "unknown fields: severity"),
            },
        )

    def test_note(self):
        note = formats.validate_note(dict(NOTE), "Tokens refresh on 401.")
        self.assertEqual(note["paths"], ["Sources/Auth/**"])
        self.refuse(
            formats.validate_note,
            {
                "no owner": ((changed(NOTE, owner=...), "x"), "note is missing fields: owner"),
                "no paths": ((changed(NOTE, paths=[]), "x"), "note paths must have between 1 and 50"),
                "paths as text": ((changed(NOTE, paths="Sources/**"), "x"), "note paths must be a list"),
                "bad date": ((changed(NOTE, last_verified="13/11/2026"), "x"), "must be a date like"),
                "impossible date": ((changed(NOTE, last_verified="2026-02-30"), "x"), "is not a real date"),
                "bad repo": ((changed(NOTE, repo="shop-ios"), "x"), "written as owner/name"),
                "no text": ((dict(NOTE), ""), "note has no text"),
            },
        )

    def test_decision(self):
        decision = formats.validate_decision(dict(DECISION), DECISION_BODY)
        self.assertEqual((decision["id"], decision["status"]), ("DEC-0001", "accepted"))
        self.refuse(
            formats.validate_decision,
            {
                "bad id": ((changed(DECISION, id="DEC-1"), DECISION_BODY), "must look like DEC-0001"),
                "bad status": ((changed(DECISION, status="done"), DECISION_BODY), "status must be one of"),
                "missing sections": ((dict(DECISION), "## Context\nc\n\n## Choice\nx\n"), "missing sections: ## Options, ## Reason"),
            },
        )

    def test_agent(self):
        agent = formats.validate_agent(dict(AGENT), "You review changes.")
        self.assertEqual(agent["tools"], ["Read", "Grep"])
        self.refuse(
            formats.validate_agent,
            {
                "no tools": ((changed(AGENT, tools=[]), "x"), "tools must have between 1 and 50"),
                "bad tool name": ((changed(AGENT, tools=["rm -rf /"]), "x"), "is not a valid tool name"),
                "bad rule id": ((changed(AGENT, rules=["rule-1"]), "x"), "must look like COM-001"),
                "name not a slug": ((changed(AGENT, name="The Reviewer"), "x"), "name must be lowercase words"),
                "no instructions": ((dict(AGENT), "\n"), "agent definition has no text"),
            },
        )

    def test_skill_header_allows_fields_the_agent_tools_add(self):
        skill = formats.validate_skill_header({"name": "new-screen", "description": "Use for a new screen.", "allowed-tools": "Read"})
        self.assertEqual(skill, {"name": "new-screen", "description": "Use for a new screen."})
        with self.assertRaisesRegex(DataError, "skill is missing fields: description"):
            formats.validate_skill_header({"name": "new-screen"})


if __name__ == "__main__":
    unittest.main()
