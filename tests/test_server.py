"""Offline tests. No listening server, model calls, GUI or OS integration."""
import asyncio
import json
import re
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from datetime import date, datetime, time, timedelta
from unittest.mock import AsyncMock, patch

import httpx

from jarvis import diagnostics, llm, persona, server, tools, tts
from jarvis.__main__ import bind_server_socket, run_web
from jarvis.config import config
from jarvis.desktop import JarvisDesktopApp
from jarvis.memory import long_term
from jarvis.memory.long_term import LongTermMemory


class StartupTests(unittest.TestCase):
    @patch("jarvis.__main__.socket.socket")
    def test_port_conflict_stops_both_launchers_before_ui(self, socket):
        socket.return_value.bind.side_effect = OSError("occupied")
        with patch("jarvis.desktop._load_webview") as gui, patch("webbrowser.open") as browser:
            for launch in (run_web, JarvisDesktopApp().run):
                with self.assertRaisesRegex(SystemExit, "8800"):
                    launch()
            gui.assert_not_called()
            browser.assert_not_called()
        self.assertEqual(socket.return_value.close.call_count, 2)

    @patch("jarvis.__main__.socket.socket")
    def test_returns_bound_socket(self, socket):
        self.assertIs(bind_server_socket(), socket.return_value)
        socket.return_value.bind.assert_called_once_with(("127.0.0.1", 8800))
        socket.return_value.close.assert_not_called()


def fake_answer(messages, **kwargs):
    text = "answer-" + messages[-1]["content"].partition("【用户说】\n")[2]
    yield text
    yield ("__done__", text)


def events(body):
    return [
        (block.splitlines()[0][7:], json.loads(block.splitlines()[1][6:]))
        for block in body.strip().split("\n\n")
    ]


class ScratchMemory(LongTermMemory):
    # Close every thread-local SQLite handle before Windows removes the test DB.
    def __init__(self):
        self.connections = set()
        super().__init__()

    def _get_conn(self):
        conn = super()._get_conn()
        if conn not in self.connections:
            self.connections.add(conn)
            conn.execute("PRAGMA synchronous=OFF")  # Nothing here has to survive a power failure.
        return conn

    def close(self):
        for conn in self.connections:
            conn.close()


