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

    USER_NAME: str = os.getenv("JARVIS_USER_NAME", "主人")

    # LLM — DeepSeek 模型
    CORE_MODEL: str = "deepseek-v4-pro"
    LIGHT_MODEL: str = "deepseek-v4-flash"

    # TTS — Edge neural voice
    TTS_VOICE: str = os.getenv("JARVIS_TTS_VOICE", "zh-CN-XiaoxiaoNeural")
    TTS_RATE: str = os.getenv("JARVIS_TTS_RATE", "+3%")
    TTS_TIMEOUT_SECONDS: float = float(os.getenv("JARVIS_TTS_TIMEOUT_SECONDS", "45"))
    TTS_RETRIES: int = int(os.getenv("JARVIS_TTS_RETRIES", "1"))
    TTS_CACHE_SIZE: int = int(os.getenv("JARVIS_TTS_CACHE_SIZE", "24"))
    TTS_MAX_CONCURRENCY: int = int(os.getenv("JARVIS_TTS_MAX_CONCURRENCY", "2"))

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

    # Orchestration
    AGENT_TIMEOUT_SECONDS: int = 5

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
