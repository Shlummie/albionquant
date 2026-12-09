"""tools/bm_scan.py: headless Black Market refresh. Offline: the public API is patched."""
import contextlib
import importlib.util
import io
import json
import sqlite3
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

from siphoned import black_market
from siphoned.public_data import PublicAPIError
from siphoned.server import SERVERS, Store, market_key

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("bm_scan", ROOT / "tools" / "bm_scan.py")
bm_scan = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bm_scan)


def stamp(seconds_ago):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - seconds_ago))


class BMScanTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.data = Path(self.dir.name)
        store = Store(self.data)
        catalog = store.black_market.catalog
        self.public, self.captured, self.checked, self.ask_only = (row[0] for row in catalog[:4])
        now = time.time()
        with store.lock:
            quote = ("INSERT INTO bm_quotes(server,item_id,quality,city_id,side,price,seen,fetched_at) "
                     "VALUES (?,?,?,?,?,?,?,?)")
            store.db.execute(quote, ("west", self.public, 1, black_market.BM_ID, "bid", 10_000_000, now - 3600, now))
            store.db.execute(quote, ("west", self.ask_only, 1, "3008", "ask", 5_000_000, now - 3600, now))
            # Private: a price checked by hand, search progress, and a local capture of a BM order.
            store.db.execute("INSERT INTO bm_manual(server,item_id,quality,city_id,side,price,seen,quantity) "
                             "VALUES (?,?,?,?,?,?,?,?)", ("west", self.checked, 1, black_market.BM_ID, "bid",
                                                          9_000_000, now, 2))
            store.db.execute("INSERT INTO bm_searches(server,city_id,item_id,quality,status,updated_at) "
                             "VALUES (?,?,?,?,?,?)", ("west", "3008", self.checked, 1, "checked", now))
            key = market_key("west", black_market.BM_ID, self.captured, 1, 0)
            info = {"key": key, "server": "west", "city": "Black Market", "city_id": black_market.BM_ID,
                    "item_id": self.captured, "quality": 1, "enchantment": 0}
            store.db.execute("INSERT INTO observations VALUES (?,?,?,?,?)",
                             (key, "bid", json.dumps(info), json.dumps([{"price": 9_500_000, "amount": 1}]), now))
            store.db.commit()
        store.close()
        self.urls = []

    def tearDown(self):
        self.dir.cleanup()

    def fetch(self, url, **kwargs):
        self.urls.append(url)
        return [{"item_id": self.public, "city": "Black Market", "quality": 1,
                 "buy_price_max": 12_000_000, "buy_price_max_date": stamp(60)},
                {"item_id": self.public, "city": "Martlock", "quality": 1,
                 "sell_price_min": 6_000_000, "sell_price_min_date": stamp(60)}]

    def run_scan(self, *args, fetch=None):
        output = io.StringIO()
        with unittest.mock.patch.object(black_market, "fetch_json", side_effect=fetch or self.fetch), \
                contextlib.redirect_stdout(output):
            status = bm_scan.main(["--data-dir", str(self.data), "--server", "west", *args])
        return status, output.getvalue()

    def bm_bid(self, store, item_id):
        row = store.db.execute("SELECT price FROM bm_quotes WHERE server='west' AND item_id=? AND city_id=?",
                               (item_id, black_market.BM_ID)).fetchone()
        return row and row[0]

    def test_refreshes_only_public_cache_items_and_saves_while_siphoned_runs(self):
        live = Store(self.data)  # the running Siphoned keeps its own connection open
        try:
            status, output = self.run_scan()
            self.assertEqual(status, 0, output)
            self.assertEqual(len(self.urls), 1)
            url = self.urls[0]
            self.assertTrue(url.startswith(SERVERS["west"] + "/api/v2/stats/prices/"))
            requested = url.split("/api/v2/stats/prices/", 1)[1].split(".json", 1)[0].split(",")
            # Items known only from the game client or from the user's own checks never leave the computer.
            self.assertEqual(requested, [self.public])
            self.assertEqual(self.bm_bid(live, self.public), 12_000_000)
            # The printed shortlist comes from Siphoned's own ranking, including the contract's max_buy.
            row = next(r for r in live.black_market.state("west", auto=False)["rows"]
                       if r["item_id"] == self.public and r["quality"] == 1)
            self.assertTrue(row["eligible"])
            self.assertIn(bm_scan.silver(row["max_buy"]), output)
            self.assertIn(bm_scan.silver(row["net_profit"]), output)
        finally:
            live.close()

    def test_rate_limit_is_shared_with_siphoned_and_waited_out(self):
        retry_at = time.time() + 900

        def limited(url, **kwargs):
            self.urls.append(url)
            raise PublicAPIError("Public API rate limit reached; cached quotes are retained.", retry_at)

        status, output = self.run_scan(fetch=limited)
        self.assertEqual(status, 1)
        self.assertIn("Cached shortlist", output)
        store = Store(self.data)
        try:
            self.assertAlmostEqual(store.black_market.progress("west")["retry_at"], retry_at, places=3)
            self.assertEqual(self.bm_bid(store, self.public), 10_000_000)
        finally:
            store.close()
        self.urls.clear()
        status, _ = self.run_scan()
        self.assertEqual((status, self.urls), (1, []))  # still cooling down: nothing is requested

    def test_loop_waits_for_the_interval_or_a_longer_cooldown(self):
        delays = []

        def sleep(seconds):
            delays.append(seconds)
            if len(delays) == 2:
                raise KeyboardInterrupt

        retry_at = time.time() + 900
        calls = iter([self.fetch, PublicAPIError("rate limit", retry_at)])

        def fetch(url, **kwargs):
            step = next(calls)
            if isinstance(step, Exception):
                raise step
            return step(url)

        with unittest.mock.patch.object(bm_scan.time, "sleep", side_effect=sleep):
            status, output = self.run_scan("--loop", "--interval", "120", fetch=fetch)
        self.assertEqual(status, 0)
        self.assertEqual(delays[0], 120)
        self.assertGreater(delays[1], 800)
        self.assertIn("Stopped.", output)

    def test_busy_database_is_reported_without_a_traceback(self):
        with unittest.mock.patch.object(black_market.BlackMarketFeed, "refresh_items",
                                        side_effect=sqlite3.OperationalError("database is locked")):
            status, output = self.run_scan()
        self.assertEqual(status, 1)
        self.assertIn("database is locked", output)

    def test_missing_database_is_never_created(self):
        missing = self.data / "elsewhere"
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(bm_scan.main(["--data-dir", str(missing)]), 2)
        self.assertFalse(missing.exists())

    def test_loop_interval_respects_public_api_limits(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
            bm_scan.main(["--data-dir", str(self.data), "--loop", "--interval", "5"])
        self.assertEqual(caught.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
