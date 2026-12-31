"""Window, hotkey and notification logic with stand-ins. No GUI, tray or keyboard hook."""
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from jarvis import desktop
from jarvis.config import RuntimeConfig
from jarvis.desktop import FAILED_HTML, JarvisDesktopApp


class DesktopTests(unittest.TestCase):
    def setUp(self):
        self.app = JarvisDesktopApp()
        self.pet = self.app._pet_window = Mock()
        self.immersive = self.app._immersive_window = Mock()

    def calls(self, window):
        names = [call[0] for call in window.method_calls]
        window.reset_mock()
        return names

    def test_hotkey_really_toggles_the_pet(self):
        self.app._toggle_window()
        self.assertEqual(self.calls(self.pet), ["hide"])
        self.app._toggle_window()
        self.assertEqual(self.calls(self.pet), ["show", "restore"])

    def test_covered_immersive_view_comes_forward_before_it_hides(self):
        self.app._show("immersive")
        self.assertEqual(self.calls(self.pet), ["hide"])
        self.calls(self.immersive)
        with patch.object(JarvisDesktopApp, "_in_foreground", return_value=False):
            self.app._toggle_window()
        self.assertEqual(self.calls(self.immersive), ["show", "restore"])
        with patch.object(JarvisDesktopApp, "_in_foreground", return_value=True):
            self.app._toggle_window()
        self.assertEqual(self.calls(self.immersive), ["hide"])
        self.app._toggle_window()
        self.assertEqual(self.calls(self.immersive), ["show", "restore"])

    def test_one_broken_window_does_not_block_the_other(self):
        self.pet.hide.side_effect = RuntimeError("closed")
        with self.assertLogs("jarvis.desktop", "WARNING"):
            self.app._show("immersive")
        self.immersive.show.assert_called_once()

    def test_hotkey_actions_leave_the_keyboard_thread_immediately(self):
        keyboard = SimpleNamespace(GlobalHotKeys=Mock())
        release = threading.Event()
        started = threading.Event()

        def slow_toggle():
            started.set()
            release.wait(5)

        with patch.object(desktop, "keyboard", keyboard), patch.object(desktop, "HAS_PYNPUT", True), \
             patch.object(self.app, "_toggle_window", side_effect=slow_toggle):
            self.app._register_hotkey()
            actions, = keyboard.GlobalHotKeys.call_args.args
            self.assertEqual(set(actions), {"<ctrl>+<shift>+j", "<ctrl>+m"})
            actions["<ctrl>+<shift>+j"]()
            self.assertTrue(started.wait(2))
            release.set()
        keyboard.GlobalHotKeys.return_value.start.assert_called_once()

    def test_voice_hotkey_waits_for_the_page_and_shows_a_hidden_window(self):
        self.app._dispatch_mic()
        self.assertTrue(self.app._pending_mic)
        self.pet.evaluate_js.assert_not_called()
        self.app._frontend_ready["pet"] = True
        self.app._hide()
        self.app._dispatch_mic()
        self.assertTrue(self.app._visible)
        self.pet.evaluate_js.assert_called_once()

    def position(self, monitor=False, **saved):
        with patch.object(self.app, "_get_screen_dimensions", return_value=(1920, 1080)), \
             patch.object(JarvisDesktopApp, "_on_any_monitor", return_value=monitor), \
             patch.object(RuntimeConfig, "get", side_effect=lambda key, default=None: saved.get(key, default)):
            return self.app._pet_position(280, 220)

    def test_saved_position_survives_damage_and_a_removed_monitor(self):
        corner = (1920 - 280 - 40, 1080 - 220 - 60)
        self.assertEqual(self.position(), corner)
        for x, y in (("left", 5), (None, 5), (10 ** 9, 5), (3.5, 5)):
            self.assertEqual(self.position(pet_x=x, pet_y=y), corner)
        self.assertEqual(self.position(pet_x=100, pet_y=200), (100, 200))
        self.assertEqual(self.position(pet_x=-50, pet_y=1000), (0, 860))
        self.assertEqual(self.position(monitor=True, pet_x=2500, pet_y=300), (2500, 300))
        self.assertEqual(self.position(monitor=False, pet_x=2500, pet_y=300), (1640, 300))

    def test_system_notification_only_when_no_visible_window_shows_the_reminder(self):
        due = [{"text": "提醒：" + "长" * 400}]
        self.app._on_due(due, True)  # No tray icon yet.
        tray = self.app._tray_icon = Mock()
        self.app._on_due(due, True)
        tray.notify.assert_not_called()
        self.app._hide()
        self.app._on_due(due, True)
        self.assertEqual(len(tray.notify.call_args.args[0]), 250)
        self.app._visible = True
        self.app._on_due(due, False)
        self.assertEqual(tray.notify.call_count, 2)

    def test_watcher_leaves_reminders_alone_until_a_tray_can_show_them(self):
        class Stop(BaseException):
            pass

        for tray, expected in ((None, 0), (Mock(), 1)):
            self.app._tray_icon = tray
            with patch("jarvis.server.reminder_desk") as desk, \
                 patch("jarvis.desktop.time.sleep", side_effect=[None, Stop]):
                with self.assertRaises(Stop):
                    self.app._watch_reminders()
            self.assertEqual(desk.on_due, self.app._on_due)
            self.assertEqual(desk.for_desktop.call_count, expected)

    def test_dead_server_shows_an_error_page_without_waiting_a_minute(self):
        self.app._server_thread = Mock()
        self.app._server_thread.is_alive.return_value = False
        with self.assertLogs("jarvis.desktop", "ERROR"), patch("builtins.print"):
            self.app._initialize_after_gui()
        self.pet.load_html.assert_called_once_with(FAILED_HTML)
        self.pet.load_url.assert_not_called()


if __name__ == "__main__":
    unittest.main()
