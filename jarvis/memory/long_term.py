"""Long-term memory: thread-safe SQLite-backed user profile with confidence tracking."""

import hashlib
import json
import math
import re
import sqlite3
import time
import uuid
import threading
from collections import Counter
from datetime import datetime, timezone

from jarvis import backup
from jarvis.config import config
from jarvis.reminders import next_occurrence, occurrences, on_a_workday


def estimate_token_count(text: str) -> int:
    """Conservative token estimate for mixed Chinese/English text."""
    if not text:
        return 0
    cjk = len(re.findall(r"[\u3400-\u9fff]", text))
    non_cjk = re.sub(r"[\u3400-\u9fff]", "", text)
    ascii_words = re.findall(r"[A-Za-z0-9_]+|[^\sA-Za-z0-9_]", non_cjk)
    ascii_cost = sum(max(1, math.ceil(len(part) / 4)) for part in ascii_words)
    return cjk + ascii_cost


def semantic_terms(text: str) -> set[str]:
    normalized = (text or "").lower()
    terms = set(re.findall(r"[a-z0-9_]{2,}", normalized))
    for block in re.findall(r"[\u3400-\u9fff]+", normalized):
        if len(block) == 1:
            terms.add(block)
        else:
            terms.update(block[i:i + 2] for i in range(len(block) - 1))
    return terms


# Found in almost every message. Two of these together say nothing about its topic.
_COMMON = frozenset("的了是在我你他她它们这那有没不很也都就还吗呢吧啊么什怎样为个些多少几上下次好谢请帮给把被让"
                    "会能可要想说看做来去到和与或但一今明昨天现时候知道觉得以后前再又才只最更问告诉叫继续")


def topic_terms(text: str) -> set[str]:
    return {term for term in semantic_terms(text) if not _COMMON.issuperset(term)}


