"""
Jarvis CLI — 对话和知识库。

用法:
    python -m jarvis.main
    python -m jarvis.main --stream   (流式输出)
    python -m jarvis.main --debug    (显示调试信息)
"""

import sys
import uuid
import argparse
from threading import Event

from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.live import Live
from rich.text import Text

from jarvis.llm import get_llm
from jarvis.vision import parse_screen, screen_reply
from jarvis.orchestrator import assistant_reply, route_intent
from jarvis.persona import (
    build_system_prompt,
    detect_emotion,
    extract_memories,
    save_extracted_memories,
)
from jarvis.memory.short_term import get_short_term
short_term = get_short_term()
from jarvis.memory.long_term import long_term
from jarvis.config import config

console = Console()


def print_banner():
    """启动横幅."""
    console.print()
    console.print(
        Panel.fit(
            "[bold cyan]J A R V I S[/bold cyan]\n"
            "[dim]私人管家系统 v1.6[/dim]",
            border_style="cyan",
            padding=(1, 3),
        )
    )
    console.print(
        "[dim]输入 /help 查看命令  |  /exit 退出  |  直接输入开始对话[/dim]\n"
    )


def print_help():
    console.print("""
[bold]可用命令:[/bold]
  [cyan]/exit[/cyan]     退出
  [cyan]/clear[/cyan]    清除短期记忆 (重新开始对话上下文)
  [cyan]/profile[/cyan]  查看我的长期画像
  [cyan]/forget K[/cyan] 删除指定画像，重名时使用 /forget --id ID
  [cyan]/screen[/cyan]   确认后在本机识别屏幕，附问题时另行确认发送文字
  [cyan]/summary[/cyan]  查看今日提醒总结，也可输入 /summary 昨天
  [cyan]/habits[/cyan]   查看习惯建议和已确认的提醒
  [cyan]/plan[/cyan]     编排本地任务，例如 /plan 昨日总结，明天的简报
  [cyan]/agenda[/cyan]   查看今天的本机提醒，可指定明天、本周或日期
  [cyan]/brief[/cyan]    整理日程和本地资料，例如 /brief 明天 项目评审
  [cyan]/kb[/cyan]       查看知识库，/kb 关键词 在本地查原文
  [cyan]/kb ask[/cyan]   将问题和匹配原文发给 DeepSeek 归纳
  [cyan]/mood[/cyan]     切换情绪检测显示
""".strip())
    console.print()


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
        table_data.append(
            f"  {icon} [bold]{p['category']}/{p['key']}[/bold]: {p['value']} "
            f"[dim](γ:{p['confidence']:.0%} w:{w:.2f})[/dim]"
        )

    console.print(f"\n[bold]📋 你的长期画像 ({len(profiles)} 条):[/bold]")
    for line in table_data:
        console.print(line)
    console.print()


def stream_response(system_prompt: str, messages: list[dict]) -> str:
    """流式输出 Jarvis 的回复."""
    full_text = ""

    with Live(Text("", style="cyan"), refresh_per_second=20, transient=False) as live:
        for chunk in get_llm().chat(
            system_prompt=system_prompt,
            messages=messages,
        ):
            if isinstance(chunk, tuple) and chunk[0] == "__done__":
                full_text = chunk[1]
                break
            full_text += chunk
            live.update(Text(full_text, style="cyan"))

    return full_text


def handle_forget(args: str):
    """处理 /forget 命令."""
    key = args.strip()
    if not key:
        console.print("[dim]用法: /forget <画像key>[/dim]")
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


