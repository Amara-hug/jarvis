import unittest
from unittest.mock import patch

from jarvis import tools


class ToolExecutionTests(unittest.TestCase):
    def test_request_scoped_idempotency(self):
        calls = []

        def handler(value):
            calls.append(value)
            return {"success": True, "value": value}

        tools.HANDLER_MAP["test_idempotent"] = handler
        try:
            first = tools.execute_tool(
                "test_idempotent", {"value": 7}, "request-1", "call-1"
            )
            second = tools.execute_tool(
                "test_idempotent", {"value": 999}, "request-1", "call-1"
            )
            self.assertEqual(first, second)
            self.assertEqual(calls, [7])
        finally:
            tools.HANDLER_MAP.pop("test_idempotent", None)
            with tools._tool_cache_lock:
                tools._tool_result_cache.clear()
                tools._tool_inflight.clear()

    def test_sensitive_tool_is_blocked_without_approval(self):
        with patch.dict(
            tools.HANDLER_MAP,
            {"read_clipboard": lambda: {"success": True, "text": "secret"}},
        ):
            result = tools.execute_tool("read_clipboard", {})
        self.assertFalse(result["success"])

    def test_sensitive_tool_runs_after_approval(self):
        with patch.dict(
            tools.HANDLER_MAP,
            {"read_clipboard": lambda: {"success": True, "text": "allowed"}},
        ):
            result = tools.execute_tool(
                "read_clipboard", {}, approval_granted=True
            )
        self.assertEqual(result, {"success": True, "text": "allowed"})

    def test_approval_lifecycle(self):
        approval = tools.create_tool_approval(
            "take_screenshot", {"region": "full"}, "request-approval"
        )
        approval_id = approval["approval_id"]
        try:
            self.assertTrue(tools.resolve_tool_approval(approval_id, True))
            self.assertFalse(tools.resolve_tool_approval(approval_id, False))
            self.assertTrue(tools.wait_for_tool_approval(approval_id, timeout=0.1))
            self.assertFalse(tools.resolve_tool_approval(approval_id, True))
        finally:
            with tools._approval_lock:
                tools._pending_approvals.pop(approval_id, None)


if __name__ == "__main__":
    unittest.main()
