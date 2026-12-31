"""Separate, opt-in mobile origin. Never mount the desktop app here."""

import ipaddress
import json
import secrets
import threading
from pathlib import Path
from time import monotonic
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from jarvis.agenda import AgendaTask
from jarvis.config import config
from jarvis.knowledge import KnowledgeTask
from jarvis.llm import get_llm
from jarvis.memory.long_term import long_term
from jarvis.orchestrator import HELP, assistant_reply

WEB = Path(__file__).parent / "mobile_web"
ASSETS = {
    "index.html": "text/html", "mobile.css": "text/css", "mobile.js": "text/javascript",
    "sw.js": "text/javascript", "manifest.webmanifest": "application/manifest+json",
    "icon-192.png": "image/png", "icon-512.png": "image/png",
}
PRIVATE = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
SESSION_SECONDS = 12 * 3600


def mobile_origin(host, port, cert, key):
    try:
        address = ipaddress.IPv4Address(host)
    except ValueError:
        raise ValueError("请指定本机的局域网 IPv4 地址。") from None
    if host != "127.0.0.1" and not any(address in network for network in PRIVATE):
        raise ValueError("移动端只支持 127.0.0.1 或私有局域网地址。")
    if bool(cert) != bool(key) or (host != "127.0.0.1" and not (cert and key)):
        raise ValueError("局域网访问需要同时指定 --cert 和 --key。")
    if not 1 <= port <= 65535 or port == config.PORT:
        raise ValueError(f"请使用 1 到 65535 内的端口，保留桌面端口 {config.PORT}。")
    scheme = "https" if cert else "http"
    suffix = "" if port == (443 if cert else 80) else f":{port}"
    return f"{scheme}://{host}{suffix}"


class Pairing:
    """Mutated only on the single Uvicorn event loop, without intervening awaits."""

    def __init__(self):
        self.code = self.token = ""
        self.code_until = self.session_until = self.retry_at = 0
        self.failures = 0

    def start(self):
        now = monotonic()
        if now < self.retry_at:
            return False
        if not self.code or now >= self.code_until:
            self.code = f"{secrets.randbelow(100_000_000):08d}"
            self.code_until = now + 300
            self.failures = 0
            print(f"  手机配对码 {self.code}（5 分钟内有效，仅限自己的设备）", flush=True)
        return True

    def redeem(self, code):
        if not self.code or monotonic() >= self.code_until:
            return None
        if not secrets.compare_digest(self.code, code):
            self.failures += 1
            if self.failures >= 5:
                self.code = ""
                self.retry_at = monotonic() + 60
            return None
        self.code = ""
        self.token = secrets.token_urlsafe(32)
        self.session_until = monotonic() + SESSION_SECONDS
        return self.token

    def valid(self, token):
        return bool(self.token and monotonic() < self.session_until and token.isascii()
                    and secrets.compare_digest(self.token, token))


class Pin(BaseModel):
    code: str = Field(pattern=r"^[0-9]{8}$")


