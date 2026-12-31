import json
import unittest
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
                    prompt = persona.build_system_prompt("tired")
                self.assertIn(expected, prompt)
                self.assertRegex(prompt, r"\d\d:\d\d 周[一二三四五六日]")
                self.assertNotIn("{", prompt)


if __name__ == "__main__":
    unittest.main()
