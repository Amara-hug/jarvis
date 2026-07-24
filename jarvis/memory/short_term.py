"""Short-term memory: simple conversation history store (no external deps)."""

from datetime import datetime

from jarvis.config import config

_instance = None


class ShortTermMemory:
    """短期记忆: 存储最近 N 轮对话的完整文本, 线性检索."""

    def __init__(self):
        self._turns: list[dict] = []

    def add_turn(self, role: str, content: str, metadata: dict | None = None) -> str:
        """添加一轮对话."""
        msg_id = str(len(self._turns))
        self._turns.append({
            "id": msg_id,
            "role": role,
            "content": content,
            "timestamp": datetime.now().isoformat(),
            "metadata": metadata or {},
        })
        self._trim_if_needed()
        return msg_id

    def retrieve(self, query: str, k: int | None = None) -> list[dict]:
        """
        检索相关历史对话.
        Phase 1: 简单返回最近 K 条, 不做语义检索.
        """
        k = k or config.SHORT_TERM_RETRIEVAL_K
        return self._turns[-k:] if self._turns else []

    def get_recent(self, n: int | None = None) -> list[dict]:
        """获取最近 N 轮对话."""
        n = n or config.SHORT_TERM_MAX_ROUNDS
        return self._turns[-n:] if self._turns else []

    def format_context(self) -> str:
        """将最近对话格式化为上下文字符串."""
        recent = self.get_recent()
        if not recent:
            return ""
        lines = []
        for t in recent:
            name = "用户" if t["role"] == "user" else "Jarvis"
            lines.append(f"{name}: {t['content']}")
        return "\n".join(lines)

    def _trim_if_needed(self):
        """保持短期记忆不超过最大轮数."""
        max_items = config.SHORT_TERM_MAX_ROUNDS * 2
        if len(self._turns) > max_items:
            self._turns = self._turns[-max_items:]

    def clear(self):
        """清空短期记忆."""
        self._turns = []


def get_short_term() -> ShortTermMemory:
    global _instance
    if _instance is None:
        _instance = ShortTermMemory()
    return _instance
