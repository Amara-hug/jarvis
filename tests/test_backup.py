"""Copies, repair and restore in a temporary folder. Never the real database."""
import os
import shutil
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from jarvis import __main__ as launcher
from jarvis import backup, diagnostics
from jarvis.config import config
from tests.test_server import ScratchMemory


class BackupTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.database = Path(folder.name) / "data.db"
        self.folder = Path(folder.name) / "copies"
        self.replace(config, "SQLITE_PATH", str(self.database))
        self.replace(config, "BACKUP_DIR", str(self.folder))
        self.replace(config, "BACKUP_KEEP", 3)
        self.replace(backup, "last_error", "")

    def replace(self, *args, **kwargs):
        p = patch.object(*args, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def start(self, *messages):
        """Start Jarvis, chat, and exit. Return every question so far and the notices shown."""
        db = ScratchMemory()
        try:
            for message in messages:
                db.save_exchange("a", message, message, "好")
            notices = [row["message"] for row in db.get_due_reminders(time.time() + 1)]
            return [row["content"] for row in db.get_recent_conversation("a") if row["role"] == "user"], notices
        finally:
            db.close()

    def copy(self, days_ago=0):
        """Make a copy that looks as if it was made some days ago."""
        with patch.object(backup, "date") as today:
            today.today.return_value = date.today() - timedelta(days=days_ago)
            made = backup.run()
        when = time.time() - days_ago * 86400 - backup.REFRESH_SECONDS - 1
        os.utime(made, (when, when))
        return made

    def names(self):
        return sorted(path.name for path in self.folder.iterdir())

    def spoil(self, path, how):
        data = bytearray(path.read_bytes())
        if how == "overwritten":
            data[:4096] = bytes(4096)
        elif how == "one page":
            data[4096:8192] = b"\xff" * 4096
        elif how == "emptied":
            data.clear()
        else:
            del data[len(data) // 2:]
        path.write_bytes(data)
        return bytes(data)

    def test_one_copy_a_day_is_refreshed_and_only_own_old_copies_are_removed(self):
        self.assertIsNone(backup.run())  # No database yet.
        self.start("第一条")
        for days in (5, 4, 3, 2):
            self.copy(days)
        (self.folder / "照片.db").write_bytes(b"x")
        today = self.copy()
        self.start("第二条")
        self.assertEqual(backup.run(), today)
        self.assertIsNone(backup.run())  # Recent enough.
        expected = [f"jarvis-{date.today() - timedelta(days=days)}.db" for days in (3, 2, 0)]
        self.assertEqual(self.names(), [*expected, "照片.db"])
        with closing(sqlite3.connect(today)) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM conversation_turns").fetchone()[0], 4)
            self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0], "delete")

    def test_copies_can_be_turned_off(self):
        self.start("第一条")
        with patch.object(config, "BACKUP_KEEP", 0):
            self.assertIsNone(backup.run())
            self.assertEqual(backup.status(), (True, "已关闭"))
        self.assertFalse(self.folder.exists())

    def test_a_failed_copy_is_reported_and_keeps_the_previous_one(self):
        self.start("第一条")
        good = self.copy().read_bytes()
        with patch.object(backup, "damage", return_value="bad page"), self.assertLogs("jarvis.backup", "WARNING"):
            backup.run_safely()
        ok, text = backup.status()
        self.assertFalse(ok)
        self.assertIn("备份失败", text)
        name, = self.names()
        self.assertEqual((self.folder / name).read_bytes(), good)
        backup.run_safely()
        self.assertRegex(str(backup.status()), r"True, '共 1 份，最近一份 \d+年")

    def test_healthy_or_new_database_is_not_touched(self):
        self.assertEqual(backup.repair(str(self.database)), "")
        self.assertFalse(self.database.exists())
        self.start("第一条")
        before = self.database.read_bytes()
        self.assertEqual(backup.repair(str(self.database)), "")
        self.assertEqual(self.database.read_bytes(), before)
        self.assertFalse(self.folder.exists())

    def test_damaged_database_is_replaced_by_the_newest_good_copy(self):
        for how in ("overwritten", "one page", "emptied", "cut off"):
            with self.subTest(how):
                shutil.rmtree(self.folder, ignore_errors=True)
                self.database.unlink(missing_ok=True)
                self.start("很早以前")
                self.copy(2)
                self.start("昨天")
                self.copy(1)
                self.start("今天")
                self.spoil(self.copy(), "cut off")
                spoiled = self.spoil(self.database, how)
                with self.assertLogs("jarvis.backup", "WARNING"):
                    questions, (notice,) = self.start()
                self.assertEqual(questions, ["很早以前", "昨天"])
                self.assertIn("已恢复到", notice)
                kept, = self.folder.glob("damaged-*.db")
                self.assertIn(kept.name, notice)
                self.assertEqual(kept.read_bytes(), spoiled)
                self.assertEqual(len(backup.copies()), 3)
                self.assertEqual(self.start("继续用"), (["很早以前", "昨天", "继续用"], []))

    def test_without_a_copy_jarvis_still_starts_and_says_what_happened(self):
        self.start("第一条")
        self.spoil(self.database, "overwritten")
        with self.assertLogs("jarvis.backup", "ERROR"):
            questions, (notice,) = self.start()
        self.assertEqual(questions, [])
        self.assertIn("没有可用的备份", notice)

    def test_files_still_in_use_are_not_replaced(self):
        def in_use(source, target):
            # What Windows does: the copy works, removing the original does not.
            shutil.copyfile(source, target)
            raise PermissionError("in use")

        self.start("第一条")
        self.copy()
        before = self.names()
        with patch.object(backup.shutil, "move", side_effect=in_use):
            with patch("builtins.input", return_value="1"), patch("builtins.print"), \
                 self.assertRaisesRegex(SystemExit, "当前数据没有变化"):
                backup.restore()
            self.assertEqual(self.start()[0], ["第一条"])
            spoiled = self.spoil(self.database, "overwritten")
            with self.assertLogs("jarvis.backup", "ERROR"), self.assertRaisesRegex(RuntimeError, "退出所有 Jarvis"):
                self.start()
        self.assertEqual(self.database.read_bytes(), spoiled)
        self.assertEqual(self.names(), before)
        self.assertFalse(Path(f"{self.database}.tmp").exists())

    def test_a_busy_database_is_not_mistaken_for_a_damaged_one(self):
        self.start("第一条")
        with patch.object(backup.sqlite3, "connect", side_effect=sqlite3.OperationalError("database is locked")), \
             self.assertRaises(sqlite3.OperationalError):
            backup.repair(str(self.database))
        self.assertEqual(self.start()[0], ["第一条"])

    def test_user_chooses_a_copy_to_restore(self):
        def restore(answer):
            with patch("builtins.input", return_value=answer), patch("builtins.print") as shown:
                backup.restore()
            return "\n".join(str(call.args[0]) for call in shown.call_args_list)

        self.assertIn("还没有备份", restore("1"))
        self.start("第一条")
        self.copy(1)
        self.start("误操作")
        self.copy()
        for answer in ("", "0", "3", "abc"):
            self.assertIn("没有恢复", restore(answer))
        self.assertEqual(self.start()[0], ["第一条", "误操作"])
        text = restore("2")
        self.assertIn("2 轮对话，0 条待提醒", text)
        self.assertIn("已恢复", text)
        self.assertEqual(self.start(), (["第一条"], []))
        replaced, = self.folder.glob("replaced-*.db")
        self.assertIn(str(replaced), text)
        self.spoil(self.folder / f"jarvis-{date.today()}.db", "overwritten")
        self.assertIn("这份备份已损坏", restore("1"))
        self.assertEqual(self.start()[0], ["第一条"])

    def test_self_check_shows_the_copies_and_a_missing_holiday_plan(self):
        def check(name, today):
            with patch.object(diagnostics, "date") as clock:
                clock.today.return_value = today
                found, = (c for c in diagnostics.runtime_checks()["checks"] if c["name"] == name)
            return found["ok"], found["detail"]

        self.assertEqual(check("backup", date(2027, 1, 1)), (True, "还没有备份，启动后会自动创建"))
        self.assertEqual(check("holidays", date(2027, 11, 30)), (True, "放假安排已收录"))
        ok, detail = check("holidays", date(2089, 12, 1))
        self.assertFalse(ok)
        self.assertIn("2089、2090 年", detail)

    def test_restore_refuses_while_jarvis_is_running(self):
        with patch("sys.argv", ["jarvis", "--restore"]), patch.object(backup, "restore") as restore:
            with patch.object(launcher, "bind_server_socket", side_effect=SystemExit("running")), \
                 self.assertRaises(SystemExit):
                launcher.main()
            restore.assert_not_called()
            with patch.object(launcher, "bind_server_socket"):
                launcher.main()
            restore.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
