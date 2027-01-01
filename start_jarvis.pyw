"""Start Jarvis without a console window. Used by the tray option that starts it with Windows."""
import logging
import os
import sys

# At sign-in Windows starts programs in its own folder.
os.chdir(os.path.dirname(os.path.abspath(__file__)))
# Without a console there is no output, and libraries that ask for a terminal would fail.
for _name in ("stdout", "stderr"):
    if getattr(sys, _name) is None:
        setattr(sys, _name, open(os.devnull, "w", encoding="utf-8"))


def show(message: str):
    import ctypes
    ctypes.windll.user32.MessageBoxW(None, message, "Jarvis", 0x30)


if __name__ == "__main__":
    try:
        from jarvis.__main__ import main
        main()
    except SystemExit as stop:
        if isinstance(stop.code, str):
            show(stop.code)
    except ImportError as exc:
        show(f"缺少依赖 {exc.name}。请在项目文件夹中运行 python -m pip install -r requirements.txt\n\n{exc}")
    except Exception as exc:
        logging.getLogger("jarvis").exception("Jarvis did not start")
        show(f"Jarvis 没有启动成功。{type(exc).__name__}: {exc}")
