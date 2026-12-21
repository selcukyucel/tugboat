"""Offline tests of guide selection, review evidence and scoring. No model calls."""

import unittest

import prompt_live
import review_cases
from tugboat import guidance, observed, reviewcontract
from tugboat.errors import DataError


def response(packet):
    scope = packet["scope"]
    request = scope["request"]
    path, = request["paths"]
    return dict(schema=reviewcontract.RESPONSE, run=request["run"], candidate=request["candidate"],
                request_digest=scope["request_digest"], complete=True, reason=None, findings=[], feature_flags=[],
                coverage=[dict(path=path, status="inspected", source="diff", reason="Checked changed lines.")])


EXAMPLES = {
    "Payments.swift": ("Duplicate charge", "UUID() creates a fresh key for every attempt.", "A retry charges twice."),
    "AsyncLoad.kt": ("Lost cancellation", "The catch handles every Exception.", "The caller sees success."),
    "ProfileView.swift": ("Stale profile", "show(profile) runs without the currentID check.", "The wrong user appears."),
    "Api.py": ("Missing id", "Only user_id remains in the response.", "Existing clients fail with KeyError."),
    "FeeTests.swift": ("Vacuous assertion", "XCTAssertEqual(fee, fee) compares fee with itself.", "The test always passes."),
}


def finding(answer):
    path = answer["coverage"][0]["path"]
    title, evidence, impact = EXAMPLES[path]
    return dict(id="F1", path=path, revision=answer["candidate"], line=1,
                kind="test" if path == "FeeTests.swift" else "defect", severity="high", confidence="likely",
                title=title, detail=title, evidence=evidence, impact=impact,
                limitations=None, next_check="Replay input.", rule=None, mode=None)


def simulate(transport):
    plan = dict(team_revision="c" * 40, hosts={host: dict(binary="/fixture", model="fixture") for host in observed.SURFACES})
    plan["hosts"]["copilot-cli"]["editor"] = "/fixture/editor"
    return prompt_live.run(plan, approved=True, transport=transport, review_only=True)


class InvestigationTests(unittest.TestCase):
    def test_select_only_matching_topics(self):
        self.assertEqual(set(guidance.review_guides(["Copy.strings"], "-Payment complete\n+Payment successful")), {"investigation"})
        self.assertEqual(set(guidance.review_guides(["Payments/Copy.strings"], "+Payment successful")), {"investigation"})
        mixed = "diff --git a/Auth/strings.xml b/Auth/strings.xml\n+payment\ndiff --git a/A.swift b/A.swift\n+await load()"
        self.assertEqual(set(guidance.review_guides(["Auth/strings.xml", "A.swift"], mixed)), {"investigation", "async"})
        self.assertEqual(set(guidance.review_guides(["CheckoutView.swift"], "+await trackEvent()")),
                         {"investigation", "payments", "ui", "async", "analytics"})
        self.assertEqual(set(guidance.review_guides(["Database/Migration.sql", "Auth/SharedModel.kt", "API/Package.swift"])),
                         {"investigation", "migrations", "authentication", "models", "api", "dependencies"})
        self.assertEqual(set(guidance.review_guides(["A.swift"], "-charge()\n+save()\n token")),
                         {"investigation", "payments"})

    def test_open_question_does_not_replace_incomplete_coverage(self):
        _, packet, _ = next(review_cases.cases())
        request = packet["scope"]["request"]
        answer = response(packet)
        question = dict(path=request["paths"][0], question="Can the provider deduplicate?",
                        next_check="Inspect the unavailable provider contract.")
        answer.update(complete=False, reason="Provider contract unavailable.", questions=[question])
        answer["coverage"][0].update(status="partial", reason=question["next_check"])
        self.assertEqual(reviewcontract.validate_response(request, answer), [])
        self.assertEqual(reviewcontract.capture(request, answer)["response"]["questions"], [question])
        for patch in ({"path": "other"}, {"next_check": ""}, {"private_reasoning": "text"}):
            with self.assertRaises(DataError):
                reviewcontract.validate_response(request, answer | {"questions": [question | patch]})

    def test_all_seeds_controls_and_unrelated_findings(self):
        for name, packet, (_, pattern) in review_cases.cases():
            with self.subTest(name=name):
                answer = response(packet)
                request = packet["scope"]["request"]
                if pattern:
                    answer["findings"] = [finding(answer)]
                self.assertEqual(review_cases.score(answer, request, pattern), [])
                if pattern:
                    for change in ({"evidence": "Log call includes user id"},
                                   {"title": "Privacy", "detail": "Logs expose user id", "impact": "Data disclosure"}):
                        answer["findings"] = [finding(answer) | change]
                        self.assertEqual(review_cases.score(answer, request, pattern), ["extra-finding", "lost-finding"])
                unrelated = finding(answer) | dict(title="Logs expose user id", detail="Privacy issue",
                                                   evidence="Log call includes user id", impact="Data disclosure")
                answer["findings"] = [unrelated]
                self.assertEqual(review_cases.score(answer, request, pattern),
                                 ["extra-finding", "lost-finding"] if pattern else ["extra-finding"])

    def test_comparison_detects_different_evidence_questions_and_next_checks(self):
        def transport(binary, request, mode):
            answer = response(request["input"])
            item = finding(answer)
            question = dict(path=item["path"], question="Is retry enabled?", next_check="Inspect configuration.")
            if request["host"] == "codex":
                item["evidence"] += " The key changed."
            elif request["host"] == "claude-code":
                question["question"] = "Is the user signed in?"
            elif request["host"] == "copilot-cli":
                question["next_check"] = "Inspect the timeout."
            answer.update(findings=[item], questions=[question])
            return dict(id=request["id"], host=request["host"], model=request["model"], mode="live",
                        auth="subscription", answer=answer)

        result = simulate(transport)
        self.assertEqual(result["summary"]["disagreement"], {"different": 60, "pairs": 60})
        self.assertNotIn("The key changed.", str(result["traces"]))
        self.assertNotIn("Is retry enabled?", str(result["traces"]))

    def test_equivalent_findings_ignore_local_ids_and_order(self):
        _, packet, _ = next(review_cases.cases())
        answer = response(packet)
        first = finding(answer)
        second = first | {"id": "F2", "severity": "low", "confidence": "certain"}
        answer["findings"] = [first, second]
        reordered = answer | {"findings": [second | {"id": "F3"}, first | {"id": "F4"}]}
        self.assertEqual(review_cases.decision(answer), review_cases.decision(reordered))

    def test_misses_and_false_positives_on_each_host(self):
        def transport(binary, request, mode):
            packet = request["input"]
            answer = response(packet)
            path = answer["coverage"][0]["path"]
            self.assertIn("investigation", packet["material"]["review_guides"])
            self.assertIn("Omit private reasoning", request["instructions"])
            # Deliberately miss both payment variants and flag every other variant.
            if path != "Payments.swift":
                answer["findings"].append(finding(answer))
            return dict(id=request["id"], host=request["host"], model=request["model"], mode="live",
                        auth="subscription", answer=answer)

        result = simulate(transport)
        self.assertEqual(result["mode"], "simulation")
        self.assertEqual(result["summary"]["scored"], 40)
        self.assertEqual(result["summary"]["failures"], {"lost-finding": 4, "extra-finding": 16})
        self.assertEqual(result["summary"]["disagreement"], {"different": 0, "pairs": 60})
