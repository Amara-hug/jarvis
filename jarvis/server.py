"""
Jarvis FastAPI server — SSE streaming chat backend.
"""

import json
import re
import uuid
import time
import asyncio
import threading
import logging
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StrictBool

from jarvis import __version__, backup, proactive, usage, vision
from jarvis.config import RuntimeConfig, config
from jarvis.local_only import LocalOnly
from jarvis.memory.long_term import long_term
from jarvis.reminders import DAY, ReminderError, due_text, plan, repeat_label, when_text, workday_note
from jarvis.orchestrator import assistant_reply, route_intent
from jarvis.diagnostics import configure_logging, record_metric, runtime_checks

configure_logging()
logger = logging.getLogger(__name__)

WEB_DIR = Path(__file__).parent / "web"
_html_cache: dict[str, str] = {}
_llm_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="jarvis-llm")
_background_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="jarvis-bg")
# Serialize short history reads, commits and clears. Never queue them behind model calls.
_history_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="jarvis-history")
_request_lock = threading.Lock()
_active_requests: dict[tuple[str, str], threading.Event] = {}
_CHAT_IDLE_SECONDS = 60
_MEMORY_HINT_RE = re.compile(
    r"(记住|记得|我的名字|我叫|我是|我喜欢|我讨厌|我爱|别忘了|提醒我|生日|星座)", re.IGNORECASE
)


@dataclass
class _ConversationState:
    turns: int = 0
    emotion: str = "neutral"
    emotion_revision: int = 0
    window_start: int | None = None  # ID of the first message sent last time


_states: OrderedDict[str, _ConversationState] = OrderedDict()


def _begin_exchange(conversation_id, request_id):
    cached = long_term.get_completed_turn(conversation_id, request_id)
    # Reserve before streaming so edits and deletions win even if the
    # original response hasn't reached the background queue yet.
    return cached, long_term.reserve_profile_revision() if cached is None else None


def _analyze_turn(conversation_id, state, turn, user_message, full_text, revision):
    """At most one background model call per exchange, even on extraction turns."""
    from jarvis.persona import detect_emotion, extract_memories, save_extracted_memories

    every_n = config.MEMORY_EXTRACT_EVERY_N
    extract = bool(_MEMORY_HINT_RE.search(user_message)) or (
        every_n > 0 and turn % every_n == 0
    )
    try:
        with _request_lock:
            if _states.get(conversation_id) is not state:
                return
        result = (extract_memories(user_message, full_text) if extract
                  else detect_emotion(user_message))
        if not isinstance(result, dict):
            return
        with _request_lock:
            if _states.get(conversation_id) is not state:
                return
            if revision > state.emotion_revision:
                state.emotion_revision = revision
                state.emotion = result.get("detected", "neutral")
        if extract:
            save_extracted_memories(result, conversation_id, revision=revision)
    except Exception:
        logger.exception("Background conversation analysis failed")


def _prepare_chat(conversation_id, user_message, state, emotion):
    """Keep the beginning of the request the same as last time. See with_background."""
    from jarvis.persona import build_system_prompt, with_background
    from jarvis.memory.long_term import estimate_token_count

    prompt = build_system_prompt()
    budget = (config.MAX_CONTEXT_TOKENS - estimate_token_count(prompt)
              - estimate_token_count(user_message) - 64)
    history, related = long_term.get_conversation_context(
        conversation_id, user_message, start_id=state.window_start,
        recent_limit=config.SHORT_TERM_MAX_ROUNDS * 2,
        related_limit=config.SHORT_TERM_RETRIEVAL_K, token_budget=budget,
    )
    state.window_start = history[0]["id"] if history else None
    messages = [
        {"role": turn["role"], "content": turn["content"]}
        for turn in history if turn["role"] in ("user", "assistant")
    ]
    messages.append({"role": "user", "content": with_background(user_message, emotion, related)})
    return prompt, messages


