"""
Jarvis FastAPI server — SSE streaming chat backend.
"""

import json
import uuid
import time
import asyncio
import threading
import logging
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from jarvis.config import RuntimeConfig, config
from jarvis.memory.long_term import long_term
from jarvis.diagnostics import configure_logging, record_metric, runtime_checks

configure_logging()
logger = logging.getLogger(__name__)

# Cache last detected emotion for next-turn system prompt
_last_emotion = "neutral"

app = FastAPI(title="Jarvis", version="1.0")
WEB_DIR = Path(__file__).parent / "web"
_llm_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="jarvis-llm")
_background_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="jarvis-bg")
_request_lock = threading.Lock()
_active_requests: dict[str, threading.Event] = {}
_completed_requests: OrderedDict[str, str] = OrderedDict()


def _warm_runtime():
    """Prepare first-conversation dependencies without delaying server readiness."""
    try:
        from jarvis.llm import get_llm
        from jarvis.persona import build_system_prompt
        from jarvis import tools as _tools  # noqa: F401

        # Client construction imports the OpenAI stack and creates the HTTP
        # transport, but performs no network request.
        get_llm().client
        build_system_prompt(_last_emotion)
    except Exception:
        # Missing API configuration should be reported by the actual request;
        # it must not prevent the local interface from starting.
        pass


@app.on_event("startup")
async def warm_runtime_on_startup():
    asyncio.get_running_loop().run_in_executor(_background_executor, _warm_runtime)
    from jarvis.speech import local_speech_status, warm_local_speech

    if local_speech_status()["available"]:
        asyncio.get_running_loop().run_in_executor(
            _background_executor, warm_local_speech
        )


class ChatRequest(BaseModel):
    message: str
    request_id: str | None = None
    conversation_id: str = "default"


class SettingsUpdate(BaseModel):
    voice_enabled: bool | None = None
    render_quality: str | None = None
    animations_enabled: bool | None = None


class ApprovalDecision(BaseModel):
    approved: bool


def _sse(event: str, data: str) -> str:
    return f"event: {event}\ndata: {data}\n\n"


