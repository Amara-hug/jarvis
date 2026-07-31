"""TTS utility using Microsoft Edge neural voices (free, high quality)."""

import asyncio
import logging
from collections import OrderedDict

import edge_tts

from jarvis.config import config

# Available Chinese neural voices (all free via edge-tts):
#   zh-CN-YunfengNeural  — Male, deep, mature — recommended default (Jarvis persona)
#   zh-CN-YunyangNeural  — Male, professional, news anchor
#   zh-CN-YunjianNeural  — Male, passionate, novel-style
#   zh-CN-YunxiNeural    — Male, lively, sunshine
#   zh-CN-YunxiaNeural   — Male, cute, cartoon style
#   zh-CN-XiaoxiaoNeural — Female, warm, gentle
#   zh-CN-XiaohanNeural  — Female, soft, gentle
#   zh-CN-XiaoyiNeural   — Female, cheerful, lively


logger = logging.getLogger(__name__)
_audio_cache: OrderedDict[tuple[str, str, str], bytes] = OrderedDict()
_synthesis_slots = asyncio.Semaphore(max(1, config.TTS_MAX_CONCURRENCY))


async def _synthesize(text: str, voice: str) -> bytes:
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


async def generate_tts(text: str, voice: str | None = None) -> bytes:
    """Generate MP3 audio while preserving the configured Jarvis voice."""
    text = text.strip()
    if not text:
        return b""

    voice = voice or config.TTS_VOICE
    cache_key = (voice, config.TTS_RATE, text)
    cached = _audio_cache.get(cache_key)
    if cached is not None:
        _audio_cache.move_to_end(cache_key)
        return cached

    # Long replies take longer because the endpoint returns a complete MP3.
    # Keep a generous length-aware timeout and retry transient Edge failures.
    timeout = min(
        90.0,
        max(config.TTS_TIMEOUT_SECONDS, 20.0 + len(text) * 0.12),
    )
    last_error: Exception | None = None
    for attempt in range(config.TTS_RETRIES + 1):
        try:
            async with _synthesis_slots:
                audio = await asyncio.wait_for(_synthesize(text, voice), timeout=timeout)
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
            logger.warning("Edge TTS attempt %s failed; retrying in %.2fs: %s", attempt + 1, delay, exc)
            await asyncio.sleep(delay)

    raise RuntimeError(f"Jarvis neural voice unavailable: {last_error}") from last_error
