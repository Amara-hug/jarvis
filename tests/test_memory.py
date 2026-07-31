import os
import tempfile
import unittest

from jarvis.config import config
from jarvis.memory.long_term import LongTermMemory, estimate_token_count


class LongTermMemoryTests(unittest.TestCase):
    def setUp(self):
        self._old_path = config.SQLITE_PATH
        self._temp_dir = tempfile.TemporaryDirectory()
        config.SQLITE_PATH = os.path.join(self._temp_dir.name, "jarvis-test.db")
        self.memory = LongTermMemory()

    def tearDown(self):
        conn = getattr(self.memory._local, "conn", None)
        if conn is not None:
            conn.close()
        config.SQLITE_PATH = self._old_path
        self._temp_dir.cleanup()

    def test_exchange_is_persistent_and_idempotent(self):
        self.memory.save_exchange("desktop", "req-1", "你好", "你好，主人。")
        self.memory.save_exchange("desktop", "req-1", "重复", "不应覆盖")
        turns = self.memory.get_recent_conversation("desktop", 10)
        self.assertEqual([turn["role"] for turn in turns], ["user", "assistant"])
        self.assertEqual(turns[0]["content"], "你好")
        self.assertEqual(
            self.memory.get_completed_response("desktop", "req-1"), "你好，主人。"
        )

    def test_hybrid_retrieval_finds_older_chinese_context(self):
        self.memory.save_exchange(
            "desktop", "req-old", "我的量子蓝图代号叫星河", "我记住了。"
        )
        for index in range(8):
            self.memory.save_exchange(
                "desktop", f"req-{index}", f"普通消息 {index}", f"普通回复 {index}"
            )
        context = self.memory.get_conversation_context(
            "desktop", "量子蓝图的代号是什么", recent_limit=4, semantic_limit=3,
            token_budget=1000,
        )
        self.assertTrue(any("星河" in turn["content"] for turn in context))

    def test_reminders_survive_a_new_store_instance(self):
        reminder_id = self.memory.create_reminder("喝水", 100.0)
        other = LongTermMemory()
        try:
            pending = other.list_reminders()
            self.assertEqual(pending[0]["id"], reminder_id)
            due = other.get_due_reminders(101.0)
            self.assertEqual(due[0]["message"], "喝水")
            self.assertEqual(other.list_reminders(), [])
        finally:
            conn = getattr(other._local, "conn", None)
            if conn is not None:
                conn.close()

    def test_token_estimator_handles_mixed_text(self):
        self.assertGreaterEqual(estimate_token_count("你好 Jarvis 2026"), 5)

    def test_tool_result_idempotency_survives_store_recreation(self):
        self.memory.save_tool_result("req:call", "set_timer", {"success": True, "id": "r1"})
        other = LongTermMemory()
        try:
            self.assertEqual(
                other.get_tool_result("req:call"), {"success": True, "id": "r1"}
            )
        finally:
            conn = getattr(other._local, "conn", None)
            if conn is not None:
                conn.close()


if __name__ == "__main__":
    unittest.main()
