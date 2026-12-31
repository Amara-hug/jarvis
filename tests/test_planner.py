"""Multi-step plans stay local, ordered, bounded and cancellable."""

import threading
import unittest
from unittest.mock import Mock, patch

from jarvis.agenda import AgendaResult, AgendaTask
from jarvis.config import config
from jarvis.knowledge import KnowledgeResult, KnowledgeTask, Passage
from jarvis.orchestrator import assistant_reply, route_intent
from jarvis.planner import PlanTask, ReminderSearch
from jarvis.proactive import ReviewTask


def document(text):
    return KnowledgeResult(["guide.md"], [Passage("guide.md", 7, text)])


class PlannerTests(unittest.TestCase):
    def answer(self, text):
        task = route_intent(text)
        self.assertIsInstance(task, PlanTask)
        events = list(assistant_reply(task, threading.Event(), Mock(), "desktop"))
        reply = "".join(item for item in events if isinstance(item, str))
        self.assertEqual(events[-1], ("__done__", reply))
        return reply

    def test_implicit_explicit_and_voice_agree(self):
        day = AgendaTask("tomorrow")
        expected = PlanTask((day, ReminderSearch(day), ReviewTask("today")))
        for text in [
            "看看明天的日程，再按下一条提醒查资料，最后总结今天",
            "请帮我先看看明天的日程然后按下一条提醒查资料再总结今天",
            "任务编排：明天的简报，然后回顾今天。",
            "/plan /agenda 明日\n/brief 明天\n/summary",
            "/PLAN /brief tomorrow | 今日总结",
        ]:
            self.assertEqual(route_intent(text), expected, text)

    def test_all_reminders_can_be_one_step_of_a_plan(self):
        task = route_intent("/plan 所有提醒，今日总结")
        self.assertEqual(task, PlanTask((AgendaTask("all"), ReviewTask("today"))))
        with patch("jarvis.orchestrator.read_pending", return_value=AgendaResult("共一条")), \
             patch("jarvis.orchestrator.review", return_value="总结"):
            answer = self.answer("/plan 所有提醒，今日总结")
        self.assertIn("1. 日程 · 全部提醒\n共一条", answer)

    def test_comparison_and_semantic_deduplication(self):
        self.assertEqual(route_intent("帮我看看今天和明天的日程，再查知识库项目，最后总结昨天"),
                         PlanTask((AgendaTask("today"), AgendaTask("tomorrow"),
                                   KnowledgeTask("search", "项目"), ReviewTask("yesterday"))))
        self.assertEqual(route_intent("/plan /agenda | 今日安排 | /brief 今天 产品 | /kb 产品"),
                         PlanTask((AgendaTask("today"), KnowledgeTask("search", "产品"))))
        self.assertEqual(route_intent("帮我总结昨天，再看看明天的日程"),
                         PlanTask((ReviewTask("yesterday"), AgendaTask("tomorrow"))))

    def test_spoken_lists_accept_punctuation_without_connectors(self):
        day = AgendaTask("tomorrow")
        self.assertEqual(route_intent("昨日总结，明天的日程，按下一条提醒查资料。"),
                         PlanTask((ReviewTask("yesterday"), day, ReminderSearch(day))))
        self.assertEqual(route_intent("今天的安排，明天的安排，查看习惯"),
                         PlanTask((AgendaTask("today"), day, ReviewTask("habits"))))

    def test_standalone_queries_and_unrelated_speech_are_preserved(self):
        for text in ("明天提醒我先看资料再查看日程", "先写信再总结今天", "你会编排任务吗", "/planet"):
            self.assertIsNone(route_intent(text))
        self.assertEqual(route_intent("/kb 先查日程，再总结昨天"),
                         KnowledgeTask("search", "先查日程，再总结昨天"))
        self.assertEqual(route_intent("明天有什么安排，查知识库 项目"),
                         AgendaTask("明天", "项目"))

    def test_invalid_plan_never_starts_even_valid_steps(self):
        with patch("jarvis.orchestrator.dispatch") as run, patch("jarvis.orchestrator.get_llm") as model:
            for text, expected in [
                ("/plan", "输入 /plan"), ("/plan 明天日程 | /screen", "第 2 项"),
                ("/plan /kb 项目 | /agenda 2026-02-29", "日期无效"),
                ("/plan 明天日程，提醒我喝水", "整组未执行"),
                ("/plan /summary | /kb ask 财务", "单独使用"),
                ("/plan /summary | /kb ask", "单独使用"),
                ("/plan 昨日总结 | 问知识库 年假", "单独使用"),
                ("/plan 按下一条提醒查资料", "缺少日程"),
                ("/plan /summary 明天", "仅支持今天或昨天"),
                ("/plan " + "，".join(["/habits"] * 7), "最多"),
                ("/plan /kb " + "a"*513, "512"),
                ("/plan " + "a"*2049, "2048"),
            ]:
                self.assertIn(expected, self.answer(text))
            run.assert_not_called()
            model.assert_not_called()

    def test_dependent_search_starts_before_unrelated_read_finishes(self):
        # A whole-batch barrier here would make the review time out.
        started = threading.Event()

        def review(*args, **kwargs):
            self.assertEqual(kwargs["conversation_id"], "desktop")
            self.assertTrue(started.wait(2))
            return "第一项结果"

        def lookup(task, stop):
            self.assertEqual(task, KnowledgeTask("search", "/screen 私人"))
            started.set()
            return document("第三项结果")

        with patch("jarvis.orchestrator.read_agenda", return_value=AgendaResult("第二项结果", "/screen 私人")), \
             patch("jarvis.orchestrator.review", side_effect=review), \
             patch("jarvis.orchestrator.retrieve", side_effect=lookup), \
             patch("jarvis.orchestrator.get_llm") as model:
            text = self.answer("/plan 昨日总结，明天的简报")
        self.assertIn("完成 3 步", text)
        self.assertLess(text.index("第一项结果"), text.index("第二项结果"))
        self.assertLess(text.index("第二项结果"), text.index("第三项结果"))
        self.assertIn("guide.md · 第 7 行", text)
        model.assert_not_called()

    def test_shared_topic_uses_one_read_for_several_reminders_and_explicit_query(self):
        with patch("jarvis.orchestrator.read_agenda", return_value=AgendaResult("日程", "发布")), \
             patch("jarvis.orchestrator.retrieve", return_value=document("公告原文")) as lookup:
            text = self.answer("/plan 今天的简报，明天的简报，查知识库 发布")
            lookup.assert_called_once()
            self.assertEqual(text.count("公告原文"), 1)
            self.assertEqual(text.count("已合并相同检索"), 2)

    def test_missing_dependency_skips_only_its_child(self):
        with patch("jarvis.orchestrator.read_agenda", side_effect=[
                OSError("secret"), AgendaResult("无日程")]), \
             patch("jarvis.orchestrator.retrieve") as lookup, \
             patch("jarvis.orchestrator.review", return_value="习惯已关闭"):
            text = self.answer("/plan 今天的简报，明天的简报，/habits")
            self.assertIn("有异常 1 步，跳过 2 步", text)
            self.assertIn("习惯已关闭", text)
            self.assertNotIn("secret", text)
            lookup.assert_not_called()

    def test_timeout_retains_available_results_and_signals_child(self):
        stopped = threading.Event()

        def slow(task, cancel):
            if cancel.wait(2):
                stopped.set()
            return document("过期内容")

        with patch.object(config, "AGENT_TIMEOUT_SECONDS", 0.25), \
             patch("jarvis.orchestrator.read_agenda", return_value=AgendaResult("已读取日程", "主题")), \
             patch("jarvis.orchestrator.retrieve", side_effect=slow):
            text = self.answer("/plan 明天的简报")
            self.assertIn("已读取日程", text)
            self.assertIn("超时", text)
            self.assertNotIn("过期内容", text)
            self.assertTrue(stopped.wait(1))

    def test_cancel_before_follow_up_drops_entire_plan(self):
        cancel = threading.Event()

        def agenda(*args):
            cancel.set()
            return AgendaResult("不应出现", "主题")

        with patch("jarvis.orchestrator.read_agenda", side_effect=agenda), \
             patch("jarvis.orchestrator.retrieve") as lookup:
            chunks = list(assistant_reply(route_intent("/plan 明天的简报"), cancel, Mock()))
            self.assertEqual(chunks[-1], ("__cancelled__", ""))
            lookup.assert_not_called()
