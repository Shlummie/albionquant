"""Observed-price, depth, history and nonblocking cache checks for refining."""
import copy
import datetime as dt
import json
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, unquote, urlsplit

from siphoned.refining_feed import (CSHARP_EPOCH_TICKS, DAY, PUBLIC_DEPTH_NOTE, RefiningDataFeed,
                            normalize_festivities, normalize_history, normalize_orderbooks)
from siphoned.public_data import PublicAPIError


NOW = dt.datetime(2026, 10, 23, 12, tzinfo=dt.timezone.utc).timestamp()
CITIES = {"2004": "Bridgewatch", "3008": "Martlock", "5003": "Brecilien", "3005": "Caerleon"}
ITEMS = ("T4_HIDE", "T4_LEATHER", "T4_HIDE_LEVEL1@1", "T4_LEATHER_LEVEL1@1")
HOSTS = {"west": "https://example.invalid", "east": "https://east.invalid"}


def iso(value):
    return dt.datetime.fromtimestamp(value, dt.timezone.utc).replace(tzinfo=None).isoformat()


def price(item="T4_HIDE", city="Martlock", seen=NOW - 30, bid=100, ask=110, **extra):
    return {"item_id": item, "city": city, "quality": 1,
            "buy_price_max": bid, "buy_price_max_date": iso(seen),
            "sell_price_min": ask, "sell_price_min_date": iso(seen), **extra}


def book(item="T4_HIDE", city="Martlock", seen=NOW - 30, **extra):
    return {"item_id": item, "city": city, "quality": 1,
            "buy": [{"price": 100, "amount": 500, "updated_at": iso(seen)}],
            "sell": [{"price": 110, "amount": 600, "updated_at": iso(seen)}], **extra}


def history(item="T4_HIDE", city="Martlock", days=7):
    end = NOW // DAY * DAY
    return {"item_id": item, "location": city, "quality": 1,
            "data": [{"timestamp": iso(end - d * DAY), "item_count": 100,
                      "avg_price": 100 + d} for d in range(1, days + 1)]}


def daily_event(name="COMMON_HIDE", start=NOW - 7200, end=NOW + 79200, **extra):
    return {"Kind": 2, "Category": "GENERAL", "UniqueName": name,
            "StartTime": CSHARP_EPOCH_TICKS + int(start * 10_000_000),
            "EndTime": CSHARP_EPOCH_TICKS + int(end * 10_000_000), **extra}


def festivities(events=None, **extra):
    return {"Server": "west", "ConfirmedAt": iso(NOW - 60), "ExpiresAt": iso(NOW + 79200),
            "Events": events if events is not None else [daily_event(), daily_event("COMMON_OFFHAND")], **extra}