def run_cli(stream: bool = True, debug: bool = False):
    """主交互循环."""
    print_banner()

    conversation_id = str(uuid.uuid4())
    messages: list[dict] = []
    show_emotion = False

    while True:
        try:
            user_input = console.input("[bold green]你:[/bold green] ").strip()
        except (KeyboardInterrupt, EOFError):
            console.print("\n[dim]再见。[/dim]")
            break

        if not user_input:
            continue

        screen = parse_screen(user_input)
        if screen:
            from jarvis.tools import resolve_tool_approval
            for item in screen_reply(screen, Event(), str(uuid.uuid4())):
                if isinstance(item, str):
                    console.print(Text(item), soft_wrap=True)
                elif item[0] == "__approval__":
                    approval = item[1]
                    try:
                        allowed = console.input(approval["detail"] + " (y/N) ").strip().lower() == "y"
                    except (EOFError, KeyboardInterrupt):
                        allowed = False
                    resolve_tool_approval(approval["approval_id"], allowed)
            continue

        task = route_intent(user_input)
        if task:
            console.print("[bold cyan]Jarvis[/bold cyan]")
            for chunk in assistant_reply(task, Event(), long_term):
                if isinstance(chunk, str) and stream:
                    console.print(Text(chunk), end="", soft_wrap=True)
                elif isinstance(chunk, tuple) and chunk[0] == "__done__" and not stream:
                    console.print(Text(chunk[1]), end="", soft_wrap=True)
            console.print()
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
                conversation_id = str(uuid.uuid4())
                console.print("[dim]对话上下文已清除。[/dim]")
            elif cmd == "/profile":
                show_profile()
            elif cmd == "/forget":
                handle_forget(args)
            elif cmd == "/mood":
                show_emotion = not show_emotion
                console.print(f"[dim]情绪显示: {'开' if show_emotion else '关'}[/dim]")
            else:
                console.print(f"[dim]未知命令: {cmd} (输入 /help 查看帮助)[/dim]")
            continue

        # ── 对话处理 ──────────────────────────────────
        if not config.DEEPSEEK_API_KEY:
            console.print("请配置 DEEPSEEK_API_KEY 后再聊天。仍可用 /kb、/agenda、/brief 和 /plan。")
            continue
        revision = long_term.reserve_profile_revision()
        messages.append({"role": "user", "content": user_input})
        short_term.add_turn(role="user", content=user_input)

        # 检测情绪
        emotion_result = detect_emotion(user_input)
        emotion = emotion_result.get("detected", "neutral")

        if debug or show_emotion:
            emoji = {"tired": "😴", "stressed": "😰", "neutral": "😶", "excited": "😄", "sad": "😢"}
            console.print(
                f"[dim]🎭 情绪: {emotion} {emoji.get(emotion,'')} "
                f"(γ:{emotion_result.get('confidence',0):.0%})[/dim]"
            )

        # 构建系统提示词
        system_prompt = build_system_prompt(emotion)

        if debug:
            profile_count = len(long_term.get_all_active_profiles())
            recent_count = len(short_term.get_recent())
            console.print(
                f"[dim]📊 画像: {profile_count}条 | 短期记忆: {recent_count}轮[/dim]"
            )

        # 生成回复
        console.print("[bold cyan]Jarvis:[/bold cyan] ", end="")
        if stream:
            response = stream_response(system_prompt, messages)
        else:
            response = get_llm().chat_sync(system_prompt=system_prompt, messages=messages)
            console.print(Markdown(response))

        # 保存记忆
        messages.append({"role": "assistant", "content": response})
        short_term.add_turn(role="assistant", content=response)

        # 后台提取长期记忆
        try:
            extractions = extract_memories(user_input, response)
            save_extracted_memories(extractions, conversation_id, revision=revision)
            if debug and extractions.get("extractions"):
                for e in extractions["extractions"]:
                    console.print(
                        f"[dim]💾 记住: {e['category']}/{e['key']} = {e['value']}[/dim]"
                    )
        except Exception:
            pass  # 记忆提取失败不影响对话


def main():
    parser = argparse.ArgumentParser(description="Jarvis 私人管家")
    parser.add_argument("--no-stream", action="store_true", help="禁用流式输出")
    parser.add_argument("--debug", action="store_true", help="显示调试信息")
    args = parser.parse_args()

    run_cli(stream=not args.no_stream, debug=args.debug)


if __name__ == "__main__":
    main()
