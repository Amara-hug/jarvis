"""Offline checks with simulated calendar days and a disposable database."""
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from jarvis.config import config
from jarvis.memory.long_term import LongTermMemory
from jarvis.proactive import ReviewTask, decide, poll, preferences, review
from jarvis.orchestrator import route_intent


class ProactiveTests(unittest.TestCase):
    now = datetime(2026, 4, 6, 9, 2)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        setting = patch.object(config, "SQLITE_PATH", str(Path(temp.name) / "jarvis.db"))
        setting.start()
        self.addCleanup(setting.stop)
        self.db = LongTermMemory()
        self.addCleanup(self.db._get_conn().close)

    def seed(self, days=(1, 2, 3), message="晨会", hour=9):
        for offset in days:
            when = self.now.replace(hour=hour) - timedelta(days=offset)
            self.db.create_reminder(message, when.timestamp())
        self.db.get_due_reminders(self.now.timestamp())

    def enable(self, **changes):
        return preferences(self.db, changes, now=self.now)

    def test_default_off_no_mining_or_automatic_messages(self):
        self.seed()
        self.assertFalse(preferences(self.db)["daily_enabled"])
        self.assertFalse(preferences(self.db)["habits_enabled"])
        self.assertEqual(poll(self.db, self.now.replace(hour=21)), [])
        self.assertEqual(preferences(self.db)["rules"], [])
        self.assertIn("已关闭", review(self.db, ReviewTask("habits")))
        self.assertIsNone(route_intent("明天提醒我写每日总结"))
        self.assertEqual(route_intent("帮我总结一下今天"), ReviewTask("today"))

    def test_repeated_same_day_cancelled_and_quiet_records_are_not_evidence(self):
        self.seed((1, 1, 1, 2))
        self.seed(hour=23)
        self.seed(message="时间到")
        rid = self.db.create_reminder("晨会", (self.now - timedelta(days=3)).timestamp())
        self.db.cancel_reminder(rid)
        for _ in range(3):
            self.assertEqual(self.enable(habits_enabled=True)["rules"], [])
        self.assertEqual(poll(self.db, self.now), [])

    def test_reminders_that_already_repeat_are_not_suggested_as_habits(self):
        for offset in (1, 2, 3):
            when = (self.now - timedelta(days=offset)).timestamp()
            self.db.create_reminder("晨会", when, "daily")
            self.db.get_due_reminders(when)
            self.db.cancel_reminder(self.db.list_reminders()[0]["id"])
        self.assertEqual(len(self.db.recent_reminders(0)), 3)
        self.assertEqual(self.enable(habits_enabled=True)["rules"], [])

    def test_postponing_a_repeating_reminder_is_not_a_new_habit(self):
        self.db.create_reminder("吃药", (self.now + timedelta(days=1)).timestamp(), "daily")
        for offset in (1, 2, 3):
            when = (self.now - timedelta(days=offset)).timestamp()
            self.db.create_reminder("吃药", when)
            self.db.get_due_reminders(when)
        self.assertEqual(self.enable(habits_enabled=True)["rules"], [])

    def test_summary_announces_tomorrows_occurrence_of_a_series(self):
        # Only today's occurrence is stored. It has not fired yet.
        self.db.create_reminder("晨会", self.now.replace(hour=22).timestamp(), "daily")
        self.assertIn("次日首条待提醒 · 22:02  晨会", review(self.db, ReviewTask("today"), self.now))
        self.enable(daily_enabled=True, summary_time="20:30")
        notice, = poll(self.db, self.now.replace(hour=21))
        self.assertIn("明天有提醒", notice["message"])

    def test_unchanged_proposal_does_not_nag_tomorrow(self):
        self.seed()
        self.enable(habits_enabled=True)
        self.assertEqual(poll(self.db, self.now)[0]["kind"], "suggestion")
        self.assertEqual(poll(self.db, self.now + timedelta(days=1)), [])

    def test_user_must_confirm_and_disable_takes_effect(self):
        self.seed()
        rule, = self.enable(habits_enabled=True)["rules"]
        self.assertEqual((rule["trigger"], rule["days"], rule["status"]), ("每天 09:00", 3, "proposed"))
        self.assertEqual([n["kind"] for n in poll(self.db, self.now)], ["suggestion"])
        self.assertEqual(poll(self.db, self.now), [])
        self.assertTrue(decide(self.db, rule["id"], "confirmed"))
        self.assertEqual([n["kind"] for n in poll(self.db, self.now)], ["habit"])
        self.assertEqual(poll(self.db, self.now), [])
        self.enable(habits_enabled=False)
        self.assertEqual(poll(self.db, self.now + timedelta(days=1)), [])
        self.assertEqual(self.enable(habits_enabled=True)["rules"][0]["status"], "confirmed")
        self.assertTrue(decide(self.db, rule["id"], "dismissed"))
        self.assertEqual(self.enable(habits_enabled=True)["rules"][0]["status"], "dismissed")
        self.assertEqual(poll(self.db, self.now + timedelta(days=1)), [])
        self.assertEqual(self.db.list_reminders(), [])

    def test_weekly_frequency_manual_priority_and_no_late_alert(self):
        self.seed((7, 14, 21))
        rule, = self.enable(habits_enabled=True)["rules"]
        self.assertEqual(rule["trigger"], "每周一 09:00")
        decide(self.db, rule["id"], "confirmed")
        rid = self.db.create_reminder("晨会", (self.now + timedelta(minutes=1)).timestamp())
        self.assertEqual(poll(self.db, self.now), [])
        self.assertEqual(self.db.list_reminders()[0]["id"], rid)
        self.assertEqual(poll(self.db, self.now + timedelta(days=1)), [])
        self.assertEqual(poll(self.db, self.now + timedelta(days=7, minutes=16)), [])
        self.assertEqual(poll(self.db, self.now + timedelta(days=14))[0]["kind"], "habit")

    def test_summary_excludes_cancelled_and_does_not_claim_reminders(self):
        self.seed((0,))
        self.db.create_reminder("散步", self.now.replace(hour=14).timestamp())
        self.db.create_reminder("明天的安排", (self.now + timedelta(days=1)).timestamp())
        self.db.cancel_reminder(self.db.create_reminder("取消的任务", self.now.timestamp()))
        before = self.db.list_reminders()
        answer = review(self.db, ReviewTask("today"), self.now)
        self.assertIn("已触发 1 条，待触发 1 条", answer)
        self.assertIn("明天的安排", answer)
        self.assertNotIn("取消的任务", answer)
        self.assertEqual(before, self.db.list_reminders())
        self.assertEqual(review(self.db, ReviewTask("yesterday"), self.now + timedelta(days=1)), answer)

    def test_daily_quiet_hours_and_restart(self):
        self.enable(daily_enabled=True, summary_time="20:00")
        self.assertEqual(poll(self.db, self.now), [])
        self.assertEqual(poll(self.db, self.now.replace(hour=22)), [])
        evening = self.now.replace(hour=20)
        self.assertEqual(poll(self.db, evening)[0]["kind"], "daily")
        other = LongTermMemory()
        try:
            self.assertEqual(poll(other, evening), [])
            self.assertEqual(poll(other, evening + timedelta(days=1))[0]["kind"], "daily")
            self.assertEqual(poll(other, evening.replace(hour=7) + timedelta(days=2)), [])
        finally:
            other._get_conn().close()

    def test_two_windows_cannot_claim_the_same_notice(self):
        self.enable(daily_enabled=True, summary_time="09:00")

        def claim(_):
            try:
                return poll(self.db, self.now)
            finally:
                self.db._get_conn().close()
                del self.db._local.conn

        with ThreadPoolExecutor(max_workers=4) as executor:
            results = list(executor.map(claim, range(8)))
        self.assertEqual(sum(len(items) for items in results), 1)

    def test_old_habit_api_does_not_count_duplicate_evidence(self):
        rule = self.db.upsert_habit("星期一", "跑步", "a")
        repeated = self.db.upsert_habit("星期一", "跑步", "a")
        self.assertEqual(rule["confidence"], repeated["confidence"])
        self.assertFalse(decide(self.db, rule["id"], "confirmed"))
