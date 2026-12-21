"""The host can forward partial evidence without certifying an interrupted invocation."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_claudereview import encode, events

from tugboat import claudereview, reviewcontract, reviewworker, taskreport
from tugboat.errors import DataError


class ContractTests(unittest.TestCase):
    def setUp(self):
        home = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict("os.environ", TUG_HOME=home))
        self.request = {
            "schema": reviewcontract.REQUEST, "run": "20261221T101530Z-3f9a1c2b7d4e",
            "task": {"key": "TASK-1"}, "base": "a" * 40, "candidate": "b" * 40, "revision": "c" * 40,
            "reviewer": "reviewer", "prompt": "d" * 64, "paths": ["old.swift", "new.swift"],
            "deleted": ["old.swift"], "truncated": False, "binary": [], "rules": {"IOS-001": "required"},
            "decisions": [], "feature_flags": [],
        }
        self.response = {
            "schema": reviewcontract.RESPONSE, "request_digest": taskreport.identity(self.request),
            "run": self.request["run"], "candidate": self.request["candidate"],
            "complete": False, "reason": "Review interrupted", "feature_flags": [],
            "coverage": [
                {"path": "old.swift", "source": "diff", "status": "partial", "reason": "Only checked deletion"},
                {"path": "new.swift", "source": "none", "status": "omitted", "reason": "No time"},
            ],
            "findings": [{
                "id": "F1", "title": "Lost validation", "detail": "Removed the guard.", "severity": "high",
                "rule": "IOS-001", "kind": "rule", "mode": "required", "confidence": "likely",
                "evidence": "Guard removed", "impact": "Invalid input accepted", "path": "old.swift",
                "revision": self.request["base"], "line": 42, "limitations": "New file unavailable",
                "next_check": "Check the replacement guard.",
            }],
        }

    def test_two_processes_cannot_reserve_the_same_run(self):
        from concurrent.futures import ThreadPoolExecutor

        script = """
from tugboat.reviewworker import _claim
from tugboat.errors import DataError
try:
    _claim(("attempt", "reviewer", "same-run"))
except DataError as error:
    if "repeated" not in str(error):
        raise
    print("duplicate")
else:
    print("reserved")
"""
        def reserve(_):
            return subprocess.check_output([sys.executable, "-c", script], text=True, timeout=20).strip()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(reserve, range(2)), ["reserved", "duplicate"])
        self.assertEqual(reserve(None), "duplicate")
        reviewworker._claim(("attempt", "reviewer", "fresh-run"))

    def test_dependency_paths_are_bounded_unique_app_files(self):
        request = self.request
        for paths in (["../secrets"], [".git/config"], [".tugboat/team/private"], ["a", "a"], "a", [str(i) for i in range(101)]):
            with self.subTest(paths=paths), self.assertRaises(DataError):
                reviewcontract.validate_request(request | {"dependencies": paths}, request["task"],
                                                request["candidate"], request["revision"])

    def test_unrelated_path_is_not_evidence(self):
        self.response["findings"][0]["path"] = "unrelated.swift"
        with self.assertRaisesRegex(DataError, "outside inspected paths"):
            reviewcontract.validate_response(self.request, self.response)

    def test_deleted_location_and_rule_mode(self):
        self.assertEqual(reviewcontract.validate_response(self.request, self.response), [])
        for change in ({"revision": self.request["candidate"]}, {"mode": "advisory"}, {"severity": "low"},
                       {"path": "new.swift"}, {"confidence": "guaranteed"}, {"severity": "high "}):
            with self.subTest(change=change), self.assertRaises(DataError):
                reviewcontract.validate_response(self.request, self.response | {"findings": [self.response["findings"][0] | change]})

    def test_missing_or_shared_actor_requires_manual_review(self):
        identity = {"context": "dev-c", "invocation": "dev-i", "actor": "dev"}
        with self.assertRaisesRegex(reviewworker.ManualReviewRequired, "manual review"):
            claudereview.Supervisor(Path("/opt/claude"), Path("."), identity, {"reviewer": "dev"})
        worker = claudereview.Supervisor(Path("/opt/claude"), Path("."), identity, {})
        with self.assertRaisesRegex(reviewworker.ManualReviewRequired, "manual review"):
            worker.run({"roles": ["reviewer"]}, "reviewer", "role", {})

    def test_subscription_failure_offers_manual_review_without_receipt(self):
        request = self.request
        scope = {key: request[key] for key in ("task", "base", "candidate", "revision")}
        scope.update(review_request=request, definitions={"reviewer": request["prompt"]}, checks=["check"])
        worker = claudereview.Supervisor(Path("/opt/claude"), Path("."),
                                         {"context": "dev-c", "invocation": "dev-i", "actor": "dev"},
                                         {"reviewer": "other"})
        with patch.object(reviewworker, "_material", return_value={"paths": request["paths"]}), \
                patch.object(reviewworker.reviewhost, "inputs", return_value="fixture"), \
                patch.object(claudereview.subscriptions, "check_session", side_effect=DataError("No subscription.")), \
                patch("subprocess.run") as launch:
            with self.assertRaisesRegex(reviewworker.ManualReviewRequired, "manual review"):
                worker.run(scope, "reviewer", "instructions", {})
            launch.assert_not_called()
            with self.assertRaisesRegex(DataError, "Missing confirmed"):
                worker.confirmation()
            with self.assertRaisesRegex(DataError, "repeated"):
                worker.run(scope, "reviewer", "instructions", {})

    def test_timeout_preserves_complete_message_without_confirming_execution(self):
        self.response.update(complete=True, reason=None)
        for row in self.response["coverage"]:
            row.update(status="inspected", source="diff", reason="Read diff")
        self.check_interrupted()

    def test_timeout_preserves_partial_message_without_a_receipt_or_second_attempt(self):
        self.check_interrupted()

    def check_interrupted(self):
        request = self.request
        scope = {key: request[key] for key in ("task", "base", "candidate", "revision")}
        scope.update(review_request=request, definitions={"reviewer": request["prompt"]}, checks=["check"], roles=["reviewer"])
        worker = claudereview.Supervisor(Path("/opt/claude"), Path("."),
                                         {"context": "dev-c", "invocation": "dev-i", "actor": "dev"},
                                         {"reviewer": "other"})

        def timeout(args, **kwargs):
            session = args[args.index("--session-id") + 1]
            self.assertEqual(json.loads(kwargs["input"])["scope"]["request"], request)
            raise subprocess.TimeoutExpired("claude", 1200, output=encode(events(session, self.response)[:-1]).encode())

        with patch.object(reviewworker, "_material", return_value={"paths": request["paths"]}), \
                patch.object(reviewworker.reviewhost, "inputs", return_value="fixture"), patch("subprocess.run", side_effect=timeout), \
                patch.object(claudereview.subscriptions, "check_session"):
            self.assertEqual(worker.run(scope, "reviewer", "instructions", {}), self.response)
            with self.assertRaisesRegex(DataError, "repeated"):
                worker.run(scope, "reviewer", "instructions", {})
            replacement = claudereview.Supervisor(worker.binary, worker.repo, worker.implementer, worker.actors)
            with self.assertRaisesRegex(DataError, "repeated"):
                replacement.run(scope, "reviewer", "instructions", {})
            with self.assertRaisesRegex(DataError, "Missing confirmed"):
                worker.confirmation()
            with self.assertRaisesRegex(DataError, "Missing required executions"):
                worker.observation(scope, {})
