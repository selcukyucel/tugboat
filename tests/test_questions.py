"""Independent story questions, including real signed publication between two local clones."""

import json
import os
from datetime import datetime, timedelta, timezone
from unittest import mock

from tugboat import brief, checkrun, hook, publish, questionstate, records, recordstore, recordverify, stories, taskstate
from tugboat.errors import DataError, TugError

from test_checkpoint import CheckpointCase
from test_init import ANDROID_FILES, TEAM, InitCase, to_contract_2
from test_verify_helpers import push_signed
from test_knowledge import GITHUB_TOKEN
from test_stories import JIRA
from test_taskresume import HandoverCase
from test_taskstart import KEY, StartCase

TASK = {"tracker": "github-projects", "key": KEY}
REPO = "acme/shop-ios"
OTHER = "acme/shop-android"
PRODUCT = ("--text", "Show an estimated fee?", "--owner", "Product", "--scope", "Fee label", "--reason", "Pricing is late.")
TAX = ("--text", "How should we round tax?", "--owner", "Engineering", "--scope", "Tax calculation", "--reason", "Two rates differ.")
ANSWER = "Show the actual fee only."


class Commands:
    def question(self, *args, repo=None):
        code, out, err = self.tug(repo or self.ios, "question", *args)
        self.assertEqual((code, err), (0, ""), out)
        return out

    def open_question(self, fields=PRODUCT, key=KEY):
        return self.question("open", key, *fields).split()[3]


