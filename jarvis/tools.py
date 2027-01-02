"""
Tool execution system — gives Jarvis the ability to act on the computer.

Tools are defined as JSON Schema for the LLM function-calling API,
with corresponding Python functions to execute.
"""

import base64
import hashlib
import json
import subprocess
import uuid
import time as time_module
import threading
import webbrowser
import logging
from dataclasses import dataclass
from collections import OrderedDict
from urllib.parse import quote

from jarvis.apps import NO_WINDOW
from jarvis.config import config
from jarvis.reminders import REPEATS, ReminderError, plan, repeat_label, when_text, workday_note

logger = logging.getLogger(__name__)


SENSITIVE_TOOLS = {"take_screenshot", "read_clipboard", "write_clipboard"}
SIDE_EFFECT_TOOLS = {"open_app", "search_web", "write_clipboard",
                     "set_timer", "set_reminder", "cancel_reminder"}
# Their results may contain text written by strangers, including fake instructions.
UNTRUSTED_TOOLS = {"web_lookup", "read_clipboard"}
# Safe to run without asking even after such a result: no effect, and no arguments to carry text away.
HARMLESS_TOOLS = {"get_system_info", "get_usage"}
CANCELLABLE_TOOLS = {"web_lookup"}
APPROVAL_TIMEOUT = 90
MAX_CLIPBOARD_TEXT = 5000
TOOL_LABELS = {
    "open_app": "打开应用",
    "search_web": "在浏览器中搜索",
    "web_lookup": "联网查询",
    "get_system_info": "读取电脑状态",
    "get_usage": "查询用量和余额",
    "take_screenshot": "识别屏幕文字",
    "read_clipboard": "读取剪贴板",
    "write_clipboard": "写入剪贴板",
    "set_timer": "设置倒计时提醒",
    "set_reminder": "设置提醒",
    "cancel_reminder": "取消提醒",
}
# These requests name the data they expose instead of the tool.
_CONSENT = {
    "take_screenshot": "仅本次截取全屏，在本机识别文字。不会上传图片。",
    "share_screen_text": "把问题和本次识别的全部文字发送给 DeepSeek？不发送图片。",
    "read_clipboard": "读取剪贴板，并把其中的文字发送给 DeepSeek？",
}


@dataclass
class PendingApproval:
    event: threading.Event
    approved: bool | None
    created_at: float
    request_id: str
    tool_name: str


_approval_lock = threading.Lock()
_pending_approvals: dict[str, PendingApproval] = {}


def tool_requires_approval(name: str, after_untrusted: bool = False) -> bool:
    """Once outside text was read, it could be the text that asks for the next action."""
    return name in SENSITIVE_TOOLS or (after_untrusted and name not in HARMLESS_TOOLS)


def create_tool_approval(name: str, arguments: dict, request_id: str) -> dict:
    approval_id = str(uuid.uuid4())
    detail = _CONSENT.get(name)
    if detail is None:
        detail = TOOL_LABELS.get(name, name)
        values = " · ".join(" ".join(str(value).split()) for value in arguments.values())
        if values:
            detail += f"：{values[:80]}{'…' if len(values) > 80 else ''}"
    pending = PendingApproval(
        event=threading.Event(), approved=None, created_at=time_module.monotonic(),
        request_id=request_id, tool_name=name,
    )
    with _approval_lock:
        _pending_approvals[approval_id] = pending
    return {
        "approval_id": approval_id,
        "request_id": request_id,
        "tool_name": name,
        "title": "需要你的确认",
        "detail": detail,
        "expires_in": APPROVAL_TIMEOUT,
    }


def resolve_tool_approval(approval_id: str, approved: bool) -> bool:
    with _approval_lock:
        pending = _pending_approvals.get(approval_id)
        if (not pending or pending.event.is_set()
                or time_module.monotonic() >= pending.created_at + APPROVAL_TIMEOUT):
            return False
        pending.approved = bool(approved)
        pending.event.set()
    return True


