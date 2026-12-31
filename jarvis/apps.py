"""Open installed Windows applications by name.

Text from the model is only compared with the names of installed programs. It is
never passed to a shell, and nothing starts on a vague match.
"""

import base64
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
from dataclasses import dataclass
from time import monotonic

logger = logging.getLogger(__name__)

NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
CACHE_SECONDS = 600
MAX_SUGGESTIONS = 5

# Windows' own tools. The first program that exists is used.
_BUILTIN = {
    "记事本": ("notepad.exe",), "notepad": ("notepad.exe",),
    "计算器": ("calc.exe",), "calculator": ("calc.exe",),
    "画图": ("mspaint.exe",), "mspaint": ("mspaint.exe",),
    "命令提示符": ("cmd.exe",), "cmd": ("cmd.exe",),
    "终端": ("wt.exe", "cmd.exe"), "terminal": ("wt.exe", "cmd.exe"),
    "powershell": ("powershell.exe",),
    "资源管理器": ("explorer.exe",), "文件管理器": ("explorer.exe",),
    "文件资源管理器": ("explorer.exe",), "explorer": ("explorer.exe",),
    "任务管理器": ("taskmgr.exe",), "taskmanager": ("taskmgr.exe",),
    "控制面板": ("control.exe",), "controlpanel": ("control.exe",),
    "远程桌面": ("mstsc.exe",), "rdp": ("mstsc.exe",),
}
_SETTINGS = {
    "设置": "ms-settings:", "系统设置": "ms-settings:", "settings": "ms-settings:",
    "浏览器": "microsoft-edge:", "edge": "microsoft-edge:", "microsoftedge": "microsoft-edge:",
}
# Different names of one application, as spoken, in the Start menu or as a program file.
_SAME_APP = (
    ("微信", "weixin", "wechat"),
    ("qq", "腾讯qq"),
    ("qq音乐", "qqmusic"),
    ("网易云音乐", "网易云", "cloudmusic"),
    ("酷狗音乐", "酷狗", "kugou"),
    ("钉钉", "dingtalk"),
    ("飞书", "feishu", "lark"),
    ("企业微信", "wecom", "wxwork"),
    ("telegram", "telegramdesktop"),
    ("哔哩哔哩", "bilibili", "b站"),
    ("visualstudiocode", "vscode", "code"),
    ("googlechrome", "chrome", "谷歌浏览器"),
    ("firefox", "mozillafirefox", "火狐", "火狐浏览器"),
    ("wpsoffice", "wps"),
    ("word", "winword"),
    ("powerpoint", "powerpnt", "ppt"),
    ("outlook", "outlook(classic)", "邮箱"),
    ("便笺", "便签", "stickynotes"),
    ("截图工具", "snippingtool", "截图"),
    ("vlcmediaplayer", "vlc"),
    ("potplayer", "potplayer64bit", "potplayermini64"),
)
_UNINSTALLER = re.compile(r"卸载|移除|uninst|\bremove\b", re.I)
_NOT_AN_APP = re.compile(
    r"帮助|手册|说明|官网|网站|修复|首选项|\b(?:help|manual|readme|website|repair|support|preferences)\b", re.I)
_DOCUMENT = re.compile(r"^https?:|\.(?:url|html?|chm|txt|pdf|rtf|md|bat|cmd|ps1|vbs|js|msi)$", re.I)

# One tab-separated line per entry. Base64 keeps names intact in every console code page.
_LIST_APPS = r"""
$ErrorActionPreference = 'SilentlyContinue'
$rows = @(Get-StartApps | ForEach-Object { 'start', $_.Name, $_.AppID -join "`t" })
foreach ($root in 'HKCU:\Software', 'HKLM:\Software', 'HKLM:\Software\WOW6432Node') {
  $rows += @(Get-ChildItem "$root\Microsoft\Windows\CurrentVersion\App Paths" |
    ForEach-Object { 'path', $_.PSChildName, $_.GetValue('') -join "`t" })
}
[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($rows -join "`n"))
"""


@dataclass(frozen=True)
class App:
    name: str
    target: str
    # Start menu entries open through their ID, the others are program files.
    start_menu: bool = True


_lock = threading.Lock()
_apps: list[App] = []
_listed_at = 0.0


def _key(text: str) -> str:
    return re.sub(r"[\s_\-·.]+", "", text.casefold())


def parse_apps(listing: str) -> list[App]:
    """Drop uninstallers, documents and web links before anything is matched."""
    apps, seen = [], set()
    for line in listing.splitlines():
        kind, _, rest = line.partition("\t")
        name, _, target = rest.partition("\t")
        name, target = name.strip(), target.strip().strip('"')
        if kind == "path":
            name = re.sub(r"\.exe$", "", name, flags=re.I)
            target = os.path.expandvars(target)
        if (not name or not target or _UNINSTALLER.search(name) or _UNINSTALLER.search(target)
                or _DOCUMENT.search(target) or (_key(name), kind) in seen):
            continue
        seen.add((_key(name), kind))
        apps.append(App(name, target, kind != "path"))
    return apps


