"""
Tool execution system — gives Jarvis the ability to act on the computer.

Tools are defined as JSON Schema for the LLM function-calling API,
with corresponding Python functions to execute.
"""

import hashlib
import json
import os
import subprocess
import sys
import platform
import uuid
import time as time_module
import threading
import webbrowser
import logging
from dataclasses import dataclass
from collections import OrderedDict
from typing import Any

logger = logging.getLogger(__name__)


SENSITIVE_TOOLS = {"take_screenshot", "read_clipboard", "write_clipboard"}
SIDE_EFFECT_TOOLS = {"open_app", "search_web", "write_clipboard", "set_timer"}
APPROVAL_TIMEOUT = 90


@dataclass
class PendingApproval:
    event: threading.Event
    approved: bool | None
    created_at: float
    request_id: str
    tool_name: str


_approval_lock = threading.Lock()
_pending_approvals: dict[str, PendingApproval] = {}


def tool_requires_approval(name: str) -> bool:
    return name in SENSITIVE_TOOLS


def create_tool_approval(name: str, arguments: dict, request_id: str) -> dict:
    approval_id = str(uuid.uuid4())
    labels = {
        "take_screenshot": "查看当前屏幕内容",
        "read_clipboard": "读取剪贴板内容",
        "write_clipboard": "修改剪贴板内容",
    }
    detail = labels.get(name, name)
    if name == "write_clipboard":
        text = str(arguments.get("text", ""))
        preview = text.replace("\n", " ")[:80]
        detail = f"写入剪贴板：{preview}{'…' if len(text) > 80 else ''}"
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
    return handler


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
        if isinstance(value, int):
            if "minimum" in spec and value < spec["minimum"]:
                return f"参数 {key} 小于允许范围"
            if "maximum" in spec and value > spec["maximum"]:
                return f"参数 {key} 超出允许范围"
    return None


# ── Tool Handlers ──────────────────────────────────────────

def _find_exe_by_name(name: str) -> str | None:
    """Search for an executable using PowerShell (App Paths registry + PATH)."""
    ps_script = '''
$ErrorActionPreference = 'SilentlyContinue'
$name = $env:JARVIS_APP_QUERY

# 1. Search App Paths registry (both 64-bit and 32-bit)
$paths = @(
    'HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\App Paths\\',
    'HKLM:\\Software\\Wow6432Node\\Microsoft\\Windows\\CurrentVersion\\App Paths\\'
)
foreach ($base in $paths) {
    $items = Get-ChildItem $base -ErrorAction SilentlyContinue
    foreach ($item in $items) {
        $itemName = $item.PSChildName
        if ($itemName -like "*$name*") {
            $val = (Get-ItemProperty "$base$itemName" -ErrorAction SilentlyContinue)
            if ($val.'(Default)') { $val.'(Default)' }
            elseif ($val.Path) { Join-Path $val.Path $itemName }
        }
    }
}

# 2. Search Start Menu shortcuts
$startMenu = [Environment]::GetFolderPath('CommonPrograms')
$shortcuts = Get-ChildItem "$startMenu" -Recurse -Filter "*.lnk" -ErrorAction SilentlyContinue
foreach ($sc in $shortcuts) {
    if ($sc.BaseName -like "*$name*") {
        $WshShell = New-Object -ComObject WScript.Shell
        $target = $WshShell.CreateShortcut($sc.FullName).TargetPath
        if ($target) { $target }
    }
}

# 3. Check PATH
$cmd = (Get-Command "$name.exe" -ErrorAction SilentlyContinue).Source
if ($cmd) { $cmd }
'''
    try:
        CREATE_NO_WINDOW = 0x08000000
        env = os.environ.copy()
        env["JARVIS_APP_QUERY"] = name[:160]
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_script],
            capture_output=True, text=True, timeout=3,
            creationflags=CREATE_NO_WINDOW,
            env=env,
        )
        lines = [l.strip() for l in result.stdout.splitlines() if l.strip()]
        if lines:
            return lines[0]
    except Exception:
        pass
    return None


