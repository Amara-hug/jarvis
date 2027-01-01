"""Offline vision checks. Synthetic inputs only, no desktop or external API access."""
import base64
import io
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from PIL import Image

from jarvis import tools, vision
from jarvis.config import config
from jarvis.llm import LLMClient


def picture(size=(130, 64), fmt="PNG"):
    image = Image.new("RGB", size, "white")
    metadata = Image.Exif()
    metadata[270] = "private-description"
    buf = io.BytesIO()
    image.save(buf, format=fmt, exif=metadata)
    return buf.getvalue()


class VisionTests(unittest.TestCase):
    def test_allowed_types_are_normalized_and_metadata_stripped(self):
        for fmt in ("PNG", "JPEG", "WEBP"):
            image = vision.decode(picture((2400, 800), fmt))
            self.assertEqual(image.size, (1920, 640))
            self.assertNotIn(b"private-description", base64.b64decode(vision._jpeg(image)))

    def test_rejects_invalid_images_before_ocr(self):
        for raw in (b"", b"not an image", picture(fmt="BMP"), picture((16001, 1))):
            with self.assertRaises(vision.VisionError):
                vision.decode(raw)
        with patch.object(vision, "MAX_BYTES", 10), self.assertRaises(vision.VisionError):
            vision.decode(picture())

    def test_local_inspection_recognizes_text_and_filters_low_confidence(self):
        with patch.object(vision, "_engine", return_value=([
            [[], "打开项目", 0.96], [[], "noise", 0.13],
        ], [])), patch("httpx.post") as post:
            result = vision.inspect_image(picture())
        self.assertEqual(result["text"], "打开项目")
        self.assertNotIn("private-description", str(result))
        post.assert_not_called()

    def test_local_ocr_unavailable_still_returns_preview(self):
        with patch.object(vision, "_engine", side_effect=ImportError("private-path")):
            result = vision.inspect_image(picture())
        self.assertTrue(result["preview"])
        self.assertIn("OCR", result["warning"])
        self.assertNotIn("private-path", str(result))

    @patch.object(config, "DEEPSEEK_API_KEY", "text-secret")
    def test_separate_providers_and_no_tools_or_history(self):
        def fake_post(*args, **kwargs):
            return httpx.Response(200, request=httpx.Request("POST", args[0]),
                                  json={"choices": [{"message": {"content": "已分析"}}]})
        with patch("httpx.post", side_effect=fake_post) as post, patch.multiple(
            config, VISION_MODEL="multimodal", VISION_BASE_URL="https://example.invalid/v1",
            VISION_API_KEY="image-secret",
        ):
            vision.ask("如何操作？", text="用户校对后的文字")
            text_call = post.call_args
            self.assertTrue(text_call.args[0].startswith(config.DEEPSEEK_BASE_URL))
            request = text_call.kwargs["json"]
            self.assertEqual(len(request["messages"]), 2)
            self.assertNotIn("tools", request)
            self.assertNotIn("image_url", str(request))
            self.assertIn("用户校对后的文字", request["messages"][1]["content"])
            self.assertEqual(vision.ask("图中是什么", image=base64.b64encode(picture()).decode()), "已分析")
            call = post.call_args
            self.assertEqual(call.args[0], "https://example.invalid/v1/chat/completions")
            self.assertEqual(call.kwargs["headers"]["Authorization"], "Bearer image-secret")
            self.assertFalse(call.kwargs["follow_redirects"])
            request = call.kwargs["json"]
            self.assertEqual(request["model"], "multimodal")
            self.assertNotIn("tools", request)
            self.assertNotIn("thinking", request)
            url = request["messages"][1]["content"][1]["image_url"]["url"]
            self.assertTrue(url.startswith("data:image/jpeg;base64,"))
            self.assertNotIn(b"private-description", base64.b64decode(url.split(",")[1]))

    def test_pictures_go_to_deepseek_unless_another_service_is_set(self):
        image = base64.b64encode(picture()).decode()
        reply = httpx.Response(200, request=httpx.Request("POST", "https://example.invalid"),
                               json={"choices": [{"message": {"content": "一只猫"}}]})
        with patch("httpx.post", return_value=reply) as post, patch.multiple(
            config, VISION_MODEL="", VISION_BASE_URL="", VISION_API_KEY="", DEEPSEEK_API_KEY="chat-secret",
        ):
            self.assertEqual(vision.vision_host(), "api.deepseek.com")
            self.assertEqual(vision.ask("图中是什么", image=image), "一只猫")
            self.assertEqual(post.call_args.args[0], config.DEEPSEEK_BASE_URL + "/chat/completions")
            self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer chat-secret")
            request = post.call_args.kwargs["json"]
            self.assertEqual((request["model"], request["thinking"]), ("deepseek-flash", {"type": "disabled"}))
            # A service behind another address may not know this model, and nobody agreed to send pictures there.
            for name, value in (("DEEPSEEK_BASE_URL", "https://proxy.example.invalid/v1"), ("DEEPSEEK_API_KEY", ""),
                                ("VISION_MODEL", "only-the-model")):
                with patch.object(config, name, value):
                    self.assertEqual(vision.vision_host(), "", name)
                    with self.assertRaises(vision.VisionError):
                        vision.ask("图中是什么", image=image)
            self.assertEqual(post.call_count, 1)

    def test_image_service_never_falls_back_or_discloses_errors(self):
        image = base64.b64encode(picture()).decode()
        with patch.multiple(config, VISION_MODEL="vision", VISION_BASE_URL="http://localhost:1234/v1",
                            VISION_API_KEY=""), patch("httpx.post", side_effect=httpx.TimeoutException("secret")) as post:
            with self.assertRaises(vision.VisionError) as error:
                vision.ask("描述", image=image)
            self.assertNotIn("secret", str(error.exception))
            self.assertEqual(post.call_count, 1)
            for url in ("", "http://example.invalid", "https://user:pw@example.invalid", "file:///secret"):
                with patch.object(config, "VISION_BASE_URL", url), self.assertRaises(vision.VisionError):
                    vision.ask("描述", image=image)
            self.assertEqual(post.call_count, 1)

    def test_screen_rejection_and_explicit_second_decision(self):
        self.assertEqual(vision.parse_screen("看看屏幕"), vision.ScreenTask())
        self.assertIsNone(vision.parse_screen("不要截图"))
        task = vision.parse_screen("/screen 这是什么？")
        with patch.object(config, "DEEPSEEK_API_KEY", "test"), patch.object(
            vision, "capture", return_value={"width": 10, "height": 10, "text": "private"}
        ) as capture, patch.object(vision, "ask", return_value="answer") as ask:
            for allow_capture, allow_text in ((False, False), (True, False), (True, True)):
                capture.reset_mock()
                ask.reset_mock()
                events = []
                for item in vision.screen_reply(task, threading.Event(), "r"):
                    events.append(item)
                    if isinstance(item, tuple) and item[0] == "__approval__":
                        approval = item[1]
                        allowed = allow_capture if approval["tool_name"] == "take_screenshot" else allow_text
                        self.assertTrue(tools.resolve_tool_approval(approval["approval_id"], allowed))
                self.assertEqual(capture.call_count, int(allow_capture))
                self.assertEqual(ask.call_count, int(allow_text))
                self.assertEqual(events[-1], ("__done__", "".join(i for i in events if isinstance(i, str))))
                self.assertEqual("private" in events[-1][1], allow_capture)
                self.assertFalse(tools._pending_approvals)

    def test_model_screenshot_call_never_feeds_screen_contents_back(self):
        fn = SimpleNamespace(name="take_screenshot", arguments="{}")
        call = SimpleNamespace(index=0, id="1", function=fn)
        delta = SimpleNamespace(content=None, tool_calls=[call])
        client = LLMClient()
        with patch.object(LLMClient, "client") as api, patch.object(
            vision, "capture", return_value={"text": "secret", "width": 16, "height": 16}
        ):
            api.chat.completions.create.return_value = [SimpleNamespace(choices=[SimpleNamespace(delta=delta)])]
            for item in client.chat_with_tools("system", [], [], request_id="screen"):
                if isinstance(item, tuple) and item[0] == "__approval__":
                    tools.resolve_tool_approval(item[1]["approval_id"], True)
            self.assertEqual(api.chat.completions.create.call_count, 1)
            self.assertNotIn("secret", str(api.chat.completions.create.call_args))
            self.assertIn("secret", item[1])

    def test_cancellation_during_approval_prevents_capture(self):
        cancel = threading.Event()
        with patch.object(vision, "capture") as capture:
            events = vision.screen_reply(vision.ScreenTask(), cancel, "cancel")
            next(events)
            approval = next(events)[1]
            cancel.set()
            tools.resolve_tool_approval(approval["approval_id"], True)
            self.assertEqual(list(events)[-1], ("__cancelled__", ""))
            capture.assert_not_called()
