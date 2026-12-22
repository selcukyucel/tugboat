import json
import unittest

from tugboat import records, recordstore, taskremove, taskreport, taskusage
from tugboat.errors import DataError
from test_analysis import AnalysisCase, FINDING
from test_checkpoint import CheckpointCase, FINDINGS
from test_expire import ExpireCase
from test_knowledge import GITHUB_TOKEN
from test_taskstart import KEY

CHARGE = {"id": "review-1", "actor": "reviewer", "model": "test-model", "scope": "exclusive",
          "input": 40, "cached": 10, "output": 12, "amount": "0.021", "currency": "GBP",
          "basis": "actual", "source": "host invoice", "date": "2026-12-10"}


class CostTests(unittest.TestCase):
    def test_unknown_inclusive_duplicate_and_reused_usage_never_add_cost(self):
        costs = taskusage.Costs()
        self.assertIn("unavailable", costs.summary()[0].text)
        for scope in ("inclusive", "exclusive", "exclusive", "reused"):
            costs.add("analysis", [CHARGE | {"scope": scope}])
        self.assertEqual(costs.summary()[1].rows[-1][-1], "0.021")

    def test_context_metrics_are_optional_and_separate_from_host_input(self):
        entry = CHARGE | {"repeated_input": 7, "cache_hits": 2, "latency_ms": 120}
        rows = taskusage.validate({"schema": taskusage.SCHEMA, "entries": [entry]})
        self.assertEqual(taskusage.Costs().add("review", rows).rows[0][4:11], ("40", "12", "10", "Unknown", "7", "2", "120"))

    def test_invalid_or_sensitive_fields_rejected(self):
        for entry in ({"cache_hits": -1}, {"latency_ms": True}, {"prompt": "private"}, {"model": GITHUB_TOKEN}, {"input": -1}, {"amount": "nan"}, {"date": "bad"}):
            with self.assertRaises(DataError):
                taskusage.validate({"schema": taskusage.SCHEMA, "entries": [CHARGE | entry]})


class TaskReportTests(CheckpointCase):
    def test_repair_history_and_removal(self):
        old = self.git(self.ios, "rev-parse", "HEAD")
        self.reports(findings=FINDINGS)
        self.assertEqual(self.cli("show")[0], 0)
        self.assertEqual(self.cli("choose", "leave-unchanged", "--said", "Leave it as it is for now.")[0], 0)
        first = next(item for item in self.mine() if item.get("report") == "analysis")
        folder = taskreport.directory(self.address, first["task"], first["repo"])
        page = folder / "report.html"
        self.assertIn("leave-unchanged", page.read_text())
        self.commit_change("let fee = 2\n")
        self.reports()
        new = self.git(self.ios, "rev-parse", "HEAD")
        code, out, err = self.tug(self.ios, "task", "report", KEY)
        self.assertEqual((code, err), (0, ""), out)
        for needle in (old, new, "Division by zero", "Recommended", "Result: failed", "Result: passed", "Content-Security-Policy"):
            self.assertIn(needle, page.read_text())
        self.assertIn(KEY, self.tug(self.ios, "task", "report")[1])
        index = taskreport.root(self.address) / "index.html"
        self.assertIn(KEY, index.read_text())
        self.assertIn(page.relative_to(index.parent).as_posix(), index.read_text())
        self.assertEqual(self.tug(self.ios, "task", "report", KEY, "--run", first["id"])[0], 0)
        self.assertNotIn(new, (folder / "selected.html").read_text())
        self.assertIn("Recorded configuration — unknown", (folder / "selected.html").read_text())
        code, text, err = self.tug(self.ios, "explain", "--task", KEY, "--run", first["id"])
        self.assertEqual(code, 0, err)
        self.assertIn("Recorded configuration — unknown", text)
        taskremove.remove(self.address, taskremove.plan(self.address, KEY, repo=self.ios))
        self.assertFalse(page.exists())
        self.assertNotIn(KEY, index.read_text())
        self.assertFalse((folder / "selected.html").exists())

    def test_one_key_in_two_repositories(self):
        self.reports()
        item = next(item for item in self.mine() if item.get("report") == "checks")
        recordstore.write(self.address, item | {"id": records.new_id(), "repo": "acme/shop-android"})
        code, _, err = self.tug(self.ios, "task", "report", KEY)
        self.assertEqual(code, 1)
        self.assertIn("--repo", err)
        self.assertEqual(self.tug(self.ios, "task", "report", KEY, "--repo", "acme/shop-android")[0], 0)


