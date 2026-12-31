"""Keep the desktop server private to the pages it serves itself.

It has no login because it only listens on 127.0.0.1. A website open in the same
browser could still send requests there, or point its own domain at this address.
"""

from urllib.parse import urlsplit

from fastapi.responses import JSONResponse

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
_HEADERS = [
    (b"x-frame-options", b"DENY"),
    (b"content-security-policy", b"frame-ancestors 'none'"),
    (b"x-content-type-options", b"nosniff"),
]


def _trusted(path: str, headers: dict[bytes, bytes]) -> bool:
    host = headers.get(b"host", b"").decode("latin-1")
    try:
        if urlsplit("//" + host).hostname not in LOCAL_HOSTS:
            return False
    except ValueError:
        return False
    # Programs on this computer send no Origin. Browsers do, and pages cannot fake it.
    origin = headers.get(b"origin")
    if origin is not None and origin.decode("latin-1") != f"http://{host}":
        return False
    # Images and links from other sites carry no Origin, but name their source here.
    source = headers.get(b"sec-fetch-site", b"same-origin")
    return not path.startswith("/api/") or source in {b"same-origin", b"none"}


class LocalOnly:
    """Plain ASGI, so it also covers WebSockets and never buffers a streamed reply."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return
        if not _trusted(scope["path"], dict(scope["headers"])):
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            else:
                response = JSONResponse({"message": "只接受本机 Jarvis 页面的请求。"}, status_code=403)
                await response(scope, receive, send)
            return

        async def send_guarded(message):
            if message["type"] == "http.response.start":
                message = {**message, "headers": [*message.get("headers", ()), *_HEADERS]}
            await send(message)

        await self.app(scope, receive, send_guarded)
