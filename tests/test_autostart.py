"""The startup entry with a stand-in registry, and the launcher it runs. Nothing on this computer changes."""
import ctypes
import os
import runpy
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from jarvis import autostart, desktop
from jarvis.config import PROJECT_ROOT


class Key(str):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Registry:
    HKEY_CURRENT_USER, KEY_SET_VALUE, REG_SZ = "HKCU", 2, 1

    def __init__(self):
        self.values = {}
        self.refuse = False

    def OpenKey(self, root, path, reserved=0, access=0):
        return Key(path)

    CreateKey = OpenKey

    def QueryValueEx(self, key, name):
        if (str(key), name) not in self.values:
            raise FileNotFoundError
        return self.values[str(key), name], self.REG_SZ

    def SetValueEx(self, key, name, reserved, kind, value):
        if self.refuse:
            raise PermissionError("blocked")
        self.values[str(key), name] = value

    def DeleteValue(self, key, name):
        self.QueryValueEx(key, name)
        del self.values[str(key), name]


class AutostartTests(unittest.TestCase):
    def setUp(self):
        self.registry = Registry()
        for p in (patch.dict(sys.modules, {"winreg": self.registry}), patch.object(sys, "platform", "win32")):
            p.start()
            self.addCleanup(p.stop)

    def tray(self):
        """Create the tray icon with a stand-in library and return the app and its menu items."""
        app = desktop.JarvisDesktopApp()
        tray = Mock(Menu=Mock(side_effect=lambda *items: items),
                    MenuItem=lambda text, action, **options: SimpleNamespace(text=text, action=action, **options))
        tray.Icon.return_value.run.side_effect = lambda setup: setup(tray.Icon.return_value)
        with patch.multiple(desktop, pystray=tray, Image=Mock(), ImageDraw=Mock(), HAS_TRAY=True):
            app._create_tray_icon()
        items = tray.Icon.call_args.args[3]
        return app, next(item for item in items if getattr(item, "text", "") == "开机自动启动")

    def test_it_is_off_until_the_user_clicks_and_can_be_turned_off_again(self):
        app, item = self.tray()
        self.assertFalse(item.checked(item))
        self.assertEqual(self.registry.values, {})  # Starting Jarvis adds nothing.
        item.action()
        self.assertTrue(item.checked(item))
        self.assertIn("已开启", app._tray_icon.notify.call_args.args[0])
        item.action()
        self.assertFalse(item.checked(item))
        self.assertEqual(self.registry.values, {})
        self.assertIn("已关闭", app._tray_icon.notify.call_args.args[0])

    def test_entry_has_full_paths_in_quotes(self):
        autostart.switch(True)
        command = self.registry.values[autostart.RUN, autostart.NAME]
        _, python, _, script, _ = command.split('"')
        self.assertTrue(Path(python).is_file())
        self.assertEqual(Path(script), PROJECT_ROOT / "start_jarvis.pyw")
        self.assertTrue(Path(script).is_file())

    def test_windows_without_a_console_is_preferred(self):
        with patch.object(Path, "exists", return_value=True):
            self.assertIn("pythonw.exe", autostart._command())

    def test_choice_in_the_task_manager_is_respected(self):
        _, item = self.tray()
        item.action()
        self.assertTrue(item.checked(item))
        disabled = {(autostart.APPROVED, autostart.NAME): b"\x03" + bytes(11)}
        self.registry.values.update(disabled)
        self.assertFalse(autostart.enabled())
        # The menu still shows the old tick. A click must not switch it on again.
        item.action()
        self.assertEqual(self.registry.values, disabled)
        self.assertFalse(item.checked(item))
        item.action()
        self.assertTrue(item.checked(item))
        self.assertNotIn((autostart.APPROVED, autostart.NAME), self.registry.values)

    def test_entry_of_another_copy_does_not_count_as_this_one(self):
        self.registry.values[autostart.RUN, autostart.NAME] = '"C:\\old\\pythonw.exe" "C:\\old\\start_jarvis.pyw"'
        self.assertFalse(autostart.enabled())

    def test_refused_change_is_reported(self):
        app, item = self.tray()
        self.registry.refuse = True
        self.assertFalse(item.checked(item))
        with self.assertLogs("jarvis.desktop", "ERROR"):
            item.action()
        self.assertIn("没有设置成功", app._tray_icon.notify.call_args.args[0])
        self.assertFalse(item.checked(item))

    def test_other_systems_have_no_entry(self):
        with patch.object(sys, "platform", "linux"):
            self.assertFalse(autostart.enabled())


class LauncherTests(unittest.TestCase):
    def launch(self, outcome):
        """Run the launcher as Windows does at sign-in: another folder, no console."""
        here, output = os.getcwd(), (sys.stdout, sys.stderr)
        seen = {}

        def start():
            sys.stdout.isatty()  # Uvicorn asks for this.
            print("无人看到")
            seen["folder"] = Path(os.getcwd())
            if outcome:
                raise outcome

        windll = Mock()
        try:
            os.chdir(Path(here).anchor)
            sys.stdout = sys.stderr = None
            with patch("jarvis.__main__.main", side_effect=start), patch.object(ctypes, "windll", windll, create=True), \
                 patch("logging.Logger.exception"):
                runpy.run_path(str(PROJECT_ROOT / "start_jarvis.pyw"), run_name="__main__")
        finally:
            for stream in {sys.stdout, sys.stderr} - {None, *output}:
                stream.close()
            sys.stdout, sys.stderr = output
            os.chdir(here)
        self.assertEqual(seen["folder"], PROJECT_ROOT)
        return [call.args[1] for call in windll.user32.MessageBoxW.call_args_list]

    def test_starts_without_a_console_in_any_folder(self):
        self.assertEqual(self.launch(None), [])
        self.assertEqual(self.launch(SystemExit(0)), [])

    def test_problems_are_shown_in_a_window(self):
        self.assertEqual(self.launch(SystemExit("端口被占用")), ["端口被占用"])
        missing, = self.launch(ImportError("No module named 'webview'", name="webview"))
        self.assertIn("缺少依赖 webview", missing)
        self.assertIn("requirements.txt", missing)
        self.assertEqual(self.launch(RuntimeError("boom")), ["Jarvis 没有启动成功。RuntimeError: boom"])


if __name__ == "__main__":
    unittest.main()
