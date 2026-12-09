"""Refining profile isolation and receiver integration using temporary data."""
import copy
import datetime as dt
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from siphoned.arb import ENERGY_ID
from siphoned.server import Store, market_key
from test_receiver import order


NOW = dt.datetime(2026, 10, 23, 12, tzinfo=dt.timezone.utc).timestamp()
END = NOW - NOW % 86400
PROFILE = {"enabled_cities": ["3008"], "min_tier": 4, "max_tier": 4,
           "max_enchantment": 0, "cash_budget": 50000, "focus_budget": 10000,
           "station_fees": {"3008": 100}, "history_days": 14}


def seed_refining(store, server="west", now=NOW):
    orders = []
    for item, bid, ask in (("T4_HIDE", 100, 120), ("T3_LEATHER", 200, 210), ("T4_LEATHER", 400, 500)):
        orders += [order("request", bid, 10000, item, "3008", item + "bid"),
                   order("offer", ask, 10000, item, "3008", item + "ask")]
    store.ingest(server, "marketorders.ingest", {"Orders": orders}, now)
    end = now - now % 86400
    payload = [{"item_id": item, "location": "Martlock", "quality": 1,
                "data": [{"timestamp": dt.datetime.fromtimestamp(end - d * 86400, dt.timezone.utc).isoformat(),
                          "item_count": 50000, "avg_price": bid + d % 3}
                         for d in range(1, 15)]}
               for item, bid in (("T4_HIDE", 100), ("T3_LEATHER", 200), ("T4_LEATHER", 400))]
    store.refining_data._save_history(server, payload, tuple(x["item_id"] for x in payload),
                                      now, end - 14 * 86400, end)


class RefiningServerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "data"
        self.store = Store(self.path)
        self.store.set_arb_settings({"bankroll": 100000, "free_silver": 80000,
                                     "reserve_fraction": .1, "tax_rate": .04})
        self.energy_key = market_key("west", "5003", ENERGY_ID, 1, 0)
        self.store.arb_position({"key": self.energy_key, "owned_units": 5,
                                 "listed_units": 2, "open_buy_units": 0, "own_sales_per_day": 20})
        seed_refining(self.store)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def snapshot(self):
        return "\n".join(self.store.db.iterdump())

    def test_preview_is_offline_read_only_and_uses_live_captures_despite_demo_mode(self):
        self.store.mode = "demo"
        before = self.snapshot()
        original_settings = self.store.arb_settings()
        with patch("siphoned.refining_feed.fetch_json", side_effect=AssertionError("Preview must not download")), \
             patch.object(self.store.refining_data, "trigger", side_effect=AssertionError("Preview must not refresh")):
            result = self.store.refining_preview({"server": "west", "settings": PROFILE}, NOW)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.store.mode, "demo")
        self.assertEqual(self.store.arb_settings(), original_settings)
        self.assertEqual(result["settings"]["station_fees"]["3008"], 100)
        self.assertEqual(result["settings"]["cash_budget"], 50000)
        self.assertTrue(result["plans"])
        plan = result["plans"][0]
        self.assertEqual(plan["depth_status"], "local_scan")
        self.assertTrue(plan["ready"], plan.get("reasons"))
        self.assertEqual(self.store.refining_settings("west")["cash_budget"], 70000)
        self.assertEqual(self.store.positions("live", NOW)[self.energy_key]["owned_units"], 5)
        json.dumps(result, allow_nan=False)

    def test_saved_profiles_and_station_fees_survive_restart_and_stay_server_specific(self):
        before = self.store.arb_settings()
        saved = self.store.set_refining_settings({"server": "west", "settings": PROFILE}, NOW)
        self.assertEqual(saved["settings"]["station_fees"]["3008"], 100)
        self.assertEqual(saved["metadata"]["station_fee_updated_at"], {"3008": NOW})
        self.assertEqual(self.store.arb_settings(), before)
        self.store.set_arb_settings({"server": "east"})
        self.assertIsNone(self.store.refining_settings("east")["station_fees"]["3008"])
        self.store.set_refining_settings({"server": "east", "settings": {
            **PROFILE, "cash_budget": 9000, "station_fees": {"3008": 200}}}, NOW + 10)
        self.store.close();self.store = Store(self.path)
        self.assertEqual(self.store.refining_settings("west")["cash_budget"], 50000)
        self.assertEqual(self.store.refining_settings("west")["station_fees"]["3008"], 100)
        self.assertEqual(self.store.refining_settings("east")["cash_budget"], 9000)
        self.assertEqual(self.store.refining_settings("east")["station_fees"]["3008"], 200)
        self.assertEqual(self.store.positions("live", NOW)[self.energy_key]["owned_units"], 5)

    def test_station_timestamp_changes_only_when_fee_changes_and_blank_clears_timestamp(self):
        body = {"server": "west", "settings": PROFILE}
        self.store.set_refining_settings(body, NOW)
        unchanged = self.store.set_refining_settings({"server": "west", "settings": {
            "cash_budget": 60000, "station_fees": {"3008": 100}}}, NOW + 100)
        self.assertEqual(unchanged["metadata"]["station_fee_updated_at"], {"3008": NOW})
        changed = self.store.set_refining_settings({"server": "west", "settings": {
            "station_fees": {"3008": 0}}}, NOW + 200)
        self.assertEqual(changed["metadata"]["station_fee_updated_at"], {"3008": NOW + 200})
        cleared = self.store.set_refining_settings({"server": "west", "settings": {
            "station_fees": {"3008": None}}}, NOW + 300)
        self.assertEqual(cleared["metadata"]["station_fee_updated_at"], {})

    def test_invalid_or_stale_server_requests_do_not_write_any_state(self):
        self.store.set_refining_settings({"server": "west", "settings": PROFILE}, NOW)
        before = self.snapshot()
        invalid = [None, {}, {"server": "west"}, {"server": "east", "settings": PROFILE},
                   {"server": "west", "settings": {"station_fees": {"3008": -1}}},
                   {"server": "west", "settings": {"history_days": 91}},
                   {"server": "west", "settings": {"cash_budget": float("nan")}},
                   {"server": "west", "settings": {"skills": {"4": True}}}]
        for body in invalid:
            for method in (self.store.refining_preview, self.store.set_refining_settings):
                with self.subTest(body=body, method=method.__name__), self.assertRaises(ValueError):
                    method(body, NOW)
                self.assertEqual(self.snapshot(), before)
        for method in (self.store.refining_refresh,):
            with self.assertRaisesRegex(ValueError, "selected game server"):
                method({"server": "east", "history_days": 28}, NOW)
        with self.assertRaises(ValueError):
            self.store.refining_export("east", NOW)
        self.assertEqual(self.snapshot(), before)

    def test_custom_refresh_requests_window_without_saving_profile_or_mutating_energy(self):
        self.store.set_refining_settings({"server": "west", "settings": PROFILE}, NOW)
        settings = copy.deepcopy(self.store.refining_settings("west"))
        energy = self.store.arb_settings()
        before = self.snapshot()
        with patch.object(self.store.refining_data, "trigger", return_value={"started": True}) as trigger:
            result = self.store.refining_refresh({"server": "west", "history_days": 60}, NOW)
        trigger.assert_called_once_with("west", 60, force=True, now=NOW)
        self.assertEqual(result["requested_history_days"], 60)
        self.assertTrue(result["refresh_started"])
        self.assertEqual(result["settings"]["history_days"], 14)
        self.assertEqual(self.store.refining_settings("west"), settings)
        self.assertEqual(self.store.arb_settings(), energy)
        self.assertEqual(self.snapshot(), before)

    def test_export_filters_public_data_to_selected_server_and_keeps_energy_ledger_out(self):
        self.store.set_refining_settings({"server": "west", "settings": PROFILE}, NOW)
        self.store.refining_data._save_quotes("east", [{"item_id": "T4_HIDE", "city": "Martlock", "quality": 1,
            "buy_price_max": 99, "buy_price_max_date": "2026-10-23T11:00:00",
            "sell_price_min": 120, "sell_price_min_date": "2026-10-23T11:00:00"}], ["T4_HIDE"], NOW)
        exported = self.store.refining_export("west", NOW)
        self.assertEqual(exported["calculator"], "hide_to_leather")
        self.assertEqual(exported["server"], "west")
        self.assertEqual(exported["settings"]["station_fees"]["3008"], 100)
        self.assertEqual(exported["station_fee_updates"], [{"city_id": "3008", "updated_at": NOW}])
        self.assertNotIn("portfolio", exported)
        for rows in exported["public_data"].values():
            self.assertTrue(all(row["server"] == "west" for row in rows))
        self.assertTrue(exported["public_data"]["refining_public_histories"])
        json.dumps(exported, allow_nan=False)

    def test_manual_daily_bonus_expires_without_mutating_saved_profile(self):
        settings = {**PROFILE, "daily_bonus_mode": "manual", "daily_bonus": .2,
                    "daily_bonus_expires_at": NOW + 60}
        saved = self.store.set_refining_settings({"server": "west", "settings": settings}, NOW)
        self.assertEqual(saved["metadata"]["daily_bonus"]["status"], "manual")
        self.assertEqual(saved["metadata"]["daily_bonus"]["value"], .2)
        self.assertAlmostEqual(saved["plans"][0]["return_rate"], 1.37 / 2.37)
        before = self.snapshot()
        expired = self.store.refining_state("west", NOW + 61)
        self.assertEqual(expired["metadata"]["daily_bonus"]["status"], "expired")
        self.assertEqual(expired["metadata"]["daily_bonus"]["value"], 0)
        self.assertAlmostEqual(expired["plans"][0]["return_rate"], 1.17 / 2.17)
        self.assertEqual(expired["settings"]["daily_bonus"], .2)
        self.assertEqual(expired["settings"]["daily_bonus_expires_at"], NOW + 60)
        self.assertEqual(self.snapshot(), before)

    def test_automatic_daily_bonus_is_region_bound_expiring_and_never_saved_as_manual(self):
        unknown = self.store.refining_preview({"server": "west", "settings": PROFILE}, NOW)
        self.assertEqual(unknown["metadata"]["daily_bonus"]["status"], "unknown")
        self.assertEqual(unknown["metadata"]["daily_bonus"]["value"], 0)
        ticks = lambda seconds: 621355968000000000 + int(seconds * 10000000)
        iso = lambda seconds: dt.datetime.fromtimestamp(seconds, dt.timezone.utc).isoformat()
        self.store.refining_data._save_festivities("west", {
            "Server": "west", "ConfirmedAt": iso(NOW - 60), "ExpiresAt": iso(NOW + 180),
            "Events": [{"Kind": 2, "Category": "GENERAL", "UniqueName": "COMMON_HIDE",
                        "StartTime": ticks(NOW - 3600), "EndTime": ticks(NOW + 60)}]}, NOW)
        before = self.snapshot()
        active = self.store.refining_preview({"server": "west", "settings": PROFILE}, NOW)
        self.assertEqual(active["metadata"]["daily_bonus"]["status"], "confirmed_bonus")
        self.assertEqual(active["metadata"]["daily_bonus"]["end"], NOW + 60)
        self.assertAlmostEqual(active["plans"][0]["return_rate"], 1.27 / 2.27)
        self.assertEqual(active["settings"]["daily_bonus"], 0)
        self.assertEqual(active["settings"]["daily_bonus_mode"], "auto")
        expired = self.store.refining_preview({"server": "west", "settings": PROFILE}, NOW + 61)
        self.assertEqual(expired["metadata"]["daily_bonus"]["value"], 0)
        self.assertAlmostEqual(expired["plans"][0]["return_rate"], 1.17 / 2.17)
        self.assertEqual(self.store.refining_data.daily_bonus("east", NOW)["value"], 0)
        self.assertEqual(self.snapshot(), before)


if __name__ == "__main__":
    unittest.main()
