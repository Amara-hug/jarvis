"""What the requests to DeepSeek cost, and how much credit is left.

DeepSeek reports the tokens of every finished reply. Only these numbers are stored, added
up per day. The cost is an estimate from the official prices. The balance comes from DeepSeek.
"""

import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from jarvis import holidays
from jarvis.config import config

logger = logging.getLogger(__name__)

# Per million tokens: repeated input, other input, output. Twice as much at peak times.
# https://api-docs.deepseek.com/zh-cn/quick_start/pricing, as published on 2027-01-02
_PRO = {"CNY": (0.15, 4.5, 13.5), "USD": (0.022, 0.66, 1.98)}
_FLASH = {"CNY": (0.02, 1, 4), "USD": (0.003, 0.15, 0.6)}
PRICES = {"deepseek-v4-pro": _PRO, "deepseek-flash": _FLASH,
          # Older names that are still accepted.
          "deepseek-v4-flash": _FLASH, "deepseek-v4-flash-vision-exp": _FLASH}
PURPOSES = {"chat": "对话", "memory": "整理记忆", "web": "联网查询", "vision": "视觉助手"}
BALANCE_URL = "https://api.deepseek.com/user/balance"
_BEIJING = timezone(timedelta(hours=8))
_UNITS = {"CNY": "元", "USD": "美元"}  # Words, because answers are also read aloud.
# A bare 用量 could be about medicine, so it needs the name of the service.
_QUESTION = re.compile(
    r"(?:请)?(?:帮我)?(?:查一下|查看|查询|看一下|看看|查)?"
    r"(?:(?:deepseek|api)的?用量|(?:deepseek|api)?的?(?:还有多少|还剩多少)?(?:用量和余额|余额和用量|余额))"
    r"(?:还有多少|还剩多少|是多少|有多少)?"
)


class BalanceError(Exception):
    """The message is safe to show."""


@dataclass(frozen=True)
class UsageTask:
    """Show the numbers. Works without the model, which refuses to answer at a balance of zero."""


def parse_usage(message: str) -> UsageTask | None:
    text = re.sub(r"[\s，。？！,.?!]", "", message).lower()
    return UsageTask() if text.startswith("/usage") or _QUESTION.fullmatch(text) else None


def is_peak(moment: datetime) -> bool:
    """Monday to Friday from 9 to 12 and from 14 to 18 in Beijing, except on public holidays."""
    local = moment.astimezone(_BEIJING)
    return (local.weekday() < 5 and not holidays.holiday(local.date())
            and (9 <= local.hour < 12 or 14 <= local.hour < 18))


def record(purpose: str, model: str, tokens, official: bool):
    """Add one finished reply. Trouble with the bookkeeping must never disturb the reply."""
    if not tokens:
        return
    try:
        sent, repeated, output = (
            int((tokens.get(name) if isinstance(tokens, dict) else getattr(tokens, name, None)) or 0)
            for name in ("prompt_tokens", "prompt_cache_hit_tokens", "completion_tokens")
        )
        logger.info("tokens for=%s model=%s input=%s repeated=%s output=%s", purpose, model, sent, repeated, output)
        if official:  # Other services have other prices.
            from jarvis.memory.long_term import long_term  # Opens the database.
            now = datetime.now().astimezone()
            long_term.add_usage(now.date().isoformat(), purpose, model, is_peak(now),
                                repeated, sent - repeated, output)
    except Exception:
        logger.exception("Saving the usage failed")


def cost(row: dict, currency: str) -> float | None:
    """Estimate one stored row. None when the price of the model is unknown."""
    if row["model"] not in PRICES:
        return None
    repeated, fresh, output = PRICES[row["model"]][currency]
    amount = row["repeated"] * repeated + row["fresh"] * fresh + row["output"] * output
    return amount * (2 if row["peak"] else 1) / 1_000_000


def _money(amount: float, currency: str) -> str:
    return ("不到 0.01 " if 0 < amount < 0.01 else f"{amount:.2f} ") + _UNITS[currency]


