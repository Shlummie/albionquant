"""Public quote integrity and receiver integration, with no real network calls.

Fixtures use the REST API's silver prices and UTC daily timestamps. Thread
tests coordinate with events so a slow response cannot masquerade as a fresh
game-client capture or hold the local receiver's database lock.
"""
import copy
from datetime import datetime, timezone
from email.utils import format_datetime
import gzip
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

from siphoned.arb import ARB_CITIES, ENERGY_ID
from siphoned.public_data import (PublicAPIError, fetch_json, merge_prices,
                         normalize_prices, source_timestamp)
from siphoned.server import SERVERS, Store, market_key
from test_receiver import order


UTC = timezone.utc
NOW = datetime(2026, 10, 23, 12, tzinfo=UTC).timestamp()


def iso(stamp):
    return datetime.fromtimestamp(stamp, UTC).replace(tzinfo=None).isoformat()


def price(city="Bridgewatch", bid=9000, ask=10000, seen=NOW - 10, **changes):
    row = {"item_id": ENERGY_ID, "city": city, "quality": 1,
           "buy_price_max": bid, "buy_price_max_date": iso(seen),
           "sell_price_min": ask, "sell_price_min_date": iso(seen)}
    row.update(changes)
    return row


def history(city, rows, **changes):
    section = {"location": city, "item_id": ENERGY_ID, "quality": 1,
               "data": [{"timestamp": iso(stamp), "item_count": count, "avg_price": avg}
                        for stamp, count, avg in rows]}
    section.update(changes)
    return section


class _Response(io.BytesIO):
    def __init__(self, body, **headers):
        super().__init__(body)
        self.headers = headers


