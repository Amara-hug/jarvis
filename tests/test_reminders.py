import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from jarvis import holidays
from jarvis.config import config
from jarvis.reminders import (ReminderError, due_text, next_occurrence, occurrences, plan,
                              repeat_label, when_text, workday_note)
from tests.test_server import ScratchMemory


def at(*parts) -> float:
    return datetime(*parts).timestamp()


def text(moment: float) -> str:
    return f"{datetime.fromtimestamp(moment):%Y-%m-%d %H:%M}"


class CalendarTests(unittest.TestCase):
    # 2026-12-31 is a Thursday.
    NOW = at(2026, 12, 31, 12, 0)

    def plan(self, when, repeat=""):
        fire_at, rule = plan(when, repeat, self.NOW)
        return text(fire_at), rule

    def test_accepts_full_dates_browser_format_and_a_clock_time(self):
        self.assertEqual(self.plan("2027-01-02 08:30"), ("2027-01-02 08:30", ""))
        self.assertEqual(self.plan("2027-01-02T08:30"), ("2027-01-02 08:30", ""))
        self.assertEqual(self.plan("2027-01-02 08:30:00"), ("2027-01-02 08:30", ""))
        self.assertEqual(self.plan("18:00"), ("2026-12-31 18:00", ""))
        self.assertEqual(self.plan("8:00"), ("2027-01-01 08:00", ""))

    def test_a_single_reminder_in_the_past_is_a_mistake_not_an_immediate_alarm(self):
        with self.assertRaisesRegex(ReminderError, "已经过去"):
            self.plan("2026-12-31 11:59")
        with self.assertRaisesRegex(ReminderError, "一年以内"):
            self.plan("2028-06-01 08:00")
        for invalid in ("", "明天早上", "2027-02-30 08:00", "25:00", "2027-01-01 08:00 然后关机"):
            with self.assertRaisesRegex(ReminderError, "时间格式"):
                self.plan(invalid)
        with self.assertRaisesRegex(ReminderError, "重复方式"):
            self.plan("2027-01-02 08:30", "hourly")

    def test_repeating_reminder_starts_at_the_next_matching_time(self):
        self.assertEqual(self.plan("2026-12-31 08:00", "daily"), ("2027-01-01 08:00", "daily"))
        self.assertEqual(self.plan("2026-12-28 08:00", "weekly"), ("2027-01-04 08:00", "weekly"))
        # 2027-01-02 is a Saturday, so a workday reminder waits until Monday.
        self.assertEqual(self.plan("2027-01-02 09:00", "weekdays"), ("2027-01-04 09:00", "weekdays"))
        self.assertEqual(self.plan("2026-12-31 09:00", "monthly"), ("2027-01-31 09:00", "monthly:31"))

    def test_short_months_do_not_shift_the_day(self):
        days = [text(t)[:10] for t in occurrences(at(2027, 1, 31, 9), "monthly:31", 0, at(2027, 6, 1))]
        self.assertEqual(days, ["2027-02-28", "2027-03-31", "2027-04-30", "2027-05-31"])

    def test_missed_occurrences_are_skipped_not_replayed(self):
        for repeat, expected in {"daily": "2027-01-01 08:00", "weekdays": "2027-01-04 08:00",
                                 "weekly": "2027-01-04 08:00", "monthly:7": "2027-01-07 08:00"}.items():
            self.assertEqual(text(next_occurrence(at(2026, 12, 7, 8), repeat, self.NOW)), expected)
        self.assertIsNone(next_occurrence(at(2026, 12, 7, 8), "", self.NOW))

    def test_workdays_follow_the_official_plan(self):
        days = [text(t)[5:10] for t in occurrences(at(2027, 1, 29, 8), "weekdays", 0, at(2027, 2, 17))]
        # Sunday 31 January and Sunday 14 February are workdays, 5 to 13 February is the Spring Festival.
        self.assertEqual(days, ["01-31", "02-01", "02-02", "02-03", "02-04", "02-14", "02-15", "02-16"])
        year = [date(2027, 1, 1) + timedelta(days=n) for n in range(365)]
        self.assertEqual(sum(map(holidays.is_workday, year)), 248)
        self.assertEqual(sum(bool(holidays.holiday(day)) for day in year), 29)
        self.assertEqual(self.plan("08:00", "weekdays"), ("2027-01-04 08:00", "weekdays"))

    def test_a_year_without_a_plan_uses_monday_to_friday_and_says_so(self):
        self.assertFalse(holidays.known(2090))
        self.assertTrue(holidays.is_workday(date(2090, 10, 2)))
        self.assertIn("2090 年的放假安排还没有收录", workday_note(at(2089, 12, 30), at(2090, 1, 2, 8)))
        self.assertEqual(workday_note(self.NOW, at(2027, 1, 4, 8)), "。元旦放假期间不提醒")
        self.assertEqual(workday_note(at(2027, 1, 4, 12), at(2027, 1, 5, 8)), "")

    def test_hint_answers_whether_tomorrow_is_a_workday(self):
        self.assertEqual(holidays.hint(date(2027, 1, 30)), "明天调休上班")
        self.assertEqual(holidays.hint(date(2027, 2, 13)), "今天是春节假期，明天调休上班")
        self.assertEqual(holidays.hint(date(2027, 3, 10)), "")

    def test_texts_name_near_days_and_explain_a_late_notice(self):
        self.assertEqual(when_text(at(2026, 12, 31, 18), self.NOW), "今天 18:00")
        self.assertEqual(when_text(at(2027, 1, 1, 8), self.NOW), "明天 08:00")
        self.assertEqual(when_text(at(2027, 1, 4, 8), self.NOW), "2027年1月4日 周一 08:00")
        self.assertEqual(repeat_label("weekly", at(2027, 1, 4, 8)), "每周一")
        self.assertEqual(repeat_label("monthly:31", self.NOW), "每月 31 日")
        self.assertEqual(repeat_label("", self.NOW), "")
        row = {"message": "喝水", "fire_at": self.NOW - 60}
        self.assertEqual(due_text(row, self.NOW), "提醒：喝水")
        row["fire_at"] = at(2026, 12, 30, 9)
        self.assertEqual(due_text(row, self.NOW), "提醒：喝水（原定 昨天 09:00）")


