"""
Jarvis Desktop App — immersive fullscreen window + system tray + global hotkey.
"""
import sys
import os
import threading
import time

import uvicorn
from jarvis.server import app
from jarvis.config import RuntimeConfig

# Graceful import with fallback
try:
    import webview
    HAS_WEBVIEW = True
except ImportError:
    HAS_WEBVIEW = False

try:
    import pystray
    from PIL import Image, ImageDraw
    HAS_TRAY = True
except ImportError:
    HAS_TRAY = False

try:
    from pynput import keyboard
    HAS_PYNPUT = True
except ImportError:
    HAS_PYNPUT = False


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

    # ── Server ──────────────────────────────────────────

    def _start_server(self):
        config = uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="warning")
        server = uvicorn.Server(config)
        server.run()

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
                RuntimeConfig.set("pet_x", int(x))
                RuntimeConfig.set("pet_y", int(y))

            def exit_app(self_js):
                self_ref._exit_app()

        js_api = JarvisAPI()

        # Pet window position: use saved or default bottom-right
        screen_w, screen_h = self._get_screen_dimensions()
        pet_w, pet_h = 220, 200
        pet_x = RuntimeConfig.get("pet_x", screen_w - pet_w - 40)
        pet_y = RuntimeConfig.get("pet_y", screen_h - pet_h - 60)
        # Ensure position is within screen bounds
        pet_x = max(0, min(pet_x, screen_w - 40))
        pet_y = max(0, min(pet_y, screen_h - 40))

        # Create pet window (default visible)
        self._pet_window = webview.create_window(
            "J.A.R.V.I.S. Pet",
            f"http://127.0.0.1:{self.port}/pet",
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
            f"http://127.0.0.1:{self.port}/immersive",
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

        webview.start()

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
            """Trigger mic via global Ctrl+M — works even when window not focused."""
            window = None
            if self._active_mode == "immersive" and self._immersive_window:
                window = self._immersive_window
            elif self._active_mode == "pet" and self._pet_window:
                window = self._pet_window

            if window:
                try:
                    if self._active_mode == "pet":
                        window.evaluate_js("onWakeWordDetected()")
                    else:
                        window.evaluate_js("toggleMic()")
                except Exception:
                    pass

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
        # 1. Free port (import here to avoid circular)
        from jarvis.__main__ import free_port
        free_port(self.port)

        # 2. Start server in daemon thread
        self._server_thread = threading.Thread(target=self._start_server, daemon=True)
        self._server_thread.start()

        # 3. Start tray + hotkey in parallel while waiting for server
        if HAS_TRAY:
            tray_thread = threading.Thread(target=self._create_tray_icon, daemon=True)
            tray_thread.start()

        if HAS_PYNPUT:
            self._register_hotkey()

        # 4. Wait for server to be ready (reduced timeout)
        if not self._wait_for_server(timeout=5.0):
            print("ERROR: Server failed to start within 5 seconds")
            sys.exit(1)

        # 5. Launch windows (blocks until all windows destroyed)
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