def _open_app_handler(app_name: str) -> dict:
    """Open an application by name or path on Windows."""
    import shutil

    key = app_name.lower().strip()

    # Explicit executable/shortcut paths are allowed, but command scripts are not.
    direct_path = os.path.abspath(os.path.expandvars(app_name.strip().strip('"')))
    if os.path.isfile(direct_path) and os.path.splitext(direct_path)[1].lower() in {".exe", ".com", ".lnk"}:
        try:
            os.startfile(direct_path)
            return {"success": True, "message": f"已打开 {app_name}"}
        except Exception as e:
            return {"success": False, "message": f"无法启动 {app_name}: {e}"}

    # Known install paths for apps that might not be in PATH or registry
    _COMMON_PATHS = [
        # QQ Music
        ("qq音乐", "C:/Program Files (x86)/Tencent/QQMusic/QQMusic.exe"),
        ("qq音乐", "C:/Program Files/Tencent/QQMusic/QQMusic.exe"),
        ("qqmusic", "C:/Program Files (x86)/Tencent/QQMusic/QQMusic.exe"),
        ("qqmusic", "C:/Program Files/Tencent/QQMusic/QQMusic.exe"),
        # NetEase Cloud Music
        ("网易云音乐", "C:/Program Files (x86)/NetEase/CloudMusic/cloudmusic.exe"),
        ("网易云", "C:/Program Files (x86)/NetEase/CloudMusic/cloudmusic.exe"),
        # QQ
        ("qq", "C:/Program Files (x86)/Tencent/QQ/Bin/QQ.exe"),
        ("qq", "C:/Program Files/Tencent/QQ/Bin/QQ.exe"),
        ("腾讯qq", "C:/Program Files (x86)/Tencent/QQ/Bin/QQ.exe"),
        # WeChat
        ("微信", "C:/Program Files (x86)/Tencent/WeChat/WeChat.exe"),
        ("微信", "C:/Program Files/Tencent/WeChat/WeChat.exe"),
        ("wechat", "C:/Program Files (x86)/Tencent/WeChat/WeChat.exe"),
        # DingTalk
        ("钉钉", "C:/Program Files (x86)/DingDing/Dingtalk.exe"),
        ("钉钉", "C:/Users/15235/AppData/Local/DingTalk/DingTalk.exe"),
        # WPS
        ("wps", "C:/Program Files (x86)/Kingsoft/WPS Office/wps.exe"),
        ("wps", "C:/Program Files/Kingsoft/WPS Office/wps.exe"),
        # Steam
        ("steam", "C:/Program Files (x86)/Steam/Steam.exe"),
    ]

    # Protocol-only handlers (system/browser features with no exe)
    _PROTOCOLS = {
        "设置": "ms-settings:", "settings": "ms-settings:",
        "edge": "microsoft-edge:", "浏览器": "microsoft-edge:",
    }

    # Known exe names
    _EXE_MAP = {
        # 系统工具
        "记事本": "notepad.exe", "notepad": "notepad.exe",
        "计算器": "calc.exe", "calculator": "calc.exe",
        "画图": "mspaint.exe", "mspaint": "mspaint.exe",
        "cmd": "cmd.exe", "终端": "cmd.exe", "terminal": "cmd.exe",
        "powershell": "powershell.exe",
        "资源管理器": "explorer.exe", "explorer": "explorer.exe", "文件管理器": "explorer.exe",
        "任务管理器": "taskmgr.exe", "task manager": "taskmgr.exe",
        "控制面板": "control.exe", "control panel": "control.exe",
        # 浏览器
        "chrome": "chrome.exe", "google chrome": "chrome.exe",
        "firefox": "firefox.exe",
        # 开发工具
        "vscode": "code.exe", "visual studio code": "code.exe", "vs code": "code.exe",
        "visual studio": "devenv.exe",
        # 音乐
        "spotify": "spotify.exe",
        # 社交
        "微信": "wechat.exe", "wechat": "wechat.exe",
        "钉钉": "dingtalk.exe", "dingtalk": "dingtalk.exe",
        "飞书": "feishu.exe", "feishu": "feishu.exe", "lark": "feishu.exe",
        "telegram": "telegram.exe",
        # 办公
        "wps": "wps.exe", "word": "winword.exe", "excel": "excel.exe",
        "powerpoint": "powerpnt.exe", "ppt": "powerpnt.exe",
        "outlook": "outlook.exe", "邮箱": "outlook.exe",
        "便签": "stikynot.exe", "sticky notes": "stikynot.exe",
        # 其他
        "截图工具": "snippingtool.exe", "截图": "snippingtool.exe",
        "远程桌面": "mstsc.exe", "rdp": "mstsc.exe",
        "steam": "steam.exe",
        # 视频
        "potplayer": "potplayer.exe", "vlc": "vlc.exe",
    }

    # ── Step 1: Check known common paths ──
    for (map_key, path) in _COMMON_PATHS:
        if map_key == key and os.path.isfile(path):
            try:
                subprocess.Popen([path], shell=False)
                return {"success": True, "message": f"已打开 {app_name}"}
            except Exception as e:
                return {"success": False, "message": f"无法启动 {app_name}: {e}"}

    # ── Step 2: Check exe map + shutil.which ──
    exe_name = _EXE_MAP.get(key, key if key.endswith('.exe') else f"{key}.exe")
    found = shutil.which(exe_name)
    if found:
        try:
            subprocess.Popen([found], shell=False)
            return {"success": True, "message": f"已打开 {app_name}"}
        except Exception as e:
            return {"success": False, "message": f"无法启动 {app_name}: {e}"}

    # ── Step 3: PowerShell deep search ──
    found = _find_exe_by_name(key)
    if found:
        try:
            subprocess.Popen([found], shell=False)
            return {"success": True, "message": f"已打开 {app_name}"}
        except Exception as e:
            return {"success": False, "message": f"无法启动 {app_name}: {e}"}

    # ── Step 4: Protocol handler ──
    protocol = _PROTOCOLS.get(key)
    if protocol:
        try:
            os.startfile(protocol)
            return {"success": True, "message": f"已打开 {app_name}"}
        except Exception as e:
            return {"success": False, "message": f"无法打开 {app_name}: {e}"}

    # ── Step 5: Protocol handler for music/chat apps (try protocol as fallback) ──
    _FALLBACK_PROTOCOLS = {
        "qq音乐": "qqmusic://", "qqmusic": "qqmusic://",
        "网易云音乐": "orpheus://", "网易云": "orpheus://",
        "酷狗": "kugou://", "酷狗音乐": "kugou://",
        "qq": "tencent://", "腾讯qq": "tencent://",
        "腾讯视频": "tenvideo://", "爱奇艺": "iqiyi://",
        "bilibili": "bilibili://", "哔哩哔哩": "bilibili://",
    }
    fallback = _FALLBACK_PROTOCOLS.get(key)
    if fallback:
        try:
            os.startfile(fallback)
            return {"success": True, "message": f"已打开 {app_name}"}
        except Exception as e:
            return {"success": False, "message": f"无法打开 {app_name}: {e}"}

    # Never pass model-provided text to a command shell as a fallback.
    return {"success": False, "message": f"无法打开 {app_name}: 应用未找到。请确认名称或提供 .exe 路径。"}