class RefiningParsingTests(unittest.TestCase):
    def test_books_are_untrusted_price_levels_with_original_timestamps_and_no_double_counting(self):
        payload = book(buy=[{"price": 100, "amount": 200, "updated_at": iso(NOW - 90)},
                            {"price": 100, "amount": 500, "updated_at": iso(NOW - 30)},
                            {"price": 99, "amount": 1000, "updated_at": iso(NOW - 5000)}])
        rows = normalize_orderbooks([payload], CITIES, ITEMS, NOW)
        buy = next(r for r in rows if r["side"] == "bid")
        self.assertEqual([r["amount"] for r in buy["levels"]], [500, 1000])
        self.assertEqual([r["seen"] for r in buy["levels"]], [NOW - 30, NOW - 5000])
        self.assertTrue(all(r["source"] == "public" and not r["depth_trusted"] for r in buy["levels"]))
        self.assertEqual(buy["city_id"], "3008")

    def test_book_missing_empty_malformed_foreign_and_future_sides_are_distinct(self):
        rows = normalize_orderbooks([book(sell=[], buy=[{"price": 100, "amount": 2, "updated_at": iso(NOW + 10)}]),
            book(item="T4_BAG"), book(city="Unknown"), book(quality=2), None,
            book(item="T4_LEATHER", buy=[{"price": True, "amount": 3, "updated_at": iso(NOW - 1)}], sell=None)],
            CITIES, ITEMS, NOW)
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["side"], rows[0]["levels"]), ("ask", []))
        with self.assertRaises(ValueError):
            normalize_orderbooks({"error": "bad"}, CITIES, ITEMS, NOW)

    def test_history_keeps_only_requested_completed_utc_days_and_true_zero_volume(self):
        end = NOW // DAY * DAY
        data = history(days=9)
        data["data"] += [{"timestamp": iso(end), "item_count": 100, "avg_price": 200},
                         {"timestamp": iso(end - 43200), "item_count": 100, "avg_price": 100},
                         {"timestamp": iso(end - DAY), "item_count": 0, "avg_price": 0},
                         {"timestamp": iso(end - 2 * DAY), "item_count": True, "avg_price": 500},
                         {"timestamp": iso(end - 3 * DAY), "item_count": 100, "avg_price": float("inf")}]
        rows = normalize_history([data, history(item="T4_BAG"), history(city="Unknown")], CITIES, ITEMS,
                                 NOW, end - 7 * DAY, end)
        self.assertEqual(len(rows), 7)
        zero = next(r for r in rows if r["start"] == end - DAY)
        self.assertEqual((zero["amount"], zero["silver"]), (0, 0))
        self.assertTrue(all(end - 7 * DAY <= r["start"] < end for r in rows))

    def test_daily_bonus_parser_excludes_forecasts_gathering_and_wrong_categories(self):
        events = [daily_event("RARE_HIDE"), daily_event("HIDE", Kind=1, Category="ACTIVITIES"),
                  daily_event("COMMON_HIDE", Category="ACTIVITIES"),
                  daily_event("COMMON_HIDE", start=NOW + 60, end=NOW + DAY)]
        parsed = normalize_festivities(festivities(events), "west", NOW)
        self.assertEqual([e["name"] for e in parsed["events"]], ["RARE_HIDE"])
        # A forecast that has just begun is still not a confirmation observed
        # during that event's interval.
        forecast = festivities([daily_event(start=NOW - 30)])
        self.assertEqual(normalize_festivities(forecast, "west", NOW)["events"], [])

    def test_daily_bonus_snapshot_rejects_wrong_server_invalid_times_and_duplicates(self):
        cases = [festivities(Server="east"), festivities(ConfirmedAt=iso(NOW + 1)),
                 festivities(ExpiresAt=iso(NOW)), festivities(Events=[]),
                 festivities([daily_event(), daily_event()]),
                 festivities([daily_event(StartTime=True)]),
                 festivities([daily_event(EndTime=10**100)]),
                 festivities([daily_event(UniqueName="COMMON_HIDE<script>")])]
        for payload in cases:
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                normalize_festivities(payload, "west", NOW)


class RefiningFeedTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "test.sqlite3"
        self.store = self._store()
        self.feed = RefiningDataFeed(self.store, CITIES, ITEMS, ITEMS, HOSTS)
        self.addCleanup(self.cleanup)

    def _store(self):
        db = sqlite3.connect(self.path, check_same_thread=False)
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE IF NOT EXISTS histories(server TEXT,item_id TEXT,city_id TEXT,quality INTEGER,"
                   "duration INTEGER,start REAL,finish REAL,amount REAL,silver REAL,source TEXT,received REAL)")
        db.commit()
        return SimpleNamespace(db=db, lock=threading.RLock())

    def cleanup(self):
        self.feed.close()
        for worker in tuple(self.feed._workers.values()):
            worker.join(2)
        self.store.db.close()

    def market(self, local=(), item="T4_HIDE", **kwargs):
        return next(r for r in self.feed.markets("west", local, 7, NOW, **kwargs)
                    if r["city_id"] == "3008" and r["item_id"] == item)

    def seed(self):
        self.feed._save_quotes("west", [price()], ITEMS, NOW)
        self.feed._save_books("west", [book()], ITEMS, NOW)

    def test_public_prices_and_depth_stay_references_and_own_scans_always_win(self):
        self.seed()
        public = self.market()
        self.assertEqual((public["ask"], public["ask_seen"], public["ask_best_depth"]), (110, NOW - 30, 600))
        self.assertEqual(public["ask_depth_source"], "public")
        self.assertFalse(public["ask_depth_trusted"])
        self.assertEqual(public["ask_depth_note"], PUBLIC_DEPTH_NOTE)
        local = {"server": "west", "city_id": "3008", "item_id": "T4_HIDE", "quality": 1,
                 "bid": 99, "bid_seen": NOW - 10, "bid_orders": [{"price": 99, "amount": 3}],
                 "ask": 120, "ask_seen": NOW - 500, "ask_orders": [{"price": 120, "amount": 4}]}
        original = copy.deepcopy(local)
        mixed = self.market([local])
        self.assertEqual((mixed["bid"], mixed["bid_source"], mixed["bid_best_depth"]), (99, "local", 3))
        # The local ask is older than the freshness limit but still beats the newer public ask.
        self.assertEqual((mixed["ask"], mixed["ask_source"], mixed["ask_best_depth"]), (120, "local", 4))
        self.assertTrue(mixed["bid_depth_trusted"])
        self.assertTrue(mixed["ask_depth_trusted"])
        self.assertEqual(local, original)

    def test_no_book_quantity_is_invented_or_reused_at_a_different_summary_price(self):
        self.feed._save_quotes("west", [price()], ITEMS, NOW)
        no_book = self.market()
        self.assertEqual((no_book["ask_best_depth"], no_book["ask_depth_source"]), (0, "missing"))
        self.feed._save_books("west", [book(sell=[{"price": 111, "amount": 999, "updated_at": iso(NOW - 1)}])], ITEMS, NOW)
        mismatch = self.market()
        self.assertEqual((mismatch["ask"], mismatch["ask_best_depth"]), (110, 0))
        self.assertFalse(mismatch["ask_depth_trusted"])

    def test_stale_local_is_not_replaced_by_older_public_and_invalid_local_has_no_depth(self):
        self.seed()
        local = {"server": "west", "city_id": "3008", "item_id": "T4_HIDE", "quality": 1,
                 "bid": 99, "bid_seen": NOW - 20, "bid_orders": [{"price": 99, "amount": 3}],
                 "ask": 110, "ask_seen": NOW + 10, "ask_orders": [{"price": 110, "amount": 999}]}
        self.feed._save_quotes("west", [price(bid=98, ask=0, seen=NOW - 1000)], ITEMS, NOW)
        merged = self.market([local])
        self.assertEqual((merged["bid"], merged["bid_source"]), (99, "local"))
        self.assertEqual((merged["ask"], merged["ask_best_depth"], merged["ask_source"]), (None, 0, "missing"))

    def test_future_foreign_and_malformed_quotes_never_replace_good_cache(self):
        self.seed()
        self.feed._save_quotes("west", [price(seen=NOW + 1), price(item="T4_BAG"),
                                            price(bid=float("nan"), ask=-1)], ITEMS, NOW)
        result = self.market()
        self.assertEqual((result["bid"], result["ask"]), (100, 110))
        self.assertEqual(result["ask_seen"], NOW - 30)
        self.assertEqual(len(self.feed.markets("west", [], 7, NOW)), len(CITIES) * len(ITEMS))
        self.assertTrue(all(row["ask"] is None for row in self.feed.markets("east", [], 7, NOW)))

    def test_volume_divides_by_requested_days_and_history_gaps_are_not_filled(self):
        end = NOW // DAY * DAY
        sample = history(days=7)
        sample["data"] = [r for i, r in enumerate(sample["data"]) if i != 2]
        self.feed._save_history("west", [sample], ITEMS, NOW, end - 7 * DAY, end)
        result = self.market()["history"]
        self.assertEqual(result["total_volume"], 600)
        self.assertEqual(result["avg_daily_volume"], 600 / 7)
        self.assertEqual((result["observed_days"], result["missing_days"]), (6, 1))
        self.assertEqual(result["coverage"], 6 / 7)
        self.assertEqual(result["return_count"], 4)
        self.assertEqual(result["latest"], end)
        self.assertEqual(result["latest_received"], NOW)
        self.assertEqual(self.market(item="T4_LEATHER")["history"]["total_volume"], 0)

    def test_public_daily_and_local_hourly_history_are_not_double_counted(self):
        end = NOW // DAY * DAY
        self.feed._save_history("west", [history(days=1)], ITEMS, NOW, end - 7 * DAY, end)
        self.store.db.execute("INSERT INTO histories VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                             ("west", "T4_HIDE", "3008", 1, 3600, end - DAY, end - DAY + 3600,
                              9999, 999900, "local", NOW))
        self.store.db.commit()
        result = self.market()["history"]
        self.assertEqual(result["total_volume"], 100)
        self.assertEqual(result["avg_daily_volume"], 100 / 7)

    def test_caches_and_timestamps_persist_on_restart_and_export_stays_server_scoped(self):
        self.seed()
        self.feed._save_quotes("east", [price(bid=200, ask=210)], ITEMS, NOW)
        before = self.market()
        self.feed.close();self.store.db.close()
        self.store = self._store()
        self.feed = RefiningDataFeed(self.store, CITIES, ITEMS, ITEMS, HOSTS)
        after = self.market()
        self.assertEqual((after["bid"], after["bid_seen"], after["bid_orders"]),
                         (before["bid"], before["bid_seen"], before["bid_orders"]))
        exported = self.feed.export("west")
        self.assertTrue(all(r["server"] == "west" for rows in exported.values() for r in rows))
        json.dumps(exported, allow_nan=False)

    def fixture(self, url):
        path = unquote(urlsplit(url).path)
        if path.endswith("/festivities"):
            return festivities()
        items = path.rsplit("/", 1)[1].removesuffix(".json").split(",")
        if "/prices/" in path:
            return [price(item=item) for item in items]
        if "/orderbook/" in path:
            return [book(item=item) for item in items]
        return [history(item=item) for item in items]

    def wait_worker(self):
        with self.store.lock:
            workers = tuple(self.feed._workers.values())
        for worker in workers:
            worker.join(3)
            self.assertFalse(worker.is_alive())

    def test_refresh_batches_encode_enchantment_and_use_explicit_daily_window(self):
        with patch("siphoned.refining_feed.time.time", return_value=NOW), patch("siphoned.refining_feed.fetch_json", side_effect=self.fixture) as fetch:
            result = self.feed.trigger("west", 7, force=True, now=NOW)
            self.assertTrue(result["started"])
            self.wait_worker()
        urls = [call.args[0] for call in fetch.call_args_list]
        self.assertEqual(len(urls), 4)
        self.assertTrue(all(len(url) < 4096 for url in urls))
        self.assertTrue(any("LEVEL1%401" in url for url in urls))
        params = parse_qs(urlsplit(urls[-1]).query)
        self.assertEqual(params["time-scale"], ["24"])
        self.assertEqual(params["date"], ["2026-10-16"])
        self.assertEqual(params["end_date"], ["2026-10-23"])
        self.assertEqual(self.feed.status("west", NOW)["history_days"], 7)
        self.assertEqual(self.market()["history"]["observed_days"], 7)
        self.assertFalse(self.feed.trigger("west", 7, force=True, now=NOW + 59)["started"])
        self.assertFalse(self.feed.trigger("west", 7, now=NOW + 299)["started"])

    def test_download_never_holds_store_lock_and_refreshes_coalesce(self):
        entered, release = threading.Event(), threading.Event()
        def slow(url):
            entered.set()
            self.assertTrue(release.wait(3))
            return self.fixture(url)
        with patch("siphoned.refining_feed.time.time", return_value=NOW), patch("siphoned.refining_feed.fetch_json", side_effect=slow):
            self.assertTrue(self.feed.trigger("west", 7, True, NOW)["started"])
            self.assertTrue(entered.wait(1))
            self.assertTrue(self.store.lock.acquire(timeout=.2))
            self.store.lock.release()
            self.assertFalse(self.feed.trigger("west", 7, True, NOW + 61)["started"])
            self.assertEqual(self.market()["ask"], None)
            release.set();self.wait_worker()

    def test_429_preserves_cache_and_stops_remaining_requests_with_persistent_backoff(self):
        self.seed()
        error = PublicAPIError("Public API rate limit reached", NOW + 700)
        with patch("siphoned.refining_feed.time.time", return_value=NOW), patch("siphoned.refining_feed.fetch_json", side_effect=error) as fetch:
            self.feed.trigger("west", 7, True, NOW);self.wait_worker()
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(self.market()["ask"], 110)
        self.assertEqual(self.feed.status("west", NOW)["next_refresh_at"], NOW + 700)
        self.assertFalse(self.feed.trigger("west", 7, True, NOW + 699)["started"])
        self.feed.close();self.store.db.close();self.store = self._store()
        self.feed = RefiningDataFeed(self.store, CITIES, ITEMS, ITEMS, HOSTS)
        self.assertEqual(self.feed.status("west", NOW)["retry_at"], NOW + 700)

    def test_optional_orderbook_failure_does_not_block_history(self):
        def fixture(url):
            if "/orderbook/" in url:
                raise PublicAPIError("This endpoint is unavailable")
            return self.fixture(url)
        with patch("siphoned.refining_feed.time.time", return_value=NOW), patch("siphoned.refining_feed.fetch_json", side_effect=fixture):
            self.feed.trigger("west", 7, True, NOW);self.wait_worker()
        self.assertEqual(self.market()["history"]["observed_days"], 7)
        self.assertEqual(self.market()["ask_best_depth"], 0)
        self.assertIsNotNone(self.feed.status("west", NOW)["book_error"])

    def test_exact_hide_bonus_and_expiry_are_rechecked_on_every_read_without_io(self):
        self.feed._save_festivities("west", festivities(ExpiresAt=iso(NOW + 100)), NOW)
        changes = self.store.db.total_changes
        with patch("siphoned.refining_feed.fetch_json", side_effect=AssertionError("read downloaded data")):
            result = self.feed.daily_bonus("west", NOW + 99)
            self.assertEqual((result["value"], result["status"], result["source"]), (.1, "confirmed_bonus", "public"))
            self.assertEqual((result["start"], result["end"]), (NOW - 7200, NOW + 100))
            expired = self.feed.daily_bonus("west", NOW + 100)
            self.assertEqual((expired["value"], expired["status"]), (0, "expired"))
        self.assertEqual(self.store.db.total_changes, changes)
        self.feed._save_festivities("west", festivities([daily_event("RARE_HIDE")]), NOW)
        self.assertEqual(self.feed.daily_bonus("west", NOW)["value"], .2)
        # A malformed oversized snapshot expiry cannot extend the event itself.
        short = festivities([daily_event("RARE_HIDE", end=NOW + 50)], ExpiresAt=iso(NOW + 100))
        self.feed._save_festivities("west", short, NOW)
        self.assertEqual(self.feed.daily_bonus("west", NOW)["end"], NOW + 50)
        self.assertEqual(self.feed.daily_bonus("west", NOW + 50)["value"], 0)

    def test_zero_confirmation_requires_two_current_daily_events_and_never_uses_armor_bonus(self):
        self.assertEqual(self.feed.daily_bonus("west", NOW)["status"], "unknown")
        no_hide = [daily_event("RARE_LEATHER_ARMOR"), daily_event("COMMON_OFFHAND"),
                   daily_event("HIDE", Kind=1, Category="ACTIVITIES"),
                   daily_event("RARE_HIDE", start=NOW + 60, end=NOW + DAY)]
        self.feed._save_festivities("west", festivities(no_hide), NOW)
        result = self.feed.daily_bonus("west", NOW)
        self.assertEqual((result["value"], result["status"]), (0, "confirmed_zero"))
        self.assertEqual(self.feed.daily_bonus("west", NOW + 120)["value"], 0)
        self.feed._save_festivities("west", festivities(no_hide[:1]), NOW)
        self.assertEqual(self.feed.daily_bonus("west", NOW)["status"], "unknown")
        contradictory = [daily_event("COMMON_HIDE"), daily_event("RARE_HIDE")]
        self.feed._save_festivities("west", festivities(contradictory), NOW)
        self.assertEqual((self.feed.daily_bonus("west", NOW)["status"], self.feed.daily_bonus("west", NOW)["value"]),
                         ("unknown", 0))

    def test_bonus_cache_is_server_scoped_persistent_and_older_confirmation_cannot_replace_it(self):
        self.feed._save_festivities("west", festivities(), NOW)
        self.feed._save_festivities("east", festivities([daily_event("RARE_HIDE")], Server="east"), NOW)
        self.feed._save_festivities("west", festivities([daily_event("RARE_HIDE")], ConfirmedAt=iso(NOW - 120)), NOW + 1)
        self.feed.close();self.store.db.close()
        self.store = self._store()
        self.feed = RefiningDataFeed(self.store, CITIES, ITEMS, ITEMS, HOSTS)
        self.assertEqual(self.feed.daily_bonus("west", NOW)["value"], .1)
        self.assertEqual(self.feed.daily_bonus("east", NOW)["value"], .2)
        result = self.feed.export("west")["refining_public_festivities"]
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["server"], "west")
        self.assertEqual(result[0]["fetched_at"], NOW)
        self.assertEqual(result[0]["confirmed_at"], NOW - 60)
        json.dumps(self.feed.daily_bonus("west", NOW), allow_nan=False)

    def test_optional_bonus_404_keeps_history_and_valid_cache_without_extending_expiry(self):
        self.feed._save_festivities("west", festivities(ExpiresAt=iso(NOW + 100)), NOW)
        def fixture(url):
            if url.endswith("/festivities"):
                raise PublicAPIError("Public API returned HTTP 404")
            return self.fixture(url)
        with patch("siphoned.refining_feed.time.time", return_value=NOW), patch("siphoned.refining_feed.fetch_json", side_effect=fixture):
            self.feed.trigger("west", 7, True, NOW);self.wait_worker()
        self.assertEqual(self.market()["history"]["observed_days"], 7)
        self.assertEqual(self.feed.status("west", NOW)["retry_at"], 0)
        cached = self.feed.daily_bonus("west", NOW)
        self.assertEqual(cached["value"], .1)
        self.assertIn("404", cached["error"])
        self.assertEqual(cached["end"], NOW + 100)
        self.assertEqual(self.feed.daily_bonus("west", NOW + 100)["value"], 0)

    def test_bonus_429_stops_history_and_persists_shared_backoff_without_a_fabricated_bonus(self):
        urls = []
        def fixture(url):
            urls.append(url)
            if url.endswith("/festivities"):
                raise PublicAPIError("Public API rate limit reached", NOW + 700)
            return self.fixture(url)
        with patch("siphoned.refining_feed.time.time", return_value=NOW), patch("siphoned.refining_feed.fetch_json", side_effect=fixture):
            self.feed.trigger("west", 7, True, NOW);self.wait_worker()
        self.assertEqual(len(urls), 3)
        self.assertFalse(any("/history/" in url for url in urls))
        self.assertEqual(self.market()["ask"], 110)
        self.assertEqual(self.feed.status("west", NOW)["retry_at"], NOW + 700)
        self.assertEqual(self.feed.daily_bonus("west", NOW)["value"], 0)
        self.assertEqual(self.feed.daily_bonus("west", NOW)["status"], "unknown")

    def test_shutdown_prevents_writes_after_in_flight_response_and_rejects_bad_inputs(self):
        entered, release = threading.Event(), threading.Event()
        def slow(url):
            entered.set();release.wait(2)
            return self.fixture(url)
        with patch("siphoned.refining_feed.time.time", return_value=NOW), patch("siphoned.refining_feed.fetch_json", side_effect=slow):
            self.feed.trigger("west", 7, True, NOW)
            self.assertTrue(entered.wait(1))
            self.feed.close();release.set();self.wait_worker()
        self.assertEqual(self.feed.status("west", NOW)["price_count"], 0)
        for days in (0, 91, True, 7.5, float("inf")):
            with self.assertRaises(ValueError):
                self.feed.markets("west", [], days, NOW)
        with self.assertRaises(ValueError):
            self.feed.status("invalid", NOW)
        with self.assertRaises(ValueError):
            self.feed.trigger("west", 7, True, NOW + 999)


