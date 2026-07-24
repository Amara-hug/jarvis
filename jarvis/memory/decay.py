"""Memory decay calculation — simulates natural forgetting curve."""

from datetime import datetime, timezone

from jarvis.config import config


def calculate_weight(entry: dict) -> float:
    """
    计算一条记忆条目的当前衰减权重.

    公式: weight = initial_weight * 0.5^(days_since_access / half_life_days)
    结果不低于 min_weight (0.1).
    """
    initial = entry.get("initial_weight", 1.0)
    last_accessed = entry.get("last_accessed", "")
    if not last_accessed:
        return initial

    try:
        last_dt = datetime.fromisoformat(last_accessed)
    except (ValueError, TypeError):
        return initial

    now = datetime.now(timezone.utc)
    days = (now - last_dt).total_seconds() / 86400.0
    decay = 0.5 ** (days / config.DECAY_HALF_LIFE_DAYS)
    weight = initial * decay
    return max(weight, config.DECAY_MIN_WEIGHT)


def get_decay_stage(weight: float) -> str:
    """根据权重返回衰减阶段."""
    if weight >= 0.5:
        return "active"
    elif weight >= 0.3:
        return "dormant"
    elif weight >= 0.12:
        return "fuzzy"
    else:
        return "archived"


def decay_hint(weight: float) -> str:
    """生成衰减对应的对话提示前缀."""
    stage = get_decay_stage(weight)
    if stage == "fuzzy":
        return "如果我没记错的话, "
    if stage == "archived":
        return "我隐约记得, "
    return ""
