"""The terminal client with scripted input. No model, clipboard or real database."""
import io
import unittest
from unittest.mock import patch

from rich.console import Console

from jarvis import main as cli
from jarvis import tools
from jarvis.config import config
from jarvis.memory import long_term


class CliTests(unittest.TestCase):
    def setUp(self):
        self.out = io.StringIO()
        self.replace(cli, "console", Console(file=self.out, width=200, force_terminal=False))
        self.db = self.replace(cli, "long_term")
        self.db.get_due_reminders.return_value = []
        self.db.get_all_active_profiles.return_value = []
        self.llm = self.replace(cli, "get_llm").return_value
        self.extract = self.replace(cli, "extract_memories", return_value={"detected": "tired", "extractions": []})
        self.replace(cli, "save_extracted_memories")
        self.replace(cli, "build_system_prompt", return_value="system")
        self.replace(cli, "_background").submit.side_effect = lambda run, *args: run(*args)
        self.replace(cli.backup, "run_safely")
        self.replace(config, "DEEPSEEK_API_KEY", "offline-test")

    def replace(self, target, name, *args, **kwargs):
        p = patch.object(target, name, *args, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def run_cli(self, *lines, **options):
        answers = iter(lines)

        def ask(prompt="", **kwargs):
            value = next(answers, None)
            if value is None:
                raise EOFError
            if isinstance(value, BaseException):
                raise value
            return value

        with patch.object(cli.console, "input", side_effect=ask) as self.asked:
            cli.run_cli(**options)
        return self.out.getvalue()

    def messages(self, call=-1):
        return self.llm.chat_with_tools.call_args_list[call].kwargs["messages"]

    def test_reply_status_and_sources_are_shown_and_remembered(self):
        self.llm.chat_with_tools.side_effect = lambda **kw: iter([
            ("__status__", "thinking"), ("__status__", "tool:web_lookup"),
            ("__sources__", [{"title": "天气网", "url": "https://example.invalid/w"}]),
            "明天", "晴", ("__done__", "明天晴")])
        text = self.run_cli("明天天气", "后天呢")
        self.assertIn("（联网查询）", text)
        self.assertIn("明天晴\n", text)
        self.assertIn("https://example.invalid/w", text)
        *history, question = [m["content"] for m in self.messages()]
        self.assertEqual(history, ["明天天气", "明天晴"])
        # The mood found after the first exchange shapes the second one.
        self.assertRegex(question, r"^【背景】\n现在是 [^【]*疲惫[^【]*【用户说】\n后天呢$")
        self.assertNotIn("疲惫", self.messages(0)[-1]["content"])

    def test_stopped_or_failed_reply_is_not_part_of_the_next_question(self):
        def interrupted(**kwargs):
            yield "开头"
            raise KeyboardInterrupt

        for failure, shown in ((interrupted, "已停止"), (RuntimeError("secret"), "处理请求时出错")):
            self.out.truncate(0)
            self.llm.chat_with_tools.side_effect = failure
            with patch("jarvis.llm.logger"):
                text = self.run_cli("第一个问题")
            self.assertIn(shown, text)
            self.assertNotIn("secret", text)
        self.llm.chat_with_tools.side_effect = lambda **kw: iter(["好", ("__done__", "好")])
        self.run_cli("第二个问题")
        question, = [m["content"] for m in self.messages()]
        self.assertTrue(question.endswith("【用户说】\n第二个问题"))
        self.extract.assert_called_once()

    def test_only_an_explicit_yes_approves(self):
        decisions = []

        def reply(**kwargs):
            approval = tools.create_tool_approval("read_clipboard", {}, "r")
            yield ("__approval__", approval)
            decisions.append(tools.wait_for_tool_approval(approval["approval_id"], timeout=0.1))
            yield ("__done__", "好")

        self.llm.chat_with_tools.side_effect = reply
        for answer in ("y", "", "n", KeyboardInterrupt()):
            self.run_cli("看看剪贴板", answer)
        self.assertEqual(decisions, [True, False, False, False])

    def test_due_reminders_appear_before_the_prompt(self):
        self.db.get_due_reminders.side_effect = [[{"message": "喝水 [bold]", "fire_at": 0}], []]
        self.assertIn("提醒：喝水 [bold]（原定 ", self.run_cli(""))

    def test_long_history_drops_the_oldest_exchanges_first(self):
        history = [{"role": role, "content": text * 100} for text in "甲乙丙" for role in ("user", "assistant")]
        start = cli.steady_start(history, 450, None)
        self.assertEqual([m["content"][0] for m in history[start:]], ["丙", "丙"])
        # Nothing is dropped while the window still has room.
        self.assertEqual(cli.steady_start(history, 450, 2), 2)
        self.assertEqual(cli.steady_start(history, 150, 2), len(history))

    def test_a_copy_of_the_database_is_made_in_the_background(self):
        with patch.object(cli.backup, "run_safely") as copy:
            self.run_cli("/exit")
        copy.assert_called_once_with()

    def test_local_commands_do_not_need_a_key_or_a_model(self):
        self.replace(config, "DEEPSEEK_API_KEY", "")
        self.db.list_reminders.return_value = []
        self.db.usage_since.return_value, self.db.first_usage_day.return_value = [], None
        self.replace(long_term, "long_term", self.db)
        text = self.run_cli("/reminders", "/usage", "你好", "/nope [x]", "/help", "/exit", "不会执行")
        for expected in ("没有待提醒", "今天 0.00 元，0 次请求", "请配置 DEEPSEEK_API_KEY", "未知命令: /nope", "再见"):
            self.assertIn(expected, text)
        self.llm.chat_with_tools.assert_not_called()


if __name__ == "__main__":
    unittest.main()
