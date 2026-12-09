"""Start Siphoned with one double-click.

The launcher owns four jobs:

1. Reuse a Siphoned that is already running for this data folder, or start
   the local receiver on a free localhost port it owns exclusively.
2. Make sure the Albion Data Client sends market scans and sale mails only to
   that receiver. A running client with any other destination is restarted
   in local-only mode; a client started here opens without its window,
   stops when Siphoned stops, and is started again if it crashes. When the
   user quits it, it stays off until they select Start Data Client.
3. Run without a window when asked (``--background``): a windowless copy
   serves the dashboard and writes its messages to ``data/siphoned.log``.
4. Open the dashboard in the default browser.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

from . import __version__
from .autostart import PROJECT_ROOT, windowless_python
from .server import DEFAULT_DATA_DIR, SERVICE_NAME, Store, make_server

# 8765-8775 is commonly taken by other local dashboards; Siphoned stays clear of it.
PREFERRED_PORT = 8790
PORT_RANGE = range(8790, 8830)
CLIENT_NAME = "albiondata-client.exe"
CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
LOG_NAME = "siphoned.log"
_LOCAL_OPENER = build_opener(ProxyHandler({}))
_timestamps = False


def say(message=""):
    if _timestamps:
        message = time.strftime("%Y-%m-%d %H:%M:%S ") + message
    print(message, flush=True)


def use_log_file(data_dir):
    """A windowless run has no console: its messages and errors go to data/siphoned.log."""
    global _timestamps
    path = Path(data_dir) / LOG_NAME
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        mode = "w" if path.is_file() and path.stat().st_size > 1_000_000 else "a"
        stream = open(path, mode, encoding="utf-8", errors="replace", buffering=1)
    except OSError:
        stream = open(os.devnull, "w", encoding="utf-8")
    sys.stdout = sys.stderr = stream
    _timestamps = True
    return path


# --------------------------------------------------------------------------
# Receiver port and identity
# --------------------------------------------------------------------------

def probe(port, timeout=1.0):
    """Return the /api/health payload of a Siphoned receiver on ``port``."""
    try:
        # Never route localhost through a configured HTTP proxy.
        with _LOCAL_OPENER.open(f"http://127.0.0.1:{port}/api/health", timeout=timeout) as response:
            health = json.loads(response.read(65536))
    except (OSError, ValueError):
        return None
    return health if isinstance(health, dict) and health.get("service") == SERVICE_NAME else None


def same_folder(a, b):
    try:
        return Path(a).resolve() == Path(b).resolve()
    except (OSError, TypeError, ValueError):
        return False


def in_synced_folder(path):
    roots = [os.environ.get(name) for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial")]
    path = Path(path).resolve()
    return any(root and path.is_relative_to(Path(root).resolve()) for root in roots)


def find_running(data_dir, ports=PORT_RANGE):
    """Port of a Siphoned receiver already serving ``data_dir``, if any."""
    ports = list(ports)
    with ThreadPoolExecutor(max_workers=len(ports) or 1) as pool:
        for port, health in zip(ports, pool.map(probe, ports)):
            if health and same_folder(health.get("data_dir"), data_dir):
                return port
    return None


def remembered_port(data_dir):
    """The port Siphoned last used for this data folder (it may be a --port outside the usual range)."""
    try:
        port = json.loads((Path(data_dir) / "launcher.json").read_text(encoding="utf-8"))["port"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return port if isinstance(port, int) and 0 < port < 65536 else None


def remember_port(data_dir, port):
    try:
        (Path(data_dir) / "launcher.json").write_text(json.dumps({"port": port}), encoding="utf-8")
    except OSError:
        pass


def instance_ports(data_dir, requested=None):
    """Every port a Siphoned for ``data_dir`` may already serve: requested, last used, then 8790-8829.

    Two receivers on one data folder would both write its database, so a start
    with --port still reuses a Siphoned that runs for this folder on another port.
    """
    return list(dict.fromkeys(p for p in (requested, remembered_port(data_dir), *PORT_RANGE) if p))


def bind_receiver(store, requested=None):
    """Bind the first free port: requested, last used, 8790, then 8791-8829."""
    if requested:
        return make_server(store, requested)
    last = remembered_port(store.data_dir)
    candidates = [last if last in PORT_RANGE else None, PREFERRED_PORT, *PORT_RANGE]
    last_error = None
    for port in dict.fromkeys(p for p in candidates if p):
        try:
            return make_server(store, port)
        except OSError as error:
            last_error = error
    raise OSError(f"No free localhost port between {PORT_RANGE.start} and {PORT_RANGE.stop - 1}: {last_error}")


# --------------------------------------------------------------------------
# Albion Data Client
# --------------------------------------------------------------------------

def client_targets(port):
    """Captures are filed under the game server currently selected in Settings."""
    base = f"http://127.0.0.1:{port}"
    return f"{base}/ingest/current", f"{base}/private/current"


def client_arguments(port):
    public, private = client_targets(port)
    return ["-minimize", "-i", public, "-p", private]


def parse_flags(command_line):
    """Split a Windows command line and return its -i/-p/-d settings."""
    if not command_line:
        return None
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        count = ctypes.c_int()
        shell32 = ctypes.WinDLL("shell32")
        shell32.CommandLineToArgvW.restype = ctypes.POINTER(wintypes.LPWSTR)
        argv = shell32.CommandLineToArgvW(command_line, ctypes.byref(count))
        if not argv:
            return None
        try:
            args = [argv[i] for i in range(count.value)]
        finally:
            ctypes.WinDLL("kernel32").LocalFree(argv)
    else:
        import shlex
        args = shlex.split(command_line)
    flags = {"i": None, "p": None, "d": False}
    index = 1
    while index < len(args):
        arg = args[index]
        name, _, inline = arg.lstrip("-").partition("=")
        if arg.startswith("-") and name in ("i", "p"):
            if inline:
                flags[name] = inline
            elif index + 1 < len(args):
                index += 1
                flags[name] = args[index]
        elif arg.startswith("-") and name == "d":
            flags["d"] = inline.lower() not in ("false", "0") if inline else True
        index += 1
    return flags


def is_local_only(command_line, port):
    """True only when every upload goes to this receiver."""
    flags = parse_flags(command_line)
    if not flags or flags["d"]:
        return False
    public, private = client_targets(port)
    return flags["i"] == public and flags["p"] == private


def running_clients():
    """[(pid, command_line or None)] for running Data Client processes.

    tasklist decides which clients run; PowerShell only adds command lines. A
    client whose command line cannot be read is reported with None (unknown),
    so it is never mistaken for a local-only client.
    """
    if os.name != "nt":
        return []
    lines = _command_lines()
    pids = _tasklist_pids()
    if pids is None:
        return list(lines.items())
    return [(pid, lines.get(pid)) for pid in pids]


def _command_lines():
    script = (f"Get-CimInstance Win32_Process -Filter \"Name='{CLIENT_NAME}'\" | "
              "Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress")
    try:
        result = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                                capture_output=True, text=True, timeout=20,
                                creationflags=CREATE_NO_WINDOW, stdin=subprocess.DEVNULL)
        rows = json.loads(result.stdout) if result.returncode == 0 and result.stdout.strip() else []
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}
    rows = rows if isinstance(rows, list) else [rows]
    return {int(row["ProcessId"]): row.get("CommandLine") for row in rows
            if isinstance(row, dict) and str(row.get("ProcessId", "")).isdigit()}


def _tasklist_pids():
    try:
        result = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {CLIENT_NAME}", "/FO", "CSV", "/NH"],
                                capture_output=True, text=True, timeout=20,
                                creationflags=CREATE_NO_WINDOW, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    pids = []
    for line in result.stdout.splitlines():
        parts = [part.strip('"') for part in line.split('","')]
        if len(parts) > 1 and parts[0].lower() == CLIENT_NAME and parts[1].isdigit():
            pids.append(int(parts[1]))
    return pids


def stop_process(pid):
    try:
        result = subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, text=True,
                                timeout=20, creationflags=CREATE_NO_WINDOW, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def find_client(explicit=None):
    """An explicit path (--client) is used as-is; otherwise check the usual install locations."""
    if explicit:
        return Path(explicit) if Path(explicit).is_file() else None
    candidates = [os.environ.get("ALBION_DATA_CLIENT"),
                  Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Albion Data Client" / CLIENT_NAME,
                  Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Albion Data Client" / CLIENT_NAME,
                  shutil.which(CLIENT_NAME)]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return Path(candidate)
    return None


class _ChildJob:
    """Windows job object: children assigned here stop when Siphoned stops."""

    def __init__(self):
        self.handle = None
        if os.name != "nt":
            return
        import ctypes
        from ctypes import wintypes

        class Basic(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class Extended(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", Basic), ("IoInfo", ctypes.c_uint64 * 6),
                        ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        handle = kernel32.CreateJobObjectW(None, None)
        info = Extended()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if handle and kernel32.SetInformationJobObject(handle, 9, ctypes.byref(info), ctypes.sizeof(info)):
            self.handle = handle
            self._assign = kernel32.AssignProcessToJobObject

    def adopt(self, process):
        return bool(self.handle and self._assign(self.handle, int(process._handle)))


def start_client(exe, port, data_dir, job):
    """Start a local-only client. Its log file is written to the data folder."""
    process = subprocess.Popen([str(exe), *client_arguments(port)], cwd=str(data_dir),
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0)
    job.adopt(process)
    if os.name == "nt":
        threading.Thread(target=hide_windows, args=(process.pid,), name="client-window", daemon=True).start()
    return process


def _user32():
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32")
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    return user32


def _visible_windows():
    """[(window handle, owning process id)] for visible top-level windows."""
    import ctypes
    from ctypes import wintypes
    user32 = _user32()
    visit_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [visit_type, wintypes.LPARAM]
    found = []

    def visit(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            found.append((hwnd, pid.value))
        return True

    user32.EnumWindows(visit_type(visit), 0)
    return found


def _hide_window(hwnd):
    _user32().ShowWindow(hwnd, 0)  # SW_HIDE: hides without activating or focusing anything


def hide_windows(pid, *, deadline=20.0, interval=0.25, settle=2.0, windows=_visible_windows, hide=_hide_window,
                 clock=time.monotonic, sleep=time.sleep):
    """Hide the dashboard window the Data Client opens and focuses at every start.

    Only top-level windows owned by process ``pid`` are touched. Watching ends
    ``settle`` seconds after the last hidden window, or at ``deadline``, so a
    window the user opens later from the client's tray icon stays open.
    """
    start = last_hidden = clock()
    hidden = False
    while clock() - start < deadline and not (hidden and clock() - last_hidden >= settle):
        for hwnd, owner in windows():
            if owner == pid:
                hide(hwnd)
                hidden, last_hidden = True, clock()
        sleep(interval)


def ensure_client(port, data_dir, *, exe=None, job=None, list_clients=running_clients,
                  stop=stop_process, start=start_client, settle=1.5):
    """Leave exactly one local-only client running.

    Returns (status line, process): the process only when Siphoned started it
    here and it is still running.
    """
    exe = find_client(exe)
    if exe is None:
        return ("Albion Data Client: not found. Public prices still work. Install it from "
                "https://www.albion-online-data.com/client/ or set ALBION_DATA_CLIENT to its path."), None
    keep = []
    for pid, command_line in list_clients():
        if is_local_only(command_line, port) and not keep:
            keep.append(pid)
            continue
        if not stop(pid):
            return ("PRIVACY WARNING: an Albion Data Client is running with destinations Siphoned cannot "
                    "verify (it may be running as administrator). Close it from the system tray or Task "
                    "Manager, then start Siphoned again."), None
    if keep:
        return f"Albion Data Client: already running in local-only mode (process {keep[0]}).", None
    try:
        process = start(exe, port, data_dir, job or _ChildJob())
    except OSError as error:
        return f"Albion Data Client could not start ({error}). Siphoned still works with public prices.", None
    time.sleep(settle)
    if process.poll() is not None:
        return (f"Albion Data Client stopped right after starting (exit code {process.returncode}). "
                f"See {Path(data_dir) / 'albiondata-client.log'}."), None
    return "Albion Data Client: started in local-only mode (it stops when Siphoned stops).", process


class ClientKeeper:
    """Keep Siphoned's local-only Data Client running, unless the user turned it off.

    * A client Siphoned started that exits with code 0 was quit by the user
      (tray icon > Quit): it stays off until the user starts it again from the
      dashboard (``resume``). Any other exit code is a crash and is restarted.
    * When no client runs at all, one is started again. A client the user
      started is never fought.
    * After ``max_attempts`` restarts in a row that did not last until the next
      check, it stops trying and says so once.

    ``launch`` returns (status line, process): the process only when Siphoned
    started it. One lock serialises checks and dashboard actions.
    """

    def __init__(self, launch, report, *, list_pids=None, kill=stop_process, interval=10.0, max_attempts=3):
        self.launch, self.report, self.kill = launch, report, kill
        self.list_pids = list_pids or _tasklist_pids
        self.interval, self.max_attempts = interval, max_attempts
        self.attempts = 0
        self.gave_up = False
        self.paused = False
        self.process = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None

    def _launch(self):
        line, self.process = self.launch()
        self.report(line)

    def _own_client_runs(self):
        process = self.process  # read once: the keeper thread may replace it meanwhile
        return process is not None and process.poll() is None

    def control(self):
        """The dashboard's one Data Client action: "start", "stop" or None."""
        if self.paused or self.gave_up:
            return "start"
        return "stop" if self._own_client_runs() else None

    def check(self):
        with self._lock:
            if self.paused or self._stop.is_set():
                return
            if self.process is not None:
                if self._own_client_runs():
                    self.attempts, self.gave_up = 0, False
                    return
                exit_code, self.process = self.process.returncode, None
                if exit_code == 0:
                    self.paused = True
                    self.report("Albion Data Client is off: you closed it.")
                    return
            pids = self.list_pids()
            if pids is None:  # the process list could not be read; try again later
                return
            if pids:
                self.attempts, self.gave_up = 0, False
                return
            if self.attempts >= self.max_attempts:
                if not self.gave_up:
                    self.gave_up = True
                    self.report("Albion Data Client keeps stopping, so Siphoned no longer restarts it. "
                                "Select Start Data Client to try again.")
                return
            self.attempts += 1
            self.report("Albion Data Client had stopped. Starting it again.")
            self._launch()

    def resume(self):
        """Start a local-only client now and keep it running (first start, or the dashboard's Start)."""
        with self._lock:
            if self._stop.is_set() or self._own_client_runs():
                return
            self.paused, self.attempts, self.gave_up = False, 0, False
            self._launch()

    def pause(self):
        """Stop the client Siphoned started and keep it off until ``resume``."""
        with self._lock:
            if self._own_client_runs() and not self.kill(self.process.pid):
                raise OSError("Siphoned could not stop the Albion Data Client. Close it from its tray icon.")
            self.paused, self.process = True, None
            self.report("Albion Data Client is off: you stopped it.")

    def _run(self):
        while not self._stop.wait(self.interval):
            self.check()

    def start(self):
        self._thread = threading.Thread(target=self._run, name="client-keeper", daemon=True)
        self._thread.start()

    def stop(self, timeout=30.0):
        """Stop checking; a start already under way finishes, so its client joins the job first."""
        self._stop.set()
        if self._thread:
            self._thread.join(timeout)
        if self._lock.acquire(timeout=timeout):
            self._lock.release()