class QuestionTests(Commands, StartCase):
    def test_before_claim_and_after_compaction(self):
        product = self.open_question()
        tax = self.open_question(TAX)
        self.assertIsNone(taskstate.load(self.address, TASK, REPO).state)
        self.assertEqual(self.tug(self.ios, "task", "resume", KEY)[0], 1)
        self.assertIn("Outstanding questions: 2", brief.build(self.ios, self.address))
        self.assertIn("Outstanding questions: 2", self.start_cli(KEY, "--session", "chat", "--surface", "claude-code")[1])
        self.question("respond", KEY, product, "--answer", ANSWER)
        checkrun.record(self.ios, self.address, [checkrun.Outcome("build", "passed", None, 3, None)])
        data = {"cwd": os.fspath(self.ios), "session_id": "chat", "transcript_path": "/tmp/t.jsonl"}
        self.assertTrue(hook.pre_compact(json.dumps(data)))
        text = hook.after_compaction(data)
        for expected in (tax, "Engineering", "Tax calculation", "Two rates differ.", "Outstanding questions: 1", "checks-run"):
            self.assertIn(expected, text)
        self.assertNotIn(product, self.question("list"))
        self.assertIn(product, self.question("list", KEY, "--all"))
        self.assertIn(ANSWER, self.question("show", KEY.upper(), product))
        self.assertIn("summary", self.question("show", KEY, tax))
        self.assertIn("Outstanding questions: 1", self.start_cli(KEY)[1])

    def test_wrong_key_secrets_and_ambiguous_replies_write_nothing(self):
        identifier = self.open_question()
        for args in (("open", "acme/shop-ios#123", *PRODUCT), ("open", KEY, *PRODUCT, "--repo", "acme/other"),
                     ("open", KEY, *PRODUCT[:-1], GITHUB_TOKEN), ("respond", "acme/shop-ios#2", identifier, "--answer", ANSWER),
                     ("respond", KEY, identifier, "--answer", "yes"), ("respond", KEY, identifier, "--answer", GITHUB_TOKEN),
                     ("open", KEY, *PRODUCT, "--login", "sam-dev")):
            with self.subTest(args=args):
                code, out, err = self.tug(self.ios, "question", *args)
                self.assertEqual((code, out), (1, ""))
                self.assertNotIn(GITHUB_TOKEN, err)
                self.assertNotIn("internal error", err)
        self.assertEqual(len(self.mine()), 1)

    def test_contract_versions_and_older_reader(self):
        identifier = self.open_question()
        original = self.mine()[0]
        self.assertEqual(original["schema"], "tug.report/6")
        with mock.patch.dict(records.VERSIONS, report=5), self.assertRaises(records.NewerSchema):
            records.validate_record(original)
        for change in ({"schema": "tug.report/1"}, {"report": "checks"}, {"question": {**original["question"], "step": "started"}},
                       {"question": {**original["question"], "repos": [OTHER]}}):
            with self.assertRaises(DataError):
                records.validate_record({**original, **change})
        to_contract_2(self)
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        self.question("respond", KEY, identifier, "--answer", ANSWER)
        response = next(r for r in self.mine() if r["question"]["action"] == "respond")
        self.assertEqual((response["schema"], response["tool"]), ("tug.report/7", "tugboat"))
        self.assertIn("(answered)", self.question("show", KEY, identifier))

    def test_duplicate_delivery_partial_history_and_scope(self):
        identifier = self.open_question()
        self.question("respond", KEY, identifier, "--answer", ANSWER)
        items = recordstore.read_all(self.address).records
        full = questionstate.compute(items, REPO)
        self.assertEqual(questionstate.compute([*items, *reversed(items)], REPO), full)
        self.assertEqual(full[0].status, "answered")
        self.assertEqual(questionstate.compute(items, OTHER), [])
        self.assertEqual(questionstate.compute(items, REPO, task={**TASK, "key": "acme/shop-android#311"}), [])
        self.assertEqual(questionstate.compute(items, REPO, partial=True)[0].status, "unverified")
        incomplete = recordverify.Checked(recordstore.Listing(items, (), True), ())
        with mock.patch.object(recordverify, "load", return_value=incomplete):
            self.assertIn("Partial history", self.question("list"))
            self.assertIn("(unverified)", self.question("show", KEY, identifier))
        self.assertEqual(self.tug(self.ios, "question", "respond", KEY, identifier, "--answer", "Other answer")[0], 1)

    def test_a_bad_signature_cannot_answer_a_question(self):
        identifier = self.open_question()
        opening = self.mine()[0]
        publish.publish(self.address, publish.plan(self.address))
        other = {**opening, "author": "other-dev", "id": records.new_id(),
                 "question": {"action": "respond", "question_id": identifier, "repos": [REPO], "answer": "Untrusted content."}}
        push_signed(self, other, self.key)
        recordverify.fetch(self.address)
        shown = self.question("show", KEY, identifier)
        self.assertIn("Partial history", shown)
        self.assertIn("(open)", shown)
        self.assertNotIn("Untrusted content", shown)
        self.assertIn(identifier, brief.build(self.ios, self.address))

    def test_a_missing_copy_cannot_hide_a_conflicting_response(self):
        identifier = self.open_question()
        self.question("respond", KEY, identifier, "--answer", ANSWER)
        publish.publish(self.address, publish.plan(self.address))
        first = next(r for r in self.mine() if r["question"]["action"] == "respond")
        second = {**first, "id": records.new_id(), "question": {**first["question"], "answer": "Use estimates."}}
        path = push_signed(self, second, self.key)
        recordverify.fetch(self.address)
        self.assertIn("(conflict)", self.question("show", KEY, identifier))
        (self.store / path).unlink()
        self.assertIn("(unverified)", self.question("show", KEY, identifier))
        self.assertIn(identifier, self.question("list", KEY))

    def test_summary_failure_keeps_the_claim(self):
        self.assertEqual(self.start_cli(KEY)[0], 0)
        self.open_question()
        with mock.patch("tugboat.questions._write", side_effect=TugError("summary failed")):
            code, _, err = self.tug(self.ios, "task", "release", KEY, "--reason", "Away.", "--next", "Check fees.")
        self.assertEqual(code, 1)
        self.assertIn("summary failed", err)
        state = taskstate.load(self.address, TASK, REPO).state
        self.assertIsNone(state.handover)
        self.assertEqual([claim.author for claim in state.claims], ["pat-dev"])

    def test_locally_edited_answer_is_no_longer_verified(self):
        identifier = self.open_question()
        self.question("respond", KEY, identifier, "--answer", ANSWER)
        publish.publish(self.address, publish.plan(self.address))
        answer = next(item for item in recordverify.load(self.address).listing.records if item.record["question"]["action"] == "respond")
        file = self.store / answer.path
        file.chmod(0o644)
        file.write_text(file.read_text().replace(ANSWER, "Edited response."))
        self.assertIn(identifier, self.question("list", KEY))
        self.assertNotIn("Edited response", self.question("show", KEY, identifier))
        self.assertIn("differs from the signed revision", recordverify.load(self.address).unverified[0].reason)

    def test_shared_and_private_scope_on_two_app_repositories(self):
        android = self.app("android", ANDROID_FILES, OTHER)
        self.ok(android, "--yes", "--team-repo", TEAM)
        self.merge()
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        self.assertEqual(self.tug(android, "sync")[0], 0)
        shared = self.open_question((*PRODUCT, "--repo", OTHER))
        local = self.open_question(TAX)
        self.assertIn(shared, self.question("list", KEY, repo=android))
        self.assertNotIn(local, self.question("list", KEY, repo=android))
        self.assertEqual(self.tug(android, "question", "respond", KEY, local, "--answer", ANSWER)[0], 1)
        self.question("respond", KEY, shared, "--answer", ANSWER, repo=android)
        self.assertIn(ANSWER, self.question("show", KEY, shared))
        self.assertNotIn(shared, self.question("list", KEY))
        self.assertIn(local, self.question("list", KEY))

    def test_retention_warning_then_missing_context(self):
        identifier = self.open_question()
        self.question("respond", KEY, identifier, "--answer", ANSWER)
        current = datetime.now(timezone.utc)
        boundary = taskstate.cutoff(current)
        items = recordstore.read_all(self.address).records
        opening = next(i for i in items if i.record["id"] == identifier)
        recent = opening._replace(record={**opening.record, "at": (boundary + timedelta(days=10)).isoformat()})
        pending = questionstate.compute([recent], REPO)
        self.assertIn("within 30 days", " ".join(questionstate.summary(pending, at=current)))
        old = opening._replace(record={**opening.record, "at": (boundary - timedelta(seconds=1)).isoformat()})
        kept, expired = taskstate.within_window([old, *(item for item in items if item != opening)], current)
        self.assertEqual(expired, 1)
        missing = questionstate.compute(kept, REPO)
        self.assertEqual(missing[0].status, "unverified")
        self.assertIsNone(missing[0].details)

    def test_interrupted_publish_is_retried_without_rewriting_the_question(self):
        identifier = self.open_question()
        block = self.remote / "hooks" / "pre-receive"
        block.write_text("#!/bin/sh\nexit 1\n")
        block.chmod(0o755)
        with self.assertRaises(TugError):
            publish.publish(self.address, publish.plan(self.address), sleep=lambda _: None)
        block.unlink()
        self.assertIn(identifier, self.question("list", KEY))
        publish.publish(self.address, publish.plan(self.address))
        self.assertEqual(len(self.on_branch()), 1)
        self.assertIn(identifier, self.on_branch()[0])


