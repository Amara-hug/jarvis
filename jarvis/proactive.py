"""Opt-in, local-only daily summaries and habit suggestions for Jarvis reminders."""

import json
import re
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone

from jarvis.memory.long_term import LongTermMemory

WEEKDAYS = "一二三四五六日"
OPEN = 8 * 60
CLOSE = 22 * 60
SCAN_SECONDS = 600
GRACE_MINUTES = 15


@dataclass(frozen=True)
class ReviewTask:
    mode: str


def parse_review(text: str) -> ReviewTask | None:
    text = text.strip().lower().rstrip("？?。！!")
    if text in {"/summary", "/summary today", "/summary 今天", "每日总结", "今日总结",
                "今天的总结", "总结今天", "帮我总结一下今天", "总结一下今天"}:
        return ReviewTask("today")
    if text in {"/summary yesterday", "/summary 昨天", "昨日总结", "昨天的总结", "总结昨天"}:
        return ReviewTask("yesterday")
    if text in {"/habits", "查看习惯", "我的提醒习惯", "查看提醒习惯"}:
        return ReviewTask("habits")
    if re.match(r"^/(?:summary|habits)\s", text):
        return ReviewTask("help")
    return None


def midnight(day: date) -> float:
    return datetime.combine(day, time.min).timestamp()


def minute_of_day(value: str) -> int:
    hour, minute = map(int, value.split(":"))
    return hour * 60 + minute


def _daily(store, day, compact=False):
    conn = store._get_conn()
    start, end = midnight(day), midnight(day + timedelta(days=1))
    next_end = midnight(day + timedelta(days=2))
    counts = {r["status"]: r["n"] for r in conn.execute(
        """SELECT status, count(*) AS n FROM reminders
           WHERE fire_at >= ? AND fire_at < ? AND status IN ('pending','fired')
           GROUP BY status""", (start, end)
    )}
    upcoming = conn.execute(
        """SELECT message, fire_at FROM reminders WHERE status='pending'
           AND fire_at >= ? AND fire_at < ? ORDER BY fire_at, id LIMIT 1""",
        (end, next_end),
    ).fetchone()
    # A repeating reminder stores one occurrence at a time, so also check the ones after it.
    upcoming = min([*([upcoming] if upcoming else []), *store.repeats_between(end, next_end)],
                   key=lambda row: row["fire_at"], default=None)
    fired, pending = counts.get("fired", 0), counts.get("pending", 0)
    line = f"已触发 {fired} 条，待触发 {pending} 条。"
    if compact:
        return "今日提醒 · " + line + ("明天有提醒。" if upcoming else "")
    lines = [f"{day.isoformat()} · 本机提醒总结", line]
    rows = conn.execute(
        """SELECT message, fire_at, status FROM reminders WHERE fire_at >= ? AND fire_at < ?
           AND status IN ('pending','fired') ORDER BY fire_at, id LIMIT 8""", (start, end)
    )
    for row in rows:
        state = "已触发" if row["status"] == "fired" else "待触发"
        lines.append(f"{datetime.fromtimestamp(row['fire_at']):%H:%M}  {row['message']}（{state}）")
    if pending + fired > 8:
        lines.append(f"另有 {pending + fired - 8} 条提醒未展开。")
    if upcoming:
        when = datetime.fromtimestamp(upcoming["fire_at"])
        lines.append(f"次日首条待提醒 · {when:%H:%M}  {upcoming['message']}")
    return "\n".join(lines)


