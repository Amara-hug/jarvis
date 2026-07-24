"""TTS utility using Microsoft Edge neural voices (free, high quality)."""

import asyncio
import edge_tts
from jarvis.config import config

# Voice options for Chinese (all neural, all free):
#   zh-CN-YunxiNeural    — Male, lively, sunshine — most natural for conversation
#   zh-CN-YunjianNeural  — Male, passionate, novel-style
#   zh-CN-YunyangNeural  — Male, professional, news anchor style
#   zh-CN-YunxiaNeural   — Male, cute, cartoon style
#   zh-CN-XiaoxiaoNeural — Female, warm, gentle

TTS_VOICE = "zh-CN-YunxiNeural"
TTS_RATE = "+3%"    # Slightly faster, more natural conversational pace
TTS_PITCH = "+0Hz"  # Natural pitch, no modification


async def generate_tts(text: str, voice: str | None = None) -> bytes:
    """Generate MP3 audio from text using Edge TTS. Returns raw MP3 bytes."""
    voice = voice or TTS_VOICE
    communicate = edge_tts.Communicate(
        text=text,
        voice=voice,
        rate=TTS_RATE,
        pitch=TTS_PITCH,
    )
    chunks = []
    async for chunk in communicate.stream():
        if chunk["type"] == "audio":
            chunks.append(chunk["data"])
    return b"".join(chunks)
