"""End-to-end dashboard workflows in a real headless browser (Edge or Chrome).

The receiver runs on a temporary database with all public-API downloads
patched out and item pictures blocked. The browser is driven over the Chrome
DevTools Protocol with a small standard-library WebSocket client, so no extra
packages are needed. The tests are skipped when no Chromium-based browser is
installed; set SIPHONED_TEST_BROWSER to a browser executable to choose one.
"""
import base64
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from siphoned.public_data import PublicAPIError
from siphoned.server import Store, make_server
from test_trades import notification

NO_WINDOW = 0x08000000 if os.name == "nt" else 0
NEGATIVE_NUMBER = r"(^|[^\w])[-−]\d"


def find_browser():
    candidates = [os.environ.get("SIPHONED_TEST_BROWSER"),
                  r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                  r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
                  r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                  os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
                  shutil.which("chromium"), shutil.which("google-chrome"), shutil.which("microsoft-edge")]
    return next((path for path in candidates if path and Path(path).is_file()), None)


class DevTools:
    """Minimal CDP client: one page target over a text-frame WebSocket."""

    def __init__(self, ws_url):
        parts = urlsplit(ws_url)
        self.sock = socket.create_connection((parts.hostname, parts.port), timeout=30)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((f"GET {parts.path} HTTP/1.1\r\nHost: {parts.netloc}\r\nUpgrade: websocket\r\n"
                           f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                           "Sec-WebSocket-Version: 13\r\n\r\n").encode())
        response = b""
        while b"\r\n\r\n" not in response:
            response += self.sock.recv(1)
        if b" 101 " not in response.split(b"\r\n", 1)[0]:
            raise ConnectionError(response.decode(errors="replace"))
        self.serial = 0

    def _send(self, text):
        data, mask = text.encode(), os.urandom(4)
        size = len(data)
        header = bytes([0x81]) + (bytes([0x80 | size]) if size < 126 else
                                  bytes([0x80 | 126]) + size.to_bytes(2, "big") if size < 65536 else
                                  bytes([0x80 | 127]) + size.to_bytes(8, "big"))
        self.sock.sendall(header + mask + bytes(byte ^ mask[i % 4] for i, byte in enumerate(data)))

    def _exact(self, size):
        data = b""
        while len(data) < size:
            chunk = self.sock.recv(size - len(data))
            if not chunk:
                raise ConnectionError("DevTools connection closed")
            data += chunk
        return data

    def _receive(self):
        message = b""
        while True:
            first, second = self._exact(2)
            size = second & 0x7F
            if size == 126:
                size = int.from_bytes(self._exact(2), "big")
            elif size == 127:
                size = int.from_bytes(self._exact(8), "big")
            payload = self._exact(size)
            if first & 0x0F == 0x8:
                raise ConnectionError("DevTools connection closed")
            if first & 0x0F in (0x1, 0x0):
                message += payload
                if first & 0x80:
                    return json.loads(message)

    def call(self, method, **params):
        self.serial += 1
        self._send(json.dumps({"id": self.serial, "method": method, "params": params}))
        while True:
            reply = self._receive()
            if reply.get("id") == self.serial:
                if "error" in reply:
                    raise RuntimeError(f"{method}: {reply['error']}")
                return reply.get("result", {})

    def js(self, expression):
        result = self.call("Runtime.evaluate", expression=expression, awaitPromise=True, returnByValue=True)
        if "exceptionDetails" in result:
            raise AssertionError(f"{expression!r} failed: {result['exceptionDetails']}")
        return result["result"].get("value")

    def wait(self, expression, timeout=20):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.js(expression):
                return
            time.sleep(0.2)
        raise AssertionError(f"Timed out waiting for {expression}")

    def close(self):
        self.sock.close()


