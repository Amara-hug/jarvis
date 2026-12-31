"""TTS — local Sherpa-ONNX VITS MeloTTS with Edge-TTS fallback."""

import asyncio
import logging
import time
from collections import OrderedDict

import edge_tts

from jarvis.config import config

# Available Chinese neural voices (all free via edge-tts) — used as fallback:
#   zh-CN-YunfengNeural  — Male, deep, mature — recommended default (Jarvis persona)
#   zh-CN-YunyangNeural  — Male, professional, news anchor
#   zh-CN-YunjianNeural  — Male, passionate, novel-style
#   zh-CN-YunxiNeural    — Male, lively, sunshine
#   zh-CN-YunxiaNeural   — Male, cute, cartoon style
#   zh-CN-XiaoxiaoNeural — Female, warm, gentle
#   zh-CN-XiaohanNeural  — Female, soft, gentle
#   zh-CN-XiaoyiNeural   — Female, cheerful, lively


logger = logging.getLogger(__name__)
_audio_cache: OrderedDict[tuple[str, ...], bytes] = OrderedDict()
_synthesis_slots = asyncio.Semaphore(max(1, config.TTS_MAX_CONCURRENCY))
# local_tts_status() 会 stat 十几个模型文件, 每次 TTS 请求都查太浪费,
# 用 TTL 缓存。引擎一旦加载成功就直接短路。
_local_tts_cache = {"available": False, "ts": 0.0}
_TTS_STATUS_TTL = 10.0


# ── Edge TTS (cloud fallback) ─────────────────────────────

async def _synthesize_edge(text: str, voice: str) -> bytes:
    communicate = edge_tts.Communicate(
        text=text,
        voice=voice,
        rate=config.TTS_RATE,
        pitch="+0Hz",
    )
    chunks: list[bytes] = []
    async for chunk in communicate.stream():
        if chunk["type"] == "audio":
            chunks.append(chunk["data"])
    audio = b"".join(chunks)
    if not audio:
        raise RuntimeError("Edge TTS returned no audio data")
    return audio


async def generate_edge_tts(text: str, voice: str | None = None) -> bytes:
    """Generate MP3 audio using Microsoft Edge neural voices."""
    text = text.strip()
    if not text:
        return b""

    voice = voice or config.TTS_VOICE
    cache_key = ("edge", voice, config.TTS_RATE, text)
    cached = _audio_cache.get(cache_key)
    if cached is not None:
        _audio_cache.move_to_end(cache_key)
        return cached

    timeout = min(
        90.0,
        max(config.TTS_TIMEOUT_SECONDS, 20.0 + len(text) * 0.12),
    )
    last_error: Exception | None = None
    for attempt in range(config.TTS_RETRIES + 1):
        try:
            async with _synthesis_slots:
                audio = await asyncio.wait_for(
                    _synthesize_edge(text, voice), timeout=timeout
                )
            _audio_cache[cache_key] = audio
            _audio_cache.move_to_end(cache_key)
            while len(_audio_cache) > max(1, config.TTS_CACHE_SIZE):
                _audio_cache.popitem(last=False)
            return audio
        except Exception as exc:
            last_error = exc
            if isinstance(exc, asyncio.TimeoutError) or attempt >= config.TTS_RETRIES:
                break
            delay = 0.35 * (attempt + 1)
            logger.warning(
                "Edge TTS attempt %s failed; retrying in %.2fs: %s",
                attempt + 1, delay, exc,
            )
            await asyncio.sleep(delay)

    raise RuntimeError(
        f"Jarvis neural voice unavailable: {last_error}"
    ) from last_error


# ── Local TTS (Sherpa-ONNX VITS MeloTTS) ──────────────────

async def generate_local_tts(text: str, speed: float | None = None) -> bytes:
    """Generate WAV audio using local Sherpa-ONNX VITS MeloTTS.

    Runs the synchronous ONNX inference in a thread to avoid blocking
    the event loop.
    """
    from jarvis.speech import local_tts_engine

    text = text.strip()
    if not text:
        return b""

    _speed = speed if speed is not None else config.TTS_LOCAL_SPEED
    cache_key = ("local", str(_speed), text)
    cached = _audio_cache.get(cache_key)
    if cached is not None:
        _audio_cache.move_to_end(cache_key)
        return cached

    async with _synthesis_slots:
        try:
            audio = await asyncio.to_thread(
                local_tts_engine.synthesize, text, _speed,
            )
        except Exception:
            logger.exception("Local TTS synthesis failed")
            raise

    _audio_cache[cache_key] = audio
    _audio_cache.move_to_end(cache_key)
    while len(_audio_cache) > max(1, config.TTS_CACHE_SIZE):
        _audio_cache.popitem(last=False)
    return audio


# ── Dispatcher ────────────────────────────────────────────

def _local_tts_available() -> bool:
    from jarvis.speech import local_tts_engine, local_tts_status

    if local_tts_engine.loaded:
        return True
    now = time.monotonic()
    if now - _local_tts_cache["ts"] > _TTS_STATUS_TTL:
        _local_tts_cache["available"] = local_tts_status()["available"]
        _local_tts_cache["ts"] = now
    return _local_tts_cache["available"]


def voice_engine() -> str:
    """The engine that would speak right now: local, edge or none."""
    if config.TTS_BACKEND != "edge" and _local_tts_available():
        return "local"
    return "none" if config.TTS_BACKEND == "local" else "edge"


async def synthesize_tts(text: str, voice: str | None = None) -> tuple[bytes, str]:
    """Keep the actual encoder with its bytes, including on per-request fallback."""
    backend = config.TTS_BACKEND
    if backend == "local":
        return await generate_local_tts(text), "sherpa-onnx"
    if backend != "edge" and _local_tts_available():
        try:
            return await generate_local_tts(text), "sherpa-onnx"
        except Exception:
            logger.warning("Local TTS failed; falling back to Edge TTS")
    return await generate_edge_tts(text, voice), "edge-tts"


async def generate_tts(text: str, voice: str | None = None) -> bytes:
    """Convenience API for consumers that only need audio bytes."""
    audio, _ = await synthesize_tts(text, voice)
    return audio
