"""Jarvis configuration management."""

import json
import os
import threading
from pathlib import Path
try:
    from dotenv import load_dotenv
except ModuleNotFoundError:  # Keep diagnostics/UI available if optional setup is incomplete.
    def load_dotenv(*args, **kwargs):
        return False

PROJECT_ROOT = Path(__file__).parent.parent
load_dotenv(PROJECT_ROOT / ".env")


class Config:
    # DeepSeek API
    DEEPSEEK_API_KEY: str = os.getenv("DEEPSEEK_API_KEY", "")
    DEEPSEEK_BASE_URL: str = "https://api.deepseek.com/v1"

    # A separate, explicitly configured OpenAI-compatible multimodal endpoint.
    VISION_MODEL = os.getenv("JARVIS_VISION_MODEL", "").strip()
    VISION_BASE_URL = os.getenv("JARVIS_VISION_BASE_URL", "").strip()
    VISION_API_KEY = os.getenv("JARVIS_VISION_API_KEY", "").strip()

    USER_NAME: str = os.getenv("JARVIS_USER_NAME", "主人")

    # LLM — DeepSeek 模型
    CORE_MODEL: str = "deepseek-v4-pro"
    LIGHT_MODEL: str = "deepseek-v4-flash"
    # 每次请求的超时 (秒)。流式响应按 chunk 计时, 不会误杀长生成,
    # 只截断连接挂起 (默认 10 分钟会占死 worker 线程)。
    LLM_TIMEOUT_SECONDS: float = float(os.getenv("JARVIS_LLM_TIMEOUT_SECONDS", "120"))

    # Memory — 长期记忆提取频率 (每 N 轮提取一次; 含记忆关键词的轮次总是提取)
    MEMORY_EXTRACT_EVERY_N: int = int(os.getenv("JARVIS_MEMORY_EXTRACT_EVERY_N", "3"))

    # TTS — Edge neural voice
    TTS_VOICE: str = os.getenv("JARVIS_TTS_VOICE", "zh-CN-YunfengNeural")
    TTS_RATE: str = os.getenv("JARVIS_TTS_RATE", "-5%")
    TTS_TIMEOUT_SECONDS: float = float(os.getenv("JARVIS_TTS_TIMEOUT_SECONDS", "45"))
    TTS_RETRIES: int = int(os.getenv("JARVIS_TTS_RETRIES", "1"))
    TTS_CACHE_SIZE: int = int(os.getenv("JARVIS_TTS_CACHE_SIZE", "24"))
    TTS_MAX_CONCURRENCY: int = int(os.getenv("JARVIS_TTS_MAX_CONCURRENCY", "2"))

    # TTS backend selection
    TTS_BACKEND: str = os.getenv("JARVIS_TTS_BACKEND", "auto")
    # "auto"  = prefer local if available, fall back to Edge
    # "local" = require local Sherpa-ONNX, raise if unavailable
    # "edge"  = always use Edge TTS
    TTS_LOCAL_SPEED: float = float(os.getenv("JARVIS_TTS_LOCAL_SPEED", "1.0"))

    # Memory
    CHROMA_PATH: str = str(PROJECT_ROOT / "chroma_data")
    SQLITE_PATH: str = str(PROJECT_ROOT / "jarvis_data.db")
    SHORT_TERM_MAX_ROUNDS: int = 40
    SHORT_TERM_RETRIEVAL_K: int = 5

    # Context window
    MAX_CONTEXT_TOKENS: int = int(os.getenv("JARVIS_MAX_CONTEXT_TOKENS", "6000"))

    # Decay
    DECAY_HALF_LIFE_DAYS: int = 90
    DECAY_MIN_WEIGHT: float = 0.1

    # Local documents are opt-in. Never scan the project or home directory.
    KNOWLEDGE_DIR = PROJECT_ROOT / "knowledge"

    # Orchestration
    AGENT_TIMEOUT_SECONDS: int = 5
    # Agent loop — 最大工具调用轮数, 超过则强制给出最终文本回答.
    MAX_TOOL_ROUNDS: int = int(os.getenv("JARVIS_MAX_TOOL_ROUNDS", "3"))

    @classmethod
    def validate(cls) -> bool:
        if not cls.DEEPSEEK_API_KEY:
            raise ValueError("DEEPSEEK_API_KEY 未设置, 请检查 .env 文件")
        return True


config = Config()


# ── Runtime Config (JSON persistence for window position, prefs, etc.) ──

RUNTIME_CONFIG_PATH = PROJECT_ROOT / "jarvis_config.json"


class RuntimeConfig:
    _data: dict = {}
    _loaded: bool = False
    _lock = threading.RLock()

    @classmethod
    def _ensure_loaded(cls):
        if cls._loaded:
            return
        try:
            if RUNTIME_CONFIG_PATH.exists():
                cls._data = json.loads(RUNTIME_CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            cls._data = {}
        cls._loaded = True

    @classmethod
    def get(cls, key: str, default=None):
        with cls._lock:
            cls._ensure_loaded()
            return cls._data.get(key, default)

    @classmethod
    def set(cls, key: str, value):
        with cls._lock:
            cls._ensure_loaded()
            cls._data[key] = value
            cls._save()

    @classmethod
    def _save(cls):
        try:
            RUNTIME_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
            temp_path = RUNTIME_CONFIG_PATH.with_suffix(".json.tmp")
            temp_path.write_text(
                json.dumps(cls._data, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
            temp_path.replace(RUNTIME_CONFIG_PATH)
        except Exception:
            pass
