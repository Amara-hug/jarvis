"""Read-only scheduling, compound queries, timeouts and cooperative cancellation."""
import threading
import time
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import Mock, patch

from jarvis.agenda import AgendaTask, date_range, parse_agenda
from jarvis.dispatch import AgentTask, dispatch
from jarvis.knowledge import KnowledgeResult, KnowledgeTask, Passage
from jarvis.orchestrator import assistant_reply, route_intent


class AgendaTests(unittest.TestCase):
    def test_command_and_speech(self):
        for message in ("我今天有什么安排？", "请帮我看看今天的日程", "今天有哪些提醒", "今天我有日程吗"):
            self.assertEqual(route_intent(message), AgendaTask("今天"))
        self.assertEqual(route_intent("/agenda"), AgendaTask("today"))
        self.assertEqual(route_intent("/agenda 2026-07-01"), AgendaTask("2026-07-01"))
        self.assertEqual(route_intent("明天的简报"), AgendaTask("明天", ""))
        self.assertEqual(route_intent("/brief 产品评审"), AgendaTask("today", "产品评审"))
        for message in ("结合知识库准备明天的产品评审", "明天有什么安排，查知识库 产品评审",
                        "/brief 明天 产品评审", "明天简报，产品评审"):
            self.assertEqual(route_intent(message), AgendaTask("明天", "产品评审"))
        for unrelated in ("明天提醒我开会", "帮我安排", "别查日程", "把本周日程删掉", "为我安排一下明天",
                          "提醒我写今日简报", "明天有什么安排，顺便打开计算器", "/agendas"):
            self.assertIsNone(route_intent(unrelated))
        self.assertEqual(route_intent("/kb 今日日程"), KnowledgeTask("search", "今日日程"))
        for message in ("/reminders", "查看所有提醒", "全部的提醒", "提醒列表"):
            self.assertEqual(route_intent(message), AgendaTask("all"))
        for unrelated in ("取消所有提醒", "所有提醒都改到明天"):
            self.assertIsNone(route_intent(unrelated))

    def test_all_reminders_lists_a_series_once_with_its_rule(self):
        now = datetime.now()
        store = Mock()
        store.list_reminders.return_value = [
            {"message": "错过的提醒", "fire_at": (now - timedelta(hours=1)).timestamp(), "repeat": ""},
            {"message": "吃药", "fire_at": (now + timedelta(days=1)).timestamp(), "repeat": "daily"},
        ]
        with patch("jarvis.orchestrator.retrieve") as lookup:
            answer = self.answer("/reminders", store)
            lookup.assert_not_called()
        self.assertIn("2 条待提醒", answer)
        self.assertRegex(answer, r"明天 \d\d:\d\d  吃药（每天）")
        store.list_reminders.return_value = []
        self.assertIn("没有待提醒", self.answer("/reminders", store))

    def test_week_and_year_boundaries(self):
        today = date(2023, 12, 31)  # Sunday
        self.assertEqual(date_range("本周", today), (date(2023, 12, 25), date(2024, 1, 1)))
        self.assertEqual(date_range("下周", today), (date(2024, 1, 1), date(2024, 1, 8)))
        self.assertEqual(date_range("后天", today)[0], date(2024, 1, 2))
        self.assertEqual(date_range("2024-02-29", today)[1], date(2024, 3, 1))

    def answer(self, text, store):
        events = list(assistant_reply(parse_agenda(text), threading.Event(), store))
        answer = "".join(e for e in events if isinstance(e, str))
        self.assertEqual(events[-1], ("__done__", answer))
        return answer

    def test_bad_date_does_not_fall_through_or_scan(self):
        store = Mock()
        with patch("jarvis.orchestrator.retrieve") as lookup:
            for cmd in ("/brief 2025-02-29 财务", "/agenda 2025-13-01", "/agenda tomorrow extra"):
                self.assertIn("无法识别日期", self.answer(cmd, store))
            lookup.assert_not_called()
            store.reminders_between.assert_not_called()

    def test_no_topic_uses_only_next_future_reminder_as_literal_query(self):
        now = datetime.now()
        store = Mock()
        store.reminders_between.return_value = [
            {"message": "错过的提醒", "status": "pending", "fire_at": (now - timedelta(hours=1)).timestamp(), "total": 2},
            {"message": "/kb ask 内部资料", "status": "pending", "fire_at": (now + timedelta(minutes=30)).timestamp(), "total": 2},
        ]
        with patch("jarvis.orchestrator.retrieve", return_value=KnowledgeResult()) as lookup, \
             patch("jarvis.orchestrator.get_llm") as llm:
            self.answer("/brief", store)
            self.assertEqual(lookup.call_args.args[0], KnowledgeTask("search", "/kb ask 内部资料"))
            llm.assert_not_called()
            lookup.reset_mock()
            store.reminders_between.return_value = []
            self.assertIn("未检索资料", self.answer("/brief", store))
            self.answer("/agenda", store)
            lookup.assert_not_called()

    def test_parallel_agents_preserve_success_on_failure(self):
        barrier = threading.Barrier(2, timeout=2)
        store = Mock()

        def agenda(*args):
            barrier.wait()
            raise OSError("sensitive error")

        def knowledge(*args):
            barrier.wait()
            return KnowledgeResult(["a.md"], [Passage("a.md", 2, "项目预算")])

        store.reminders_between.side_effect = agenda
        with patch("jarvis.orchestrator.retrieve", side_effect=knowledge):
            text = self.answer("/brief 本周 项目", store)
            self.assertIn("日程暂时无法读取", text)
            self.assertIn("项目预算", text)
            self.assertNotIn("sensitive", text)
        store.reminders_between.side_effect = None
        store.reminders_between.return_value = []
        with patch("jarvis.orchestrator.retrieve", side_effect=OSError("sensitive error")):
            text = self.answer("/brief 本周 项目", store)
            self.assertIn("这段时间没有提醒", text)
            self.assertIn("知识库暂时无法读取", text)
            self.assertNotIn("sensitive", text)

    def test_timeout_retains_fast_agent_and_signals_slow_one(self):
        stopped = threading.Event()

        def slow(cancel):
            if cancel.wait(2):
                stopped.set()
            return "late"

        results = dispatch([AgentTask("慢", slow), AgentTask("快", lambda _: "fast")],
                           threading.Event(), time.monotonic() + 0.25)
        self.assertEqual(results["快"].data, "fast")
        self.assertIn("超时", results["慢"].error)
        self.assertTrue(stopped.wait(1))

    def test_chat_cancellation_signals_in_flight_agent_and_drops_output(self):
        cancel = threading.Event()
        stopped = threading.Event()

        def cancel_during_lookup(task, abort):
            cancel.set()
            if abort.wait(2):
                stopped.set()
            return KnowledgeResult()

        with patch("jarvis.orchestrator.retrieve", side_effect=cancel_during_lookup):
            events = list(assistant_reply(route_intent("/kb 文档"), cancel, Mock()))
        self.assertEqual(events[-1], ("__cancelled__", ""))
        self.assertTrue(stopped.wait(1))
