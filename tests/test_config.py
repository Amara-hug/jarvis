import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis import config as module
from jarvis.config import RuntimeConfig

SHOW = """import json
from jarvis.config import CONFIG_WARNINGS as w, config as c
print(json.dumps([c.PORT, c.CORE_MODEL, c.THINKING, c.MAX_TOOL_ROUNDS, c.DEEPSEEK_BASE_URL,
                  c.SEARCH_URL, c.WEB_LOOKUP, c.USER_NAME, w]))"""
EVERYTHING = """import json
from jarvis.config import CONFIG_WARNINGS as w, config as c
print(json.dumps([{k: str(getattr(c, k)) for k in dir(c) if k.isupper()}, w]))"""
ROOT = Path(__file__).resolve().parents[1]


def load(show=SHOW, **values):
    """Settings are read once at import, so each case needs a new interpreter."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("JARVIS_", "DEEPSEEK_"))}
    env.update(values, PYTHON_DOTENV_DISABLED="1", PYTHONUTF8="1")
    result = subprocess.run([sys.executable, "-c", show], cwd=ROOT, env=env,
                            capture_output=True, text=True, encoding="utf-8", timeout=30, check=True)
    return json.loads(result.stdout)


class ConfigTests(unittest.TestCase):
    def test_a_typo_in_env_uses_the_default_and_is_reported(self):
        port, model, thinking, rounds, url, search, lookup, name, warnings = load(
            JARVIS_PORT="80a", JARVIS_THINKING="maybe", JARVIS_MAX_TOOL_ROUNDS="99",
            DEEPSEEK_BASE_URL="http://sk-misplaced.example.invalid", JARVIS_SEARCH_ENGINE="yahoo",
            JARVIS_WEB_LOOKUP="", JARVIS_USER_NAME="  ",
        )
        self.assertEqual((port, model, thinking, rounds), (8800, "deepseek-v4-pro", "off", 3))
        self.assertEqual(url, "https://api.deepseek.com/v1")
        self.assertEqual((search, lookup, name), ("https://www.bing.com/search?q={query}", True, "主人"))
        self.assertEqual(len(warnings), 5)
        self.assertNotIn("sk-misplaced", str(warnings))

    def test_valid_values_are_used(self):
        port, model, thinking, rounds, url, search, lookup, name, warnings = load(
            JARVIS_PORT="9000", JARVIS_CORE_MODEL="local-model", JARVIS_THINKING="HIGH",
            JARVIS_MAX_TOOL_ROUNDS="5", DEEPSEEK_BASE_URL="http://127.0.0.1:1234/v1/",
            JARVIS_SEARCH_ENGINE="Baidu", JARVIS_WEB_LOOKUP="off", JARVIS_USER_NAME="小王",
        )
        self.assertEqual((port, model, thinking, rounds, url),
                         (9000, "local-model", "high", 5, "http://127.0.0.1:1234/v1"))
        self.assertEqual((search, lookup, name, warnings),
                         ("https://www.baidu.com/s?wd={query}", False, "小王", []))

    def test_example_file_shows_existing_settings_with_their_real_defaults(self):
        example = (ROOT / ".env.example").read_text(encoding="utf-8")
        shown = dict(re.findall(r"^#((?:JARVIS|DEEPSEEK)_\w+)=(.+)$", example, re.M))
        source = Path(module.__file__).read_text(encoding="utf-8")
        self.assertGreater(len(shown), 10)
        self.assertEqual([name for name in shown if f'"{name}"' not in source], [])
        self.assertEqual(load(EVERYTHING, **shown), load(EVERYTHING))

    def test_damaged_preferences_file_does_not_stop_the_app(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "jarvis_config.json"
            for content in ("[1, 2]", "{broken", ""):
                path.write_text(content, encoding="utf-8")
                with patch.object(module, "RUNTIME_CONFIG_PATH", path), \
                     patch.object(RuntimeConfig, "_loaded", False), patch.object(RuntimeConfig, "_data", {}):
                    self.assertEqual(RuntimeConfig.get("pet_x", 7), 7)
                    RuntimeConfig.set("pet_x", 9)
                    self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"pet_x": 9})


if __name__ == "__main__":
    unittest.main()
