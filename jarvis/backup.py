"""Daily copies of the local database, and a start that survives a damaged one.

The copies stay on this computer. Something deleted in Jarvis remains in the older
copies until newer ones have replaced them.
"""

import logging
import os
import re
import shutil
import sqlite3
import sys
import threading
import time
from contextlib import closing
from datetime import date, datetime
from pathlib import Path

from jarvis.config import config

logger = logging.getLogger(__name__)

REFRESH_SECONDS = 6 * 3600
CHECK_SECONDS = 1800
_NAME = re.compile(r"jarvis-\d{4}-\d{2}-\d{2}\.db")
_lock = threading.Lock()
# Shown in the self-check.
last_error = ""


def copies() -> list[Path]:
    """The daily copies, newest first. Other files in the folder are never touched."""
    try:
        return sorted((path for path in Path(config.BACKUP_DIR).iterdir() if _NAME.fullmatch(path.name)),
                      reverse=True)
    except OSError:
        return []


def saved_at(copy: Path) -> str:
    when = datetime.fromtimestamp(copy.stat().st_mtime)
    return f"{when.year}年{when.month}月{when.day}日 {when:%H:%M}"


def damage(path: Path) -> str:
    """Describe what is wrong with a database file, or return an empty string."""
    if not path.stat().st_size:
        return "the file is empty"  # SQLite would start a new database in it without a word.
    try:
        with closing(sqlite3.connect(path, timeout=5)) as conn:
            problems = [row[0] for row in conn.execute("PRAGMA quick_check(20)")]
    except sqlite3.OperationalError:
        raise  # Busy, no permission or a full disk. The file itself may be fine.
    except sqlite3.DatabaseError as exc:
        return str(exc)
    # The search index can be rebuilt and is no reason to go back to an older copy.
    return "; ".join(text for text in problems if text != "ok" and "FTS" not in text)


def _usable(copy: Path) -> bool:
    try:
        return not damage(copy)
    except (OSError, sqlite3.Error):
        return False


def _exchange(database: Path, copy: Path | None, label: str) -> Path:
    """Put the copy in place of the current files and keep those in the backup folder.

    They are never deleted, because they may be the only ones with the latest entries.
    """
    folder = Path(config.BACKUP_DIR)
    folder.mkdir(parents=True, exist_ok=True)
    aside = folder / f"{label}-{datetime.now():%Y-%m-%d-%H%M%S}.db"
    temp = Path(f"{database}.tmp")
    try:
        if copy:
            shutil.copyfile(copy, temp)  # Before anything moves, because the disk may be full.
        for suffix in ("", "-wal", "-shm"):
            part, kept = Path(f"{database}{suffix}"), Path(f"{aside}{suffix}")
            if part.exists():
                try:
                    shutil.move(part, kept)
                except OSError:
                    # Still open somewhere. Windows then allows a copy but not the removal.
                    kept.unlink(missing_ok=True)
                    raise
        if copy:
            os.replace(temp, database)
    finally:
        temp.unlink(missing_ok=True)
    return aside


def repair(path: str) -> str:
    """Replace a damaged database before it is opened. Returns a notice for the user, or ""."""
    database = Path(path)
    if not database.is_file():
        return ""
    problem = damage(database)
    if not problem:
        return ""
    logger.error("The database is damaged: %s", problem)
    copy = next(filter(_usable, copies()), None)
    try:
        aside = _exchange(database, copy, "damaged")
    except OSError as exc:
        raise RuntimeError("数据库文件已损坏，但无法替换它。请退出所有 Jarvis 窗口后重新启动。") from exc
    if copy:
        logger.warning("Restored the database from %s", copy.name)
        result = f"已恢复到 {saved_at(copy)} 的备份，在那之后的内容可能缺失。"
    else:
        result = "没有可用的备份，只能重新开始。"
    return f"数据库文件损坏，{result}损坏的文件保留在备份文件夹中，名为 {aside.name}。"


def run() -> Path | None:
    """Copy the database unless the newest copy is recent enough."""
    database = Path(config.SQLITE_PATH)
    if not config.BACKUP_KEEP or not database.is_file():
        return None
    with _lock:
        existing = copies()
        if existing and 0 <= time.time() - existing[0].stat().st_mtime < REFRESH_SECONDS:
            return None
        target = Path(config.BACKUP_DIR) / f"jarvis-{date.today()}.db"
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(f"{target.stem}-{os.getpid()}.tmp")
        try:
            with closing(sqlite3.connect(database, timeout=5)) as source, closing(sqlite3.connect(temp)) as copy:
                source.backup(copy)
                # One plain file, which can also be opened from a write-protected folder.
                copy.execute("PRAGMA journal_mode=DELETE")
            problem = damage(temp)
            if problem:
                raise RuntimeError(f"the new copy is damaged: {problem}")
            os.replace(temp, target)
        finally:
            temp.unlink(missing_ok=True)
        for old in copies()[config.BACKUP_KEEP:]:
            old.unlink()
        return target


def run_safely():
    """A failed copy must never disturb the conversation."""
    global last_error
    try:
        run()
        last_error = ""
    except Exception as exc:
        last_error = f"{type(exc).__name__}: {exc}"
        logger.warning("Backup failed: %s", last_error)


def keep_current():
    """Make copies for as long as Jarvis runs, which can be many days."""
    def loop():
        while True:
            run_safely()
            time.sleep(CHECK_SECONDS)

    threading.Thread(target=loop, daemon=True, name="jarvis-backup").start()


def status() -> tuple[bool, str]:
    if not config.BACKUP_KEEP:
        return True, "已关闭"
    if last_error:
        return False, f"备份失败，{last_error}"
    existing = copies()
    if not existing:
        return True, "还没有备份，启动后会自动创建"
    return True, f"共 {len(existing)} 份，最近一份 {saved_at(existing[0])}"


def _summary(copy: Path) -> str:
    try:
        with closing(sqlite3.connect(copy)) as conn:
            turns, = conn.execute("SELECT count(*) FROM conversation_turns WHERE role = 'user'").fetchone()
            waiting, = conn.execute("SELECT count(*) FROM reminders WHERE status = 'pending'").fetchone()
        return f"{saved_at(copy)}  {turns} 轮对话，{waiting} 条待提醒"
    except sqlite3.Error:
        return f"{saved_at(copy)}  无法读取"


def restore():
    """Let the user choose a copy in the terminal. Jarvis must not be running."""
    found = copies()
    if not found:
        print("还没有备份。")
        return
    print("可以恢复的备份：")
    for number, copy in enumerate(found, 1):
        print(f"  {number}. {_summary(copy)}")
    answer = input("输入编号恢复，直接按回车取消：").strip()
    chosen = found[int(answer) - 1] if answer.isdigit() and 1 <= int(answer) <= len(found) else None
    if not chosen:
        print("没有恢复。")
    elif not _usable(chosen):
        print("这份备份已损坏，没有恢复。请选择其他备份。")
    else:
        database = Path(config.SQLITE_PATH)
        existed = database.exists()
        try:
            aside = _exchange(database, chosen, "replaced")
        except OSError as exc:
            sys.exit(f"没有恢复，当前数据没有变化。请先退出所有 Jarvis 窗口。{exc}")
        print("已恢复，重新启动 Jarvis 即可。" + (f"\n恢复前的数据保留为 {aside}" if existed else ""))
