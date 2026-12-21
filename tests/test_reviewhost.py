"""The supervisor is simulated. The publisher, SSH signatures and checkpoint are real."""

import copy
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from tugboat import reviewhost, taskreport
from tugboat.errors import DataError
from test_acceptanceverify import assessment
import test_delegation
from test_securityreview import result


def observation(snapshot, prefix=""):
    body = test_delegation.receipt(snapshot, prefix)
    runs = body["runs"]
    runs["acceptance-verifier"]["result"] = assessment(snapshot)
    if "security-reviewer" in runs:
        runs["security-reviewer"]["result"] = result(snapshot["checks"][0])
    executions = {role: {"inputs": reviewhost.inputs(snapshot, role), "run": run} for role, run in runs.items()}
    executions["reviewer"]["analysis_digest"] = snapshot["evidence"][snapshot["analysis"]]["digest"]
    return {"schema": reviewhost.SCHEMA, "snapshot": snapshot, "implementer": body["implementer"], "executions": executions}


class PublisherTests(test_delegation.ReceiptCase):
    def setUp(self):
        super().setUp()
        self.commit_change("let authorised = true\n")
        self.snapshot = self.verification_inputs()
        self.root = self.tmp / "private"
        self.root.mkdir(mode=0o700)
        self.key.rename(self.root / "host-key")
        self.team = self.snapshot["team"]
        self.host = self.snapshot["host"]
        self.identifier = taskreport.identity(self.snapshot)
        self.file = self.root / (self.identifier + ".json")
        self.observed = observation(self.snapshot)
        self.save(self.observed)

    def save(self, data):
        self.file.touch(mode=0o600, exist_ok=True)
        self.file.write_text(json.dumps(data))

    def request(self, text):
        return subprocess.run([sys.executable, "-m", "tugboat.reviewhost", "--state", str(self.root),
                               "--surface", self.host, "--team", self.team],
                              input=text, capture_output=True, text=True, timeout=20)

    def test_snapshot_only_exchange_and_checkpoint(self):
        code, identifier, err = self.command("--request-id")
        self.assertEqual(code, 0, err)
        self.assertEqual(identifier.strip(), self.identifier)
        for invalid in (json.dumps(self.observed), identifier + "extra", "0" * 64):
            denied = self.request(invalid)
            self.assertEqual((denied.returncode, denied.stdout), (1, ""))
        reply = self.request(identifier)
        self.assertEqual(reply.returncode, 0, reply.stderr)
        self.assertEqual(self.request(identifier).stdout, reply.stdout)
        proof = self.tmp / "receipt.json"
        proof.write_text(reply.stdout)
        code, out, err = self.command("--file", str(proof))
        self.assertEqual(code, 0, err)
        self.assertIn("Security review: passed", out)
        self.assertIn("Acceptance verification: passed", out)
        self.assertIn("Recommended: leave the code unchanged", self.cli("show")[1])
        self.save(observation(self.snapshot, "later-"))
        with self.assertRaisesRegex(DataError, "different receipt"):
            reviewhost.publish(self.root, self.team, self.host, self.identifier)

    def test_reject_untrusted_or_inconsistent_observations(self):
        args = self.root, self.team, self.host, self.identifier
        for role, key, value in (("reviewer", "analysis_digest", "changed"),
                                 ("security-reviewer", "inputs", "changed"),
                                 ("acceptance-verifier", "inputs", "changed")):
            with self.subTest(role=role):
                changed = copy.deepcopy(self.observed)
                changed["executions"][role][key] = value
                self.save(changed)
                with self.assertRaises(DataError):
                    reviewhost.publish(*args)
        for key in ("read_only", "isolated"):
            changed = copy.deepcopy(self.observed)
            changed["executions"]["reviewer"]["run"][key] = False
            self.save(changed)
            with self.assertRaisesRegex(DataError, "separate read-only"):
                reviewhost.publish(*args)
        changed = copy.deepcopy(self.observed)
        changed["executions"]["acceptance-verifier"]["run"]["result"]["criteria"][0]["observation"] = "unsafe\ntext"
        self.save(changed)
        with self.assertRaisesRegex(DataError, "Unsafe acceptance"):
            reviewhost.publish(*args)
        self.save(self.observed)
        with self.assertRaisesRegex(DataError, "another team"):
            reviewhost.publish(self.root, "other", self.host, self.identifier)
        self.file.chmod(0o644)
        with self.assertRaisesRegex(DataError, "private"):
            reviewhost.publish(*args)
        target = self.file.rename(self.root / "other.json")
        target.chmod(0o600)
        self.file.symlink_to(target)
        with self.assertRaisesRegex(DataError, "private"):
            reviewhost.publish(*args)
        self.assertFalse((self.root / "receipts.sqlite").exists())

    def test_publisher_rechecks_private_key_before_returning_saved_receipts(self):
        key = self.root / "host-key"
        alias = self.root / "other"
        args = self.root, self.team, self.host, self.identifier
        first = None
        for cached in (False, True):
            with self.subTest(cached=cached), patch.object(subprocess, "run") as sign:
                key.chmod(0o640)
                with self.assertRaisesRegex(DataError, "private"):
                    reviewhost.publish(*args)
                key.chmod(0o600)
                alias.hardlink_to(key)
                with self.assertRaisesRegex(DataError, "additional links"):
                    reviewhost.publish(*args)
                alias.unlink()
                key.rename(alias)
                with self.assertRaises(FileNotFoundError):
                    reviewhost.publish(*args)
                key.symlink_to(alias)
                with self.assertRaisesRegex(DataError, "private"):
                    reviewhost.publish(*args)
                key.unlink()
                alias.rename(key)
                if cached:
                    self.assertEqual(reviewhost.publish(*args), first)
                sign.assert_not_called()
            if not cached:
                with patch.dict(os.environ, SSH_AUTH_SOCK="worker-socket", SSH_ASKPASS="worker-prompt"), \
                        patch.object(subprocess, "run", wraps=subprocess.run) as sign:
                    first = reviewhost.publish(*args)
                    sign.assert_called_once()
                    self.assertEqual(sign.call_args.kwargs["env"], {"SSH_ASKPASS_REQUIRE": "never"})
                    self.assertTrue(sign.call_args.kwargs["start_new_session"])

    def test_publisher_requires_private_state_owned_by_its_account(self):
        args = self.root, self.team, self.host, self.identifier
        self.root.chmod(0o750)
        with self.assertRaisesRegex(DataError, "private"):
            reviewhost.publish(*args)
        self.root.chmod(0o700)
        with patch.object(os, "geteuid", return_value=os.geteuid() + 1):
            with self.assertRaisesRegex(DataError, "owned by the publisher"):
                reviewhost.publish(*args)
            with self.assertRaisesRegex(DataError, "owned by the publisher"):
                reviewhost.record(self.root, self.team, self.host, self.observed)
        self.assertFalse((self.root / "receipts.sqlite").exists())

    def test_claims_survive_restarts_and_signing_errors_roll_back(self):
        key = self.root / "host-key"
        key.chmod(0o644)
        with self.assertRaisesRegex(DataError, "private"):
            reviewhost.publish(self.root, self.team, self.host, self.identifier)
        key.chmod(0o600)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.map(self.request, [self.identifier, self.identifier])
        self.assertEqual((first.returncode, second.returncode), (0, 0))
        self.assertEqual(first.stdout, second.stdout)
        self.snapshot["candidate"] = "f" * 40
        identifier = taskreport.identity(self.snapshot)
        self.file = self.root / (identifier + ".json")
        self.save(observation(self.snapshot))
        with self.assertRaisesRegex(DataError, "already used"):
            reviewhost.publish(self.root, self.team, self.host, identifier)


class RoutinePublisherTests(test_delegation.ReceiptCase):
    def test_policy_skip_does_not_create_a_security_run(self):
        snapshot = self.verification_inputs()
        root = self.tmp / "publisher"
        root.mkdir(mode=0o700)
        self.key.rename(root / "host-key")
        identifier = taskreport.identity(snapshot)
        file = root / (identifier + ".json")
        file.touch(mode=0o600)
        file.write_text(json.dumps(observation(snapshot)))
        proof = json.loads(reviewhost.publish(root, snapshot["team"], snapshot["host"], identifier))
        self.assertCountEqual(proof["receipt"]["runs"], ["reviewer", "acceptance-verifier"])
        code, _, err = self.submit(proof)
        self.assertEqual(code, 0, err)
        shown = self.cli("show")[1]
        self.assertIn("Security review skipped by policy", shown)
        self.assertIn("Recommended: leave the code unchanged", shown)
