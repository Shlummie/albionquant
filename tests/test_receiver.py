"""Protocol and state tests; no game account or network connection is required."""
import json
from pathlib import Path
import tempfile
import unittest

from siphoned.server import Store, TICKS_EPOCH, market_key, validate_settings, validate_position


NOW = 1800000000.0


def order(side="request", price=50000, amount=10, item="T4_BAG", city="3008", ident=1):
    return {"Id": ident, "ItemTypeId": item, "LocationId": city,
            "QualityLevel": 1, "EnchantmentLevel": 0, "UnitPriceSilver": price * 10000,
            "Amount": amount, "AuctionType": side}


class ReceiverTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        metadata = Path(self.temp.name) / "metadata.json"
        metadata.write_text(json.dumps({"items": {"T4_BAG": {"name": "Adept's Bag", "index": 2888}},
                                       "by_index": {"2888": "T4_BAG"}}))
        self.store = Store(Path(self.temp.name) / "db", metadata)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def ingest(self, orders, now=NOW, server="west"):
        return self.store.ingest(server, "marketorders.ingest", {"Orders": orders}, now)

    def test_raw_price_units_and_sides(self):
        self.ingest([order(), order("offer", 64000, 20, ident=2)])
        market = self.store.markets(now=NOW)[0]
        self.assertEqual((market["bid"], market["ask"]), (50000, 64000))
        self.assertEqual((market["bid_depth"], market["ask_depth"]), (10, 20))
        self.assertEqual(market["city"], "Martlock")

    def test_new_partial_slice_replaces_only_its_side(self):
        self.ingest([order(price=50000), order("request", 48000, 5, ident=2),
                     order("offer", 64000, 8, ident=3)])
        self.ingest([order(price=49000, amount=2, ident=4)], NOW + 10)
        market = self.store.markets(now=NOW + 10)[0]
        self.assertEqual(market["bid"], 49000)
        self.assertEqual(market["bid_depth"], 2)
        self.assertEqual(market["bid_seen"], NOW + 10)
        self.assertEqual(market["ask_seen"], NOW)
        self.assertEqual(self.store.positions(), {})

    def test_empty_batch_does_not_invent_empty_book_or_fill(self):
        self.ingest([order()])
        self.ingest([], NOW + 10)
        market = self.store.markets(now=NOW + 10)[0]
        self.assertEqual(market["bid"], 50000)
        self.assertEqual(market["bid_seen"], NOW)
        self.assertEqual(self.store.positions(), {})

    def test_servers_are_separate_and_black_market_buy_orders_are_captured(self):
        self.ingest([order()])
        self.ingest([order(price=60000)], server="europe")
        self.ingest([order(city="3003")])
        markets = self.store.markets(now=NOW)
        self.assertEqual(len(markets), 3)
        self.assertEqual({m["server"] for m in markets}, {"west", "europe"})
        self.assertTrue(any(m["city"] == "Black Market" and m["bid"] == 50000 for m in markets))
        self.assertEqual(len(set(m["key"] for m in markets)), 3)

    def test_malformed_and_expired_rows_do_not_freshen_side(self):
        self.ingest([order()])
        expired = order(price=70000)
        expired["Expires"] = "2020-01-01T00:00:00Z"
        invalid = order()
        invalid["Amount"] = -5
        self.ingest([expired, invalid], NOW + 10)
        market = self.store.markets(now=NOW + 10)[0]
        self.assertEqual(market["bid_seen"], NOW)

    def test_unsupported_locations_are_ignored_without_margin_recommendations(self):
        self.ingest([order(city="3008@SMUGGLERS_DEN"), order(city="999999")])
        self.assertEqual(self.store.markets(now=NOW), [])
        state = self.store.state(now=NOW)
        self.assertEqual(state["rows"], [])
        self.assertEqual(state["stats"]["ignored_received"], 2)

    def test_captured_history_unscales_once_and_dedupes(self):
        self.ingest([order()])
        rows = []
        for i in range(4):
            finish = NOW - (4 - i) * 21600
            rows.append({"Timestamp": int(finish * 10000000) + TICKS_EPOCH,
                         "ItemAmount": 24, "SilverAmount": 24 * 40000 * 10000})
        payload = {"AlbionId": 2888, "LocationId": "3008", "QualityLevel": 1,
                   "Timescale": 1, "MarketHistories": rows}
        self.store.ingest("west", "markethistories.ingest", payload, NOW)
        self.store.ingest("west", "markethistories.ingest", payload, NOW + 5)
        market = self.store.markets(now=NOW + 5)[0]
        self.assertEqual(market["daily_volume"], 96)
        self.assertEqual(market["history_price"], 40000)
        self.assertEqual(market["history_seen"], NOW - 21600)
        self.assertEqual(market["history_source"], "local capture")

    def test_short_history_does_not_extrapolate_busy_hour(self):
        self.ingest([order()])
        payload = {"AlbionId": 2888, "LocationId": "3008", "QualityLevel": 1,
                   "Timescale": 0, "MarketHistories": [
                       {"Timestamp": int((NOW - 3600) * 10000000) + TICKS_EPOCH,
                        "ItemAmount": 1000, "SilverAmount": 1000 * 50000 * 10000}]}
        self.store.ingest("west", "markethistories.ingest", payload, NOW)
        self.assertIsNone(self.store.markets(now=NOW)[0]["daily_volume"])

    def test_api_history_price_is_already_unscaled_and_old_data_stays_old(self):
        self.ingest([order()])
        market = self.store.markets(now=NOW)[0]
        # January 2025 is deliberately older than the eight-day query window.
        response = [{"item_id": "T4_BAG", "location": "Martlock", "quality": 1,
                     "data": [{"timestamp": "2025-01-01T00:00:00", "item_count": 100, "avg_price": 55000}]}]
        self.assertEqual(self.store.add_api_history(market, response, NOW), 1)
        self.assertIsNone(self.store.markets(now=NOW)[0]["daily_volume"])
        row = self.store.db.execute("SELECT * FROM histories").fetchone()
        self.assertEqual(row["silver"], 5500000)
        self.assertLess(row["finish"], NOW - 86400 * 8)

    def test_unknown_history_mapping_is_saved_without_attaching_to_wrong_item(self):
        payload = {"AlbionId": 999999, "LocationId": "3008", "QualityLevel": 1,
                   "Timescale": 1, "MarketHistories": []}
        self.store.ingest("west", "markethistories.ingest", payload, NOW)
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM pending_history").fetchone()[0], 1)
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM histories").fetchone()[0], 0)

    def test_demo_is_isolated_and_live_ingest_stays_live(self):
        self.assertEqual(self.store.settings("live")["bankroll"], 0)
        self.store.mode = "demo"
        self.store.set_settings({"bankroll": 123456})
        self.ingest([order()])
        self.assertEqual(self.store.settings("live")["bankroll"], 0)
        self.assertEqual(len(self.store.markets("demo", NOW)), 3)
        self.assertEqual(len(self.store.markets("live", NOW)), 1)
        self.assertEqual(self.store.settings("demo")["bankroll"], 123456)

    def test_position_edits_do_not_invent_trades(self):
        self.ingest([order()])
        key = market_key("west", "3008", "T4_BAG", 1, 0)
        self.store.set_position({"key": key, "owned_units": 7, "listed_units": 2,
                                 "open_buy_units": 4, "avg_buy_price": 40000})
        self.assertEqual(self.store.positions()[key]["owned_units"], 7)
        with self.assertRaises(ValueError):
            self.store.set_position({"key": key, "listed_units": 8})

    def test_input_validation(self):
        with self.assertRaises(ValueError):
            validate_settings({}, {"free_silver": float("nan")})
        with self.assertRaises(ValueError):
            validate_settings({}, {"bankroll": -1})
        with self.assertRaises(ValueError):
            validate_settings({}, {"premium": "true"})
        with self.assertRaises(ValueError):
            validate_position({}, {"owned_units": 1.5})
        with self.assertRaisesRegex(ValueError, "must total less than 100%"):
            validate_settings({}, {"setup_fee": .25, "tax_rate": .5, "price_buffer_fraction": .25})
        self.assertEqual(validate_settings({"tax_rate": .04}, {"premium": False})["tax_rate"], .08)

    def test_old_forms_cannot_write_to_a_different_mode(self):
        self.ingest([order()])
        key = market_key("west", "3008", "T4_BAG", 1, 0)
        self.store.mode = "demo"
        with self.assertRaisesRegex(ValueError, "mode changed"):
            self.store.set_settings({"mode": "live", "free_silver": 123})
        with self.assertRaisesRegex(ValueError, "mode changed"):
            self.store.set_position({"mode": "live", "key": key, "owned_units": 99})
        self.assertEqual(self.store.positions("demo"), {})
        self.assertEqual(self.store.settings("demo")["free_silver"], 8000000)
        self.store.set_settings({"mode": "demo", "free_silver": 456})
        self.assertEqual(self.store.settings("demo")["free_silver"], 456)

    def test_new_rule_settings_are_bounded_and_tick_count_is_integral(self):
        for changes in ({"inventory_skew_fraction": 1.01},
                        {"max_inventory_discount_fraction": .51},
                        {"reprice_min_age_minutes": -1},
                        {"reprice_min_ticks": 1.5},
                        {"reprice_extra_fill_fraction": 1.01}):
            with self.assertRaises(ValueError):
                validate_settings({}, changes)
        result = validate_settings({}, {"inventory_skew_fraction": 0,
                                       "reprice_min_ticks": 5,
                                       "reprice_extra_fill_fraction": .2})
        self.assertEqual(result["reprice_min_ticks"], 5)

    def test_current_route_files_captures_under_the_selected_game_server(self):
        self.store.set_arb_settings({"server": "europe"})
        self.ingest([order()], server="current")
        self.store.set_arb_settings({"server": "west"})
        self.ingest([order(price=40000, ident=2)], NOW + 5, server="current")
        markets = {m["server"]: m for m in self.store.markets(now=NOW + 5)}
        self.assertEqual((markets["europe"]["bid"], markets["west"]["bid"]), (50000, 40000))
        self.assertEqual(self.store.ingest_private("current", "markethistories.ingest", {}, NOW)["count"], 0)
        with self.assertRaises(ValueError):
            self.ingest([order()], server="mars")

    def test_zero_padded_game_location_ids_are_accepted(self):
        # The Data Client forwards the game's cluster id: Thetford arrives as "0007".
        self.assertEqual(self.ingest([order(city="0007")]), 1)
        market = self.store.markets(now=NOW)[0]
        self.assertEqual((market["city_id"], market["city"], market["bid"]), ("7", "Thetford", 50000))
        self.assertEqual(market["key"], market_key("west", "7", "T4_BAG", 1, 0))


if __name__ == "__main__":
    unittest.main()
