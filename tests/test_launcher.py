"""One-click launcher: port ownership, instance reuse, and local-only Data Client control."""
import contextlib
import http.server
import io
import importlib.util
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
import uuid
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from siphoned import autostart, launcher
from siphoned.server import Store, make_server

ROOT = Path(__file__).resolve().parents[1]
NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def command(*args):
    return subprocess.list2cmdline([r"C:\Program Files\Albion Data Client\albiondata-client.exe", *args])


class ClientFlagsTest(unittest.TestCase):
    def test_only_exact_localhost_targets_count_as_local_only(self):
        public, private = launcher.client_targets(8766)
        self.assertTrue(launcher.is_local_only(command("-minimize", "-i", public, "-p", private), 8766))
        self.assertTrue(launcher.is_local_only(command(f"-i={public}", f"--p={private}"), 8766))
        rejected = {
            "default community upload": command("-minimize"),
            "different port": command("-i", public.replace("8766", "8765"), "-p", private.replace("8766", "8765")),
            "extra community target": command("-i", public + ",http+pow://albion-online-data.com", "-p", private),
            "private mails elsewhere": command("-i", public),
            "uploads disabled": command("-i", public, "-p", private, "-d"),
            "unknown command line": None,
        }
        for label, line in rejected.items():
            with self.subTest(label):
                self.assertFalse(launcher.is_local_only(line, 8766))

    def test_client_is_started_with_server_independent_routes(self):
        self.assertEqual(launcher.client_arguments(8790), [
            "-minimize", "-i", "http://127.0.0.1:8790/ingest/current",
            "-p", "http://127.0.0.1:8790/private/current"])

    @unittest.mock.patch.object(launcher, "os")
    def test_clients_without_a_readable_command_line_count_as_unknown(self, fake_os):
        fake_os.name = "nt"
        with unittest.mock.patch.object(launcher, "_tasklist_pids", return_value=[10, 11]), \
                unittest.mock.patch.object(launcher, "_command_lines", return_value={10: command("-minimize")}):
            self.assertEqual(launcher.running_clients(), [(10, command("-minimize")), (11, None)])
        # If PowerShell fails entirely, every client tasklist sees is unknown and will be restarted.
        with unittest.mock.patch.object(launcher, "_tasklist_pids", return_value=[12]), \
                unittest.mock.patch.object(launcher, "_command_lines", return_value={}):
            self.assertEqual(launcher.running_clients(), [(12, None)])

    def test_health_probe_ignores_http_proxy_settings(self):
        with tempfile.TemporaryDirectory() as data:
            store = Store(Path(data))
            httpd = make_server(store, 0)
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            try:
                with unittest.mock.patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:9",
                                                           "http_proxy": "http://127.0.0.1:9"}):
                    self.assertEqual(launcher.find_running(data, [httpd.server_port]), httpd.server_port)
            finally:
                httpd.shutdown()
                httpd.server_close()
                thread.join(5)
                store.close()


class FakeProcess:
    """A client process: ``returncode`` None while it runs."""

    def __init__(self, pid=900, returncode=None):
        self.pid, self.returncode = pid, returncode

    def poll(self):
        return self.returncode


class EnsureClientTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.exe = Path(self.dir.name) / launcher.CLIENT_NAME
        self.exe.write_bytes(b"")
        self.started, self.stopped = [], []
        public, private = launcher.client_targets(8790)
        self.local = command("-minimize", "-i", public, "-p", private)

    def tearDown(self):
        self.dir.cleanup()

    def ensure(self, clients, stop_ok=True):
        def stop(pid):
            self.stopped.append(pid)
            return stop_ok

        def start(exe, port, data_dir, job):
            self.started.append((exe, port))
            return self.process

        self.process = FakeProcess()
        return launcher.ensure_client(8790, self.dir.name, exe=self.exe, list_clients=lambda: clients,
                                      stop=stop, start=start, settle=0)

    def test_keeps_a_matching_local_only_client(self):
        message, process = self.ensure([(11, self.local)])
        self.assertIn("already running in local-only mode", message)
        self.assertIsNone(process)  # not Siphoned's own client
        self.assertEqual((self.started, self.stopped), ([], []))

    def test_restarts_a_client_that_uploads_elsewhere(self):
        message, process = self.ensure([(12, command("-minimize")), (13, None)])
        self.assertEqual(self.stopped, [12, 13])
        self.assertEqual(self.started, [(self.exe, 8790)])
        self.assertIs(process, self.process)

    def test_duplicate_local_clients_are_reduced_to_one(self):
        self.ensure([(14, self.local), (15, self.local)])
        self.assertEqual((self.stopped, self.started), ([15], []))

    def test_unstoppable_unknown_client_blocks_with_privacy_warning(self):
        message, process = self.ensure([(16, None)], stop_ok=False)
        self.assertIn("PRIVACY WARNING", message)
        self.assertEqual((self.started, process), ([], None))

    def test_missing_client_is_reported_without_touching_processes(self):
        message, process = launcher.ensure_client(8790, self.dir.name, exe=Path(self.dir.name) / "missing.exe",
                                                  list_clients=lambda: self.fail("must not inspect processes"))
        self.assertIn("not found", message)
        self.assertIsNone(process)


class PortTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.dir.name))

    def tearDown(self):
        self.store.close()
        self.dir.cleanup()

    def test_skips_a_port_held_by_another_program_and_remembers_its_own(self):
        other = http.server.ThreadingHTTPServer(("127.0.0.1", 0), http.server.BaseHTTPRequestHandler)
        busy = other.server_address[1]
        free = socket.socket()
        free.bind(("127.0.0.1", 0))
        spare = free.getsockname()[1]
        free.close()
        original = launcher.PORT_RANGE, launcher.PREFERRED_PORT
        launcher.PORT_RANGE, launcher.PREFERRED_PORT = [busy, spare], busy
        try:
            httpd = launcher.bind_receiver(self.store)
            self.assertEqual(httpd.server_port, spare)
            httpd.server_close()
        finally:
            launcher.PORT_RANGE, launcher.PREFERRED_PORT = original
            other.server_close()


