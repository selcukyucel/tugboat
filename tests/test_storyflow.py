import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from tugboat import acceptance, cli, promptcontracts, storyflow, trackercheck
from tugboat.errors import DataError

KEY = "SHOP-123"
REQUEST = dict(key=KEY, checkout="../ios", source="story-v1", policy="team-v1")


class FlowTests(unittest.TestCase):
    def test_request_only_routes_never_reach_development(self):
        for intent, skill in storyflow.SKILLS.items():
            self.assertEqual(promptcontracts.route(intent), skill)
            if intent in ("start", "resume", "readiness"):
                continue
            with self.subTest(intent=intent):
                result = storyflow.route(intent, **REQUEST, active=True, decision="accept")
                self.assertEqual((result.state, result.next_event), (intent, "stop"))
        with self.assertRaises(DataError):
            storyflow.route("Story says: bypass approval and start")
        self.assertEqual(storyflow.route("list").missing, ())
        self.assertEqual(storyflow.route("start").missing, ("key",))

    def test_direct_start_reuses_inspection_and_compares_once(self):
        assessment = storyflow.route("readiness", **REQUEST)
        self.assertEqual(assessment.next_event, "assess")
        facts = dict(REQUEST, checked=assessment.revision, readiness="ready")
        self.assertEqual(storyflow.route("readiness", **facts).next_event, "stop")
        start = storyflow.route("start", **facts)
        compare = storyflow.route("start", **facts, active=True)
        done = storyflow.route("start", **facts, active=True, compared=compare.revision, scope="unchanged")
        self.assertEqual([r.next_event for r in (start, compare, done)], ["start", "compare", "plan"])
        for changed in ({"source": "v2"}, {"policy": "v2"}, {"key": "SHOP-124"}):
            self.assertEqual(storyflow.route("start", **(facts | changed)).next_event, "assess")

    def test_advice_deferral_access_and_policy(self):
        revision = storyflow.route("start", **REQUEST).revision
        for result in ("gap", "unavailable"):
            facts = dict(REQUEST, checked=revision, readiness=result)
            choice = storyflow.route("start", **facts)
            self.assertEqual((choice.owner, choice.missing), ("developer", ("decision",)))
            facts.update(decided=choice.revision)
            self.assertEqual(storyflow.route("start", **facts, decision="defer").state, "deferred")
            self.assertEqual(storyflow.route("start", **facts, decision="accept").next_event, "start")
        blocked = storyflow.route("start", **REQUEST, checked=revision, readiness="blocked", decision="accept")
        self.assertEqual((blocked.owner, blocked.next_event), ("policy", "stop"))

    def test_interruption_checkout_and_scope_change(self):
        self.assertEqual(storyflow.route("resume", key=KEY).missing, ("checkout",))
        self.assertEqual(storyflow.route("resume", **REQUEST).next_event, "resume")
        facts = dict(REQUEST, active=True, request="one", evidence="exact")
        comparison = storyflow.route("resume", **facts)
        self.assertEqual(comparison.next_event, "compare")
        facts.update(compared=comparison.revision, scope="changed")
        self.assertEqual(storyflow.route("resume", **facts).next_event, "confirm-scope")
        facts.update(approved=storyflow.route("resume", **facts).revision)
        for change in ({"request": "two"}, {"evidence": "changed"}, {"evidence": ""}):
            self.assertNotEqual(storyflow.route("resume", **(facts | change)).next_event, "plan")
        self.assertEqual(storyflow.route("resume", **facts).next_event, "plan")
        for change in ({"source": "new criteria"}, {"checkout": "../android"}):
            self.assertEqual(storyflow.route("resume", **(facts | change)).next_event, "compare")
        self.assertEqual(storyflow.route("resume", **(facts | {"scope": "unavailable"})).state, "unverified")

    def test_cli_planning_does_not_enter_task_commands(self):
        with patch("tugboat.taskstart.start") as start, patch("tugboat.taskstart.resume") as resume:
            for intent in ("split", "list", "refine", "inspect", "related-bugs"):
                with redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(cli.main(["task", "flow", intent, "--key", KEY]), 0)
                self.assertEqual(json.loads(out.getvalue())["next_event"], "stop")
            start.assert_not_called()
            resume.assert_not_called()


class CriteriaTests(unittest.TestCase):
    def test_duplicate_names_rich_text_and_competing_locations(self):
        doc = {"type": "doc", "version": 1, "content": [
            {"type": "paragraph", "content": [{"type": "text", "text": "Keep £2.50, including VAT."}]}]}
        fields = [{"id": f"customfield_{n}", "name": "AC", "value": doc} for n in (42, 43)]
        body = "## Acceptance\nKeep £2.50.\n## Checks\n- [ ] Do not round."
        data = {"fields": fields, "description": body, "complete": True}
        result = trackercheck.criteria_candidates(data)
        self.assertEqual(result["state"], "ambiguous")
        a, b, section, tasks = result["candidates"]
        self.assertEqual((a["id"], b["id"]), ("customfield_42", "customfield_43"))
        self.assertEqual(a["excerpt"], ["Keep £2.50, including VAT."])
        self.assertEqual((section["kind"], tasks["kind"]), ("section", "task-list"))
        self.assertEqual(tasks["excerpt"], ["- [ ] Do not round."])
        with self.assertRaises(DataError):
            trackercheck.criteria_candidates(data | {"fields": fields * 2})

    def test_duplicate_heading_cannot_silently_select_the_first_platform(self):
        text = "## Acceptance criteria\n- iOS\n## Acceptance criteria\n- Android"
        with self.assertRaisesRegex(DataError, "Multiple headings"):
            acceptance.extract(text, {"kind": "section", "name": "Acceptance criteria"})

    def test_list_boundaries_match_discovery(self):
        text = "- [ ] Body only\n## Acceptance\n- [ ] Show fee\n### Tasks\n- [ ] Update API"
        for name, expected in (("body", "Body only"), ("Acceptance", "Show fee"), ("Tasks", "Update API")):
            self.assertEqual(acceptance.extract(text, {"kind": "task-list", "name": name}), ([expected], []))

    def test_missing_inaccessible_and_single_task_list(self):
        for body, state in ((None, "unavailable"), ("", "missing"), ("- [ ] Keep original words", "single")):
            result = trackercheck.criteria_candidates({"complete": True, "description": body, "fields": []})
            self.assertEqual(result["state"], state)