def wait_for_tool_approval(approval_id: str, cancel_event=None,
                           timeout: float = APPROVAL_TIMEOUT) -> bool:
    deadline = time_module.monotonic() + timeout
    try:
        while time_module.monotonic() < deadline:
            with _approval_lock:
                pending = _pending_approvals.get(approval_id)
            if not pending:
                return False
            remaining = min(deadline, pending.created_at + APPROVAL_TIMEOUT) - time_module.monotonic()
            if remaining <= 0:
                return False
            if pending.event.wait(timeout=min(0.25, remaining)):
                return bool(pending.approved)
            if cancel_event and cancel_event.is_set():
                return False
        return False
    finally:
        with _approval_lock:
            _pending_approvals.pop(approval_id, None)

# ── Tool Registry ──────────────────────────────────────────

TOOLS = []
TOOL_SCHEMAS = {}
HANDLER_MAP = {}


def register(name: str, description: str, parameters: dict, handler: callable):
    """Register a tool with its JSON Schema and handler function."""
    TOOLS.append({
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": parameters,
        },
    })
    TOOL_SCHEMAS[name] = parameters
    HANDLER_MAP[name] = handler
    return handler


def available_tools() -> list[dict]:
    """Only offer the web lookup if the configured service provides it."""
    return [tool for tool in TOOLS if config.CAN_LOOK_UP or tool["function"]["name"] != "web_lookup"]


def _validate_arguments(name: str, arguments: dict) -> str | None:
    schema = TOOL_SCHEMAS.get(name)
    if schema is None:
        return None
    if not isinstance(arguments, dict):
        return "工具参数必须是对象"
    properties = schema.get("properties", {})
    for required in schema.get("required", []):
        if required not in arguments:
            return f"缺少参数: {required}"
    unexpected = set(arguments) - set(properties)
    if unexpected:
        return f"不支持的参数: {', '.join(sorted(unexpected))}"
    for key, value in arguments.items():
        spec = properties.get(key, {})
        expected = spec.get("type")
        if expected == "string" and not isinstance(value, str):
            return f"参数 {key} 必须是字符串"
        if expected == "integer" and (not isinstance(value, int) or isinstance(value, bool)):
            return f"参数 {key} 必须是整数"
        if isinstance(value, str) and len(value) > spec.get("maxLength", 100000):
            return f"参数 {key} 过长"
        if "enum" in spec and value not in spec["enum"]:
            return f"参数 {key} 只能是: {', '.join(spec['enum'])}"
        if isinstance(value, int):
            if "minimum" in spec and value < spec["minimum"]:
                return f"参数 {key} 小于允许范围"
            if "maximum" in spec and value > spec["maximum"]:
                return f"参数 {key} 超出允许范围"
    return None


# ── Tool Handlers ──────────────────────────────────────────

def _open_app_handler(app_name: str) -> dict:
    from jarvis.apps import open_app
    return open_app(app_name)


def _search_web_handler(query: str) -> dict:
    """Open a web search in the default browser."""
    url = config.SEARCH_URL.replace("{query}", quote(query.strip(), safe=""))
    try:
        opened = webbrowser.open(url)
    except Exception:
        logger.exception("Opening the browser failed")
        opened = False
    if not opened:
        return {"success": False, "message": "无法打开默认浏览器。"}
    return {"success": True, "message": f"已在浏览器中打开搜索页: {query}。你看不到搜索结果，不要描述结果内容。"}


def _web_lookup_handler(question: str, cancel_event=None) -> dict:
    from jarvis.web_lookup import lookup
    return lookup(question, cancel_event)


def _get_system_info_handler() -> dict:
    from jarvis.system_info import system_info
    return {"success": True, "message": system_info()}


def _get_usage_handler() -> dict:
    from jarvis.usage import report
    return {"success": True, "message": report()}


def _take_screenshot_handler(region: str = "full") -> dict:
    """Only return local OCR. Never put screenshot pixels into a tool result."""
    if region != "full":
        return {"success": False, "message": "仅支持全屏截图。"}
    from jarvis.vision import capture
    return capture()


