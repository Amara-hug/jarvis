import base64
import subprocess
import unittest
from unittest.mock import patch

from jarvis import apps

LISTING = "\n".join("\t".join(row) for row in [
    ("start", "卸载微信", r"{6D80}\Tencent\Weixin\Uninstall.exe"),
    ("start", "微信", r"{6D80}\Tencent\Weixin\Weixin.exe"),
    ("start", "QQ音乐", r"D:\QQMusic\QQMusic.exe"),
    ("start", "CodeArts Agent", "CodeArts.Agent"),
    ("start", "Visual Studio Code", "Microsoft.VisualStudioCode"),
    ("start", "Visual Studio 2022", "VisualStudio.1"),
    ("start", "Google Chrome", "Chrome"),
    ("start", "Steam Support Center", "http://support.example.invalid/"),
    ("start", "Tool 帮助", r"C:\Tool\help.chm"),
    ("start", "Adobe Photoshop 2026", "Adobe.Photoshop"),
    ("start", "Photoshop 帮助", "Adobe.Help"),
    ("path", "WINWORD.EXE", r'"C:\Office\WINWORD.EXE"'),
    ("path", "broken.exe", ""),
])


class FindAppTests(unittest.TestCase):
    def setUp(self):
        self.apps = apps.parse_apps(LISTING)

    def find(self, name):
        app, similar = apps.find_app(name, self.apps)
        return app.name if app else similar

    def test_uninstaller_is_never_a_candidate(self):
        # Earlier versions started WeChat's uninstaller for "打开微信".
        for name in ("微信", "WeChat", "weixin"):
            self.assertEqual(self.find(name), "微信")
        for name in ("卸载微信", "卸载", "uninstall"):
            self.assertEqual(self.find(name), [])

    def test_web_links_and_documents_are_not_applications(self):
        self.assertEqual(self.find("Steam Support Center"), [])
        self.assertEqual(self.find("Tool 帮助"), [])

    def test_known_name_never_opens_a_similar_product(self):
        self.assertEqual(self.find("qq"), ["QQ音乐"])
        self.assertEqual(self.find("code"), "Visual Studio Code")
        self.assertEqual(self.find("VS Code"), "Visual Studio Code")
        self.assertEqual(self.find("谷歌浏览器"), "Google Chrome")
        self.assertEqual(self.find("word"), "WINWORD")

    def test_vague_name_returns_suggestions_instead_of_starting_something(self):
        self.assertEqual(self.find("visual studio"), ["Visual Studio 2022", "Visual Studio Code"])
        self.assertEqual(self.find("v"), [])
        self.assertEqual(self.find("  "), [])

    def test_one_whole_word_match_is_enough(self):
        self.assertEqual(self.find("photoshop"), "Adobe Photoshop 2026")
        self.assertEqual(self.find("shop"), [])


class OpenAppTests(unittest.TestCase):
    def setUp(self):
        for target, value in {"_apps": [], "_listed_at": 0.0}.items():
            p = patch.object(apps, target, value)
            p.start()
            self.addCleanup(p.stop)
        output = base64.b64encode(LISTING.encode("utf-8")).decode("ascii")
        self.run = self.replace("subprocess.run", return_value=subprocess.CompletedProcess([], 0, output))
        self.popen = self.replace("subprocess.Popen")
        self.startfile = self.replace("os.startfile", create=True)
        self.which = self.replace("shutil.which", return_value=None)

    def replace(self, name, **kwargs):
        p = patch("jarvis.apps." + name, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def test_start_menu_entry_opens_by_its_id_and_reports_the_real_name(self):
        self.assertEqual(apps.open_app("vscode"), {"success": True, "message": "已打开 Visual Studio Code"})
        self.popen.assert_called_once_with(
            ["explorer.exe", r"shell:AppsFolder\Microsoft.VisualStudioCode"])
        apps.open_app("微信")
        self.run.assert_called_once()  # The list is cached.

    def test_request_text_never_reaches_a_command_line(self):
        for name in ("notepad & calc", "x'; calc; '", "$(calc)", "..\\..\\evil.bat"):
            self.assertFalse(apps.open_app(name)["success"], name)
        for call in self.run.call_args_list:
            self.assertEqual(call.args[0][-1], apps._LIST_APPS)
        self.popen.assert_not_called()
        self.startfile.assert_not_called()

    def test_explicit_path_must_be_a_program_on_a_local_drive(self):
        with patch("jarvis.apps.os.path.isfile", return_value=True) as isfile:
            self.assertTrue(apps.open_app(r'"C:\Tools\demo.exe"')["success"])
            self.assertEqual(self.startfile.call_args.args, (r"C:\Tools\demo.exe",))
            self.startfile.reset_mock()
            isfile.reset_mock()
            # Even checking a network path would contact the other computer.
            for path in (r"\\server\share\demo.exe", r"C:\Tools\demo.bat", "demo.exe"):
                self.assertFalse(apps.open_app(path)["success"], path)
            isfile.assert_not_called()
            self.startfile.assert_not_called()

    def test_failed_start_is_reported_without_private_paths(self):
        self.which.side_effect = lambda name: "C:/Users/someone/" + name if name == "notepad.exe" else None
        self.startfile.side_effect = OSError("C:/Users/someone/notepad.exe")
        with self.assertLogs("jarvis.apps", "WARNING"):
            result = apps.open_app("记事本")
        self.assertFalse(result["success"])
        self.assertNotIn("someone", str(result))

    def test_broken_app_list_still_allows_builtin_tools(self):
        self.run.side_effect = subprocess.TimeoutExpired("powershell", 12)
        with self.assertLogs("jarvis.apps", "WARNING"):
            self.assertIn("没有找到", apps.open_app("微信")["message"])
        self.which.side_effect = lambda name: "C:/Windows/" + name if name == "cmd.exe" else None
        self.assertTrue(apps.open_app("终端")["success"])


if __name__ == "__main__":
    unittest.main()