class ChatTests(unittest.IsolatedAsyncioTestCase):
    def replace(self, obj, key, *args, **kwargs):
        p = patch.object(obj, key, *args, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.replace(config, "SQLITE_PATH", str(Path(temp.name) / "test.db"))
        self.db = ScratchMemory()
        self.addCleanup(self.db.close)
        self.replace(server, "long_term", self.db)
        self.replace(persona, "long_term", self.db)
        self.replace(server, "_states", server.OrderedDict())
        self.replace(persona, "detect_emotion", return_value={"detected": "neutral"})
        self.replace(persona, "extract_memories", return_value={})
        self.llm = self.replace(llm, "get_llm").return_value
        self.llm.chat_with_tools.side_effect = fake_answer
        for name in ("_llm_executor", "_history_executor", "_background_executor"):
            executor = ThreadPoolExecutor(max_workers=1 if name == "_history_executor" else 2)
            self.replace(server, name, executor)
            self.addCleanup(executor.shutdown)
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=server.app), base_url="http://127.0.0.1:8800"
        )
        self.addAsyncCleanup(self.client.aclose)

    async def chat(self, message, rid, cid="default"):
        result = await self.client.post("/api/chat", json={
            "message": message, "request_id": rid, "conversation_id": cid,
        })
        self.assertEqual(result.status_code, 200)
        return events(result.text)

    async def test_screen_approval_does_not_persist_ocr(self):
        stream = (await server.chat(server.ChatRequest(
            message="/screen", request_id="screen"
        ), AsyncMock())).body_iterator
        body = []
        with patch("jarvis.vision.capture", return_value={"text": "secret", "width": 8, "height": 8}):
            async for event in stream:
                body.append(event)
                kind, data = events(event)[0]
                if kind == "approval":
                    await self.client.post("/api/approvals/" + data["approval_id"], json={"approved": True})
        self.assertIn("secret", events(body[-1])[0][1]["text"])
        self.assertTrue(events(body[0])[0][1]["text_only"])
        self.assertEqual(self.db.get_recent_conversation("default"), [])
        self.llm.chat_with_tools.assert_not_called()
        persona.extract_memories.assert_not_called()

    async def test_vision_body_limits_and_explicit_consent(self):
        headers = {"X-Jarvis-Vision": "1"}
        resp = await self.client.post("/api/vision/inspect", content=b"fake")
        self.assertEqual(resp.status_code, 403)
        with patch("jarvis.vision.MAX_BYTES", 3):
            resp = await self.client.post("/api/vision/inspect", content=b"fake", headers=headers)
            self.assertEqual(resp.status_code, 413)
        with patch("jarvis.vision.ask", return_value="已回答") as ask:
            body = {"question": "问题", "text": "资料"}
            resp = await self.client.post("/api/vision/ask", json=body, headers=headers)
            self.assertEqual(resp.status_code, 403)
            ask.assert_not_called()
            body["confirmed"] = True
            stale = {"confirmed": True, "image": "pixels", "question": "问题", "host": "old.invalid"}
            resp = await self.client.post("/api/vision/ask", json=stale, headers=headers)
            self.assertEqual(resp.status_code, 400)
            ask.assert_not_called()
            resp = await self.client.post("/api/vision/ask", json=body, headers=headers)
            self.assertEqual(resp.json(), {"answer": "已回答"})
            self.assertEqual(resp.headers["cache-control"], "no-store")
            ask.assert_called_once_with("问题", text="资料", image="")
        self.assertEqual(self.db.get_recent_conversation("default"), [])

    async def test_proactive_settings_and_decisions(self):
        initial = (await self.client.get("/api/proactive")).json()
        self.assertFalse(initial["habits_enabled"])
        self.assertEqual((await self.client.post("/api/proactive/check")).json()["notices"], [])
        for invalid in ("22:00", "07:59", "09:65", "invalid"):
            response = await self.client.patch("/api/proactive", json={"summary_time": invalid})
            self.assertEqual(response.status_code, 422)
        for offset in (1, 2, 3):
            when = datetime.combine(date.today() - timedelta(days=offset), time(10, 3))
            self.db.create_reminder("喝水", when.timestamp())
        self.db.get_due_reminders(datetime.now().timestamp())
        response = await self.client.patch("/api/proactive", json={"habits_enabled": True})
        rule, = response.json()["rules"]
        url = "/api/proactive/habits/" + rule["id"]
        self.assertEqual((await self.client.post(url, json={"status": "execute"})).status_code, 422)
        response = await self.client.post(url, json={"status": "confirmed"})
        self.assertEqual(response.json()["rules"][0]["status"], "confirmed")
        self.assertEqual((await self.client.post(url + "x", json={"status": "dismissed"})).status_code, 404)
        await self.client.patch("/api/proactive", json={"daily_enabled": True})
        current = (await self.client.get("/api/proactive")).json()
        self.assertTrue(current["habits_enabled"])
        self.assertTrue(current["daily_enabled"])

    async def test_summary_only_recaps_current_conversation_and_public_turns(self):
        self.db.save_exchange("desktop", "1", "桌宠中的提问", "桌宠答复")
        self.db.save_exchange("default", "2", "/brief 机密", "机密", include_in_context=False)
        self.db.save_exchange("default", "3", "今天怎么学法语", "答复")
        response = await self.chat("/summary", "recap")
        text = response[-1][1]["text"]
        self.assertIn("今天怎么学法语", text)
        self.assertIn("1 轮普通对话", text)
        self.assertNotIn("桌宠", text)
        self.assertNotIn("机密", text)
        self.assertNotIn("答复", text)
        self.llm.chat_with_tools.assert_not_called()

    async def test_local_reviews_do_not_reach_tools_or_chat_context(self):
        self.db.create_reminder("私人安排", datetime.now().timestamp())
        response = await self.chat("帮我总结一下今天", "day")
        self.assertTrue(response[0][1]["text_only"])
        self.assertIn("私人安排", response[-1][1]["text"])
        result = await self.chat("/habits", "habits")
        self.assertIn("已关闭", result[-1][1]["text"])
        self.assertEqual(self.db.get_conversation_context("default", "私人安排"), ([], []))
        self.llm.chat_with_tools.assert_not_called()
        self.assertEqual(self.db.list_reminders()[0]["message"], "私人安排")

    async def test_plan_is_text_only_scoped_and_idempotent(self):
        self.db.save_exchange("desktop", "prev", "仅桌面可见", "答复")
        self.db.save_exchange("default", "prev", "其他会话的内容", "答复")
        when = datetime.combine(date.today() + timedelta(days=1), time(9))
        self.db.create_reminder("项目评审", when.timestamp())
        root = Path(config.SQLITE_PATH).parent
        self.replace(config, "KNOWLEDGE_DIR", root)
        source = root / "guide.md"
        source.write_text("项目评审请带上报价单。", encoding="utf-8")
        message = "先看看明天的日程，再按下一条提醒查资料，最后总结今天"
        with patch("jarvis.orchestrator.get_llm") as model:
            response = await self.chat(message, "plan", "desktop")
            self.assertTrue(response[0][1]["text_only"])
            self.assertEqual([d["state"] for event, d in response if event == "status"],
                             ["planning", "aggregating"])
            text = response[-1][1]["text"]
            self.assertIn("报价单", text)
            self.assertIn("仅桌面可见", text)
            self.assertNotIn("其他会话", text)
            source.write_text("内容已更新", encoding="utf-8")
            replay = await self.chat(message, "plan", "desktop")
            self.assertTrue(replay[0][1]["cached"])
            self.assertEqual(response[-1], replay[-1])
            self.assertNotIn("报价单", str(self.db.get_conversation_context("desktop", "报价单")))
            refused = await self.chat("/plan /agenda | /screen", "invalid")
            self.assertIn("整组未执行", refused[-1][1]["text"])
            self.assertEqual(len(self.db.list_reminders()), 1)
            model.assert_not_called()
            self.llm.chat_with_tools.assert_not_called()

    async def test_local_agenda_is_read_only_and_excludes_cancelled_and_next_day(self):
        day = datetime.combine(date.today(), time.min)
        self.db.create_reminder("已送达", day.timestamp())
        self.db.get_due_reminders(day.timestamp())
        self.db.create_reminder("项目评审", (day + timedelta(hours=10)).timestamp())
        self.db.create_reminder("下一天", (day + timedelta(days=1)).timestamp())
        self.db.cancel_reminder(self.db.create_reminder("已取消", day.timestamp()))
        pending = self.db.list_reminders()
        with patch("jarvis.orchestrator.retrieve") as lookup:
            response = await self.chat("今天有什么安排？", "today")
            lookup.assert_not_called()
        self.assertTrue(response[0][1]["text_only"])
        text = response[-1][1]["text"]
        self.assertIn("10:00  项目评审", text)
        self.assertIn("00:00  已送达（已触发）", text)
        self.assertNotIn("下一天", text)
        self.assertNotIn("已取消", text)
        self.assertEqual(pending, self.db.list_reminders())
        self.llm.chat_with_tools.assert_not_called()
        self.assertEqual(self.db.get_conversation_context("default", "项目评审"), ([], []))

    async def test_brief_scopes_reminders_and_aggregates_local_sources(self):
        day = datetime.combine(date.today() + timedelta(days=1), time.min)
        root = Path(config.SQLITE_PATH).parent
        self.replace(config, "KNOWLEDGE_DIR", root)
        (root / "launch.md").write_text("评审材料准备预算表。", encoding="utf-8")
        for n in range(21):
            self.db.create_reminder(f"评审材料{n}", (day + timedelta(minutes=n)).timestamp())
        with patch("jarvis.orchestrator.get_llm") as llm_client:
            response = await self.chat("/brief 明天", "brief", "desktop")
            llm_client.assert_not_called()
        text = response[-1][1]["text"]
        self.assertIn("共 21 条", text)
        self.assertIn("本地资料 · 评审材料0", text)
        self.assertIn("预算表", text)
        self.assertIn("launch.md · 第 1 行", text)
        self.assertNotIn("评审材料20", text)
        self.assertEqual(len(self.db.list_reminders()), 21)
        replay = await self.chat("/brief 明天", "brief", "desktop")
        self.assertTrue(replay[0][1]["cached"])
        self.assertTrue(replay[0][1]["text_only"])
        self.assertEqual(response[-1], replay[-1])
        self.llm.chat_with_tools.assert_not_called()

    async def test_knowledge_ask_through_openai_stream_and_chat_api(self):
        from openai import OpenAI
        root = Path(config.SQLITE_PATH).parent
        self.replace(config, "KNOWLEDGE_DIR", root)
        self.replace(config, "DEEPSEEK_API_KEY", "offline-test")
        (root / "guide.md").write_text("报销期限为七天。", encoding="utf-8")
        requests = []

        def reply(request):
            requests.append(json.loads(request.content))
            data = {"choices": [{"index": 0, "delta": {"content": "七天 [1]。"}}]}
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  text=f"data: {json.dumps(data)}\n\ndata: [DONE]\n\n")

        model = llm.LLMClient()
        model._client = OpenAI(api_key="offline-test", base_url="https://example.invalid",
                               http_client=httpx.Client(transport=httpx.MockTransport(reply)))
        self.addCleanup(model._client.close)
        with patch("jarvis.orchestrator.get_llm", return_value=model):
            events = await self.chat("/kb ask 报销期限是多久", "question", "desktop")
        self.assertEqual(len(requests), 1)
        self.assertNotIn("tools", requests[0])
        self.assertIn("报销期限为七天", requests[0]["messages"][-1]["content"])
        self.assertIn("七天 [1]。", events[-1][1]["text"])
        self.assertIn("[1] guide.md", events[-1][1]["text"])
        self.assertEqual(events[-1][1]["text"], "".join(d["text"] for k, d in events if k == "text"))
        self.llm.chat_with_tools.assert_not_called()

    async def test_knowledge_cache_is_display_only_and_clearable(self):
        root = Path(config.SQLITE_PATH).parent
        self.replace(config, "KNOWLEDGE_DIR", root)
        path = root / "memo.md"
        path.write_text("月球基地的代号为银杏。", encoding="utf-8")
        with patch("jarvis.orchestrator.get_llm") as knowledge_llm:
            response = await self.chat("查知识库 月球基地", "kb")
            self.assertTrue(response[0][1]["text_only"])
            self.assertIn("银杏", response[-1][1]["text"])
            path.unlink()
            replay = await self.chat("查知识库 月球基地", "kb")
            self.assertTrue(replay[0][1]["cached"])
            self.assertTrue(replay[0][1]["text_only"])
            self.assertEqual(replay[-1], response[-1])
            knowledge_llm.assert_not_called()
        self.llm.chat_with_tools.assert_not_called()
        self.assertEqual(len(self.db.get_recent_conversation("default")), 2)
        self.assertEqual(server._states["default"].turns, 0)
        for use_fts in (self.db._fts, False):
            with patch.object(self.db, "_fts", use_fts):
                self.assertEqual(self.db.get_conversation_context("default", "月球基地"), ([], []))
        await self.chat("月球基地", "normal")
        message, = self.llm.chat_with_tools.call_args.kwargs["messages"]
        self.assertTrue(message["content"].endswith("\n【用户说】\n月球基地"))
        self.assertNotIn("银杏", message["content"])
        await self.client.delete("/api/memory?conversation_id=default")
        self.assertIsNone(self.db.get_completed_response("default", "kb"))

    async def test_next_request_repeats_the_beginning_and_ends_with_what_changes(self):
        self.db.save_exchange("default", "old", "我养了一只猫叫豆豆", "名字真可爱。")
        for index in range(30):
            self.db.save_exchange("default", f"old-{index}", f"打开网页 {index}", "已经打开网页。")
        self.db.upsert_profile("preference", "饮料", "茶", confidence=0.6)
        requests = []
        for index, question in enumerate(("第一个问题", "我的猫叫什么", "谢谢")):
            with patch.object(persona, "datetime", wraps=datetime) as clock:
                clock.now.return_value = datetime(2027, 1, 4, 9, index)
                await self.chat(question, str(index))
            requests.append(self.llm.chat_with_tools.call_args.kwargs)
            self.db.upsert_profile("preference", "饮料", "茶", confidence=0.6 + index / 10)
            server._states["default"].emotion = "tired"
        self.assertEqual(len({request["system_prompt"] for request in requests}), 1)
        for earlier, later in zip(requests, requests[1:]):
            same = earlier["messages"][:-1]
            self.assertGreater(len(same), 30)
            self.assertEqual(later["messages"][:len(same)], same)
        last = [request["messages"][-1]["content"] for request in requests]
        self.assertIn("2027年1月4日 09:01 周一", last[1])
        self.assertIn("用户：我养了一只猫叫豆豆", last[1])
        self.assertIn("Jarvis：名字真可爱。", last[1])
        self.assertNotIn("豆豆", last[0] + last[2])
        self.assertIn("疲惫", last[2])
        # Only the plain question is stored.
        self.assertEqual(self.db.get_recent_conversation("default")[-2]["content"], "谢谢")

    async def test_replay_and_clear_only_the_requested_conversation(self):
        await self.chat("a", "1", "desktop")
        self.assertEqual((await self.chat("b", "1"))[-1], ("done", {"text": "answer-b"}))
        replay = await self.chat("a", "1", "desktop")
        self.assertTrue(replay[0][1]["cached"])
        self.assertEqual(self.llm.chat_with_tools.call_count, 2)
        await self.client.delete("/api/memory?conversation_id=default")
        self.assertEqual(self.db.get_recent_conversation("default"), [])
        self.assertEqual(len(self.db.get_recent_conversation("desktop")), 2)
        self.assertEqual((await self.chat("new", "1"))[-1], ("done", {"text": "answer-new"}))

    async def test_active_cancel_scoped_by_conversation(self):
        streams = []
        for cid in ("default", "desktop"):
            response = await server.chat(server.ChatRequest(
                message="test", request_id="same", conversation_id=cid
            ), AsyncMock())
            streams.append(response.body_iterator)
            await anext(streams[-1])
            self.addAsyncCleanup(streams[-1].aclose)
        self.assertEqual((await server.cancel_chat("same"))["status"], "ambiguous")
        self.assertEqual((await server.cancel_chat("same", "desktop"))["status"], "cancelled")
        self.assertIn("event: cancelled", await anext(streams[1]))
        result = "".join([e async for e in streams[0]])
        self.assertIn("event: done", result)
        self.assertIsNone(self.db.get_completed_response("desktop", "same"))

    async def test_clear_cancels_in_progress_and_no_late_commit(self):
        response = await server.chat(server.ChatRequest(message="test", request_id="x"), AsyncMock())
        stream = response.body_iterator
        await anext(stream)
        await anext(stream)
        await server.clear_memory("default")
        tail = "".join([s async for s in stream])
        self.assertIn("event: cancelled", tail)
        self.assertEqual(self.db.get_recent_conversation("default"), [])

    async def test_stream_keeps_all_text_for_a_slow_consumer(self):
        def burst(**kwargs):
            yield from "z" * 400
            yield ("__done__", "z" * 400)
        self.llm.chat_with_tools.side_effect = burst
        response = await server.chat(server.ChatRequest(message="test"), AsyncMock())
        parts = []
        async for part in response.body_iterator:
            parts.append(part)
            if len(parts) == 2:
                await asyncio.sleep(0.05)
        result = events("".join(parts))
        self.assertEqual("".join(d["text"] for k, d in result if k == "text"), "z" * 400)
        self.assertEqual(result[-1], ("done", {"text": "z" * 400}))

    async def test_cancel_and_failure_are_not_success(self):
        self.llm.chat_with_tools.side_effect = RuntimeError("mock failure")
        self.assertEqual((await self.chat("a", "e"))[-1][0], "error")
        self.assertEqual(diagnostics.metrics_snapshot()["chat"]["last"]["detail"], "failed")
        self.llm.chat_with_tools.side_effect = lambda **kw: iter([("__cancelled__", "")])
        self.assertEqual((await self.chat("b", "c"))[-1][0], "cancelled")
        self.assertFalse(diagnostics.metrics_snapshot()["chat"]["last"]["success"])
        self.assertEqual(self.db.get_recent_conversation("default"), [])

    async def test_two_blocked_background_jobs_do_not_block_next_turn(self):
        release = threading.Event()
        busy = threading.Barrier(3, timeout=4)
        def slow_analysis(*args):
            busy.wait()
            release.wait(4)
        try:
            with patch.object(server, "_analyze_turn", side_effect=slow_analysis):
                await self.chat("first", "1")
                await self.chat("second", "2")
                await asyncio.to_thread(busy.wait)
            third = await asyncio.wait_for(self.chat("third", "3"), timeout=2)
            self.assertEqual(third[-1][0], "done")
        finally:
            release.set()

    async def test_extraction_does_not_also_call_emotion_model(self):
        state = server._ConversationState()
        server._states["test"] = state
        persona.extract_memories.return_value = {"detected": "excited", "extractions": []}
        server._analyze_turn("test", state, 1, "我喜欢篮球", "好的", self.db.reserve_profile_revision())
        self.assertEqual(state.emotion, "excited")
        persona.detect_emotion.assert_not_called()
        persona.extract_memories.assert_called_once()

    async def test_approval_deadline_includes_user_wait(self):
        approval = tools.create_tool_approval("read_clipboard", {}, "test")
        try:
            self.assertGreater(server._idle_limit("approval", approval), approval["expires_in"])
            self.assertEqual(server._idle_limit("text", "text"), 60)
        finally:
            tools.wait_for_tool_approval(approval["approval_id"], timeout=0)

    async def test_tool_retry_with_new_id_does_not_repeat_side_effects(self):
        with patch("jarvis.memory.long_term.long_term", self.db), patch.dict(
            tools._tool_result_cache, {}, clear=True
        ):
            args = {"duration_seconds": 300, "message": "test"}
            one = tools.execute_tool("set_timer", args, "r", "one")
            tools._tool_result_cache.clear()
            two = tools.execute_tool("set_timer", args, "r", "two")
            self.assertEqual(one, two)
            tools.execute_tool("set_timer", args, "r", "one", conversation_id="desktop")
            tools.execute_tool("set_timer", {**args, "duration_seconds": 600}, "r", "three")
            self.assertEqual(len(self.db.list_reminders()), 3)

    async def test_concurrent_reminder_polls_only_deliver_once(self):
        self.db.create_reminder("test", 1.0)
        responses = await asyncio.gather(*[
            self.client.post("/api/reminders/check") for _ in range(2)
        ])
        self.assertEqual(sum(len(r.json()["reminders"]) for r in responses), 1)

    async def test_reminder_panel_adds_lists_repeats_and_cancels(self):
        tomorrow = datetime.combine(date.today() + timedelta(days=1), time(8, 30))
        response = await self.client.post("/api/reminders", json={
            "message": "  吃药\n饭后 ", "at": tomorrow.strftime("%Y-%m-%dT%H:%M"), "repeat": "daily"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual({k: response.json()[k] for k in ("message", "when", "repeat_label", "note")},
                         {"message": "吃药 饭后", "when": "明天 08:30", "repeat_label": "每天", "note": ""})
        again = (await self.client.post("/api/reminders", json={"message": "再提醒", "delay_minutes": 10})).json()
        listed = (await self.client.get("/api/reminders")).json()
        self.assertEqual([r["message"] for r in listed["reminders"]], ["再提醒", "吃药 饭后"])
        url = "/api/reminders/" + again["id"]
        self.assertEqual((await self.client.delete(url)).status_code, 200)
        self.assertEqual((await self.client.delete(url)).status_code, 404)
        for body, status in (({"message": "x", "at": "昨天"}, 400), ({"message": "x", "at": "2020-01-01 08:00"}, 400),
                             ({"message": " \n", "at": "08:00"}, 400), ({"message": "", "at": "08:00"}, 422),
                             ({"message": "x", "at": "08:00", "repeat": "hourly"}, 422)):
            self.assertEqual((await self.client.post("/api/reminders", json=body)).status_code, status, body)
        self.assertEqual(self.db.list_reminders()[0]["message"], "吃药 饭后")

    async def test_panel_says_why_a_workday_reminder_moved(self):
        with patch.object(server, "workday_note", return_value="。春节放假期间不提醒"):
            saved = (await self.client.post("/api/reminders", json={
                "message": "站会", "at": "08:30", "repeat": "weekdays"})).json()
        self.assertEqual((saved["repeat_label"], saved["note"]), ("工作日", "。春节放假期间不提醒"))

    async def test_late_reminder_tells_when_it_was_due_and_stays_in_recent(self):
        self.db.create_reminder("开会", datetime.now().timestamp() - 3600)
        row, = (await self.client.post("/api/reminders/check")).json()["reminders"]
        self.assertIn("提醒：开会（原定 ", row["text"])
        recent = (await self.client.get("/api/reminders")).json()["recent"]
        self.assertEqual([r["message"] for r in recent], ["开会"])

    async def test_desktop_is_told_about_due_reminders_and_cannot_break_delivery(self):
        desk = self.replace(server, "reminder_desk", server.ReminderDesk())
        seen = []

        def notify(due, visible):
            seen.append(([r["message"] for r in due], visible))
            raise RuntimeError("no tray")

        desk.on_due = notify
        self.db.create_reminder("一", 1.0)
        with self.assertLogs("jarvis.server", "ERROR"):
            response = await self.client.post("/api/reminders/check")
        self.assertEqual(len(response.json()["reminders"]), 1)
        self.db.create_reminder("二", 1.0)
        self.assertEqual(desk.for_desktop(), [])  # A visible page asked a moment ago.
        desk.last_visible_poll -= 60
        with self.assertLogs("jarvis.server", "ERROR"):
            desk.for_desktop()
        self.assertEqual(seen, [(["一"], True), (["二"], False)])

    async def test_background_tab_does_not_take_a_reminder_someone_else_can_show(self):
        desk = self.replace(server, "reminder_desk", server.ReminderDesk())
        self.db.create_reminder("一", 1.0)

        async def hidden():
            response = await self.client.post("/api/reminders/check", json={"visible": False})
            return len(response.json()["reminders"])

        self.assertEqual(await hidden(), 0)  # Another page may still be visible.
        desk.last_visible_poll -= 60
        desk.on_due = lambda due, visible: None
        self.assertEqual(await hidden(), 0)  # The desktop app shows a system notification.
        desk.on_due = None
        self.assertEqual(await hidden(), 1)

    async def test_status_panel_reports_measurements_and_no_personal_details(self):
        self.replace(server.config, "DEEPSEEK_API_KEY", "")
        with patch("jarvis.system_info.usage", return_value={"cpu": 7, "memory": 41}), \
             patch("jarvis.tts._local_tts_available", return_value=False):
            for backend, voice in (("local", "none"), ("auto", "edge")):
                with patch.object(server.config, "TTS_BACKEND", backend):
                    status = (await self.client.get("/api/system")).json()
                self.assertEqual(status, {"cpu": 7, "memory": 41, "voice": voice, "model": ""})
        with patch("jarvis.tts._local_tts_available", return_value=True):
            self.assertEqual((await self.client.get("/api/system")).json()["voice"], "local")

    async def test_usage_is_available_without_a_key_and_stays_out_of_the_conversation(self):
        self.replace(long_term, "long_term", self.db)
        self.replace(server.config, "DEEPSEEK_API_KEY", "")
        self.db.add_usage(date.today().isoformat(), "chat", "deepseek-v4-pro", False, 0, 0, 1_000_000)
        data = (await self.client.get("/api/usage")).json()
        self.assertEqual((data["balance"], data["today"]["cost"], len(data["days"])), ("", "13.50 元", 7))
        self.assertIn("DEEPSEEK_API_KEY", data["balance_note"])
        reply = await self.chat("余额还剩多少？", "usage")
        self.assertTrue(reply[0][1]["text_only"])
        self.assertIn("今天 13.50 元，1 次请求", reply[-1][1]["text"])
        self.assertEqual(self.db.get_conversation_context("default", "余额"), ([], []))
        self.llm.chat_with_tools.assert_not_called()

    async def test_pages_name_the_version_and_never_mix_with_older_scripts(self):
        self.replace(server, "_html_cache", {})
        for path in ("/", "/pet", "/immersive"):
            page = (await self.client.get(path)).text
            self.assertNotIn("{{", page)
            self.assertIn(f'src="/static/reminders.js?v={server.__version__}"', page)
            for asset in re.findall(r'"(/static/[^"]+)"', page):
                response = await self.client.get(asset)
                self.assertEqual((response.status_code, response.headers["cache-control"]), (200, "no-cache"), asset)
        self.assertIn("v" + server.__version__, (await self.client.get("/")).text)

    async def test_model_reminder_tools_use_local_time_and_keep_other_texts_private(self):
        with patch("jarvis.memory.long_term.long_term", self.db):
            tomorrow = date.today() + timedelta(days=1)
            result = tools.execute_tool("set_reminder", {"at": f"{tomorrow} 08:00", "message": "吃药", "repeat": "daily"})
            self.assertEqual(result["message"], "提醒已设置: 每天，下一次是 明天 08:00")
            self.assertIn("已经过去", tools.execute_tool(
                "set_reminder", {"at": "2020-01-01 08:00", "message": "x"})["message"])
            tools.execute_tool("set_timer", {"duration_seconds": 60, "message": "吃水果，私人备注"})
            result = tools.execute_tool("cancel_reminder", {"keyword": "吃"})
            self.assertIn("有 2 条提醒", result["message"])
            self.assertNotIn("私人备注", result["message"])
            self.assertTrue(tools.execute_tool("cancel_reminder", {"keyword": "吃药"})["success"])
            self.assertFalse(tools.execute_tool("cancel_reminder", {"keyword": "吃药"})["success"])
        self.assertEqual([r["message"] for r in self.db.list_reminders()], ["吃水果，私人备注"])

    async def test_sources_reach_the_page_and_errors_hide_details(self):
        links = [{"title": "天气网", "url": "https://example.invalid/w"}]
        self.llm.chat_with_tools.side_effect = lambda **kw: iter(
            [("__sources__", links), "晴", ("__done__", "晴")])
        response = await self.chat("天气", "w")
        self.assertIn(("sources", {"sources": links}), response)
        self.llm.chat_with_tools.side_effect = RuntimeError("secret path")
        with self.assertLogs("jarvis.llm", "ERROR"):
            response = await self.chat("天气", "w2")
        self.assertEqual(response[-1][0], "error")
        self.assertNotIn("secret", response[-1][1]["message"])

    async def test_requests_from_other_websites_are_refused(self):
        self.db.create_reminder("test", 1.0)
        for headers in ({"origin": "https://evil.invalid"}, {"sec-fetch-site": "cross-site"},
                        {"host": "evil.invalid"}):
            response = await self.client.post("/api/reminders/check", headers=headers)
            self.assertEqual(response.status_code, 403)
        self.assertEqual((await self.client.get("/api/reminders/check")).status_code, 405)
        self.assertEqual(len(self.db.list_reminders()), 1)

    async def test_forget_by_id_only_removes_selected_record(self):
        first = self.db.upsert_profile("habit", "时间", "早上")
        second = self.db.upsert_profile("goal", "时间", "晚上")
        response = await self.client.delete("/api/profile/时间")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(len(self.db.get_all_active_profiles()), 2)
        response = await self.client.delete(f"/api/profile/by-id/{second}")
        self.assertEqual(response.json()["status"], "ok")
        self.assertEqual(self.db.get_profile("habit", "时间")["id"], first)
        self.assertIsNone(self.db.get_profile("goal", "时间"))
        self.assertEqual((await self.client.delete(f"/api/profile/by-id/{second}")).status_code, 404)
        self.assertEqual((await self.client.delete("/api/profile/时间")).json()["status"], "ok")
        self.assertEqual(self.db.get_all_active_profiles(), [])

    async def test_older_extraction_cannot_overwrite_newer_profile(self):
        # The two views share one profile. Complete the newer analysis first.
        started, release = threading.Event(), threading.Event()
        old = {"category": "preference", "key": "称呼", "value": "小王"}
        new = {**old, "value": "小李"}
        def extract(user, _):
            if "小王" in user:
                started.set()
                if not release.wait(5):
                    return {}
                return {"extractions": [old, {**old, "key": "饮料", "value": "茶"}]}
            return {"extractions": [new]}

        persona.extract_memories.side_effect = extract
        try:
            await self.chat("记住叫我小王", "one", "desktop")
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            await self.chat("记住改叫我小李", "two", "default")
            # One worker is blocked, so this barrier runs after the new analysis.
            await asyncio.get_running_loop().run_in_executor(server._background_executor, lambda: None)
            self.assertEqual(self.db.get_profile("preference", "称呼")["value"], "小李")
        finally:
            release.set()
            await asyncio.to_thread(server._background_executor.shutdown)
        self.assertEqual(self.db.get_profile("preference", "称呼")["value"], "小李")
        self.assertEqual(self.db.get_profile("preference", "饮料")["value"], "茶")

    async def test_forget_during_chat_prevents_late_recreation(self):
        record = self.db.upsert_profile("preference", "称呼", "小王")
        persona.extract_memories.return_value = {"extractions": [
            {"category": "preference", "key": "称呼", "value": "小王"},
        ]}
        response = await server.chat(server.ChatRequest(message="记住叫我小王"), AsyncMock())
        stream = response.body_iterator
        self.assertIn("event: meta", await anext(stream))
        result = await self.client.delete(f"/api/profile/by-id/{record}")
        self.assertEqual(result.status_code, 200)
        self.assertIn("event: done", "".join([part async for part in stream]))
        await asyncio.to_thread(server._background_executor.shutdown)
        persona.extract_memories.assert_called_once()
        self.assertIsNone(self.db.get_profile("preference", "称呼"))

    async def test_auto_tts_reports_actual_fallback_format(self):
        self.replace(config, "TTS_BACKEND", "auto")
        self.replace(tts, "_local_tts_available", return_value=True)
        self.replace(tts, "generate_local_tts", side_effect=RuntimeError("simulated"))
        self.replace(tts, "generate_edge_tts", return_value=b"ID3")
        r = await self.client.post("/api/tts", json={"message": "test"})
        self.assertEqual((r.content, r.headers["content-type"]), (b"ID3", "audio/mpeg"))
        self.assertEqual(r.headers["x-jarvis-tts-backend"], "edge-tts")
