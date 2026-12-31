import os
import sqlite3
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

    def test_upgrade_keeps_old_history_and_excludes_knowledge_after_restart(self):
        config.SQLITE_PATH = os.path.join(self._temp_dir.name, "legacy.db")
        conn = sqlite3.connect(config.SQLITE_PATH)
        try:
            conn.executescript("""
                CREATE TABLE conversation_turns (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id TEXT NOT NULL,
                    role TEXT NOT NULL, content TEXT NOT NULL, request_id TEXT,
                    created_at TEXT NOT NULL, UNIQUE(conversation_id, request_id, role)
                );
                INSERT INTO conversation_turns VALUES (1, 'a', 'user', '保留历史', 'old', '2025');
            """)
        finally:
            conn.close()
        store = LongTermMemory()
        try:
            store.save_exchange("a", "new", "/kb 资料", "隔离资料", include_in_context=False)
        finally:
            store._get_conn().close()
        store = LongTermMemory()
        try:
            self.assertEqual(len(store.get_recent_conversation("a")), 3)
            context = store.get_conversation_context("a", "资料")
            self.assertEqual([t["content"] for t in context], ["保留历史"])
            if store._fts:
                self.assertEqual(store._execute("SELECT count(*) FROM conversation_search").fetchone()[0], 1)
        finally:
            store._get_conn().close()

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

    def test_long_chinese_reply_stays_in_budget(self):
        self.memory.save_exchange("a", "r1", "测试", "长" * 5000 + "结束")
        turns = self.memory.get_conversation_context("a", "长", token_budget=1000)
        self.assertTrue(turns[-1]["content"].endswith("结束"))
        self.assertLessEqual(sum(estimate_token_count(t["content"]) + 6 for t in turns), 1000)
        self.assertEqual(self.memory.get_conversation_context("a", "测试", token_budget=0), [])

    def test_search_is_case_insensitive_and_scoped_even_without_fts(self):
        self.memory.save_exchange("a", "r1", "PyCharm 的项目叫 Blue_Plan", "没问题")
        self.memory.save_exchange("b", "r1", "PyCharm 其他项目", "已收到")
        self.memory.save_exchange("a", "r1", "不允许覆盖", "无效")
        for enabled in {False, self.memory._fts}:
            with self.subTest(fts=enabled):
                self.memory._fts = enabled
                for term in ("pycharm", "Blue_Plan", "项目", "蓝图 OR PyCharm"):
                    found = self.memory.search_conversation("a", term)
                    self.assertEqual([t["content"] for t in found], ["PyCharm 的项目叫 Blue_Plan"])

    def test_existing_rows_backfill_and_clear_with_the_index(self):
        if not self.memory._fts:
            self.skipTest("SQLite build lacks FTS5")
        self.memory._fts = False
        self.memory.save_exchange("a", "1", "旧项目星河", "已保存")
        self.memory.save_exchange("b", "2", "旧项目星河", "其他会话")
        store = LongTermMemory()
        try:
            self.assertEqual(len(store.search_conversation("a", "星河")), 1)
            store.clear_conversation("a")
            self.assertEqual(store.search_conversation("a", "星河"), [])
            self.assertEqual(len(store.search_conversation("b", "星河")), 1)
            self.assertEqual(store._execute("SELECT count(*) FROM conversation_search").fetchone()[0], 2)
            store.clear_conversation()
            self.assertEqual(store._execute("SELECT count(*) FROM conversation_search").fetchone()[0], 0)
        finally:
            store._get_conn().close()

    def test_profile_order_survives_restart_correction_and_deletion(self):
        # A pre-upgrade row has no corresponding version.
        self.memory._execute(
            "INSERT INTO profile(id, category, key, value) VALUES (?, ?, ?, ?)",
            ("existing", "goal", "运动", "跑步"),
        )
        self.memory._commit()
        old = self.memory.reserve_profile_revision()
        self.memory.correct_profile("goal", "运动", "游泳")
        self.memory.upsert_profile("goal", "运动", "跑步", revision=old)
        self.assertEqual(self.memory.get_profile("goal", "运动")["value"], "游泳")
        self.memory.delete_profile("goal", "运动")
        other = LongTermMemory()
        try:
            other.upsert_profile("goal", "运动", "跑步", revision=old)
            self.assertIsNone(other.get_profile("goal", "运动"))
            newer = other.reserve_profile_revision()
            other.upsert_profile("goal", "运动", "散步", revision=newer)
            self.assertEqual(self.memory.get_profile("goal", "运动")["value"], "散步")
        finally:
            other._get_conn().close()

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