class Query(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    mode: Literal["agenda", "brief", "search", "ask"]
    period: Literal["today", "tomorrow", "week", "nextweek"] = "today"
    text: str = Field(default="", max_length=512)


def _event(name, value):
    return f"event: {name}\ndata: {json.dumps(value, ensure_ascii=False)}\n\n"


def answer(query, cancel):
    if query.mode == "ask":
        prompt = ("你是 Jarvis 手机助手，请简洁回答本次问题。你无法读取日程、文件或操作电脑，"
                  "不要声称已执行任何操作。")
        stream = get_llm().chat(prompt, [{"role": "user", "content": query.text}],
                                cancel_event=cancel)
    else:
        # Construct typed read-only tasks. User text is never parsed as a command.
        if query.mode == "search":
            task = KnowledgeTask("search", query.text)
        else:
            task = AgendaTask(query.period, "" if query.mode == "brief" else None)
        stream = assistant_reply(task, cancel, long_term)
    for part in stream:
        if isinstance(part, str):
            # The desktop help advertises slash commands unavailable on mobile.
            if query.mode != "ask" and part.endswith(HELP):
                part = part.removesuffix(HELP) + "请在电脑上的 knowledge 文件夹添加 Markdown 或 TXT 文件。"
            yield _event("text", part)
        elif part[0] == "__done__":
            yield _event("done", "")
            return


def create_mobile_app(origin: str) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    pairing = Pairing()
    secure = origin.startswith("https://")
    cookie = "__Host-jarvis-mobile" if secure else "jarvis-mobile-local"
    busy = threading.BoundedSemaphore(2)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        headers = request.headers
        if f"{request.url.scheme}://{headers.get('host')}" != origin:
            return JSONResponse({}, 403)
        if request.url.path.startswith("/api/"):
            if (headers.get("x-jarvis-mobile") != "1"
                    or headers.get("origin", origin) != origin
                    or headers.get("sec-fetch-site", "same-origin") != "same-origin"):
                return JSONResponse({}, 403)
            if request.url.path not in {"/api/start", "/api/pair"} and not pairing.valid(
                    request.cookies.get(cookie, "")):
                return JSONResponse({}, 401, headers={"Cache-Control": "no-store"})
            if request.method == "POST":
                length = headers.get("content-length", "")
                if not length.isascii() or not length.isdigit() or len(length) > 4 or int(length) > 8192:
                    return JSONResponse({}, 413)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
            "form-action 'none'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.post("/api/start")
    async def start():
        return JSONResponse({}, 200 if pairing.start() else 429)

    @app.post("/api/pair")
    async def pair(pin: Pin):
        token = pairing.redeem(pin.code)
        if token is None:
            return JSONResponse({}, 403)
        response = JSONResponse({})
        response.set_cookie(cookie, token, max_age=SESSION_SECONDS, secure=secure,
                            httponly=True, samesite="strict")
        return response

    @app.get("/api/session")
    async def session():
        return {"ask": bool(config.DEEPSEEK_API_KEY)}

    @app.post("/api/logout")
    async def logout(request: Request):
        if not pairing.valid(request.cookies.get(cookie, "")):
            return JSONResponse({}, 401)
        pairing.token = ""
        response = JSONResponse({})
        response.delete_cookie(cookie, secure=secure, httponly=True, samesite="strict")
        return response

    @app.post("/api/query")
    async def query(data: Query, request: Request):
        if data.mode in ("search", "ask") and not data.text:
            return JSONResponse({}, 422)
        if data.mode == "ask" and not config.DEEPSEEK_API_KEY:
            return JSONResponse({}, 503)
        token = request.cookies.get(cookie, "")
        cancel = threading.Event()

        def stream():
            # A slow upload can outlive the session checked by middleware.
            if not pairing.valid(token):
                yield _event("error", "配对已失效，请重新连接。")
                return
            if not busy.acquire(blocking=False):
                yield _event("error", "电脑正在处理其他请求，请稍后重试。")
                return
            try:
                for chunk in answer(data, cancel):
                    if not pairing.valid(token):
                        yield _event("error", "配对已失效，请重新连接。")
                        return
                    yield chunk
            except Exception:
                yield _event("error", "请求中断，请检查电脑上的服务后再试。")
            finally:
                cancel.set()
                busy.release()

        return StreamingResponse(stream(), media_type="text/event-stream")

    @app.get("/")
    async def index():
        return FileResponse(WEB / "index.html", media_type="text/html")

    @app.get("/{asset}")
    async def static_file(asset: str):
        if asset == "chat-client.js":
            return FileResponse(WEB.parent / "web" / asset, media_type="text/javascript")
        if asset not in ASSETS:
            return JSONResponse({}, 404)
        return FileResponse(WEB / asset, media_type=ASSETS[asset])

    return app