@app.post("/api/chat")
async def chat(req: ChatRequest, http_request: Request):
    request_started = time.perf_counter()
    user_message = req.message.strip()
    if not user_message:
        async def _empty():
            yield _sse("done", json.dumps({"text": ""}))
        return StreamingResponse(_empty(), media_type="text/event-stream",
            headers={"Cache-Control": "no-cache"})

    request_id = (req.request_id or str(uuid.uuid4())).strip()[:80]
    conversation_id = (req.conversation_id or "default").strip()[:80] or "default"
    persisted_response = long_term.get_completed_response(conversation_id, request_id)
    with _request_lock:
        cached_response = _completed_requests.get(request_id)
        if cached_response is None and persisted_response is not None:
            cached_response = persisted_response
            _completed_requests[request_id] = persisted_response
        if cached_response is not None:
            _completed_requests.move_to_end(request_id)
            while len(_completed_requests) > 64:
                _completed_requests.popitem(last=False)
            cancel_event = None
        else:
            previous_request = _active_requests.get(request_id)
            if previous_request:
                previous_request.set()
            cancel_event = threading.Event()
            _active_requests[request_id] = cancel_event

    if cached_response is not None:
        async def _replay():
            yield _sse("meta", json.dumps({"request_id": request_id, "cached": True}))
            if cached_response:
                yield _sse("text", json.dumps({"text": cached_response}))
            yield _sse("done", json.dumps({"text": cached_response}))
        return StreamingResponse(
            _replay(), media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    async def _stream():
        global _last_emotion
        from jarvis.persona import build_system_prompt
        loop = asyncio.get_running_loop()
        yield _sse("meta", json.dumps({"request_id": request_id}))

        # 1. 用上次缓存的情绪构建系统提示词（省掉一次 LLM 调用）
        system_prompt = await loop.run_in_executor(
            _background_executor, build_system_prompt, _last_emotion
        )

        # 3. LLM 流式生成 (放在 executor 中, 用队列桥接)
        q: asyncio.Queue = asyncio.Queue(maxsize=192)

        # 最近对话 + 与当前问题相关的旧对话，并按 token 预算截断。
        history = await loop.run_in_executor(
            _background_executor,
            lambda: long_term.get_conversation_context(
                conversation_id=conversation_id,
                query=user_message,
                recent_limit=min(config.SHORT_TERM_MAX_ROUNDS * 2, 48),
                semantic_limit=config.SHORT_TERM_RETRIEVAL_K,
                token_budget=max(1000, config.MAX_CONTEXT_TOKENS - 900),
            ),
        )
        history_messages = [
            {"role": turn["role"], "content": turn["content"]}
            for turn in history if turn["role"] in ("user", "assistant")
        ]
        history_messages.append({"role": "user", "content": user_message})

        def _llm_runner():
            from jarvis.tools import TOOLS
            from jarvis.llm import get_llm
            llm = get_llm()
            full = ""
            terminal_sent = False

            def enqueue(kind, value):
                def put():
                    try:
                        q.put_nowait((kind, value))
                    except asyncio.QueueFull:
                        if kind in ("done", "error", "cancelled"):
                            try:
                                q.get_nowait()
                                q.put_nowait((kind, value))
                            except (asyncio.QueueEmpty, asyncio.QueueFull):
                                pass
                loop.call_soon_threadsafe(put)

            try:
                for chunk in llm.chat_with_tools(
                    system_prompt=system_prompt,
                    messages=history_messages,
                    tools=TOOLS,
                    cancel_event=cancel_event,
                    request_id=request_id,
                ):
                    if isinstance(chunk, tuple) and chunk[0] == "__done__":
                        full = chunk[1]
                        break
                    if isinstance(chunk, tuple) and chunk[0] == "__cancelled__":
                        terminal_sent = True
                        enqueue("cancelled", chunk[1])
                        return
                    if isinstance(chunk, tuple) and chunk[0] == "__status__":
                        enqueue("status", chunk[1])
                        continue
                    if isinstance(chunk, tuple) and chunk[0] == "__approval__":
                        enqueue("approval", chunk[1])
                        continue
                    full += chunk
                    enqueue("text", chunk)
            except Exception as e:
                terminal_sent = True
                enqueue("error", str(e))
            if not terminal_sent:
                enqueue("done", full)

        # 启动 LLM 线程
        loop.run_in_executor(_llm_executor, _llm_runner)

        # 从队列中消费
        full_text = ""
        error_msg = None
        was_cancelled = False
        last_activity = time.monotonic()
        while True:
            try:
                msg_type, payload = await asyncio.wait_for(q.get(), timeout=0.75)
            except asyncio.TimeoutError:
                if cancel_event.is_set() or await http_request.is_disconnected():
                    cancel_event.set()
                    was_cancelled = True
                    break
                if time.monotonic() - last_activity > 60:
                    cancel_event.set()
                    error_msg = "响应超时"
                    break
                continue

            last_activity = time.monotonic()

            if msg_type == "text":
                full_text += str(payload)
                yield _sse("text", json.dumps({"text": str(payload)}))
            elif msg_type == "status":
                yield _sse("status", json.dumps({"state": str(payload)}))
            elif msg_type == "approval":
                yield _sse("approval", json.dumps(payload, ensure_ascii=False))
            elif msg_type == "done":
                full_text = str(payload)
                break
            elif msg_type == "error":
                error_msg = str(payload)
                break
            elif msg_type == "cancelled":
                was_cancelled = True
                break

        if was_cancelled:
            yield _sse("cancelled", json.dumps({"request_id": request_id}))
            return
        if error_msg:
            yield _sse("error", json.dumps({"message": error_msg}))
            return

        # 4. 原子持久化完整问答；取消/失败的半轮不会污染上下文。
        await loop.run_in_executor(
            _background_executor,
            long_term.save_exchange,
            conversation_id,
            request_id,
            user_message,
            full_text,
        )
        with _request_lock:
            _completed_requests[request_id] = full_text
            _completed_requests.move_to_end(request_id)
            while len(_completed_requests) > 64:
                _completed_requests.popitem(last=False)

        # 5. 后台: 情绪检测 + 记忆提取 (不阻塞响应)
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
                save_extracted_memories(extractions, conversation_id)
            except Exception:
                pass

        loop.run_in_executor(_background_executor, _background_tasks)

        yield _sse("done", json.dumps({"text": full_text}))

    async def _managed_stream():
        outcome = "completed"
        try:
            async for item in _stream():
                yield item
        except Exception:
            outcome = "failed"
            raise
        finally:
            with _request_lock:
                if _active_requests.get(request_id) is cancel_event:
                    _active_requests.pop(request_id, None)
            if await http_request.is_disconnected():
                cancel_event.set()
                outcome = "disconnected"
            record_metric("chat", request_started, outcome == "completed", outcome)
            logger.info("chat request_id=%s conversation_id=%s outcome=%s",
                        request_id, conversation_id, outcome)

    return StreamingResponse(
        _managed_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/chat/{request_id}/cancel")
async def cancel_chat(request_id: str):
    with _request_lock:
        cancel_event = _active_requests.get(request_id[:80])
    if not cancel_event:
        return {"status": "not_found", "request_id": request_id}
    cancel_event.set()
    return {"status": "cancelled", "request_id": request_id}


@app.post("/api/approvals/{approval_id}")
async def decide_approval(approval_id: str, decision: ApprovalDecision):
    from jarvis.tools import resolve_tool_approval

    if not resolve_tool_approval(approval_id, decision.approved):
        return {"status": "not_found", "approval_id": approval_id}
    return {
        "status": "approved" if decision.approved else "denied",
        "approval_id": approval_id,
    }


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
async def clear_memory(conversation_id: str = "desktop"):
    long_term.clear_conversation(conversation_id[:80] or "desktop")
    return {"status": "ok", "conversation_id": conversation_id}


@app.get("/api/conversations/{conversation_id}")
async def get_conversation(conversation_id: str, limit: int = 80):
    turns = long_term.get_recent_conversation(
        conversation_id[:80] or "default", min(max(limit, 1), 200)
    )
    return {"conversation_id": conversation_id, "turns": turns, "count": len(turns)}


@app.get("/api/health")
async def health():
    # This endpoint gates the first desktop paint, so keep it allocation-light.
    return {"status": "ok", "api_configured": bool(config.DEEPSEEK_API_KEY)}


@app.get("/api/diagnostics")
async def diagnostics():
    return runtime_checks()


@app.get("/api/speech/status")
async def speech_status():
    from jarvis.speech import local_speech_engine, local_speech_status

    status = local_speech_status()
    status["loaded"] = local_speech_engine.loaded
    if local_speech_engine.load_error:
        status["load_error"] = local_speech_engine.load_error
    return status


@app.websocket("/api/speech/ws")
async def speech_websocket(websocket: WebSocket):
    """Decode 16 kHz float32 microphone frames with the local speech engine."""
    from jarvis.speech import local_speech_engine

    mode = websocket.query_params.get("mode", "command")
    await websocket.accept()
    if mode not in {"wake", "command"}:
        await websocket.send_json({"type": "error", "message": "invalid mode"})
        await websocket.close(code=1008)
        return

    try:
        session = await asyncio.to_thread(local_speech_engine.create_session, mode)
        await websocket.send_json({"type": "ready", "mode": mode})

        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                break

            events = []
            audio = message.get("bytes")
            if audio is not None:
                if len(audio) > 1024 * 1024:
                    await websocket.send_json({
                        "type": "error", "message": "audio frame too large"
                    })
                    await websocket.close(code=1009)
                    return
                events = await asyncio.to_thread(session.accept_audio, audio)
            elif message.get("text"):
                try:
                    control = json.loads(message["text"])
                except json.JSONDecodeError:
                    control = {}
                if control.get("type") == "finish":
                    events = await asyncio.to_thread(session.finish)

            should_close = False
            for event in events:
                await websocket.send_json(event)
                if event.get("type") in {"wake", "final"}:
                    should_close = True
            if should_close:
                await websocket.close(code=1000)
                return
    except WebSocketDisconnect:
        return
    except Exception as exc:
        logger.warning("Local speech websocket failed (%s): %s", mode, exc)
        try:
            await websocket.send_json({"type": "error", "message": str(exc)})
            await websocket.close(code=1011)
        except Exception:
            pass


@app.get("/api/settings")
async def get_settings():
    return {
        "voice_enabled": bool(RuntimeConfig.get("voice_enabled", True)),
        "render_quality": RuntimeConfig.get("render_quality", "auto"),
        "animations_enabled": bool(RuntimeConfig.get("animations_enabled", True)),
        "tts_voice": config.TTS_VOICE,
        "tts_rate": config.TTS_RATE,
    }


@app.patch("/api/settings")
async def update_settings(settings: SettingsUpdate):
    updates = settings.model_dump(exclude_none=True)
    if "render_quality" in updates and updates["render_quality"] not in {
        "auto", "high", "balanced", "low"
    }:
        return {"status": "error", "message": "无效的渲染质量"}
    for key, value in updates.items():
        RuntimeConfig.set(key, value)
    return {"status": "ok", **(await get_settings())}


@app.get("/api/reminders/check")
async def check_reminders():
    """Check for due reminders. Polled by frontend."""
    due = long_term.get_due_reminders(time.time())
    return {"reminders": due}


@app.get("/api/reminders")
async def list_reminders():
    pending = long_term.list_reminders("pending")
    return {"reminders": pending, "count": len(pending)}


@app.delete("/api/reminders/{reminder_id}")
async def cancel_reminder(reminder_id: str):
    if long_term.cancel_reminder(reminder_id):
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
    started_at = time.perf_counter()
    try:
        audio = await generate_tts(text)
        from fastapi.responses import Response
        from jarvis.config import config
        response = Response(
            content=audio,
            media_type="audio/mpeg",
            headers={
                "Cache-Control": "no-store",
                "X-Jarvis-Voice": config.TTS_VOICE,
            },
        )
        record_metric("tts", started_at, True)
        return response
    except Exception as e:
        record_metric("tts", started_at, False, str(e))
        logger.warning("TTS failed: %s", e)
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
