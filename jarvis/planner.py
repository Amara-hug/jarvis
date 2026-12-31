"""Compile explicit local queries into a bounded, read-only task plan."""

import re
from dataclasses import dataclass
from datetime import date

from jarvis.agenda import ALL, PERIODS, AgendaTask, date_range, parse_agenda
from jarvis.knowledge import KnowledgeTask
from jarvis.proactive import ReviewTask, parse_review

MAX_REQUESTS = 6
MAX_INPUT = 2048
PLAN_HELP = (
    "输入 /plan 昨日总结，明天的日程，按下一条提醒查资料。\n"
    "可组合日程、简报、知识库原文、每日总结和习惯查询，最多 6 项。"
    "用逗号、竖线或换行分隔。仅在本机查询，不调用模型或桌面工具。"
)
_COMMAND = re.compile(r"^/plan(?=$|[\s：:])|^(?:请)?(?:帮我)?(?:编排任务|任务编排)[：:\s]*", re.I)
# A separator alone is ambiguous in a document title. Require a recognizable
# task prefix or an explicit connector in natural speech.
_JOIN = r"(?:然后|接着|最后|同时|并且|再|并)"
_CONNECTOR = re.compile(
    rf"[，,。；;]\s*{_JOIN}|(?:然后|接着|最后|同时|并且|再)(?=查|看|总结|按|根据|回顾|帮我)"
)
_BREAK = re.compile(
    r"[，,。；;]\s*(?=(?:请)?(?:帮我)?(?:昨天|今天|明天|后天|昨日|今日|本周|下周|查看|看看|"
    r"查(?:询)?(?:本地)?知识库|总结|回顾|按下一条|根据下一条))"
)
_DATES = "|".join(PERIODS)
_PAIR = re.compile(rf"(?:请)?(?:帮我)?(?:查一下|查看|看看|查)?({_DATES})(?:和|与|、)({_DATES})的?(日程|提醒|安排|简报)")
_NEXT = re.compile(r"(?:按|根据|结合)(?:下[一1]条|最近一条)(?:待)?提醒(?:的内容)?(?:查询?|找|搜索|检索)(?:相关|本地)?(?:资料|知识库)")


@dataclass(frozen=True)
class ReminderSearch:
    agenda: AgendaTask


LocalTask = KnowledgeTask | AgendaTask | ReviewTask
Step = LocalTask | ReminderSearch


@dataclass(frozen=True)
class PlanTask:
    steps: tuple[Step, ...] = ()
    error: str = ""


def single_task(message: str) -> LocalTask | None:
    command = re.match(r"^/kb(?=\s|$)\s*(?:(ask)(?=\s|$)\s*)?", message.strip(), re.I)
    if command:
        ask = bool(command[1])
    else:
        command = re.match(
            r"^(?:请)?(?:帮我)?(查询?|搜索|检索|问)(?:一下)?(?:本地)?知识库[\s，,：:。]*",
            message.strip(),
        )
        if not command:
            return parse_review(message) or parse_agenda(message)
        ask = command[1] == "问"
    query = command.string[command.end():].strip()
    if not query:
        return KnowledgeTask("list")
    return KnowledgeTask("ask" if ask else "search", query)


def _parts(body, explicit):
    clauses = re.split(r"[|｜;；，,\n]\s*", body) if explicit else _BREAK.split(body)
    for clause in clauses:
        clause = re.sub("^" + _JOIN, "", clause.strip())
        for part in _CONNECTOR.split(clause):
            text = re.sub(r"^(?:请)?(?:帮我)?(?:先)?", "", part.strip()).strip().rstrip("。！？?")
            text = re.sub(r"^(?:回顾|总结)(?:一下)?(今天|昨天)$", r"总结\1", text)
            pair = _PAIR.fullmatch(text)
            if pair:
                yield pair[1] + pair[3]
                yield pair[2] + pair[3]
            else:
                yield text


def parse_plan(message: str) -> PlanTask | None:
    text = message.strip()
    command = _COMMAND.match(text)
    explicit = command is not None
    if not explicit and text.startswith("/"):
        return None
    body = text[command.end():].lstrip(" ：:") if explicit else text
    if len(body) > MAX_INPUT:
        return PlanTask(error=f"任务过长，请缩短到 {MAX_INPUT} 个字符以内。") if explicit else None
    if explicit and not body:
        return PlanTask(error=PLAN_HELP)
    parts = list(_parts(body, explicit))
    if not explicit:
        if len(parts) < 2:
            return None
        # Preserve the established "明天有什么安排，查知识库 项目" briefing.
        if len(parts) == 2 and "知识库" in parts[1] and parse_agenda(text):
            return None
    if len(parts) > MAX_REQUESTS:
        if not explicit and not all(single_task(part) or _NEXT.fullmatch(part) for part in parts):
            return None
        return PlanTask(error=f"一次最多 {MAX_REQUESTS} 项请求，请分批查询。")

    steps = []
    last_agenda = None
    for index, part in enumerate(parts, 1):
        if _NEXT.fullmatch(part):
            if last_agenda is None:
                return PlanTask(error=f"第 {index} 项缺少日程，请先指定要查询哪天的日程。")
            steps.append(ReminderSearch(last_agenda))
            continue

        task = single_task(part)
        if task is None:
            if not explicit:
                return None
            return PlanTask(error=f"第 {index} 项无法识别，整组未执行。\n" + PLAN_HELP)
        if isinstance(task, AgendaTask):
            period = PERIODS.get(task.period, task.period)
            try:
                if period != ALL:
                    date_range(period, date.today())
            except (ValueError, OverflowError):
                return PlanTask(error=f"第 {index} 项日期无效，整组未执行。")
            last_agenda = AgendaTask(period)
            steps.append(last_agenda)
            if task.topic == "":
                steps.append(ReminderSearch(last_agenda))
            elif task.topic:
                steps.append(KnowledgeTask("search", task.topic))
        elif isinstance(task, KnowledgeTask) and (
                task.mode == "ask" or re.fullmatch(r"/kb\s+ask", part, re.I)):
            return PlanTask(error=f"第 {index} 项需要发送资料给模型，整组未执行。请单独使用 /kb ask。")
        elif isinstance(task, ReviewTask) and task.mode == "help":
            return PlanTask(error=f"第 {index} 项的总结日期仅支持今天或昨天，整组未执行。")
        else:
            steps.append(task)
        if isinstance(steps[-1], KnowledgeTask) and len(steps[-1].query) > 512:
            return PlanTask(error=f"第 {index} 项的检索词超过 512 个字符，整组未执行。")
    return PlanTask(tuple(dict.fromkeys(steps)))