def balance() -> tuple[str, str, str]:
    """Ask DeepSeek. Returns the currency of the account, the amount and a note."""
    import httpx

    if not config.OFFICIAL_API:
        raise BalanceError("当前使用的不是 DeepSeek 官方接口，无法查询余额。")
    if not config.DEEPSEEK_API_KEY:
        raise BalanceError("还没有配置 DEEPSEEK_API_KEY，无法查询余额。")
    try:
        response = httpx.get(BALANCE_URL, headers={"Authorization": f"Bearer {config.DEEPSEEK_API_KEY}"},
                             follow_redirects=False, timeout=4)
        if response.status_code in {401, 403}:
            raise BalanceError("DeepSeek 密钥无效或没有权限，请检查 .env 里的 DEEPSEEK_API_KEY。")
        response.raise_for_status()
        data = response.json()
        # An account can hold both currencies. Usually one of them is empty.
        accounts = [(item["currency"], float(item["total_balance"]), float(item["granted_balance"]))
                    for item in data["balance_infos"] if item["currency"] in _UNITS]
        accounts = [account for account in accounts if account[1]] or accounts[:1]
        currency = accounts[0][0]
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
        logger.warning("Balance request failed: %s", type(exc).__name__)
        raise BalanceError("暂时查不到余额，请检查网络后重试。") from None
    notes = [f"其中赠送 {_money(granted, unit)}" for unit, _, granted in accounts if granted]
    if not data.get("is_available", True):
        notes.append("已不足以继续对话，请充值")
    return currency, " + ".join(_money(total, unit) for unit, total, _ in accounts), "，".join(notes)


def summary() -> dict:
    """What the panel and /usage show, ready to print."""
    from jarvis.memory.long_term import long_term
    try:
        currency, amount, note = balance()
    except BalanceError as exc:
        currency, amount, note = "CNY", "", str(exc)
    today = date.today()
    first_of_month = today.replace(day=1)
    week = [today - timedelta(days=days) for days in range(7)]
    rows = long_term.usage_since(min(first_of_month, week[-1]).isoformat())
    month = [row for row in rows if row["day"] >= first_of_month.isoformat()]

    def entries(groups):
        totals = [(name, sum(cost(row, currency) or 0 for row in chosen), sum(row["requests"] for row in chosen))
                  for name, chosen in groups]
        highest = max(spent for _, spent, _ in totals) or 1
        return [{"name": name, "cost": _money(spent, currency), "requests": requests,
                 "share": round(spent / highest, 3)} for name, spent, requests in totals]

    days = entries([({0: "今天", 1: "昨天"}.get(ago, f"{day.month}月{day.day}日"),
                     [row for row in rows if row["day"] == day.isoformat()]) for ago, day in enumerate(week)])
    parts = entries([(name, [row for row in month if row["purpose"] == purpose])
                     for purpose, name in PURPOSES.items()])
    started = long_term.first_usage_day()
    if started:
        day = date.fromisoformat(started)
        notes = [f"费用按官方价格估算，从 {day.year}年{day.month}月{day.day}日 开始统计，以 DeepSeek 的账单为准。",
                 "北京时间周一至周五 9:00 至 12:00、14:00 至 18:00 价格翻倍，法定节假日除外。"]
    else:
        notes = ["还没有用量记录，和 Jarvis 聊几句后再来看。"]
    unknown = sum(row["requests"] for row in month if row["model"] not in PRICES)
    if unknown:
        notes.append(f"本月有 {unknown} 次请求的价格未知，没有计入费用。")
    return {
        "balance": amount, "balance_note": note, "today": days[0], "month": entries([("本月", month)])[0],
        "days": days, "parts": sorted((part for part in parts if part["requests"]), key=lambda part: -part["share"]),
        "note": "".join(notes),
    }


def report() -> str:
    """The same numbers as text, for /usage and for the model."""
    data = summary()
    lines = ["，".join(filter(None, ("DeepSeek 余额 " + data["balance"], data["balance_note"])))
             if data["balance"] else data["balance_note"]]
    lines += [f"{item['name']} {item['cost']}，{item['requests']} 次请求" for item in (data["today"], data["month"])]
    if data["parts"]:
        lines += ["", "本月花在哪里"]
        lines += [f"{item['name']} {item['cost']}，{item['requests']} 次" for item in data["parts"]]
    return "\n".join([*lines, "", data["note"]])
