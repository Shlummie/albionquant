"""Quote-profile persistence, read-only previews, and bounded history requests."""
import copy
import datetime as dt
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from siphoned.arb import ENERGY_ID
from siphoned.quote_planner import DEFAULT_QUOTE_SETTINGS
from siphoned.server import Store, market_key
from test_receiver import order


UTC = dt.timezone.utc
NOW = dt.datetime(2026, 10, 23, 12, tzinfo=UTC).timestamp()
END = NOW - NOW % 86400


def history_rows(days):
    return [{"item_id": ENERGY_ID, "location": "Brecilien", "quality": 1,
             "data": [{"timestamp": dt.datetime.fromtimestamp(END - d * 86400, UTC).isoformat(),
                       "item_count": 100 + d, "avg_price": 120 + d % 3}
                      for d in days]}]


class QuoteServerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.metadata = Path(self.temp.name) / "metadata.json"
        self.metadata.write_text(json.dumps({"items": {ENERGY_ID: {"name": "Siphoned Energy", "index": "101"}},
                                             "by_index": {"101": ENERGY_ID}}))
        self.path = Path(self.temp.name) / "db"
        self.store = Store(self.path, self.metadata)
        self.key = market_key("west", "5003", ENERGY_ID, 1, 0)
        self.store.set_arb_settings({"bankroll": 100000, "free_silver": 100000,
                                     "target_roi": 0, "reserve_fraction": 0})
        self.store.arb_position({"key": self.key, "owned_units": 5, "listed_units": 2,
                                 "open_buy_units": 0, "own_sales_per_day": 20})
        self.store.ingest("west", "marketorders.ingest", {"Orders": [
            order("request", 100, 1000, ENERGY_ID, "5003", "bid"),
            order("offer", 160, 1000, ENERGY_ID, "5003", "ask")]}, NOW)
        self.clock = patch("siphoned.server.time.time", return_value=NOW)
        self.clock.start()
        self.addCleanup(self.clock.stop)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def snapshot(self):
        return "\n".join(self.store.db.iterdump())

    def planner(self, state, city="5003"):
        return next(p for p in state["quote_planners"] if p["city_id"] == city)

    def test_preview_changes_only_requested_same_city_plan_without_writes(self):
        self.store.mode = "demo"
        original = self.store.arb_state(NOW)
        before = self.snapshot()
        with patch("siphoned.server.fetch_json", side_effect=AssertionError("Preview must be offline")):
            preview = self.store.arb_quote_preview({"server": "west", "city_id": "5003",
                "settings": {"buy_offset": 7, "sell_offset": 11, "sizing_mode": "capital"}}, NOW)["planner"]
        self.assertEqual(preview["route"]["buy_price"], 107)
        self.assertEqual(preview["route"]["sell_price"], 149)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.store.mode, "demo")
        self.assertEqual(self.store.arb_state(NOW), original)
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM energy_quote_settings").fetchone()[0], 0)

    def test_saved_profiles_survive_restart_and_do_not_leak_between_cities_or_servers(self):
        profile = {"buy_offset": 3, "history_days": 90, "sizing_mode": "capital"}
        before = self.store.arb_state(NOW)
        result = self.store.set_arb_quote_settings({"server": "west", "city_id": "5003", "settings": profile}, NOW)
        self.assertEqual(self.planner(result)["settings"]["history_days"], 90)
        self.assertEqual(self.planner(result)["route"]["buy_price"], 103)
        # Only the selected same-city maker route changes; other methods and
        # cross-city alternatives keep their existing pricing/sizing rules.
        old_routes = {r["id"]: r for r in before["routes"]}
        for route in result["routes"]:
            if not (route["same_city"] and route["kind"] == "maker" and route["source_city_id"] == "5003"):
                self.assertEqual(route, old_routes[route["id"]])
        self.store.close()
        self.store = Store(self.path, self.metadata)
        self.assertEqual(self.store.arb_quote_settings("west", "5003")["history_days"], 90)
        self.assertEqual(self.store.arb_quote_settings("west", "2004"), DEFAULT_QUOTE_SETTINGS)
        self.assertEqual(self.store.arb_quote_settings("europe", "5003"), DEFAULT_QUOTE_SETTINGS)
        self.assertEqual(self.store.positions("live", NOW)[self.key]["owned_units"], 5)
        self.assertEqual(self.store.arb_settings()["bankroll"], 100000)
        exported = self.store.arb_export()
        self.assertEqual(exported["format_version"], 4)
        self.assertEqual(exported["quote_settings"]["5003"]["history_days"], 90)
        self.assertEqual(exported["quote_settings"]["2004"], DEFAULT_QUOTE_SETTINGS)
        json.dumps(exported, allow_nan=False)

    def test_invalid_or_wrong_server_profiles_leave_database_unchanged(self):
        before = self.snapshot()
        bodies = [None, {"city_id": "3005"}, {"city_id": True},
                  {"server": "europe", "city_id": "5003"},
                  {"city_id": "5003", "settings": {"history_days": 0}},
                  {"city_id": "5003", "settings": {"history_days": 366}},
                  {"city_id": "5003", "settings": {"history_days": True}},
                  {"city_id": "5003", "settings": {"buy_offset": float("nan")}},
                  {"city_id": "5003", "settings": {"bankroll": 1e10}}]
        for body in bodies:
            with self.subTest(body=body):
                for method in (self.store.arb_quote_preview, self.store.set_arb_quote_settings):
                    with self.assertRaises(ValueError):
                        method(body, NOW)
                    self.assertEqual(self.snapshot(), before)

    def test_history_download_uses_explicit_long_window_and_preserves_saved_profile(self):
        captured = []
        payload = history_rows([91, 90, 30, 1, 0, -1])
        def download(url, **kwargs):
            captured.append(url)
            return copy.deepcopy(payload)
        with patch("siphoned.server.fetch_json", side_effect=download):
            result = self.store.arb_quote_history({"server": "west", "city_id": "5003", "history_days": 90})
        params = parse_qs(urlsplit(captured[0]).query)
        self.assertEqual(params["date"], ["2026-07-25"])
        self.assertEqual(params["end_date"], ["2026-10-23"])
        self.assertEqual(params["time-scale"], ["24"])
        self.assertEqual(params["locations"], ["5003"])
        self.assertEqual(result["count"], 3)
        self.assertEqual(result["history"]["observed_days"], 3)
        self.assertEqual(result["history"]["lookback_days"], 90)
        self.assertEqual(result["history"]["latest"], END)
        self.assertEqual(self.store.arb_quote_settings("west", "5003")["history_days"], 28)
        self.assertEqual(self.store.positions("live", NOW)[self.key]["owned_units"], 5)
        self.assertEqual(self.store.public_data.status("west", NOW)["last_history_success"], NOW)

    def test_history_request_does_not_hold_receiver_lock_while_waiting(self):
        entered, release, finished = threading.Event(), threading.Event(), threading.Event()
        failures = []
        def download(url, **kwargs):
            entered.set()
            if not release.wait(5):
                raise AssertionError("History fixture was not released")
            return history_rows(range(1, 29))
        def request():
            try:
                self.store.arb_quote_history({"server": "west", "city_id": "5003", "history_days": 28})
            except BaseException as error:
                failures.append(error)
        def read():
            try:
                self.store.arb_state(NOW)
                self.store.ingest("west", "marketorders.ingest", {"Orders": [
                    order("request", 101, 50, ENERGY_ID, "5003", "updated")]}, NOW)
            except BaseException as error:
                failures.append(error)
            finally:
                finished.set()
        with patch("siphoned.server.fetch_json", side_effect=download):
            worker = threading.Thread(target=request, daemon=True)
            worker.start()
            self.assertTrue(entered.wait(2))
            reader = threading.Thread(target=read, daemon=True)
            reader.start()
            try:
                self.assertTrue(finished.wait(2), "History waiting blocked state reads or client uploads")
            finally:
                release.set()
                reader.join(5)
                worker.join(5)
            self.assertFalse(worker.is_alive())
            self.assertEqual(failures, [])


if __name__ == "__main__":
    unittest.main()
