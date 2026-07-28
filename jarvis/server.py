"""
Jarvis FastAPI server — SSE streaming chat backend.
"""

import json
import uuid
import time
import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from jarvis.config import config
from jarvis.memory.short_term import get_short_term
from jarvis.memory.long_term import long_term

# Cache last detected emotion for next-turn system prompt
_last_emotion = "neutral"

app = FastAPI(title="Jarvis", version="1.0")
WEB_DIR = Path(__file__).parent / "web"
_executor = ThreadPoolExecutor(max_workers=4)


class ChatRequest(BaseModel):
    message: str


def _sse(event: str, data: str) -> str:
    return f"event: {event}\ndata: {data}\n\n"


@app.post("/api/chat")
async def chat(req: ChatRequest):
    user_message = req.message.strip()
    if not user_message:
        async def _empty():
            yield _sse("done", json.dumps({"text": ""}))
        return StreamingResponse(_empty(), media_type="text/event-stream",
            headers={"Cache-Control": "no-cache"})

    async def _stream():
        global _last_emotion
        from jarvis.persona import build_system_prompt
        loop = asyncio.get_event_loop()
        request_id = str(uuid.uuid4())[:8]
        yield _sse("meta", json.dumps({"request_id": request_id}))

        # 1. 用上次缓存的情���构建系统提示词（省掉一次 LLM 调用）
        system_prompt = await loop.run_in_executor(
            _executor, build_system_prompt, _last_emotion
        )

        # 3. 保存用户消息
        st = get_short_term()
        st.add_turn(role="user", content=user_message)

        # 4. LLM 流式生成 (放在 executor 中, 用队列桥接)
        q: asyncio.Queue = asyncio.Queue()

        # 构建带历史的完整消息列表
        history = st.get_recent(config.SHORT_TERM_MAX_ROUNDS)
        history_messages = []
        total_chars = 0
        max_context_chars = getattr(config, 'MAX_CONTEXT_TOKENS', 6000) * 4

        # 从最近到最远遍历，累计字符数用于截断
        for turn in reversed(history):
            if turn["role"] not in ("user", "assistant"):
                continue
            msg_chars = len(turn["content"])
            if total_chars + msg_chars > max_context_chars and history_messages:
                break  # 超出预算，停止
            total_chars += msg_chars
            history_messages.insert(0, {"role": turn["role"], "content": turn["content"]})

        # 确保当前用户消息在列表中（防止重复）
        if not history_messages or history_messages[-1]["role"] != "user" or history_messages[-1]["content"] != user_message:
            history_messages.append({"role": "user", "content": user_message})

        def _llm_runner():
            from jarvis.tools import TOOLS
            from jarvis.llm import get_llm
            llm = get_llm()
            full = ""
            try:
                for chunk in llm.chat_with_tools(
                    system_prompt=system_prompt,
                    messages=history_messages,
                    tools=TOOLS,
                ):
                    if isinstance(chunk, tuple) and chunk[0] == "__done__":
                        full = chunk[1]
                        break
                    if isinstance(chunk, tuple) and chunk[0] == "__status__":
                        loop.call_soon_threadsafe(
                            lambda s=chunk[1]: q.put_nowait(("status", s))
                        )
                        continue
                    full += chunk
                    loop.call_soon_threadsafe(
                        lambda c=chunk: q.put_nowait(("text", c))
                    )
            except Exception as e:
                loop.call_soon_threadsafe(
                    lambda err=str(e): q.put_nowait(("error", err))
                )
            loop.call_soon_threadsafe(
                lambda f=full: q.put_nowait(("done", f))
            )

        # 启动 LLM 线程
        loop.run_in_executor(_executor, _llm_runner)

        # 从队列中消费
        full_text = ""
        error_msg = None
        while True:
            try:
                msg_type, payload = await asyncio.wait_for(q.get(), timeout=60)
            except asyncio.TimeoutError:
                error_msg = "响应超时"
                break

            if msg_type == "text":
                full_text += str(payload)
                yield _sse("text", json.dumps({"text": str(payload)}))
            elif msg_type == "status":
                yield _sse("status", json.dumps({"state": str(payload)}))
            elif msg_type == "done":
                full_text = str(payload)
                break
            elif msg_type == "error":
                error_msg = str(payload)
                break

        if error_msg:
            yield _sse("error", json.dumps({"message": error_msg}))
            return

        # 5. 保存回复
        st.add_turn(role="assistant", content=full_text)

        # 6. 后台: 情绪检测 + 记忆提取 (不阻塞响应)
        def _background_tasks():
            global _last_emotion
            from jarvis.persona import detect_emotion, extract_memories, save_extracted_memories
            try:
                emotion = detect_emotion(user_message)
                if isinstance(emotion, dict):
                    _last_emotion = emotion.get("detected", "neutral")
            except Exception:
                pass
            try:
                extractions = extract_memories(user_message, full_text)
                save_extracted_memories(extractions, str(uuid.uuid4()))
            except Exception:
                pass

        loop.run_in_executor(_executor, _background_tasks)

        yield _sse("done", json.dumps({"text": full_text}))

    return StreamingResponse(
        _stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/api/profile")
async def get_profile():
    profiles = long_term.get_all_active_profiles()
    from jarvis.memory.decay import calculate_weight, get_decay_stage
    items = []
    for p in profiles:
        w = calculate_weight(p)
        items.append({
            "id": p["id"], "category": p["category"],
            "key": p["key"], "value": p["value"],
            "confidence": round(p["confidence"], 2),
            "weight": round(w, 2), "stage": get_decay_stage(w),
        })
    return {"profiles": items, "count": len(items)}


@app.delete("/api/profile/{key}")
async def delete_profile(key: str):
    profiles = long_term.get_all_active_profiles(min_weight=0)
    for p in profiles:
        if p["key"] == key:
            long_term.delete_profile(p["category"], key)
            return {"status": "ok", "key": key}
    return {"status": "not_found", "key": key}


@app.delete("/api/memory")
async def clear_memory():
    get_short_term().clear()
    return {"status": "ok"}


@app.get("/api/health")
async def health():
    return {"status": "ok"}


@app.get("/api/reminders/check")
async def check_reminders():
    """Check for due reminders. Polled by frontend."""
    from jarvis.tools import _reminders
    now = time.time()
    due = []
    for r in _reminders:
        if not r.get("fired") and r.get("fire_at") and r["fire_at"] <= now:
            r["fired"] = True
            due.append({"id": r["id"], "message": r["message"]})
    return {"reminders": due}


@app.get("/api/reminders")
async def list_reminders():
    from jarvis.tools import _reminders
    pending = [r for r in _reminders if not r.get("fired")]
    return {"reminders": pending, "count": len(pending)}


@app.delete("/api/reminders/{reminder_id}")
async def cancel_reminder(reminder_id: str):
    from jarvis.tools import _reminders
    for r in _reminders:
        if r["id"] == reminder_id:
            r["fired"] = True
            return {"status": "ok"}
    return {"status": "not_found"}


@app.post("/api/tts")
async def tts(req: ChatRequest):
    """Generate TTS audio using Edge neural voice. Returns MP3 bytes."""
    from jarvis.tts import generate_tts
    text = req.message.strip()
    if not text:
        from fastapi.responses import Response
        return Response(content=b"", media_type="audio/mpeg")
    try:
        audio = await generate_tts(text)
        from fastapi.responses import Response
        return Response(content=audio, media_type="audio/mpeg")
    except Exception as e:
        from fastapi.responses import JSONResponse
        return JSONResponse({"error": str(e)}, status_code=500)


@app.get("/pet", response_class=HTMLResponse)
async def pet():
    return (WEB_DIR / "pet.html").read_text(encoding="utf-8")


@app.get("/immersive", response_class=HTMLResponse)
async def immersive():
    return (WEB_DIR / "immersive.html").read_text(encoding="utf-8")


@app.get("/", response_class=HTMLResponse)
async def index():
    return (WEB_DIR / "index.html").read_text(encoding="utf-8")


if (WEB_DIR).exists():
    app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")
