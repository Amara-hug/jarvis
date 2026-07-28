"""TTS utility using Microsoft Edge neural voices (free, high quality)."""

import asyncio
import edge_tts
from jarvis.config import config

# Available Chinese neural voices (all free via edge-tts):
#   zh-CN-XiaoxiaoNeural — Female, warm, gentle — recommended default
#   zh-CN-YunxiNeural    — Male, lively, sunshine
#   zh-CN-YunjianNeural  — Male, passionate, novel-style
#   zh-CN-YunyangNeural  — Male, professional, news anchor
#   zh-CN-YunxiaNeural   — Male, cute, cartoon style
#   zh-CN-XiaoyiNeural   — Female, cheerful, lively
#   zh-CN-YunfengNeural  — Male, deep, mature
#   zh-CN-XiaohanNeural  — Female, soft, gentle


async def generate_tts(text: str, voice: str | None = None) -> bytes:
    """Generate MP3 audio from text using Edge TTS. Returns raw MP3 bytes."""
    voice = voice or config.TTS_VOICE
    communicate = edge_tts.Communicate(
        text=text,
        voice=voice,
        rate=config.TTS_RATE,
        pitch="+0Hz",
    )
    chunks = []
    async for chunk in communicate.stream():
        if chunk["type"] == "audio":
            chunks.append(chunk["data"])
    return b"".join(chunks)