def _scan(conn, now):
    """Count distinct local dates, not polls, messages, or repeated alarms on one day.

    Reminders that already repeat need no suggestion, not even if they were often postponed.
    """
    today = now.date()
    groups = defaultdict(set)
    for row in conn.execute(
        """SELECT message, fire_at FROM reminders WHERE status='fired' AND repeat=''
           AND message NOT IN (SELECT message FROM reminders WHERE status='pending' AND repeat!='')
           AND fire_at BETWEEN ? AND ? ORDER BY fire_at DESC LIMIT 2000""",
        (midnight(today - timedelta(days=27)), now.timestamp()),
    ):
        when = datetime.fromtimestamp(row["fire_at"])
        message = " ".join(row["message"].split())
        if not message or message == "时间到" or not 8 <= when.hour < 22:
            continue
        slot = f"{when.hour:02}:{when.minute // 15 * 15:02}"
        groups[message, slot].add(when.date())

    existing = {(r["action_template"], r["trigger_desc"]): r for r in conn.execute(
        "SELECT * FROM habit_patterns WHERE id LIKE 'reminder-%'"
    )}
    decided = {(name, trigger[-5:]) for (name, trigger), row in existing.items()
               if row["status"] in {"confirmed", "dismissed"}}
    active = set()
    for (message, slot), days in groups.items():
        if (message, slot) in decided:
            continue
        recent = {d for d in days if (today - d).days < 7}
        candidates = {f"每天 {slot}": recent} if len(recent) >= 3 else {
            f"每周{WEEKDAYS[i]} {slot}": {d for d in days if d.weekday() == i}
            for i in range(7)
        }
        for trigger, evidence in candidates.items():
            if len(evidence) < 3:
                continue
            key = (message, trigger)
            active.add(key)
            old = existing.get(key)
            dates = json.dumps(sorted(d.isoformat() for d in evidence))
            if old:
                conn.execute("UPDATE habit_patterns SET evidence=? WHERE id=?", (dates, old["id"]))
                continue
            conn.execute(
                """INSERT INTO habit_patterns
                   (id, trigger_desc, action_template, evidence, confidence, status, created_at)
                   VALUES (?, ?, ?, ?, 0.7, 'proposed', ?)""",
                ("reminder-" + uuid.uuid4().hex, trigger, message, dates, now.isoformat()),
            )
    for key, row in existing.items():
        if row["status"] == "proposed" and key not in active:
            conn.execute("DELETE FROM habit_patterns WHERE id=?", (row["id"],))
    conn.execute("UPDATE proactive_settings SET scanned_at=? WHERE id=1", (now.timestamp(),))


def _rules(conn):
    rows = conn.execute(
        """SELECT id, trigger_desc, action_template, evidence, status FROM habit_patterns
           WHERE id LIKE 'reminder-%' ORDER BY status='confirmed' DESC, status='proposed' DESC,
           trigger_desc, id"""
    )
    return [{"id": r["id"], "trigger": r["trigger_desc"], "message": r["action_template"],
             "days": len(json.loads(r["evidence"])), "status": r["status"]} for r in rows]


def _settings(conn):
    row = conn.execute("SELECT * FROM proactive_settings WHERE id=1").fetchone()
    return {"daily_enabled": bool(row["daily_enabled"]), "summary_time": row["summary_time"],
            "habits_enabled": bool(row["habits_enabled"])}


def preferences(store: LongTermMemory, changes=None, *, now=None):
    conn = store._get_conn()
    with conn:
        if changes is not None:
            conn.execute("BEGIN IMMEDIATE")
            values = {**_settings(conn), **changes}
            conn.execute(
                """UPDATE proactive_settings SET daily_enabled=?, summary_time=?, habits_enabled=?
                   WHERE id=1""", (values["daily_enabled"], values["summary_time"], values["habits_enabled"])
            )
            if values["habits_enabled"]:
                _scan(conn, now or datetime.now())
        return {**_settings(conn), "rules": _rules(conn)}


def decide(store, rule_id: str, status: str):
    if not rule_id.startswith("reminder-") or status not in {"confirmed", "dismissed"}:
        return False
    conn = store._get_conn()
    with conn:
        return conn.execute("UPDATE habit_patterns SET status=? WHERE id=?", (status, rule_id)).rowcount == 1


def _recap(conn, day, conversation_id):
    """Only ordinary user turns from the requested conversation are eligible."""
    if conversation_id is None:
        # The terminal has a transient history, separate from the two desktop views.
        from jarvis.memory.short_term import get_short_term
        turns = [t["content"] for t in get_short_term().get_recent(80)
                 if t["role"] == "user" and t["timestamp"].startswith(day.isoformat())]
        count, excerpts = len(turns), turns[-3:]
    else:
        bounds = [datetime.fromtimestamp(midnight(d), timezone.utc).isoformat()
                  for d in (day, day + timedelta(days=1))]
        rows = conn.execute(
            """SELECT substr(content, 1, 80) AS excerpt, count(*) OVER () AS total
               FROM conversation_turns WHERE conversation_id=? AND role='user'
               AND include_in_context=1 AND created_at >= ? AND created_at < ?
               ORDER BY id DESC LIMIT 3""", (conversation_id, *bounds)
        ).fetchall()
        count = rows[0]["total"] if rows else 0
        excerpts = [row["excerpt"] for row in reversed(rows)]
    if not count:
        return ""
    lines = [f"当前会话 · {count} 轮普通对话，最近的提问"]
    for text in excerpts:
        clean = " ".join(text.split())
        lines.append("• " + clean[:60] + ("…" if len(clean) > 60 else ""))
    return "\n\n" + "\n".join(lines)


