"""
LangGraph StateGraph: the conversation flow engine.

Phase 1 — single-agent flow:
  START → load_context → generate → save_memory → END
"""

import uuid
from typing import TypedDict

from langgraph.graph import StateGraph, END

from jarvis.config import config
from jarvis.llm import get_llm
from jarvis.persona import (
    build_system_prompt,
    detect_emotion,
    extract_memories,
    save_extracted_memories,
)
from jarvis.memory.short_term import get_short_term
short_term = get_short_term()
from jarvis.memory.long_term import long_term


class ConversationState(TypedDict):
    """LangGraph 状态定义."""
    messages: list[dict]         # [{"role":"user"|"assistant","content":"..."}]
    conversation_id: str
    emotion: str | None
    system_prompt: str | None
    response_text: str | None
    profile_revision: int


def load_context(state: ConversationState) -> ConversationState:
    """加载上下文: 检测情绪 + 构建系统提示词."""
    last_message = state["messages"][-1]["content"]
    state["profile_revision"] = long_term.reserve_profile_revision()
    emotion_result = detect_emotion(last_message)
    state["emotion"] = emotion_result.get("detected", "neutral")
    state["system_prompt"] = build_system_prompt(state["emotion"])
    return state


def generate(state: ConversationState) -> ConversationState:
    """
    生成回复 (同步, 非流式 — 流式在 main.py 的 CLI 层处理).

    Phase 1 使用单 LLM 调用生成完整回复.
    后续 Phase 会替换为多 Agent 编排.
    """
    system_prompt = state["system_prompt"]
    messages = state["messages"]
    response = get_llm().chat_sync(
        system_prompt=system_prompt,
        messages=messages,
        model=config.CORE_MODEL,
    )
    state["response_text"] = response
    return state


def save_memory(state: ConversationState) -> ConversationState:
    """保存对话到记忆层."""
    conv_id = state["conversation_id"]
    messages = state["messages"]
    response = state["response_text"]

    # 保存到短期记忆
    for msg in messages:
        short_term.add_turn(role=msg["role"], content=msg["content"])
    short_term.add_turn(role="assistant", content=response)

    # 提取并保存长期记忆
    last_user_msg = messages[-1]["content"]
    extractions = extract_memories(last_user_msg, response)
    save_extracted_memories(extractions, conv_id, revision=state["profile_revision"])

    return state


def build_graph() -> StateGraph:
    """构建 LangGraph StateGraph."""
    workflow = StateGraph(ConversationState)

    workflow.add_node("load_context", load_context)
    workflow.add_node("generate", generate)
    workflow.add_node("save_memory", save_memory)

    workflow.set_entry_point("load_context")
    workflow.add_edge("load_context", "generate")
    workflow.add_edge("generate", "save_memory")
    workflow.add_edge("save_memory", END)

    return workflow.compile()


# 全局编译好的 graph 实例
graph = build_graph()
