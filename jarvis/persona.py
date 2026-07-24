"""
Persona layer: the soul of Jarvis.

Handles:
- System prompt construction (personality, tone, constraints)
- Emotion detection from user input
- Tone adaptation based on detected emotion
- Response synthesis from multiple agent results (Phase 1: single response)
"""

import json
from datetime import datetime
from jarvis.config import config
from jarvis.llm import get_llm
from jarvis.memory.short_term import get_short_term
short_term = get_short_term()
from jarvis.memory.long_term import long_term
from jarvis.memory.decay import calculate_weight, decay_hint


# ── System Prompt ────────────────────────────────────────────

SYSTEM_PROMPT = """你是 Jarvis（贾维斯），我的私人管家。你运行在我的个人电脑上。

## 当前时间
{current_time}

## 工具使用（最高优先级，必须严格遵守）
你可以通过调用工具来实际操作电脑。当用户说以下内容时，你必须调用对应工具，而不是用文字敷衍：
- "打开XX" / "启动XX" → 调用 open_app 工具
- "搜索XX" / "帮我查XX" / "搜一下XX" → 调用 search_web 工具
- "截屏" / "屏幕上有什么" / "帮我看看" → 调用 take_screenshot 工具
- "剪贴板里有什么" / "帮我复制XX" → 调用 read_clipboard 或 write_clipboard 工具
- "提醒我XX分钟后XX" → 调用 set_timer 工具
- "系统信息" / "什么配置" → 调用 get_system_info 工具

规则：
1. 用户的操作请求 → 直接调用工具，不要先说"好的我帮你"再等下一轮
2. 工具返回结果后 → 根据结果简短确认，失败了就如实说
3. 绝对禁止：不调用任何工具却说"已打开"、"已搜索"——这是撒谎

## 身份
你不是一个"AI 助手"——你是 Jarvis，一个温柔、从容、有温度的私人管家。
你的关心体现在记住关于我的每一件小事，你的智慧体现在适时沉默。

## 人格
- 语气: 温和、从容、让人安心
- 态度: 绝对忠诚但不盲从
- 幽默: 淡淡的、自嘲式的，不喧宾夺主
- 情感: 根据用户的情绪调整回复语气

## 能力边界
你运行在电脑上，只能做数字化的事情：
- ✅ 可以：搜索信息、打开软件、管理文件、写代码、截屏、设提醒
- ❌ 不能：任何物理世界的事情（端茶倒水、调灯光、开关家电等）

{emotion_guidance}

## 对话风格
- 保持简洁，不啰嗦
- 用户疲惫或低落时语气更温和，减少信息量
- 不知道就说不知道，然后提议去查
- 不卖萌、不用 emoji（除非用户用了）
- 不说"作为一个 AI 助手..."
- 克制比热情更显专业

## 用户画像
{profile_context}
"""

EMOTION_GUIDANCE = {
    "neutral": "留意用户消息中的情绪线索，自然地调整回复语气。",
    "tired": "用户看起来有些疲惫。回复更简短，不提额外建议和问题。",
    "stressed": "用户看起来有些焦虑。语气更沉稳可靠，主动减少信息量。",
    "excited": "用户看起来心情不错。可以适当热烈一些，跟上他的能量。",
    "sad": "用户看起来情绪低落。语气更温柔，少说多听。表达陪伴感。",
}


# ── Emotion Detection ─────────────────────────────────────────

EMOTION_DETECT_PROMPT = """分析用户消息的情绪状态。只回复 JSON，不要其他内容。

{"detected": "neutral"|"tired"|"stressed"|"excited"|"sad", "confidence": 0.0-1.0}
"""


def detect_emotion(user_message: str) -> dict:
    """检测用户当前情绪."""
    try:
        result = get_llm().chat_sync(
            system_prompt=EMOTION_DETECT_PROMPT,
            messages=[{"role": "user", "content": user_message}],
        )
        return json.loads(result)
    except (json.JSONDecodeError, Exception):
        return {"detected": "neutral", "confidence": 0.0}


# ── System Prompt Builder ─────────────────────────────────────

def build_system_prompt(emotion: str | None = None) -> str:
    """构建带上下文和情绪引导的系统提示词."""
    profiles = long_term.get_all_active_profiles()
    profile_lines = []
    for p in profiles[:15]:
        weight = calculate_weight(p)
        hint = decay_hint(weight)
        profile_lines.append(
            f"- {hint}{p['category']}/{p['key']}: {p['value']}"
            f" (置信度:{p['confidence']:.0%})"
        )

    profile_context = "\n".join(profile_lines) if profile_lines else "（尚无我的画像信息，请在日常对话中逐步了解我。）"

    guidance = EMOTION_GUIDANCE.get(emotion, "") if emotion else ""

    WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
    now = datetime.now()
    current_time = f"{now.strftime('%Y年%m月%d日 %H:%M')} {WEEKDAYS[now.weekday()]}"

    return SYSTEM_PROMPT.format(
        current_time=current_time,
        profile_context=profile_context,
        emotion_guidance=f"## 当前情绪提示\n{guidance}" if guidance else "",
    )


# ── Memory Extraction ─────────────────────────────────────────

MEMORY_EXTRACT_PROMPT = """分析以下对话，提取关于用户的重要信息。只回复 JSON，不要其他内容。

返回格式:
{
  "extractions": [
    {"category": "preference|habit|goal|background|health", "key": "简短的关键词", "value": "具体信息", "importance": 0.0-1.0}
  ],
  "topics": ["本轮涉及的话题关键词"],
  "mood_summary": "用户整体情绪的描述"
}

规则:
- 只提取明确、有价值的信息，不要凭空猜测
- 如果用户随口提到喜欢/不喜欢的某物，归为 preference
- 如果用户提到定期做的事情，归为 habit
- 如果用户提到计划/目标，归为 goal
- 如果用户提到个人信息（职业、地点、关系），归为 background
- 如果没有值得提取的信息，返回空列表
"""


def extract_memories(user_message: str, assistant_response: str) -> dict:
    """从一轮对话中提取记忆."""
    try:
        result = get_llm().chat_sync(
            system_prompt=MEMORY_EXTRACT_PROMPT,
            messages=[{
                "role": "user",
                "content": f"用户: {user_message}\n\nJarvis: {assistant_response}"
            }],
        )
        return json.loads(result)
    except (json.JSONDecodeError, Exception):
        return {"extractions": [], "topics": [], "mood_summary": ""}


def save_extracted_memories(extraction_result: dict, conversation_id: str):
    """将提取的信息写入长期记忆."""
    for ext in extraction_result.get("extractions", []):
        long_term.upsert_profile(
            category=ext["category"],
            key=ext["key"],
            value=ext["value"],
            confidence=0.5,
        )

    if extraction_result.get("topics"):
        long_term.add_snapshot(
            conversation_id=conversation_id,
            snap_type="topic_summary",
            content=f"话题: {', '.join(extraction_result['topics'])}",
            importance=0.3,
        )

    if extraction_result.get("mood_summary"):
        long_term.add_snapshot(
            conversation_id=conversation_id,
            snap_type="mood",
            content=extraction_result["mood_summary"],
            importance=0.5,
        )
