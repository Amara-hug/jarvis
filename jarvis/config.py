"""Jarvis configuration management."""

import json
import os
import threading
from pathlib import Path
from urllib.parse import urlsplit
try:
    from dotenv import load_dotenv
except ModuleNotFoundError:  # Keep diagnostics/UI available if optional setup is incomplete.
    def load_dotenv(*args, **kwargs):
        return False

PROJECT_ROOT = Path(__file__).parent.parent
load_dotenv(PROJECT_ROOT / ".env")

# Reported by the diagnostics page. A typo in .env must not stop Jarvis from starting.
CONFIG_WARNINGS: list[str] = []


class ConfigError(ValueError):
    """A setup problem whose message is safe to show to the user."""


def _rejected(name, default):
    # Leave the value out. A misplaced line could contain a key.
    CONFIG_WARNINGS.append(f"{name} 的值无效，已改用默认值 {default}")
    return default


def _text(name: str, default: str = "") -> str:
    """Treat a blank line in .env like a missing one."""
    return os.getenv(name, "").strip() or default


def _number(name: str, default, low, high):
    raw = _text(name)
    if not raw:
        return default
    try:
        value = type(default)(raw)
    except ValueError:
        return _rejected(name, default)
    return value if low <= value <= high else _rejected(name, default)


def _choice(name: str, default: str, allowed: set[str]) -> str:
    value = _text(name, default).lower()
    return value if value in allowed else _rejected(name, default)


def _endpoint(name: str, default: str) -> str:
    """The key travels with every request, so only accept HTTPS or this computer."""
    value = _text(name, default).rstrip("/")
    try:
        url = urlsplit(value)
        local = url.hostname in {"localhost", "127.0.0.1", "::1"}
        if url.hostname and (url.scheme == "https" or (url.scheme == "http" and local)):
            return value
    except ValueError:
        pass
    return _rejected(name, default)


def _folder(name: str, default: str) -> str:
    """A path relative to the project, or an absolute one such as a folder on another drive."""
    return str(PROJECT_ROOT / Path(_text(name, default)).expanduser())


SEARCH_ENGINES = {
    "bing": "https://www.bing.com/search?q={query}",
    "baidu": "https://www.baidu.com/s?wd={query}",
    "google": "https://www.google.com/search?q={query}",
    "duckduckgo": "https://duckduckgo.com/?q={query}",
}


def _search_url(name: str, default: str) -> str:
    value = _text(name, default)
    if value.startswith("https://") and "{query}" in value:
        return value
    return SEARCH_ENGINES.get(value.lower()) or SEARCH_ENGINES[_rejected(name, default)]


