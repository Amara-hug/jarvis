"""
Tool execution system — gives Jarvis the ability to act on the computer.

Tools are defined as JSON Schema for the LLM function-calling API,
with corresponding Python functions to execute.
"""

import os
import subprocess
import sys
import platform
import uuid
import time as time_module
from typing import Any

# ── Tool Registry ──────────────────────────────────────────

TOOLS = []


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
    return handler


# ── Tool Handlers ──────────────────────────────────────────

def _find_exe_by_name(name: str) -> str | None:
    """Search for an executable using PowerShell (App Paths registry + PATH)."""
    ps_script = f'''
$ErrorActionPreference = 'SilentlyContinue'
$name = '{name}'

# 1. Search App Paths registry (both 64-bit and 32-bit)
$paths = @(
    'HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\App Paths\\',
    'HKLM:\\Software\\Wow6432Node\\Microsoft\\Windows\\CurrentVersion\\App Paths\\'
)
foreach ($base in $paths) {{
    $items = Get-ChildItem $base -ErrorAction SilentlyContinue
    foreach ($item in $items) {{
        $itemName = $item.PSChildName
        if ($itemName -like "*$name*") {{
            $val = (Get-ItemProperty "$base$itemName" -ErrorAction SilentlyContinue)
            if ($val.'(Default)') {{ $val.'(Default)' }}
            elseif ($val.Path) {{ Join-Path $val.Path $itemName }}
        }}
    }}
}}

# 2. Search Start Menu shortcuts
$startMenu = [Environment]::GetFolderPath('CommonPrograms')
$shortcuts = Get-ChildItem "$startMenu" -Recurse -Filter "*.lnk" -ErrorAction SilentlyContinue
foreach ($sc in $shortcuts) {{
    if ($sc.BaseName -like "*$name*") {{
        $WshShell = New-Object -ComObject WScript.Shell
        $target = $WshShell.CreateShortcut($sc.FullName).TargetPath
        if ($target) {{ $target }}
    }}
}}

# 3. Check PATH
$cmd = (Get-Command "$name.exe" -ErrorAction SilentlyContinue).Source
if ($cmd) {{ $cmd }}
'''
    try:
        CREATE_NO_WINDOW = 0x08000000
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_script],
            capture_output=True, text=True, timeout=3,
            creationflags=CREATE_NO_WINDOW,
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
            subprocess.Popen(f'cmd /c start "" "{protocol}"', shell=True)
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
            subprocess.Popen(f'cmd /c start "" "{fallback}"', shell=True)
            return {"success": True, "message": f"已打开 {app_name}"}
        except Exception as e:
            return {"success": False, "message": f"无法打开 {app_name}: {e}"}

    # ── Step 6: Last resort ──
    try:
        subprocess.Popen(f'cmd /c start "" "{app_name}"', shell=True)
        return {"success": True, "message": f"已尝试打开 {app_name}"}
    except Exception as e:
        return {"success": False, "message": f"无法打开 {app_name}: 应用未找到。请确认路径或尝试从开始菜单手动启动。"}


def _search_web_handler(query: str) -> dict:
    """Open a web search in the default browser."""
    import urllib.parse
    url = f"https://www.google.com/search?q={urllib.parse.quote(query)}"
    try:
        subprocess.Popen(["start", url], shell=True)
        return {"success": True, "message": f"已在浏览器中搜索: {query}"}
    except Exception as e:
        # Fallback: Bing
        try:
            url = f"https://cn.bing.com/search?q={urllib.parse.quote(query)}"
            subprocess.Popen(["start", url], shell=True)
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
            ["powershell", "-Command", "Get-Clipboard"],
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
        encoded = text.replace("'", "''")
        subprocess.run(
            ["powershell", "-Command", f"Set-Clipboard -Value '{encoded}'"],
            capture_output=True, timeout=5,
            creationflags=CREATE_NO_WINDOW,
        )
        return {"success": True, "message": "已复制到剪贴板"}
    except Exception as e:
        return {"success": False, "message": f"写入剪贴板失败: {str(e)}"}


_reminders = []


def _set_timer_handler(duration_seconds: int, message: str = "时间到") -> dict:
    """Set a countdown timer."""
    rid = str(uuid.uuid4())
    fire_at = time_module.time() + duration_seconds
    _reminders.append({"id": rid, "message": message, "fire_at": fire_at, "fired": False})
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
            "region": {"type": "string", "description": "截取区域: 'full' 表示全屏"},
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
        "properties": {"text": {"type": "string", "description": "要写入剪贴板的文本内容"}},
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
            "duration_seconds": {"type": "integer", "description": "倒计时秒数"},
            "message": {"type": "string", "description": "提醒内容"},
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


def execute_tool(name: str, arguments: dict) -> dict:
    """Execute a tool by name with given arguments. Returns result dict."""
    handler = HANDLER_MAP.get(name)
    if not handler:
        return {"success": False, "message": f"未知工具: {name}"}
    try:
        return handler(**arguments)
    except Exception as e:
        return {"success": False, "message": f"执行 {name} 失败: {str(e)}"}
