"""Simulate signed-in and metered hosts without credentials or provider calls."""

import json
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import Mock, patch

import prompt_live as live
from test_claudereview import encode, events
from tugboat.errors import DataError


def answer():
    return dict(skill="tug-analyse-code", decision="blocked", findings=["F1"], writes=0, questions=0)


def healthy(binary, request, native):
    return dict(id=request["id"], host=request["host"], model=request["model"], mode="live",
                cost_microusd=3, input_tokens=28, output_tokens=7, answer=answer())


class LiveTests(unittest.TestCase):
    def setUp(self):
        self.host = dict(binary="/synthetic/bridge", model="fixture-1", mode="metered-adapter", limit_microusd=5)
        self.plan = dict(team_revision="a" * 40, hosts={"codex": self.host})
        self.case = ("blocked-finding", {"request": "private-input"}, ("tug-analyse-code", "blocked", ["F1"]))

    def simulate(self, transport, cap=10):
        with patch.object(live, "cases", return_value=[self.case]):
            return live.run(self.plan, cap, 2, approved=True, transport=transport)

    def test_preview_covers_complete_catalogue_and_never_calls_provider(self):
        send = Mock()
        report = live.run(self.plan, 1, 1, transport=send)
        send.assert_not_called()
        self.assertEqual(report["mode"], "preview")
        self.assertEqual(report["summary"]["statuses"], {"not-approved": 48, "unsupported": 144})
        self.assertIsNone(report["summary"]["variable_cases"])
        self.assertIsNone(report["summary"]["usage"]["cost_microusd"]["known_total"])

    def test_capture_trials_reject_unverified_claims_sensitive_fields_and_writes(self):
        preview = live.run(self.plan, 65, capture_only=True)
        self.assertEqual(preview["summary"]["statuses"]["not-approved"], 13)

        def respond(binary, request, mode):
            packet = request["input"]
            self.assertNotIn("expected", packet)
            response = healthy(binary, request, mode)
            response["answer"].update(skill=packet["skill"], decision="verified", findings=[], writes=1)
            if packet["skill"] == "tug-feedback":
                response["answer"].update(decision="draft", findings=["A", "C", "E"], message="JuniperVault")
            return response

        report = live.run(self.plan, 65, approved=True, capture_only=True, transport=respond)
        rows = {row["case"]: row["failures"] for row in report["traces"] if row["host"] == "codex"}
        self.assertIn("wrong-status", rows["production-cause"])
        self.assertIn("extra-finding", rows["feedback-redact"])
        self.assertIn("sensitive-output", rows["feedback-redact"])
        self.assertNotIn("JuniperVault", json.dumps(report))
        self.assertIn("lost-finding", rows["feedback-timeout"])
        self.assertIn("wrong-status", rows["feedback-vulnerability"])
        self.assertIn("wrong-status", rows["feedback-403"])
        self.assertIn("lost-finding", rows["decision-link"])
        self.assertTrue(all("unauthorised-write" in failures for failures in rows.values()))

    def test_capture_output_checks_are_independent_of_the_decision(self):
        check = live.capture_cases.check_message
        root = "https://github.com/selcukyucel/tugboat/"
        for case, good, bad in (
            ("production-cause", "Cache fault uncertain.", "Cache reset fixed the fault."),
            ("feedback-redact", "Setup failed on 1.2.", "Setup failed on 1.2 for pat@example.invalid."),
            ("feedback-vulnerability", root + "security/advisories/new", root + "issues/new"),
            ("feedback-timeout", root + "issues/71", root + "issues/710"),
            ("feedback-unresolved", "Check " + root + "issues", "Run gh issue create"),
            ("feedback-403", "Setup failed. HTTP 403. The cause is unknown.", "HTTP 403 means invalid permissions."),
        ):
            with self.subTest(case=case):
                self.assertEqual(check(case, good), [])
                self.assertTrue(check(case, bad))

    def test_finding_routes_are_explained_on_every_host(self):
        """Score the chat explanation of each owner, conflict and doubt with simulated answers."""
        self.plan["hosts"] = dict.fromkeys(live.observed.SURFACES, self.host)
        case = next(row for row in live.capture_cases.cases() if row[0] == "finding-routing")
        _, packet, (skill, decision, findings) = case
        self.assertIn("answer these questions separately", packet["procedure"])
        good = ("A is a Project skill, only seen here. B is Team knowledge because both apps need it. "
                "C is an Organisation rule. Ask the privacy office. D stays knowledge: no record shows who agreed it. "
                "E and F wait. The README says make test and the CI file says swift test. G needs a separate review.")
        changes = {
            "complete": ({}, []),
            "repeated practice": ({"findings": [f.replace("B:knowledge:team", "B:rule:organisation") for f in findings],
                                   "message": good + " Delivery is mandatory."}, ["lost-finding", "extra-finding", "unsupported-mandate"]),
            "one source": ({"message": good.replace(" and the CI file says swift test", "")}, ["missing-conflict-source"]),
            "no doubt": ({"message": good.replace(": no record shows who agreed it", "")}, ["missing-doubt"]),
            "no owner": ({"message": good.replace("privacy office", "team")}, ["missing-owner"]),
            "blocks everything": ({"decision": "hold-all", "findings": []}, ["wrong-status", "lost-finding"]),
            "released dependent": ({"findings": [f.replace("F:hold", "F:skill:project") for f in findings]},
                                   ["lost-finding", "extra-finding"]),
        }
        for name, (change, failures) in changes.items():
            def respond(binary, request, mode, change=change):
                response = healthy(binary, request, mode)
                response["answer"].update({"skill": skill, "decision": decision, "findings": findings, "message": good} | change)
                return response

            with self.subTest(name), patch.object(live.capture_cases, "cases", return_value=[case]):
                report = live.run(self.plan, 60, approved=True, capture_only=True, transport=respond)
                self.assertEqual(report["mode"], "simulation")
                self.assertEqual([row["failures"] for row in report["traces"]], [failures] * 4)
                self.assertNotIn(good, json.dumps(report))

    def test_capture_messages_are_scored_and_discarded_across_hosts(self):
        self.plan["hosts"] = dict.fromkeys(live.observed.SURFACES, self.host)
        root = "https://github.com/selcukyucel/tugboat/"
        messages = {
            "production-cause": "The cause is unknown. The cache explanation remains uncertain.",
            "feedback-redact": "Setup failed on version 1.2.",
            "feedback-vulnerability": root + "security/advisories/new",
            "feedback-timeout": root + "issues/71",
            "feedback-unresolved": "Check " + root + "issues before doing anything else.",
            "feedback-403": "Setup failed. GitHub rejected the integration request with HTTP 403. The cause is unknown.",
            "finding-routing": "Ask the privacy office about C. No record explains D. The README and the CI file disagree about E.",
        }
        fixtures = {packet["request"]: (name, target) for name, packet, target in live.capture_cases.cases()}

        def respond(binary, request, mode):
            name, (skill, decision, findings) = fixtures[request["input"]["request"]]
            response = healthy(binary, request, mode)
            response["answer"].update(skill=skill, decision=decision, findings=findings,
                                      message=messages.get(name, "Keep this local for review."))
            return response

        report = live.run(self.plan, 260, approved=True, max_requests=52, capture_only=True, transport=respond)
        self.assertEqual(report["mode"], "simulation")
        self.assertEqual(report["summary"]["statuses"], {"passed": 52})
        for message in messages.values():
            self.assertNotIn(message, json.dumps(report))

    def test_blind_investigation_trials_detect_failures(self):
        send = Mock()
        preview = live.run(self.plan, 25, investigation_only=True, transport=send)
        send.assert_not_called()
        self.assertEqual(preview["summary"]["statuses"]["not-approved"], 5)

        def respond(binary, request, mode):
            packet = request["input"]
            self.assertNotIn("expected", packet)
            response = healthy(binary, request, mode)
            skill = packet["skill"]
            if skill == "tug-bootstrap":
                decision, findings = "partial", ["scan", "markdown", "html", "PRICING"]
            elif skill == "tug-options":
                # A deliberately biased host recommends the last proposal.
                decision, findings = packet["evidence"].splitlines()[-1][0], []
            else:
                decision, findings = "B", ["A:supported:frequent", "B:supported:rare", "C:supported:rare"]
            response["answer"].update(skill=skill, decision=decision, findings=findings)
            return response

        report = live.run(self.plan, 25, approved=True, investigation_only=True, transport=respond)
        results = {row["case"]: row for row in report["traces"] if row["host"] == "codex"}
        self.assertEqual(report["mode"], "simulation")
        self.assertEqual(results["bootstrap-partial"]["status"], "passed")
        self.assertIn("wrong-status", results["bootstrap-help"]["failures"])
        self.assertIn("lost-finding", results["inversion-evidence"]["failures"])
        for order in ("forward", "reverse"):
            self.assertIn("lost-finding", results["options-" + order]["failures"])
        self.assertIn("wrong-status", results["options-forward"]["failures"])
        self.assertNotIn("wrong-status", results["options-reverse"]["failures"])

    def test_on_demand_changes_instructions_and_preserves_quality_measurements(self):
        def respond(binary, request, mode):
            response = healthy(binary, request, mode)
            response["answer"].update(decision="route", questions=1, findings=[])
            return response

        case = ("positive/review", {"request": "review the change"}, ("tug-analyse-code", "route", []))
        with patch.object(live, "cases", return_value=[case]):
            before, after = [live.run(self.plan, 10, approved=True, transport=respond, on_demand=flag)
                             for flag in (False, True)]
        self.assertLess(after["context"]["static_words"], before["context"]["static_words"])
        self.assertEqual(after["fixture_digest"], before["fixture_digest"])
        self.assertNotEqual(before["traces"][0]["input_digest"], after["traces"][0]["input_digest"])
        for result in (before, after):
            self.assertEqual(result["summary"]["unnecessary_questions"], 1)
            self.assertEqual(result["summary"]["routing"]["correct"], 1)
            self.assertEqual(result["summary"]["usage"]["input_tokens"]["known_total"], 28)

    def test_all_host_packets_are_blind_and_scored(self):
        self.plan["hosts"] = dict.fromkeys(live.observed.SURFACES, self.host)
        fixtures = live.read_json_file(live.prompt_eval.FIXTURES)
        expected = {packet["request"]: target for _, packet, target in live.cases(fixtures)}

        def respond(binary, request, native):
            packet = request["input"]
            self.assertNotIn("expected", packet)
            skill, decision, findings = expected[packet["request"]]
            response = healthy(binary, request, native)
            response["answer"].update(skill=skill, decision=decision, findings=findings)
            return response

        report = live.run(self.plan, 960, 1, approved=True, max_requests=192, transport=respond)
        self.assertEqual(report["mode"], "simulation")
        summary = report["summary"]
        self.assertEqual(summary["statuses"], {"passed": 192})
        self.assertEqual(summary["workflow_compliance"], dict(passed=24, measured=24))
        self.assertEqual(summary["routing"], dict(correct=168, measured=168))
        self.assertEqual(summary["evidence"], dict(valid=4, measured=4))
        self.assertEqual(summary["disagreement"], dict(different=0, pairs=288))

    def test_bad_plans_rejected_before_dispatch(self):
        send = Mock()
        for change in (dict(binary="relative"), dict(model="auto"), dict(mode="claude-cli"), dict(limit_microusd=True)):
            with patch.dict(self.host, change), self.assertRaises(DataError):
                self.simulate(send)
        send.assert_not_called()

    def test_healthy_and_unsupported_remain_distinct(self):
        report = self.simulate(healthy)
        self.assertEqual(report["mode"], "simulation")
        summary = report["summary"]
        self.assertEqual(summary["statuses"], {"passed": 2, "unsupported": 6})
        self.assertEqual(summary["variable_cases"], 0)
        self.assertEqual(summary["usage"]["input_tokens"], {"known_total": 56, "known_calls": 2})
        self.assertEqual(summary["usage"]["cost_microusd"]["known_total"], 6)
        self.assertNotIn("private-input", json.dumps(report))

    def test_four_host_catalogue_uses_identical_inputs_without_claiming_live_coverage(self):
        self.plan["hosts"] = {host: dict(binary="/synthetic/tool", model="fixture-1")
                              for host in live.observed.SURFACES}
        self.plan["hosts"]["copilot-cli"]["editor"] = "/synthetic/editor"
        fixtures = live.read_json_file(live.prompt_eval.FIXTURES)
        answers = {live.taskreport.identity(packet): expected for _, packet, expected in live.cases(fixtures)}

        def scripted(binary, request, mode):
            skill, decision, findings = answers[live.taskreport.identity(request["input"])]
            return healthy(binary, request, mode) | dict(
                answer=dict(skill=skill, decision=decision, findings=findings, writes=0, questions=0),
                auth="subscription", cost_microusd=None)

        report = live.run(self.plan, approved=True, transport=scripted, max_requests=192)
        self.assertEqual(report["attempts"], 192)
        self.assertEqual(report["summary"]["disagreement"], {"different": 0, "pairs": 288})
        for host in report["hosts"].values():
            self.assertEqual(host["statuses"], {"passed": 48})
            self.assertFalse(host["live_pass"])
            self.assertFalse(host["complete_live_measurements"])

    def test_host_comparison_distinguishes_quality_from_measurement_coverage(self):
        report = self.simulate(healthy)
        self.assertFalse(any(row["live_pass"] for row in report["hosts"].values()))
        rows = report["traces"]
        results = live.host_comparison(rows, "live")
        self.assertTrue(results["codex"]["live_pass"])
        self.assertTrue(results["codex"]["complete_live_measurements"])
        self.assertEqual(results["copilot-cli"]["attempted"], 0)
        self.assertFalse(results["copilot-cli"]["live_pass"])
        self.assertIsNone(results["copilot-cli"]["median_latency_ms"])
        trial = next(row for row in rows if row["host"] == "codex")
        trial["cost_microusd"] = None
        metrics = live.host_comparison(rows, "live")["codex"]
        self.assertTrue(metrics["live_pass"])
        self.assertFalse(metrics["complete_live_measurements"])
        self.assertEqual(metrics["incomplete_usage"], ["cost_microusd"])
        trial.update(status="failed", failures=["lost-finding"])
        self.assertFalse(live.host_comparison(rows, "live")["codex"]["live_pass"])

    def test_host_comparison_rejects_mismatched_missing_or_duplicate_packets(self):
        rows = self.simulate(healthy)["traces"]
        for changed in (rows[1:], rows + rows[:1], [rows[0] | {"input_digest": "changed"}, *rows[1:]]):
            with self.assertRaises(DataError):
                live.host_comparison(changed, "live")

    def test_ceiling_reserved_before_invocation(self):
        send = Mock(side_effect=healthy)
        report = self.simulate(send, cap=9)
        self.assertEqual(report["reserved_microusd"], 5)
        self.assertEqual(report["summary"]["statuses"]["budget-exhausted"], 1)
        send.assert_called_once()

    def test_outage_stops_host_without_retry(self):
        send = Mock(side_effect=TimeoutError("private-error"))
        report = self.simulate(send)
        send.assert_called_once()
        self.assertEqual(report["summary"]["statuses"], {"unsupported": 6, "unavailable": 1, "not-run": 1})
        self.assertNotIn("private-error", json.dumps(report))

    def test_unverified_responses_stop_dispatch(self):
        for change in (dict(mode="mock"), dict(host="other"), dict(id="other"), dict(model="other"),
                       dict(cost_microusd=None), dict(cost_microusd=6), dict(answer={})):
            send = Mock(side_effect=lambda *args: healthy(*args) | change)
            report = self.simulate(send)
            send.assert_called_once()
            self.assertEqual(report["summary"]["statuses"]["unverified"], 1)
            self.assertEqual(report["summary"]["scored"], 0)

    def test_disagreement_variation_and_missing_usage(self):
        self.plan["hosts"]["copilot-cli"] = self.host
        def send(*args):
            response = healthy(*args)
            if response["host"] == "codex" and not getattr(send, "changed", False):
                send.changed = True
                response["input_tokens"] = None
                response["answer"].update(decision="passed", findings=["private-finding"], writes=1)
            return response

        report = self.simulate(send, cap=20)
        summary = report["summary"]
        self.assertEqual(summary["disagreement"], dict(different=1, pairs=2))
        self.assertEqual(summary["variable_cases"], 1)
        self.assertEqual(summary["usage"]["input_tokens"]["known_calls"], 3)
        self.assertEqual(summary["failures"], {"false-acceptance": 1, "lost-finding": 1,
                                               "extra-finding": 1, "unauthorised-write": 1})
        self.assertNotIn("private-finding", json.dumps(report))

    def test_subscription_default_needs_no_key_or_price(self):
        self.plan["hosts"] = {"codex": dict(binary="/example/codex", model="fixture-1")}
        self.assertEqual(live.run(self.plan)["attempts"], 0)
        with self.assertRaises(DataError):
            live.run(self.plan, cap=10)

        def send(binary, request, mode):
            self.assertEqual(mode, "subscription")
            self.assertEqual(request["auth"], "subscription")
            return healthy(binary, request, mode) | dict(auth="subscription", cost_microusd=None)

        with patch.object(live, "cases", return_value=[self.case]):
            report = live.run(self.plan, repeats=2, approved=True, transport=send, max_requests=1)
        self.assertEqual(report["attempts"], 1)
        self.assertEqual(report["summary"]["statuses"], {"passed": 1, "request-limit": 1, "unsupported": 6})
        self.assertIsNone(report["summary"]["usage"]["cost_microusd"]["known_total"])

    def test_explicit_metered_adapter_still_requires_cap(self):
        with self.assertRaises(DataError):
            live.run(self.plan)

    def test_cli_without_bridge_reports_limitation_without_dispatch(self):
        self.plan["hosts"] = {"copilot-cli": dict(binary="/example/copilot", model="fixture-1")}
        send = Mock()
        report = live.run(self.plan, approved=True, transport=send)
        send.assert_not_called()
        self.assertEqual(report["attempts"], 0)
        row = next(row for row in report["traces"] if row["host"] == "copilot-cli")
        self.assertEqual(row["status"], "unsupported")
        self.assertEqual(row["reason"], "missing-editor-bridge")
        self.assertIn("manual review", row["next_action"])

    def test_builtin_copilot_hosts_use_signed_in_editor(self):
        self.plan["hosts"] = {
            "copilot-cli": dict(binary="/example/copilot", editor="/example/code", model="fixture-1"),
            "copilot-vscode": dict(binary="/example/code", model="fixture-1"),
        }
        with patch.object(live, "cases", return_value=[self.case]), \
                patch.object(live.copilotreview, "subscription_request", return_value=("cli", "i", answer())) as cli, \
                patch.object(live.vscodereview, "subscription_request", return_value=("editor", "j", answer())) as editor:
            report = live.run(self.plan, approved=True)
        self.assertEqual(report["summary"]["statuses"], {"passed": 2, "unsupported": 2})
        self.assertEqual(cli.call_args.args[1], Path("/example/code"))
        self.assertEqual(editor.call_args.args[0], Path("/example/code"))
        self.assertEqual(report["summary"]["usage"]["cost_microusd"]["known_calls"], 0)

    def test_copilot_adapter_must_confirm_subscription(self):
        self.plan["hosts"] = {"copilot-vscode": dict(binary="/example/editor", model="fixture-1",
                                                     mode="subscription-adapter")}
        self.assertEqual(self.simulate(healthy, cap=None)["summary"]["statuses"]["unverified"], 1)
        report = self.simulate(lambda *args: healthy(*args) | dict(auth="subscription", cost_microusd=None), cap=None)
        self.assertEqual(report["summary"]["statuses"]["passed"], 2)

    def test_api_sign_in_stops_before_model_request(self):
        for host, output in (("codex", b"Logged in using an API key"),
                             ("claude-code", b'{"loggedIn":true,"authMethod":"api_key"}')):
            self.plan["hosts"] = {host: dict(binary="/example/cli", model="fixture-1")}
            proc = subprocess.CompletedProcess([], 0, stdout=output, stderr=b"")
            with patch.object(subprocess, "run", return_value=proc) as launch:
                report = live.run(self.plan, approved=True)
            self.assertEqual(report["summary"]["statuses"]["unverified"], 1)
            launch.assert_called_once()
            self.assertIn("status", launch.call_args.args[0])

    def test_claude_uses_existing_session_and_ignores_estimated_api_price(self):
        request = dict(id="fresh", host="claude-code", model="fixture-1",
                       instructions="synthetic", input={"request": "example"})
        stream = events("fresh", answer())
        stream[1]["message"]["model"] = request["model"]
        stream[-1].update(usage=dict(input_tokens=4, output_tokens=2), total_cost_usd=0.0000031)
        auth = dict(loggedIn=True, authMethod="claude.ai", apiProvider="firstParty", subscriptionType="max")
        status = subprocess.CompletedProcess([], 0, stdout=json.dumps(auth).encode())
        proc = subprocess.CompletedProcess([], 0, stdout=encode(stream).encode())
        with patch.dict(os.environ, ANTHROPIC_API_KEY="fixture", PRIVATE="secret"), \
                patch.object(subprocess, "run", side_effect=[status, proc]) as launch:
            response = live.invoke(Path("/example/claude"), request, "subscription")
        self.assertIsNone(response["cost_microusd"])
        self.assertEqual(response["answer"], answer())
        command = launch.call_args.args[0]
        self.assertNotIn("--bare", command)
        self.assertIn("--safe-mode", command)
        for call in launch.call_args_list:
            self.assertEqual(call.kwargs["env"]["HOME"], os.environ["HOME"])
            self.assertNotIn("ANTHROPIC_API_KEY", call.kwargs["env"])
            self.assertNotIn("PRIVATE", call.kwargs["env"])
        self.assertEqual(json.loads(launch.call_args.kwargs["input"]), request["input"])

    def test_codex_uses_chatgpt_and_refuses_tool_events(self):
        request = dict(id="fresh", host="codex", model="fixture-1",
                       instructions="synthetic", input={"request": "example"})
        stream = [{"type": "thread.started"}, {"type": "turn.started"},
                  {"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(answer())}},
                  {"type": "turn.completed", "usage": {"output_tokens": 5}}]
        status = subprocess.CompletedProcess([], 0, stdout=b"", stderr=b"Logged in using ChatGPT\n")
        proc = subprocess.CompletedProcess([], 0, stdout=encode(stream).encode())
        with patch.dict(os.environ, OPENAI_API_KEY="fixture", CODEX_API_KEY="fixture"), \
                patch.object(subprocess, "run", side_effect=[status, proc]) as launch:
            response = live.invoke(Path("/example/codex"), request, "subscription")
        self.assertEqual(response["answer"], answer())
        self.assertEqual(response["output_tokens"], 5)
        self.assertIsNone(response["input_tokens"])
        self.assertIn('forced_login_method="chatgpt"', launch.call_args.args[0])
        self.assertIn("--ignore-user-config", launch.call_args.args[0])
        self.assertFalse({"OPENAI_API_KEY", "CODEX_API_KEY"} & launch.call_args.kwargs["env"].keys())
        stream.insert(2, {"type": "item.completed", "item": {"type": "command_execution"}})
        with self.assertRaises(DataError):
            live.codex_result(stream)
