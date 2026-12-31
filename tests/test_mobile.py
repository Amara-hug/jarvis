"""Offline mobile origin, pairing and data-boundary checks."""
import json
import unittest
from unittest.mock import patch

import httpx

from jarvis import mobile
from jarvis.config import config
from jarvis.knowledge import KnowledgeTask


ORIGIN = "https://192.168.1.17:8801"
HEADERS = {"X-Jarvis-Mobile": "1", "Origin": ORIGIN}


class OriginTests(unittest.TestCase):
    def test_private_https_only(self):
        origin = mobile.mobile_origin
        self.assertEqual(origin("192.168.1.17", 8801, "cert", "key"), ORIGIN)
        self.assertEqual(origin("127.0.0.1", 8801, None, None), "http://127.0.0.1:8801")
        self.assertEqual(origin("10.0.0.3", 443, "cert", "key"), "https://10.0.0.3")
        for host, port, cert, key in [
            ("0.0.0.0", 8801, "cert", "key"), ("8.8.8.8", 8801, "cert", "key"),
            ("192.168.1.17", 8801, None, None), ("172.16.0.1", 8801, "", "key"),
            ("127.0.0.1", 8800, None, None), ("127.0.0.1", 0, None, None),
        ]:
            with self.assertRaises(ValueError):
                origin(host, port, cert, key)

    @patch("builtins.print")
    def test_pin_cooldown_expiry_and_session_lifetime(self, _):
        pairing = mobile.Pairing()
        with patch.object(mobile, "monotonic", return_value=10) as clock:
            pairing.start()
            first = pairing.code
            pairing.start()
            self.assertEqual(first, pairing.code)
            clock.return_value = 310
            self.assertIsNone(pairing.redeem(first))
            pairing.start()
            wrong = "00000000" if pairing.code != "00000000" else "11111111"
            for _ in range(5):
                self.assertIsNone(pairing.redeem(wrong))
            self.assertFalse(pairing.start())
            clock.return_value += 60
            self.assertTrue(pairing.start())
            token = pairing.redeem(pairing.code)
            self.assertTrue(pairing.valid(token))
            clock.return_value += 43200
            self.assertFalse(pairing.valid(token))


class MobileTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=mobile.create_mobile_app(ORIGIN)),
            base_url=ORIGIN, headers=HEADERS,
        )
        self.addAsyncCleanup(self.client.aclose)

    async def pair(self):
        with patch.object(mobile.secrets, "randbelow", return_value=1234), patch("builtins.print"):
            response = await self.client.post("/api/start", json={})
        self.assertEqual(response.json(), {})
        response = await self.client.post("/api/pair", json={"code": "00001234"})
        self.assertEqual(response.status_code, 200)
        for flag in ("Secure", "HttpOnly", "SameSite=strict", "Path=/"):
            self.assertIn(flag, response.headers["set-cookie"])
        return self.client.cookies["__Host-jarvis-mobile"]

    async def test_shell_and_manifest_public_but_no_desktop(self):
        manifest = (await self.client.get("/manifest.webmanifest")).json()
        self.assertEqual(manifest["display"], "standalone")
        for icon in manifest["icons"]:
            data = (await self.client.get(icon["src"])).content
            self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
            size = int.from_bytes(data[16:20], "big")
            self.assertEqual(icon["sizes"], f"{size}x{size}")
        for path in ["/", "/mobile.css", "/mobile.js", "/chat-client.js", "/sw.js"]:
            response = await self.client.get(path)
            self.assertEqual(response.status_code, 200)
            self.assertIn("frame-ancestors 'none'", response.headers["content-security-policy"])
        await self.pair()
        for path in ["/docs", "/openapi.json", "/pet", "/immersive", "/static/pet.html",
                     "/api/profile", "/api/settings", "/api/reminders/check", "/api/speech/ws"]:
            self.assertEqual((await self.client.get(path)).status_code, 404)
        for path in ["/api/chat", "/api/vision/inspect", "/api/approvals/test"]:
            self.assertEqual((await self.client.post(path, json={})).status_code, 404)

    async def test_origin_and_pairing_required(self):
        for headers in [{"Origin": "https://other.invalid"}, {"Host": "other.invalid"},
                        {"Sec-Fetch-Site": "cross-site"}, {"X-Jarvis-Mobile": ""}]:
            result = await self.client.post("/api/start", json={}, headers=headers)
            self.assertEqual(result.status_code, 403)
        self.assertEqual((await self.client.get("/api/session")).status_code, 401)
        response = await self.client.post("/api/query", json={"mode": "agenda"})
        self.assertEqual(response.status_code, 401)
        self.assertEqual((await self.client.post("/api/start", content=b"x" * 8193)).status_code, 413)

    async def test_one_use_replacement_and_logout(self):
        old = await self.pair()
        replay = await self.client.post("/api/pair", json={"code": "00001234"})
        self.assertEqual(replay.status_code, 403)
        current = await self.pair()
        self.assertNotEqual(old, current)
        self.assertEqual((await self.client.get("/api/session")).status_code, 200)
        headers = {"Cookie": "__Host-jarvis-mobile=" + old}
        self.assertEqual((await self.client.get("/api/session", headers=headers)).status_code, 401)
        self.assertEqual((await self.client.post("/api/logout", json={})).status_code, 200)
        headers = {"Cookie": "__Host-jarvis-mobile=" + current}
        self.assertEqual((await self.client.get("/api/session", headers=headers)).status_code, 401)

    async def test_local_query_never_routes_text_to_tools_or_model(self):
        await self.pair()
        with patch.object(mobile, "assistant_reply", return_value=["原文", ("__done__", "原文")]) as local, \
                patch.object(mobile, "get_llm") as model:
            for mode, task in [
                ("search", KnowledgeTask("search", "/kb ask /screen")),
                ("brief", mobile.AgendaTask("tomorrow", "")),
                ("agenda", mobile.AgendaTask("tomorrow")),
            ]:
                response = await self.client.post("/api/query", json={
                    "mode": mode, "period": "tomorrow", "text": "/kb ask /screen",
                })
                self.assertEqual(response.headers["cache-control"], "no-store")
                self.assertIn("原文", response.text)
                self.assertIn("event: done", response.text)
                self.assertEqual(local.call_args.args[0], task)
            model.assert_not_called()

    async def test_only_explicit_question_to_model_and_no_exception_details(self):
        await self.pair()
        body = {"mode": "ask", "text": "这是问题"}
        with patch.object(config, "DEEPSEEK_API_KEY", ""):
            self.assertFalse((await self.client.get("/api/session")).json()["ask"])
            self.assertEqual((await self.client.post("/api/query", json=body)).status_code, 503)
        with patch.object(config, "DEEPSEEK_API_KEY", "fake"), patch.object(mobile, "get_llm") as model:
            model.return_value.chat.return_value = ["a\nb", ("__done__", "a\nb")]
            response = await self.client.post("/api/query", json=body)
            self.assertIn(json.dumps("a\nb"), response.text)
            call = model.return_value.chat.call_args
            self.assertEqual(call.args[1], [{"role": "user", "content": "这是问题"}])
            model.return_value.chat_with_tools.assert_not_called()
            model.return_value.chat.side_effect = ValueError("private detail")
            response = await self.client.post("/api/query", json=body)
            self.assertIn("event: error", response.text)
            self.assertNotIn("private detail", response.text)

    async def test_invalid_queries(self):
        await self.pair()
        for body in [{"mode": "tools"}, {"mode": "ask", "text": "  "},
                     {"mode": "agenda", "period": "yesterday"}, {"mode": "search", "text": "x"*513},
                     {"mode": "ask", "text": "test", "history": ["ignored"]}]:
            response = await self.client.post("/api/query", json=body)
            self.assertEqual(response.status_code, 422)
