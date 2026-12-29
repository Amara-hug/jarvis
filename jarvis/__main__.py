"""Jarvis entry point — desktop app (default) or web server."""

import argparse
import socket
import threading
import time
import webbrowser


HOST = "127.0.0.1"
PORT = 8800


def bind_server_socket(port: int = PORT, host: str = HOST) -> socket.socket:
    """保留已绑定的套接字交给 Uvicorn，避免先探测再绑定的竞争。"""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind((host, port))
    except OSError as exc:
        listener.close()
        raise SystemExit(f"无法监听 {host}:{port}，请检查端口是否被占用。{exc}") from exc
    return listener


def run_web():
    """Launch web browser version (legacy)."""
    with bind_server_socket() as listener:
        import uvicorn
        from jarvis.server import app

        server = uvicorn.Server(uvicorn.Config(app, host=HOST, port=PORT, log_level="warning"))

        def open_browser():
            for _ in range(100):
                if server.should_exit:
                    return
                if server.started:
                    webbrowser.open(f"http://{HOST}:{PORT}")
                    return
                time.sleep(0.1)

        threading.Thread(target=open_browser, daemon=True).start()
        print(f"  J.A.R.V.I.S. (Web)  http://{HOST}:{PORT}")
        try:
            server.run(sockets=[listener])
        except KeyboardInterrupt:
            print("\n  再见。")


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