def _clipboard(script: str, data: str = "") -> str:
    """Exchange base64 with PowerShell. The console code page would lose emoji and other scripts."""
    result = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", "$ErrorActionPreference='Stop';" + script],
        input=base64.b64encode(data.encode("utf-8", "replace")).decode("ascii"),
        text=True, capture_output=True, timeout=10, creationflags=NO_WINDOW, check=True,
    )
    return base64.b64decode(result.stdout.strip()).decode("utf-8", "replace")


def _read_clipboard_handler() -> dict:
    """Read text content from clipboard via PowerShell."""
    try:
        text = _clipboard("$t=Get-Clipboard -Raw;"
                          "if($t){[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($t))}").strip()
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        return {"success": False, "message": f"读取剪贴板失败（{type(e).__name__}）", "text": ""}
    if not text:
        return {"success": True, "message": "剪贴板里没有文字", "text": ""}
    message = f"剪贴板共 {len(text)} 字"
    if len(text) > MAX_CLIPBOARD_TEXT:
        message += f"，只读取了前 {MAX_CLIPBOARD_TEXT} 字"
    return {"success": True, "message": message, "text": text[:MAX_CLIPBOARD_TEXT]}


def _write_clipboard_handler(text: str) -> dict:
    """Write text to clipboard via PowerShell."""
    try:
        _clipboard("$b=[Console]::In.ReadToEnd();"
                   "Set-Clipboard -Value ([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($b)))",
                   text)
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        return {"success": False, "message": f"写入剪贴板失败（{type(e).__name__}）"}
    return {"success": True, "message": "已复制到剪贴板"}


def _save_reminder(message: str, fire_at: float, repeat: str = "") -> dict:
    from jarvis.memory.long_term import long_term

    message = message.strip()[:500] or "时间到"
    reminder_id = long_term.create_reminder(message, fire_at, repeat)
    now = time_module.time()
    when = when_text(fire_at, now)
    if repeat:
        when = f"{repeat_label(repeat, fire_at)}，下一次是 {when}"
    if repeat == "weekdays":
        when += workday_note(now, fire_at)
    if repeat in {"monthly:29", "monthly:30", "monthly:31"}:
        when += "。没有这一天的月份会改在当月最后一天提醒"
    return {"success": True, "message": f"提醒已设置: {when}", "reminder_id": reminder_id}


def _set_timer_handler(duration_seconds: int, message: str = "时间到") -> dict:
    """Set a countdown timer."""
    return _save_reminder(message, time_module.time() + duration_seconds)


def _set_reminder_handler(at: str, message: str, repeat: str = "none") -> dict:
    """Set a reminder at a local date and time, optionally repeating."""
    try:
        fire_at, rule = plan(at, "" if repeat == "none" else repeat, time_module.time())
    except ReminderError as e:
        return {"success": False, "message": str(e)}
    return _save_reminder(message, fire_at, rule)


def _cancel_reminder_handler(keyword: str) -> dict:
    """Cancel only a unique match. The model never receives the texts of other reminders."""
    from jarvis.memory.long_term import long_term

    found = long_term.match_reminders(keyword)
    if not found:
        return {"success": False, "message": f"没有找到包含“{keyword}”的待提醒事项。"}
    if len(found) > 1:
        return {"success": False,
                "message": f"有 {len(found)} 条提醒包含“{keyword}”，没有取消。请用户说得更具体，或在提醒面板中选择。"}
    row = found[0]
    if not long_term.cancel_reminder(row["id"]):
        return {"success": False, "message": "这条提醒刚刚已触发或取消。"}
    when = when_text(row["fire_at"], time_module.time())
    if row["repeat"]:
        when = f"{repeat_label(row['repeat'], row['fire_at'])}重复，下一次原定 {when}"
    return {"success": True, "message": f"已取消提醒（{when}）"}


# ── Register Tools ─────────────────────────────────────────

register(
    name="open_app",
    description="在用户的电脑上打开一个软件或应用程序。可以打开记事本、计算器、浏览器、VS Code、设置等。",
    parameters={
        "type": "object",
        "properties": {
            "app_name": {
                "type": "string",
                "maxLength": 160,
                "description": "要打开的应用程序名称或路径，例如: 记事本、计算器、edge、vscode、设置",
            },
        },
        "required": ["app_name"],
    },
    handler=_open_app_handler,
)

