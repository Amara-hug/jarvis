"""
Jarvis CLI — 对话、工具和知识库。

用法:
    python -m jarvis.main
    python -m jarvis.main --no-stream   (完整生成后再显示)
    python -m jarvis.main --debug       (显示调试信息)
"""

import argparse
import logging
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from threading import Event

from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.text import Text

from jarvis import __version__
from jarvis.config import config
from jarvis.llm import friendly_error, get_llm
from jarvis.memory.long_term import estimate_token_count, long_term
from jarvis.memory.short_term import get_short_term
from jarvis.orchestrator import assistant_reply, route_intent
from jarvis.persona import build_system_prompt, extract_memories, save_extracted_memories
from jarvis.reminders import due_text
from jarvis.tools import TOOL_LABELS, available_tools, resolve_tool_approval
from jarvis.vision import parse_screen, screen_reply

logger = logging.getLogger(__name__)
short_term = get_short_term()
console = Console()
# Learning from a finished exchange must not delay the next prompt.
_background = ThreadPoolExecutor(max_workers=1, thread_name_prefix="jarvis-cli")
_MOODS = {"tired": "😴", "stressed": "😰", "neutral": "😶", "excited": "😄", "sad": "😢"}


@dataclass
class Session:
    conversation_id: str
    emotion: str = "neutral"


def print_banner():
    """启动横幅."""
    console.print()
    console.print(
        Panel.fit(
            "[bold cyan]J A R V I S[/bold cyan]\n"
            f"[dim]私人管家系统 v{__version__}[/dim]",
            border_style="cyan",
            padding=(1, 3),
        )
    )
    console.print(
        "[dim]输入 /help 查看命令  |  /exit 退出  |  Ctrl+C 停止当前回复[/dim]\n"
    )


def print_help():
    console.print("""
[bold]可用命令:[/bold]
  [cyan]/exit[/cyan]      退出
  [cyan]/clear[/cyan]     清除短期记忆 (重新开始对话上下文)
  [cyan]/profile[/cyan]   查看我的长期画像
  [cyan]/forget K[/cyan]  删除指定画像，重名时使用 /forget --id ID
  [cyan]/screen[/cyan]    确认后在本机识别屏幕，附问题时另行确认发送文字
  [cyan]/reminders[/cyan] 查看全部待提醒事项。直接说“明天八点提醒我开会”可以新增
  [cyan]/summary[/cyan]   查看今日提醒总结，也可输入 /summary 昨天
  [cyan]/habits[/cyan]    查看习惯建议和已确认的提醒
  [cyan]/plan[/cyan]      编排本地任务，例如 /plan 昨日总结，明天的简报
  [cyan]/agenda[/cyan]    查看今天的本机提醒，可指定明天、本周或日期
  [cyan]/brief[/cyan]     整理日程和本地资料，例如 /brief 明天 项目评审
  [cyan]/kb[/cyan]        查看知识库，/kb 关键词 在本地查原文
  [cyan]/kb ask[/cyan]    将问题和匹配原文发给 DeepSeek 归纳
  [cyan]/mood[/cyan]      切换情绪检测显示
""".strip())
    console.print("[dim]到时的提醒会在下一次出现输入提示时显示。[/dim]\n")


def show_profile():
    """展示用户画像."""
    profiles = long_term.get_all_active_profiles()
    if not profiles:
        console.print("[dim]还没有关于你的画像信息。多聊聊我就会记住的。[/dim]")
        return

    from jarvis.memory.decay import calculate_weight, get_decay_stage

    table_data = []
    for p in profiles:
        w = calculate_weight(p)
        stage = get_decay_stage(w)
        icon = {"active": "●", "dormant": "○", "fuzzy": "~", "archived": "·"}.get(stage, "?")
        table_data.append(Text.assemble(
            f"  {icon} ", (f"{p['category']}/{p['key']}", "bold"), f": {p['value']} ",
            (f"(γ:{p['confidence']:.0%} w:{w:.2f})", "dim"),
        ))

    console.print(f"\n[bold]📋 你的长期画像 ({len(profiles)} 条):[/bold]")
    for line in table_data:
        console.print(line)
    console.print()


def show_due_reminders():
    now = time.time()
    for row in long_term.get_due_reminders(now):
        console.print(Text(due_text(row, now), style="bold yellow"))


def handle_forget(args: str):
    """处理 /forget 命令."""
    key = args.strip()
    if not key:
        console.print("用法: /forget 画像名称", style="dim")
        return

    if key.startswith("--id "):
        status = long_term.forget_profile(profile_id=key[5:].strip())
    else:
        status = long_term.forget_profile(key=key)
    if status == "ambiguous":
        console.print("有多条同名画像，请按分类选择要删除的记录。")
        for p in long_term.get_all_active_profiles(min_weight=0):
            if p["key"] == key:
                console.print(f"{p['category']}/{key}  /forget --id {p['id']}", markup=False)
    else:
        console.print("已删除该画像。" if status == "ok" else "没有找到该画像。")


def ask_approval(approval: dict):
    """Any answer other than y, including Ctrl+C, is a refusal."""
    try:
        answer = console.input(Text(f"\n{approval['detail']} (y/N) ", style="yellow"))
        allowed = answer.strip().lower() == "y"
    except (EOFError, KeyboardInterrupt):
        allowed = False
    resolve_tool_approval(approval["approval_id"], allowed)


