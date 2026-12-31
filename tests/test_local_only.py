import unittest

import httpx
from starlette.testclient import TestClient
from starlette.websockets import WebSocket, WebSocketDisconnect

from jarvis.local_only import LocalOnly

HOME = "http://127.0.0.1:8800"


async def echo(scope, receive, send):
    if scope["type"] == "websocket":
        socket = WebSocket(scope, receive, send)
        await socket.accept()
        await socket.send_text("ok")
        await socket.close()
        return
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"ok"})


class LocalOnlyTests(unittest.IsolatedAsyncioTestCase):
    async def status(self, path, method="GET", base=HOME, **headers):
        transport = httpx.ASGITransport(app=LocalOnly(echo))
        async with httpx.AsyncClient(transport=transport, base_url=base) as client:
            response = await client.request(
                method, path, headers={k.replace("_", "-"): v for k, v in headers.items()})
        self.last = response
        return response.status_code

    async def test_own_pages_and_local_programs_are_served(self):
        self.assertEqual(await self.status("/"), 200)
        self.assertEqual(self.last.headers["x-frame-options"], "DENY")
        self.assertEqual(await self.status("/api/chat", "POST"), 200)
        self.assertEqual(await self.status("/api/chat", "POST", origin=HOME, sec_fetch_site="same-origin"), 200)
        local = "http://localhost:8800"
        self.assertEqual(await self.status("/api/chat", "POST", local, origin=local), 200)
        self.assertEqual(await self.status("/api/health", base="http://[::1]:8800"), 200)
        # Following a link or bookmark to the start page is fine.
        self.assertEqual(await self.status("/", sec_fetch_site="cross-site"), 200)

    async def test_other_websites_cannot_send_commands_or_read_data(self):
        for origin in ("https://evil.invalid", "null", "http://127.0.0.1:3000", "http://localhost:8800"):
            self.assertEqual(await self.status("/api/chat", "POST", origin=origin), 403, origin)
        # An image or script tag sends no Origin.
        for site in ("cross-site", "same-site"):
            self.assertEqual(await self.status("/api/profile", sec_fetch_site=site), 403)

    async def test_domain_pointed_at_this_computer_is_refused(self):
        for host in ("evil.invalid:8800", "127.0.0.1.evil.invalid", "192.168.1.5:8800"):
            for path in ("/", "/api/profile", "/static/chat-client.js"):
                self.assertEqual(await self.status(path, base="http://" + host), 403, host)
        self.assertEqual(await self.status("/", host="[broken"), 403)

    def test_websocket_is_checked_as_well(self):
        client = TestClient(LocalOnly(echo))
        url = "ws://127.0.0.1:8800/api/speech/ws"  # A relative URL would use "testserver".
        for headers in ({}, {"origin": HOME}):
            with client.websocket_connect(url, headers=headers) as socket:
                self.assertEqual(socket.receive_text(), "ok")
        with self.assertRaises(WebSocketDisconnect):
            with client.websocket_connect(url, headers={"origin": "https://evil.invalid"}):
                pass


if __name__ == "__main__":
    unittest.main()
