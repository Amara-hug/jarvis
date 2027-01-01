import json
import locale
import unittest
from datetime import datetime
from unittest.mock import Mock, patch

from jarvis import persona


class ExtractionTests(unittest.TestCase):
    def reply(self, text):
        p = patch.object(persona, "get_llm")
        self.addCleanup(p.stop)
        p.start().return_value.chat_sync.return_value = text

    def test_fenced_or_explained_json_is_understood(self):
        for text in ('```json\n{"detected": "sad", "confidence": 0.8}\n```',
                     '结果如下：{"detected": "sad", "confidence": 0.8}'):
            self.reply(text)
            self.assertEqual(persona.detect_emotion("唉"), {"detected": "sad", "confidence": 0.8})

    def test_unusable_reply_is_neutral_and_never_logs_the_message(self):
        for text in ("", "不知道", "[1]", '{"detected": '):
            self.reply(text)
            with self.assertLogs("jarvis.persona", "WARNING") as logs:
                self.assertEqual(persona.detect_emotion("我的秘密")["detected"], "neutral")
            self.assertNotIn("秘密", str(logs.output))
        self.reply('{"detected": "furious", "confidence": "high"}')
        self.assertEqual(persona.detect_emotion("x"), {"detected": "neutral", "confidence": 0.0})

    def test_one_malformed_entry_does_not_discard_the_others(self):
        self.reply(json.dumps({
            "detected": ["sad"], "topics": ["旅行", 3, " "], "mood_summary": None,
            "extractions": [{"category": "preference", "key": "饮料", "value": "茶"}, "broken",
                            {"category": "preference", "key": "空值", "value": None}, {"key": "没有值"},
                            {"category": "unknown", "key": "城市", "value": "上海"}],
        }))
        result = persona.extract_memories("我住上海，喜欢喝茶", "好的")
        self.assertEqual((result["detected"], result["topics"], result["mood_summary"]), ("neutral", ["旅行"], ""))
        with patch.object(persona, "long_term", Mock()) as store:
            persona.save_extracted_memories(result, "default", revision=1)
        self.assertEqual([(c.kwargs["category"], c.kwargs["key"]) for c in store.upsert_profile.call_args_list],
                         [("preference", "饮料"), ("background", "城市")])


class PromptTests(unittest.TestCase):
    def test_prompt_only_promises_a_web_lookup_that_exists(self):
        with patch.object(persona, "long_term", Mock()) as store:
            store.get_all_active_profiles.return_value = []
            for enabled, expected in ((True, "先联网查询"), (False, "无法联网核实")):
                with patch.object(persona.config, "WEB_LOOKUP", enabled), \
                     patch.object(persona.config, "DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1"):
                    prompt = persona.build_system_prompt()
                self.assertIn(expected, prompt)
                self.assertNotIn("{", prompt)

    def test_prompt_does_not_change_from_one_question_to_the_next(self):
        def profile(key, value, confidence):
            return {"category": "preference", "key": key, "value": value,
                    "confidence": confidence, "current_weight": confidence}

        tea, tram = profile("饮料", "茶", 0.9), profile("交通", "地铁", 0.8)
        prompts = set()
        with patch.object(persona, "long_term", Mock()) as store:
            # The order follows the confidence, which grows a little with each mention.
            for profiles in ([tea, tram], [{**tram, "confidence": 0.95, "current_weight": 0.95}, tea]):
                store.get_all_active_profiles.return_value = profiles
                prompts.add(persona.build_system_prompt())
        prompt, = prompts
        self.assertIn("preference/交通: 地铁\n", prompt)
        # A clock here would make every request cost the full price.
        self.assertNotRegex(prompt, r"\d{4}年|\d\d:\d\d")

    def test_whatever_changes_is_sent_with_the_question(self):
        related = [{"role": "user", "content": "我的猫叫豆豆", "created_at": "2026-12-20T03:00:00+00:00"},
                   {"role": "assistant", "content": "好名字。", "created_at": "2025"}]
        with patch.object(persona, "datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime(2027, 2, 4, 21, 5)
            text = persona.with_background("我的猫叫什么", "tired", related)
            plain = persona.with_background("你好", "neutral")
        self.assertEqual(text.splitlines(), [
            "【背景】", "现在是 2027年2月4日 21:05 周四", "明天是春节假期", persona.EMOTION_GUIDANCE["tired"],
            "以前的对话中可能相关的摘录：", "- 2026年12月20日 用户：我的猫叫豆豆", "- 更早 Jarvis：好名字。",
            "", "【用户说】", "我的猫叫什么"])
        self.assertEqual(plain, "【背景】\n现在是 2027年2月4日 21:05 周四\n明天是春节假期\n\n【用户说】\n你好")

    def test_the_date_does_not_depend_on_the_language_of_windows(self):
        # Python 3.10 refuses Chinese characters in strftime unless the language of Windows has them.
        self.addCleanup(locale.setlocale, locale.LC_CTYPE, locale.setlocale(locale.LC_CTYPE))
        locale.setlocale(locale.LC_CTYPE, "C")
        self.assertRegex(persona.with_background("你好"), r"现在是 \d{4}年\d+月\d+日 \d\d:\d\d 周")


if __name__ == "__main__":
    unittest.main()