register(
    name="search_web",
    description="在用户的浏览器里打开一个搜索页。仅在用户明确要求打开浏览器或自己查看网页时使用。你看不到搜索结果。",
    parameters={
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "maxLength": 500,
                "description": "搜索关键词",
            },
        },
        "required": ["query"],
    },
    handler=_search_web_handler,
)

register(
    name="web_lookup",
    description="联网查询并返回带来源的答案。涉及天气、新闻、价格、比赛、政策、版本等会变化的事实，或用户要求联网、给出网址时使用。一次写全要查的内容，不要包含与问题无关的个人信息。",
    parameters={
        "type": "object",
        "properties": {
            "question": {
                "type": "string",
                "maxLength": 1000,
                "description": "一个完整、独立的问题，写明地点和日期，例如: 上海 2026 年 1 月 31 日的天气",
            },
        },
        "required": ["question"],
    },
    handler=_web_lookup_handler,
)

register(
    name="get_system_info",
    description="读取当前电脑的状态：系统版本、处理器和内存占用、系统盘剩余空间、电池和已运行时间。",
    parameters={
        "type": "object",
        "properties": {},
        "required": [],
    },
    handler=_get_system_info_handler,
)

register(
    name="get_usage",
    description="查询你（Jarvis）使用 DeepSeek 花了多少钱，以及账户还剩多少余额。与用户自己的消费无关。",
    parameters={"type": "object", "properties": {}, "required": []},
    handler=_get_usage_handler,
)

register(
    name="take_screenshot",
    description="经过用户确认后，仅在本机识别当前屏幕文字。该操作独占本轮回复，不能同时调用其他工具。当用户询问'屏幕上有什么'、'帮我看看这个'、'当前窗口是什么'时使用。",
    parameters={
        "type": "object",
        "properties": {
            "region": {"type": "string", "maxLength": 20, "description": "截取区域: 'full' 表示全屏"},
        },
        "required": [],
    },
    handler=_take_screenshot_handler,
)

register(
    name="read_clipboard",
    description="读取剪贴板中的文本内容。当用户说'剪贴板里有什么'、'帮我看看复制的内容'时使用。",
    parameters={"type": "object", "properties": {}, "required": []},
    handler=_read_clipboard_handler,
)

register(
    name="write_clipboard",
    description="将文本写入剪贴板。当用户说'复制这个'、'把这个放到剪贴板'时使用。",
    parameters={
        "type": "object",
        "properties": {"text": {"type": "string", "maxLength": 100000, "description": "要写入剪贴板的文本内容"}},
        "required": ["text"],
    },
    handler=_write_clipboard_handler,
)

register(
    name="set_timer",
    description="设置一个倒计时提醒。当用户说'X分钟后提醒我...'、'X秒后告诉我...'时使用。指定了几点或日期时改用 set_reminder。",
    parameters={
        "type": "object",
        "properties": {
            "duration_seconds": {"type": "integer", "minimum": 1, "maximum": 31536000, "description": "倒计时秒数"},
            "message": {"type": "string", "maxLength": 500, "description": "提醒内容"},
        },
        "required": ["duration_seconds", "message"],
    },
    handler=_set_timer_handler,
)


register(
    name="set_reminder",
    description="在指定的日期和时间提醒，可以重复。当用户说'明天早上八点提醒我...'、'每天九点提醒我...'、'工作日...'时使用。根据当前时间换算出具体日期。用户没有说明时间时先询问。",
    parameters={
        "type": "object",
        "properties": {
            "at": {"type": "string", "maxLength": 32,
                   "description": "本地时间，格式 YYYY-MM-DD HH:MM，24 小时制。重复提醒填第一次的时间"},
            "message": {"type": "string", "maxLength": 500, "description": "提醒内容"},
            "repeat": {"type": "string", "enum": ["none", *REPEATS],
                       "description": "none 不重复，daily 每天，weekdays 工作日，自动避开法定节假日，包含调休上班日，weekly 每周，monthly 每月"},
        },
        "required": ["at", "message"],
    },
    handler=_set_reminder_handler,
)

