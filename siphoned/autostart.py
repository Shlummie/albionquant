"""Optional: start Siphoned in the background when the user signs in to Windows.

The entry is one per-user value under the registry ``Run`` key. It runs
``Siphoned.pyw`` with ``pythonw.exe``, so no window opens, and it names the data
folder explicitly so the right records are used. Nothing is written until the
user turns the option on in the dashboard.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = PROJECT_ROOT / "Siphoned.pyw"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
# Task Manager's Startup tab turns a Run entry off here without removing it.
APPROVED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
VALUE_NAME = "Siphoned"


def windowless_python():
    """pythonw.exe beside the running interpreter: it never opens a console window."""
    executable = Path(sys.executable)
    candidate = executable.with_name("pythonw.exe")
    return candidate if candidate.is_file() else executable


def _target(data_dir):
    # Everything after the interpreter. Comparing this part keeps the option on
    # when Siphoned later runs under another Python version.
    return subprocess.list2cmdline([str(SCRIPT), "--no-browser", "--data-dir", str(Path(data_dir).resolve())])


def command(data_dir):
    return subprocess.list2cmdline([str(windowless_python())]) + " " + _target(data_dir)


def _interpreter(value):
    """The program a Run entry starts: its first, possibly quoted, word."""
    if value.startswith('"'):
        return value[1:].split('"', 1)[0]
    return value.split(" ", 1)[0]


def available():
    return os.name == "nt" and SCRIPT.is_file()


def _read(key):
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as handle:
            value, _ = winreg.QueryValueEx(handle, VALUE_NAME)
    except OSError:
        return None
    return value


def _read_value(key):
    value = _read(key)
    return value if isinstance(value, str) else None


def _turned_off_in_windows(approved):
    # The first byte of the StartupApproved value is odd (03) when the entry is turned off.
    data = _read(approved)
    return isinstance(data, bytes) and bool(data) and data[0] & 1 == 1


def status(data_dir, key=RUN_KEY, approved=APPROVED_KEY):
    if not available():
        return {"available": False, "enabled": False}
    value = _read_value(key)
    enabled = (bool(value) and value.endswith(" " + _target(data_dir))
               # A removed or upgraded Python leaves an entry that no longer starts anything.
               and Path(_interpreter(value)).is_file()
               and not _turned_off_in_windows(approved))
    return {"available": True, "enabled": enabled}


def set_enabled(enabled, data_dir, key=RUN_KEY, approved=APPROVED_KEY):
    if not available():
        raise ValueError("Starting at sign-in needs Windows and the Siphoned.pyw file beside Siphoned.bat.")
    import winreg
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as handle:
        if enabled:
            winreg.SetValueEx(handle, VALUE_NAME, 0, winreg.REG_SZ, command(data_dir))
        else:
            try:
                winreg.DeleteValue(handle, VALUE_NAME)
            except FileNotFoundError:
                pass
    if enabled:
        # Without this, an entry turned off in Task Manager would stay off.
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, approved, 0, winreg.KEY_SET_VALUE) as handle:
                winreg.DeleteValue(handle, VALUE_NAME)
        except FileNotFoundError:
            pass
    return status(data_dir, key, approved)
