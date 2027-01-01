"""Runtime logging, lightweight metrics, and non-sensitive health checks."""

from __future__ import annotations

import importlib.metadata
import logging
import os
import platform
import sqlite3
import sys
import threading
import time
from collections import defaultdict, deque
from datetime import date
from logging.handlers import RotatingFileHandler
from pathlib import Path

from jarvis import __version__, backup, holidays
from jarvis.config import CONFIG_WARNINGS, PROJECT_ROOT, config


LOG_PATH = PROJECT_ROOT / "jarvis.log"
_configured = False
_metrics_lock = threading.Lock()
_metrics: dict[str, deque[dict]] = defaultdict(lambda: deque(maxlen=200))


def configure_logging() -> Path:
    global _configured
    if _configured:
        return LOG_PATH
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    handler = RotatingFileHandler(
        LOG_PATH, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s %(message)s"
    ))
    root.addHandler(handler)
    _configured = True
    return LOG_PATH


def record_metric(operation: str, started_at: float, success: bool = True,
                  detail: str | None = None):
    duration_ms = round((time.perf_counter() - started_at) * 1000, 1)
    item = {
        "duration_ms": duration_ms,
        "success": bool(success),
        "timestamp": time.time(),
    }
    if detail:
        item["detail"] = detail[:160]
    with _metrics_lock:
        _metrics[operation].append(item)


def metrics_snapshot() -> dict:
    result = {}
    with _metrics_lock:
        copies = {name: list(items) for name, items in _metrics.items()}
    for name, items in copies.items():
        durations = sorted(item["duration_ms"] for item in items)
        if not durations:
            continue
        p95_index = min(len(durations) - 1, int(len(durations) * 0.95))
        result[name] = {
            "count": len(items),
            "success_rate": round(sum(item["success"] for item in items) / len(items), 3),
            "average_ms": round(sum(durations) / len(durations), 1),
            "p95_ms": durations[p95_index],
            "last": items[-1],
        }
    return result


def _package_version(name: str) -> str | None:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def runtime_checks() -> dict:
    checks = []

    def add(name: str, ok: bool, detail: str):
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    add("api_key", bool(config.DEEPSEEK_API_KEY),
        "已配置" if config.DEEPSEEK_API_KEY else "未配置 DEEPSEEK_API_KEY")

    add("settings", not CONFIG_WARNINGS, "；".join(CONFIG_WARNINGS) or "配置有效")

    db_ok = False
    db_detail = config.SQLITE_PATH
    try:
        conn = sqlite3.connect(config.SQLITE_PATH, timeout=2)
        conn.execute("SELECT 1").fetchone()
        conn.close()
        db_ok = True
    except Exception as exc:
        db_detail = f"{config.SQLITE_PATH}: {exc}"
    add("database", db_ok, db_detail)
    add("backup", *backup.status())

    # The plan for the next year is published in November.
    today = date.today()
    needed = [today.year] + [today.year + 1] * (today.month == 12)
    missing = [str(year) for year in needed if not holidays.known(year)]
    add("holidays", not missing,
        f"缺少 {'、'.join(missing)} 年的放假安排，工作日提醒暂按周一至周五" if missing else "放假安排已收录")

    log_ok = False
    try:
        log_ok = LOG_PATH.exists() and os.access(LOG_PATH, os.W_OK)
    except OSError:
        pass
    add("logging", log_ok, str(LOG_PATH))

    edge_version = _package_version("edge-tts")
    add("neural_tts", edge_version is not None,
        f"edge-tts {edge_version}; {config.TTS_VOICE}" if edge_version else "edge-tts 未安装")

    ocr_version = _package_version("rapidocr-onnxruntime")
    add("local_ocr", ocr_version is not None,
        f"RapidOCR {ocr_version}" if ocr_version else "rapidocr-onnxruntime 未安装")

    webview_version = _package_version("pywebview")
    add("desktop_webview", webview_version is not None,
        f"pywebview {webview_version}" if webview_version else "pywebview 未安装")

    from jarvis.speech import local_speech_engine, local_speech_status

    speech_status = local_speech_status()
    speech_detail = "sherpa-onnx ready"
    if not speech_status["available"]:
        missing = speech_status["missing"][:2]
        speech_detail = (
            local_speech_engine.load_error
            or ("missing: " + ", ".join(missing) if missing else "package unavailable")
        )
    add("local_speech", speech_status["available"], speech_detail)

    from jarvis.speech import local_tts_engine, local_tts_status

    tts_status = local_tts_status()
    tts_detail = "sherpa-onnx vits-melo ready"
    if not tts_status["available"]:
        missing = tts_status["missing"][:2]
        tts_detail = (
            local_tts_engine.load_error
            or ("missing: " + ", ".join(missing) if missing else "package unavailable")
        )
    add("local_tts", tts_status["available"], tts_detail)

    return {
        "status": "ok" if all(item["ok"] for item in checks) else "degraded",
        "checks": checks,
        "runtime": {
            "version": __version__,
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "pid": os.getpid(),
            "project_root": str(PROJECT_ROOT),
            "core_model": config.CORE_MODEL,
        },
        "metrics": metrics_snapshot(),
    }
