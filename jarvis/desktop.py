"""
Jarvis Desktop App — immersive fullscreen window + system tray + global hotkey.
"""
import logging
import sys
import os
import threading
import time

from jarvis import autostart

logger = logging.getLogger(__name__)

STARTUP_SECONDS = 60
# Heavy desktop and web dependencies are loaded on the threads that use them.
# Keeping this module light makes the command respond immediately after launch.
webview = None
pystray = None
Image = None
ImageDraw = None
keyboard = None
HAS_WEBVIEW = False
HAS_TRAY = False
HAS_PYNPUT = False


def _load_webview():
    global webview, HAS_WEBVIEW
    try:
        # Voice replies are initiated by the assistant rather than a mouse
        # click. Allow WebView2 to play that neural audio without silently
        # rejecting Audio.play() as non-user-initiated autoplay.
        browser_args = os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "")
        autoplay_arg = "--autoplay-policy=no-user-gesture-required"
        if autoplay_arg not in browser_args:
            os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
                f"{browser_args} {autoplay_arg}".strip()
            )
        import webview as _webview
        webview = _webview
        HAS_WEBVIEW = True
    except ImportError:
        HAS_WEBVIEW = False


def _load_optional_integrations():
    global pystray, Image, ImageDraw, keyboard, HAS_TRAY, HAS_PYNPUT
    try:
        import pystray as _pystray
        from PIL import Image as _Image, ImageDraw as _ImageDraw
        pystray, Image, ImageDraw = _pystray, _Image, _ImageDraw
        HAS_TRAY = True
    except ImportError:
        HAS_TRAY = False

    try:
        from pynput import keyboard as _keyboard
        keyboard = _keyboard
        HAS_PYNPUT = True
    except ImportError:
        HAS_PYNPUT = False


