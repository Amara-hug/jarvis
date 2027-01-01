"""Jarvis entry point — desktop app (default) or web server."""

import argparse
import socket
import threading
import time
import webbrowser


from jarvis.config import config

HOST = "127.0.0.1"
PORT = config.PORT


def bind_server_socket(port: int = PORT, host: str = HOST) -> socket.socket:
    """保留已绑定的套接字交给 Uvicorn，避免先探测再绑定的竞争。"""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind((host, port))
    except OSError as exc:
        listener.close()
        raise SystemExit(
            f"无法监听 {host}:{port}，请检查 Jarvis 是否已在运行，或端口是否被其他程序占用。{exc}"
        ) from exc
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
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--web", action="store_true", help="启动网页版 (浏览器访问)")
    mode.add_argument("--desktop", action="store_true", help="启动桌面沉浸式应用 (默认)")
    mode.add_argument("--mobile", action="store_true", help="启动独立手机端，默认仅本机")
    mode.add_argument("--restore", action="store_true", help="从自动备份恢复数据，需要先退出 Jarvis")
    parser.add_argument("--host", help="手机端监听的私有 IPv4 地址")
    parser.add_argument("--port", type=int, help="手机端端口，默认 8801")
    parser.add_argument("--cert", help="手机信任的 HTTPS 证书文件")
    parser.add_argument("--key", help="HTTPS 证书私钥文件")
    args = parser.parse_args()

    if args.mobile:
        import uvicorn
        from jarvis.mobile import create_mobile_app, mobile_origin

        host = args.host or HOST
        port = 8801 if args.port is None else args.port
        try:
            origin = mobile_origin(host, port, args.cert, args.key)
        except ValueError as exc:
            parser.error(str(exc))
        with bind_server_socket(port, host) as listener:
            settings = uvicorn.Config(
                create_mobile_app(origin), host=host, port=port, log_level="warning",
                ssl_certfile=args.cert, ssl_keyfile=args.key, proxy_headers=False,
                access_log=False,
            )
            print(f"  Jarvis 手机端  {origin}  在手机上点击「获取配对码」", flush=True)
            uvicorn.Server(settings).run(sockets=[listener])
    elif any(value is not None for value in (args.host, args.port, args.cert, args.key)):
        parser.error("网络参数仅适用于 --mobile")
    elif args.restore:
        from jarvis.backup import restore
        # Holding the port keeps the desktop and web versions away from the data.
        with bind_server_socket():
            restore()
    elif args.web:
        run_web()
    else:
        run_desktop()


if __name__ == "__main__":
    main()
