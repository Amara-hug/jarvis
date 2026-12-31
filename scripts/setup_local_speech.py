"""Download and verify the local Sherpa-ONNX speech models.

Run this script with the same Python interpreter used to start Jarvis. Pass
``--install-package`` to install the matching Python runtime as well.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError


PROJECT_ROOT = Path(__file__).resolve().parents[1]
MODEL_ROOT = PROJECT_ROOT / "models" / "speech"
DOWNLOAD_ROOT = MODEL_ROOT / ".downloads"


def _mirror_url(url: str) -> str:
    mirror = os.environ.get("JARVIS_GITHUB_MIRROR", "").strip().rstrip("/")
    if mirror and url.startswith("https://github.com/"):
        if not mirror.startswith("https://"):
            raise ValueError("JARVIS_GITHUB_MIRROR must be an HTTPS URL")
        return mirror + "/" + url
    return url


# Pin the exact release assets. Verify cached archives as well as fresh downloads.
MODELS = (
    {
        "name": "sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20",
        "size": 32885699,
        "sha256": "68447f4fbc67e70eee3a93961f36e81e98f47aef73ce7e7ca00885c6cd3616a6",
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
        "size": 21264113,
        "sha256": "b3b309f7ce4a737195fcc6963ea19b0653a7d3401580af5ae0d3e284cbb71f0b",
        "url": (
            "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
            "sherpa-onnx-streaming-zipformer-small-ctc-zh-int8-2025-04-01.tar.bz2"
        ),
        "required": ("tokens.txt", "model.int8.onnx"),
    },
    {
        "name": "vits-melo-tts-zh_en",
        "size": 167218472,
        "sha256": "826530766943389dad1512371db97997f51676922039268178105d79b5db8217",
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
VAD_SIZE = 643854
VAD_SHA256 = "9e2449e1087496d8d4caba907f23e0bd3f78d91fa552479bb9c23ac09cbb1fd6"


def _verified(path: Path, size: int, sha256: str) -> bool:
    if not path.is_file() or path.stat().st_size != size:
        return False
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest() == sha256


def _transfer(url: str, partial: Path, size: int) -> None:
    offset = partial.stat().st_size if partial.exists() else 0
    headers = {"User-Agent": "Jarvis-setup/1.2", "Accept-Encoding": "identity"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=300) as response:
        if response.status == 200:
            # The server may ignore Range and send a complete file.
            offset = 0
        elif response.status == 206:
            expected = f"bytes {offset}-{size - 1}/{size}"
            if response.headers.get("Content-Range") != expected:
                raise ValueError("Unexpected Content-Range")
        else:
            raise ValueError(f"Unexpected HTTP status {response.status}")

        length = response.headers.get("Content-Length")
        if length is not None and int(length) != size - offset:
            raise ValueError("Unexpected Content-Length")

        print(f"Downloading {partial.stem} from byte {offset} ...")
        with partial.open("ab" if offset else "wb") as out:
            for chunk in iter(lambda: response.read(1024 * 1024), b""):
                offset += len(chunk)
                if offset > size:
                    raise ValueError("Download exceeds expected size")
                out.write(chunk)
                print(f"  {offset * 100 // size:3d}%", end="\r", flush=True)
    if offset < size:
        raise EOFError(f"Incomplete download ({offset}/{size} bytes)")


def _download(url: str, destination: Path, size: int, sha256: str, max_retries: int = 3) -> None:
    if _verified(destination, size, sha256):
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_suffix(destination.suffix + ".part")
    # A previous run may have finished writing but failed to rename on Windows.
    if partial.exists() and partial.stat().st_size >= size:
        if _verified(partial, size, sha256):
            partial.replace(destination)
            return
        partial.unlink()

    url = _mirror_url(url)
    for attempt in range(max_retries + 1):
        try:
            _transfer(url, partial, size)
            if not _verified(partial, size, sha256):
                raise ValueError(f"SHA-256 mismatch for {destination.name}")
        except (OSError, HTTPException, EOFError, ValueError) as exc:
            # Keep a short read for resumption. A refused range, bad header or
            # digest mismatch must start fresh to avoid appending to bad data.
            if isinstance(exc, HTTPError):
                exc.close()
                if exc.code not in (408, 416, 429) and exc.code < 500:
                    raise
            if isinstance(exc, ValueError) or (isinstance(exc, HTTPError) and exc.code == 416):
                partial.unlink(missing_ok=True)
            if attempt >= max_retries:
                raise
            delay = 2 * (attempt + 1)
            print(f"\nRetry {attempt + 1}/{max_retries} in {delay}s: {exc}")
            time.sleep(delay)
        else:
            # Close both the writer and the hash reader before replacing.
            partial.replace(destination)
            return


def _safe_extract(archive: Path, output_dir: Path) -> None:
    root = output_dir.resolve()
    with tarfile.open(archive, "r:bz2") as bundle:
        for member in bundle.getmembers():
            target = (output_dir / member.name).resolve()
            if target != root and root not in target.parents:
                raise RuntimeError(f"Unsafe archive member: {member.name}")
            if not (member.isfile() or member.isdir()):
                raise RuntimeError(f"Unsupported archive member: {member.name}")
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
    _download(spec["url"], archive, spec["size"], spec["sha256"])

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
    if destination.exists():
        if not _verified(destination, VAD_SIZE, VAD_SHA256):
            raise RuntimeError(f"Unexpected VAD model. Move it aside and retry: {destination}")
        print("Ready: silero_vad.onnx")
        return
    _download(VAD_URL, destination, VAD_SIZE, VAD_SHA256)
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
