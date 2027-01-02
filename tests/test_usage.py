"""Costs are estimates from stored token counts. No test contacts DeepSeek."""
import sqlite3
import tempfile
import threading
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import httpx

from jarvis import tools, usage, vision, web_lookup
from jarvis.config import config
from jarvis.memory import long_term as memory
from jarvis.orchestrator import assistant_reply, route_intent
from tests.test_llm import FakeCompletions, FakeStream, LLMClient, chunk
from tests.test_server import ScratchMemory

BEIJING = timezone(timedelta(hours=8))
TOKENS = {"prompt_tokens": 900, "prompt_cache_hit_tokens": 768, "completion_tokens": 5}


class Today(date):
    @classmethod
    def today(cls):
        return cls(2027, 3, 3)


def answer(status=200, available=True, **totals):
    """What DeepSeek replies. The values are (total, granted) per currency."""
    infos = [{"currency": name, "total_balance": total, "granted_balance": granted, "topped_up_balance": "0"}
             for name, (total, granted) in totals.items()]
    return httpx.Response(status, request=httpx.Request("GET", usage.BALANCE_URL),
                          json={"is_available": available, "balance_infos": infos})


class UsageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        for target, name, value in (
            (config, "SQLITE_PATH", str(Path(temp.name) / "test.db")),
            (config, "DEEPSEEK_API_KEY", "private-key"),
            (config, "DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1"),
            (usage, "date", Today),
        ):
            self.replace(target, name, value)
        self.db = ScratchMemory()
        self.addCleanup(self.db.close)
        self.replace(memory, "long_term", self.db)
        self.get = self.replace(httpx, "get", return_value=answer(CNY=("110.00", "10.00")))

    def replace(self, *args, **kwargs):
        p = patch.object(*args, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def add(self, day, purpose="chat", model="deepseek-v4-pro", peak=False, output=100_000):
        self.db.add_usage(day, purpose, model, peak, 0, 0, output)

    def rows(self):
        return [tuple(row.values())[1:] for row in self.db.usage_since("2000-01-01")]

    def send_everything(self):
        """Two chat replies and one request of every other kind, each with TOKENS."""
        end = SimpleNamespace(choices=[], usage=SimpleNamespace(**TOKENS))
        reply = SimpleNamespace(usage=end.usage, choices=[SimpleNamespace(message=SimpleNamespace(content="{}"))])
        llm = LLMClient()
        llm._client = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions(
            [FakeStream(chunk("好"), end), FakeStream(chunk("好"), end), reply, FakeStream(chunk("晴"), end)])))
        llm._client.with_options = lambda **options: llm._client
        picture_answer = httpx.Response(200, request=httpx.Request("POST", "https://example.invalid"), json={
            "choices": [{"message": {"content": "一只猫"}}], "usage": TOKENS})
        with patch.object(usage, "is_peak", return_value=True), patch("jarvis.llm.get_llm", return_value=llm), \
             patch.object(httpx, "post", return_value=picture_answer):
            for _ in range(2):
                list(llm.chat("system", []))
            llm.chat_sync("system", [])
            self.assertTrue(web_lookup.lookup("天气")["success"])
            self.assertEqual(vision.ask("这是什么", text="识别文字"), "一只猫")

    def test_prices_double_on_weekdays_in_the_morning_and_afternoon(self):
        for day, clock, peak in (
            ("2027-03-01", "08:59", False), ("2027-03-01", "09:00", True), ("2027-03-01", "11:59", True),
            ("2027-03-01", "12:00", False), ("2027-03-01", "14:00", True), ("2027-03-01", "17:59", True),
            ("2027-03-01", "18:00", False), ("2027-03-05", "10:00", True), ("2027-03-06", "10:00", False),
            ("2027-02-08", "10:00", False),  # Monday in the Spring Festival
            ("2027-02-14", "10:00", False),  # Sunday, although people work on it
        ):
            moment = datetime.fromisoformat(f"{day}T{clock}").replace(tzinfo=BEIJING)
            self.assertEqual(usage.is_peak(moment), peak, (day, clock))
            self.assertEqual(usage.is_peak(moment.astimezone(timezone.utc)), peak, (day, clock))

    def test_cost_follows_the_price_list(self):
        row = {"model": "deepseek-v4-pro", "peak": 0, "repeated": 1_000_000, "fresh": 2_000_000, "output": 3_000_000}
        self.assertAlmostEqual(usage.cost(row, "CNY"), 0.15 + 2 * 4.5 + 3 * 13.5)
        self.assertAlmostEqual(usage.cost({**row, "peak": 1}, "CNY"), 2 * (0.15 + 2 * 4.5 + 3 * 13.5))
        self.assertAlmostEqual(usage.cost({**row, "model": "deepseek-flash"}, "USD"), 0.003 + 2 * 0.15 + 3 * 0.6)
        self.assertIsNone(usage.cost({**row, "model": "new-model"}, "CNY"))

    def test_every_kind_of_request_is_counted_under_its_own_name(self):
        self.send_everything()
        one = (1, 1, 768, 132, 5)
        self.assertCountEqual(self.rows(), [
            ("chat", "deepseek-v4-pro", 1, 2, 1536, 264, 10), ("memory", "deepseek-flash", *one),
            ("web", "deepseek-flash", *one), ("vision", "deepseek-v4-pro", *one),
        ])
        self.assertEqual({row[0] for row in self.rows()}, set(usage.PURPOSES))

    def test_other_services_and_replies_without_numbers_are_not_counted(self):
        self.replace(config, "DEEPSEEK_BASE_URL", "https://proxy.example.invalid/v1")
        with self.assertLogs("jarvis.usage", "INFO") as logs:
            self.send_everything()
            usage.record("chat", "deepseek-v4-pro", None, True)
        self.assertEqual((len(logs.output), self.rows()), (5, []))

    def test_trouble_with_the_bookkeeping_never_reaches_the_reply(self):
        broken = SimpleNamespace(add_usage=Mock(side_effect=sqlite3.OperationalError("locked")))
        with patch.object(memory, "long_term", broken), self.assertLogs("jarvis.usage", "ERROR"):
            usage.record("chat", "deepseek-v4-pro", TOKENS, True)
            usage.record("chat", "deepseek-v4-pro", {"prompt_tokens": "many"}, True)

    def test_balance_shows_what_deepseek_reports(self):
        self.assertEqual(usage.balance(), ("CNY", "110.00 元", "其中赠送 10.00 元"))
        url, options = self.get.call_args.args[0], self.get.call_args.kwargs
        self.assertEqual(url, "https://api.deepseek.com/user/balance")
        self.assertEqual(options["headers"], {"Authorization": "Bearer private-key"})
        self.assertFalse(options["follow_redirects"])
        for reply, expected in (
            (answer(CNY=("0.00", "0.00"), USD=("3.50", "0.00")), ("USD", "3.50 美元", "")),
            (answer(USD=("2", "0"), CNY=("7.5", "1")), ("USD", "2.00 美元 + 7.50 元", "其中赠送 1.00 元")),
            (answer(CNY=("-0.35", "0"), available=False), ("CNY", "-0.35 元", "已不足以继续对话，请充值")),
            (answer(CNY=("0", "0"), available=False), ("CNY", "0.00 元", "已不足以继续对话，请充值")),
        ):
            self.get.return_value = reply
            self.assertEqual(usage.balance(), expected)

    def test_balance_explains_failures_without_revealing_the_key(self):
        for reply, text in (
            (answer(status=401), "密钥无效"), (answer(status=302), "暂时查不到余额"),
            (answer(status=500), "暂时查不到余额"), (answer(), "暂时查不到余额"),
            (answer(EUR=("5", "0")), "暂时查不到余额"), (httpx.ConnectTimeout("private-key"), "暂时查不到余额"),
        ):
            self.get.side_effect = [reply]
            with self.assertLogs("jarvis", "INFO") as logs, self.assertRaisesRegex(usage.BalanceError, text) as error:
                usage.logger.info("start")
                usage.balance()
            self.assertNotIn("private-key", str(error.exception) + str(logs.output))
        self.get.reset_mock(side_effect=True)
        for name, value, text in (("DEEPSEEK_API_KEY", "", "还没有配置"),
                                  ("DEEPSEEK_BASE_URL", "https://proxy.example.invalid/v1", "不是 DeepSeek 官方接口")):
            with patch.object(config, name, value), self.assertRaisesRegex(usage.BalanceError, text):
                usage.balance()
        self.get.assert_not_called()  # The key must not go to DeepSeek when it belongs to another service.

    def test_summary_separates_days_months_and_purposes(self):
        self.add("2027-02-10")  # Before both periods
        self.add("2027-02-25")  # In the last seven days, but not in this month
        self.add("2027-03-02", peak=True)
        self.add("2027-03-02", "memory", "deepseek-flash")
        self.add("2027-03-03", output=100)
        self.add("2027-03-03", output=100)
        self.add("2027-03-03", "web", "new-model")
        data = usage.summary()
        self.assertEqual((data["balance"], data["balance_note"]), ("110.00 元", "其中赠送 10.00 元"))
        self.assertEqual(data["today"], {"name": "今天", "cost": "不到 0.01 元", "requests": 3, "share": 0.001})
        self.assertEqual(data["month"], {"name": "本月", "cost": "3.10 元", "requests": 5, "share": 1})
        self.assertEqual([(day["name"], day["cost"], day["requests"]) for day in data["days"]], [
            ("今天", "不到 0.01 元", 3), ("昨天", "3.10 元", 2), ("3月1日", "0.00 元", 0), ("2月28日", "0.00 元", 0),
            ("2月27日", "0.00 元", 0), ("2月26日", "0.00 元", 0), ("2月25日", "1.35 元", 1)])
        self.assertEqual([(part["name"], part["cost"]) for part in data["parts"]],
                         [("对话", "2.70 元"), ("整理记忆", "0.40 元"), ("联网查询", "0.00 元")])
        self.assertIn("从 2027年2月10日 开始统计", data["note"])
        self.assertIn("有 1 次请求的价格未知", data["note"])

    def test_usage_remains_visible_without_a_balance_and_the_other_way_round(self):
        data = usage.summary()
        self.assertEqual((data["balance"], data["month"]["cost"], data["parts"]), ("110.00 元", "0.00 元", []))
        self.assertIn("还没有用量记录", data["note"])
        self.add("2027-03-03")
        self.get.side_effect = httpx.ConnectError("offline")
        report = usage.report()
        self.assertIn("暂时查不到余额", report)
        self.assertIn("今天 1.35 元，1 次请求\n本月 1.35 元，1 次请求", report)
        self.assertNotIn("DeepSeek 余额", report)

    def test_questions_are_answered_without_the_model(self):
        for text in ("/usage", " /Usage 本月", "余额", "查余额", "查一下余额", "余额还剩多少？", "还剩多少余额",
                     "DeepSeek 余额", "deep seek 的余额还有多少？", "API余额", "用量和余额", "查看用量和余额。",
                     "帮我查一下 DeepSeek 的用量"):
            self.assertEqual(route_intent(text), usage.UsageTask(), text)
        for text in ("用量", "用量是多少", "银行卡余额", "余额宝", "今天花了多少钱", "DeepSeek 是什么",
                     "提醒我查余额", "usage", "", "/plan 余额"):
            self.assertNotEqual(route_intent(text), usage.UsageTask(), text)
        reply = list(assistant_reply(usage.UsageTask(), threading.Event(), self.db))
        self.assertEqual(reply[0], ("__status__", "usage"))
        self.assertEqual(reply[-1], ("__done__", usage.report()))
        self.assertTrue(reply[1].startswith("DeepSeek 余额 110.00 元，其中赠送 10.00 元\n今天 0.00 元，0 次请求"))

    def test_model_can_look_up_its_own_costs(self):
        self.assertEqual(tools.execute_tool("get_usage", {}), {"success": True, "message": usage.report()})


if __name__ == "__main__":
    unittest.main()
