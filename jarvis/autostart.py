"""Start Jarvis when the current user signs in to Windows."""

import sys
from pathlib import Path

from jarvis.config import PROJECT_ROOT

RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
# Task Manager keeps its own switch here. An odd first byte means "disabled".
APPROVED = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
NAME = "JarvisDesktop"


def _command() -> str:
    """Use full paths. At sign-in there is no working directory and maybe no file association."""
    windowless = Path(sys.executable).with_name("pythonw.exe")
    python = windowless if windowless.exists() else sys.executable
    return f'"{python}" "{PROJECT_ROOT / "start_jarvis.pyw"}"'


def _read(path: str):
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            return winreg.QueryValueEx(key, NAME)[0]
    except FileNotFoundError:
        return None


def _delete(path: str):
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, NAME)
    except FileNotFoundError:
        pass


def enabled() -> bool:
    """False as well when the entry belongs to a copy of the project in another folder."""
    if sys.platform != "win32":
        return False
    approved = _read(APPROVED)
    return _read(RUN) == _command() and not (approved and approved[0] % 2)


def switch(on: bool):
    """Raises OSError when Windows or a security program refuses the change."""
    import winreg
    if not on:
        _delete(RUN)
        return
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN) as key:
        winreg.SetValueEx(key, NAME, 0, winreg.REG_SZ, _command())
    _delete(APPROVED)