class PublicParsingTests(unittest.TestCase):
    def test_utc_dates_and_missing_date_sentinels(self):
        for text in ("2026-10-23T12:00:00", "2026-10-23T12:00:00Z",
                     "2026-10-23T14:00:00+02:00"):
            self.assertEqual(source_timestamp(text), NOW)
        for text in (None, "", "0001-01-01T00:00:00", "not-a-date", True):
            self.assertIsNone(source_timestamp(text))

    def test_rest_silver_prices_city_names_and_foreign_rows(self):
        rows = [price("bridgewatch", 9090, 10563), price("5003", 9999, 11000),
                price("Thetford", 0, 0, buy_price_max_date="0001-01-01T00:00:00",
                      sell_price_min_date="0001-01-01T00:00:00"),
                price("Unknown city"), price(quality=2), price(quality=True),
                price(item_id="T4_BAG"), None, ["malformed"]]
        result = {(row["city_id"], row["side"]): row
                  for row in normalize_prices(rows, ARB_CITIES, ENERGY_ID, NOW)}
        self.assertEqual(len(result), 6)
        self.assertEqual(result[("2004", "ask")]["price"], 10563)
        self.assertEqual(result[("5003", "bid")]["price"], 9999)
        self.assertEqual(result[("2004", "bid")]["seen"], NOW - 10)
        self.assertIsNone(result[("7", "bid")]["price"])
        self.assertIsNone(result[("7", "ask")]["seen"])
        with self.assertRaises(ValueError):
            normalize_prices({"error": "offline"}, ARB_CITIES, ENERGY_ID, NOW)

    def test_missing_zero_future_and_duplicate_sides_are_independent(self):
        rows = [price(seen=NOW - 50), price(bid=9100, ask=10100, seen=NOW - 20),
                price(bid=1, ask=2, seen=NOW + 1),
                price(bid=-1, ask=float("nan")),
                price(bid=True, ask=1, sell_price_min_date="0001-01-01T00:00:00")]
        result = {row["side"]: row for row in normalize_prices(rows, ARB_CITIES, ENERGY_ID, NOW)}
        self.assertEqual((result["bid"]["price"], result["ask"]["price"]), (9100, 10100))
        self.assertEqual(result["ask"]["seen"], NOW - 20)
        # An explicit zero is missing coverage. A malformed opposite side is
        # ignored rather than turning an existing cached price into zero.
        result = normalize_prices([price(bid=0, ask=None,
            buy_price_max_date="0001-01-01T00:00:00")], ARB_CITIES, ENERGY_ID, NOW)
        self.assertEqual(result, [{"city_id": "2004", "side": "bid", "price": None, "seen": None}])

    def test_own_scan_always_wins_and_public_only_fills_unscanned_sides(self):
        local = {"city_id": "2004", "bid": 9000, "bid_seen": NOW - 30,
                 "ask": 10500, "ask_seen": NOW - 86400,  # a day old: older than any freshness limit
                 "bid_best_depth": 7, "ask_best_depth": 8,
                 "bid_orders": [{"price": 9000, "amount": 7}],
                 "ask_orders": [{"price": 10500, "amount": 8}]}
        quotes = {("2004", "bid"): {"price": 9100, "seen": NOW - 1, "fetched_at": NOW},
                  ("2004", "ask"): {"price": 10400, "seen": NOW - 300, "fetched_at": NOW}}
        before = copy.deepcopy((local, quotes))
        result = merge_prices(local, quotes, NOW)
        self.assertEqual((result["bid"], result["bid_source"], result["bid_best_depth"]), (9000, "local", 7))
        self.assertEqual((result["ask"], result["ask_source"], result["ask_seen"], result["ask_best_depth"]),
                         (10500, "local", NOW - 86400, 8))
        self.assertEqual((local, quotes), before)
        unscanned = {"city_id": "2004", "bid": None, "bid_seen": None, "ask": 10500, "ask_seen": NOW - 30}
        result = merge_prices(unscanned, quotes, NOW)
        self.assertEqual((result["bid"], result["bid_source"], result["bid_seen"]), (9100, "public", NOW - 1))
        self.assertEqual((result["bid_best_depth"], result["bid_orders"], result["bid_fetched_at"]), (0, [], NOW))
        quotes[("2004", "bid")]["seen"] = NOW + 600  # a public timestamp from the future is ignored
        self.assertEqual(merge_prices(unscanned, quotes, NOW)["bid_source"], "missing")

    def test_gzip_downloads_are_bounded_on_wire_and_after_decompression(self):
        expected = {"ok": True, "city": "Brecilien"}
        opener = Mock(return_value=_Response(gzip.compress(json.dumps(expected).encode()),
                                             **{"Content-Encoding": "gzip"}))
        self.assertEqual(fetch_json("https://example.invalid/fixture", opener=opener), expected)
        request = opener.call_args.args[0]
        self.assertEqual(request.get_header("Accept-encoding"), "gzip")
        self.assertEqual(opener.call_args.kwargs["timeout"], 12)
        with patch("siphoned.public_data.MAX_RESPONSE", 256):
            for body, headers in ((b"x" * 257, {}),
                                  (gzip.compress(b" " * 2000 + b"[]"), {"Content-Encoding": "gzip"})):
                with self.subTest(headers=headers), self.assertRaisesRegex(PublicAPIError, "size limit"):
                    fetch_json("https://example.invalid/fixture",
                               opener=Mock(return_value=_Response(body, **headers)))

    def test_unreadable_compressed_or_json_responses_become_reportable_errors(self):
        malformed_deflate = b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\xff" + b"\xff" * 20
        cases = [(b"not-gzip", "gzip"), (malformed_deflate, "gzip"),
                 (gzip.compress(b"[]")[:-4], "gzip"), (b"{", ""),
                 (b"\xff", ""), (b"[]", "br")]
        for body, encoding in cases:
            with self.subTest(encoding=encoding, body=body[:12]), self.assertRaises(PublicAPIError):
                fetch_json("https://example.invalid/fixture", opener=Mock(return_value=
                    _Response(body, **{"Content-Encoding": encoding})))

    def test_rate_limit_headers_and_network_failures_have_bounded_retry_behavior(self):
        headers = {"RateLimit-Reset": str(NOW + 900),
                   "Retry-After": format_datetime(datetime.fromtimestamp(NOW + 600, UTC), usegmt=True)}
        for headers, expected in ((headers, NOW + 900), ({"Retry-After": "720"}, NOW + 720), ({}, NOW + 300)):
            with self.subTest(headers=headers), self.assertRaises(PublicAPIError) as caught:
                fetch_json("https://example.invalid/fixture", now=NOW,
                    opener=Mock(side_effect=HTTPError("fixture", 429, "limited", headers, None)))
            self.assertEqual(caught.exception.retry_at, expected)
        for failure in (URLError("offline"), TimeoutError("slow"),
                        HTTPError("fixture", 503, "unavailable", {}, None)):
            with self.subTest(failure=type(failure).__name__), self.assertRaises(PublicAPIError):
                fetch_json("https://example.invalid/fixture", opener=Mock(side_effect=failure))


class PublicFeedTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = NOW
        owner = self

        class ClockDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls.fromtimestamp(owner.now, tz)

        self.thread_errors = []
        for mocker in (patch("siphoned.public_data.time.time", side_effect=lambda: self.now),
                       patch("siphoned.public_data.dt.datetime", ClockDateTime),
                       patch("siphoned.public_data.urlopen", side_effect=AssertionError("Unexpected real network")),
                       patch("siphoned.server.urlopen", side_effect=AssertionError("Unexpected real network")),
                       patch("threading.excepthook", side_effect=lambda args: self.thread_errors.append(args.exc_value))):
            mocker.start()
            self.addCleanup(mocker.stop)
        self.metadata = Path(self.temp.name) / "metadata.json"
        self.metadata.write_text(json.dumps({"items": {ENERGY_ID: {"name": "Siphoned Energy", "index": "101"}},
                                             "by_index": {"101": ENERGY_ID}}))
        self.db_dir = Path(self.temp.name) / "db"
        self.store = Store(self.db_dir, self.metadata)
        self.addCleanup(self.finish_store)
        self.store.set_arb_settings({"bankroll": 100000, "free_silver": 100000, "route_mode": "instant"})

    def finish_store(self):
        if self.store is not None:
            with self.store.lock:
                workers = list(self.store.public_data._workers.values())
            self.store.close()
            for worker in workers:
                worker.join(5)
                self.assertFalse(worker.is_alive(), "A public worker did not stop")
        self.assertEqual(self.thread_errors, [], "A background public worker raised unexpectedly")

    def wait_worker(self, server="west"):
        with self.store.lock:
            worker = self.store.public_data._workers.get(server)
        if worker is not None:
            worker.join(5)
            self.assertFalse(worker.is_alive(), "The fixture public refresh did not finish")
        self.assertEqual(self.thread_errors, [])

    def load(self, prices, history_rows=None, server="west"):
        urls = []

        def respond(url):
            urls.append(url)
            return copy.deepcopy(prices if "/prices/" in url else (history_rows or []))

        with patch("siphoned.public_data.fetch_json", side_effect=respond):
            self.assertTrue(self.store.public_data.refresh(server, self.now)["started"])
            self.wait_worker(server)
        return urls

    def city(self, state, city_id="2004"):
        return next(row for row in state["cities"] if row["city_id"] == city_id)

    def test_public_only_state_has_reference_prices_without_depth_or_client_activity(self):
        urls = self.load([price(), price("Lymhurst", 11000, 12000), price("Brecilien", 10000, 11500)])
        state = self.store.arb_state(self.now)
        city = self.city(state)
        self.assertEqual((city["ask"], city["ask_source"], city["ask_seen"]), (10000, "public", NOW - 10))
        self.assertEqual((city["ask_best_depth"], city["ask_orders"]), (0, []))
        self.assertEqual(state["connection"]["status"], "waiting")
        self.assertIsNone(state["connection"]["last_energy"])
        self.assertIsNone(state["connection"]["last_public"])
        self.assertEqual(state["connection"]["order_messages"], 0)
        self.assertEqual(self.store.markets("live", NOW), [])
        self.assertEqual(self.store.positions("live"), {})
        self.assertIsNone(state["best_route"])
        self.assertEqual(state["best_reference_route"]["quantity"], 0)
        self.assertAlmostEqual(state["best_reference_route"]["reference_profit_per_unit"], 560)
        self.assertEqual(state["public_data"]["price_count"], 6)
        self.assertIn("Brecilien", state["public_data"]["available_cities"])
        params = parse_qs(urlsplit(urls[0]).query)
        self.assertEqual(set(params["locations"][0].split(",")), set(ARB_CITIES))
        self.assertEqual(params["qualities"], ["1"])

    def test_own_scans_always_win_and_public_prices_fill_unscanned_markets(self):
        self.store.ingest("west", "marketorders.ingest", {"Orders": [
            order("request", 8900, 7, ENERGY_ID, "2004", "bid-old"),
            order("offer", 10500, 8, ENERGY_ID, "2004", "ask-old")]}, NOW - 1000)
        self.store.ingest("west", "marketorders.ingest", {"Orders": [
            order("request", 9000, 7, ENERGY_ID, "2004", "bid-new")]}, NOW - 5)
        self.load([price(bid=9100, ask=10000, seen=NOW - 1), price("Martlock", 7000, 7500, seen=NOW - 2)])
        state = self.store.arb_state(NOW)
        city = self.city(state)
        self.assertEqual((city["bid"], city["bid_source"], city["bid_best_depth"]), (9000, "local", 7))
        # The old local ask still beats the newer public ask: your own scan is the price.
        self.assertEqual((city["ask"], city["ask_source"], city["ask_best_depth"]), (10500, "local", 8))
        martlock = next(c for c in state["cities"] if c["city_id"] == "3008")
        self.assertEqual((martlock["ask"], martlock["ask_source"]), (7500, "public"))
        self.assertEqual(state["connection"]["last_energy"], NOW - 5)
        self.assertEqual(state["connection"]["order_messages"], 2)
        self.assertEqual(state["connection"]["status"], "receiving")
        # Fallback selection never overwrites the original captured book.
        local = self.store.markets("live", NOW)[0]
        self.assertEqual((local["ask"], local["ask_seen"], local["ask_best_depth"]), (10500, NOW - 1000, 8))
        # Any capture keeps the status live, not only Energy: here a Black Market order 9 minutes
        # after the last Energy scan; 10 minutes after the last capture it turns idle.
        self.store.ingest("west", "marketorders.ingest", {"Orders": [
            order("request", 50000, 1, "T5_BAG", "3003", "bm")]}, NOW + 540)
        later = self.store.arb_state(NOW + 900)
        self.assertEqual((later["connection"]["status"], later["connection"]["last_capture"]), ("receiving", NOW + 540))
        self.assertEqual(later["connection"]["last_energy"], NOW - 5)
        self.assertEqual(self.store.arb_state(NOW + 540 + 601)["connection"]["status"], "idle")

    def test_cache_is_server_scoped_survives_restart_and_exports_original_dates(self):
        for server, ask in (("west", 10000), ("europe", 20000), ("east", 30000)):
            urls = self.load([price("Brecilien", ask - 1000, ask, seen=NOW - 40)], server=server)
            self.assertTrue(all(url.startswith(SERVERS[server] + "/") for url in urls))
        self.store.close()
        self.now += 500
        self.store = Store(self.db_dir, self.metadata)
        for server, ask in (("west", 10000), ("europe", 20000), ("east", 30000)):
            self.store.set_arb_settings({"server": server})
            self.store.mode = "demo"
            state = self.store.arb_state(self.now)
            city = self.city(state, "5003")
            self.assertEqual((city["ask"], city["ask_seen"], city["ask_age"]), (ask, NOW - 40, 540))
            self.assertEqual(city["ask_fetched_at"], NOW)
            self.assertEqual(self.store.mode, "demo")
            exported = self.store.arb_export()
            self.assertEqual({row["server"] for row in exported["public_quotes"]}, {server})
            self.assertEqual({row["seen"] for row in exported["public_quotes"]}, {NOW - 40})
            self.assertEqual(exported["observations"], [])
            self.assertEqual(exported["settings"]["server"], server)
            self.assertEqual(self.store.mode, "demo")
            json.dumps(exported, allow_nan=False)

    def test_older_or_invalid_downloads_retain_cache_but_explicit_zero_clears_one_side(self):
        self.load([price()])
        before = self.store.public_data.quotes("west")
        self.now += 61
        self.load([price(bid=8000, ask=9000, seen=NOW - 100),
                   price(bid=1, ask=2, seen=self.now + 1000), price(item_id="T4_BAG")])
        self.assertEqual(self.store.public_data.quotes("west"), before)
        self.now += 61
        self.load([price(bid=None, ask=0, sell_price_min_date="0001-01-01T00:00:00")])
        after = self.store.public_data.quotes("west")
        self.assertEqual(after[("2004", "bid")], before[("2004", "bid")])
        self.assertIsNone(after[("2004", "ask")]["price"])
        self.assertIsNone(after[("2004", "ask")]["seen"])
        self.assertEqual(self.city(self.store.arb_state(self.now))["ask_source"], "missing")

    def test_refresh_coalesces_without_blocking_state_or_local_ingest(self):
        entered, release, finished = threading.Event(), threading.Event(), threading.Event()
        snapshots, failures = [], []

        def download(url):
            if "/prices/" in url:
                entered.set()
                if not release.wait(5):
                    raise AssertionError("The fixture download was not released")
                return [price()]
            return []

        def local_work():
            try:
                snapshots.append(self.store.arb_state(NOW))
                snapshots.append(self.store.arb_public_refresh({"server": "west"}))
                self.store.ingest("west", "marketorders.ingest", {"Orders": [
                    order("request", 9000, 7, ENERGY_ID, "2004", "live")]}, NOW)
                snapshots.append(self.store.arb_state(NOW))
            except BaseException as error:
                failures.append(error)
            finally:
                finished.set()

        with patch("siphoned.public_data.fetch_json", side_effect=download) as network:
            self.assertTrue(self.store.arb_public_refresh({"server": "west"})["started"])
            self.assertTrue(entered.wait(2))
            reader = threading.Thread(target=local_work, daemon=True)
            reader.start()
            try:
                self.assertTrue(finished.wait(2), "Public HTTP waiting blocked the local receiver")
                self.assertEqual(failures, [])
                self.assertEqual(snapshots[0]["connection"]["status"], "waiting")
                self.assertFalse(snapshots[1]["started"])
                self.assertEqual(snapshots[1]["public_data"]["status"], "refreshing")
                self.assertEqual(snapshots[2]["connection"]["status"], "receiving")
            finally:
                release.set()
                reader.join(5)
                self.wait_worker()
            self.assertEqual(sum("/prices/" in call.args[0] for call in network.call_args_list), 1)

    def test_offline_refresh_retains_cache_and_recovers_after_cooldown(self):
        self.load([price()])
        cached = self.store.public_data.quotes("west")
        self.now += 61
        with patch("siphoned.public_data.fetch_json", side_effect=PublicAPIError("Network unavailable")) as network:
            self.assertTrue(self.store.arb_public_refresh({})["started"])
            self.wait_worker()
            status = self.store.public_data.status("west", self.now)
            self.assertEqual(status["status"], "error")
            self.assertEqual(status["last_success"], NOW)
            self.assertGreaterEqual(status["next_refresh_at"], self.now + 300)
            self.assertEqual(self.store.public_data.quotes("west"), cached)
            self.assertFalse(self.store.arb_public_refresh({})["started"])
            self.assertEqual(network.call_count, 1)
        self.assertEqual(self.store.arb_state(self.now)["connection"]["status"], "waiting")
        self.now = status["next_refresh_at"] + 1
        self.load([price(ask=10100, seen=self.now - 5)])
        recovered = self.store.public_data.status("west", self.now)
        self.assertIsNone(recovered["error"])
        self.assertEqual(recovered["last_success"], self.now)

    def test_rate_limit_backoff_survives_restart_and_blocks_manual_history_only_on_its_server(self):
        self.load([price()])
        self.now += 61
        retry_at = self.now + 900
        with patch("siphoned.public_data.fetch_json", side_effect=PublicAPIError("Rate limited", retry_at)):
            self.assertTrue(self.store.public_data.refresh("west", self.now)["started"])
            self.wait_worker()
        self.store.close()
        self.store = Store(self.db_dir, self.metadata)
        with patch("siphoned.public_data.fetch_json") as prices_network, patch("siphoned.server.fetch_json") as history_network:
            self.assertFalse(self.store.arb_public_refresh({})["started"])
            with self.assertRaises(PublicAPIError) as caught:
                self.store.arb_history({"key": market_key("west", "2004", ENERGY_ID, 1, 0)})
            self.assertEqual(caught.exception.retry_at, retry_at)
            prices_network.assert_not_called()
            history_network.assert_not_called()
        self.assertEqual(self.store.public_data.status("west", self.now)["next_refresh_at"], retry_at)
        self.load([price(ask=20000)], server="europe")
        self.assertEqual(self.store.public_data.quotes("west")[("2004", "ask")]["price"], 10000)
        self.assertEqual(self.store.public_data.quotes("europe")[("2004", "ask")]["price"], 20000)

    def test_concurrent_history_rate_limit_survives_successful_price_response(self):
        retry_at = self.now + 600
        urls = []

        def download(url):
            urls.append(url)
            if "/prices/" in url:
                # A manual history call can receive a 429 while this price
                # request is already in flight. Price success cannot undo it.
                self.store.public_data.record_failure("west", PublicAPIError("History rate limit", retry_at),
                                                      history=True, now=self.now)
                return [price()]
            raise AssertionError("History was fetched during an active cooldown")

        with patch("siphoned.public_data.fetch_json", side_effect=download):
            self.assertTrue(self.store.public_data.refresh("west", self.now)["started"])
            self.wait_worker()
        self.assertEqual(len(urls), 1)
        self.assertEqual(self.store.public_data.quotes("west")[("2004", "ask")]["price"], 10000)
        status = self.store.public_data.status("west", self.now)
        self.assertEqual(status["next_refresh_at"], retry_at)
        self.assertIn("rate limit", status["history_error"].lower())

    def test_closing_store_during_download_prevents_late_database_writes(self):
        entered, release = threading.Event(), threading.Event()

        def download(url):
            entered.set()
            if not release.wait(5):
                raise AssertionError("The fixture download was not released")
            return [price()]

        with patch("siphoned.public_data.fetch_json", side_effect=download) as network:
            self.assertTrue(self.store.public_data.refresh("west", self.now)["started"])
            self.assertTrue(entered.wait(2))
            feed = self.store.public_data
            with self.store.lock:
                worker = feed._workers["west"]
            self.store.close()
            self.store = None
            try:
                with self.assertRaises((ValueError, PublicAPIError)):
                    feed.refresh("west", self.now)
                feed.record_failure("west", PublicAPIError("late offline result"))
            finally:
                release.set()
                worker.join(5)
            self.assertFalse(worker.is_alive())
            self.assertEqual(network.call_count, 1)
            self.assertEqual(self.thread_errors, [])
        self.store = Store(self.db_dir, self.metadata)
        self.assertEqual(self.store.public_data.quotes("west"), {})
        self.assertIsNone(self.store.public_data.status("west", self.now)["last_success"])

    def test_history_keeps_complete_days_inside_requested_utc_boundaries(self):
        midnight = datetime.fromtimestamp(NOW, UTC).replace(hour=0).timestamp()
        lower = midnight - 28 * 86400
        rows = [(lower - 86400, 999, 9000), (lower, 10, 10000),
                (midnight - 2 * 86400, 20, 11000), (midnight - 86400, 40, 12000),
                (midnight, 9999, 13000), (midnight + 86400, 9999, 14000)]
        response = [history("Brecilien", rows), history("Brecilien", rows, item_id="T4_BAG"),
                    history("Brecilien", rows, quality=2), history("Unknown city", rows)]
        urls = self.load([price("Brecilien")], response)
        params = parse_qs(urlsplit(next(url for url in urls if "/history/" in url)).query)
        self.assertEqual(params["date"], [datetime.fromtimestamp(lower, UTC).strftime("%Y-%m-%d")])
        self.assertEqual(params["end_date"], [datetime.fromtimestamp(midnight, UTC).strftime("%Y-%m-%d")])
        self.assertEqual(params["time-scale"], ["24"])
        exported = self.store.arb_export()
        saved = exported["histories"]
        self.assertEqual({row["start"] for row in saved}, {lower, midnight - 2 * 86400, midnight - 86400})
        self.assertEqual({row["city_id"] for row in saved}, {"5003"})
        self.assertTrue(all(row["duration"] == 86400 and row["finish"] <= NOW for row in saved))
        self.assertTrue(all(row["source"] == "community API" for row in saved))
        city = self.city(self.store.arb_state(NOW), "5003")
        self.assertEqual(city["daily_volume"], 30)
        self.assertEqual(city["history_seen"], midnight)
        self.assertAlmostEqual(city["history_price"], (20 * 11000 + 40 * 12000) / 60)
        self.assertEqual(self.store.arb_state(NOW)["connection"]["status"], "waiting")
        # Exactly completed midnight buckets are valid, while the next day is
        # still incomplete. This also checks that zero-volume days are valid.
        market = self.store._energy_market(market_key("west", "5003", ENERGY_ID, 1, 0))
        count = self.store.add_api_history(market, [history("5003", [
            (midnight - 86400, 0, 0), (midnight, 5, 10000)])], midnight, min_start=lower)
        self.assertEqual(count, 1)

    def test_automatic_history_batch_uses_longest_saved_window_on_its_server(self):
        self.store.set_arb_quote_settings({"server": "west", "city_id": "5003",
                                          "settings": {"history_days": 90}}, NOW)
        urls = self.load([price("Brecilien")])
        params = parse_qs(urlsplit(next(url for url in urls if "/history/" in url)).query)
        midnight = datetime.fromtimestamp(NOW, UTC).replace(hour=0).timestamp()
        self.assertEqual(params["date"], [datetime.fromtimestamp(midnight - 90 * 86400, UTC).strftime("%Y-%m-%d")])
        self.assertEqual(params["end_date"], [datetime.fromtimestamp(midnight, UTC).strftime("%Y-%m-%d")])
        self.assertEqual(self.store.arb_history_days("west"), 90)
        self.assertEqual(self.store.arb_history_days("europe"), 28)


if __name__ == "__main__":
    unittest.main()
