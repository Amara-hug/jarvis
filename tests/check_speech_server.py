"""Optional integration check using the project's fully installed runtime."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
from fastapi.testclient import TestClient

from jarvis.server import app


client = TestClient(app)
status = client.get("/api/speech/status").json()
assert status["available"], status

with client.websocket_connect("/api/speech/ws?mode=command") as socket:
    ready = socket.receive_json()
    assert ready == {"type": "ready", "mode": "command"}, ready
    socket.send_bytes(np.zeros(4096, dtype=np.float32).tobytes())
    socket.send_text(json.dumps({"type": "finish"}))
    final = socket.receive_json()
    assert final["type"] == "final", final

speech_check = client.get("/api/diagnostics").json()["checks"][-1]
assert speech_check["name"] == "local_speech" and speech_check["ok"], speech_check
print("Local speech WebSocket integration ok")
