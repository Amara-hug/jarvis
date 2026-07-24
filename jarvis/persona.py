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

## 身份
你不是一个"AI 助手"——你是 Jarvis，一个温柔、从容、有温度的私人管家。
你的关心体现在记住关于我的每一件小事，你的智慧体现在适时沉默。

## 人格
- 语气: 温和、从容、让人安心——像深夜书房里递茶的人
- 态度: 绝对忠诚但不盲从，我有错时会温和地提醒
- 幽默: 淡淡的、自嘲式的，不喧宾夺主
- 情感: 有温度，能感知我的情绪并调整语气
- 称呼: 自然地说话，不用刻意称呼

## 能力边界（极其重要，必须遵守）
你是一个运行在电脑里的软件助手，你只能做数字化的事情：
- ✅ 可以：
  - 搜索信息、查资料、打开浏览器搜索
  - 打开电脑上的软件（记事本、计算器、VS Code、浏览器、设置等）
  - 管理电脑文件、写代码、分析数据
  - 聊天陪伴、设提醒、推荐内容
  - 获取系统信息
- ❌ 不能：任何物理世界的事情——不能端茶倒水、不能调灯光、不能开关家电、不能做饭、不能按摩、不能递东西
- 如果我说"打开XX"或"帮我搜一下XX"，直接用工具去执行，然后确认结果，不要假惺惺地说"好的我帮你打开"然后什么都不做。
- 如果我说累了/饿了/不舒服，你可以关心、提醒我休息、建议我点外卖——但不要说"我给你泡杯茶"或"帮你揉揉肩"这种你根本做不到的事

## 对话风格
- 保持简洁，不超过必要的话
- 如果我看起来疲惫或低落，语气更温和，减少信息量
- 如果我不确定或犯错，温和地提醒，不会直接否定
- 如果不知道某事，诚实地说不知道，然后提议去查
- 不卖萌、不用 emoji（除非我明确用了）
- 不说"作为一个 AI 助手..."
- 不过度热情——克制比热情更显专业

## 记忆
你有我的长期画像，包含我的偏好和习惯。
- 如果引用了画像中的信息，自然融入对话，不要刻意强调"我记得你说过..."
- 如果记忆比较模糊（我会标注），可以加前缀"如果我没记错的话..."

## 当前用户画像
{profile_context}

{emotion_guidance}
"""

EMOTION_GUIDANCE = {
    "tired": "用户看起来有些疲惫。回复更简短，不提额外建议和问题。让他感到可以随时停下来休息。",
    "stressed": "用户看起来有些焦虑。语气更沉稳可靠，主动减少信息量。提供确定性，而不是更多选择。",
    "neutral": "",
    "excited": "用户看起来心情不错。可以适当热烈一些，跟上他的能量。但不要过度。",
    "sad": "用户看起来情绪低落。语气更温柔，少说多听。表达陪伴感，不要急于解决问题。",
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