@unittest.skipUnless(find_browser(), "no Chromium-based browser installed")
class BrowserWorkflowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        offline = PublicAPIError("Public API disabled in browser tests")
        cls.patches = [patch(target, side_effect=offline) for target in (
            "siphoned.public_data.fetch_json", "siphoned.refining_feed.fetch_json",
            "siphoned.black_market.fetch_json", "siphoned.server.fetch_json")]
        for item in cls.patches:
            item.start()
        cls.data = tempfile.TemporaryDirectory(prefix="siphoned_browser_data_")
        cls.store = Store(Path(cls.data.name))
        cls.seed(cls.store)
        cls.httpd = make_server(cls.store, 0)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_port}"
        cls.profile = tempfile.mkdtemp(prefix="siphoned_browser_profile_")
        cls.browser = subprocess.Popen(
            [find_browser(), "--headless=new", "--remote-debugging-port=0", f"--user-data-dir={cls.profile}",
             "--no-first-run", "--no-default-browser-check", "--disable-extensions", "--disable-sync",
             # Item pictures come from Albion's image server; tests stay offline and see the empty boxes.
             "--host-resolver-rules=MAP render.albiononline.com ~NOTFOUND",
             "--window-size=1440,900", "about:blank"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=NO_WINDOW)
        port_file = Path(cls.profile) / "DevToolsActivePort"
        deadline = time.time() + 30
        while not (port_file.is_file() and len(port_file.read_text().split()) >= 2):
            if time.time() > deadline or cls.browser.poll() is not None:
                cls.tearDownClass()
                raise unittest.SkipTest("the browser did not start in headless mode")
            time.sleep(0.1)
        port = int(port_file.read_text().split()[0])
        targets = json.loads(urlopen(f"http://127.0.0.1:{port}/json/list", timeout=10).read())
        page = next(target for target in targets if target["type"] == "page")
        cls.page = DevTools(page["webSocketDebuggerUrl"])
        cls.page.call("Page.enable")
        cls.page.call("Page.addScriptToEvaluateOnNewDocument", source=(
            "window.__errors=[];addEventListener('error',e=>__errors.push(String(e.message)));"
            "addEventListener('unhandledrejection',e=>__errors.push(String(e.reason)));"))

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "page", None):
            cls.page.close()
        if getattr(cls, "browser", None):
            cls.browser.terminate()
            try:
                cls.browser.wait(15)
            except subprocess.TimeoutExpired:
                cls.browser.kill()
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(5)
        cls.store.close()
        for item in cls.patches:
            item.stop()
        cls.data.cleanup()
        shutil.rmtree(cls.profile, ignore_errors=True)

    @staticmethod
    def seed(store):
        def order(ident, side, item, city, price, amount=100, quality=1):
            return {"Id": ident, "ItemTypeId": item, "LocationId": city, "QualityLevel": quality,
                    "EnchantmentLevel": 0, "UnitPriceSilver": price * 10000, "Amount": amount,
                    "AuctionType": side}
        store.ingest("west", "marketorders.ingest", {"Orders": [
            # The bow is wanted for 20M and has no price in Caerleon yet: it must be checked.
            order(7, "request", "T8_2H_BOW", "3003", 20000000, 1),
            # The sword is wanted for 12M and offered for 9M in Caerleon: ready to buy.
            order(5, "request", "T8_MAIN_SWORD", "3003", 12000000, 1),
            order(6, "offer", "T8_MAIN_SWORD", "3005", 9000000, 2)]})
        store.ingest_private("west", "marketnotifications",
                             notification(mail_id=501, item="T4_BAG", city="3008"), time.time())

    def setUp(self):
        self.page.call("Page.navigate", url=self.base + "/#/black-market")
        self.page.wait("document.readyState === 'complete' && !!document.getElementById('nav')")
        self.page.js("localStorage.clear()")
        self.page.call("Page.reload")
        self.page.wait("document.readyState === 'complete' && "
                       "(document.getElementById('status')?.dataset.status || 'loading') !== 'loading'")

    def tearDown(self):
        self.assertEqual(self.page.js("window.__errors"), [], "the page reported JavaScript errors")

    def api(self, path, body=None):
        request = Request(self.base + path, None if body is None else json.dumps(body).encode(),
                          {"Content-Type": "application/json"})
        with urlopen(request, timeout=10) as response:
            return json.loads(response.read())

    def until(self, check, timeout=10):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if check():
                return
            time.sleep(0.2)
        self.assertTrue(check(), "the server never reached the expected state")

    def visible_screen(self):
        return self.page.js("document.querySelector('main > section.screen:not([hidden])')?.dataset.screen")

    def open(self, route):
        self.page.js(f"location.hash = {json.dumps('#/' + route)}")
        self.page.wait(f"document.querySelector('main > section.screen:not([hidden])')?.dataset.screen"
                       f" === {json.dumps(route.split('/')[0])}")

    def click(self, selector):
        self.page.js(f"document.querySelector({json.dumps(selector)}).click()")

    def text(self, selector):
        return self.page.js(f"document.querySelector({json.dumps(selector)}).innerText")

    def set_value(self, element_id, value):
        self.page.js(f"(() => {{ const e = document.getElementById({json.dumps(element_id)}); "
                     f"e.value = {json.dumps(str(value))}; e.dispatchEvent(new Event('input', {{bubbles: true}})); "
                     "e.dispatchEvent(new Event('change', {bubbles: true})); })()")

    def primaries(self):
        """Ids of the visible main buttons on the Black Market screen: there must be one at a time."""
        return self.page.js("[...document.querySelectorAll('#screen-black-market .btn--primary')]"
                            ".filter(b => b.offsetParent !== null).map(b => b.id)")

    def detail_state(self, state):
        self.page.wait(f"document.getElementById('bm-detail')?.dataset.state === {json.dumps(state)}")

    def bm_status(self, item_id):
        return self.api("/api/bm/state?server=west")["searches"].get("3005", {}).get(item_id, {}).get("status")

    def test_dark_by_default_and_every_screen_opens(self):
        luminance = self.page.js("(() => { const [r, g, b] = getComputedStyle(document.body).backgroundColor"
                                 ".match(/\\d+/g).map(Number); return (0.2126*r + 0.7152*g + 0.0722*b) / 255; })()")
        self.assertLess(luminance, 0.2)
        for route in ("leather", "records", "settings", "black-market"):
            with self.subTest(route=route):
                self.click(f'#nav a[data-route="{route}"]')
                self.page.wait(f"location.hash === {json.dumps('#/' + route)}")
                self.page.wait(f"document.querySelector('main > section.screen:not([hidden])')?.dataset.screen"
                               f" === {json.dumps(route)}")
                self.assertEqual(self.visible_screen(), route)

    def test_black_market_find_buy_run_and_finish(self):
        self.open("black-market")
        first = "document.querySelector('#bm-list tr[data-group=\"{}\"]')?.dataset.item"
        self.page.wait(f"{first.format('buy')} === 'T8_MAIN_SWORD'")
        self.assertEqual(self.page.js(first.format("check")), "T8_2H_BOW")
        # The bow: its buy limit (20M after tax and margin) leads, and copying its name is the one next step.
        self.click('#bm-list tr[data-item="T8_2H_BOW"]')
        self.page.wait("document.getElementById('bm-detail')?.dataset.item === 'T8_2H_BOW'")
        self.detail_state("new")
        self.assertRegex(self.text("#bm-limit"), r"18\D?800\D?000")
        self.assertEqual(self.primaries(), ["bm-copy"])
        self.click("#bm-copy")
        self.detail_state("copied")
        self.assertEqual(self.primaries(), ["bm-check"])
        # A typed price under the limit: buying becomes the one next step.
        self.set_value("bm-check-price", 15000000)
        self.page.js("document.getElementById('bm-check-form').requestSubmit()")
        self.detail_state("good")
        self.assertEqual(self.primaries(), ["bm-bought"])
        self.click("#bm-bought")
        self.detail_state("buying")
        self.assertEqual(self.primaries(), ["bm-buy-save"])
        self.assertEqual(self.page.js("document.getElementById('bm-buy-price').value"), "15000000")
        self.page.js("document.getElementById('bm-buy-form').requestSubmit()")
        self.page.wait("document.getElementById('bm-run-count').textContent.trim() === '1'")
        self.until(lambda: self.bm_status("T8_2H_BOW") == "checked")
        # The sword: the game shows a 13M listing after the copy, so the verdict is "too expensive".
        self.click('#bm-list tr[data-item="T8_MAIN_SWORD"]')
        self.page.wait("document.getElementById('bm-detail')?.dataset.item === 'T8_MAIN_SWORD'")
        self.click("#bm-copy")
        self.detail_state("copied")
        self.until(lambda: self.bm_status("T8_MAIN_SWORD") == "copied")
        self.store.ingest("west", "marketorders.ingest", {"Orders": [
            {"Id": 20, "ItemTypeId": "T8_MAIN_SWORD", "LocationId": "3005", "QualityLevel": 1,
             "EnchantmentLevel": 0, "UnitPriceSilver": 13000000 * 10000, "Amount": 1, "AuctionType": "offer"}]})
        self.detail_state("bad")
        self.assertEqual(self.primaries(), ["bm-next"])
        self.assertNotRegex(self.text("#screen-black-market"), NEGATIVE_NUMBER)
        self.click("#bm-next")
        self.until(lambda: self.bm_status("T8_MAIN_SWORD") == "checked")
        # Run: a removed purchase comes back with Undo; then sell the bow to its 20M order and finish (two clicks).
        self.click("#bm-tab-run")
        self.page.wait("!!document.querySelector('#bm-run-table button[data-remove]')")
        kept = lambda e: (e["entry_id"], e["item_id"], e["buy_price"], e["quantity"], e["bought_at"])
        entries = lambda: [kept(e) for e in self.api("/api/bm/run?server=west")["entries"]]
        bought = entries()
        self.click("#bm-run-table button[data-remove]")
        self.until(lambda: entries() == [])
        self.page.wait("[...document.querySelectorAll('#toasts button')].some(b => b.textContent === 'Undo')")
        self.page.js("[...document.querySelectorAll('#toasts button')].find(b => b.textContent === 'Undo').click()")
        self.until(lambda: entries() == bought)
        self.page.wait("!!document.querySelector('#bm-run-table form[data-sold]')")
        self.page.js("document.querySelector('#bm-run-table form[data-sold]').requestSubmit()")
        self.until(lambda: self.api("/api/bm/run?server=west")["entries"][0].get("realized_profit") is not None)
        run = self.api("/api/bm/run?server=west")
        self.assertAlmostEqual(run["entries"][0]["realized_profit"], 20000000 * .96 - 15000000)
        self.click("#bm-finish")
        self.click("#bm-finish")
        self.until(lambda: len(self.api("/api/bm/run?server=west")["past_runs"]) == 1)
        self.assertEqual(self.api("/api/bm/state?server=west")["searches"], {})

    def test_leather_focus_saves_without_a_save_button(self):
        self.open("leather")
        self.page.wait("!!document.getElementById('lr-focus')")
        self.set_value("lr-focus", 12345)
        self.until(lambda: self.api("/api/refining/state?server=west")["settings"]["focus_budget"] == 12345)

    def test_sale_mail_can_be_marked_as_counted(self):
        self.open("records/mails")
        button = "document.querySelector('#rec-mails tr[data-mail] button[data-count]')"
        self.page.wait(f"!!{button}")
        mail = self.page.js(f"{button}.closest('tr').dataset.mail")
        self.page.js(f"{button}.click()")
        status = lambda: next(r["status"] for r in self.api("/api/trades")["trades"] if str(r["id"]) == mail)
        self.until(lambda: status() == "recorded")

    def test_settings_changes_game_server(self):
        self.open("settings")
        self.page.wait("!!document.getElementById('set-server')")
        try:
            self.set_value("set-server", "europe")
            self.until(lambda: self.api("/api/app")["server"] == "europe")
            self.page.wait("document.getElementById('status-sub').textContent.includes('Europe')")
        finally:
            self.api("/api/arb/settings", {"server": "west"})


if __name__ == "__main__":
    unittest.main()