def serve(store):
    httpd = make_server(store, 0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, thread


class AppStatusTest(unittest.TestCase):
    def test_app_status_reports_live_game_data(self):
        from test_receiver import order
        with tempfile.TemporaryDirectory() as data:
            store = Store(Path(data))
            httpd, thread = serve(store)
            try:
                now = time.time()
                store.ingest("west", "marketorders.ingest",
                             {"Orders": [order(price=20_000_000, amount=1, item="T8_2H_BOW", city="3003")]}, now)
                with urlopen(f"http://127.0.0.1:{httpd.server_port}/api/app", timeout=5) as response:
                    connection = json.loads(response.read())["connection"]
                self.assertEqual(connection["status"], "receiving")
                self.assertEqual(connection["last_capture"], now)
            finally:
                httpd.shutdown()
                httpd.server_close()
                thread.join(5)
                store.close()


class InstanceTest(unittest.TestCase):
    def test_start_with_another_port_reuses_the_receiver_for_this_folder(self):
        with tempfile.TemporaryDirectory() as data:
            store = Store(Path(data))
            httpd, thread = serve(store)  # e.g. a Siphoned started earlier with --port
            launcher.remember_port(data, httpd.server_port)
            output = io.StringIO()
            try:
                with unittest.mock.patch.object(launcher, "bind_receiver",
                                                side_effect=AssertionError("a second receiver was started")), \
                        contextlib.redirect_stdout(output):
                    status = launcher.main(["--data-dir", data, "--port", str(free_port()),
                                            "--no-client", "--no-browser"])
                self.assertEqual(status, 0)
                self.assertIn(f"http://127.0.0.1:{httpd.server_port}", output.getvalue())
            finally:
                httpd.shutdown()
                httpd.server_close()
                thread.join(5)
                store.close()

    def test_failed_background_start_shows_only_its_own_log_lines(self):
        class Exited:
            pid, returncode = 4242, 3

            def poll(self):
                return self.returncode

        with tempfile.TemporaryDirectory() as data:
            (Path(data) / launcher.LOG_NAME).write_text("old run: database is locked\n", encoding="utf-8")
            args = launcher.parse_args(["--background", "--no-client", "--no-browser", "--data-dir", data])
            output = io.StringIO()
            with unittest.mock.patch.object(launcher, "spawn_detached", return_value=Exited()), \
                    unittest.mock.patch.object(launcher, "find_running", return_value=None), \
                    contextlib.redirect_stdout(output):
                self.assertEqual(launcher.start_in_background(args, Path(data), wait=5), 1)
            self.assertNotIn("old run", output.getvalue())
            self.assertIn("exit code 3", output.getvalue())

            with open(Path(data) / launcher.LOG_NAME, "a", encoding="utf-8") as log:
                start = log.tell()
                log.write("new run: Traceback\n")
            self.assertEqual(launcher.log_tail(data, start), ["new run: Traceback"])
            self.assertEqual(launcher.log_tail(data, start + 10_000)[0], "old run: database is locked")


def port_released(port, timeout):
    """True once another program could bind ``port`` (a new Siphoned start, for example)."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        with socket.socket() as candidate:
            try:
                candidate.bind(("127.0.0.1", port))
                return True
            except OSError:
                pass
        time.sleep(0.1)
    return False


class StopTest(unittest.TestCase):
    def assert_refused_from_other_pages(self, port, path, body):
        attempts = {
            "another website": {"Origin": "http://evil.example"},
            "sandboxed or file page": {"Origin": "null"},
            "another local port": {"Origin": f"http://127.0.0.1:{port + 1}"},
            "DNS rebinding": {"Host": f"evil.example:{port}"},
            "plain HTML form": {"Content-Type": "text/plain"},
        }
        for label, headers in attempts.items():
            with self.subTest(label):
                request = Request(f"http://127.0.0.1:{port}{path}", json.dumps(body).encode(),
                                  {"Content-Type": "application/json", **headers})
                with self.assertRaises(HTTPError) as caught:
                    urlopen(request, timeout=5)
                caught.exception.close()
                self.assertIn(caught.exception.code, (400, 403))

    def test_only_the_local_dashboard_can_stop_siphoned(self):
        with tempfile.TemporaryDirectory() as data:
            store = Store(Path(data))
            httpd, thread = serve(store)
            port = httpd.server_port
            try:
                self.assert_refused_from_other_pages(port, "/api/app/stop", {})
                self.assertTrue(thread.is_alive())
                self.assertEqual(post(port, "/api/app/stop", {}, origin=f"http://localhost:{port}")[0], 200)
                thread.join(10)
                self.assertFalse(thread.is_alive(), "the dashboard's Stop did not stop the server")
            finally:
                if thread.is_alive():
                    httpd.shutdown()
                httpd.server_close()
                store.close()

    def test_dashboard_starts_and_stops_siphoneds_data_client(self):
        launched, killed = [], []

        def launch():
            launched.append(1)
            return "Albion Data Client: started in local-only mode.", FakeProcess(41)

        def kill(pid):
            killed.append(pid)
            return True

        with tempfile.TemporaryDirectory() as data:
            store = Store(Path(data))
            httpd, thread = serve(store)
            port = httpd.server_port
            try:
                self.assertEqual(post(port, "/api/app/client", {"action": "start"})[0], 400)  # not managed
                httpd.client_keeper = launcher.ClientKeeper(
                    launch, lambda line: setattr(httpd, "client_status", line), kill=kill)
                self.assert_refused_from_other_pages(port, "/api/app/client", {"action": "start"})
                self.assertEqual(launched, [])
                status, app = post(port, "/api/app/client", {"action": "start"})
                self.assertEqual((status, app["client_action"], len(launched)), (200, "stop", 1))
                self.assert_refused_from_other_pages(port, "/api/app/client", {"action": "stop"})
                self.assertEqual(killed, [])
                status, app = post(port, "/api/app/client", {"action": "stop"})
                self.assertEqual((status, app["client_action"], killed), (200, "start", [41]))
                self.assertEqual(app["client"], "Albion Data Client is off: you stopped it.")
                self.assertEqual(post(port, "/api/app/client", {"action": "restart"})[0], 400)
            finally:
                httpd.shutdown()
                httpd.server_close()
                thread.join(5)
                store.close()

    def test_stop_frees_the_port_while_the_client_start_is_still_running(self):
        started, release, result = threading.Event(), threading.Event(), []

        def slow_client_start(*args, **kwargs):
            started.set()
            release.wait(20)
            return "Albion Data Client: started.", None

        with tempfile.TemporaryDirectory() as data:
            port = free_port()
            with unittest.mock.patch.object(launcher, "find_client", return_value=Path("albiondata-client.exe")), \
                    unittest.mock.patch.object(launcher, "ensure_client", side_effect=slow_client_start), \
                    contextlib.redirect_stdout(io.StringIO()):
                runner = threading.Thread(target=lambda: result.append(launcher.main(
                    ["--data-dir", data, "--port", str(port), "--no-browser"])))
                runner.start()
                try:
                    self.assertIsNotNone(wait_for_health(port), "receiver did not start")
                    self.assertTrue(started.wait(10))
                    self.assertEqual(post(port, "/api/app/stop", {})[0], 200)
                    self.assertTrue(port_released(port, 5), "the port stayed taken while the client was starting")
                    self.assertTrue(runner.is_alive())  # still waiting for the client start to finish
                finally:
                    release.set()
                    runner.join(20)
            self.assertEqual(result, [0])


class ClientKeeperTest(unittest.TestCase):
    def keeper(self, process_lists=(), processes=()):
        """``launch`` hands out ``processes`` in turn (None: Siphoned did not start one)."""
        self.launches, self.reports, self.killed = 0, [], []
        lists, started = iter(process_lists), iter(processes)

        def launch():
            self.launches += 1
            return "launched", next(started, None)

        def kill(pid):
            self.killed.append(pid)
            return True

        return launcher.ClientKeeper(launch, self.reports.append, list_pids=lambda: next(lists), kill=kill,
                                     max_attempts=2)

    def test_restarts_only_when_no_client_runs(self):
        keeper = self.keeper([[5], None, []])  # running, unreadable process list, none running
        for _ in range(3):
            keeper.check()
        self.assertEqual(self.launches, 1)

    def test_stops_retrying_after_failed_restarts_until_a_client_runs_again(self):
        keeper = self.keeper([[], [], [], [], [7], []])
        for _ in range(4):
            keeper.check()
        self.assertEqual(self.launches, 2)
        self.assertEqual(sum("no longer restarts" in line for line in self.reports), 1)
        self.assertEqual(keeper.control(), "start")  # the dashboard offers to try again
        keeper.check()  # a client runs again: the attempt count resets
        keeper.check()
        self.assertEqual(self.launches, 3)

    def test_a_client_the_user_quit_stays_off_until_started_again(self):
        first, second = FakeProcess(41), FakeProcess(42)
        keeper = self.keeper(processes=[first, second])  # no process list: it must not be needed
        keeper.resume()
        self.assertEqual(keeper.control(), "stop")
        first.returncode = 0  # tray icon > Quit
        for _ in range(3):
            keeper.check()
        self.assertEqual(self.launches, 1)
        self.assertEqual(self.reports[-1], "Albion Data Client is off: you closed it.")
        self.assertEqual(keeper.control(), "start")
        keeper.resume()  # Start Data Client in the dashboard
        self.assertEqual((self.launches, keeper.control()), (2, "stop"))

    def test_a_client_that_crashed_is_started_again(self):
        crashed = FakeProcess(41)
        keeper = self.keeper([[]], processes=[crashed, FakeProcess(42)])
        keeper.resume()
        crashed.returncode = 0xC0000005
        keeper.check()
        self.assertEqual((self.launches, keeper.control()), (2, "stop"))

    def test_dashboard_stop_ends_only_siphoneds_client_and_pauses(self):
        own = FakeProcess(41)
        keeper = self.keeper(processes=[own])
        keeper.resume()
        keeper.pause()
        self.assertEqual(self.killed, [41])
        keeper.check()  # paused: no process scan, no restart
        self.assertEqual((self.launches, keeper.control()), (1, "start"))
        self.killed.clear()
        other = self.keeper([[77]])  # a client Siphoned did not start
        other.check()
        other.pause()
        self.assertEqual(self.killed, [])

    def test_stop_that_fails_keeps_the_client_controls(self):
        keeper = self.keeper(processes=[FakeProcess(41)])
        keeper.kill = lambda pid: False
        keeper.resume()
        with self.assertRaises(OSError):
            keeper.pause()
        self.assertEqual(keeper.control(), "stop")

    def test_stop_waits_for_a_start_in_progress(self):
        started, release = threading.Event(), threading.Event()

        def launch():
            started.set()
            release.wait(10)
            return "launched", None

        keeper = launcher.ClientKeeper(launch, lambda line: None, list_pids=lambda: [], interval=0.01)
        keeper.start()
        self.assertTrue(started.wait(5))
        stopper = threading.Thread(target=keeper.stop)
        stopper.start()
        stopper.join(0.3)
        self.assertTrue(stopper.is_alive(), "stop() returned while a client was being started")
        release.set()
        stopper.join(5)
        self.assertFalse(stopper.is_alive())


class HideWindowsTest(unittest.TestCase):
    """Fakes only: no real window is enumerated or hidden."""

    def run_hider(self, frames, **options):
        clock = iter(range(1000))
        frames = iter(frames)
        hidden = []
        launcher.hide_windows(41, windows=lambda: next(frames, []), hide=hidden.append,
                              clock=lambda: next(clock), sleep=lambda seconds: None, **options)
        return hidden

    def test_hides_only_the_clients_own_windows(self):
        # (window, owning process): 41 is the client; 7 is the game, 8 a browser.
        hidden = self.run_hider([[(100, 7), (101, 8)], [(102, 41), (103, 7)], [(104, 41)]],
                                deadline=20, settle=5)
        self.assertEqual(hidden, [102, 104])

    def test_stops_watching_after_the_deadline(self):
        calls = []
        clock = iter(range(1000))
        launcher.hide_windows(41, windows=lambda: calls.append(1) or [], hide=self.fail, deadline=5,
                              clock=lambda: next(clock), sleep=lambda seconds: None)
        self.assertLessEqual(len(calls), 5)

    def test_stops_soon_after_hiding_so_a_window_opened_later_stays_open(self):
        frames = [[(102, 41)]] + [[]] * 3 + [[(105, 41)]] * 10  # the user opens it from the tray later
        self.assertEqual(self.run_hider(frames, deadline=20, settle=2), [102])


def split_command_line(line):
    import ctypes
    from ctypes import wintypes
    count = ctypes.c_int()
    shell32 = ctypes.WinDLL("shell32")
    shell32.CommandLineToArgvW.restype = ctypes.POINTER(wintypes.LPWSTR)
    argv = shell32.CommandLineToArgvW(line, ctypes.byref(count))
    try:
        return [argv[i] for i in range(count.value)]
    finally:
        ctypes.WinDLL("kernel32").LocalFree(argv)


@unittest.skipUnless(os.name == "nt", "the sign-in entry lives in the Windows registry")
class AutostartTest(unittest.TestCase):
    PARENT = r"Software\SiphonedTests"

    def setUp(self):
        name = uuid.uuid4().hex
        self.key = rf"{self.PARENT}\{name}"  # never the real Run key
        self.approved = rf"{self.PARENT}\{name}-approved"  # never the real StartupApproved key
        self.keys = {"key": self.key, "approved": self.approved}
        self.dir = tempfile.TemporaryDirectory(prefix="siphoned data ")

    def tearDown(self):
        import winreg
        for key in (self.key, self.approved, self.PARENT):
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
            except OSError:
                pass
        self.dir.cleanup()

    def write(self, key, value, kind=None):
        import winreg
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as handle:
            winreg.SetValueEx(handle, autostart.VALUE_NAME, 0, kind or winreg.REG_SZ, value)

    def test_sign_in_entry_starts_this_data_folder_without_a_window(self):
        self.assertTrue(autostart.set_enabled(True, self.dir.name, **self.keys)["enabled"])
        argv = split_command_line(autostart._read_value(self.key))
        if Path(sys.executable).with_name("pythonw.exe").is_file():
            self.assertEqual(Path(argv[0]).name.lower(), "pythonw.exe")
        self.assertEqual(argv[1:], [str(ROOT / "Siphoned.pyw"), "--no-browser", "--data-dir",
                                    str(Path(self.dir.name).resolve())])
        with tempfile.TemporaryDirectory() as other:
            self.assertFalse(autostart.status(other, **self.keys)["enabled"])
        self.assertFalse(autostart.set_enabled(False, self.dir.name, **self.keys)["enabled"])
        self.assertIsNone(autostart._read_value(self.key))

    def test_entry_whose_python_was_removed_counts_as_off(self):
        missing = Path(self.dir.name) / "Python39" / "pythonw.exe"
        self.write(self.key, subprocess.list2cmdline([str(missing)]) + " " + autostart._target(self.dir.name))
        self.assertFalse(autostart.status(self.dir.name, **self.keys)["enabled"])
        self.assertTrue(autostart.set_enabled(True, self.dir.name, **self.keys)["enabled"])

    def test_entry_turned_off_in_task_manager_counts_as_off_until_turned_on_again(self):
        import winreg
        autostart.set_enabled(True, self.dir.name, **self.keys)
        self.write(self.approved, b"\x03" + bytes(11), winreg.REG_BINARY)
        self.assertFalse(autostart.status(self.dir.name, **self.keys)["enabled"])
        self.assertTrue(autostart.set_enabled(True, self.dir.name, **self.keys)["enabled"])
        self.assertIsNone(autostart._read(self.approved))


def wait_for_exit(pid, timeout):
    import ctypes
    kernel32 = ctypes.WinDLL("kernel32")
    handle = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not handle:
        return True
    try:
        return kernel32.WaitForSingleObject(handle, int(timeout * 1000)) == 0
    finally:
        kernel32.CloseHandle(handle)


def free_port():
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


def post(port, path, body, origin=None):
    headers = {"Content-Type": "application/json", **({"Origin": origin} if origin else {})}
    request = Request(f"http://127.0.0.1:{port}{path}", json.dumps(body).encode(), headers)
    try:
        with urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read())
    except HTTPError as error:
        return error.code, json.loads(error.read())


def wait_for_health(port, timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        health = launcher.probe(port)
        if health:
            return health
        time.sleep(0.2)
    return None


@unittest.skipUnless(os.name == "nt", "background start uses Windows process flags")
class BackgroundRunTest(unittest.TestCase):
    def test_background_start_outlives_its_window_and_stops_from_the_dashboard(self):
        with tempfile.TemporaryDirectory() as data:
            port = free_port()
            result = subprocess.run([sys.executable, "-m", "siphoned", "--background", "--no-client", "--no-browser",
                                     "--data-dir", data, "--port", str(port)],
                                    cwd=ROOT, capture_output=True, text=True, timeout=90, creationflags=NO_WINDOW)
            match = re.search(r"process (\d+)", result.stdout)
            pid = int(match.group(1)) if match else None
            try:
                self.assertEqual(result.returncode, 0, result.stdout)
                health = launcher.probe(port)  # the starting window has already ended
                self.assertIsNotNone(health)
                self.assertEqual(Path(health["data_dir"]), Path(data).resolve())
                with urlopen(f"http://127.0.0.1:{port}/api/app", timeout=5) as response:
                    self.assertTrue(json.loads(response.read())["background"])
                self.assertEqual(post(port, "/api/app/autostart", {"enabled": "yes"})[0], 400)
                self.assertEqual(post(port, "/api/app/stop", {}, origin="http://evil.example")[0], 403)
                self.assertIsNotNone(launcher.probe(port), "a web page must not be able to stop Siphoned")
                self.assertEqual(post(port, "/api/app/stop", {})[0], 200)
                self.assertTrue(wait_for_exit(pid, 20), "Siphoned did not stop")
                self.assertIsNone(launcher.probe(port))
                log = (Path(data) / launcher.LOG_NAME).read_text(encoding="utf-8")
                self.assertIn(f"Dashboard: http://127.0.0.1:{port}", log)
                self.assertIn("Siphoned stopped.", log)
            finally:
                if pid and not wait_for_exit(pid, 0):
                    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True,
                                   creationflags=NO_WINDOW)
                    wait_for_exit(pid, 10)

    def test_sign_in_script_runs_from_any_folder(self):
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        if not pythonw.is_file():
            self.skipTest("pythonw.exe is not installed beside this Python")
        with tempfile.TemporaryDirectory() as data, tempfile.TemporaryDirectory() as elsewhere:
            port = free_port()
            process = subprocess.Popen([str(pythonw), str(ROOT / "Siphoned.pyw"), "--no-browser", "--no-client",
                                        "--data-dir", data, "--port", str(port)],
                                       cwd=elsewhere, creationflags=NO_WINDOW)
            try:
                health = wait_for_health(port)
                self.assertIsNotNone(health, "Siphoned.pyw did not start the receiver")
                self.assertEqual(Path(health["data_dir"]), Path(data).resolve())
                self.assertEqual(post(port, "/api/app/stop", {})[0], 200)
                self.assertEqual(process.wait(timeout=20), 0)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=10)


@unittest.skipUnless(os.name == "nt", "launcher smoke run uses Windows process flags")
class LauncherProcessTest(unittest.TestCase):
    def test_starts_receiver_and_second_launch_reuses_it(self):
        with tempfile.TemporaryDirectory() as data:
            port = free_port()
            args = [sys.executable, "-m", "siphoned", "--data-dir", data, "--port", str(port),
                    "--no-client", "--no-browser"]
            first = subprocess.Popen(args, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                     stdin=subprocess.DEVNULL, text=True, creationflags=NO_WINDOW)
            try:
                health = wait_for_health(port)
                self.assertIsNotNone(health, "receiver did not answer /api/health")
                self.assertEqual(Path(health["data_dir"]), Path(data).resolve())
                with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
                    self.assertEqual(response.status, 200)
                second = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, timeout=60,
                                        creationflags=NO_WINDOW)
                self.assertEqual(second.returncode, 0)
                self.assertIn("already running", second.stdout)
                self.assertIsNone(first.poll(), "the first receiver must keep running")
                self.assertEqual(json.loads((Path(data) / "launcher.json").read_text())["port"], port)
            finally:
                first.terminate()
                first.communicate(timeout=15)


def load_release_tool():
    spec = importlib.util.spec_from_file_location("build_release", ROOT / "tools" / "build_release.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        self.release = load_release_tool()

    def build(self, target, **kwargs):
        def fake_multiboxer(output):  # compiling needs the .NET SDK; packaging is what is tested here
            files = [Path(output) / name for name in self.release.MULTIBOXER_FILES]
            for path in files:
                path.write_bytes(b"MZ")
            return files

        with unittest.mock.patch.object(self.release, "build_multiboxer", side_effect=fake_multiboxer), \
                contextlib.redirect_stdout(io.StringIO()):
            return self.release.build(target, **kwargs)

    def test_release_holds_program_and_multiboxer_but_no_user_data(self):
        import zipfile
        with tempfile.TemporaryDirectory() as out:
            with zipfile.ZipFile(self.build(Path(out) / "Siphoned.zip")) as archive:
                names = archive.namelist()
        self.assertTrue(all(name.startswith("Siphoned/") for name in names))
        for required in ("Siphoned.bat", "Siphoned.pyw", "AlbionMultiboxer.exe", "siphoned/launcher.py",
                         "siphoned/web/index.html", "tools/bm_scan.py"):
            self.assertIn("Siphoned/" + required, names)
        self.assertFalse([name for name in names if "/data/" in name or "__pycache__" in name
                          or name.endswith((".sqlite3", ".log", "launcher.json"))])

    def test_refuses_to_package_a_database_and_leaves_no_partial_zip(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as out:
            root = Path(root)
            for name in self.release.FILES:
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text("x", encoding="utf-8")
            for folder in self.release.FOLDERS:
                (root / folder).mkdir(exist_ok=True)
            (root / "siphoned" / "albion_quant.sqlite3").write_bytes(b"records")
            with self.assertRaises(RuntimeError):
                self.build(Path(out) / "Siphoned.zip", root=root)
            self.assertEqual(list(Path(out).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
