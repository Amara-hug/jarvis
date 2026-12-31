import unittest
from datetime import datetime
from unittest.mock import patch

from jarvis import tools
from jarvis.config import config


class ToolExecutionTests(unittest.TestCase):
    def test_request_scoped_idempotency(self):
        calls = []

        def handler(value):
            calls.append(value)
            return {"success": True, "value": value}

        tools.HANDLER_MAP["test_idempotent"] = handler
        try:
            first = tools.execute_tool(
                "test_idempotent", {"value": 7}, "request-1", "call-1"
            )
            second = tools.execute_tool(
                "test_idempotent", {"value": 999}, "request-1", "call-1"
            )
            self.assertEqual(first, second)
            self.assertEqual(calls, [7])
        finally:
            tools.HANDLER_MAP.pop("test_idempotent", None)
            with tools._tool_cache_lock:
                tools._tool_result_cache.clear()
                tools._tool_inflight.clear()

    def test_sensitive_tool_is_blocked_without_approval(self):
        with patch.dict(
            tools.HANDLER_MAP,
            {"read_clipboard": lambda: {"success": True, "text": "secret"}},
        ):
            result = tools.execute_tool("read_clipboard", {})
        self.assertFalse(result["success"])

    def test_sensitive_tool_runs_after_approval(self):
        with patch.dict(
            tools.HANDLER_MAP,
            {"read_clipboard": lambda: {"success": True, "text": "allowed"}},
        ):
            result = tools.execute_tool(
                "read_clipboard", {}, approval_granted=True
            )
        self.assertEqual(result, {"success": True, "text": "allowed"})

    def test_approval_lifecycle(self):
        approval = tools.create_tool_approval(
            "take_screenshot", {"region": "full"}, "request-approval"
        )
        approval_id = approval["approval_id"]
        try:
            self.assertTrue(tools.resolve_tool_approval(approval_id, True))
            self.assertFalse(tools.resolve_tool_approval(approval_id, False))
            self.assertTrue(tools.wait_for_tool_approval(approval_id, timeout=0.1))
            self.assertFalse(tools.resolve_tool_approval(approval_id, True))
        finally:
            with tools._approval_lock:
                tools._pending_approvals.pop(approval_id, None)

    def test_tool_list_matches_handlers_and_offers_web_lookup_only_where_it_works(self):
        names = {tool["function"]["name"] for tool in tools.TOOLS}
        self.assertEqual(names, set(tools.HANDLER_MAP))
        for url, enabled, expected in (("https://api.deepseek.com/v1", True, True),
                                       ("https://api.deepseek.com/v1", False, False),
                                       ("https://example.invalid/v1", True, False)):
            with patch.object(config, "DEEPSEEK_BASE_URL", url), patch.object(config, "WEB_LOOKUP", enabled):
                offered = {tool["function"]["name"] for tool in tools.available_tools()}
            self.assertEqual("web_lookup" in offered, expected)
            self.assertEqual(offered | {"web_lookup"}, names)

    def test_model_cannot_supply_internal_or_unlisted_arguments(self):
        result = tools.execute_tool("web_lookup", {"question": "天气", "cancel_event": "x"})
        self.assertIn("不支持的参数", result["message"])
        result = tools.execute_tool("set_reminder", {"at": "08:00", "message": "x", "repeat": "hourly"})
        self.assertIn("只能是", result["message"])

    def test_monthly_reminder_near_the_end_of_a_month_explains_short_months(self):
        now = datetime(2027, 1, 20, 9).timestamp()
        with patch("jarvis.memory.long_term.long_term") as store, \
             patch.object(tools.time_module, "time", return_value=now):
            store.create_reminder.return_value = "id"
            for day, explained in ((28, False), (31, True)):
                result = tools._set_reminder_handler(f"2027-01-{day} 20:00", "交房租", "monthly")
                self.assertIn(f"每月 {day} 日，下一次是 1月{day}日", result["message"])
                self.assertEqual("当月最后一天" in result["message"], explained)

    def test_failure_details_stay_in_the_log(self):
        def broken(query):
            raise OSError("C:/Users/someone/private.txt")

        with patch.dict(tools.HANDLER_MAP, {"search_web": broken}), \
             self.assertLogs("jarvis.tools", "ERROR"):
            result = tools.execute_tool("search_web", {"query": "x"})
        self.assertFalse(result["success"])
        self.assertNotIn("someone", result["message"])

    def test_search_page_uses_the_configured_engine_and_escapes_the_query(self):
        with patch("webbrowser.open", return_value=True) as browser, \
             patch.object(config, "SEARCH_URL", "https://example.invalid/?q={query}"):
            self.assertTrue(tools._search_web_handler("a&b=c 天气")["success"])
        browser.assert_called_once_with("https://example.invalid/?q=a%26b%3Dc%20%E5%A4%A9%E6%B0%94")

    def test_clipboard_text_survives_every_console_code_page(self):
        import base64
        import subprocess
        text = "中文 😀 한국어\n第二行"
        encoded = base64.b64encode(text.encode("utf-8")).decode("ascii")
        with patch("jarvis.tools.subprocess.run",
                   return_value=subprocess.CompletedProcess([], 0, encoded)) as run:
            self.assertEqual(tools._read_clipboard_handler()["text"], text)
            tools._write_clipboard_handler(text)
            self.assertEqual(run.call_args.kwargs["input"], encoded)
        long_text = base64.b64encode(b"x" * 6000).decode("ascii")
        with patch("jarvis.tools.subprocess.run",
                   return_value=subprocess.CompletedProcess([], 0, long_text)):
            result = tools._read_clipboard_handler()
        self.assertEqual(len(result["text"]), 5000)
        self.assertIn("共 6000 字", result["message"])

    def test_confirmation_shows_what_will_happen(self):
        cases = {
            "set_reminder": ({"at": "2027-01-01 08:00", "message": "开会"}, "设置提醒：2027-01-01 08:00 · 开会"),
            "write_clipboard": ({"text": "第一行\n第二行"}, "写入剪贴板：第一行 第二行"),
            "take_screenshot": ({"region": "full"}, "仅本次截取全屏，在本机识别文字。不会上传图片。"),
        }
        for name, (arguments, expected) in cases.items():
            approval = tools.create_tool_approval(name, arguments, "r")
            tools.wait_for_tool_approval(approval["approval_id"], timeout=0)
            self.assertEqual(approval["detail"], expected)


if __name__ == "__main__":
    unittest.main()