def review(store, task: ReviewTask, now=None, *, conversation_id=None):
    now = now or datetime.now()
    if task.mode == "help":
        return "输入 /summary 或 /summary 昨天 查看提醒总结，输入 /habits 查看习惯。"
    if task.mode == "habits":
        state = preferences(store)
        lines = ["提醒习惯 · " + ("已启用" if state["habits_enabled"] else "已关闭")]
        for rule in state["rules"]:
            if rule["status"] != "dismissed":
                label = "已确认" if rule["status"] == "confirmed" else "待确认"
                lines.append(f"{rule['trigger']}  {rule['message']}（{label}，记录于 {rule['days']} 天）")
        lines.append("在网页侧栏或沉浸模式 CONFIG 中打开「主动管家」管理提醒。")
        return "\n".join(lines)
    day = now.date() - timedelta(days=int(task.mode == "yesterday"))
    return _daily(store, day) + _recap(store._get_conn(), day, conversation_id)


def _habit_due(conn, rule, now):
    cadence, clock = rule["trigger"].split()
    if cadence not in ("每天", "每周" + WEEKDAYS[now.weekday()]):
        return False
    elapsed = now.hour * 60 + now.minute - minute_of_day(clock)
    if not 0 <= elapsed < GRACE_MINUTES:
        return False
    start = now.replace(minute=now.minute // 15 * 15, second=0, microsecond=0).timestamp()
    # A manually scheduled reminder takes priority over a learned one.
    return not any(" ".join(r["message"].split()) == rule["message"] for r in conn.execute(
        """SELECT message FROM reminders WHERE status IN ('pending','fired')
           AND fire_at >= ? AND fire_at < ?""", (start, start + 900)
    ))


def poll(store: LongTermMemory, now=None):
    """Claim each notice once across the web, desktop and pet windows."""
    now = now or datetime.now()
    minute = now.hour * 60 + now.minute
    if not OPEN <= minute < CLOSE:
        return []
    conn = store._get_conn()
    state = _settings(conn)
    if not (state["daily_enabled"] or state["habits_enabled"]):
        return []
    day = now.date().isoformat()
    notices = []
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        state = _settings(conn)
        conn.execute("DELETE FROM proactive_deliveries WHERE day < ?",
                     ((now.date() - timedelta(days=35)).isoformat(),))

        def claim(key):
            return conn.execute("INSERT OR IGNORE INTO proactive_deliveries VALUES (?, ?)",
                                (day, key)).rowcount == 1

        if state["daily_enabled"] and minute >= minute_of_day(state["summary_time"]) and claim("daily"):
            notices.append({"kind": "daily", "message": _daily(store, now.date(), compact=True)})
        if state["habits_enabled"]:
            last = conn.execute("SELECT scanned_at FROM proactive_settings WHERE id=1").fetchone()[0]
            if last is None or not 0 <= now.timestamp() - last < SCAN_SECONDS:
                _scan(conn, now)
            rules = _rules(conn)
            for rule in rules:
                if rule["status"] != "confirmed" or not _habit_due(conn, rule, now):
                    continue
                if claim(rule["id"]):
                    notices.append({"kind": "habit", "message": "习惯提醒 · " + rule["message"]})
            proposed = [r["id"] for r in rules if r["status"] == "proposed"]
            if proposed:
                seen = {r[0] for r in conn.execute(
                    "SELECT event_key FROM proactive_deliveries WHERE event_key LIKE 'suggest:%'"
                )}
            if proposed and any("suggest:" + rid not in seen for rid in proposed) and claim("suggestion"):
                for rid in proposed:
                    claim("suggest:" + rid)
                notices.append({"kind": "suggestion", "message": "发现重复的提醒，可在「主动管家」中确认。"})
    return notices