if __name__ == "__main__":
    unittest.main()


class RefiningHistoryScopeFixTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'older.sqlite3'
        db = sqlite3.connect(self.path, check_same_thread=False)
        db.row_factory = sqlite3.Row
        db.execute('CREATE TABLE histories(server TEXT,item_id TEXT,city_id TEXT,quality INTEGER,'
                   'duration INTEGER,start REAL,finish REAL,amount REAL,silver REAL,source TEXT,received REAL)')
        db.execute('''CREATE TABLE refining_public_status(
            server TEXT PRIMARY KEY,last_attempt REAL,last_success REAL,last_book_success REAL,
            last_history_attempt REAL,last_history_success REAL,error TEXT,book_error TEXT,
            history_error TEXT,retry_at REAL NOT NULL DEFAULT 0,
            history_days INTEGER NOT NULL DEFAULT 0)''')
        db.execute('INSERT INTO refining_public_status(server,last_attempt,last_history_attempt,history_days) VALUES (?,?,?,?)',
                   ('west', NOW - 120, NOW - 120, 7))
        db.commit()
        self.store = SimpleNamespace(db=db, lock=threading.RLock())
        self.feed = RefiningDataFeed(self.store, CITIES, ITEMS, ('T4_LEATHER',), HOSTS)
        self.addCleanup(self.close)

    def close(self):
        self.feed.close()
        for thread in tuple(self.feed._workers.values()):
            thread.join(5)
        self.store.db.close()

    def fixture(self, url):
        path = unquote(urlsplit(url).path)
        if path.endswith('/festivities'):
            return festivities()
        ids = path.rsplit('/', 1)[1].removesuffix('.json').split(',')
        if '/prices/' in path:
            return [price(item=item) for item in ids]
        if '/orderbook/' in path:
            return [book(item=item) for item in ids]
        return [history(item=item) for item in ids]

    def test_upgrades_old_status_and_fetches_raw_hide_history_immediately(self):
        status = self.feed.status('west', NOW)
        self.assertEqual(status['history_scope_version'], 0)
        urls = []
        def get(url):
            urls.append(url)
            return self.fixture(url)
        with patch('siphoned.refining_feed.time.time', return_value=NOW), patch('siphoned.refining_feed.fetch_json', side_effect=get):
            result = self.feed.trigger('west', 7, force=True, now=NOW)
            self.assertTrue(result['started'])
            for worker in tuple(self.feed._workers.values()):
                worker.join(5)
        history_urls = [url for url in urls if '/history/' in url]
        self.assertTrue(history_urls)
        self.assertIn('T4_HIDE', '\n'.join(history_urls))
        self.assertIn('T4_LEATHER', '\n'.join(history_urls))
        self.assertEqual(self.feed.status('west', NOW)['history_scope_version'], 2)
        raw_market = next(m for m in self.feed.markets('west', (), 7, NOW)
                          if m['city_id'] == '3008' and m['item_id'] == 'T4_HIDE')
        self.assertGreater(raw_market['history']['avg_daily_volume'], 0)
        self.assertEqual(raw_market['history']['observed_days'], 7)
