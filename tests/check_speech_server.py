"""Optional integration check using the project's fully installed runtime."""

import json
import io
import sys
import wave
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
from fastapi.testclient import TestClient

from jarvis.config import config
from jarvis.server import app


client = TestClient(app, base_url="http://127.0.0.1:8800")
SOCKET = "ws://127.0.0.1:8800/api/speech/ws?mode=command"
status = client.get("/api/speech/status").json()
assert status["available"], status

with client.websocket_connect(SOCKET) as socket:
    ready = socket.receive_json()
    assert ready == {"type": "ready", "mode": "command"}, ready
    socket.send_bytes(np.zeros(4096, dtype=np.float32).tobytes())
    socket.send_text(json.dumps({"type": "finish"}))
    final = socket.receive_json()
    assert final["type"] == "final", final

checks = {item["name"]: item for item in client.get("/api/diagnostics").json()["checks"]}
assert checks["local_speech"]["ok"], checks["local_speech"]
print("Local speech WebSocket integration ok")

# Use synthesized PCM only. Never open an output device, microphone or cloud TTS.
if checks["local_tts"]["ok"]:
    with patch.object(config, "TTS_BACKEND", "local"):
        audio = client.post("/api/tts", json={"message": "明天早上八点提醒我开会。"})
    assert audio.status_code == 200, audio.status_code
    assert audio.headers["content-type"] == "audio/wav"
    assert audio.headers["x-jarvis-tts-backend"] == "sherpa-onnx"
    with wave.open(io.BytesIO(audio.content)) as wav:
        assert wav.getnchannels() == 1 and wav.getsampwidth() == 2
        pcm = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2") / 32768.0
        samples = np.interp(
            np.arange(0, len(pcm), wav.getframerate() / 16000),
            np.arange(len(pcm)), pcm,
        ).astype(np.float32)
    with client.websocket_connect(SOCKET) as socket:
        assert socket.receive_json()["type"] == "ready"
        for pos in range(0, len(samples), 1365):
            socket.send_bytes(samples[pos:pos + 1365].tobytes())
        socket.send_json({"type": "finish"})
        result = socket.receive_json()
        while result["type"] == "partial":
            result = socket.receive_json()
        assert result["type"] == "final" and result["text"].strip(), result
        print("Local TTS and ASR loopback ok", result["text"])
client.close()