def _excerpt(text: str, wanted: set[str], width: int = 160) -> str:
    """The part of a message that shares most words with the question, on one line."""
    flat = " ".join(text.split())
    lower = flat.lower()
    places = [place for place in map(lower.find, wanted) if place >= 0]
    best = max(places, key=lambda p: sum(p <= q < p + width for q in places), default=0)
    start = max(0, min(best - width // 4, len(flat) - width))
    return "…" * (start > 0) + flat[start:start + width] + "…" * (start + width < len(flat))


def steady_start(messages: list[dict], budget: int, start: int | None, limit: int = 80) -> int:
    """Index of the first message to send along with the next question.

    DeepSeek bills a repeated beginning at a thirtieth of the normal price. So the start
    stays where it was until the window is full, and then a third is dropped at once.
    Dropping one exchange per question would change the beginning every time.
    """
    costs = [estimate_token_count(message["content"]) + 6 for message in messages]
    if start is not None and len(messages) - start <= limit and sum(costs[start:]) <= budget:
        return start
    for room, count in ((budget * 2 // 3, limit * 2 // 3), (budget, limit)):
        first = len(messages)
        for index in range(len(messages) - 1, max(-1, len(messages) - 1 - count), -1):
            room -= costs[index]
            if room < 0:
                break
            if messages[index]["role"] == "user":
                first = index
        if first < len(messages):
            return first
    return len(messages)


def _index_terms(text: str) -> str:
    # Feed the same Chinese bigrams and English words to FTS and the ranker.
    # Include individual characters so one-character searches still work.
    return " ".join(sorted(semantic_terms(text) | set(re.findall(r"[\u3400-\u9fff]", text))))


class LongTermMemory:
    """长期画像: 存储用户的偏好、习惯、目标等结构化信息, 带置信度和衰减."""

    def __init__(self):
        self._local = threading.local()
        self._db_path = config.SQLITE_PATH
        notice = backup.repair(self._db_path)
        self._init_tables()
        if notice:
            # Every version shows due reminders and keeps them until they are acknowledged.
            self.create_reminder(notice, time.time())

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

            CREATE TABLE IF NOT EXISTS profile_clock (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                revision INTEGER NOT NULL
            );
            INSERT OR IGNORE INTO profile_clock (id, revision) VALUES (1, 0);

            CREATE TABLE IF NOT EXISTS profile_versions (
                field TEXT PRIMARY KEY,
                revision INTEGER NOT NULL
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

            CREATE TABLE IF NOT EXISTS proactive_settings (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                daily_enabled INTEGER NOT NULL DEFAULT 0,
                summary_time TEXT NOT NULL DEFAULT '20:30',
                habits_enabled INTEGER NOT NULL DEFAULT 0,
                scanned_at REAL
            );
            INSERT OR IGNORE INTO proactive_settings(id) VALUES (1);

            CREATE TABLE IF NOT EXISTS proactive_deliveries (
                day TEXT NOT NULL,
                event_key TEXT NOT NULL,
                PRIMARY KEY(day, event_key)
            );

            CREATE TABLE IF NOT EXISTS conversation_turns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                request_id TEXT,
                created_at TEXT NOT NULL,
                include_in_context INTEGER NOT NULL DEFAULT 1,
                UNIQUE(conversation_id, request_id, role)
            );

            CREATE TABLE IF NOT EXISTS reminders (
                id TEXT PRIMARY KEY,
                message TEXT NOT NULL,
                fire_at REAL NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                fired_at TEXT,
                repeat TEXT NOT NULL DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS tool_executions (
                cache_key TEXT PRIMARY KEY,
                tool_name TEXT NOT NULL,
                result_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS model_usage (
                day TEXT NOT NULL,
                purpose TEXT NOT NULL,
                model TEXT NOT NULL,
                peak INTEGER NOT NULL,
                requests INTEGER NOT NULL,
                repeated INTEGER NOT NULL,
                fresh INTEGER NOT NULL,
                output INTEGER NOT NULL,
                PRIMARY KEY(day, purpose, model, peak)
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
        # Existing chats remain usable. New knowledge results are display-only.
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(conversation_turns)")}
        if "include_in_context" not in columns:
            conn.execute("""ALTER TABLE conversation_turns
                            ADD COLUMN include_in_context INTEGER NOT NULL DEFAULT 1""")
        # Earlier versions ignore this column, so switching back stays possible.
        if "repeat" not in {row["name"] for row in conn.execute("PRAGMA table_info(reminders)")}:
            conn.execute("ALTER TABLE reminders ADD COLUMN repeat TEXT NOT NULL DEFAULT ''")
        # Saved by a version that did not know this holiday.
        for row in conn.execute("SELECT id, fire_at, repeat FROM reminders "
                                "WHERE status = 'pending' AND repeat = 'weekdays'").fetchall():
            moved = on_a_workday(row["fire_at"], row["repeat"])
            if moved != row["fire_at"]:
                conn.execute("UPDATE reminders SET fire_at = ? WHERE id = ?", (moved, row["id"]))
        conn.commit()
        self._fts = bool(conn.execute(
            "SELECT sqlite_compileoption_used('ENABLE_FTS5')"
        ).fetchone()[0])
        if self._fts:
            self._init_search(conn)

    def _init_search(self, conn):
        """Backfill existing turns once. Older SQLite builds use the scan path."""
        conn.create_function("index_terms", 1, _index_terms)
        with conn:
            conn.execute("""
                CREATE VIRTUAL TABLE IF NOT EXISTS conversation_search
                USING fts5(terms, tokenize="unicode61 tokenchars '_'", detail=none, columnsize=0)
            """)
            conn.execute("""
                INSERT INTO conversation_search(rowid, terms)
                SELECT id, index_terms(content) FROM conversation_turns
                WHERE include_in_context = 1 AND id > (SELECT coalesce(max(rowid), 0) FROM conversation_search)
            """)

    # ── Profile CRUD ──────────────────────────────────────────

    @staticmethod
    def _next_revision(conn) -> int:
        # The first write holds SQLite's writer lock until the caller commits.
        conn.execute("UPDATE profile_clock SET revision = revision + 1 WHERE id = 1")
        return conn.execute("SELECT revision FROM profile_clock WHERE id = 1").fetchone()[0]

    def reserve_profile_revision(self) -> int:
        """Order messages across windows before any slow model work starts."""
        conn = self._get_conn()
        with conn:
            return self._next_revision(conn)

    def _claim_field(self, conn, category: str, key: str, revision: int | None = None) -> bool:
        # Keep only the field fingerprint and its revision after deletion.
        field = hashlib.sha256(json.dumps([category, key]).encode("utf-8")).hexdigest()
        if revision is None:
            revision = self._next_revision(conn)
        cursor = conn.execute(
            """INSERT INTO profile_versions(field, revision) VALUES (?, ?)
               ON CONFLICT(field) DO UPDATE SET revision = excluded.revision
               WHERE excluded.revision > profile_versions.revision""",
            (field, revision),
        )
        return cursor.rowcount == 1

    def upsert_profile(self, category: str, key: str, value: str,
                       source: str = "对话提取", confidence: float = 0.5,
                       *, revision: int | None = None) -> str | None:
        now = datetime.now(timezone.utc).isoformat()
        conn = self._get_conn()
        with conn:
            if not self._claim_field(conn, category, key, revision):
                return None
            existing = self.get_profile(category, key)
            if existing:
                conn.execute(
                    """UPDATE profile SET value = ?, confidence = ?, source = ?,
                       last_accessed = ?, access_count = access_count + 1, updated_at = ?
                       WHERE id = ?""",
                    (value, min(existing["confidence"] + 0.05, 1.0), source,
                     now, now, existing["id"]),
                )
                return existing["id"]
            entry_id = str(uuid.uuid4())
            conn.execute(
                """INSERT INTO profile (id, category, key, value, confidence,
                   source, last_accessed, access_count, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
                (entry_id, category, key, value, confidence, source, now, now, now),
            )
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
        conn = self._get_conn()
        with conn:
            self._claim_field(conn, category, key)
            conn.execute(
                """UPDATE profile SET value = ?, confidence = 1.0,
                   last_accessed = ?, initial_weight = 1.0, updated_at = ?
                   WHERE category = ? AND key = ?""",
                (new_value, now, now, category, key),
            )

    def delete_profile(self, category: str, key: str):
        conn = self._get_conn()
        with conn:
            self._claim_field(conn, category, key)
            conn.execute("DELETE FROM profile WHERE category = ? AND key = ?", (category, key))

    def forget_profile(self, *, profile_id: str | None = None, key: str | None = None) -> str:
        """Prefer the selected ID. Legacy key-only callers must match exactly one row."""
        if (profile_id is None) == (key is None):
            raise ValueError("Specify either profile_id or key")
        conn = self._get_conn()
        with conn:
            # Resolve the ID and advance the version in the same write transaction.
            conn.execute("BEGIN IMMEDIATE")
            if profile_id is not None:
                rows = conn.execute(
                    "SELECT id, category, key FROM profile WHERE id = ?", (profile_id,)
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, category, key FROM profile WHERE key = ? LIMIT 2", (key,)
                ).fetchall()
            if not rows:
                return "not_found"
            if len(rows) > 1:
                return "ambiguous"
            row = rows[0]
            self._claim_field(conn, row["category"], row["key"])
            conn.execute("DELETE FROM profile WHERE id = ?", (row["id"],))
            return "ok"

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
                      user_message: str, assistant_message: str, *, include_in_context: bool = True):
        """Atomically persist a completed exchange without retry duplicates."""
        now = datetime.now(timezone.utc).isoformat()
        conn = self._get_conn()
        with conn:
            for role, content in (("user", user_message), ("assistant", assistant_message)):
                cursor = conn.execute(
                    """INSERT OR IGNORE INTO conversation_turns
                       (conversation_id, role, content, request_id, created_at, include_in_context)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (conversation_id, role, content, request_id, now, include_in_context),
                )
                if include_in_context and self._fts and cursor.rowcount:
                    conn.execute(
                        "INSERT INTO conversation_search(rowid, terms) VALUES (?, ?)",
                        (cursor.lastrowid, _index_terms(content)),
                    )

    def get_completed_response(self, conversation_id: str,
                               request_id: str) -> str | None:
        row = self.get_completed_turn(conversation_id, request_id)
        return row["content"] if row else None

    def get_completed_turn(self, conversation_id: str, request_id: str) -> dict | None:
        row = self._execute(
            """SELECT content, include_in_context FROM conversation_turns
               WHERE conversation_id = ? AND request_id = ? AND role = 'assistant'
               ORDER BY id DESC LIMIT 1""",
            (conversation_id, request_id),
        ).fetchone()
        return dict(row) if row else None

    def get_recent_conversation(self, conversation_id: str,
                                limit: int = 40, *, for_context: bool = False) -> list[dict]:
        rows = self._execute(
            """SELECT id, role, content, request_id, created_at
               FROM conversation_turns WHERE conversation_id = ? AND (? = 0 OR include_in_context = 1)
               ORDER BY id DESC LIMIT ?""",
            (conversation_id, int(for_context), max(1, limit)),
        ).fetchall()
        return [dict(row) for row in reversed(rows)]

    def search_conversation(self, conversation_id: str, query: str,
                            limit: int = 5,
                            exclude_ids: set[int] | None = None) -> list[dict]:
        """Find messages on the same topic. Works for Chinese without any model.

        The words shared with the query have to be telling: at most one message in twenty
        contains all of them. So one rare word is enough, while frequent ones are not.
        """
        wanted = topic_terms(query)
        if not wanted or limit <= 0:
            return []
        terms = sorted(wanted, key=lambda term: (-len(term), term))[:64]
        if self._fts:
            # Quoting treats words such as AND/OR/NOT as literal search terms.
            # The best matches come first, so that frequent words cannot crowd out a rare one.
            match = " OR ".join(f'"{term}"' for term in terms)
            rows = self._execute(
                """SELECT t.id, t.role, t.content, t.request_id, t.created_at
                   FROM conversation_search
                   JOIN conversation_turns AS t ON t.id = conversation_search.rowid
                   WHERE conversation_search MATCH ? AND t.conversation_id = ? AND t.include_in_context = 1
                   ORDER BY conversation_search.rank LIMIT 500""",
                (match, conversation_id),
            ).fetchall()
        else:
            where = " OR ".join("instr(lower(content), ?) > 0" for _ in terms)
            rows = self._execute(
                f"""SELECT id, role, content, request_id, created_at
                    FROM conversation_turns
                    WHERE conversation_id = ? AND include_in_context = 1 AND ({where})
                    ORDER BY id DESC LIMIT 500""",
                (conversation_id, *terms),
            ).fetchall()
        total, = self._execute("SELECT count(*) FROM conversation_turns "
                               "WHERE conversation_id = ? AND include_in_context = 1", (conversation_id,)).fetchone()
        # In a short conversation no word is frequent yet. In a very long one the limit above hides some matches.
        total = min(max(total, 100), 5000)
        shared = [(row, wanted & (semantic_terms(row["content"]) | set(row["content"].lower()))) for row in rows]
        count = Counter(term for _, words in shared for term in words)
        shared.sort(key=lambda pair: (sum(math.log(total / count[term]) for term in pair[1]), pair[0]["id"]),
                    reverse=True)
        found: list[dict] = []
        for row, words in shared:
            if len(found) == limit:
                break
            # In a long query a single shared word is a coincidence.
            if (len(words) * 12 >= len(wanted) and row["id"] not in (exclude_ids or ())
                    and sum(words <= others for _, others in shared) * 20 <= total
                    and all(row["content"] != other["content"] for other in found)):
                found.append(dict(row))
        return found

    def get_conversation_context(self, conversation_id: str, query: str, *,
                                 start_id: int | None = None, recent_limit: int = 80,
                                 related_limit: int = 5,
                                 token_budget: int | None = None) -> tuple[list[dict], list[dict]]:
        """Return the recent messages to send, and excerpts of older ones on the same topic.

        Pass the ID of the first message from the previous call as start_id.
        """
        budget = config.MAX_CONTEXT_TOKENS if token_budget is None else token_budget
        # The excerpts change with every question, so they are kept apart and few.
        related_budget = budget // 8
        budget -= related_budget
        if budget <= 6:
            return [], []
        recent = self.get_recent_conversation(conversation_id, recent_limit, for_context=True)
        start = next((i for i, row in enumerate(recent) if row["id"] == start_id), None)
        first = steady_start(recent, budget, start, recent_limit)
        if recent and first == len(recent):
            # Not even the last exchange fits. The end of the last message helps most.
            last = recent[-1]
            recent = [{**last, "content": self._tail(last["content"], budget)}]
        else:
            recent = recent[first:]

        wanted = topic_terms(query)
        known = {row["id"] for row in recent}
        related = {}
        for row in self.search_conversation(conversation_id, query, related_limit, known):
            # The question may hold the matching word and the reply the answer, or the other way round.
            pair = self._execute(
                "SELECT id, role, content, created_at FROM conversation_turns "
                "WHERE id = ? OR (conversation_id = ? AND request_id = ?)",
                (row["id"], conversation_id, row["request_id"]),
            ).fetchall()
            new = {part["id"]: {**part, "content": _excerpt(part["content"], wanted)}
                   for part in pair if part["id"] not in known}
            related_budget -= sum(estimate_token_count(part["content"]) + 12
                                  for key, part in new.items() if key not in related)
            if related_budget < 0:
                break
            related.update(new)
        return recent, [related[key] for key in sorted(related)]

    @staticmethod
    def _tail(text: str, budget: int) -> str:
        # Cut by estimated tokens. A Chinese character can cost a full token,
        # so cutting by a fixed character ratio overshoots.
        low, high = 0, len(text)
        while low < high:
            mid = (low + high + 1) // 2
            if estimate_token_count(text[-mid:]) + 6 <= budget:
                low = mid
            else:
                high = mid - 1
        return text[-low:] if low else ""

    def clear_conversation(self, conversation_id: str | None = None):
        """Remove the messages together with the topic and mood notes derived from them."""
        where = " WHERE conversation_id = ?" if conversation_id else ""
        params = (conversation_id,) if conversation_id else ()
        conn = self._get_conn()
        with conn:
            if self._fts:
                conn.execute(
                    "DELETE FROM conversation_search WHERE rowid IN "
                    f"(SELECT id FROM conversation_turns{where})", params,
                )
            conn.execute(f"DELETE FROM conversation_turns{where}", params)
            conn.execute(f"DELETE FROM memory_snapshots{where}", params)

    # ── Persistent Reminders ─────────────────────────────────

    def create_reminder(self, message: str, fire_at: float, repeat: str = "") -> str:
        conn = self._get_conn()
        with conn:
            return self._insert_reminder(conn, message, fire_at, repeat)

    @staticmethod
    def _insert_reminder(conn, message, fire_at, repeat) -> str:
        reminder_id = str(uuid.uuid4())
        conn.execute(
            """INSERT INTO reminders (id, message, fire_at, status, created_at, repeat)
               VALUES (?, ?, ?, 'pending', ?, ?)""",
            (reminder_id, message, float(fire_at), datetime.now(timezone.utc).isoformat(), repeat),
        )
        return reminder_id

    def get_due_reminders(self, now_timestamp: float) -> list[dict]:
        conn = self._get_conn()
        with conn:
            # Both windows may poll at once during a switch. Claim the rows
            # in a write transaction before another reader can claim them.
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                """SELECT id, message, fire_at, created_at, repeat FROM reminders
                   WHERE status = 'pending' AND fire_at <= ? ORDER BY fire_at""",
                (float(now_timestamp),),
            ).fetchall()
            if rows:
                fired_at = datetime.now(timezone.utc).isoformat()
                conn.executemany(
                    "UPDATE reminders SET status = 'fired', fired_at = ? WHERE id = ?",
                    [(fired_at, row["id"]) for row in rows],
                )
                # Keep the fired row as history and queue the next one with it,
                # so a crash can neither lose the series nor announce it twice.
                for row in rows:
                    following = next_occurrence(row["fire_at"], row["repeat"], float(now_timestamp))
                    if following is not None:
                        self._insert_reminder(conn, row["message"], following, row["repeat"])
        return [dict(row) for row in rows]

    def list_reminders(self, status: str = "pending") -> list[dict]:
        rows = self._execute(
            """SELECT id, message, fire_at, status, created_at, fired_at, repeat
               FROM reminders WHERE status = ? ORDER BY fire_at""",
            (status,),
        ).fetchall()
        return [dict(row) for row in rows]

    def recent_reminders(self, since: float, limit: int = 10) -> list[dict]:
        rows = self._execute(
            """SELECT id, message, fire_at, repeat FROM reminders
               WHERE status = 'fired' AND fire_at >= ? ORDER BY fire_at DESC LIMIT ?""",
            (since, limit),
        ).fetchall()
        return [dict(row) for row in rows]

    def reminders_between(self, start: float, end: float, now: float, limit: int) -> list[dict]:
        """Read a calendar window without claiming or rescheduling notifications."""
        rows = [dict(row) for row in self._execute(
            """SELECT message, fire_at, status, repeat, count(*) OVER () AS total
               FROM reminders
               WHERE status IN ('pending', 'fired') AND fire_at >= ? AND fire_at < ?
               ORDER BY status = 'pending' DESC, fire_at > ? DESC, fire_at, id LIMIT ?""",
            (start, end, now, limit),
        )]
        later = self.repeats_between(start, end)
        if not later:
            return rows
        total = (rows[0]["total"] if rows else 0) + len(later)
        rows = sorted(rows + later, key=lambda row: (
            row["status"] != "pending", row["fire_at"] <= now, row["fire_at"]))
        return [{**row, "total": total} for row in rows[:limit]]

    def repeats_between(self, start: float, end: float) -> list[dict]:
        """Only the next occurrence is stored. Work out the ones after it for the calendar."""
        rows = self._execute(
            "SELECT message, fire_at, repeat FROM reminders "
            "WHERE status = 'pending' AND repeat != '' AND fire_at < ?", (end,),
        ).fetchall()
        return [{"message": row["message"], "fire_at": when, "status": "pending", "repeat": row["repeat"]}
                for row in rows for when in occurrences(row["fire_at"], row["repeat"], start, end)]

    def match_reminders(self, words: str) -> list[dict]:
        """Find pending reminders by their text. Used to cancel without listing them all."""
        wanted = "".join(words.split()).casefold()
        return [row for row in self.list_reminders()
                if wanted and wanted in "".join(row["message"].split()).casefold()]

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

    # ── Model usage, see jarvis/usage.py ──────────────────────

    def add_usage(self, day: str, purpose: str, model: str, peak: bool,
                  repeated: int, fresh: int, output: int):
        conn = self._get_conn()
        with conn:
            conn.execute(
                """INSERT INTO model_usage (day, purpose, model, peak, requests, repeated, fresh, output)
                   VALUES (?, ?, ?, ?, 1, ?, ?, ?)
                   ON CONFLICT(day, purpose, model, peak) DO UPDATE SET
                       requests = requests + 1, repeated = repeated + excluded.repeated,
                       fresh = fresh + excluded.fresh, output = output + excluded.output""",
                (day, purpose, model, peak, repeated, fresh, output),
            )

    def usage_since(self, day: str) -> list[dict]:
        rows = self._execute("SELECT * FROM model_usage WHERE day >= ?", (day,)).fetchall()
        return [dict(row) for row in rows]

    def first_usage_day(self) -> str | None:
        return self._execute("SELECT min(day) FROM model_usage").fetchone()[0]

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
            else:
                return dict(existing)
            new_conf = min(existing["confidence"] + confidence_delta, 1.0)
            new_status = existing["status"]
            if new_status == "observing" and new_conf > 0.6:
                new_status = "proposed"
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