class JiraQuestions(Commands, InitCase):
    def test_jira_saved_story_before_claim(self):
        self.ok(self.ios, "--yes", "--team-repo", TEAM, "--tracker", "jira", "--approval", "owner")
        stories.save(self.address, stories.check(JIRA, "jira"))
        identifier = self.open_question((*PRODUCT, "--login", "pat-dev"), "SHOP-123")
        self.assertIn(identifier, self.question("list", "SHOP-123"))
        self.assertIn("Product", self.tug(self.ios, "status")[1])
        self.question("respond", "SHOP-123", identifier, "--answer", ANSWER, "--login", "pat-dev")
        self.assertIn("0 questions", self.question("list", "SHOP-123"))


class IndependentChoiceTests(Commands, CheckpointCase):
    def test_checkpoint_and_choice_do_not_answer_story_questions(self):
        self.reports()
        identifier = self.open_question()
        self.assertEqual(self.cli("show")[0], 0)
        self.assertEqual(self.cli("choose", "pause", "--said", "Pause the work.")[0], 0)
        self.assertIn(identifier, self.text())
        self.assertIn("Paused by the developer", self.text())
        self.assertIn("summary", self.question("show", KEY, identifier))


class SharedQuestions(Commands, HandoverCase):
    def test_open_and_answered_questions_survive_handover_and_expiry(self):
        product = self.open_question()
        tax = self.open_question(TAX)
        self.question("respond", KEY, product, "--answer", ANSWER)
        code, out, err = self.task_cli(self.ios, "release", KEY, "--reason", "Away.", "--next", "Check tax.")
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn(tax, out)
        publish.publish(self.address, publish.plan(self.address))
        self.to_machine_b()
        code, out, err = self.task_cli(self.b, "resume", KEY)
        self.assertEqual((code, err), (0, ""), out)
        for text in (tax, "Engineering", "Tax calculation", "Two rates differ.", "Check tax.", "checks-run"):
            self.assertIn(text, out)
        self.assertNotIn(product, out)
        self.assertIn(ANSWER, self.question("show", KEY, product, repo=self.b))
        self.assertIn(tax, self.tug(self.b, "status")[1])
        items = recordverify.load(self.address).listing.records
        current = datetime.now(timezone.utc)
        old = (taskstate.cutoff(current) - timedelta(seconds=1)).isoformat()
        changed = [item if item.record.get("question", {}).get("action") == "summary"
                   else item._replace(record={**item.record, "at": old}) for item in items]
        kept, _ = taskstate.within_window(changed, current)
        self.assertEqual([(q.identifier, q.status) for q in questionstate.compute(kept, REPO)], [(tax, "open")])

    def test_concurrent_answers_remain_in_conflict_after_sync(self):
        identifier = self.open_question()
        publish.publish(self.address, publish.plan(self.address))
        self.to_machine_b()
        self.assertEqual(self.tug(self.b, "sync")[0], 0)
        self.question("respond", KEY, identifier, "--answer", "Use an estimate.", repo=self.b)
        self.use_home("home", TUG_MACHINE="pats-macbook")
        self.question("respond", KEY, identifier, "--answer", ANSWER)
        publish.publish(self.address, publish.plan(self.address))
        self.use_home("machine-b", TUG_MACHINE="sams-mac")
        publish.publish(self.address, publish.plan(self.address))
        self.assertEqual(self.tug(self.b, "sync")[0], 0)
        text = self.question("show", KEY, identifier, repo=self.b)
        for evidence in ("(conflict)", "sam-dev", "pat-dev", "Use an estimate.", ANSWER):
            self.assertIn(evidence, text)
        self.assertIn(identifier, self.question("list", repo=self.b))