def _load_html(name: str) -> str:
    """Serve HTML from an in-memory cache instead of disk on every request."""
    content = _html_cache.get(name)
    if content is None:
        content = (WEB_DIR / name).read_text(encoding="utf-8").replace("{{version}}", __version__)
        # A browser must not combine a new page with scripts it cached from an older version.
        content = re.sub(r'(="/static/[\w.-]+)"', rf'\1?v={__version__}"', content)
        _html_cache[name] = content
    return content


def _warm_runtime():
    """Prepare first-conversation dependencies without delaying server readiness."""
    try:
        from jarvis.llm import get_llm
        from jarvis.persona import build_system_prompt
        from jarvis import tools as _tools  # noqa: F401

        # Client construction imports the OpenAI stack and creates the HTTP
        # transport, but performs no network request.
        get_llm().client
        build_system_prompt()
    except Exception:
        # Missing API configuration should be reported by the actual request;
        # it must not prevent the local interface from starting.
        pass


@asynccontextmanager
async def lifespan(_app: FastAPI):
    loop = asyncio.get_running_loop()
    loop.run_in_executor(_background_executor, _warm_runtime)
    from jarvis.speech import local_speech_status, warm_local_speech
    from jarvis.speech import local_tts_status, warm_local_tts

    if local_speech_status()["available"]:
        loop.run_in_executor(_background_executor, warm_local_speech)
    if config.TTS_BACKEND != "edge" and local_tts_status()["available"]:
        loop.run_in_executor(_background_executor, warm_local_tts)
    backup.keep_current()
    yield


app = FastAPI(title="Jarvis", version=__version__, lifespan=lifespan)
app.add_middleware(LocalOnly)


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


def _run_reply(loop, queue, slots, cancel_event, task, **kwargs):
    """Bound both pending loop callbacks and queued chunks without dropping text."""
    def send(kind, payload):
        while not cancel_event.is_set():
            if slots.acquire(timeout=0.1):
                loop.call_soon_threadsafe(queue.put_nowait, (kind, payload))
                return

    try:
        if isinstance(task, vision.ScreenTask):
            stream = vision.screen_reply(task, cancel_event, kwargs["request_id"])
        elif task is not None:
            stream = assistant_reply(task, cancel_event, long_term, kwargs["conversation_id"])
        else:
            from jarvis.tools import available_tools
            from jarvis.llm import get_llm
            stream = get_llm().chat_with_tools(
                tools=available_tools(), cancel_event=cancel_event, **kwargs
            )
        chunks = []
        for chunk in stream:
            if isinstance(chunk, tuple):
                name, value = chunk
                kind = name.strip("_")
                send(kind, value)
                if kind in {"done", "cancelled", "error"}:
                    return
            else:
                chunks.append(chunk)
                send("text", chunk)
        send("done", "".join(chunks))
    except Exception as exc:
        if not cancel_event.is_set():
            from jarvis.llm import friendly_error
            send("error", friendly_error(exc))


def _idle_limit(kind, payload):
    # Keep the normal idle allowance after the user has made a decision.
    return _CHAT_IDLE_SECONDS + (payload["expires_in"] if kind == "approval" else 0)


