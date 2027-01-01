"""Public holidays and make-up workdays in China, for reminders on workdays.

The State Council publishes each year's plan in the November before. To add a year, copy
its dates below. For a year that is missing, workdays are Monday to Friday.
"""

from datetime import date, timedelta

_PLANS = {
    # 国务院办公厅关于2027年部分节假日安排的通知，国办发明电〔2026〕10号
    # https://www.gov.cn/zhengce/content/202611/content_7085101.htm
    2027: {
        "off": {
            "元旦": ("2027-01-01", "2027-01-03"),
            "春节": ("2027-02-05", "2027-02-13"),
            "清明节": ("2027-04-03", "2027-04-05"),
            "劳动节": ("2027-05-01", "2027-05-05"),
            "端午节": ("2027-06-09", "2027-06-09"),
            "中秋节": ("2027-09-15", "2027-09-15"),
            "国庆节": ("2027-10-01", "2027-10-07"),
        },
        "work": ("2027-01-31", "2027-02-14", "2027-05-08", "2027-09-26", "2027-10-09"),
    },
}
_OFF: dict[date, str] = {}
_WORK: set[date] = set()
for _plan in _PLANS.values():
    _WORK.update(map(date.fromisoformat, _plan["work"]))
    for _name, (_first, _last) in _plan["off"].items():
        _day = date.fromisoformat(_first)
        while _day <= date.fromisoformat(_last):
            _OFF[_day] = _name
            _day += timedelta(days=1)


def known(year: int) -> bool:
    return year in _PLANS


def holiday(day: date) -> str:
    return _OFF.get(day, "")


def is_workday(day: date) -> bool:
    return day in _WORK or (day not in _OFF and day.weekday() < 5)


def hint(today: date) -> str:
    """For questions such as "明天上班吗". The model cannot know the plan by itself."""
    parts = []
    for name, day in (("今天", today), ("明天", today + timedelta(days=1))):
        if holiday(day):
            parts.append(f"{name}是{holiday(day)}假期")
        elif day in _WORK:
            parts.append(f"{name}调休上班")
    return "，".join(parts)
