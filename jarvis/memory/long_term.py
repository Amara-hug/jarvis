"""Long-term memory: thread-safe SQLite-backed user profile with confidence tracking."""

import json
import math
import re
import sqlite3
import uuid
import threading
from datetime import datetime, timezone

from jarvis.config import config


def estimate_token_count(text: str) -> int:
    """Conservative token estimate for mixed Chinese/English text."""
    if not text:
        return 0
    cjk = len(re.findall(r"[\u3400-\u9fff]", text))
    non_cjk = re.sub(r"[\u3400-\u9fff]", "", text)
    ascii_words = re.findall(r"[A-Za-z0-9_]+|[^\sA-Za-z0-9_]", non_cjk)
    ascii_cost = sum(max(1, math.ceil(len(part) / 4)) for part in ascii_words)
    return cjk + ascii_cost


def _semantic_terms(text: str) -> set[str]:
    normalized = (text or "").lower()
    terms = set(re.findall(r"[a-z0-9_]{2,}", normalized))
    for block in re.findall(r"[\u3400-\u9fff]+", normalized):
        if len(block) == 1:
            terms.add(block)
        else:
            terms.update(block[i:i + 2] for i in range(len(block) - 1))
    return terms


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
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=5000")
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

            CREATE TABLE IF NOT EXISTS conversation_turns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                request_id TEXT,
                created_at TEXT NOT NULL,
                UNIQUE(conversation_id, request_id, role)
            );

            CREATE TABLE IF NOT EXISTS reminders (
                id TEXT PRIMARY KEY,
                message TEXT NOT NULL,
                fire_at REAL NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                fired_at TEXT
            );

            CREATE TABLE IF NOT EXISTS tool_executions (
                cache_key TEXT PRIMARY KEY,
                tool_name TEXT NOT NULL,
                result_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_profile_category_key
                ON profile(category, key);
            CREATE INDEX IF NOT EXISTS idx_profile_last_accessed
                ON profile(last_accessed);
            CREATE INDEX IF NOT EXISTS idx_conversation_recent
                ON conversation_turns(conversation_id, id DESC);
            CREATE INDEX IF NOT EXISTS idx_reminders_due
                ON reminders(status, fire_at);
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

    # ── Persistent Conversation History ─────────────────────

    def save_exchange(self, conversation_id: str, request_id: str,
                      user_message: str, assistant_message: str):
        """Atomically persist a completed exchange without retry duplicates."""
        now = datetime.now(timezone.utc).isoformat()
        conn = self._get_conn()
        with conn:
            conn.execute(
                """INSERT OR IGNORE INTO conversation_turns
                   (conversation_id, role, content, request_id, created_at)
                   VALUES (?, 'user', ?, ?, ?)""",
                (conversation_id, user_message, request_id, now),
            )
            conn.execute(
                """INSERT OR IGNORE INTO conversation_turns
                   (conversation_id, role, content, request_id, created_at)
                   VALUES (?, 'assistant', ?, ?, ?)""",
                (conversation_id, assistant_message, request_id, now),
            )

    def get_completed_response(self, conversation_id: str,
                               request_id: str) -> str | None:
        row = self._execute(
            """SELECT content FROM conversation_turns
               WHERE conversation_id = ? AND request_id = ? AND role = 'assistant'
               ORDER BY id DESC LIMIT 1""",
            (conversation_id, request_id),
        ).fetchone()
        return str(row["content"]) if row else None

    def get_recent_conversation(self, conversation_id: str,
                                limit: int = 40) -> list[dict]:
        rows = self._execute(
            """SELECT id, role, content, request_id, created_at
               FROM conversation_turns WHERE conversation_id = ?
               ORDER BY id DESC LIMIT ?""",
            (conversation_id, max(1, limit)),
        ).fetchall()
        return [dict(row) for row in reversed(rows)]

    def search_conversation(self, conversation_id: str, query: str,
                            limit: int = 5,
                            exclude_ids: set[int] | None = None) -> list[dict]:
        """Hybrid lexical/recency retrieval that works for Chinese without models."""
        query_terms = _semantic_terms(query)
        if not query_terms:
            return []
        rows = self._execute(
            """SELECT id, role, content, request_id, created_at
               FROM conversation_turns WHERE conversation_id = ?
               ORDER BY id DESC LIMIT 500""",
            (conversation_id,),
        ).fetchall()
        excluded = exclude_ids or set()
        normalized_query = query.lower().strip()
        ranked: list[tuple[float, dict]] = []
        for age, row in enumerate(rows):
            item = dict(row)
            if item["id"] in excluded:
                continue
            terms = _semantic_terms(item["content"])
            overlap = len(query_terms & terms)
            if not overlap and normalized_query not in item["content"].lower():
                continue
            similarity = overlap / math.sqrt(max(1, len(query_terms) * len(terms)))
            phrase_bonus = 0.35 if normalized_query in item["content"].lower() else 0.0
            recency_bonus = 0.12 / (1 + age * 0.04)
            ranked.append((similarity + phrase_bonus + recency_bonus, item))
        ranked.sort(key=lambda pair: (pair[0], pair[1]["id"]), reverse=True)
        return [item for _, item in ranked[:max(0, limit)]]

    def get_conversation_context(self, conversation_id: str, query: str,
                                 recent_limit: int = 24,
                                 semantic_limit: int = 6,
                                 token_budget: int | None = None) -> list[dict]:
        recent = self.get_recent_conversation(conversation_id, recent_limit)
        recent_ids = {item["id"] for item in recent}
        relevant = self.search_conversation(
            conversation_id, query, semantic_limit, recent_ids
        )
        combined = {item["id"]: item for item in relevant + recent}
        ordered = sorted(combined.values(), key=lambda item: item["id"])
        budget = token_budget or config.MAX_CONTEXT_TOKENS
        selected: list[dict] = []
        used = 0
        for item in reversed(ordered):
            cost = estimate_token_count(item["content"]) + 6
            if selected and used + cost > budget:
                continue
            if not selected and cost > budget:
                item = dict(item)
                item["content"] = item["content"][-max(200, budget * 2):]
                cost = estimate_token_count(item["content"]) + 6
            selected.append(item)
            used += cost
        return list(reversed(selected))

    def clear_conversation(self, conversation_id: str | None = None):
        if conversation_id:
            self._execute(
                "DELETE FROM conversation_turns WHERE conversation_id = ?",
                (conversation_id,),
            )
        else:
            self._execute("DELETE FROM conversation_turns")
        self._commit()

    # ── Persistent Reminders ─────────────────────────────────

    def create_reminder(self, message: str, fire_at: float) -> str:
        reminder_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()
        self._execute(
            """INSERT INTO reminders (id, message, fire_at, status, created_at)
               VALUES (?, ?, ?, 'pending', ?)""",
            (reminder_id, message, float(fire_at), now),
        )
        self._commit()
        return reminder_id

    def get_due_reminders(self, now_timestamp: float) -> list[dict]:
        conn = self._get_conn()
        with conn:
            rows = conn.execute(
                """SELECT id, message, fire_at, created_at FROM reminders
                   WHERE status = 'pending' AND fire_at <= ? ORDER BY fire_at""",
                (float(now_timestamp),),
            ).fetchall()
            if rows:
                fired_at = datetime.now(timezone.utc).isoformat()
                conn.executemany(
                    "UPDATE reminders SET status = 'fired', fired_at = ? WHERE id = ?",
                    [(fired_at, row["id"]) for row in rows],
                )
        return [dict(row) for row in rows]

    def list_reminders(self, status: str = "pending") -> list[dict]:
        rows = self._execute(
            """SELECT id, message, fire_at, status, created_at, fired_at
               FROM reminders WHERE status = ? ORDER BY fire_at""",
            (status,),
        ).fetchall()
        return [dict(row) for row in rows]

    def cancel_reminder(self, reminder_id: str) -> bool:
        cursor = self._execute(
            """UPDATE reminders SET status = 'cancelled'
               WHERE id = ? AND status = 'pending'""",
            (reminder_id,),
        )
        self._commit()
        return cursor.rowcount > 0

    # ── Persistent Tool Idempotency ──────────────────────────

    def get_tool_result(self, cache_key: str) -> dict | None:
        row = self._execute(
            "SELECT result_json FROM tool_executions WHERE cache_key = ?",
            (cache_key,),
        ).fetchone()
        if not row:
            return None
        try:
            value = json.loads(row["result_json"])
            return value if isinstance(value, dict) else None
        except json.JSONDecodeError:
            return None

    def save_tool_result(self, cache_key: str, tool_name: str, result: dict):
        now = datetime.now(timezone.utc).isoformat()
        self._execute(
            """INSERT OR IGNORE INTO tool_executions
               (cache_key, tool_name, result_json, created_at)
               VALUES (?, ?, ?, ?)""",
            (cache_key, tool_name, json.dumps(result, ensure_ascii=False), now),
        )
        self._commit()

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
