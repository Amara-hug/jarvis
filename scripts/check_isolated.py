"""Run offline checks in a disposable workspace without opening the desktop.

Every test module runs in its own process and its own copy of the code, several at a
time, so the checks cannot disturb each other, the project or its database.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from time import perf_counter
import venv

ROOT = Path(__file__).resolve().parents[1]
EXTRA = ("vision", "speech")
PRIVATE = shutil.ignore_patterns("__pycache__", ".env*", "*.db*", "*.log", "jarvis_config.json")


def copy_project(work: Path):
    """Copy only application code, assets and tests. No runtime data or .env files."""
    for name in ("jarvis", "tests"):
        shutil.copytree(ROOT / name, work / name, ignore=PRIVATE)
    for name in (".env.example", "start_jarvis.pyw"):
        shutil.copy2(ROOT / name, work)
    (work / "scripts").mkdir()
    shutil.copy2(ROOT / "scripts/setup_local_speech.py", work / "scripts")


def run(folder: Path, name: str, commands, env):
    work = folder / name
    work.mkdir()
    copy_project(work)
    temp = work / "temp"
    temp.mkdir()
    env = {**env, "TEMP": str(temp), "TMP": str(temp), "TMPDIR": str(temp)}
    started, output, ok = perf_counter(), "", True
    for command in commands:
        done = subprocess.run(command, cwd=work, env=env, text=True, encoding="utf-8", errors="replace",
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        output += done.stdout
        ok = ok and done.returncode == 0
    # "Ran 12 tests" from unittest, "# tests 70" from Node.
    count = sum(map(int, re.findall(r"^(?:Ran|\S tests) (\d+)\b", output, re.M)))
    if name not in EXTRA and not count:
        ok, output = False, output + "\nNo test ran."
    return ok, count, perf_counter() - started, output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--speech", action="store_true", help="Also test installed local speech models")
    parser.add_argument("--vision", action="store_true", help="Check local OCR on synthetic text")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("JARVIS_", "DEEPSEEK_"))}
    env.pop("PYTHONPATH", None)
    env.update({
        "PYTHON_DOTENV_DISABLED": "1", "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1",
        "JARVIS_SPEECH_MODEL_DIR": os.environ.get(
            "JARVIS_SPEECH_MODEL_DIR", str(ROOT / "models" / "speech")
        ),
        "JARVIS_TTS_BACKEND": "local", "OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1",
    })
    with tempfile.TemporaryDirectory(prefix="jarvis-check-") as temp:
        folder = Path(temp)
        # Use an active project environment when present. Otherwise isolate the
        # interpreter and reuse read-only access to existing dependencies.
        python = sys.executable
        if sys.prefix == sys.base_prefix:
            venv.EnvBuilder(system_site_packages=True, with_pip=False).create(folder / "venv")
            python = str(folder / "venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python"))
        jobs = {path.stem: [[python, "-m", "unittest", "tests." + path.stem]]
                for path in (ROOT / "tests").glob("test_*.py")}
        jobs["frontend"] = [["node", "tests/check_frontend.js"], ["node", "--test", "tests/frontend.test.js"]]
        if args.vision:
            jobs["vision"] = [[python, "tests/check_vision.py"]]
        if args.speech:
            jobs["speech"] = [[python, "tests/check_speech_server.py"]]
        failed, total = [], 0
        with ThreadPoolExecutor(max_workers=min(6, os.cpu_count() or 1)) as pool:
            waiting = {pool.submit(run, folder, name, commands, env): name for name, commands in jobs.items()}
            for future in as_completed(waiting):
                ok, count, seconds, output = future.result()
                total += count
                print(f"{'OK    ' if ok else 'FAILED'} {waiting[future]:<26} {count:>3} tests {seconds:6.1f} s", flush=True)
                if not ok:
                    failed.append((waiting[future], output))
    for name, output in failed:
        print(f"\n===== {name} =====\n{output}")
        if os.environ.get("GITHUB_ACTIONS"):
            # Shows the reason on the page of the run. Only signed-in users can open the full log.
            text = output.strip()[-6000:].replace("%", "%25").replace("\r", "").replace("\n", "%0A")
            print(f"::error title={name}::{text}")
    print(f"\n{total} tests in {len(jobs)} groups, " + (f"{len(failed)} groups failed" if failed else "all passed"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
