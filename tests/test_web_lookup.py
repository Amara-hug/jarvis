import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from jarvis import web_lookup
from tests.test_llm import FakeCompletions, FakeStream, chunk


def cite(url, title="标题"):
    return {"type": "url_citation", "url_citation": {"url": url, "title": title}}


class WebLookupTests(unittest.TestCase):
    def lookup(self, *chunks, cancel=None):
        self.stream = FakeStream(*chunks)
        self.completions = FakeCompletions([self.stream])
        client = SimpleNamespace(chat=SimpleNamespace(completions=self.completions))
        client.with_options = lambda **options: client
        with patch("jarvis.llm.get_llm", return_value=SimpleNamespace(client=client)):
            return web_lookup.lookup("上海明天的天气", cancel)

    def test_answer_carries_sources_and_a_warning(self):
        result = self.lookup(
            SimpleNamespace(choices=[]), chunk("明天晴，"),
            chunk("最高 8 度。", reason="stop", annotations=[
                cite("https://example.invalid/a"), cite("https://example.invalid/a"),
                cite("javascript:alert(1)"), "broken", cite("https://example.invalid/b", ""),
            ]),
        )
        self.assertEqual(result["answer"], "明天晴，最高 8 度。")
        self.assertEqual(result["sources"], [
            {"title": "标题", "url": "https://example.invalid/a"},
            {"title": "https://example.invalid/b", "url": "https://example.invalid/b"}])
        self.assertIn("不可信", result["note"])
        self.assertTrue(self.stream.closed)

    def test_request_contains_the_question_only(self):
        self.lookup(chunk("晴", reason="stop"))
        request, = self.completions.calls
        self.assertEqual([m["role"] for m in request["messages"]], ["system", "user"])
        self.assertEqual(request["messages"][1]["content"], "上海明天的天气")
        self.assertEqual({tool["type"] for tool in request["tools"]},
                         {"deepseek_web_search", "deepseek_read_url"})

    def test_unverified_partial_and_empty_answers_are_labelled(self):
        self.assertIn("尚未核实", self.lookup(chunk("大概晴", reason="stop"))["note"])
        self.assertIn("没有接收完整", self.lookup(chunk("明天", reason="length"))["note"])
        self.assertFalse(self.lookup(chunk(reason="content_filter"))["success"])

    def test_slow_search_ends_before_the_chat_times_out(self):
        with patch("jarvis.web_lookup.monotonic", side_effect=[0, 1, 100]):
            result = self.lookup(chunk("第一部分"), chunk("不会等到这里"))
        self.assertEqual(result["answer"], "第一部分")
        self.assertIn("没有接收完整", result["note"])
        self.assertTrue(self.stream.closed)

    def test_cancel_and_failure(self):
        cancel = threading.Event()
        cancel.set()
        self.assertIn("已取消", self.lookup(chunk("晴"), cancel=cancel)["message"])
        self.assertTrue(self.stream.closed)
        with patch("jarvis.llm.get_llm", side_effect=RuntimeError("secret")), \
             self.assertLogs("jarvis.llm", "ERROR"):
            result = web_lookup.lookup("天气")
        self.assertFalse(result["success"])
        self.assertNotIn("secret", result["message"])


if __name__ == "__main__":
    unittest.main()