def show_reply(events, stream: bool = True) -> str | None:
    """Print a reply as it arrives. Every local and online reply uses the same events."""
    parts, sources, final = [], [], None
    for item in events:
        if isinstance(item, str):
            parts.append(item)
            if stream:
                console.print(Text(item), end="", soft_wrap=True)
            continue
        kind, value = item
        if kind == "__approval__":
            ask_approval(value)
        elif kind == "__sources__":
            sources = value
        elif kind == "__status__" and value.startswith("tool:"):
            console.print(Text(f"（{TOOL_LABELS.get(value[5:], value[5:])}）", style="dim"))
        elif kind == "__done__":
            final = value
        elif kind == "__cancelled__":
            return None
    text = final if final is not None else "".join(parts)
    if not stream:
        console.print(Markdown(text))
    console.print()
    for source in sources:
        console.print(Text(f"来源：{source['title']}  {source['url']}", style="dim"), soft_wrap=True)
    return text


def run_reply(make_events, stream: bool = True) -> str | None:
    """Ctrl+C stops this reply only. Returns None when there is nothing to remember."""
    cancel = Event()
    console.print("[bold cyan]Jarvis[/bold cyan]")
    try:
        return show_reply(make_events(cancel), stream)
    except KeyboardInterrupt:
        cancel.set()
        console.print("\n[dim]已停止。[/dim]")
    except Exception as exc:
        console.print(Text("\n" + friendly_error(exc), style="red"))
    return None


def fit_history(messages: list[dict], budget: int) -> list[dict]:
    """Keep the most recent exchanges that fit. Drop whole exchanges only."""
    kept: list[dict] = []
    for start in range(len(messages) - 2, -1, -2):
        pair = messages[start:start + 2]
        budget -= sum(estimate_token_count(m["content"]) for m in pair)
        if budget < 0:
            break
        kept[:0] = pair
    return kept


def learn(session: Session, user_input: str, response: str, revision: int, debug: bool):
    """One model call finds both the mood and lasting facts."""
    result = extract_memories(user_input, response)
    session.emotion = result.get("detected", "neutral")
    try:
        save_extracted_memories(result, session.conversation_id, revision=revision)
    except Exception:
        logger.exception("Saving the learned facts failed")
        return
    if debug:
        for e in result["extractions"]:
            console.print(Text(f"💾 记住: {e['category']}/{e['key']} = {e['value']}", style="dim"))


def run_cli(stream: bool = True, debug: bool = False):
    """主交互循环."""
    print_banner()

    session = Session(str(uuid.uuid4()))
    messages: list[dict] = []
    show_emotion = False

    while True:
        show_due_reminders()
        try:
            user_input = console.input("[bold green]你:[/bold green] ").strip()
        except (KeyboardInterrupt, EOFError):
            console.print("\n[dim]再见。[/dim]")
            break

        if not user_input:
            continue

        # Local requests never enter the chat history that is sent to the model.
        screen = parse_screen(user_input)
        if screen:
            run_reply(lambda cancel: screen_reply(screen, cancel, str(uuid.uuid4())))
            continue
        task = route_intent(user_input)
        if task:
            run_reply(lambda cancel: assistant_reply(task, cancel, long_term), stream)
            continue

        # ── 命令处理 ──────────────────────────────────
        if user_input.startswith("/"):
            cmd, _, args = user_input.partition(" ")

            if cmd == "/exit":
                console.print("[dim]再见，随时回来。[/dim]")
                break
            elif cmd == "/help":
                print_help()
            elif cmd == "/clear":
                short_term.clear()
                messages = []
                session = Session(str(uuid.uuid4()))
                console.print("[dim]对话上下文已清除。[/dim]")
            elif cmd == "/profile":
                show_profile()
            elif cmd == "/forget":
                handle_forget(args)
            elif cmd == "/mood":
                show_emotion = not show_emotion
                console.print(f"[dim]情绪显示: {'开' if show_emotion else '关'}[/dim]")
            else:
                console.print(Text(f"未知命令: {cmd} (输入 /help 查看帮助)", style="dim"))
            continue

        # ── 对话处理 ──────────────────────────────────
        if not config.DEEPSEEK_API_KEY:
            console.print("请配置 DEEPSEEK_API_KEY 后再聊天。仍可用 /kb、/agenda、/brief 和 /plan。")
            continue
        if debug or show_emotion:
            console.print(f"[dim]🎭 上一轮的情绪: {session.emotion} {_MOODS.get(session.emotion, '')}[/dim]")

        revision = long_term.reserve_profile_revision()
        system_prompt = build_system_prompt(session.emotion)
        question = {"role": "user", "content": user_input}
        history = fit_history(messages, config.MAX_CONTEXT_TOKENS - 32 - estimate_token_count(system_prompt)
                              - estimate_token_count(user_input))
        if debug:
            console.print(f"[dim]📊 画像: {len(long_term.get_all_active_profiles())}条 | "
                          f"带入上下文: {len(history)}/{len(messages)}条[/dim]")

        response = run_reply(lambda cancel: get_llm().chat_with_tools(
            system_prompt=system_prompt, messages=[*history, question], tools=available_tools(),
            cancel_event=cancel, request_id=str(uuid.uuid4()), conversation_id=session.conversation_id,
        ), stream)
        if not response:
            continue

        # 保存记忆
        messages = [*messages, question, {"role": "assistant", "content": response}]
        short_term.add_turn(role="user", content=user_input)
        short_term.add_turn(role="assistant", content=response)
        _background.submit(learn, session, user_input, response, revision, debug)


def main():
    parser = argparse.ArgumentParser(description="Jarvis 私人管家")
    parser.add_argument("--no-stream", action="store_true", help="禁用流式输出")
    parser.add_argument("--debug", action="store_true", help="显示调试信息")
    args = parser.parse_args()

    from jarvis.diagnostics import configure_logging
    configure_logging()
    run_cli(stream=not args.no_stream, debug=args.debug)


if __name__ == "__main__":
    main()
