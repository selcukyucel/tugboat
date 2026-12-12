"""Isolated team trial. All accounts, signatures and terminal responses are synthetic."""

import json
import os
import subprocess
import sys
from pathlib import Path

import tugboat
from tugboat import checkrun, observed, paths, recordstore, signing, stories

from test_confirmation import DecisionCase
from test_init import TEAM
from test_questions import REPO, TAX
from test_taskstart import KEY, LISTED


class TeamTrial(DecisionCase):
    def checkout(self, name):
        other = self.tmp / (name + "-app")
        self.git(self.tmp, "clone", "-q", str(self.ios), str(other))
        self.git(other, "remote", "set-url", "origin", "git@github.com:acme/shop-ios.git")
        self.use_home(name + "-home", TUG_MACHINE=name + "-mac")
        self.ok(other, "--yes", "--team-repo", TEAM)
        self.assertEqual(self.tug(other, "sync")[0], 0)
        return other

    def preview(self, repo):
        code, out, err = self.tug(repo, "task", "recover", KEY)
        self.assertEqual((code, err), (0, ""), out)
        return out

    def test_offline_answers_resolution_third_session_and_lost_trust(self):
        self.register("kim")
        self.update_policy()
        self.assertEqual(self.start_cli(KEY, "--branch", "feature/issue-311-fee", "--from", "HEAD")[0], 0)
        checkrun.record(self.ios, self.address, [checkrun.Outcome("test", "failed", None, 1, None)])
        tax = self.open_question(TAX)
        self.open_for_review()
        other = self.checkout("kim")
        signing.use_key(paths.team_repo_clone(self.address), str(self.keys["kim"]))
        stories.save(self.address, stories.check({**LISTED, "user": "kim"}, "github-projects", [REPO]))
        code, out, err = self.tug(other, "task", "start", KEY, "--branch", "feature/issue-311-range", "--from", "HEAD")
        self.assertEqual((code, err), (0, ""), out)
        checkrun.record(other, self.address, [checkrun.Outcome("test", "passed", None, 1, None)])
        # Both answer the original question before either publishes.
        answers = ("Use a fee range.", "Show the actual fee only.")
        self.question("respond", KEY, self.identifier, "--answer", answers[0], repo=other)
        self.use_home("home", TUG_MACHINE="pats-macbook")
        self.question("respond", KEY, self.identifier, "--answer", answers[1])
        self.share()
        self.use_home("kim-home", TUG_MACHINE="kim-mac")
        self.share()
        self.assertIn("(conflict)", self.preview(other))
        self.use_home("home", TUG_MACHINE="pats-macbook")
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        text = self.preview(self.ios)
        for expected in (*answers, "(conflict)", "duplicate", "issue-311-fee", "issue-311-range", "test failed", "test passed"):
            self.assertIn(expected, text)
        replies = [r for r in self.mine() if r.get("question", {}).get("action") == "respond"]
        self.assertEqual(len(replies), 2)
        vote = self.decide(action="resolve", extra=("--addresses", replies[0]["id"], "--addresses", replies[1]["id"]))
        self.share()
        third = self.checkout("reader")
        text = self.preview(third)
        for expected in (*answers, "published kim", "published pat-dev", vote, "Decision terms: " + self.draft["terms"],
                         "(approved)", tax, "How should we round tax?"):
            self.assertIn(expected, text)
        evidence = recordstore.folder(self.address) / recordstore.record_path(replies[0])
        saved = evidence.read_bytes()
        evidence.unlink()
        incomplete = self.preview(third)
        self.assertIn("Incomplete history", incomplete)
        self.assertNotIn("(approved)", incomplete)
        evidence.write_bytes(saved)
        self.assertIn("(approved)", self.preview(third))
        signers = self.work / "signers"
        signers.write_text("".join(line for line in signers.read_text().splitlines(True) if not line.startswith("kim ")))
        self.git(self.work, "commit", "-qam", "Remove trial signer")
        self.git(self.work, "push", "-q", "origin", "HEAD:main")
        self.assertEqual(self.tug(third, "sync")[0], 0)
        revoked = self.preview(third)
        self.assertIn("Incomplete history", revoked)
        self.assertNotIn("(approved)", revoked)
        self.assertNotIn("(approved)", self.show(third))

    def test_session_start_and_recovery_across_three_hook_formats(self):
        self.start_cli(KEY)
        identifier = self.open_question()
        (self.ios / "draft").write_text("local work")
        for surface in ("claude-code", "copilot-cli", "copilot-vscode"):
            with self.subTest(surface=surface):
                payload = {"session_id": surface + "-trial", "cwd": str(self.ios)}
                if surface == "claude-code":
                    payload["transcript_path"] = str(self.tmp / "unused.jsonl")
                env = {**os.environ, "AI_AGENT": "vscode" if surface == "copilot-vscode" else "",
                       "PYTHONPATH": str(Path(tugboat.__file__).resolve().parents[1])}
                for command in (("hook", "session-start"), ("task", "recover", KEY)):
                    run = subprocess.run([sys.executable, "-m", "tugboat", *command], cwd=self.ios, env=env,
                                         input=json.dumps(payload), text=True, capture_output=True, timeout=45)
                    self.assertEqual(run.returncode, 0, run.stderr)
                    self.assertIn(identifier, run.stdout)
                    self.assertNotIn("could not", run.stdout)
                self.assertIn(surface, observed.read(self.ios))
                self.assertIn("tug task recover KEY", (self.ios / ".claude/rules/tugboat.md").read_text())
                self.assertEqual((self.ios / "draft").read_text(), "local work")

    def test_condition_loses_check_evidence_in_reader_checkout(self):
        self.register("kim")
        self.update_policy()
        self.start_cli(KEY)
        head = self.git(self.ios, "rev-parse", "HEAD")
        self.open_for_review(conditions=[{"repo": REPO, "commit": head, "role": "qa",
                                          "evidence": "Verify fee label.", "check": "ui-tests"}])
        self.decide()
        self.share()
        self.assertIn("Condition 1 pending", self.preview(self.ios))
        checkrun.record(self.ios, self.address, [checkrun.Outcome("ui-tests", "passed", None, 3, None)])
        self.share()
        report = next(r for r in self.mine() if r.get("report") == "checks")
        qa = self.checkout("kim")
        signing.use_key(paths.team_repo_clone(self.address), str(self.keys["kim"]))
        self.decide("qa", action="evidence", repo=qa, extra=("--condition", "1", "--report", report["id"], "--check", "ui-tests"))
        self.share()
        reader = self.checkout("reader")
        self.assertIn("(approved)", self.preview(reader))
        (recordstore.folder(self.address) / recordstore.record_path(report)).unlink()
        text = self.preview(reader)
        self.assertIn("Incomplete history", text)
        self.assertNotIn("(approved)", text)
        self.assertNotIn("(approved)", self.show(reader))
