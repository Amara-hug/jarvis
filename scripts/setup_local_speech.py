"""Download and verify the local Sherpa-ONNX speech models.

Run this script with the same Python interpreter used to start Jarvis. Pass
``--install-package`` to install the matching Python runtime as well.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
MODEL_ROOT = PROJECT_ROOT / "models" / "speech"
DOWNLOAD_ROOT = MODEL_ROOT / ".downloads"

MODELS = (
    {
        "name": "sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20",
        "url": (
            "https://github.com/k2-fsa/sherpa-onnx/releases/download/kws-models/"
            "sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20.tar.bz2"
        ),
        "required": (
            "tokens.txt",
            "encoder-epoch-13-avg-2-chunk-8-left-64.int8.onnx",
            "decoder-epoch-13-avg-2-chunk-8-left-64.onnx",
            "joiner-epoch-13-avg-2-chunk-8-left-64.int8.onnx",
        ),
    },
    {
        "name": "sherpa-onnx-streaming-zipformer-small-ctc-zh-int8-2025-04-01",
        "url": (
            "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
            "sherpa-onnx-streaming-zipformer-small-ctc-zh-int8-2025-04-01.tar.bz2"
        ),
        "required": ("tokens.txt", "model.int8.onnx"),
    },
    {
        "name": "vits-melo-tts-zh_en",
        "url": (
            "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/"
            "vits-melo-tts-zh_en.tar.bz2"
        ),
        "required": (
            "model.onnx",
            "tokens.txt",
            "lexicon.txt",
        ),
        "required_dirs": ("dict",),
    },
)

VAD_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
    "silero_vad.onnx"
)


def _download(url: str, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_suffix(destination.suffix + ".part")
    if partial.exists():
        partial.unlink()

    print(f"Downloading {destination.name} ...")
    request = urllib.request.Request(url, headers={"User-Agent": "Jarvis-setup/1.0"})
    with urllib.request.urlopen(request, timeout=45) as response, partial.open("wb") as out:
        total = int(response.headers.get("Content-Length") or 0)
        copied = 0
        while True:
            chunk = response.read(1024 * 1024)
            if not chunk:
                break
            out.write(chunk)
            copied += len(chunk)
            if total:
                print(f"  {copied * 100 // total:3d}%", end="\r", flush=True)
    print(" " * 12, end="\r")
    partial.replace(destination)


def _safe_extract(archive: Path, output_dir: Path) -> None:
    root = output_dir.resolve()
    with tarfile.open(archive, "r:bz2") as bundle:
        for member in bundle.getmembers():
            target = (output_dir / member.name).resolve()
            if target != root and root not in target.parents:
                raise RuntimeError(f"Unsafe archive member: {member.name}")
            if member.issym() or member.islnk():
                raise RuntimeError(f"Archive links are not allowed: {member.name}")
        try:
            bundle.extractall(output_dir, filter="fully_trusted")
        except TypeError:  # Python versions before tarfile extraction filters
            bundle.extractall(output_dir)


def _verify_model(directory: Path, required: tuple[str, ...],
                 required_dirs: tuple[str, ...] = ()) -> bool:
    files_ok = all((directory / name).is_file() and (directory / name).stat().st_size > 0
                   for name in required)
    dirs_ok = all(
        (directory / d).is_dir() and any((directory / d).iterdir())
        for d in required_dirs
    )
    return files_ok and dirs_ok


def install_model(spec: dict) -> None:
    target = MODEL_ROOT / spec["name"]
    required_dirs = spec.get("required_dirs", ())
    if _verify_model(target, spec["required"], required_dirs):
        print(f"Ready: {spec['name']}")
        return
    if target.exists():
        raise RuntimeError(
            f"Incomplete model directory already exists: {target}\n"
            "Move it aside, then run this setup script again."
        )

    archive = DOWNLOAD_ROOT / f"{spec['name']}.tar.bz2"
    if not archive.is_file() or archive.stat().st_size == 0:
        _download(spec["url"], archive)

    with tempfile.TemporaryDirectory(prefix="extract-", dir=MODEL_ROOT) as temp:
        temp_dir = Path(temp)
        print(f"Extracting {archive.name} ...")
        _safe_extract(archive, temp_dir)
        extracted = temp_dir / spec["name"]
        if not _verify_model(extracted, spec["required"], required_dirs):
            matches = [path.parent for path in temp_dir.rglob(spec["required"][0])]
            extracted = next(
                (path for path in matches if _verify_model(path, spec["required"], required_dirs)),
                extracted,
            )
        if not _verify_model(extracted, spec["required"], required_dirs):
            raise RuntimeError(f"Downloaded archive is missing required files: {archive}")
        shutil.move(str(extracted), str(target))
    print(f"Installed: {target}")


def install_vad() -> None:
    destination = MODEL_ROOT / "silero_vad.onnx"
    if destination.is_file() and destination.stat().st_size > 0:
        print("Ready: silero_vad.onnx")
        return
    _download(VAD_URL, destination)
    if destination.stat().st_size < 1024:
        raise RuntimeError(f"Downloaded VAD model is unexpectedly small: {destination}")
    print(f"Installed: {destination}")


def install_python_package() -> None:
    print(f"Installing Sherpa-ONNX into {sys.executable} ...")
    sherpa_requirement = (
        "sherpa-onnx>=1.12.31,<1.13"
        if sys.version_info < (3, 11)
        else "sherpa-onnx>=1.13.4,<1.14"
    )
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "numpy>=1.24",
            sherpa_requirement,
        ],
        check=True,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--install-package",
        action="store_true",
        help="Install numpy and sherpa-onnx into this Python interpreter.",
    )
    args = parser.parse_args()

    MODEL_ROOT.mkdir(parents=True, exist_ok=True)
    DOWNLOAD_ROOT.mkdir(parents=True, exist_ok=True)
    if args.install_package:
        install_python_package()
    for model in MODELS:
        install_model(model)
    install_vad()
    print("Local speech setup is complete.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
