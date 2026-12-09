"""Economic and data-integrity checks for the Siphoned-only route planner."""
import copy
import json
import math
import unittest

from siphoned.arb import (ARB_CITIES, DEFAULT_ARB_SETTINGS, ENERGY_ID,
                 build_arbitrage, validate_arb_settings)

NOW = 1792771200.0


def key(city, server="west", item=ENERGY_ID):
    return f"{server}|{city}|{item}|1|0"


def market(city, bid, ask, *, buy_units=80, sell_units=70, server="west"):
    return {"key": key(city, server), "server": server, "city_id": city,
            "city": ARB_CITIES.get(city, city), "item_id": ENERGY_ID,
            "quality": 1, "enchantment": 0, "bid": bid, "ask": ask,
            "bid_seen": NOW - 10, "ask_seen": NOW - 15,
            "bid_best_depth": buy_units, "ask_best_depth": sell_units,
            "daily_volume": 10000, "history_seen": NOW - 86400,
            "open_orders": []}


class ArbitrageTests(unittest.TestCase):
    def setUp(self):
        self.markets = [market("2004", 90, 100), market("1002", 130, 150)]
        self.settings = {"bankroll": 100000, "free_silver": 100000,
                         "reserve_fraction": 0, "target_roi": 0,
                         "price_buffer_fraction": 0, "travel_cost": 10,
                         "max_energy_units": 500, "route_mode": "instant"}
        self.positions = {}

    def result(self, **settings):
        return build_arbitrage(self.markets, self.positions,
                               {**self.settings, **settings}, NOW)

    def route(self, kind="instant", source="2004", destination="1002", **settings):
        return next(row for row in self.result(**settings)["routes"]
                    if row["kind"] == kind and row["source_city_id"] == source
                    and row["destination_city_id"] == destination)

    def test_instant_trade_charges_sale_tax_and_trip_only(self):
        self.markets[0]["ask_best_depth"] = 7
        self.markets[1]["bid_best_depth"] = 12
        route = self.route()
        self.assertTrue(route["ready"])
        self.assertEqual(route["quantity"], 7)
        self.assertEqual(route["purchase_cost"], 700)
        self.assertEqual(route["sale_gross"], 910)
        self.assertAlmostEqual(route["sales_tax"], 36.4)
        self.assertEqual(route["buy_setup_fee"], 0)
        self.assertEqual(route["sell_setup_fee"], 0)
        self.assertEqual(route["cash_required"], 710)
        self.assertAlmostEqual(route["profit"], 163.6)
        self.assertAlmostEqual(route["sale_net"], 873.6)

    def test_listing_fee_is_only_charged_on_sell_order(self):
        self.markets[0]["ask_best_depth"] = 10
        row = self.route("list")
        self.assertTrue(row["ready"])
        self.assertEqual(row["buy_price"], 100)
        self.assertEqual(row["sell_price"], 149)
        self.assertEqual(row["buy_setup_fee"], 0)
        self.assertAlmostEqual(row["sell_setup_fee"], 37.25)
        self.assertAlmostEqual(row["cash_required"], 1047.25)
        self.assertAlmostEqual(row["profit"], 383.15)
        self.assertGreater(row["estimated_days"], 0)

    def test_maker_fees_and_serial_waiting_are_explicit(self):
        self.positions[key("2004")] = {"own_sales_per_day": 30}
        self.positions[key("1002")] = {"own_sales_per_day": 60}
        row = self.route("maker")
        self.assertTrue(row["ready"])
        # Acquisition and exit each take time: 20/30 + 20/60 = 1 day.
        self.assertEqual(row["quantity"], 20)
        self.assertEqual(row["buy_price"], 91)
        self.assertEqual(row["sell_price"], 149)
        self.assertAlmostEqual(row["buy_setup_fee"], 45.5)
        self.assertAlmostEqual(row["sell_setup_fee"], 74.5)
        self.assertAlmostEqual(row["estimated_days"], 1)
        self.assertTrue(any("buy-order fill" in note for note in row["notes"]))

    def test_same_city_maker_pays_both_setup_fees_and_tax_but_zero_travel(self):
        self.markets[0]["ask"] = 150
        self.positions[key("2004")] = {"own_sales_per_day": 20}
        self.settings["travel_cost"] = 100000
        row = self.route("maker", destination="2004", price_buffer_fraction=.02)
        self.assertTrue(row["same_city"])
        self.assertTrue(row["ready"])
        self.assertEqual((row["source_key"], row["destination_key"]), (key("2004"), key("2004")))
        self.assertEqual((row["buy_price"], row["sell_price"], row["quantity"]), (91, 149, 10))
        self.assertEqual(row["travel_cost"], 0)
        self.assertEqual(row["purchase_cost"], 910)
        self.assertAlmostEqual(row["buy_setup_fee"], 22.75)
        self.assertAlmostEqual(row["sell_setup_fee"], 37.25)
        self.assertAlmostEqual(row["sales_tax"], 59.6)
        self.assertAlmostEqual(row["cash_required"], 970)
        self.assertAlmostEqual(row["profit"], 460.4)
        self.assertAlmostEqual(row["buffered_profit"], 430.6)
        self.assertAlmostEqual(row["roi"], 430.6 / 970)
        self.assertEqual(row["estimated_days"], 1)
        self.assertTrue(any("no city transfer or travel" in note for note in row["notes"]))
        self.assertFalse(any("arrive" in note or "exclude trip travel" in note for note in row["notes"]))
        self.assertEqual(self.settings["travel_cost"], 100000)
        cross_city = self.route("maker")
        self.assertFalse(cross_city["same_city"])
        self.assertEqual(cross_city["travel_cost"], 100000)
        self.assertFalse(cross_city["ready"])

    def test_same_city_cash_reserve_and_global_inventory_still_limit_quantity(self):
        self.markets[0]["ask"] = 150
        self.positions[key("2004")] = {"own_sales_per_day": 40}
        full = self.route("maker", destination="2004", free_silver=970, travel_cost=100000)
        smaller = self.route("maker", destination="2004", free_silver=969.99, travel_cost=100000)
        self.assertEqual((full["quantity"], smaller["quantity"]), (10, 9))
        self.assertEqual(full["cash_required"], 970)
        reserved = self.route("maker", destination="2004", bankroll=1000,
                              free_silver=100000, reserve_fraction=.1)
        self.assertEqual(reserved["quantity"], 9)
        self.assertLessEqual(reserved["cash_required"], 900)
        self.positions[key("2004")].update(owned_units=3, listed_units=2, open_buy_units=2)
        self.positions[key("1002")] = {"owned_units": 4}
        result = self.result(max_energy_units=12)
        self.assertEqual(result["inventory"]["exposure_units"], 9)
        self.assertEqual(self.route("maker", destination="2004", max_energy_units=12)["quantity"], 3)

    def test_same_city_instant_and_buy_now_list_do_not_manufacture_a_spread(self):
        self.markets[0]["ask"] = 150
        for kind in ("instant", "list"):
            with self.subTest(kind=kind):
                row = self.route(kind, destination="2004")
                self.assertTrue(row["same_city"])
                self.assertEqual(row["travel_cost"], 0)
                self.assertFalse(row["ready"])
                self.assertEqual(row["quantity"], 0)
                self.assertIsNone(row["profit"])
                self.assertLess(row["reference_profit_per_unit"], 0)
        self.assertTrue(self.route("maker", destination="2004")["ready"])

    def test_crossed_same_city_snapshot_cannot_create_instant_arbitrage(self):
        for bid, ask in ((150, 100), (100, 100)):
            self.markets = [market("2004", bid, ask)]
            for kind in ("instant", "list", "maker"):
                with self.subTest(bid=bid, ask=ask, kind=kind):
                    row = self.route(kind, destination="2004", setup_fee=0, tax_rate=0)
                    self.assertFalse(row["ready"])
                    self.assertFalse(row["indicative"])
                    self.assertEqual(row["quantity"], 0)
                    self.assertIsNone(row["reference_profit_per_unit"])
                    self.assertTrue(any("crossed market snapshot" in reason for reason in row["reasons"]))

    def test_same_city_proposed_maker_quotes_cannot_cross_each_other(self):
        for bid, ask, tick in ((100, 102, 1), (100, 110, 5), (100, 103, 2)):
            self.markets = [market("2004", bid, ask)]
            row = self.route("maker", destination="2004", tick_size=tick, setup_fee=0, tax_rate=0)
            self.assertLess(row["buy_price"], ask)
            self.assertGreater(row["sell_price"], bid)
            self.assertGreaterEqual(row["buy_price"], row["sell_price"])
            self.assertFalse(row["ready"])
            self.assertFalse(row["indicative"])
            self.assertTrue(any("buy order below its sell order" in reason for reason in row["reasons"]))

    def test_one_public_city_supports_local_reference_then_conditional_maker_plan(self):
        self.markets = [market("2004", 90, 150)]
        self.markets[0].update(bid_source="public", ask_source="public", history_seen=None)
        result = self.result(route_mode="maker", travel_cost=100000)
        reference = result["best_reference_route"]
        self.assertIsNone(result["best_route"])
        self.assertTrue(reference["same_city"])
        self.assertTrue(reference["indicative"])
        self.assertEqual(reference["quantity"], 0)
        self.assertEqual(reference["travel_cost"], 0)
        self.assertAlmostEqual(reference["reference_profit_per_unit"], 46.04)
        self.positions[key("2004")] = {"own_sales_per_day": 20}
        result = self.result(route_mode="maker", travel_cost=100000)
        row = result["best_route"]
        self.assertTrue(row["same_city"])
        self.assertEqual(row["quantity"], 10)
        self.assertEqual((row["source_price_source"], row["destination_price_source"]), ("public", "public"))
        self.assertEqual(result["cities"][0]["bid_best_depth"], 0)
        self.assertEqual(result["cities"][0]["ask_best_depth"], 0)

    def test_best_level_depth_not_total_book_depth(self):
        self.markets[0].pop("ask_best_depth")
        self.markets[0]["ask_depth"] = 99999
        self.markets[0]["ask_orders"] = [
            {"id": "one", "price": 100, "amount": 3},
            {"id": "two", "price": 110, "amount": 99996}]
        self.assertEqual(self.route()["quantity"], 3)

    def test_aggregate_depth_alone_does_not_create_executable_quantity(self):
        self.markets[0].pop("ask_best_depth")
        self.markets[0]["ask_depth"] = 500
        row = self.route()
        self.assertFalse(row["ready"])
        self.assertEqual(row["quantity"], 0)
        self.assertTrue(any("depth" in reason for reason in row["reasons"]))

    def test_book_depth_deduplicates_ids_and_excludes_expired_orders(self):
        self.markets[0]["ask_best_depth"] = 9999
        self.markets[0]["ask_orders"] = [
            {"id": "one", "price": 100, "amount": 3},
            {"id": "one", "price": 100, "amount": 3},
            {"id": "old", "price": 100, "amount": 50, "expires": NOW},
            {"id": "other", "price": 101, "amount": 500}]
        self.assertEqual(self.route()["quantity"], 3)

    def test_destination_depth_limits_instant_exit(self):
        self.markets[1]["bid_best_depth"] = 4
        self.assertEqual(self.route()["quantity"], 4)

    def test_listing_does_not_invent_destination_bid_execution_depth(self):
        self.markets[1]["bid_best_depth"] = 0
        self.assertFalse(self.route()["ready"])
        self.assertTrue(self.route("list")["ready"])

    def test_public_source_price_never_reuses_local_depth(self):
        self.markets[0]["ask_source"] = "public"
        self.markets[0]["ask_orders"] = [{"id": "old-local", "price": 100, "amount": 10000}]
        result = self.result(price_buffer_fraction=.02)
        city = next(row for row in result["cities"] if row["city_id"] == "2004")
        self.assertEqual(city["ask_source"], "public")
        self.assertEqual(city["ask_best_depth"], 0)
        self.assertEqual(city["ask_available_depth"], 0)
        self.assertEqual(city["bid_source"], "local")
        self.assertEqual(city["bid_best_depth"], 80)
        row = result["best_reference_route"]
        self.assertEqual(row["source_price_source"], "public")
        self.assertEqual(row["destination_price_source"], "local")
        self.assertTrue(row["indicative"])
        self.assertFalse(row["ready"])
        self.assertEqual(row["quantity"], 0)
        self.assertIsNone(row["profit"])
        self.assertIsNone(row["cash_required"])
        self.assertAlmostEqual(row["reference_profit_per_unit"], 24.8)
        self.assertAlmostEqual(row["reference_buffered_profit_per_unit"], 22.2)
        self.assertAlmostEqual(row["reference_roi_before_travel"], .222)
        self.assertTrue(any("no order quantities" in note for note in row["notes"]))

    def test_public_exit_price_does_not_fabricate_instant_liquidity(self):
        self.markets[1]["bid_source"] = "public"
        self.markets[1]["bid_orders"] = [{"price": 130, "amount": 9999}]
        self.assertFalse(self.route()["ready"])
        self.assertEqual(self.route()["quantity"], 0)
        self.assertTrue(self.route()["indicative"])
        # A resting destination sell order does not consume destination bids.
        self.assertTrue(self.route("list")["ready"])

    def test_unused_public_sides_leave_local_execution_depth_usable(self):
        self.markets[0]["bid_source"] = "public"
        self.markets[1]["ask_source"] = "public"
        row = self.route()
        self.assertTrue(row["ready"])
        self.assertEqual(row["quantity"], 70)
        self.assertEqual(row["source_price_source"], "local")
        self.assertEqual(row["destination_price_source"], "local")
        self.assertFalse(row["indicative"])

    def test_public_price_only_modes_keep_distinct_reference_fees(self):
        for observed in self.markets:
            observed.update(bid_source="public", ask_source="public", history_seen=None)
        expected = {"instant": (100, 130, 24.8, 100),
                    "list": (100, 149, 39.315, 103.725),
                    "maker": (91, 149, 46.04, 97)}
        for kind, (buy, sell, per_unit, unit_cash) in expected.items():
            with self.subTest(kind=kind):
                row = self.route(kind, travel_cost=10000, price_buffer_fraction=.02)
                self.assertFalse(row["ready"])
                self.assertTrue(row["indicative"])
                self.assertEqual(row["quantity"], 0)
                self.assertEqual(row["buy_price"], buy)
                self.assertEqual(row["sell_price"], sell)
                self.assertIsNone(row["profit"])
                self.assertAlmostEqual(row["reference_profit_per_unit"], per_unit)
                self.assertAlmostEqual(row["reference_buffered_profit_per_unit"], per_unit - sell * .02)
                self.assertAlmostEqual(row["reference_roi_before_travel"], (per_unit - sell * .02) / unit_cash)
                # Fixed travel cannot be apportioned without a real quantity.
                self.assertAlmostEqual(row["reference_profit_per_unit"],
                                       self.route(kind, travel_cost=0)["reference_profit_per_unit"])

    def test_fresh_public_prices_support_conditional_maker_size_with_turnover(self):
        for observed in self.markets:
            observed.update(bid_source="public", ask_source="public", history_seen=None)
        self.positions[key("2004")] = {"own_sales_per_day": 30}
        self.positions[key("1002")] = {"own_sales_per_day": 60}
        row = self.route("maker")
        self.assertTrue(row["ready"])
        self.assertEqual(row["quantity"], 20)
        self.assertFalse(row["indicative"])
        self.assertEqual(row["source_price_source"], "public")
        self.assertEqual(row["destination_price_source"], "public")
        self.assertTrue(any("buy-order fill" in note for note in row["notes"]))
        self.assertFalse(self.route()["ready"])
        self.assertFalse(self.route("list")["ready"])
        self.positions[key("2004")].pop("own_sales_per_day")
        self.assertFalse(self.route("maker")["ready"])
        self.assertTrue(self.route("maker")["indicative"])

    def test_stale_public_prices_remain_dated_unsized_references(self):
        for index, observed in enumerate(self.markets):
            age = 4500 * (index + 1)
            observed.update(bid_source="public", ask_source="public",
                            bid_seen=NOW - age, ask_seen=NOW - age)
        result = self.result()
        self.assertIsNone(result["best_route"])
        self.assertFalse(any(row["ready"] for row in result["routes"]))
        row = result["best_reference_route"]
        self.assertEqual(row["source_age"], 4500)
        self.assertEqual(row["destination_age"], 9000)
        self.assertEqual(row["quantity"], 0)
        self.assertTrue(row["indicative"])
        self.assertIn("Refresh Bridgewatch's sell listings: price is 75 minutes old", row["reasons"])
        city = next(city for city in result["cities"] if city["city_id"] == "2004")
        self.assertEqual(city["ask_seen"], NOW - 4500)
        self.assertEqual(city["ask_age"], 4500)
        self.assertEqual(self.result(route_mode="maker")["best_reference_route"]["kind"], "maker")

    def test_fresh_reference_outranks_a_larger_margin_from_stale_prices(self):
        self.markets[0]["ask_best_depth"] = 0  # Fresh prices, but no executable size.
        self.markets.append(market("3008", 140, 160))
        self.markets[2]["bid_seen"] = NOW - 4500
        result = self.result()
        stale = next(row for row in result["routes"] if row["id"] == "west:instant:2004:3008")
        fresh = next(row for row in result["routes"] if row["id"] == "west:instant:2004:1002")
        self.assertTrue(stale["indicative"] and fresh["indicative"])
        self.assertGreater(stale["reference_buffered_profit_per_unit"], fresh["reference_buffered_profit_per_unit"])
        self.assertEqual(result["best_reference_route"]["id"], fresh["id"])
        ids = [row["id"] for row in result["routes"]]
        self.assertLess(ids.index(fresh["id"]), ids.index(stale["id"]))

    def test_equal_route_values_prefer_the_youngest_required_quote(self):
        self.markets.append(market("4002", 90, 100))
        self.markets[0]["ask_seen"] = NOW - 60
        self.markets[2]["ask_seen"] = NOW - 5
        result = self.result()
        ready = [row for row in result["routes"] if row["ready"] and row["kind"] == "instant"]
        self.assertEqual([row["id"] for row in ready[:2]], ["west:instant:4002:1002", "west:instant:2004:1002"])
        self.assertEqual(ready[0]["buffered_profit"], ready[1]["buffered_profit"])
        self.assertEqual(result["best_route"]["id"], "west:instant:4002:1002")

    def test_invalid_public_timestamp_cannot_become_a_ranked_reference(self):
        self.markets[0]["ask_source"] = "public"
        for stamp in (None, NOW + 500, math.nan):
            with self.subTest(stamp=stamp):
                self.markets[0]["ask_seen"] = stamp
                row = self.route()
                self.assertFalse(row["ready"])
                self.assertFalse(row["indicative"])
                self.assertIsNone(row["reference_profit_per_unit"])
                self.assertIsNone(self.result()["best_reference_route"])
                json.dumps(self.result(), allow_nan=False)

    def test_unknown_provenance_fails_closed_and_missing_price_is_labeled_missing(self):
        self.markets[0]["ask_source"] = "unrecognized"
        row = self.route()
        self.assertFalse(row["ready"])
        self.assertFalse(row["indicative"])
        self.assertTrue(any("unknown price source" in reason for reason in row["reasons"]))
        missing = next(city for city in self.result()["cities"] if city["city_id"] == "5003")
        self.assertEqual(missing["bid_source"], "missing")
        self.assertEqual(missing["ask_source"], "missing")

    def test_reference_route_requires_positive_buffered_unit_economics(self):
        self.markets[0]["ask_source"] = "public"
        row = self.route(price_buffer_fraction=.3)
        self.assertTrue(row["indicative"])
        self.assertLess(row["reference_buffered_profit_per_unit"], 0)
        self.assertIsNone(self.result(price_buffer_fraction=.3)["best_reference_route"])

    def test_each_required_quote_has_independent_age(self):
        self.markets[1]["bid_seen"] = NOW - 300
        self.markets[1]["ask_seen"] = NOW - 1
        row = self.route()
        self.assertFalse(row["ready"])
        self.assertEqual(row["destination_age"], 300)
        self.assertIsNone(self.result()["best_route"])
        self.assertFalse(self.route("list")["ready"])

    def test_unused_stale_quote_does_not_block_instant_route(self):
        self.markets[0]["bid_seen"] = NOW - 300
        self.markets[1]["ask_seen"] = NOW - 300
        self.assertTrue(self.route()["ready"])
        self.assertFalse(self.route("maker")["ready"])

    def test_future_missing_and_nonfinite_timestamps_are_not_fresh(self):
        for stamp in (NOW + 100, None, math.inf, math.nan):
            with self.subTest(stamp=stamp):
                self.markets[0]["ask_seen"] = stamp
                row = self.route()
                self.assertFalse(row["ready"])
                self.assertIsNone(row["source_age"])
                json.dumps(self.result(), allow_nan=False)

    def test_global_holdings_and_pending_include_unobserved_cities(self):
        self.positions[key("2004")] = {"owned_units": 5, "listed_units": 4, "open_buy_units": 3}
        self.positions[key("3005")] = {"owned_units": 20, "listed_units": 10, "open_buy_units": 4}
        result = self.result(max_energy_units=40)
        self.assertEqual(result["inventory"], {
            "owned_units": 25, "listed_units": 14, "available_units": 11,
            "pending_buy_units": 7, "exposure_units": 32,
            "max_units": 40, "remaining_capacity": 8})
        self.assertEqual(self.route(max_energy_units=40)["quantity"], 8)

    def test_listed_stock_is_not_double_counted(self):
        self.positions[key("2004")] = {"owned_units": 5, "listed_units": 5}
        self.assertEqual(self.route(max_energy_units=10)["quantity"], 5)

    def test_foreign_server_and_other_items_do_not_use_budget(self):
        baseline = self.route()["quantity"]
        self.positions[key("2004", item="T4_BAG")] = {"owned_units": 1000000, "open_buy_units": 1000000}
        self.positions[key("2004", server="east")] = {"owned_units": 1000000, "open_buy_units": 1000000}
        foreign = market("1002", 99999, 100000, server="east")
        self.markets.append(foreign)
        self.assertEqual(self.route()["quantity"], baseline)
        self.assertEqual(self.route()["sell_price"], 130)
        self.assertEqual(self.result()["inventory"]["exposure_units"], 0)

    def test_all_energy_quality_stock_counts_but_quote_matching_is_exact(self):
        self.positions[f"west|3005|{ENERGY_ID}|2|0"] = {"owned_units": 8}
        self.assertEqual(self.route(max_energy_units=10)["quantity"], 2)
        self.markets[1]["quality"] = 2
        self.assertFalse(self.route()["ready"])

    def test_free_cash_already_excludes_escrow(self):
        self.positions[key("2004")] = {"open_buy_units": 30, "reserved_silver": 99999}
        row = self.route(free_silver=1010, max_energy_units=100)
        self.assertEqual(row["quantity"], 10)
        self.assertEqual(row["cash_required"], 1010)

    def test_cash_reserve_and_bankroll_bound_fresh_spending(self):
        row = self.route(bankroll=1010, free_silver=500000, reserve_fraction=0)
        self.assertEqual(row["quantity"], 10)
        row = self.route(bankroll=1000, free_silver=500000, reserve_fraction=.1, travel_cost=0)
        self.assertEqual(row["quantity"], 9)
        self.assertLessEqual(row["cash_required"], 900)

    def test_future_sell_listing_fee_is_reserved_upfront(self):
        row = self.route("list", free_silver=1030, travel_cost=0)
        self.assertEqual(row["quantity"], 9)
        self.assertLessEqual(row["cash_required"], 1030)
        self.assertGreater(10 * 100 + 10 * 149 * .025, 1030)

    def test_actual_trip_cost_can_remove_an_apparent_opportunity(self):
        self.assertFalse(self.route(travel_cost=100000)["ready"])
        self.markets[0]["ask_best_depth"] = 1
        self.assertFalse(self.route(travel_cost=30)["ready"])

    def test_buffer_and_return_threshold_gate_suggested_size(self):
        base = self.route(price_buffer_fraction=.02)
        self.assertAlmostEqual(base["profit"] - base["buffered_profit"], base["sale_gross"] * .02)
        self.assertAlmostEqual(base["roi"], base["buffered_profit"] / base["cash_required"])
        for changes in ({"price_buffer_fraction": .3}, {"target_roi": .5}, {"min_trip_profit": 10000}):
            with self.subTest(changes=changes):
                row = self.route(**changes)
                self.assertFalse(row["ready"])
                self.assertEqual(row["quantity"], 0)
                self.assertIsNone(row["profit"])

    def test_missing_or_stale_history_blocks_waiting_not_instant(self):
        self.markets[1]["history_seen"] = NOW - 4 * 86400
        self.assertTrue(self.route()["ready"])
        self.assertFalse(self.route("list")["ready"])
        self.assertFalse(self.route("maker")["ready"])

    def test_explicit_sales_override_takes_priority_and_zero_pauses(self):
        self.positions[key("1002")] = {"own_sales_per_day": 8}
        self.markets[1]["history_seen"] = None
        self.assertEqual(self.route("list")["quantity"], 8)
        self.positions[key("1002")]["own_sales_per_day"] = 0
        self.assertFalse(self.route("list")["ready"])

    def test_waiting_stock_target_deducts_global_owned_and_pending(self):
        self.positions[key("1002")] = {"own_sales_per_day": 20, "owned_units": 4, "listed_units": 3}
        self.positions[key("3005")] = {"owned_units": 5, "open_buy_units": 3}
        self.assertEqual(self.route("list")["quantity"], 8)

    def test_logged_turnover_requires_elapsed_time_and_execution_count(self):
        self.markets[1]["history_seen"] = None
        position = {"execution_sales_per_day": 11, "execution_observation_days": 1.1,
                    "timestamped_sale_executions": 3}
        self.positions[key("1002")] = position
        self.assertEqual(self.route("list")["quantity"], 11)
        position["timestamped_sale_executions"] = 2
        self.assertFalse(self.route("list")["ready"])
        position["timestamped_sale_executions"] = 3
        position["execution_observation_days"] = .5
        self.assertFalse(self.route("list")["ready"])

    def test_order_prices_never_cross_opposite_quote(self):
        self.markets[0]["bid"] = 99
        self.assertFalse(self.route("maker")["ready"])
        self.markets[1]["bid"] = 149
        self.assertFalse(self.route("list")["ready"])

    def test_matching_own_orders_are_not_outbid_or_undercut(self):
        self.markets[0]["open_orders"] = [{"side": "buy", "unit_price": 90, "remaining_quantity": 10}]
        self.markets[1]["open_orders"] = [{"side": "sell", "unit_price": 150, "remaining_quantity": 10}]
        row = self.route("maker")
        self.assertTrue(row["ready"])
        self.assertEqual(row["buy_price"], 90)
        self.assertEqual(row["sell_price"], 150)

    def test_own_listings_and_bids_are_not_executable_external_depth(self):
        self.markets[0]["ask_best_depth"] = 10
        self.markets[1]["bid_best_depth"] = 12
        self.markets[0]["open_orders"] = [{"side": "sell", "unit_price": 100, "remaining_quantity": 4}]
        self.markets[1]["open_orders"] = [{"side": "buy", "unit_price": 130, "remaining_quantity": 8}]
        self.assertEqual(self.route()["quantity"], 4)

    def test_route_alternatives_do_not_compete_with_each_other(self):
        self.markets.append(market("3008", 131, 151))
        a = self.route(free_silver=1010)
        b = self.route(destination="3008", free_silver=1010)
        self.assertEqual(a["quantity"], 10)
        self.assertEqual(b["quantity"], 10)
        self.assertTrue(any("alternatives" in note for note in self.result()["notices"]))

    def test_brecilien_uses_confirmed_city_id_and_configured_trip_cost(self):
        self.markets.append(market("5003", 140, 160, buy_units=5))
        row = self.route(destination="5003", travel_cost=25)
        self.assertEqual(row["destination_city"], "Brecilien")
        self.assertEqual(row["destination_key"], key("5003"))
        self.assertTrue(row["ready"])
        self.assertEqual(row["quantity"], 5)
        self.assertEqual(row["travel_cost"], 25)
        self.assertAlmostEqual(row["profit"], 5 * (140 * .96 - 100) - 25)
        self.positions[key("5003")] = {"owned_units": 3, "open_buy_units": 1}
        self.assertEqual(self.route(destination="5003", max_energy_units=6)["quantity"], 2)

    def test_best_route_respects_selected_kind(self):
        result = self.result(route_mode="maker")
        self.assertEqual(result["best_route"]["kind"], "maker")
        self.assertEqual(len(result["routes"]), 108)
        self.assertEqual(len({row["id"] for row in result["routes"]}), 108)
        self.assertEqual(sum(row["same_city"] for row in result["routes"]), 18)
        self.assertEqual(len(result["cities"]), 6)

    def test_empty_state_does_not_fabricate_quotes_or_size(self):
        result = build_arbitrage([], {}, self.settings, NOW)
        self.assertEqual(len(result["cities"]), 6)
        self.assertIsNone(result["best_route"])
        self.assertTrue(all(row["quantity"] == 0 for row in result["routes"]))
        self.assertTrue(all(city["bid"] is None and city["ask"] is None for city in result["cities"]))

    def test_invalid_inputs_fail_closed_and_output_is_json_safe(self):
        for changes in ({"free_silver": math.inf}, {"travel_cost": None}, {"tick_size": .5}):
            with self.subTest(changes=changes):
                result = self.result(**changes)
                self.assertIsNone(result["best_route"])
                self.assertFalse(any(row["ready"] for row in result["routes"]))
                json.dumps(result, allow_nan=False)
        self.positions[key("2004")] = {"owned_units": "bad"}
        self.assertFalse(self.route()["ready"])

    def test_engine_does_not_modify_observations_or_positions(self):
        originals = copy.deepcopy((self.markets, self.positions, self.settings))
        self.result()
        self.assertEqual((self.markets, self.positions, self.settings), originals)

    def test_dedicated_setting_validation(self):
        saved = validate_arb_settings({"free_silver": 1000}, {"server": "east", "max_energy_units": 120})
        self.assertEqual(set(saved), set(DEFAULT_ARB_SETTINGS))
        self.assertEqual(saved["server"], "east")
        self.assertEqual(saved["max_energy_units"], 120)
        for changes in ({"free_silver": 5}, {"max_energy_units": 1.2}, {"max_energy_units": True},
                        {"travel_cost": -1}, {"travel_cost": math.nan}, {"server": "bad"},
                        {"route_mode": "bad"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                validate_arb_settings({}, changes)


if __name__ == "__main__":
    unittest.main()
