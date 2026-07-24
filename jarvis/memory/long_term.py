"""Long-term memory: thread-safe SQLite-backed user profile with confidence tracking."""

import json
import sqlite3
import uuid
import threading
from datetime import datetime, timezone

from jarvis.config import config


class LongTermMemory:
    """长期画像: 存储用户的偏好、习惯、目标等结构化信息, 带置信度和衰减."""

    def __init__(self):
        self._local = threading.local()
        self._db_path = config.SQLITE_PATH
        self._init_tables()

    def _get_conn(self):
        """获取当前线程的 SQLite 连接 (线程安全)."""
        if not hasattr(self._local, "conn") or self._local.conn is None:
            conn = sqlite3.connect(self._db_path, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            self._local.conn = conn
        return self._local.conn

    def _execute(self, sql: str, params=()):
        conn = self._get_conn()
        return conn.execute(sql, params)

    def _commit(self):
        self._get_conn().commit()

    def _init_tables(self):
        conn = self._get_conn()
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS profile (
                id TEXT PRIMARY KEY,
                category TEXT NOT NULL,
                key TEXT NOT NULL,
                value TEXT NOT NULL,
                confidence REAL DEFAULT 0.5,
                source TEXT DEFAULT '对话提取',
                last_accessed TEXT,
                access_count INTEGER DEFAULT 0,
                initial_weight REAL DEFAULT 1.0,
                created_at TEXT,
                updated_at TEXT
            );

            CREATE TABLE IF NOT EXISTS memory_snapshots (
                id TEXT PRIMARY KEY,
                conversation_id TEXT,
                type TEXT NOT NULL,
                content TEXT NOT NULL,
                importance REAL DEFAULT 0.5,
                created_at TEXT
            );

            CREATE TABLE IF NOT EXISTS habit_patterns (
                id TEXT PRIMARY KEY,
                trigger_desc TEXT NOT NULL,
                action_template TEXT NOT NULL,
                evidence TEXT DEFAULT '[]',
                confidence REAL DEFAULT 0.3,
                status TEXT DEFAULT 'observing',
                created_at TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_profile_category_key
                ON profile(category, key);
            CREATE INDEX IF NOT EXISTS idx_profile_last_accessed
                ON profile(last_accessed);
        """)
        conn.commit()

    # ── Profile CRUD ──────────────────────────────────────────

    def upsert_profile(self, category: str, key: str, value: str,
                       source: str = "对话提取", confidence: float = 0.5) -> str:
        now = datetime.now(timezone.utc).isoformat()
        existing = self.get_profile(category, key)

        if existing:
            new_confidence = min(existing["confidence"] + 0.05, 1.0)
            self._execute(
                """UPDATE profile SET value = ?, confidence = ?, source = ?,
                   last_accessed = ?, access_count = access_count + 1,
                   updated_at = ?
                   WHERE category = ? AND key = ?""",
                (value, new_confidence, source, now, now, category, key),
            )
            self._commit()
            return existing["id"]
        else:
            entry_id = str(uuid.uuid4())
            self._execute(
                """INSERT INTO profile (id, category, key, value, confidence,
                   source, last_accessed, access_count, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
                (entry_id, category, key, value, confidence, source, now, now, now),
            )
            self._commit()
            return entry_id

    def get_profile(self, category: str, key: str) -> dict | None:
        row = self._execute(
            "SELECT * FROM profile WHERE category = ? AND key = ?",
            (category, key),
        ).fetchone()
        if row is None:
            return None
        return dict(row)

    def get_all_active_profiles(self, min_weight: float = 0.15) -> list[dict]:
        rows = self._execute(
            "SELECT * FROM profile ORDER BY confidence DESC"
        ).fetchall()

        from jarvis.memory.decay import calculate_weight
        active = []
        for r in rows:
            d = dict(r)
            d["current_weight"] = calculate_weight(d)
            if d["current_weight"] >= min_weight:
                active.append(d)
        return active

    def correct_profile(self, category: str, key: str, new_value: str):
        now = datetime.now(timezone.utc).isoformat()
        self._execute(
            """UPDATE profile SET value = ?, confidence = 1.0,
               last_accessed = ?, initial_weight = 1.0, updated_at = ?
               WHERE category = ? AND key = ?""",
            (new_value, now, now, category, key),
        )
        self._commit()

    def delete_profile(self, category: str, key: str):
        self._execute(
            "DELETE FROM profile WHERE category = ? AND key = ?", (category, key)
        )
        self._commit()

    # ── Memory Snapshots ──────────────────────────────────────

    def add_snapshot(self, conversation_id: str, snap_type: str,
                     content: str, importance: float = 0.5) -> str:
        snap_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()
        self._execute(
            """INSERT INTO memory_snapshots (id, conversation_id, type, content,
               importance, created_at) VALUES (?, ?, ?, ?, ?, ?)""",
            (snap_id, conversation_id, snap_type, content, importance, now),
        )
        self._commit()
        return snap_id

    # ── Habit Patterns ────────────────────────────────────────

    def upsert_habit(self, trigger_desc: str, action_template: str,
                     evidence_id: str, confidence_delta: float = 0.2) -> dict:
        existing = self._execute(
            "SELECT * FROM habit_patterns WHERE trigger_desc = ? AND action_template = ?",
            (trigger_desc, action_template),
        ).fetchone()

        if existing:
            evidence = json.loads(existing["evidence"])
            if evidence_id not in evidence:
                evidence.append(evidence_id)
            new_conf = min(existing["confidence"] + confidence_delta, 1.0)
            new_status = "proposed" if new_conf > 0.6 else existing["status"]
            self._execute(
                """UPDATE habit_patterns SET confidence = ?, evidence = ?,
                   status = ? WHERE id = ?""",
                (new_conf, json.dumps(evidence), new_status, existing["id"]),
            )
            self._commit()
            return {
                "id": existing["id"], "trigger_desc": trigger_desc,
                "action_template": action_template, "confidence": new_conf,
                "status": new_status,
            }
        else:
            hid = str(uuid.uuid4())
            now = datetime.now(timezone.utc).isoformat()
            self._execute(
                """INSERT INTO habit_patterns (id, trigger_desc, action_template,
                   evidence, confidence, status, created_at)
                   VALUES (?, ?, ?, ?, ?, 'observing', ?)""",
                (hid, trigger_desc, action_template, json.dumps([evidence_id]), 0.3, now),
            )
            self._commit()
            return {
                "id": hid, "trigger_desc": trigger_desc,
                "action_template": action_template, "confidence": 0.3,
                "status": "observing",
            }


# 全局单例
long_term = LongTermMemory()