# --------------------------------------------------------------------------
# Background start
# --------------------------------------------------------------------------

def spawn_detached(command, cwd):
    """Start a process that never shows a window and outlives the window that started it."""
    options = dict(cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, close_fds=True)
    if os.name != "nt":
        return subprocess.Popen(command, start_new_session=True, **options)
    flags = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
    try:
        # Leave the job of the console that started us, so closing it cannot stop Siphoned.
        return subprocess.Popen(command, creationflags=flags | CREATE_BREAKAWAY_FROM_JOB, **options)
    except OSError:
        return subprocess.Popen(command, creationflags=flags, **options)


def log_size(data_dir):
    try:
        return (Path(data_dir) / LOG_NAME).stat().st_size
    except OSError:
        return 0


def log_tail(data_dir, since=0, lines=15):
    """The last lines written to the log after byte ``since``; all of it if the log was emptied."""
    try:
        with open(Path(data_dir) / LOG_NAME, "rb") as log:
            log.seek(since if log.seek(0, os.SEEK_END) >= since else 0)
            text = log.read().decode("utf-8", errors="replace")
    except OSError:
        return []
    return text.splitlines()[-lines:]


def start_in_background(args, data_dir, wait=45.0):
    """Start a windowless Siphoned, wait until its dashboard answers, then return."""
    command = [str(windowless_python()), "-m", "siphoned", "--headless", "--no-browser",
               "--data-dir", str(data_dir)]
    if args.port:
        command += ["--port", str(args.port)]
    if args.client:
        command += ["--client", str(args.client.resolve())]
    if args.no_client:
        command.append("--no-client")
    ports = instance_ports(data_dir, args.port)
    log = data_dir / LOG_NAME
    log_start = log_size(data_dir)  # earlier runs' messages must not be shown as this run's
    say("Starting Siphoned in the background...")
    try:
        process = spawn_detached(command, PROJECT_ROOT)
    except OSError as error:
        say(f"Could not start Siphoned: {error}")
        return 1
    deadline = time.monotonic() + wait
    port = None
    while port is None and time.monotonic() < deadline:
        port = find_running(data_dir, ports)
        if port is None:
            if process.poll() is not None:
                port = find_running(data_dir, ports)  # another start may have won the race
                break
            time.sleep(0.5)
    if port is None:
        if process.poll() is None:
            say(f"Siphoned is still starting. If the dashboard does not open, see {log}.")
            return 1
        lines = log_tail(data_dir, log_start)
        if not lines:
            say(f"Siphoned stopped while starting (exit code {process.returncode}) and wrote nothing to {log}.")
            return 1
        say(f"Siphoned stopped while starting. The end of {log}:")
        for line in lines:
            say("  " + line)
        return 1
    url = f"http://127.0.0.1:{port}"
    if process.poll() is None:
        say(f"Siphoned runs in the background at {url} (process {process.pid}).")
        say("You can close this window. To stop Siphoned, select Stop at the top right of the dashboard, "
            "then select it again.")
    else:
        say(f"Siphoned is already running at {url}.")
    if not args.no_browser:
        webbrowser.open(url)
    return 0


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------

