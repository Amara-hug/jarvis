"""A short status report about this computer. Nothing here identifies the user."""

import ctypes
import os
import platform
import shutil
import sys
import time


def system_name() -> str:
    if sys.platform != "win32":
        return f"{platform.system()} {platform.release()}"
    build = sys.getwindowsversion().build
    # Windows 11 still calls itself version 10.
    return f"Windows {'11' if build >= 22000 else platform.release()}（内部版本 {build}）"


class _Memory(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("load", ctypes.c_uint32),
                *((name, ctypes.c_uint64) for name in (
                    "total", "available", "page_total", "page_available",
                    "virtual_total", "virtual_available", "extended"))]


class _Power(ctypes.Structure):
    _fields_ = [("plugged_in", ctypes.c_uint8), ("flag", ctypes.c_uint8),
                ("percent", ctypes.c_uint8), ("saver", ctypes.c_uint8),
                ("seconds_left", ctypes.c_uint32), ("seconds_full", ctypes.c_uint32)]


def _cpu_load(kernel32, interval: float = 0.3) -> int:
    def sample():
        idle, kernel, user = (ctypes.c_uint64() for _ in range(3))
        kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user))
        # Windows counts the idle time as part of the kernel time.
        return idle.value, kernel.value + user.value

    idle, total = sample()
    time.sleep(interval)
    idle_now, total_now = sample()
    return round(100 * (1 - (idle_now - idle) / max(1, total_now - total)))


def _gigabytes(size: int) -> str:
    return f"{size / 1024 ** 3:.1f} GB"


def _memory(kernel32) -> "_Memory | None":
    memory = _Memory(size=ctypes.sizeof(_Memory))
    return memory if kernel32.GlobalMemoryStatusEx(ctypes.byref(memory)) else None


def usage() -> dict:
    """CPU and memory use in percent for the status panel."""
    if sys.platform != "win32":
        return {}
    kernel32 = ctypes.windll.kernel32
    memory = _memory(kernel32)
    return {"cpu": _cpu_load(kernel32), **({"memory": memory.load} if memory else {})}


def _windows_status() -> dict:
    kernel32 = ctypes.windll.kernel32
    report = {"CPU 使用率": f"{_cpu_load(kernel32)}%"}
    memory = _memory(kernel32)
    if memory:
        report["内存"] = (f"共 {_gigabytes(memory.total)}，可用 {_gigabytes(memory.available)}，"
                        f"已用 {memory.load}%")
    power = _Power()
    if kernel32.GetSystemPowerStatus(ctypes.byref(power)) and power.percent <= 100:
        state = {0: "使用电池", 1: "已接通电源"}.get(power.plugged_in, "电源状态未知")
        report["电池"] = f"{power.percent}%，{state}"
    kernel32.GetTickCount64.restype = ctypes.c_uint64
    minutes = kernel32.GetTickCount64() // 60000
    report["已运行"] = f"{minutes // 1440} 天 {minutes // 60 % 24} 小时 {minutes % 60} 分"
    return report


def system_info() -> dict:
    report = {"系统": system_name(), "处理器核心": os.cpu_count(), "架构": platform.machine()}
    if sys.platform == "win32":
        report.update(_windows_status())
    drive = os.environ.get("SystemDrive", "") + os.sep
    disk = shutil.disk_usage(drive)
    report["系统盘"] = f"共 {_gigabytes(disk.total)}，剩余 {_gigabytes(disk.free)}"
    return report
