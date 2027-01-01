"""Calendar rules for reminders, always in the computer's local time."""

import re
from calendar import monthrange
from datetime import date, datetime, time, timedelta

from jarvis.holidays import holiday, is_workday, known

DAY = 24 * 60 * 60
MAX_AHEAD = 366 * DAY
# A reminder shown this long after its time also says when it was due.
LATE_SECONDS = 5 * 60
WEEKDAYS = "一二三四五六日"
REPEATS = ("daily", "weekdays", "weekly", "monthly")


class ReminderError(ValueError):
    """An invalid request. The message is safe to show and to return to the model."""


def _next_day(day: date, repeat: str) -> date:
    if repeat == "daily":
        return day + timedelta(days=1)
    if repeat == "weekdays":
        day += timedelta(days=1)
        while not is_workday(day):
            day += timedelta(days=1)
        return day
    if repeat == "weekly":
        return day + timedelta(days=7)
    # "monthly:31" keeps the original day, so a short month does not shift the rest.
    anchor = int(repeat.partition(":")[2])
    year, month = (day.year + 1, 1) if day.month == 12 else (day.year, day.month + 1)
    return date(year, month, min(anchor, monthrange(year, month)[1]))


def occurrences(fire_at: float, repeat: str, start: float, end: float):
    """Yield later occurrences with start <= time < end, at the same local clock time."""
    first = datetime.fromtimestamp(fire_at)
    day = first.date()
    while repeat:
        day = _next_day(day, repeat)
        when = datetime.combine(day, first.time()).timestamp()
        if when >= end:
            return
        if when >= start:
            yield when


def next_occurrence(fire_at: float, repeat: str, now: float) -> float | None:
    """Skip the occurrences missed while the computer was off."""
    return next(occurrences(fire_at, repeat, now + 1, now + MAX_AHEAD), None)


def on_a_workday(fire_at: float, repeat: str) -> float:
    """Move a workday reminder that falls on a day off to the next workday."""
    if repeat != "weekdays" or is_workday(datetime.fromtimestamp(fire_at).date()):
        return fire_at
    return next(occurrences(fire_at, repeat, 0, fire_at + 30 * DAY))


def workday_note(now: float, fire_at: float) -> str:
    """Say why a workday reminder skips weekdays, or that the plan for the year is missing."""
    day, last = datetime.fromtimestamp(now).date(), datetime.fromtimestamp(fire_at).date()
    if not known(last.year):
        return f"。{last.year} 年的放假安排还没有收录，暂按周一至周五提醒"
    names = []
    while day < last:
        if day.weekday() < 5 and holiday(day) and holiday(day) not in names:
            names.append(holiday(day))
        day += timedelta(days=1)
    return f"。{'、'.join(names)}放假期间不提醒" if names else ""


def repeat_label(repeat: str, fire_at: float) -> str:
    if repeat == "daily":
        return "每天"
    if repeat == "weekdays":
        return "工作日"
    if repeat == "weekly":
        return "每周" + WEEKDAYS[datetime.fromtimestamp(fire_at).weekday()]
    if repeat.startswith("monthly:"):
        return f"每月 {repeat.partition(':')[2]} 日"
    return ""


def when_text(fire_at: float, now: float) -> str:
    """Name nearby days, so the user does not have to work out the date."""
    when, today = datetime.fromtimestamp(fire_at), datetime.fromtimestamp(now).date()
    name = {-1: "昨天", 0: "今天", 1: "明天", 2: "后天"}.get((when.date() - today).days)
    if not name:
        name = f"{when.month}月{when.day}日 周{WEEKDAYS[when.weekday()]}"
        if when.year != today.year:
            name = f"{when.year}年{name}"
    return f"{name} {when:%H:%M}"


def due_text(row: dict, now: float) -> str:
    text = "提醒：" + row["message"]
    if now - row["fire_at"] > LATE_SECONDS:
        text += f"（原定 {when_text(row['fire_at'], now)}）"
    return text


def plan(at: str, repeat: str, now: float) -> tuple[float, str]:
    """Turn a local date and time into a timestamp and a stored repeat rule."""
    text = at.strip().replace("T", " ")
    repeat = repeat or ""
    if repeat and repeat not in REPEATS:
        raise ReminderError("重复方式只支持每天、工作日、每周或每月。")
    clock_only = re.fullmatch(r"\d{1,2}:\d{2}", text)
    try:
        if clock_only:
            hour, minute = map(int, text.split(":"))
            when = datetime.combine(datetime.fromtimestamp(now).date(), time(hour, minute))
        else:
            when = datetime.strptime(text[:16], "%Y-%m-%d %H:%M")
            if not re.fullmatch(r"(?::\d{2}(?:\.\d+)?)?", text[16:]):
                raise ValueError
        fire_at = when.timestamp()
    except (ValueError, OverflowError, OSError):
        raise ReminderError("时间格式应为 2026-01-31 08:30，或只写 08:30。") from None
    if repeat == "monthly":
        repeat = f"monthly:{when.day}"
    fire_at = on_a_workday(fire_at, repeat)
    if fire_at <= now:
        # "每天 08:00" said at noon starts tomorrow. A single date in the past is a mistake.
        if not repeat and not clock_only:
            raise ReminderError(f"这个时间已经过去了。现在是 {datetime.fromtimestamp(now):%Y-%m-%d %H:%M}。")
        fire_at = next_occurrence(fire_at, repeat or "daily", now)
    if fire_at is None or fire_at > now + MAX_AHEAD:
        raise ReminderError("提醒时间需要在一年以内。")
    return fire_at, repeat