def _search_web_handler(query: str) -> dict:
    """Open a web search in the default browser."""
    import urllib.parse
    url = f"https://www.google.com/search?q={urllib.parse.quote(query)}"
    try:
        if not webbrowser.open(url):
            raise RuntimeError("default browser rejected the URL")
        return {"success": True, "message": f"已在浏览器中搜索: {query}"}
    except Exception as e:
        # Fallback: Bing
        try:
            url = f"https://cn.bing.com/search?q={urllib.parse.quote(query)}"
            if not webbrowser.open(url):
                raise RuntimeError("default browser rejected the URL")
            return {"success": True, "message": f"已在浏览器中搜索: {query}"}
        except Exception:
            return {"success": False, "message": f"搜索失败: {str(e)}"}


def _get_system_info_handler() -> dict:
    """Get basic system information."""
    return {
        "success": True,
        "message": {
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "python": sys.version.split()[0],
        }
    }


def _take_screenshot_handler(region: str = "full") -> dict:
    """Capture screen and return base64-encoded image data."""
    try:
        import base64
        import io
        from PIL import ImageGrab
        img = ImageGrab.grab()
        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        img_bytes = buf.getvalue()
        img_b64 = base64.b64encode(img_bytes).decode("utf-8")
        return {
            "success": True,
            "message": "屏幕截图已获取",
            "image_base64": img_b64,
            "width": img.width,
            "height": img.height,
        }
    except Exception as e:
        return {"success": False, "message": f"截图失败: {str(e)}"}