def installed_apps(max_age: float = CACHE_SECONDS) -> list[App]:
    """List the Start menu and registered programs. Takes about two seconds without the cache."""
    global _apps, _listed_at
    with _lock:
        if _apps and monotonic() - _listed_at < max_age:
            return _apps
        try:
            result = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", _LIST_APPS],
                capture_output=True, text=True, timeout=12, creationflags=NO_WINDOW,
            )
            found = parse_apps(base64.b64decode(result.stdout.strip()).decode("utf-8"))
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            logger.warning("Listing installed applications failed: %s", type(exc).__name__)
            found = []
        if found:
            _apps, _listed_at = found, monotonic()
        return _apps


def find_app(query: str, apps: list[App]) -> tuple[App | None, list[str]]:
    """Return the application to open, or similar names when the request is ambiguous."""
    wanted = _key(query)
    if not wanted:
        return None, []
    names = next((group for group in _SAME_APP if wanted in group), (wanted,))
    by_name: dict[str, App] = {}
    for app in apps:
        by_name.setdefault(_key(app.name), app)
    for name in names:
        if name in by_name:
            return by_name[name], []

    # Whole words only, so that "code" does not match "CodeArts".
    words = re.escape(query.strip().casefold())
    if words[0].isascii():
        words = r"(?<![a-z0-9])" + words
    if words[-1].isascii():
        words += r"(?![a-z0-9])"
    similar = sorted({app.name for app in apps if re.search(words, app.name.casefold())
                      and not _NOT_AN_APP.search(app.name)}, key=lambda name: (len(name), name))
    # Names known under several spellings must match exactly: "QQ" is not "QQ音乐".
    if len(similar) == 1 and len(names) == 1 and len(wanted) > 1:
        return by_name[_key(similar[0])], []
    return None, similar[:MAX_SUGGESTIONS]


def _program_path(text: str) -> str | None:
    """Accept a program on a local drive. A network path could run someone else's file."""
    path = os.path.expandvars(text.strip().strip('"'))
    if not re.match(r"^[A-Za-z]:[\\/]", path):
        return None
    if os.path.splitext(path)[1].lower() not in {".exe", ".com", ".lnk"}:
        return None
    return path if os.path.isfile(path) else None


def _on_path(programs) -> str | None:
    return next(filter(None, map(shutil.which, programs)), None)


def _start(name: str, target: str, *, folder: str | None = None) -> dict:
    try:
        # Unlike Popen, this shows the usual prompt if the program needs administrator rights.
        os.startfile(target, cwd=folder or os.path.dirname(target) or None)
    except OSError as exc:
        # The model reads this message. Keep private paths in the local log only.
        logger.warning("Could not start %s: %s", name, exc)
        return {"success": False, "message": f"无法启动 {name}，文件可能已移动，或启动被取消。"}
    return {"success": True, "message": f"已打开 {name}"}


def _start_app(app: App) -> dict:
    if not app.start_menu:
        return _start(app.name, app.target)
    try:
        subprocess.Popen(["explorer.exe", "shell:AppsFolder\\" + app.target])
    except OSError as exc:
        logger.warning("Could not start %s: %s", app.name, exc)
        return {"success": False, "message": f"无法启动 {app.name}。"}
    return {"success": True, "message": f"已打开 {app.name}"}


def open_app(app_name: str) -> dict:
    asked = app_name.strip()
    key = _key(asked)
    path = _program_path(asked)
    if path:
        return _start(os.path.basename(path), path)
    if key in _SETTINGS:
        return _start(asked, _SETTINGS[key])
    program = _on_path(_BUILTIN.get(key, ()))
    if program:  # A console should open in the user's folder, not in System32.
        return _start(asked, program, folder=os.path.expanduser("~"))

    app, similar = find_app(asked, installed_apps())
    if app is None:
        # It may have been installed since the list was read.
        app, similar = find_app(asked, installed_apps(max_age=30))
    if app:
        return _start_app(app)
    if re.fullmatch(r"[\w .+-]+", asked):
        program = _on_path([asked if asked.lower().endswith(".exe") else asked + ".exe"])
        if program:
            return _start(os.path.basename(program), program)
    if similar:
        return {"success": False, "message": f"没有名为“{asked}”的应用，没有打开任何程序。",
                "similar_apps": similar}
    return {"success": False,
            "message": f"没有找到“{asked}”，没有打开任何程序。请确认名称，或提供本机 .exe 的完整路径。"}
