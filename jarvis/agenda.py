"""Read-only agenda over Jarvis reminders, using the computer's local calendar."""

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from jarvis.memory.long_term import LongTermMemory
from jarvis.reminders import repeat_label, when_text

ALL = "all"  # Every pending reminder, instead of a calendar window.
PERIODS = {
    "今天": "today", "今日": "today", "明天": "tomorrow", "明日": "tomorrow",
    "后天": "after", "本周": "week", "这周": "week", "下周": "nextweek",
}
USAGE = ("输入 /agenda 明天 查看提醒，或输入 /brief 明天 项目评审 同时查本地资料。"
         "日期可用今天、明天、后天、本周、下周或 YYYY-MM-DD。输入 /reminders 查看全部提醒。")
MAX_ITEMS = 20


@dataclass(frozen=True)
class AgendaTask:
    period: str
    # None means agenda only. An empty topic requests the next upcoming reminder.
    topic: str | None = None


@dataclass(frozen=True)
class AgendaResult:
    text: str
    next_topic: str = ""


def parse_agenda(message: str) -> AgendaTask | None:
    text = message.strip()
    if text.lower() == "/reminders":
        return AgendaTask(ALL)
    slash = re.fullmatch(r"/(agenda|brief)(?:\s+(.*))?", text, re.I | re.S)
    if slash:
        args = (slash[2] or "").strip()
        parts = args.split(maxsplit=1)
        period = parts[0].lower() if parts else "today"
        topic = parts[1] if len(parts) > 1 else ""
        if slash[1].lower() == "agenda":
            return AgendaTask(period if not topic else "invalid")
        if period not in PERIODS and period not in PERIODS.values() and not re.match(r"^\d", period):
            # A topic alone is enough, e.g. /brief 产品发布
            return AgendaTask("today", args)
        return AgendaTask(period, topic)

    # Match whole utterances. Do not swallow timer creation, edits or general planning.
    text = re.sub(r"[？?。！!]+$", "", text).strip()
    text = re.sub(r"^(?:请)?(?:帮我)?(?:看一下|看看|查看|查一下|查询|列出)?(?:我的)?", "", text)
    if text in {"安排", "提醒", "我有安排", "有安排"} and not re.search(r"我的|查|看|列出", message):
        return None
    if re.fullmatch(r"(?:所有|全部)(?:的)?(?:待办)?提醒(?:有哪些)?|提醒(?:列表|清单)", text):
        return AgendaTask(ALL)
    period = "(" + "|".join(PERIODS) + ")"
    meeting = re.fullmatch(r"(?:结合|根据)知识库[，, ]*准备" + period + r"?的?(.{1,512})", text)
    if meeting:
        return AgendaTask(meeting[1] or "今天", meeting[2].strip())
    daily = re.fullmatch(period + r"的?简报(?:[，,:：\s]+(.+))?", text)
    if daily:
        return AgendaTask(daily[1], daily[2] or "")
    schedule = re.fullmatch(
        r"我?" + period + r"?我?(?:的|有(?:什么|哪些|没有|啥)?)?"
        r"(?:日程|安排|提醒|待办)(?:有哪些|是什么|吗|呢)?"
        r"(?:[，,。\s]+(?:并|再|同时)?查(?:一下)?(?:本地)?知识库[，,:：\s]*(.+))?", text
    )
    if schedule:
        return AgendaTask(schedule[1] or "今天", schedule[2])
    return None


def date_range(period: str, today: date) -> tuple[date, date]:
    """Return local calendar dates with an exclusive upper bound."""
    key = PERIODS.get(period, period)
    offsets = {"today": 0, "tomorrow": 1, "after": 2}
    if key in offsets:
        start = today + timedelta(days=offsets[key])
    elif key in {"week", "nextweek"}:
        start = today - timedelta(days=today.weekday())
        if key == "nextweek":
            start += timedelta(days=7)
        return start, start + timedelta(days=7)
    elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", key):
        start = date.fromisoformat(key)
    else:
        raise ValueError("unsupported calendar period")
    return start, start + timedelta(days=1)


def read_agenda(store: LongTermMemory, start: date, end: date, now: datetime) -> AgendaResult:
    # Convert each midnight separately so DST changes do not shift the end by an hour.
    current = now.timestamp()
    rows = store.reminders_between(
        datetime.combine(start, time.min).timestamp(),
        datetime.combine(end, time.min).timestamp(), current, MAX_ITEMS,
    )
    label = start.isoformat()
    if end - start > timedelta(days=1):
        label += " 至 " + (end - timedelta(days=1)).isoformat()
    lines = [f"{label} · Jarvis 本机提醒"]
    if not rows:
        return AgendaResult(lines[0] + "\n这段时间没有提醒。")
    next_topic = ""
    for row in rows:
        when = datetime.fromtimestamp(row["fire_at"])
        message = " ".join(row["message"].split())[:500]
        if row["status"] == "fired":
            status = "已触发"
        elif row["fire_at"] <= current:
            status = "已到时，待触发"
        else:
            status = "待提醒"
            if not next_topic:
                next_topic = message
        stamp = when.strftime("%m-%d %H:%M" if (end - start).days > 1 else "%H:%M")
        if row.get("repeat"):
            status += "，" + repeat_label(row["repeat"], row["fire_at"])
        lines.append(f"{stamp}  {message}（{status}）")
    if rows[0]["total"] > len(rows):
        lines.append(f"共 {rows[0]['total']} 条，仅显示前 {len(rows)} 条，待提醒优先。")
    return AgendaResult("\n".join(lines), next_topic)


def read_pending(store: LongTermMemory, now: datetime) -> AgendaResult:
    """List each pending reminder once, naming the rule of a repeating one."""
    rows = store.list_reminders()
    if not rows:
        return AgendaResult("全部提醒 · 没有待提醒的事项。")
    lines = [f"全部提醒 · {len(rows)} 条待提醒"]
    for row in rows[:MAX_ITEMS]:
        rule = repeat_label(row["repeat"], row["fire_at"])
        message = " ".join(row["message"].split())[:500]
        lines.append(f"{when_text(row['fire_at'], now.timestamp())}  {message}" + (f"（{rule}）" if rule else ""))
    if len(rows) > MAX_ITEMS:
        lines.append(f"仅显示最近的 {MAX_ITEMS} 条。")
    lines.append("在「提醒」面板中可以新增或取消。")
    upcoming = next((row for row in rows if row["fire_at"] > now.timestamp()), None)
    return AgendaResult("\n".join(lines), " ".join(upcoming["message"].split())[:500] if upcoming else "")