class StoredReminderTests(unittest.TestCase):
    NOW = at(2026, 12, 31, 12, 0)

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = patch.object(config, "SQLITE_PATH", str(Path(folder.name) / "test.db"))
        path.start()
        self.addCleanup(path.stop)
        self.db = ScratchMemory()
        self.addCleanup(self.db.close)

    def test_repeating_reminder_fires_once_after_a_long_absence_and_continues(self):
        self.db.create_reminder("吃药", at(2026, 12, 20, 8), "daily")
        self.assertEqual([r["message"] for r in self.db.get_due_reminders(self.NOW)], ["吃药"])
        self.assertEqual(self.db.get_due_reminders(self.NOW), [])
        following, = self.db.list_reminders()
        self.assertEqual((text(following["fire_at"]), following["repeat"]), ("2027-01-01 08:00", "daily"))
        self.assertEqual([r["message"] for r in self.db.recent_reminders(at(2026, 12, 1))], ["吃药"])

    def test_reminder_saved_by_an_earlier_version_moves_off_the_holiday(self):
        weekday = self.db.create_reminder("站会", at(2027, 2, 5, 9), "weekdays")
        daily = self.db.create_reminder("吃药", at(2027, 2, 5, 9), "daily")
        upgraded = ScratchMemory()
        self.addCleanup(upgraded.close)
        self.assertEqual({r["id"]: text(r["fire_at"]) for r in upgraded.list_reminders()},
                         {weekday: "2027-02-14 09:00", daily: "2027-02-05 09:00"})

    def test_cancelling_a_repeating_reminder_ends_the_series(self):
        self.db.create_reminder("吃药", at(2026, 12, 31, 8), "daily")
        self.db.get_due_reminders(self.NOW)
        self.assertTrue(self.db.cancel_reminder(self.db.list_reminders()[0]["id"]))
        self.assertEqual(self.db.get_due_reminders(at(2027, 3, 1)), [])

    def test_calendar_includes_future_occurrences_of_a_series(self):
        self.db.create_reminder("站会", at(2026, 12, 31, 13), "weekdays")
        self.db.create_reminder("体检", at(2027, 1, 5, 10))
        rows = self.db.reminders_between(at(2027, 1, 4), at(2027, 1, 7), self.NOW, 20)
        self.assertEqual([(text(r["fire_at"]), r["message"]) for r in rows],
                         [("2027-01-04 13:00", "站会"), ("2027-01-05 10:00", "体检"),
                          ("2027-01-05 13:00", "站会"), ("2027-01-06 13:00", "站会")])
        self.assertEqual({r["total"] for r in rows}, {4})
        limited = self.db.reminders_between(at(2027, 1, 4), at(2027, 1, 7), self.NOW, 2)
        self.assertEqual((len(limited), limited[0]["total"]), (2, 4))
        self.assertEqual(len(self.db.list_reminders()), 2)

    def test_database_from_an_earlier_version_gains_the_repeat_column(self):
        self.db._execute("DROP TABLE reminders")
        self.db._execute("""CREATE TABLE reminders (id TEXT PRIMARY KEY, message TEXT NOT NULL,
            fire_at REAL NOT NULL, status TEXT NOT NULL DEFAULT 'pending', created_at TEXT NOT NULL, fired_at TEXT)""")
        old_insert = "INSERT INTO reminders (id, message, fire_at, status, created_at) VALUES (?, ?, ?, 'pending', '')"
        self.db._execute(old_insert, ("old", "旧提醒", self.NOW - 1))
        self.db._commit()
        upgraded = ScratchMemory()
        self.addCleanup(upgraded.close)
        self.assertEqual(upgraded.list_reminders()[0]["repeat"], "")
        # An earlier version still writes to the upgraded table without the new column.
        upgraded._execute(old_insert, ("older", "旧版写入", self.NOW - 2))
        upgraded._commit()
        self.assertEqual([r["id"] for r in upgraded.get_due_reminders(self.NOW)], ["older", "old"])
        self.assertEqual(upgraded.list_reminders(), [])

    def test_match_ignores_spaces_and_case_and_never_matches_everything(self):
        self.db.create_reminder("给 Alice 回电话", self.NOW + 60)
        self.assertEqual(len(self.db.match_reminders("alice回")), 1)
        self.assertEqual(self.db.match_reminders("  "), [])

    def test_clearing_a_conversation_removes_its_derived_notes_only(self):
        for conversation in ("default", "desktop"):
            self.db.save_exchange(conversation, "1", "最近压力很大", "我在")
            self.db.add_snapshot(conversation, "mood", "压力大", 0.5)
        self.db.clear_conversation("default")
        left = self.db._execute("SELECT conversation_id FROM memory_snapshots").fetchall()
        self.assertEqual([row[0] for row in left], ["desktop"])
        self.assertEqual(len(self.db.get_recent_conversation("desktop")), 2)


if __name__ == "__main__":
    unittest.main()
