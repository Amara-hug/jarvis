"""Jarvis entry point — desktop app (default) or web server."""

import sys
import os
import socket
import webbrowser
import threading
import time
import subprocess
import argparse


HOST = "127.0.0.1"
PORT = 8800


def free_port(port: int = PORT, host: str = HOST):
    """如果端口被占用, 释放旧实例占用的端口。

    正常启动时先用 socket 做一次毫秒级探测，避免每次都执行较慢的
    ``netstat``。只有确认端口已被监听后才查询并结束旧进程。
    """
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.settimeout(0.12)
    try:
        if probe.connect_ex((host, port)) != 0:
            return
    finally:
        probe.close()

    try:
        result = subprocess.run(
            ["netstat", "-ano"],
            capture_output=True, text=True, timeout=3,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        for line in result.stdout.split("\n"):
            if f"{host}:{port}" in line and "LISTENING" in line:
                parts = line.strip().split()
                pid = parts[-1]
                print(f"  端口 {port} 被 PID {pid} 占用, 正在释放...")
                subprocess.run(
                    ["taskkill", "/PID", pid, "/F"],
                    capture_output=True, timeout=3,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                time.sleep(0.15)
                break
    except Exception:
        pass


def run_web():
    """Launch web browser version (legacy)."""
    import uvicorn
    from jarvis.server import app

    free_port()

    def open_browser():
        time.sleep(1.5)
        webbrowser.open(f"http://{HOST}:{PORT}")

    threading.Thread(target=open_browser, daemon=True).start()

    print()
    print("  ╔═══════════════════════════╗")
    print("  ║    J A R V I S  (Web)     ║")
    print(f"  ║  http://{HOST}:{PORT}     ║")
    print("  ╚═══════════════════════════╝")
    print()

    try:
        uvicorn.run(app, host=HOST, port=PORT, log_level="warning")
    except KeyboardInterrupt:
        print("\n  再见。")
    except Exception as e:
        if "10048" in str(e) or "address" in str(e).lower():
            print(f"\n  端口 {PORT} 被占用, 请关闭其他程序后重试。")
        else:
            print(f"\n  启动失败: {e}")
        input("\n  按 Enter 退出...")


def run_desktop():
    """Launch immersive desktop app."""
    print()
    print("  ╔══════════════════════════════╗")
    print("  ║   J.A.R.V.I.S.  启动中...  ║")
    print("  ║   说 'Jarvis' 或 '贾维斯'  ║")
    print("  ║   唤醒我                    ║")
    print("  ║   点击宠物 → 展开全屏界面  ║")
    print("  ║   Ctrl+Shift+J  呼出/隐藏  ║")
    print("  ║   Ctrl+M  全局语音输入      ║")
    print("  ║   ESC 缩回桌面宠物         ║")
    print("  ╚══════════════════════════════╝")
    print()

    from jarvis.desktop import JarvisDesktopApp
    app = JarvisDesktopApp(port=PORT)
    app.run()


def main():
    parser = argparse.ArgumentParser(description="J.A.R.V.I.S. 私人管家系统")
    parser.add_argument("--web", action="store_true",
                        help="启动网页版 (浏览器访问)")
    parser.add_argument("--desktop", action="store_true", default=True,
                        help="启动桌面沉浸式应用 (默认)")
    args = parser.parse_args()

    if args.web:
        run_web()
    else:
        run_desktop()


if __name__ == "__main__":
    main()