class Config:
    # DeepSeek API
    DEEPSEEK_API_KEY: str = _text("DEEPSEEK_API_KEY")
    DEEPSEEK_BASE_URL: str = _endpoint("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1")

    # Optional OpenAI-compatible service for pictures. Otherwise DeepSeek answers them.
    VISION_MODEL = _text("JARVIS_VISION_MODEL")
    VISION_BASE_URL = _text("JARVIS_VISION_BASE_URL")
    VISION_API_KEY = _text("JARVIS_VISION_API_KEY")

    USER_NAME: str = _text("JARVIS_USER_NAME", "主人")

    # Desktop and web server. It has no login, so it only ever listens on 127.0.0.1.
    PORT: int = _number("JARVIS_PORT", 8800, 1024, 65535)

    # LLM — DeepSeek 模型
    CORE_MODEL: str = _text("JARVIS_CORE_MODEL", "deepseek-v4-pro")
    LIGHT_MODEL: str = _text("JARVIS_LIGHT_MODEL", "deepseek-flash")
    # DeepSeek thinks before answering unless told not to. That delays the first
    # spoken word by seconds and spends the output limit before any text appears.
    THINKING: str = _choice("JARVIS_THINKING", "off", {"off", "low", "high", "max"})
    MAX_OUTPUT_TOKENS: int = _number("JARVIS_MAX_OUTPUT_TOKENS", 8192, 256, 65536)
    # 联网问答: 由 DeepSeek 服务端检索, 仅官方接口可用
    WEB_LOOKUP: bool = _choice("JARVIS_WEB_LOOKUP", "on", {"on", "off"}) == "on"
    # bing / baidu / google / duckduckgo, 或包含 {query} 的 HTTPS 网址
    SEARCH_URL: str = _search_url("JARVIS_SEARCH_ENGINE", "bing")
    # 每次请求的超时 (秒)。流式响应按 chunk 计时, 不会误杀长生成,
    # 只截断连接挂起 (默认 10 分钟会占死 worker 线程)。
    LLM_TIMEOUT_SECONDS: float = _number("JARVIS_LLM_TIMEOUT_SECONDS", 120.0, 5, 600)

    # Memory — 长期记忆提取频率 (每 N 轮提取一次; 含记忆关键词的轮次总是提取)
    MEMORY_EXTRACT_EVERY_N: int = _number("JARVIS_MEMORY_EXTRACT_EVERY_N", 3, 0, 1000)

    # TTS — Edge neural voice
    TTS_VOICE: str = _text("JARVIS_TTS_VOICE", "zh-CN-YunfengNeural")
    TTS_RATE: str = _text("JARVIS_TTS_RATE", "-5%")
    TTS_TIMEOUT_SECONDS: float = _number("JARVIS_TTS_TIMEOUT_SECONDS", 45.0, 1, 300)
    TTS_RETRIES: int = _number("JARVIS_TTS_RETRIES", 1, 0, 5)
    TTS_CACHE_SIZE: int = _number("JARVIS_TTS_CACHE_SIZE", 24, 0, 1000)
    TTS_MAX_CONCURRENCY: int = _number("JARVIS_TTS_MAX_CONCURRENCY", 2, 1, 16)

    # TTS backend selection
    TTS_BACKEND: str = _choice("JARVIS_TTS_BACKEND", "auto", {"auto", "local", "edge"})
    # "auto"  = prefer local if available, fall back to Edge
    # "local" = require local Sherpa-ONNX, raise if unavailable
    # "edge"  = always use Edge TTS
    TTS_LOCAL_SPEED: float = _number("JARVIS_TTS_LOCAL_SPEED", 1.0, 0.5, 2.0)

    # Memory
    SQLITE_PATH: str = str(PROJECT_ROOT / "jarvis_data.db")
    # Daily copies of the database. 0 turns them off.
    BACKUP_KEEP: int = _number("JARVIS_BACKUP_KEEP", 7, 0, 60)
    BACKUP_DIR: str = _folder("JARVIS_BACKUP_DIR", "backups")
    SHORT_TERM_MAX_ROUNDS: int = 40
    SHORT_TERM_RETRIEVAL_K: int = 5

    # Context window
    # The history that is sent shrinks to two thirds of this from time to time. See steady_start.
    MAX_CONTEXT_TOKENS: int = _number("JARVIS_MAX_CONTEXT_TOKENS", 8000, 1000, 200000)

    # Decay
    DECAY_HALF_LIFE_DAYS: int = 90
    DECAY_MIN_WEIGHT: float = 0.1

    # Local documents are opt-in. Never scan the project or home directory.
    KNOWLEDGE_DIR = PROJECT_ROOT / "knowledge"

    # Orchestration
    AGENT_TIMEOUT_SECONDS: int = 5
    # Agent loop — 最大工具调用轮数, 超过则强制给出最终文本回答.
    MAX_TOOL_ROUNDS: int = _number("JARVIS_MAX_TOOL_ROUNDS", 3, 1, 10)

    @property
    def OFFICIAL_API(self) -> bool:
        """Other compatible services may reject DeepSeek's own request fields."""
        return urlsplit(self.DEEPSEEK_BASE_URL).hostname == "api.deepseek.com"

    @property
    def CAN_LOOK_UP(self) -> bool:
        return self.WEB_LOOKUP and self.OFFICIAL_API

    def validate(self) -> bool:
        if not self.DEEPSEEK_API_KEY:
            raise ConfigError("还没有配置 DEEPSEEK_API_KEY，请在项目的 .env 文件中填写后重启。")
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
                data = json.loads(RUNTIME_CONFIG_PATH.read_text(encoding="utf-8"))
                cls._data = data if isinstance(data, dict) else {}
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