@app.post("/api/chat")
async def chat(req: ChatRequest, http_request: Request):
    request_started = time.perf_counter()
    user_message = req.message.strip()
    request_id = (req.request_id or "").strip()[:80] or str(uuid.uuid4())
    conversation_id = req.conversation_id.strip()[:80] or "default"
    key = (conversation_id, request_id)
    cancel_event = threading.Event()

    async def _stream():
        if not user_message:
            yield _sse("done", json.dumps({"text": ""}))
            return

        loop = asyncio.get_running_loop()
        with _request_lock:
            previous = _active_requests.get(key)
            if previous:
                previous.set()
            _active_requests[key] = cancel_event
            state = _states.setdefault(conversation_id, _ConversationState())
            _states.move_to_end(conversation_id)
            if len(_states) > 64:
                _states.popitem(last=False)
            emotion = state.emotion

        outcome = "disconnected"
        try:
            cached, revision = await loop.run_in_executor(
                _history_executor, _begin_exchange, *key
            )
            if cancel_event.is_set():
                outcome = "cancelled"
                yield _sse("cancelled", json.dumps({"request_id": request_id}))
                return
            if cached is not None:
                yield _sse("meta", json.dumps({
                    "request_id": request_id, "cached": True,
                    "text_only": not cached["include_in_context"],
                }))
                cached = cached["content"]
                if cached and not cancel_event.is_set():
                    yield _sse("text", json.dumps({"text": cached}))
                if cancel_event.is_set():
                    outcome = "cancelled"
                    yield _sse("cancelled", json.dumps({"request_id": request_id}))
                    return
                outcome = "cached"
                yield _sse("done", json.dumps({"text": cached}))
                return

            task = vision.parse_screen(user_message) or route_intent(user_message)
            private = isinstance(task, vision.ScreenTask)
            yield _sse("meta", json.dumps({"request_id": request_id, "text_only": task is not None}))
            options = {"conversation_id": conversation_id, "request_id": request_id}
            if task is None:
                prompt, messages = await asyncio.to_thread(
                    _prepare_chat, conversation_id, user_message, state, emotion
                )
                options.update(system_prompt=prompt, messages=messages)
            queue = asyncio.Queue()
            slots = threading.BoundedSemaphore(192)
            if not cancel_event.is_set():
                loop.run_in_executor(
                    _llm_executor,
                    lambda: _run_reply(loop, queue, slots, cancel_event, task, **options),
                )
            deadline = time.monotonic() + _CHAT_IDLE_SECONDS
            first_text = True
            while not cancel_event.is_set():
                try:
                    kind, payload = await asyncio.wait_for(queue.get(), timeout=0.5)
                except asyncio.TimeoutError:
                    if await http_request.is_disconnected():
                        return
                    if time.monotonic() >= deadline:
                        cancel_event.set()
                        outcome = "timeout"
                        yield _sse("error", json.dumps({"message": "响应超时"}))
                        return
                    continue

                slots.release()
                if cancel_event.is_set() or kind == "cancelled":
                    break
                deadline = time.monotonic() + _idle_limit(kind, payload)
                if kind == "text":
                    if first_text:
                        record_metric("chat_first_text", request_started)
                        first_text = False
                    yield _sse("text", json.dumps({"text": payload}))
                elif kind == "private":
                    private = True
                    yield _sse("meta", json.dumps({"request_id": request_id, "text_only": True}))
                elif kind == "status":
                    yield _sse("status", json.dumps({"state": payload}))
                elif kind in {"approval", "round"}:
                    yield _sse(kind, json.dumps(payload, ensure_ascii=False))
                elif kind == "sources":
                    yield _sse(kind, json.dumps({"sources": payload}, ensure_ascii=False))
                elif kind == "error":
                    outcome = "failed"
                    yield _sse("error", json.dumps({"message": str(payload)}))
                    return
                elif kind == "done":
                    if private:
                        outcome = "completed"
                        yield _sse("done", json.dumps({"text": payload}))
                        return
                    # Check cancellation before queuing the commit. A subsequent
                    # clear is serialized behind it on the same history executor.
                    await loop.run_in_executor(
                        _history_executor, lambda: long_term.save_exchange(
                            *key, user_message, payload, include_in_context=task is None
                        )
                    )
                    if cancel_event.is_set():
                        break
                    if task is None:
                        with _request_lock:
                            state.turns += 1
                            turn = state.turns
                        loop.run_in_executor(
                            _background_executor, _analyze_turn, conversation_id,
                            state, turn, user_message, payload, revision,
                        )
                    outcome = "completed"
                    yield _sse("done", json.dumps({"text": payload}))
                    return

            outcome = "cancelled"
            yield _sse("cancelled", json.dumps({"request_id": request_id}))
        except Exception:
            outcome = "failed"
            logger.exception("Chat processing failed")
            yield _sse("error", json.dumps({"message": "对话处理失败，请查看日志"}))
        finally:
            cancel_event.set()
            with _request_lock:
                if _active_requests.get(key) is cancel_event:
                    _active_requests.pop(key, None)
            record_metric("chat", request_started, outcome in {"completed", "cached"}, outcome)
            logger.info("chat request_id=%s conversation_id=%s outcome=%s",
                        request_id, conversation_id, outcome)

    return StreamingResponse(
        _stream(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/chat/{request_id}/cancel")
async def cancel_chat(request_id: str, conversation_id: str | None = None):
    rid = request_id.strip()[:80]
    with _request_lock:
        if conversation_id is None:
            # Old clients only sent a request ID. Never cancel an ambiguous match.
            matches = [event for (_, r), event in _active_requests.items() if r == rid]
            if len(matches) > 1:
                return {"status": "ambiguous", "request_id": rid}
            cancel_event = matches[0] if matches else None
        else:
            cancel_event = _active_requests.get((conversation_id.strip()[:80] or "default", rid))
        if cancel_event is not None:
            cancel_event.set()
    return {"status": "cancelled" if cancel_event else "not_found", "request_id": rid}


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
    profiles = await asyncio.to_thread(long_term.get_all_active_profiles)
    from jarvis.memory.decay import get_decay_stage
    items = []
    for p in profiles:
        w = p["current_weight"]
        items.append({
            "id": p["id"], "category": p["category"],
            "key": p["key"], "value": p["value"],
            "confidence": round(p["confidence"], 2),
            "weight": round(w, 2), "stage": get_decay_stage(w),
        })
    return {"profiles": items, "count": len(items)}


@app.delete("/api/profile/by-id/{profile_id}")
async def forget_profile_by_id(profile_id: str):
    status = await asyncio.to_thread(long_term.forget_profile, profile_id=profile_id)
    return JSONResponse({"status": status, "id": profile_id},
                        status_code=200 if status == "ok" else 404)


@app.delete("/api/profile/{key}")
async def delete_profile(key: str):
    status = await asyncio.to_thread(long_term.forget_profile, key=key)
    if status == "ambiguous":
        return JSONResponse({"status": status, "key": key}, status_code=409)
    return {"status": status, "key": key}


@app.delete("/api/memory")
async def clear_memory(conversation_id: str = "default"):
    conversation_id = conversation_id.strip()[:80] or "default"
    with _request_lock:
        for (cid, _), event in _active_requests.items():
            if cid == conversation_id:
                event.set()
        _states.pop(conversation_id, None)
    await asyncio.get_running_loop().run_in_executor(
        _history_executor, long_term.clear_conversation, conversation_id
    )
    return {"status": "ok", "conversation_id": conversation_id}


@app.get("/api/conversations/{conversation_id}")
async def get_conversation(conversation_id: str, limit: int = 80):
    conversation_id = conversation_id.strip()[:80] or "default"
    turns = await asyncio.to_thread(
        long_term.get_recent_conversation, conversation_id, min(max(limit, 1), 200)
    )
    return {"conversation_id": conversation_id, "turns": turns, "count": len(turns)}


@app.get("/api/health")
async def health():
    # This endpoint gates the first desktop paint, so keep it allocation-light.
    return {"status": "ok", "version": __version__,
            "api_configured": bool(config.DEEPSEEK_API_KEY)}


@app.get("/api/system")
async def system_status():
    """Measured values for the status panel instead of decoration."""
    from jarvis.system_info import usage
    from jarvis.tts import voice_engine

    return {**await asyncio.to_thread(usage), "voice": await asyncio.to_thread(voice_engine),
            "model": config.CORE_MODEL if config.DEEPSEEK_API_KEY else ""}


@app.get("/api/usage")
async def model_usage():
    return await asyncio.to_thread(usage.summary)


@app.get("/api/diagnostics")
async def diagnostics():
    return await asyncio.to_thread(runtime_checks)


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
                if isinstance(control, dict) and control.get("type") == "finish":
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


_vision_slots = asyncio.Semaphore(2)


@app.post("/api/vision/{action}")
async def vision_request(action: Literal["inspect", "ask"], request: Request):
    """Bound the body before parsing. Never put image data in validation errors."""
    headers = {"Cache-Control": "no-store"}
    if request.headers.get("x-jarvis-vision") != "1":
        return JSONResponse({"message": "请从视觉面板操作。"}, status_code=403, headers=headers)
    limit = vision.MAX_BYTES if action == "inspect" else 12 * 1024 * 1024
    data = bytearray()
    async for part in request.stream():
        if len(data) + len(part) > limit:
            return JSONResponse({"message": "图片过大，请裁剪后重试。"}, status_code=413, headers=headers)
        data.extend(part)
    try:
        async with _vision_slots:
            if action == "inspect":
                result = await asyncio.to_thread(vision.inspect_image, bytes(data))
            else:
                try:
                    body = json.loads(data)
                except (ValueError, RecursionError):
                    raise vision.VisionError("无效的视觉请求。") from None
                if not isinstance(body, dict) or body.get("confirmed") is not True:
                    return JSONResponse({"message": "请先确认发送。"}, status_code=403, headers=headers)
                if body.get("image") and body.get("host") != vision.vision_host():
                    raise vision.VisionError("视觉服务地址已变更，请重新选择图片并确认。")
                answer = await asyncio.to_thread(
                    vision.ask, body.get("question"), text=body.get("text", ""), image=body.get("image", "")
                )
                result = {"answer": answer}
        return JSONResponse(result, headers=headers)
    except vision.VisionError as exc:
        return JSONResponse({"message": str(exc)}, status_code=400, headers=headers)


class ProactiveSettings(BaseModel):
    daily_enabled: StrictBool | None = None
    summary_time: str | None = Field(default=None, pattern=r"^(?:0[89]|1[0-9]|2[01]):[0-5][0-9]$")
    habits_enabled: StrictBool | None = None


class HabitDecision(BaseModel):
    status: Literal["confirmed", "dismissed"]


@app.get("/api/proactive")
async def proactive_settings():
    return await asyncio.to_thread(proactive.preferences, long_term)


@app.patch("/api/proactive")
async def update_proactive(settings: ProactiveSettings):
    return await asyncio.to_thread(
        proactive.preferences, long_term, settings.model_dump(exclude_none=True)
    )


@app.post("/api/proactive/habits/{rule_id}")
async def decide_habit(rule_id: str, decision: HabitDecision):
    if not await asyncio.to_thread(proactive.decide, long_term, rule_id, decision.status):
        return JSONResponse({"message": "这条建议已失效，请刷新。"}, status_code=404)
    return await proactive_settings()


@app.post("/api/proactive/check")
async def check_proactive():
    return {"notices": await asyncio.to_thread(proactive.poll, long_term)}


class NewReminder(BaseModel):
    message: str = Field(min_length=1, max_length=500)
    at: str = Field(default="", max_length=32)
    # Used by "remind me again" on a notice, where no exact time is needed.
    delay_minutes: int | None = Field(default=None, ge=1, le=24 * 60)
    repeat: Literal["", "daily", "weekdays", "weekly", "monthly"] = ""


class ReminderPoll(BaseModel):
    visible: bool = True


class ReminderDesk:
    """Hands each due reminder to one place where the user can see it."""

    SILENT_SECONDS = 40  # Visible pages ask every 15 seconds.

    def __init__(self):
        self.last_visible_poll = time.monotonic()
        # Set by the desktop app, which can show system notifications.
        self.on_due = None

    def _unattended(self) -> bool:
        return time.monotonic() - self.last_visible_poll > self.SILENT_SECONDS

    def _take(self, visible: bool) -> list[dict]:
        now = time.time()
        due = [{**row, "text": due_text(row, now)} for row in long_term.get_due_reminders(now)]
        if due and self.on_due:
            try:
                self.on_due(due, visible)
            except Exception:
                logger.exception("Desktop reminder notification failed")
        return due

    def for_page(self, visible: bool) -> list[dict]:
        if visible:
            self.last_visible_poll = time.monotonic()
            return self._take(True)
        # A browser tab in the background is the last resort of the web version.
        return self._take(False) if self.on_due is None and self._unattended() else []

    def for_desktop(self) -> list[dict]:
        return self._take(False) if self._unattended() else []


reminder_desk = ReminderDesk()


def _reminder_view(row: dict, now: float) -> dict:
    return {**row, "when": when_text(row["fire_at"], now),
            "repeat_label": repeat_label(row["repeat"], row["fire_at"])}


@app.post("/api/reminders/check")
async def check_reminders(poll: ReminderPoll | None = None):
    """Claim due reminders. Each one is delivered once, to the first visible page that asks."""
    visible = poll.visible if poll else True
    return {"reminders": await asyncio.to_thread(reminder_desk.for_page, visible)}


@app.get("/api/reminders")
async def list_reminders():
    def read():
        now = time.time()
        return ([_reminder_view(row, now) for row in long_term.list_reminders("pending")],
                [_reminder_view(row, now) for row in long_term.recent_reminders(now - 7 * DAY)])

    pending, recent = await asyncio.to_thread(read)
    return {"reminders": pending, "recent": recent, "count": len(pending)}


@app.post("/api/reminders")
async def add_reminder(reminder: NewReminder):
    message = " ".join(reminder.message.split())
    if not message:
        return JSONResponse({"message": "请填写提醒内容。"}, status_code=400)
    now = time.time()
    if reminder.delay_minutes:
        fire_at, repeat = now + reminder.delay_minutes * 60, ""
    else:
        try:
            fire_at, repeat = plan(reminder.at, reminder.repeat, now)
        except ReminderError as exc:
            return JSONResponse({"message": str(exc)}, status_code=400)
    reminder_id = await asyncio.to_thread(long_term.create_reminder, message, fire_at, repeat)
    saved = {"id": reminder_id, "message": message, "fire_at": fire_at, "repeat": repeat}
    return {**_reminder_view(saved, now), "note": workday_note(now, fire_at) if repeat == "weekdays" else ""}


@app.delete("/api/reminders/{reminder_id}")
async def cancel_reminder(reminder_id: str):
    if not await asyncio.to_thread(long_term.cancel_reminder, reminder_id):
        return JSONResponse({"status": "not_found", "message": "这条提醒已触发或已取消。"},
                            status_code=404)
    return {"status": "ok"}


@app.post("/api/tts")
async def tts(req: ChatRequest):
    """Generate TTS audio. Returns WAV (local Sherpa-ONNX) or MP3 (Edge)."""
    from jarvis.tts import synthesize_tts
    text = req.message.strip()
    if not text:
        from fastapi.responses import Response
        return Response(content=b"", media_type="audio/mpeg")
    started_at = time.perf_counter()
    try:
        audio, backend = await synthesize_tts(text)
        if backend == "sherpa-onnx":
            media_type = "audio/wav"
            voice_label = "sherpa-onnx-vits-melo"
        else:
            media_type = "audio/mpeg"
            voice_label = config.TTS_VOICE
        from fastapi.responses import Response
        response = Response(
            content=audio,
            media_type=media_type,
            headers={
                "Cache-Control": "no-store",
                "X-Jarvis-Voice": voice_label,
                "X-Jarvis-TTS-Backend": backend,
            },
        )
        record_metric("tts", started_at, True)
        return response
    except Exception as e:
        record_metric("tts", started_at, False, str(e))
        logger.warning("TTS failed: %s", e)
        return JSONResponse({"error": str(e)}, status_code=500)


@app.get("/api/tts/status")
async def tts_status():
    """Report local TTS engine availability."""
    from jarvis.speech import local_tts_engine, local_tts_status

    status = local_tts_status()
    status["loaded"] = local_tts_engine.loaded
    if local_tts_engine.load_error:
        status["load_error"] = local_tts_engine.load_error
    return status


@app.get("/pet", response_class=HTMLResponse)
async def pet():
    return _load_html("pet.html")


@app.get("/immersive", response_class=HTMLResponse)
async def immersive():
    return _load_html("immersive.html")


@app.get("/", response_class=HTMLResponse)
async def index():
    return _load_html("index.html")


class _PageFiles(StaticFiles):
    """Ask the browser to check for changes, so edits show up on the next load."""

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


if (WEB_DIR).exists():
    app.mount("/static", _PageFiles(directory=str(WEB_DIR)), name="static")