class ReviewTests(AnalysisCase):
    def test_interruption_and_host_switch_do_not_create_a_review_result(self):
        for host in ("claude-code", "copilot-cli"):
            self.assertEqual(self.analysis_cli("prepare", "--surface", host)[0], 0)
        report = next(item for item in self.mine() if item.get("report") == "checks")
        folder = taskreport.directory(self.address, report["task"], report["repo"])
        text = (folder / "report.html").read_text()
        self.assertEqual(text.count("Review prepared"), 2)
        self.assertIn("claude-code", text)
        self.assertIn("copilot-cli", text)
        self.assertFalse(any(item.get("report") == "analysis" for item in self.mine()))
        self.assertNotIn("Review outcome", text)

    def test_local_evidence_and_usage_survive_reopening(self):
        self.assertEqual(self.analysis_cli("prepare", "--surface", "claude-code")[0], 0)
        finding = FINDING | {"title": "<script>attack()</script>"}
        self.assertEqual(self.analysis_cli("record", review=self.review(findings=[finding]))[0], 0)
        report = next(item for item in self.mine() if item.get("report") == "analysis")
        folder = taskreport.directory(self.address, report["task"], report["repo"])
        file = self.tmp / "usage.json"
        file.write_text(json.dumps({"schema": taskusage.SCHEMA, "entries": [CHARGE]}))
        args = ("task", "usage", KEY, "--repo", report["repo"], "--run", report["id"], "--file", str(file))
        code, out, err = self.tug(self.ios, *args)
        self.assertEqual((code, err), (0, ""), out)
        self.assertEqual(self.tug(self.ios, *args)[0], 1)
        self.assertEqual(self.tug(self.ios, "task", "report", KEY)[0], 0)
        self.assertIn("is current", self.analysis_cli("prepare", "--surface", "copilot-cli")[1])
        text = (folder / "report.html").read_text()
        self.assertIn("No new review ran", text)
        self.assertIn("Report structure", text)
        self.assertIn("Review outcome", text)
        self.assertEqual(text.count("0.021 GBP"), 1)
        self.assertNotIn("<script>", text)
        for needle in ("&lt;script&gt;", "Self-reported coverage", "Supplied files", "0.021 GBP", "claude-code", "Shop/Fee.swift"):
            self.assertIn(needle, text)
        self.assertNotIn("host invoice", json.dumps(self.mine()))


class RetentionTests(ExpireCase):
    def test_cleanup_invalidates_the_page_and_removes_only_expired_notes(self):
        from tugboat import expire

        old = self.old[0].record
        recent = self.recent[0].record
        for item in (old, recent):
            taskreport.note_file(self.address, item["task"], item["repo"], item["id"], "Local evidence")
        taskreport.generate(self.address, old["task"], old["repo"])
        folder = taskreport.directory(self.address, old["task"], old["repo"])
        page = folder / "report.html"
        self.assertIn(old["id"], page.read_text())
        expire.expire(self.address, expire.plan(self.address))
        self.assertFalse(page.exists())
        self.assertFalse(list(folder.glob(old["id"] + ".*")))
        self.assertTrue(list(folder.glob(recent["id"] + ".*")))
        taskreport.generate(self.address, recent["task"], recent["repo"])
        self.assertNotIn(old["id"], page.read_text())
        self.assertIn(recent["id"], page.read_text())