def parse_args(argv=None):
    parser = argparse.ArgumentParser(prog="Siphoned", description="Start Siphoned and the local-only Data Client.")
    parser.add_argument("--background", action="store_true",
                        help="run without a window; stop it from the dashboard (Siphoned.bat uses this)")
    parser.add_argument("--headless", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR,
                        help="folder that holds albion_quant.sqlite3 (default: data beside the program)")
    parser.add_argument("--port", type=int, help="use exactly this localhost port")
    parser.add_argument("--client", type=Path, help="path to albiondata-client.exe")
    parser.add_argument("--no-client", action="store_true", help="do not start or change the Data Client")
    parser.add_argument("--no-browser", action="store_true", help="do not open the dashboard")
    args = parser.parse_args(argv)
    if args.port is not None and not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    return args


def main(argv=None):
    args = parse_args(argv)
    data_dir = args.data_dir.resolve()
    if args.headless:
        use_log_file(data_dir)
    say(f"Siphoned {__version__}")
    running = find_running(data_dir, instance_ports(data_dir, args.port))
    if running:
        url = f"http://127.0.0.1:{running}"
        say(f"Siphoned is already running at {url}.")
        if not args.no_browser:
            webbrowser.open(url)
        return 0
    if args.background:
        return start_in_background(args, data_dir)
    store = Store(data_dir)
    try:
        httpd = bind_receiver(store, args.port)
    except OSError as error:
        store.close()
        say(f"Could not start Siphoned: {error}")
        return 1
    httpd.background = args.headless
    port = httpd.server_port
    url = f"http://127.0.0.1:{port}"
    remember_port(data_dir, port)
    say(f"Dashboard: {url}")
    say(f"Data folder: {data_dir}")
    if in_synced_folder(data_dir):
        say("Note: the data folder is inside OneDrive. Sync can briefly lock the database; if saving ever "
            "fails, move the whole Siphoned folder somewhere OneDrive does not sync (e.g. C:\\Siphoned).")

    def report(line):
        httpd.client_status = line
        say(line)

    keeper = starter = None
    if args.no_client:
        report("Albion Data Client: not managed (--no-client).")
    else:
        job = _ChildJob()

        def launch():
            return ensure_client(port, data_dir, exe=args.client, job=job)

        keeper = ClientKeeper(launch, report) if find_client(args.client) else None
        httpd.client_keeper = keeper  # the dashboard's Start / Stop Data Client

        def first_start():
            if keeper:
                keeper.resume()
                keeper.start()
            else:
                report(launch()[0])

        # The process scan and client start take a few seconds; the dashboard answers meanwhile.
        report("Albion Data Client: starting...")
        starter = threading.Thread(target=first_start, name="client-start", daemon=True)
        starter.start()
    if args.headless:
        say("Running in the background. To stop it, select Stop at the top right of the dashboard.")
    else:
        say("Keep this window open while you trade. Close it to stop Siphoned.")
    if not args.no_browser:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        # Release the port first: the dashboard shows "not running" at once and a new start can bind it.
        httpd.server_close()
        if keeper:
            keeper.stop()
        if starter:
            starter.join(timeout=30)  # a client started now must join the job before Siphoned exits
        store.close()
        say("Siphoned stopped.")
    return 0
