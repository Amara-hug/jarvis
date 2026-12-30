import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from jarvis.llm import LLMClient


def chunk(content=None, tool_calls=None):
    delta = SimpleNamespace(content=content, tool_calls=tool_calls)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta)])


class FakeStream(list):
    def __init__(self, *items):
        super().__init__(items)
        self.closed = False

    def close(self):
        self.closed = True


class FakeCompletions:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self.responses.pop(0)


class LLMStreamingTests(unittest.TestCase):
    def client_with(self, *responses):
        llm = LLMClient()
        completions = FakeCompletions(responses)
        llm._client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
        return llm, completions

    def test_tool_free_stream_cancels_and_closes(self):
        stream = FakeStream(SimpleNamespace(choices=[]), chunk("开头"), chunk("后续"))
        llm, completions = self.client_with(stream)
        cancelled = threading.Event()
        output = llm.chat("system", [], cancel_event=cancelled)
        self.assertEqual(next(output), "开头")
        cancelled.set()
        self.assertEqual(list(output), [("__cancelled__", "开头")])
        self.assertTrue(stream.closed)
        self.assertNotIn("tools", completions.calls[0])

    def test_normal_chat_uses_one_streaming_request(self):
        stream = FakeStream(chunk("你"), chunk("好"))
        llm, completions = self.client_with(stream)
        output = list(llm.chat_with_tools("system", [{"role": "user", "content": "hi"}], []))
        self.assertEqual(output, [("__status__", "thinking"), "你", "好", ("__done__", "你好")])
        self.assertEqual(len(completions.calls), 1)
        self.assertTrue(stream.closed)

    def test_tool_call_only_adds_second_request_when_needed(self):
        function = SimpleNamespace(name="get_system_info", arguments="{}")
        tool_delta = SimpleNamespace(index=0, id="call-1", function=function)
        first = FakeStream(chunk(tool_calls=[tool_delta]))
        second = FakeStream(chunk("完成"))
        llm, completions = self.client_with(first, second)
        with patch("jarvis.tools.execute_tool", return_value={"success": True}):
            output = list(llm.chat_with_tools(
                "system", [{"role": "user", "content": "系统信息"}],
                [{"type": "function"}], request_id="req-1",
            ))
        self.assertIn(("__status__", "tool:get_system_info"), output)
        self.assertEqual(output[-1], ("__done__", "完成"))
        self.assertEqual(len(completions.calls), 2)

    def test_pre_cancel_never_creates_a_stream(self):
        stream = FakeStream(chunk("不会输出"))
        llm, completions = self.client_with(stream)
        cancelled = threading.Event()
        cancelled.set()
        output = list(llm.chat_with_tools(
            "system", [{"role": "user", "content": "取消"}], [],
            cancel_event=cancelled,
        ))
        self.assertEqual(output, [("__cancelled__", "")])
        self.assertEqual(completions.calls, [])

    def test_cancel_closes_active_stream(self):
        stream = FakeStream(chunk("开头"), chunk("后续"))
        llm, _ = self.client_with(stream)
        cancelled = threading.Event()
        output = llm.chat_with_tools("system", [], [], cancel_event=cancelled)
        self.assertEqual(next(output), ("__status__", "thinking"))
        self.assertEqual(next(output), "开头")
        cancelled.set()
        self.assertEqual(list(output), [("__cancelled__", "开头")])
        self.assertTrue(stream.closed)

    def test_repeated_timer_in_multiple_rounds_runs_once(self):
        def call(call_id):
            function = SimpleNamespace(name="set_timer", arguments='{"duration_seconds":60,"message":"test"}')
            return FakeStream(chunk(tool_calls=[SimpleNamespace(index=0, id=call_id, function=function)]))

        llm, completions = self.client_with(call("one"), call("two"), FakeStream(chunk("完成")))
        with patch("jarvis.tools.execute_tool", return_value={"success": True}) as execute:
            output = list(llm.chat_with_tools("system", [], [{}], request_id="test"))
        self.assertEqual(execute.call_count, 1)
        self.assertEqual(output[-1], ("__done__", "完成"))
        messages = completions.calls[-1]["messages"]
        self.assertEqual([m["tool_call_id"] for m in messages if m["role"] == "tool"], ["one", "two"])


if __name__ == "__main__":
    unittest.main()