STARTUP_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><style>
*{box-sizing:border-box}html,body{margin:0;width:100%;height:100%;overflow:hidden}
body{display:grid;place-items:center;background:radial-gradient(circle at 50% 48%,#06233a 0,#020912 38%,#010308 72%);color:#7cecff;font-family:Segoe UI,Microsoft YaHei,sans-serif}
.frame{position:absolute;inset:10px;border:1px solid rgba(54,222,255,.2);clip-path:polygon(0 12px,12px 0,100% 0,100% calc(100% - 12px),calc(100% - 12px) 100%,0 100%)}
.core{position:relative;width:72px;height:72px;border:1px solid rgba(81,231,255,.65);border-radius:50%;box-shadow:0 0 32px rgba(0,200,255,.22),inset 0 0 20px rgba(0,200,255,.12);animation:p 1.4s ease-in-out infinite}
.core:before,.core:after{content:'';position:absolute;border-radius:50%;inset:8px;border:1px dashed rgba(82,229,255,.42);animation:r 3s linear infinite}.core:after{inset:25px;background:#8af3ff;border:0;box-shadow:0 0 18px #28d8ff;animation:p .9s ease-in-out infinite}
.label{position:absolute;top:calc(50% + 54px);font-size:9px;letter-spacing:4px;opacity:.68}.tag{position:absolute;left:19px;top:17px;font-size:8px;letter-spacing:2px;opacity:.45}
@keyframes r{to{transform:rotate(360deg)}}@keyframes p{50%{opacity:.55;transform:scale(.96)}}
</style></head><body><div class="frame"></div><div class="tag">JARVIS // BOOT</div><div class="core"></div><div class="label">NEURAL CORE ONLINE</div></body></html>"""

FAILED_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><style>
html,body{margin:0;height:100%}body{display:grid;place-content:center;justify-items:center;gap:12px;padding:0 20px;box-sizing:border-box;background:#020912;color:#cfefff;font:13px/1.6 Microsoft YaHei,Segoe UI,sans-serif;text-align:center}
button{padding:6px 18px;border:1px solid #2ea8c8;border-radius:4px;background:none;color:#7cecff;font:inherit;cursor:pointer}
</style></head><body><div>Jarvis 没有启动成功。<br>原因记录在项目的 jarvis.log 中。</div>
<button onclick="window.pywebview.api.exit_app()">退出</button></body></html>"""


class JarvisDesktopApp:
    """Manages the desktop window, system tray, and server lifecycle."""

    def __init__(self, port: int | None = None):
        from jarvis.config import config
        self.port = port or config.PORT
        self._pet_window = None
        self._immersive_window = None
        self._tray_icon = None
        self._hotkey_listener = None
        self._server_thread = None
        self._active_mode = "pet"  # "pet" or "immersive"
        self._visible = True
        self._server_ready = False
        self._frontend_ready = {"pet": False, "immersive": False}
        self._pending_mic = False
        self._integrations_thread = None
        self._autostart_shown = False

    # ── Server ──────────────────────────────────────────

    def _start_server(self, listener):
        try:
            import uvicorn
            from jarvis.server import app
            config = uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="warning")
            server = uvicorn.Server(config)
            with listener:
                server.run(sockets=[listener])
        except Exception:
            logger.exception("The local server stopped")

    # ── Screen ────────────────────────────────────────

    def _get_screen_dimensions(self):
        import ctypes
        user32 = ctypes.windll.user32
        return user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)

    @staticmethod
    def _on_any_monitor(x: int, y: int) -> bool:
        import ctypes
        from ctypes import wintypes
        find = ctypes.windll.user32.MonitorFromPoint
        find.argtypes, find.restype = [wintypes.POINT, wintypes.DWORD], wintypes.HANDLE
        return bool(find(wintypes.POINT(x, y), 0))

    def _pet_position(self, width: int, height: int) -> tuple[int, int]:
        """Restore the last position if it is still visible on a connected monitor."""
        from jarvis.config import RuntimeConfig

        screen_w, screen_h = self._get_screen_dimensions()
        x, y = RuntimeConfig.get("pet_x"), RuntimeConfig.get("pet_y")
        if not all(isinstance(value, int) and abs(value) < 100_000 for value in (x, y)):
            x, y = screen_w - width - 40, screen_h - height - 60
        center_x, center_y = x + width // 2, y + height // 2
        on_main = 0 <= center_x < screen_w and 0 <= center_y < screen_h
        if not on_main and self._on_any_monitor(center_x, center_y):
            return x, y
        return max(0, min(x, screen_w - width)), max(0, min(y, screen_h - height))

    # ── Show and hide ─────────────────────────────────

    @staticmethod
    def _call(window, action: str):
        if window:
            try:
                getattr(window, action)()
            except Exception:
                logger.warning("Window action failed: %s", action)

    def _show(self, mode: str | None = None):
        """Show the pet or the immersive view, and hide the other one."""
        self._active_mode = mode or self._active_mode
        windows = [self._pet_window, self._immersive_window]
        if self._active_mode == "immersive":
            windows.reverse()
        self._call(windows[1], "hide")
        self._call(windows[0], "show")
        self._call(windows[0], "restore")
        self._visible = True

    def _hide(self):
        self._call(self._pet_window, "hide")
        self._call(self._immersive_window, "hide")
        self._visible = False

    @staticmethod
    def _in_foreground() -> bool:
        import ctypes
        from ctypes import wintypes
        user32, owner = ctypes.windll.user32, wintypes.DWORD()
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), ctypes.byref(owner))
        return owner.value == os.getpid()

    def _toggle_window(self):
        """Hide a visible window. An immersive view behind other windows comes forward instead."""
        if self._visible and (self._active_mode == "pet" or self._in_foreground()):
            self._hide()
        else:
            self._show()

    # ── Window (pywebview) ─────────────────────────────

    def _create_windows(self):
        if not HAS_WEBVIEW:
            sys.exit("缺少 pywebview。请运行 python -m pip install -r requirements.txt")

        self_ref = self

        class JarvisAPI:
            def frontend_ready(self_js, mode):
                if mode not in self_ref._frontend_ready:
                    return
                self_ref._frontend_ready[mode] = True
                if self_ref._pending_mic and mode == self_ref._active_mode:
                    self_ref._pending_mic = False
                    threading.Thread(target=self_ref._dispatch_mic, daemon=True).start()

            def switch_to_immersive(self_js):
                self_ref._show("immersive")

            def switch_to_pet(self_js):
                self_ref._show("pet")

            def hide_window(self_js):
                self_ref._hide()

            def show_window(self_js):
                self_ref._show()

            def minimize_window(self_js):
                try:
                    if self_ref._pet_window: self_ref._pet_window.minimize()
                    if self_ref._immersive_window: self_ref._immersive_window.minimize()
                except Exception: pass

            def get_screen_dimensions(self_js):
                w, h = self_ref._get_screen_dimensions()
                return {"width": w, "height": h}

            def save_pet_position(self_js, x, y):
                from jarvis.config import RuntimeConfig
                RuntimeConfig.set("pet_x", int(x))
                RuntimeConfig.set("pet_y", int(y))

            def exit_app(self_js):
                self_ref._exit_app()

        js_api = JarvisAPI()

        pet_w, pet_h = 280, 220
        pet_x, pet_y = self._pet_position(pet_w, pet_h)

        # Create pet window (default visible)
        self._pet_window = webview.create_window(
            "J.A.R.V.I.S. Pet",
            html=STARTUP_HTML,
            js_api=js_api,
            width=pet_w, height=pet_h,
            x=pet_x, y=pet_y,
            frameless=True,
            on_top=True,
            easy_drag=False,
            background_color="#050510",
        )
        self._pet_window.events.closing += self._on_window_closing

        # Create immersive window (hidden initially)
        self._immersive_window = webview.create_window(
            "J.A.R.V.I.S.",
            html=STARTUP_HTML,
            js_api=js_api,
            fullscreen=True,
            frameless=True,
            on_top=False,
            easy_drag=False,
            background_color="#050510",
        )
        self._immersive_window.events.closing += self._on_window_closing

        # Hide immersive initially
        try:
            self._immersive_window.hide()
        except Exception:
            pass

        # Show the native shell immediately. Backend initialization continues
        # after the first paint instead of leaving the user waiting in silence.
        webview.start(self._initialize_after_gui)

    def _initialize_after_gui(self):
        """Finish startup after the native UI has already painted."""
        if not self._wait_for_server():
            logger.error("The local server did not answer. Showing the error page.")
            print("Jarvis 启动失败，详情见 jarvis.log。")
            self._pet_window.load_html(FAILED_HTML)
            return

        self._server_ready = True
        try:
            self._pet_window.load_url(f"http://127.0.0.1:{self.port}/pet")
            self._immersive_window.load_url(f"http://127.0.0.1:{self.port}/immersive")
            self._immersive_window.hide()
        except Exception:
            logger.exception("Loading the pages failed")

        threading.Thread(target=self._activate_integrations, daemon=True).start()

    def _activate_integrations(self):
        """Enable tray and hotkeys as soon as their parallel import completes."""
        if self._integrations_thread:
            self._integrations_thread.join()
        if HAS_TRAY:
            threading.Thread(target=self._create_tray_icon, daemon=True).start()
        if HAS_PYNPUT:
            self._register_hotkey()
        self._watch_reminders()

    def _on_window_closing(self):
        self._hide()
        return False

    # ── Reminders ─────────────────────────────────────

    def _on_due(self, due: list[dict], page_shows_it: bool):
        """Add a system notification unless a visible window shows the reminder itself."""
        if self._tray_icon and not (page_shows_it and self._visible):
            for row in due:
                # Windows limits both texts and rejects anything longer.
                self._tray_icon.notify(row["text"][:250], "Jarvis 提醒")

    def _watch_reminders(self):
        """Visible pages collect due reminders. Take over while every window is hidden."""
        from jarvis.server import reminder_desk

        reminder_desk.on_due = self._on_due
        while True:
            time.sleep(10)
            # Without a tray icon nobody would see the notice, so leave it for the pages.
            if self._tray_icon:
                try:
                    reminder_desk.for_desktop()
                except Exception:
                    logger.exception("Checking reminders failed")

    # ── System Tray (pystray) ──────────────────────────

    def _autostart_ticked(self, _item) -> bool:
        self._autostart_shown = autostart.enabled()
        return self._autostart_shown

    def _toggle_autostart(self):
        # The open menu may be older than a change in the Task Manager. Do what its tick promised.
        on = not self._autostart_shown
        try:
            autostart.switch(on)
            result = "已开启。登录 Windows 后会自动启动 Jarvis。" if on else "已关闭开机自动启动。"
        except OSError:
            logger.exception("Changing the startup entry failed")
            result = "没有设置成功，可能被安全软件阻止了。"
        self._tray_icon.notify(result, "Jarvis")

    def _create_tray_icon(self):
        if not HAS_TRAY:
            return

        # Generate a glowing cyan circle icon
        img = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        # Outer glow
        draw.ellipse([2, 2, 30, 30], outline=(0, 180, 220, 180), width=2)
        # Inner filled circle
        draw.ellipse([7, 7, 25, 25], fill=(0, 200, 240, 220))
        # Bright center
        draw.ellipse([11, 11, 21, 21], fill=(100, 230, 255, 255))

        menu = pystray.Menu(
            pystray.MenuItem("显示 J.A.R.V.I.S.", lambda: self._show(), default=True),
            pystray.MenuItem("隐藏", lambda: self._hide()),
            pystray.MenuItem("切换至沉浸模式", lambda: self._show("immersive")),
            pystray.MenuItem("切换至桌面宠物", lambda: self._show("pet")),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("开机自动启动", self._toggle_autostart, checked=self._autostart_ticked),
            pystray.MenuItem("退出", self._exit_app),
        )

        def ready(icon):
            icon.visible = True
            self._tray_icon = icon

        pystray.Icon("jarvis", img, "J.A.R.V.I.S.", menu).run(setup=ready)

    # ── Global Hotkey ──────────────────────────────────

    def _register_hotkey(self):
        if not HAS_PYNPUT:
            return

        def in_background(action):
            # A slow callback would delay every key press on the computer.
            return lambda: threading.Thread(target=action, daemon=True).start()

        # GlobalHotKeys compares keys independently of modifiers and layout. Comparing
        # the raw events never matched, because Ctrl changes the reported character.
        try:
            self._hotkey_listener = keyboard.GlobalHotKeys({
                "<ctrl>+<shift>+j": in_background(self._toggle_window),
                "<ctrl>+m": in_background(self._dispatch_mic),
            })
            self._hotkey_listener.daemon = True
            self._hotkey_listener.start()
        except Exception:
            logger.exception("Global hotkeys are unavailable")

    def _dispatch_mic(self):
        """Activate voice input, or queue it until the frontend is ready."""
        mode = self._active_mode
        if not self._frontend_ready.get(mode, False):
            self._pending_mic = True
            return

        window = self._immersive_window if mode == "immersive" else self._pet_window
        if not window:
            return
        if not self._visible:
            self._show()

        try:
            window.evaluate_js(
                "window.activateMicFromHotkey && window.activateMicFromHotkey()"
            )
        except Exception:
            self._pending_mic = True

    def _wait_for_server(self, timeout: float = STARTUP_SECONDS):
        """Wait for the first answer. A cold start can take a while on a busy computer."""
        import urllib.request
        url = f"http://127.0.0.1:{self.port}/api/health"
        start = time.time()
        while time.time() - start < timeout and self._server_thread.is_alive():
            try:
                urllib.request.urlopen(url, timeout=0.5)
                return True
            except Exception:
                time.sleep(0.2)
        return False

    # ── Lifecycle ──────────────────────────────────────

    def run(self):
        # Reserve the port before starting a window or registering hotkeys.
        from jarvis.__main__ import bind_server_socket
        from jarvis.diagnostics import configure_logging
        listener = bind_server_socket(self.port)
        configure_logging()

        # 2. Start server in daemon thread
        self._server_thread = threading.Thread(
            target=self._start_server, args=(listener,), daemon=True
        )
        self._server_thread.start()

        # 3. Import tray/hotkey libraries concurrently with the web backend.
        self._integrations_thread = threading.Thread(
            target=_load_optional_integrations, daemon=True
        )
        self._integrations_thread.start()

        # 4. Load only the critical native window dependency on the main thread.
        _load_webview()

        # 5. Launch the window immediately (blocks until all windows are destroyed).
        try:
            self._create_windows()
        except KeyboardInterrupt:
            pass

        self._exit_app()

    def _exit_app(self):
        if self._tray_icon:
            try:
                self._tray_icon.stop()
            except Exception:
                pass
        if self._hotkey_listener:
            try:
                self._hotkey_listener.stop()
            except Exception:
                pass
        if self._pet_window:
            try:
                self._pet_window.destroy()
            except Exception:
                pass
        if self._immersive_window:
            try:
                self._immersive_window.destroy()
            except Exception:
                pass
        os._exit(0)


def run_desktop():
    app = JarvisDesktopApp()
    app.run()
