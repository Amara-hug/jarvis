"""
Jarvis Desktop App — immersive fullscreen window + system tray + global hotkey.
"""
import sys
import os
import threading
import time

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


class JarvisDesktopApp:
    """Manages the desktop window, system tray, and server lifecycle."""

    def __init__(self, port: int = 8800):
        self.port = port
        self._pet_window = None
        self._immersive_window = None
        self._tray_icon = None
        self._hotkey_listener = None
        self._server_thread = None
        self._active_mode = "pet"  # "pet" or "immersive"
        self._server_ready = False
        self._frontend_ready = {"pet": False, "immersive": False}
        self._pending_mic = False
        self._integrations_thread = None

    # ── Server ──────────────────────────────────────────

    def _start_server(self, listener):
        import uvicorn
        from jarvis.server import app
        config = uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="warning")
        server = uvicorn.Server(config)
        with listener:
            server.run(sockets=[listener])

    # ── Screen ────────────────────────────────────────

    def _get_screen_dimensions(self):
        import ctypes
        user32 = ctypes.windll.user32
        return user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)

    # ── Window (pywebview) ─────────────────────────────

    def _create_windows(self):
        if not HAS_WEBVIEW:
            print("pywebview not installed. Run: pip install pywebview")
            sys.exit(1)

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
                if self_ref._pet_window:
                    try: self_ref._pet_window.hide()
                    except Exception: pass
                if self_ref._immersive_window:
                    try:
                        self_ref._immersive_window.show()
                        self_ref._immersive_window.restore()
                    except Exception: pass
                self_ref._active_mode = "immersive"

            def switch_to_pet(self_js):
                if self_ref._immersive_window:
                    try: self_ref._immersive_window.hide()
                    except Exception: pass
                if self_ref._pet_window:
                    try:
                        self_ref._pet_window.show()
                        self_ref._pet_window.restore()
                    except Exception: pass
                self_ref._active_mode = "pet"

            def hide_window(self_js):
                if self_ref._pet_window:
                    try: self_ref._pet_window.hide()
                    except Exception: pass
                if self_ref._immersive_window:
                    try: self_ref._immersive_window.hide()
                    except Exception: pass

            def show_window(self_js):
                if self_ref._active_mode == "pet" and self_ref._pet_window:
                    try:
                        self_ref._pet_window.show()
                        self_ref._pet_window.restore()
                    except Exception: pass
                elif self_ref._immersive_window:
                    try:
                        self_ref._immersive_window.show()
                        self_ref._immersive_window.restore()
                    except Exception: pass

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

        # Pet window position: use saved or default bottom-right
        from jarvis.config import RuntimeConfig

        screen_w, screen_h = self._get_screen_dimensions()
        pet_w, pet_h = 280, 220
        pet_x = RuntimeConfig.get("pet_x", screen_w - pet_w - 40)
        pet_y = RuntimeConfig.get("pet_y", screen_h - pet_h - 60)
        # Ensure position is within screen bounds
        pet_x = max(0, min(pet_x, screen_w - pet_w))
        pet_y = max(0, min(pet_y, screen_h - pet_h))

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
        if not self._wait_for_server(timeout=10.0):
            print("ERROR: Server failed to start within 10 seconds")
            return

        self._server_ready = True
        try:
            self._pet_window.load_url(f"http://127.0.0.1:{self.port}/pet")
            self._immersive_window.load_url(f"http://127.0.0.1:{self.port}/immersive")
            self._immersive_window.hide()
        except Exception as exc:
            print(f"ERROR: Failed to load Jarvis UI: {exc}")

        threading.Thread(target=self._activate_integrations, daemon=True).start()

    def _activate_integrations(self):
        """Enable tray and hotkeys as soon as their parallel import completes."""
        if self._integrations_thread:
            self._integrations_thread.join()
        if HAS_TRAY:
            threading.Thread(target=self._create_tray_icon, daemon=True).start()
        if HAS_PYNPUT:
            self._register_hotkey()

    def _on_window_closing(self):
        if self._pet_window:
            try: self._pet_window.hide()
            except Exception: pass
        if self._immersive_window:
            try: self._immersive_window.hide()
            except Exception: pass
        return False

    # ── System Tray (pystray) ──────────────────────────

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
            pystray.MenuItem("显示 J.A.R.V.I.S.", self._toggle_window, default=True),
            pystray.MenuItem("切换至沉浸模式", self._switch_to_immersive_tray),
            pystray.MenuItem("切换至桌面宠物", self._switch_to_pet_tray),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出", self._exit_app),
        )

        self._tray_icon = pystray.Icon("jarvis", img, "J.A.R.V.I.S.", menu)
        self._tray_icon.run()

    def _toggle_window(self):
        """Toggle visibility of the active-mode window."""
        if self._active_mode == "pet" and self._pet_window:
            try:
                self._pet_window.show()
                self._pet_window.restore()
            except Exception:
                pass
        elif self._active_mode == "immersive" and self._immersive_window:
            try:
                self._immersive_window.show()
                self._immersive_window.restore()
            except Exception:
                pass
        else:
            # Fallback: show whichever exists
            try:
                if self._pet_window:
                    self._pet_window.show()
                    self._pet_window.restore()
            except Exception:
                pass

    def _switch_to_immersive_tray(self):
        try:
            if self._pet_window: self._pet_window.hide()
        except Exception: pass
        try:
            if self._immersive_window:
                self._immersive_window.show()
                self._immersive_window.restore()
        except Exception: pass
        self._active_mode = "immersive"

    def _switch_to_pet_tray(self):
        try:
            if self._immersive_window: self._immersive_window.hide()
        except Exception: pass
        try:
            if self._pet_window:
                self._pet_window.show()
                self._pet_window.restore()
        except Exception: pass
        self._active_mode = "pet"

    # ── Global Hotkey ──────────────────────────────────

    def _register_hotkey(self):
        if not HAS_PYNPUT:
            return

        def on_activate():
            self._toggle_window()

        def on_mic_activate():
            """Dispatch without blocking pynput's keyboard listener thread."""
            threading.Thread(target=self._dispatch_mic, daemon=True).start()

        # Ctrl+Shift+J — toggle window visibility
        hotkey = keyboard.HotKey(
            keyboard.HotKey.parse('<ctrl>+<shift>+j'),
            on_activate
        )

        # Ctrl+M — activate voice input
        mic_hotkey = keyboard.HotKey(
            keyboard.HotKey.parse('<ctrl>+m'),
            on_mic_activate
        )

        def on_press(key):
            try:
                hotkey.press(key)
                mic_hotkey.press(key)
            except Exception:
                pass

        def on_release(key):
            try:
                hotkey.release(key)
                mic_hotkey.release(key)
            except Exception:
                pass

        self._hotkey_listener = keyboard.Listener(
            on_press=on_press,
            on_release=on_release,
        )
        self._hotkey_listener.daemon = True
        self._hotkey_listener.start()

    def _dispatch_mic(self):
        """Activate voice input, or queue it until the frontend is ready."""
        mode = self._active_mode
        if not self._frontend_ready.get(mode, False):
            self._pending_mic = True
            return

        window = self._immersive_window if mode == "immersive" else self._pet_window
        if not window:
            return

        try:
            window.evaluate_js(
                "window.activateMicFromHotkey && window.activateMicFromHotkey()"
            )
        except Exception:
            self._pending_mic = True

    def _wait_for_server(self, timeout: float = 10.0):
        """Wait until the server is ready to accept connections."""
        import urllib.request
        url = f"http://127.0.0.1:{self.port}/api/health"
        start = time.time()
        while time.time() - start < timeout:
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
        listener = bind_server_socket(self.port)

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