register(
    name="cancel_reminder",
    description="取消一条还没有触发的提醒，重复提醒会整个停止。只有唯一匹配时才会取消。",
    parameters={
        "type": "object",
        "properties": {
            "keyword": {"type": "string", "maxLength": 100, "description": "提醒内容中的关键词，例如: 喝水"},
        },
        "required": ["keyword"],
    },
    handler=_cancel_reminder_handler,
)


# ── Execution ──────────────────────────────────────────────

_tool_cache_lock = threading.Lock()
_tool_result_cache: OrderedDict[str, dict] = OrderedDict()
_tool_inflight: dict[str, threading.Event] = {}


def execute_tool(name: str, arguments: dict, request_id: str | None = None,
                 tool_call_id: str | None = None,
                 approval_granted: bool = False, conversation_id: str = "default",
                 cancel_event=None) -> dict:
    """Run side effects once per logical action, even when a retry changes call IDs.

    Frontend reconnects and model retries can replay a tool call. The
    idempotency cache prevents launching an app, writing the clipboard, or
    creating a timer twice for the same logical request.
    """
    started_at = time_module.perf_counter()
    handler = HANDLER_MAP.get(name)
    if not handler:
        return {"success": False, "message": f"未知工具: {name}"}
    validation_error = _validate_arguments(name, arguments)
    if validation_error:
        return {"success": False, "message": validation_error}
    if tool_requires_approval(name) and not approval_granted:
        return {"success": False, "message": "敏感操作尚未获得用户确认"}
    if name in CANCELLABLE_TOOLS:
        arguments = {**arguments, "cancel_event": cancel_event}

    cache_key = None
    owner = True
    wait_event = None
    if request_id and tool_call_id and name != "take_screenshot":
        identity = arguments if name in SIDE_EFFECT_TOOLS else tool_call_id
        key_data = json.dumps([conversation_id, request_id, name, identity],
                              sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        cache_key = hashlib.sha256(key_data.encode("utf-8")).hexdigest()
        if name in SIDE_EFFECT_TOOLS:
            from jarvis.memory.long_term import long_term
            persisted = long_term.get_tool_result(cache_key)
            if persisted is not None:
                return persisted
        with _tool_cache_lock:
            cached = _tool_result_cache.get(cache_key)
            if cached is not None:
                _tool_result_cache.move_to_end(cache_key)
                return dict(cached)
            wait_event = _tool_inflight.get(cache_key)
            if wait_event is None:
                wait_event = threading.Event()
                _tool_inflight[cache_key] = wait_event
            else:
                owner = False

    if not owner and wait_event:
        wait_event.wait(timeout=30)
        with _tool_cache_lock:
            cached = _tool_result_cache.get(cache_key)
            if cached is not None:
                return dict(cached)
        return {"success": False, "message": f"工具 {name} 的重复请求等待超时"}

    try:
        result = handler(**arguments)
    except Exception:
        # The model reads this result. Details such as private paths stay in the log.
        logger.exception("Tool %s failed", name)
        result = {"success": False, "message": f"执行 {name} 失败，详情已写入 jarvis.log。"}

    if cache_key and wait_event:
        if name in SIDE_EFFECT_TOOLS:
            try:
                long_term.save_tool_result(cache_key, name, result)
            except Exception:
                # The handler already ran. Release duplicate callers with its result.
                logger.exception("Failed to persist tool result for %s", name)
        with _tool_cache_lock:
            _tool_result_cache[cache_key] = dict(result)
            _tool_result_cache.move_to_end(cache_key)
            while len(_tool_result_cache) > 128:
                _tool_result_cache.popitem(last=False)
            _tool_inflight.pop(cache_key, None)
            wait_event.set()
    from jarvis.diagnostics import record_metric
    record_metric("tool", started_at, bool(result.get("success")), name)
    logger.info("tool name=%s request_id=%s success=%s",
                name, request_id or "none", bool(result.get("success")))
    return result
