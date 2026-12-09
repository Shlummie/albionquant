"""The dashboard pages and every asset they reference load from the receiver."""
import re
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen

from siphoned.server import Store, make_server


class WebAssetsTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(prefix="siphoned_web_")
        self.store = Store(Path(self.dir.name))
        self.server = make_server(self.store, 0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.store.close()
        self.dir.cleanup()

    def get(self, route):
        with urlopen(self.base + route, timeout=4) as response:
            return response.status, response.headers["Content-Type"], response.read().decode("utf-8")

    def test_pages_and_referenced_assets_are_served(self):
        status, kind, html = self.get("/")
        self.assertEqual((status, kind.split(";")[0]), (200, "text/html"))
        assets = re.findall(r'(?:src|href)="(/[^"/]+\.(?:js|css))"', html)
        self.assertTrue(assets, "the dashboard must load its scripts and styles")
        for asset in assets:
            with self.subTest(asset=asset):
                status, kind, body = self.get(asset)
                expected = "text/javascript" if asset.endswith(".js") else "text/css"
                self.assertEqual((status, kind.split(";")[0]), (200, expected))
                self.assertTrue(body.strip())

    def test_dashboard_defaults_to_dark_mode(self):
        _, _, html = self.get("/")
        self.assertRegex(html, r'<html[^>]*data-theme="dark"')

    def test_only_files_inside_web_folder_are_reachable(self):
        for route in ("/server.py", "/../server.py", "/..%5Cserver.py", "/metadata.json", "/web/app.js", "/records"):
            with self.subTest(route=route), self.assertRaises(HTTPError) as caught:
                self.get(route)
            self.assertEqual(caught.exception.code, 404)

    def test_health_identifies_this_data_folder(self):
        import json
        with urlopen(self.base + "/api/health", timeout=4) as response:
            health = json.loads(response.read())
        self.assertEqual(health["service"], "Siphoned")
        self.assertEqual(Path(health["data_dir"]), Path(self.dir.name).resolve())


if __name__ == "__main__":
    unittest.main()
