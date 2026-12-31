"""Run offline checks in a disposable workspace without opening the desktop."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import venv

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--speech", action="store_true", help="Also test installed local speech models")
    parser.add_argument("--vision", action="store_true", help="Check local OCR on synthetic text")
    args = parser.parse_args()
    # Copy only application code, assets and tests. No runtime data or .env files.
    with tempfile.TemporaryDirectory(prefix="jarvis-check-") as folder:
        work = Path(folder)
        for name in ("jarvis", "tests"):
            shutil.copytree(ROOT / name, work / name, ignore=shutil.ignore_patterns(
                "__pycache__", ".env*", "*.db*", "*.log", "jarvis_config.json",
            ))
        (work / "scripts").mkdir()
        shutil.copy2(ROOT / "scripts/setup_local_speech.py", work / "scripts")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("JARVIS_", "DEEPSEEK_"))}
        env.pop("PYTHONPATH", None)
        env.update({
            "PYTHON_DOTENV_DISABLED": "1", "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1",
            "JARVIS_SPEECH_MODEL_DIR": os.environ.get(
                "JARVIS_SPEECH_MODEL_DIR", str(ROOT / "models" / "speech")
            ),
            "JARVIS_TTS_BACKEND": "local", "OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1",
            "TEMP": folder, "TMP": folder, "TMPDIR": folder,
        })

        # Use an active project environment when present. Otherwise isolate the
        # interpreter and reuse read-only access to existing dependencies.
        python = sys.executable
        if sys.prefix == sys.base_prefix:
            venv.EnvBuilder(system_site_packages=True, with_pip=False).create(work / "venv")
            python = work / "venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")

        def check(*command):
            subprocess.run(command, cwd=work, env=env, check=True)

        check(python, "-m", "unittest", "discover", "-s", "tests", "-v")
        check("node", "tests/check_frontend.js")
        check("node", "--test", "tests/frontend.test.js")
        if args.vision:
            check(python, "tests/check_vision.py")
        if args.speech:
            check(python, "tests/check_speech_server.py")


if __name__ == "__main__":
    main()
