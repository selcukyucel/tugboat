"""Organisation assessment, authority, proposals and adoption. Local Git remotes and a stand-in gh, no network."""

import hashlib
import json
import os
import re
import stat
from pathlib import Path
from unittest.mock import patch

from test_configlock import commit, write
from test_layerinit import InitFixture

from tugboat import apprepo, layers, pretool, teamcopy
from tugboat.gitrun import git

QUOTE = "Record consent before analytics."
CONSENT = "Record consent before any analytics call."
LOGGING = "Use the structured logger."
MERGED_URL = "https://github.com/acme/standards/pull/7"


def rule(key, area, identifier, variants, **more):
    return dict(key=key, title=key.replace("-", " ").capitalize(), area=area, target=f"rule:{identifier}",
                variants={name: {"match": [match], "content": text} for name, (match, text) in variants.items()}, **more)


class OrganisationBootstrap(InitFixture):
    def setUp(self):
        super().setUp()
        self.org = self.repo("standards")
        self.remote = self.base / "standards.git"
        git("init", "-q", "--bare", "-b", "main", str(self.remote), cwd=self.base)
        git("config", f"url.{self.remote}.insteadOf", "https://github.com/acme/standards", cwd=self.org)
        for key, value in (("user.name", "Lead"), ("user.email", "lead@example.invalid")):
            git("config", key, value, cwd=self.org)
        write(self.org / layers.MANIFEST, {"schema": "tug.layer/1", "id": "acme", "role": "organisation",
                                           "version": "1.0.0"})
        self.publish()

        self.android, self.web, self.legal = self.repo("shop-android"), self.repo("pay-web"), self.repo("legal")
        for repo, extension, approvals in ((self.app, "swift", 1), (self.android, "kt", 2), (self.web, "ts", 1)):
            write(repo / f"Sources/App.{extension}",
                  f"log = Logger()\nrecordConsent()\nrequired_approvals = {approvals}\n")
            commit(repo)
        write(self.legal / "policies/privacy.md", f"# Privacy\n\n{QUOTE}\n")
        self.legal_remote = self.base / "legal.git"
        git("init", "-q", "--bare", "-b", "main", str(self.legal_remote), cwd=self.base)
        git("config", f"url.{self.legal_remote}.insteadOf", "https://github.com/acme/legal", cwd=self.legal)
        self.publish_legal()

        self.file = self.base / "organisation.json"
        self.spec = {
            "schema": "tug.organisation-bootstrap/1", "organisation": "acme", "owner": "lead",
            "target": str(self.org),
            "apps": [
                self.source(self.app, "ios", "shop", shared=True),
                self.source(self.android, "android", "shop-droid"),
                self.source(self.web, "general", "payments"),
            ],
            "documents": [{"key": "privacy", "repo": "acme/legal", "checkout": str(self.legal),
                           "file": "policies/privacy.md", "owner": "privacy-office"}],
            "areas": {"privacy": "privacy-office", "technology": "platform-lead", "review": "eng-lead"},
            "proposers": ["lead"],
            "topics": [
                rule("logging", "technology", "COM-001", {"structured": ("Logger()", LOGGING)}),
                rule("review", "review", "COM-002", {
                    "one": ("required_approvals = 1", "One approval."),
                    "two": ("required_approvals = 2", "Two approvals.")}),
                rule("consent", "privacy", "COM-003", {"consent": ("recordConsent()", CONSENT)},
                     enforcement="required",
                     decision={"document": "privacy", "quote": QUOTE, "variant": "consent", "inheritance": "mandatory"}),
            ],
        }
        self.gh = self.base / "gh"
        self.gh.write_text(
            "#!/bin/sh\n"
            f'here="{self.base}"\n'
            'printf "%s\\n" "$@" >> "$here/gh-args"\n'
            'case "$1 $2" in\n'
            '  "api user") cat "$here/gh-login" ;;\n'
            f'  "pr create") echo "{MERGED_URL}" ;;\n'
            '  "pr view") cat "$here/gh-view" ;;\n'
            "esac\n")
        self.gh.chmod(self.gh.stat().st_mode | stat.S_IXUSR)
        self.login("lead")
        self.view("OPEN")
        self.enterContext(patch.dict(os.environ, TUG_GH=str(self.gh)))

    # ------------------------------------------------------------ helpers

    def source(self, repo, platform, team, **more):
        return dict(repo=f"acme/{repo.name}", checkout=str(repo), owner=f"{team}-lead", platform=platform, team=team,
                    **more)

    def publish_legal(self):
        commit(self.legal)
        git("push", "-q", "origin", "HEAD:main", cwd=self.legal)

    def publish(self):
        commit(self.org)
        git("push", "-q", "origin", "HEAD:main", cwd=self.org)
        return git("rev-parse", "HEAD", cwd=self.org)

    def agree(self, **areas):
        """The authority as its owners merged it, so that it is on main."""
        private = "sha256:" + hashlib.sha256(b"acme/legal:policies/privacy.md").hexdigest()
        areas = areas or {"privacy": {"owner": "privacy-office", "documents": [private]},
                          "technology": {"owner": "platform-lead", "documents": []},
                          "review": {"owner": "eng-lead", "documents": []}}
        write(self.org / "organisation-authority.json",
              {"schema": "tug.organisation-authority/1", "proposers": ["lead"], "areas": areas})
        return self.publish()

    def login(self, name):
        (self.base / "gh-login").write_text(name + "\n")

    def view(self, state, merged=None):
        (self.base / "gh-view").write_text(json.dumps({"state": state, "mergeCommit": {"oid": merged} if merged else None}))

    def save(self):
        write(self.file, self.spec)

    def preview(self):
        self.save()
        return self.cmd(f"bootstrap organisation {self.file}")

    def assess(self, flags="", success=True):
        token = re.search(r"--confirm ([a-f0-9]{24})", self.preview())[1]
        return self.cmd(f"bootstrap organisation {self.file} --confirm {token} {flags}", success)

    def token(self, out, title):
        return re.search(rf"{title} · propose to lead · ([a-f0-9]{{24}})", out)[1]

    def submit(self, title, success=True):
        return self.assess("--submit " + self.token(self.assess(), title), success)

    def status(self):
        return self.cmd(f"bootstrap organisation {self.file} --status")

    def branches(self):
        return git("for-each-ref", "--format=%(refname:short)", "refs/heads", cwd=self.remote).splitlines()

    def proposed(self):
        return next(name for name in self.branches() if name != "main")

    def remote_file(self, branch, name):
        return git("show", f"{branch}:{name}", cwd=self.remote)

    def merge(self, branch):
        git("fetch", "-q", "origin", branch, cwd=self.org)
        git("merge", "-q", "--ff-only", "FETCH_HEAD", cwd=self.org)
        git("push", "-q", "origin", "HEAD:main", cwd=self.org)
        merged = git("rev-parse", "HEAD", cwd=self.org)
        self.view("MERGED", merged)
        return merged

    def install(self):
        self.cmd("init --layered --organisation https://github.com/acme/standards --project shop --yes")

    def move_trust(self, revision):
        write(apprepo.trust_file(self.app), {"schema": "tug.trust/1", "platform": "ios", "repo": "acme/shop-ios",
                                  "expires": "2099-01-01T00:00:00Z",
                                  "sources": {"organisation": {"url": "https://github.com/acme/standards",
                                                               "cache": str(self.org), "commit": revision}}})

    # ------------------------------------------------------------- authority

    def test_the_input_file_cannot_grant_authority(self):
        out = self.assess()
        self.assertIn("authority not agreed yet", out)
        self.assertNotIn("mandatory, required", out)
        self.assertIn("No approved organisation-authority.json. Agree the authority first.", out)
        self.assertIn("consent: Agree who owns this area", out)
        self.assertIn("Decision authority · propose to lead", out)
        self.assertNotIn("Shared guidance · propose to lead", out)
        self.assertIn("is acme/legal:policies/privacy.md. It stays off the file.", out)
        self.assertEqual(self.branches(), ["main"])

        # The bootstrap proposal carries only the authority, and names a private document by digest.
        self.assess("--submit " + self.token(out, "Decision authority"))
        data = json.loads(self.remote_file(self.proposed(), "organisation-authority.json"))
        self.assertEqual(data["proposers"], ["lead"])
        self.assertEqual(data["areas"]["privacy"]["owner"], "privacy-office")
        self.assertEqual(data["areas"]["privacy"]["documents"],
                         ["sha256:" + hashlib.sha256(b"acme/legal:policies/privacy.md").hexdigest()])
        self.assertEqual(git("diff", "--name-only", "main", self.proposed(), cwd=self.remote),
                         "organisation-authority.json")

    def test_only_the_documented_authorised_decision_becomes_mandatory(self):
        self.agree()
        out = self.assess()
        confirmed = out.split("\nConfirmed standards")[1].split("\nObserved patterns")[0]
        self.assertIn("consent · rule:COM-003 · privacy · privacy-office · mandatory, required", confirmed)
        self.assertNotIn("logging", confirmed)
        observed = out.split("\nObserved patterns")[1].split("\nConflicts")[0]
        self.assertIn("logging", observed)
        self.assertIn("Seen in 3 of 3 applications", observed)
        self.assertIn("A shared practice is not a decision.", observed)
        conflicts = out.split("\nConflicts")[1].split("\nMissing decisions")[0]
        self.assertIn("review · rule:COM-002", conflicts)
        self.assertIn("AI use policy: no confirmed decision.", out)
        self.assertIn("Sample coverage · 3 of 3 applications complete", out)

        self.assertIn("+status: adopted", out)
        self.assertIn('"rule:COM-003": "mandatory"', out)
        self.assertNotIn('"rule:COM-001"', out)
        self.assertIn("+status: example", out)  # The shared practice stays inactive.
        self.assertNotIn("rules/COM-002.md", out)
        # Without an AI use policy the change would block coding tools. That is said before anything is sent.
        self.assertIn("acme/shop-ios: Not connected yet. If it connects: Newly blocked coding tools: claude-code, "
                      "codex, copilot-cli, copilot-vscode, because this Organisation has no adopted AI use policy.", out)
        self.assertIn("Other applications that connect this Organisation are unknown.", out)

    def test_a_decision_needs_the_listed_document_and_its_words(self):
        self.agree(privacy={"owner": "privacy-office", "documents": ["acme/legal:policies/other.md"]},
                   technology={"owner": "platform-lead", "documents": []})
        self.assertIn("does not name document privacy for privacy.", self.assess())
        self.agree()
        self.spec["topics"][2]["decision"]["quote"] = "Always sell the data."
        out = self.assess()
        self.assertIn("The quoted decision is not in document privacy.", out)
        self.assertNotIn('"mandatory"', out)
        # Neither an edit nor an unpublished commit in this clone can make a decision.
        (self.legal / "policies/privacy.md").write_text("Always sell the data.\n")
        self.assertIn("The quoted decision is not in document privacy.", self.assess())
        commit(self.legal)
        out = self.assess()
        self.assertIn("The quoted decision is not in document privacy.", out)
        self.assertNotIn('"mandatory"', out)
        for text, reason in (("---\nstatus: draft\n---\n" + QUOTE, "draft or private document"),
                             (QUOTE + " Ask pat@example.invalid", "restricted content")):
            with self.subTest(reason):
                (self.legal / "policies/privacy.md").write_text(text)
                self.publish_legal()
                self.spec["topics"][2]["decision"]["quote"] = QUOTE
                out = self.assess()
                self.assertIn(f"unavailable: {reason}", out)
                self.assertNotIn('"mandatory"', out)

    def test_inaccessible_repository_and_no_team(self):
        self.agree()
        self.spec["apps"][1]["checkout"] = str(self.base / "absent")
        self.spec["consumers"] = ["acme/legacy-billing"]
        out = self.assess()
        self.assertIn("Sample coverage · 2 of 3 applications complete", out)
        self.assertIn("Partial: acme/shop-android. Nothing here says that it agrees.", out)
        self.assertIn("acme/shop-android: Unreadable. The effect is unknown.", out)
        self.assertIn("acme/legacy-billing: listed as a consumer and not selected.", out)
        self.assertIn('"rule:COM-003": "mandatory"', out)  # A documented decision does not depend on the sample.
        self.spec["documents"][0]["checkout"] = str(self.base / "absent")
        out = self.assess()
        self.assertIn("Document privacy is unavailable: missing checkout.", out)
        self.assertNotIn('"mandatory"', out)

    # ------------------------------------------------------------- submitting

    def test_unauthorised_proposer_and_changes_before_submission(self):
        self.agree()
        self.login("mallory")
        self.assertIn("not an approved proposer", self.submit("Shared guidance", success=False))
        self.assertEqual(self.branches(), ["main"])

        self.login("lead")
        out = self.assess()
        token = re.search(r"--confirm ([a-f0-9]{24})", self.preview())[1]
        write(self.app / "Sources/Later.swift", "struct Later {}\n")
        commit(self.app)
        stale = self.cmd(f"bootstrap organisation {self.file} --confirm {token} --submit "
                         + self.token(out, "Shared guidance"), False)
        self.assertIn("Inputs changed", stale)
        self.assertIn("Unknown or stale proposal", self.assess("--submit " + "0" * 24, False))

        # main moved on the server, while this checkout still holds the older record of it.
        old = git("rev-parse", "refs/remotes/origin/main", cwd=self.org)
        (self.org / "README.md").write_text("Changed elsewhere.\n")
        self.publish()
        git("update-ref", "refs/remotes/origin/main", old, cwd=self.org)
        self.assertIn("main of the Organisation repository moved", self.submit("Shared guidance", success=False))
        git("push", "-qf", "origin", f"{old}:main", cwd=self.org)

        # The decision was withdrawn on the server after it was last fetched.
        seen = git("rev-parse", "refs/remotes/origin/main", cwd=self.legal)
        write(self.legal / "policies/privacy.md", "Withdrawn.\n")
        self.publish_legal()
        git("update-ref", "refs/remotes/origin/main", seen, cwd=self.legal)
        self.assertIn("Document privacy moved on the server", self.submit("Shared guidance", success=False))
        self.assertEqual(self.branches(), ["main"])

    def test_private_references_stay_scoped(self):
        self.agree()
        checkout = git("status", "--porcelain", "--branch", cwd=self.org)
        out = self.submit("Shared guidance")
        self.assertIn(f"Proposed {MERGED_URL}", out)
        self.assertEqual(git("status", "--porcelain", "--branch", cwd=self.org), checkout)
        self.assertEqual(len(git("worktree", "list", cwd=self.org).splitlines()), 1)
        branch = self.proposed()
        sent = (self.base / "gh-args").read_text()
        sent += git("log", "-p", f"main..{branch}", cwd=self.remote)
        self.assertIn("https://github.com/acme/shop-ios/blob/", sent)  # This source allows citations.
        self.assertIn("2 citation(s) from private applications", sent)
        self.assertIn("a private document held by privacy-office", sent)
        self.assertIn("## Rollback", sent)
        for private in ("shop-android", "pay-web", "acme/legal", "policies/privacy.md", QUOTE, str(self.base)):
            self.assertNotIn(private, sent)
        self.assertIn("Already submitted", self.submit("Shared guidance"))
        self.assertEqual(len(self.branches()), 2)

    def test_rejected_pull_request_changes_nothing(self):
        self.agree()
        self.submit("Shared guidance")
        self.view("CLOSED")
        before = git("rev-parse", "main", cwd=self.remote)
        self.assertIn("Rejected. Nothing was merged.", self.status())
        self.assertIn("was rejected", self.submit("Shared guidance", success=False))
        self.assertEqual(git("rev-parse", "main", cwd=self.remote), before)

    def test_merged_trusted_and_pinned_are_separate(self):
        agreed = self.agree()
        self.move_trust(agreed)
        self.install()
        self.assertIn("No submissions", self.preview() and self.status())
        out = self.assess()
        self.assertIn("acme/shop-ios: ", out)
        self.assertIn("Newly mandatory: rule:COM-003.", out)
        self.assertIn("current lock is refused until it is refreshed", out)
        self.submit("Shared guidance")
        proposed = self.status()
        self.assertIn("Not merged. Nothing is trusted or pinned.", proposed)

        merged = self.merge(self.proposed())
        out = self.status()
        self.assertIn(f"Merged {merged[:12]}", out)
        self.assertIn("Configuration check of the merged revision: passed", out)
        older = f"{agreed[:12]} (older)"
        self.assertIn(f"acme/shop-ios · trusted {older} · pinned {older}", out)
        self.assertIn("acme/pay-web · trusted none · pinned none", out)

        # Trust moves, the lock does not: current restrictions block the older pin.
        self.move_trust(merged)
        out = self.status()
        new = f"{merged[:12]} (has the change)"
        self.assertIn(f"acme/shop-ios · trusted {new} · pinned {older} · current restrictions block its pin", out)
        self.cmd("lock update")
        self.cmd("sync --offline")
        self.assertIn(f"acme/shop-ios · trusted {new} · pinned {new}", self.status())
        self.assertIn("rule:COM-003", self.cmd("explain"))

    def test_a_failed_pull_request_is_finished_later_without_a_second_branch(self):
        self.agree()
        working = self.gh.read_text()
        self.gh.write_text(working.replace('"pr create") echo', '"pr create") exit 1 ;; "never") echo'))
        out = self.submit("Shared guidance", success=False)
        self.assertIn("The pull request could not be opened", out)
        self.assertEqual(len(self.branches()), 2)
        self.gh.write_text(working)
        self.assertIn(f"Proposed {MERGED_URL}", self.submit("Shared guidance"))
        self.assertEqual(len(self.branches()), 2)

    # -------------------------------------------------- effects on applications

    def test_project_overrides_exceptions_and_a_traditional_team(self):
        self.agree()
        # This application already holds its own version of both resources.
        write(self.app / ".tugboat/config.yaml", {"schema": "tug.config/1", "project": {"id": "shop", "version": "1.0.0"}})
        write(self.app / ".tugboat/project/skills/release/SKILL.md",
              "---\nname: release\ndescription: Ours\n---\nOur own steps.\n")
        commit(self.app)
        self.cmd("init --layered --project shop --yes")
        self.spec["apps"][0]["product"] = "checkout"
        decision = {"document": "privacy", "quote": QUOTE, "variant": "one"}
        self.spec["topics"][1]["decision"] = decision
        self.spec["topics"][1]["area"] = "privacy"
        self.spec["topics"].append(dict(
            key="release", title="Release", area="privacy", target="skill:release",
            variants={"one": {"content": "Follow the release checklist."}}, decision=decision))
        read = teamcopy.read_state
        with patch.object(teamcopy, "read_state",
                          side_effect=lambda repo: {"team_repo": "x"} if repo == self.web else read(repo)):
            out = self.assess()
        self.assertIn("products: checkout", out)
        exceptions = out.split("\nExceptions")[1].split("\nConflicts")[0]
        self.assertIn("review · team shop-droid (acme/shop-android) does not follow the decision for one.", exceptions)
        self.assertIn("Its own value overrides: skill:release by project.", out)
        self.assertIn("acme/pay-web: A traditional Team keeps its own policy.", out)

        # A Project that redefines a mandatory rule would stop locking.
        write(self.app / ".tugboat/project/rules/COM-003.md",
              "---\nid: COM-003\ntitle: Ours\nscope: company\nmode: advisory\nstatus: adopted\n---\nSkip consent.\n")
        commit(self.app)
        self.cmd("lock update")
        self.cmd("sync --offline")
        self.assertIn("acme/shop-ios: Not connected yet. If it connects: Its configuration would not lock", self.assess())

    def test_decisions_reviewers_and_interview_answers(self):
        self.agree()
        self.cmd("bootstrap interview --name standards --scope organisation --answer platforms=ios,android "
                 "--answer owner=lead")
        self.spec["interview"] = "standards"
        body = "## Context\nLogs.\n## Options\nTwo.\n## Choice\nStructured.\n## Reason\nSearch."
        decision = {"document": "privacy", "quote": QUOTE, "variant": "agreed"}
        self.spec["topics"] = [
            dict(key="log", title="Logging choice", area="privacy", target="decision:DEC-0001",
                 variants={"agreed": {"content": body}}, decision=decision),
            dict(key="check", title="Privacy reviewer", area="privacy", target="agent:privacy-reviewer",
                 variants={"agreed": {"content": "Check consent. Report findings."}}, decision=decision),
            dict(key="broken", title="No headings", area="privacy", target="decision:DEC-0002",
                 variants={"agreed": {"content": "Just text."}}, decision=decision),
        ]
        out = self.assess()
        self.assertIn("Stated in the interview. These are not decisions.", out)
        self.assertIn("broken: Blocked:", out)
        self.assertIn('+tools: ["Read", "Grep", "Glob"]', out)
        self.assertIn("+status: accepted", out)
        self.assertNotIn("+++ proposed/decisions/DEC-0002", out)
        self.assess("--submit " + self.token(out, "Shared guidance"))
        changed = git("diff", "--name-only", "main", self.proposed(), cwd=self.remote).splitlines()
        self.assertEqual(changed, ["agents/privacy-reviewer.md", "decisions/DEC-0001-logging-choice.md"])

    # -------------------------------------------------------- kinds of change

    def test_access_and_protection_are_a_separate_proposal(self):
        document = ("# Standards\n\nOnly Claude Code is approved.\nProtect the consent code.\n"
                    "Security reviews every release.\nAI policy adopted.\n")
        write(self.legal / "policies/standards.md", document)
        self.publish_legal()
        self.spec["documents"].append({"key": "standards", "repo": "acme/legal", "checkout": str(self.legal),
                                       "file": "policies/standards.md", "owner": "security-lead", "shared": True})
        owner = {"owner": "security-lead", "documents": ["acme/legal:policies/standards.md"]}
        self.agree(**{"ai-use": owner, "ai-tools": owner, "security": owner})

        def decided(key, area, target, variant, quote):
            return dict(key=key, title=key.capitalize(), area=area, target=target, variants={"agreed": variant},
                        decision={"document": "standards", "quote": quote, "variant": "agreed",
                                  "inheritance": "mandatory"})

        policy = "## Data that must never enter a prompt\nSecrets.\n## Accounts\nCompany.\n## Accountability\nYou."
        self.spec["topics"] = [
            decided("use", "ai-use", "policy:ai-use", {"content": policy}, "AI policy adopted."),
            decided("tools", "ai-tools", "policy:ai-tools", {"tools": ["claude-code"]}, "Only Claude Code is approved."),
            decided("protect", "security", "policy:protected-paths",
                    {"paths": [{"pattern": "Sources/**", "reason": "Consent code."}]}, "Protect the consent code."),
            decided("reviews", "security", "requirement:security-review", {}, "Security reviews every release."),
            dict(key="branches", title="Branches", area="security", target="external:branch-protection",
                 variants={"agreed": {}}),
            dict(key="flags", title="Flags", area="technology", target="requirement:feature-flags",
                 variants={"agreed": {}}),
            dict(key="helper", title="Helper", area="technology", target="skill:helper",
                 variants={"agreed": {"match": ["Logger()"], "content": "Help."}}),
        ]
        out = self.assess()
        outside = out.split("\nOutside Tugboat")[1].split("\nProposals")[0]
        self.assertIn("external:branch-protection", outside)
        self.assertIn("requirement:feature-flags", outside)
        self.assertIn("helper: Only a confirmed decision can add this.", out)
        guidance = out.split("\nShared guidance")[1].split("\nAccess and protection")[0]
        access = out.split("\nAccess and protection")[1].split("\nNot proposed")[0]
        self.assertIn('"requirement:security-review": "mandatory"', guidance)
        self.assertNotIn("permissions/", guidance)
        for name in ("policies/ai-use.md", "permissions/ai-tools.json", "permissions/protected-paths.json"):
            self.assertIn(name, access)
        self.assertNotIn("tugboat-layer.json", access)
        self.assertIn("Newly blocked coding tools: codex, copilot-cli, copilot-vscode.", out)
        self.assertIn("Newly protected files: 1.", out)
        self.assertIn("Newly mandatory: requirement:security-review.", out)

        self.assess("--submit " + self.token(out, "Access and protection"))
        changed = git("diff", "--name-only", "main", self.proposed(), cwd=self.remote).splitlines()
        self.assertEqual(changed, ["permissions/ai-tools.json", "permissions/protected-paths.json",
                                   "policies/ai-use.md"])

    def test_adopted_content_is_never_replaced(self):
        draft = "---\nid: COM-003\ntitle: Consent\nscope: company\nmode: advisory\nstatus: {}\n---\nAsk first.\n"
        (self.org / "rules").mkdir()
        (self.org / "rules/COM-003.md").write_text(draft.format("example"))
        self.agree()
        self.assertIn("+status: adopted", self.assess())  # A confirmed decision replaces an inactive draft.
        (self.org / "rules/COM-003.md").write_text(draft.format("adopted"))
        self.publish()
        out = self.assess()
        self.assertIn("consent: rules/COM-003.md already exists with other content.", out)
        self.assertNotIn('"rule:COM-003"', out)

    def test_saved_patch_and_reading_only_what_was_selected(self):
        self.agree()
        write(self.app / "Secret/keys.swift", "recordConsent() // never selected\n")
        commit(self.app)
        self.spec["apps"][0]["scope"] = "Sources"
        before = git("status", "--porcelain", cwd=self.org)
        out = self.assess()
        self.assertNotIn("Secret/keys.swift", out)
        saved = self.assess("--propose " + self.token(out, "Shared guidance"))
        folder = re.search(r"Local patch ready at (.+?)\. No branch", saved)[1]
        self.assertIn("rules/COM-003.md", Path(folder, "change.patch").read_text())
        self.assertIn("## Rollback", Path(folder, "REVIEW.md").read_text())
        self.assertEqual((self.branches(), git("status", "--porcelain", cwd=self.org)), (["main"], before))
        self.assertFalse((self.base / "gh-args").exists())

    def test_refused_inputs(self):
        cases = (
            ("areas", {"marketing": "x"}, "area"),
            ("proposers", ["not a login"], "GitHub account"),
            ("organisation", "other", "holds the layer acme"),
        )
        for field, value, reason in cases:
            with self.subTest(field):
                previous = self.spec[field]
                self.spec[field] = value
                self.save()
                self.assertIn(reason, self.cmd(f"bootstrap organisation {self.file}", False))
                self.spec[field] = previous
        self.save()
        self.assertIn("Preview first", self.cmd(f"bootstrap organisation {self.file} --submit " + "0" * 24, False))
        payload = {"cwd": str(self.app), "tool_name": "Bash", "transcript_path": "chat.json",
                   "tool_input": {"command": f"tug bootstrap organisation {self.file} --confirm x --submit y"}}
        self.assertEqual(pretool.decide(payload, self.app, None, lambda _: "main").action, pretool.DENY)