def _read_clipboard_handler() -> dict:
    """Read text content from clipboard via PowerShell."""
    try:
        CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command", "Get-Clipboard"],
            capture_output=True, text=True, timeout=5,
            creationflags=CREATE_NO_WINDOW,
        )
        text = result.stdout.strip()
        if not text:
            return {"success": True, "message": "剪贴板为空", "text": ""}
        if len(text) > 5000:
            text = text[:5000] + "...(内容已截断)"
        return {"success": True, "message": f"剪贴板内容({len(text)}字): {text[:200]}...", "text": text}
    except Exception as e:
        return {"success": False, "message": f"读取剪贴板失败: {str(e)}", "text": ""}


def _write_clipboard_handler(text: str) -> dict:
    """Write text to clipboard via PowerShell."""
    try:
        CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
        subprocess.run(
            ["powershell", "-NoProfile", "-Command", "$input | Set-Clipboard"],
            input=text, text=True, capture_output=True, timeout=5,
            creationflags=CREATE_NO_WINDOW,
            check=True,
        )
        return {"success": True, "message": "已复制到剪贴板"}
    except Exception as e:
        return {"success": False, "message": f"写入剪贴板失败: {str(e)}"}


def _set_timer_handler(duration_seconds: int, message: str = "时间到") -> dict:
    """Set a countdown timer."""
    from jarvis.memory.long_term import long_term

    duration_seconds = int(duration_seconds)
    if duration_seconds < 1 or duration_seconds > 365 * 24 * 60 * 60:
        return {"success": False, "message": "提醒时长必须在 1 秒到 365 天之间"}
    message = (message or "时间到").strip()[:500]
    fire_at = time_module.time() + duration_seconds
    rid = long_term.create_reminder(message, fire_at)
    return {"success": True, "message": f"计时器已设置: {duration_seconds}秒后提醒", "reminder_id": rid}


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
    description="在浏览器中搜索某个关键词或问题。当用户询问实时信息或需要查阅资料时使用。",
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
    name="get_system_info",
    description="获取当前电脑的基本系统信息，如操作系统版本等。",
    parameters={
        "type": "object",
        "properties": {},
        "required": [],
    },
    handler=_get_system_info_handler,
)

register(
    name="take_screenshot",
    description="截取当前电脑屏幕，查看屏幕上显示的内容。当用户询问'屏幕上有什么'、'帮我看看这个'、'当前窗口是什么'时使用。",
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
    description="设置一个倒计时提醒。当用户说'提醒我X分钟后...'、'X秒后告诉我...'时使用。",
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


# ── Execution ──────────────────────────────────────────────

HANDLER_MAP = {
    "open_app": _open_app_handler,
    "search_web": _search_web_handler,
    "get_system_info": _get_system_info_handler,
    "take_screenshot": _take_screenshot_handler,
    "read_clipboard": _read_clipboard_handler,
    "write_clipboard": _write_clipboard_handler,
    "set_timer": _set_timer_handler,
}


_tool_cache_lock = threading.Lock()
_tool_result_cache: OrderedDict[str, dict] = OrderedDict()
_tool_inflight: dict[str, threading.Event] = {}


def execute_tool(name: str, arguments: dict, request_id: str | None = None,
                 tool_call_id: str | None = None,
                 approval_granted: bool = False, conversation_id: str = "default") -> dict:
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

    cache_key = None
    owner = True
    wait_event = None
    if request_id and tool_call_id:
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
    except Exception as e:
        result = {"success": False, "message": f"执行 {name} 失败: {str(e)}"}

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
