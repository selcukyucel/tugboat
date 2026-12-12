import json
import unittest
from datetime import date, datetime, timedelta, timezone

from tugboat import brief, profile, questionstate, storyreport, waiting
from tugboat.errors import DataError

from test_questions import Commands
from test_taskstart import KEY, StartCase

CALENDAR = {"schema": waiting.SCHEMA, "timezone": "Europe/London", "working_days": [1, 2, 3, 4, 5],
            "holidays": ["2026-12-28"], "review_after_days": 1}
FRIDAY = datetime(2026, 12, 25, 15, 30, tzinfo=timezone.utc)


def question():
    info = {"action": "open", "owner": "Product", "text": "Show an estimate?", "scope": "Label", "reason": "Pricing"}
    event = {"at": FRIDAY.isoformat(), "question": info}
    return questionstate.Question(KEY, "opening", "open", info, (event,))


class CalendarTests(unittest.TestCase):
    def test_weekend_holiday_and_local_midnight(self):
        self.assertEqual(waiting.due(FRIDAY, waiting.validate(CALENDAR)), date(2026, 12, 29))
        settings = waiting.validate({**CALENDAR, "timezone": "America/New_York"})
        early = datetime(2026, 12, 23, 2, tzinfo=timezone.utc)
        self.assertEqual(waiting.due(early, settings), date(2026, 12, 23))
        for change in ({"working_days": []}, {"working_days": [1, 1]}, {"holidays": ["2026-02-29"]},
                       {"timezone": "No/SuchZone"}, {"review_after_days": 0}):
            with self.subTest(change=change), self.assertRaises(DataError):
                waiting.validate({**CALENDAR, **change})

    def test_signed_date_reminder_never_closes_a_question(self):
        q = question()._replace(review_on=date(2026, 12, 29), deferred=True, status="pending")
        when = FRIDAY + timedelta(days=4)
        self.assertIn("Review due today", waiting.reminder(q, when))
        self.assertIn("Review overdue", waiting.reminder(q, when + timedelta(days=1)))
        self.assertEqual(waiting.reminder(q._replace(status="approved"), when), "")
        self.assertEqual(q.status, "pending")
        other = question()._replace(identifier="different")
        self.assertIn("opening", questionstate.summary([other, q], at=when)[-1])

    def test_summaries_do_not_restart_the_clock_or_invent_a_date(self):
        q = question()
        later = FRIDAY + timedelta(days=3)
        summary = {"question": {"action": "summary"}, "at": later.isoformat()}
        self.assertEqual(waiting.reminder(q._replace(events=(*q.events, summary)), later), "Waiting 3d 0h 0m.")
        self.assertIn("unknown", waiting.reminder(q._replace(events=(summary,)), later))


class LocalReminders(Commands, StartCase):
    def test_approved_calendar_and_scoped_standup(self):
        identifier = self.open_question()
        self.assertIn("Waiting", self.question("list", KEY))
        self.assertNotIn("Review scheduled", self.question("show", KEY, identifier))
        path = self.work / waiting.FILE
        path.write_text(json.dumps({**CALENDAR, "working_days": [1, 2, 3, 4, 5, 6, 7], "holidays": []}))
        self.git(self.work, "add", waiting.FILE)
        self.git(self.work, "commit", "--quiet", "-m", "Approve the review calendar")
        self.git(self.work, "push", "--quiet", "origin", "HEAD:main")
        self.assertEqual(self.tug(self.ios, "sync")[0], 0)
        before = self.mine()
        self.assertIn("Review scheduled", self.question("show", KEY, identifier))
        later = datetime.now(timezone.utc) + timedelta(days=3)
        self.assertIn("Review overdue", brief.build(self.ios, self.address, at=later))
        current = profile.load(self.address).profile
        data = {"tracker": "github-projects", "complete": True, "user": "pat-dev",
                "stories": [{"key": KEY, "status": "open", "assignees": ["pat-dev"], "links": []}]}
        text = storyreport.render(self.address, current, "standup", data, repo=self.ios)
        self.assertIn("Review scheduled", text)
        self.assertIn("Fee label", text)
        self.assertNotIn("Fee label", storyreport.render(self.address, current, "standup", {**data, "user": "lee"}, repo=self.ios))
        self.assertEqual(before, self.mine())