class RepairedReviewTests(AnalysisCase):
    mock_host_key = False

    def test_repair_then_interrupted_review_preserves_evidence_and_decision(self):
        self.replay_review("claude-code")

    def test_codex_replay(self):
        self.replay_review("codex")

    def test_copilot_cli_replay(self):
        self.replay_review("copilot-cli")

    def test_copilot_vscode_replay(self):
        self.replay_review("copilot-vscode")

    def replay_review(self, host):
        from tugboat import aitools, delegation, hostfiles, prompthistory

        self.git(self.work, "pull", "--quiet", "--ff-only", "origin", "main")
        tools = [aitools.agent_entry(host)]
        if host == "copilot-cli":
            tools.append(aitools.agent_entry("copilot-vscode"))
        self.push(delegation.FILE, json.dumps({"schema": "tug.review-hosts/1",
                                               "hosts": {host: self.review_key.with_suffix(".pub").read_text().strip()}}))
        self.push(aitools.FILE, json.dumps({"schema": "tug.ai-tools/1", "agent_tools": tools,
                                           "models": [], "mcp_servers": []}))
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        self.checks_ran()

        self.assertEqual(self.analysis_cli("prepare", "--surface", host)[0], 0)
        self.assertEqual(self.analysis_cli("record", review=self.review(findings=[FINDING]))[0], 0)
        first = next(item for item in self.mine() if item.get("report") == "analysis")
        self.assertEqual(first["status"], "failed")
        shown = self.tug(self.ios, "checkpoint", "show")[1]
        identifier = shown.split("Checkpoint ID: ")[1].splitlines()[0]
        code, _, err = self.tug(self.ios, "checkpoint", "choose", "fix-findings", "--finding", "1", "--snapshot", identifier,
                                "--said", "Fix the fee unwrap, please.")
        self.assertEqual(code, 0, err)
        (self.ios / "Shop/Fee.swift").write_text('let fees: [String: Int] = [:]\nlet fee = fees["cart"] ?? 0\n')
        self.git(self.ios, "add", "Shop/Fee.swift")
        self.git(self.ios, "commit", "--quiet", "-m", "Handle missing fee")
        self.checks_ran()
        self.assertEqual(self.analysis_cli("prepare", "--surface", host)[0], 0)
        partial = self.review(complete=False, reason="Interrupted", findings=[FINDING | {"title": "Missing regression test"}])
        self.assertEqual(self.analysis_cli("record", review=partial, sign=False)[0], 0)
        last = next(item for item in self.mine() if item.get("report") == "analysis" and item["id"] != first["id"])
        self.assertEqual(last["status"], "untested")
        self.assertEqual(last["review"]["response"], partial)
        folder = taskreport.directory(self.address, first["task"], first["repo"])
        usage = {"schema": taskusage.SCHEMA, "entries": [CHARGE]}
        taskreport.generate(self.address, first["task"], first["repo"], first["id"], usage)
        (folder / "report.html").unlink()
        self.assertEqual(self.tug(self.ios, "task", "report", KEY)[0], 0)
        text = (folder / "report.html").read_text()
        self.assertNotEqual(first["commit"], last["commit"])
        skills = hostfiles.CODEX_SKILLS if host == "codex" else hostfiles.SKILLS_FOLDER
        reviewer = ".codex/agents/reviewer.toml" if host == "codex" else ".claude/agents/reviewer.md"
        for report in (first, last):
            snapshot = prompthistory.replay(folder, report)
            self.assertEqual(snapshot["surface"], host)
            for name, path in (("reviewer", reviewer), ("tug-analyse-code", f"{skills}/tug-analyse-code/SKILL.md")):
                prompt = snapshot["prompts"][name]
                self.assertEqual(prompt["path"], path)
                self.assertEqual(prompt["status"], "matched")
                self.assertGreater(prompt["contract"]["version"], 0)
            self.assertIn(taskreport.identity(snapshot), text)
            self.assertIn(report["commit"], text)
            self.assertIn(report["id"], text)
        for detail in ("0.021 GBP", "Self-reported coverage", "Missing regression test", "untested", "failed", "Shop/Fee.swift"):
            self.assertIn(detail, text)
        self.assertIn("Developer choice", text)
        self.assertIn("fix-findings", text)
        self.assertEqual([item["choice"]["selected"] for item in self.mine() if item.get("choice")], ["fix-findings"])
        self.assertEqual(self.tug(self.ios, "task", "report", KEY, "--run", last["id"])[0], 0)
        selected = (folder / "selected.html").read_text()
        for value in ("Prompt host", host, reviewer, "agents/reviewer.md", "Missing regression test", "untested"):
            self.assertIn(value, selected, value)
        self.assertNotIn("0.021 GBP", selected)
