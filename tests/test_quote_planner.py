"""Economic, sizing, and data-quality checks for the local maker workbench."""
import copy
import json
import unittest

from siphoned.arb import ARB_CITIES, DEFAULT_ARB_SETTINGS, build_arbitrage
from siphoned.engine import DEFAULT_SETTINGS
from siphoned.quote_planner import (DEFAULT_QUOTE_SETTINGS, maximum_buy_price,
                           minimum_sell_price, minimum_symmetric_quotes,
                           validate_quote_settings)
from test_arb import NOW, key, market


def history(**changes):
    return {"lookback_days": 28, "start": NOW - 28 * 86400, "end": NOW,
            "anchor_price": 150, "volatility_daily": .1,
            "observed_days": 28, "expected_days": 28, "return_count": 27,
            "latest": NOW - 3600, "volatility_latest": NOW - 3600,
            "coverage": 1, "source": "community API", "notes": [],
            "series": [{"day": NOW - 86400, "avg_price": 150, "item_count": 100}],
            **changes}


class QuotePlannerTests(unittest.TestCase):
    def setUp(self):
        self.markets = [market("2004", 100, 200), market("1002", 170, 240)]
        self.positions = {key("2004"): {"own_sales_per_day": 40}}
        self.settings = {"bankroll": 100000, "free_silver": 100000,
                         "reserve_fraction": 0, "target_roi": 0,
                         "price_buffer_fraction": 0, "travel_cost": 12345,
                         "max_energy_units": 500, "route_mode": "maker"}

    def result(self, **changes):
        return build_arbitrage(self.markets, self.positions,
                               {**self.settings, **changes}, NOW)

    def planner(self, profile=None, **changes):
        if profile is not None:
            self.markets[0]["quote_settings"] = profile
        return next(row for row in self.result(**changes)["quote_planners"]
                    if row["city_id"] == "2004")

    def test_default_workbench_reuses_the_canonical_local_route_and_fee_model(self):
        result = self.result()
        self.assertEqual(len(result["quote_planners"]), len(ARB_CITIES))
        self.assertEqual(len(result["routes"]), 108)
        planner = next(p for p in result["quote_planners"] if p["city_id"] == "2004")
        route = next(r for r in result["routes"] if r["same_city"] and r["kind"] == "maker"
                     and r["source_city_id"] == "2004")
        self.assertEqual(planner["settings"], DEFAULT_QUOTE_SETTINGS)
        self.assertEqual(planner["route"], route)
        self.assertEqual((route["buy_price"], route["sell_price"], route["quantity"]), (101, 199, 20))
        self.assertEqual(route["travel_cost"], 0)
        self.assertAlmostEqual(route["buy_setup_fee"], 50.5)
        self.assertAlmostEqual(route["sell_setup_fee"], 99.5)
        self.assertAlmostEqual(route["sales_tax"], 159.2)
        self.assertAlmostEqual(route["cash_required"], 2170)
        self.assertAlmostEqual(route["profit"], 1650.8)
        self.assertEqual(planner["paired_buy_quantity"], route["quantity"])
        self.assertEqual(planner["paired_sell_quantity"], 0)
        self.assertEqual(planner["paired_cash_required"], route["cash_required"])
        self.assertNotIn("config", planner)
        self.assertNotIn("sell_valid", planner)
        json.dumps(result, allow_nan=False)

    def test_offsets_round_to_ticks_and_own_best_hold_is_optional(self):
        profile = {"buy_offset": 7, "sell_offset": 11}
        planner = self.planner(profile, tick_size=5)
        self.assertEqual((planner["buy_price"], planner["sell_price"]), (110, 185))
        self.assertEqual((planner["buy_competitiveness"], planner["sell_competitiveness"]),
                         ("improves", "improves"))
        self.markets[0]["open_orders"] = [
            {"side": "buy", "unit_price": 100, "remaining_quantity": 3},
            {"side": "sell", "unit_price": 200, "remaining_quantity": 2}]
        held = self.planner(profile, tick_size=5)
        self.assertEqual((held["buy_price"], held["sell_price"]), (100, 200))
        self.assertEqual((held["buy_competitiveness"], held["sell_competitiveness"]), ("joins", "joins"))
        moved = self.planner({**profile, "hold_own_best": False}, tick_size=5)
        self.assertEqual((moved["buy_price"], moved["sell_price"]), (110, 185))

    def test_tight_quotes_are_smallest_fee_and_roi_feasible_competitive_pair(self):
        planner = self.planner({"pricing_mode": "tight", "min_profit_per_unit": 2},
                               target_roi=.05, price_buffer_fraction=.02)
        self.assertTrue(planner["route"]["ready"])
        self.assertEqual((planner["buy_price"], planner["sell_price"]), (137, 163))
        self.assertEqual(planner["minimum_spread"], 26)
        self.assertEqual(planner["quote_midpoint"], planner["market_midpoint"])
        self.assertGreaterEqual(planner["route"]["buffered_profit_per_unit"], 2)
        self.assertGreaterEqual(planner["route"]["roi"], .05)
        # Tightening by one tick per side would fail the requested return.
        narrower_profit = 162 * (1 - .04 - .025 - .02) - 138 * 1.025
        narrower_cash = 138 * 1.025 + 162 * .025
        self.assertLess(narrower_profit / narrower_cash, .05)

    def test_tight_mode_reports_infeasible_without_passive_or_crossed_substitute(self):
        self.markets[0].update(bid=100, ask=110)
        planner = self.planner({"pricing_mode": "tight"}, target_roi=.2, setup_fee=0, tax_rate=0)
        self.assertFalse(planner["route"]["ready"])
        self.assertIsNone(planner["buy_price"])
        self.assertIsNone(planner["sell_price"])
        self.assertTrue(any("improve both" in reason for reason in planner["errors"]))

    def test_midpoint_width_rounds_outward_and_manual_center_does_not_change_market_midpoint(self):
        planner = self.planner({"pricing_mode": "midpoint", "anchor_mode": "manual",
                                "midpoint_override": 151.25, "spread": 40}, tick_size=5)
        self.assertTrue(planner["route"]["ready"])
        self.assertEqual((planner["buy_price"], planner["sell_price"]), (130, 175))
        self.assertEqual(planner["market_midpoint"], 150)
        self.assertEqual(planner["anchor_price"], 151.25)
        self.assertEqual(planner["quote_midpoint"], 152.5)
        self.assertEqual(planner["quote_spread"], 45)
        default_width = self.planner({"pricing_mode": "midpoint"}, tick_size=5)
        self.assertEqual((default_width["buy_price"], default_width["sell_price"]), (105, 195))

    def test_manual_quotes_fail_closed_for_tick_resting_and_self_cross_constraints(self):
        cases = [(205, 210, "below the current ask"), (110, 95, "above the current bid"),
                 (150, 150, "below the sell quote"), (110.5, 180, "align")]
        for buy, sell, reason in cases:
            with self.subTest(buy=buy, sell=sell):
                planner = self.planner({"pricing_mode": "manual", "manual_buy": buy, "manual_sell": sell})
                self.assertFalse(planner["route"]["ready"])
                self.assertEqual(planner["route"]["quantity"], 0)
                self.assertTrue(any(reason in error for error in planner["errors"]))
        self.markets[0].update(bid=200, ask=100)
        crossed = self.planner({"pricing_mode": "manual", "manual_buy": 90, "manual_sell": 210})
        self.assertFalse(crossed["route"]["ready"])
        self.assertEqual(crossed["sell_now_quantity"], 0)
        self.assertTrue(any("crossed" in error for error in crossed["errors"]))

    def test_unit_margin_and_roi_are_enforced_after_buffer_with_explicit_inheritance(self):
        profile = {"pricing_mode": "manual", "manual_buy": 110, "manual_sell": 130,
                   "min_profit_per_unit": 4}
        too_small = self.planner(profile, price_buffer_fraction=.04)
        self.assertIsNone(too_small["settings"]["price_buffer_fraction"])
        self.assertEqual(too_small["effective_settings"]["price_buffer_fraction"], .04)
        self.assertFalse(too_small["route"]["ready"])
        self.assertAlmostEqual(too_small["route"]["reference_buffered_profit_per_unit"], 3.6)
        self.assertTrue(any("per unit" in reason for reason in too_small["route"]["reasons"]))
        low_roi = self.planner({**profile, "price_buffer_fraction": 0}, target_roi=.1)
        self.assertFalse(low_roi["route"]["ready"])
        accepted = self.planner({**profile, "price_buffer_fraction": 0, "target_roi": .05}, target_roi=.1)
        self.assertTrue(accepted["route"]["ready"])
        self.assertAlmostEqual(accepted["route"]["buffered_profit_per_unit"], 8.8)
        self.assertEqual(self.settings["target_roi"], 0)

    def test_capital_sizing_can_exceed_turnover_without_claiming_faster_fills(self):
        turnover = self.planner()
        capital = self.planner({"sizing_mode": "capital"})
        self.assertEqual(turnover["route"]["quantity"], 20)
        self.assertEqual(capital["turnover_quantity"], 20)
        self.assertEqual(capital["capital_max_quantity"], 500)
        self.assertEqual(capital["route"]["quantity"], 500)
        self.assertEqual(capital["rate_per_day"], 20)
        self.assertEqual(capital["route"]["estimated_days"], 25)
        self.assertTrue(any("turnover does not reduce" in note for note in capital["notes"]))

    def test_capital_uses_real_cash_reserve_bankroll_and_future_sale_setup_fee(self):
        planner = self.planner({"sizing_mode": "capital"}, bankroll=10000,
                               free_silver=1000000, reserve_fraction=.1)
        self.assertEqual(planner["route"]["quantity"], 82)  # 9000 / 108.5, whole units.
        self.assertAlmostEqual(planner["route"]["cash_required"], 8897)
        self.assertEqual(planner["capital_max_quantity"], 82)
        smaller_wallet = self.planner({"sizing_mode": "capital"}, bankroll=10000,
                                      free_silver=5000, reserve_fraction=.1)
        self.assertEqual(smaller_wallet["route"]["quantity"], 36)
        self.assertLessEqual(smaller_wallet["route"]["cash_required"], 4000)
        self.assertGreater((smaller_wallet["route"]["quantity"] + 1) * 108.5, 4000)

    def test_capital_respects_pooled_holdings_pending_buys_and_other_quality_exposure(self):
        self.positions[key("2004")].update(owned_units=20, listed_units=5, open_buy_units=4)
        self.positions[key("1002")] = {"owned_units": 10}
        self.positions[key("5003").replace("|1|0", "|2|0")] = {"owned_units": 7, "open_buy_units": 3}
        self.positions[key("2004", server="east")] = {"owned_units": 999999}
        self.positions[key("2004", item="T4_BAG")] = {"owned_units": 999999}
        planner = self.planner({"sizing_mode": "capital"}, max_energy_units=100)
        self.assertEqual(planner["route"]["quantity"], 56)
        self.assertEqual(planner["available_sell_units"], 15)
        self.assertEqual(self.result(max_energy_units=100)["inventory"]["exposure_units"], 44)

    def test_capital_unknown_or_explicit_zero_turnover_has_no_invented_fill_time(self):
        self.markets[0]["history_seen"] = None
        for own_rate, expected in ((None, None), (0, 0)):
            with self.subTest(own_rate=own_rate):
                self.positions[key("2004")]["own_sales_per_day"] = own_rate
                planner = self.planner({"sizing_mode": "capital"})
                self.assertTrue(planner["route"]["ready"])
                self.assertEqual(planner["rate_per_day"], expected)
                self.assertIsNone(planner["route"]["estimated_days"])
                self.assertEqual(planner["turnover_quantity"], None if own_rate is None else 0)
                self.assertTrue(any("fill time is unknown" in note for note in planner["notes"]))
                conservative = self.planner({"sizing_mode": "turnover"})
                self.assertFalse(conservative["route"]["ready"])

    def test_market_share_override_affects_public_proxy_not_own_or_logged_rates(self):
        self.positions = {}
        profile = {"market_share": .08}
        public = self.planner(profile)
        self.assertEqual(public["turnover_source"], "public_history")
        self.assertEqual(public["rate_per_day"], 400)
        self.positions[key("2004")] = {"own_sales_per_day": 40}
        own = self.planner(profile)
        self.assertEqual((own["turnover_source"], own["rate_per_day"]), ("own_estimate", 20))
        self.positions[key("2004")] = {"execution_sales_per_day": 60,
            "execution_observation_days": 2, "timestamped_sale_executions": 3}
        logged = self.planner(profile)
        self.assertEqual((logged["turnover_source"], logged["rate_per_day"]), ("logged_executions", 30))

    def test_city_profile_changes_only_its_local_maker_scenario(self):
        before = {row["id"]: row for row in self.result()["routes"]}
        self.markets[0]["quote_settings"] = {"pricing_mode": "manual", "manual_buy": 120,
            "manual_sell": 180, "sizing_mode": "capital", "target_roi": .1, "market_share": .2}
        after = self.result()["routes"]
        changed = [row["id"] for row in after if row != before[row["id"]]]
        self.assertEqual(changed, ["west:maker:2004:2004"])
        self.assertEqual(self.settings["travel_cost"], 12345)

    def test_public_quote_plans_have_no_executable_depth_and_original_staleness_still_blocks(self):
        self.markets[0].update(bid_source="public", ask_source="public")
        self.markets[0]["quote_history"] = history()
        planner = self.planner({"sizing_mode": "capital"})
        self.assertTrue(planner["route"]["ready"])
        city = next(c for c in self.result()["cities"] if c["city_id"] == "2004")
        self.assertEqual((city["bid_best_depth"], city["ask_best_depth"]), (0, 0))
        self.assertEqual(planner["route"]["source_price_source"], "public")
        self.markets[0]["bid_seen"] = NOW - 121
        stale = self.planner()
        self.assertFalse(stale["route"]["ready"])
        self.assertEqual(stale["route"]["source_age"], 121)
        self.assertEqual(stale["sell_now_quantity"], 0)

    def test_history_anchor_uses_selected_window_without_market_substitution(self):
        self.markets[0]["quote_history"] = history(anchor_price=160)
        profile = {"pricing_mode": "midpoint", "anchor_mode": "history", "spread": 20}
        planner = self.planner(profile)
        self.assertEqual(planner["market_midpoint"], 150)
        self.assertEqual((planner["buy_price"], planner["sell_price"]), (150, 170))
        self.assertEqual(planner["anchor_source"], "history")
        self.assertEqual(planner["history"]["series"], self.markets[0]["quote_history"]["series"])
        self.assertTrue(any("sell orders" in note and "proxy" in note for note in planner["notes"]))
        mismatched = self.planner({**profile, "history_days": 60})
        self.assertFalse(mismatched["route"]["ready"])
        self.assertTrue(any("lookback" in error for error in mismatched["errors"]))
        self.markets[0]["quote_history"] = history(anchor_price=None)
        missing = self.planner(profile)
        self.assertIsNone(missing["anchor_price"])
        self.assertIsNone(missing["buy_price"])
        self.assertFalse(missing["route"]["ready"])
        self.markets[0]["quote_history"] = history(latest=NOW - 49 * 3600)
        stale = self.planner(profile)
        self.assertFalse(stale["route"]["ready"])
        self.assertTrue(any("too old" in error for error in stale["errors"]))

    def test_improve_and_manual_ignore_irrelevant_missing_or_stale_center_controls(self):
        for method in ("improve", "manual"):
            for anchor_mode in ("history", "manual"):
                with self.subTest(method=method, anchor_mode=anchor_mode):
                    self.markets[0]["quote_history"] = history(anchor_price=None, latest=NOW - 100 * 86400)
                    planner = self.planner({"pricing_mode": method, "anchor_mode": anchor_mode,
                        "manual_buy": 110, "manual_sell": 180, "midpoint_override": None,
                        "history_days": 60})
                    self.assertTrue(planner["route"]["ready"], planner["route"]["reasons"])
                    self.assertEqual(planner["errors"], [])
                    self.assertIsNone(planner["anchor_price"])
                    self.assertEqual(planner["anchor_source"], "unavailable")

    def test_volatility_full_width_scales_with_horizon_and_respects_fee_floor(self):
        self.markets[0]["quote_history"] = history()
        planner = self.planner({"pricing_mode": "volatility", "volatility_horizon_days": 4})
        self.assertTrue(planner["route"]["ready"])
        self.assertAlmostEqual(planner["volatility_width"], 60)
        self.assertEqual((planner["buy_price"], planner["sell_price"]), (120, 180))
        self.assertEqual(planner["quote_spread"], 60)
        self.markets[0]["quote_history"] = history(volatility_daily=0, return_count=3)
        zero_sigma = self.planner({"pricing_mode": "volatility"})
        self.assertTrue(zero_sigma["route"]["ready"])
        self.assertEqual(zero_sigma["volatility_width"], 0)
        self.assertEqual(zero_sigma["quote_spread"], zero_sigma["minimum_spread"])
        self.assertGreater(zero_sigma["route"]["buffered_profit_per_unit"], 0)

    def test_volatility_cannot_reuse_saved_width_on_missing_returns_or_stale_sigma(self):
        self.positions[key("2004")].update(owned_units=10)
        profile = {"pricing_mode": "volatility", "spread": 80, "sizing_mode": "capital"}
        invalid = [history(return_count=2), history(volatility_daily=None),
                   history(volatility_latest=None), history(volatility_latest=NOW - 25 * 86400),
                   history(volatility_latest=NOW + 100), history(latest=NOW - 49 * 3600)]
        for data in invalid:
            with self.subTest(history=data):
                self.markets[0]["quote_history"] = data
                planner = self.planner(profile)
                self.assertFalse(planner["route"]["ready"])
                self.assertIsNone(planner["buy_price"])
                self.assertIsNone(planner["sell_price"])
                self.assertIsNone(planner["volatility_width"])
                self.assertEqual(planner["sell_now_quantity"], 0)
                self.assertEqual(planner["paired_buy_quantity"], 0)

    def test_behind_quotes_are_labeled_without_inventing_fill_probability(self):
        self.markets[0]["quote_history"] = history()
        planner = self.planner({"pricing_mode": "volatility", "volatility_multiplier": 2,
                                "volatility_horizon_days": 4})
        self.assertTrue(planner["route"]["ready"])
        self.assertEqual((planner["buy_competitiveness"], planner["sell_competitiveness"]), ("behind", "behind"))
        self.assertTrue(any("does not predict fills" in note for note in planner["notes"]))

    def test_held_stock_sales_ignore_new_buy_headroom_and_missing_turnover_but_reserve_setup_cash(self):
        self.positions[key("2004")] = {"owned_units": 25, "listed_units": 5, "open_buy_units": 20}
        self.markets[0]["history_seen"] = None
        before = copy.deepcopy(self.positions)
        planner = self.planner({}, max_energy_units=30, bankroll=1000, free_silver=20)
        self.assertFalse(planner["route"]["ready"])
        self.assertEqual(planner["available_sell_units"], 20)
        self.assertEqual(planner["sell_setup_cash_max"], 4)
        self.assertEqual(planner["sell_now_quantity"], 4)
        self.assertEqual(planner["paired_sell_quantity"], 4)
        self.assertEqual(planner["paired_buy_quantity"], 0)
        self.assertAlmostEqual(planner["paired_cash_required"], 19.9)
        self.assertEqual(self.positions, before)
        no_fee = self.planner({}, max_energy_units=30, bankroll=1000, free_silver=0, setup_fee=0)
        self.assertEqual(no_fee["sell_now_quantity"], 20)
        self.assertEqual(no_fee["paired_cash_required"], 0)

    def test_valid_manual_sell_can_list_held_stock_without_a_buy_quote(self):
        self.positions[key("2004")].update(owned_units=12, listed_units=2, open_buy_units=5)
        planner = self.planner({"pricing_mode": "manual", "manual_buy": None, "manual_sell": 180,
                                "anchor_mode": "manual", "midpoint_override": None})
        self.assertFalse(planner["route"]["ready"])
        self.assertEqual(planner["available_sell_units"], 10)
        self.assertEqual(planner["sell_now_quantity"], 10)
        self.assertEqual(planner["paired_buy_quantity"], 0)
        self.assertEqual(planner["paired_cash_required"], 45)
        self.markets[0]["ask_seen"] = NOW - 121
        stale = self.planner()
        self.assertEqual(stale["sell_now_quantity"], 0)

    def test_unknown_quote_provenance_cannot_authorize_held_stock_listings(self):
        self.positions[key("2004")].update(owned_units=10)
        self.markets[0]["ask_source"] = "unverified"
        planner = self.planner({"sizing_mode": "capital"})
        self.assertFalse(planner["route"]["ready"])
        self.assertEqual(planner["available_sell_units"], 10)
        self.assertEqual(planner["sell_now_quantity"], 0)
        self.assertIsNone(planner["sell_setup_cash_max"])

    def test_paired_quotes_prioritize_existing_stock_and_share_one_cash_budget(self):
        self.positions[key("2004")].update(owned_units=20)
        planner = self.planner({"sizing_mode": "capital"}, bankroll=1000, free_silver=1000)
        self.assertEqual(planner["route"]["quantity"], 9)
        self.assertEqual(planner["sell_now_quantity"], 20)
        self.assertEqual((planner["paired_buy_quantity"], planner["paired_sell_quantity"]), (8, 20))
        self.assertAlmostEqual(planner["paired_cash_required"], 967.5)
        self.assertLessEqual(planner["paired_cash_required"], 1000)
        self.assertGreater(9 * 108.5 + 20 * 199 * .025, 1000)

    def test_paired_buy_is_zero_if_listing_reservation_breaks_minimum_batch_profit(self):
        self.positions[key("2004")].update(owned_units=20)
        planner = self.planner({"sizing_mode": "capital"}, bankroll=1000, free_silver=1000,
                               min_trip_profit=700)
        self.assertTrue(planner["route"]["ready"])
        self.assertGreater(planner["route"]["buffered_profit"], 700)
        self.assertEqual(planner["route"]["quantity"], 9)
        self.assertEqual(planner["paired_buy_quantity"], 0)
        self.assertEqual(planner["paired_sell_quantity"], 20)
        self.assertAlmostEqual(planner["paired_cash_required"], 99.5)
        self.assertTrue(any("minimum batch profit" in note for note in planner["notes"]))

    def test_invalid_profiles_fail_closed_and_remain_json_safe(self):
        invalid = [0, "", [], {"spread": float("nan")}, {"history_days": True},
                   {"pricing_mode": "optimal"}, {"manual_buy": -1}, {"bankroll": 1000000}]
        self.positions[key("2004")].update(owned_units=10)
        for profile in invalid:
            with self.subTest(profile=profile):
                self.markets[0]["quote_settings"] = profile
                planner = self.planner()
                self.assertFalse(planner["route"]["ready"])
                self.assertEqual(planner["sell_now_quantity"], 0)
                self.assertTrue(planner["errors"])
                json.dumps(self.result(), allow_nan=False)


class QuoteBoundsTests(unittest.TestCase):
    def test_tick_bounds_match_exhaustive_feasible_prices_after_every_fee_and_buffer(self):
        cases = [(.025, .04, .02, .05, 3, 1), (0, 0, 0, 0, 0, 5), (.1, .08, .04, .2, 5, 5)]
        for setup, tax, buffer, roi, margin, tick in cases:
            with self.subTest(fees=(setup, tax, buffer), roi=roi, margin=margin, tick=tick):
                cfg = {**DEFAULT_SETTINGS, **DEFAULT_ARB_SETTINGS, "setup_fee": setup, "tax_rate": tax,
                       "price_buffer_fraction": buffer, "target_roi": roi, "tick_size": tick}
                def feasible(buy, sell):
                    profit = sell * (1 - tax - setup - buffer) - buy * (1 + setup)
                    cash = buy * (1 + setup) + sell * setup
                    return (0 < buy < sell and profit > 0 and profit + 1e-8 >= margin
                            and profit + 1e-8 >= roi * cash)
                sells = [s for s in range(tick, 1001, tick) if feasible(100, s)]
                buys = [b for b in range(tick, 250, tick) if feasible(b, 250)]
                pairs = [(b, 300 - b) for b in range(tick, 150, tick) if feasible(b, 300 - b)]
                self.assertEqual(minimum_sell_price(100, cfg, margin), min(sells))
                self.assertEqual(maximum_buy_price(250, cfg, margin), max(buys))
                self.assertEqual(minimum_symmetric_quotes(150, cfg, margin), pairs[-1])

    def test_profile_validation_preserves_null_inheritance_and_enforces_numeric_bounds(self):
        result = validate_quote_settings({"buy_offset": 7, "target_roi": .1}, {"target_roi": None})
        self.assertEqual(result["buy_offset"], 7)
        self.assertIsNone(result["target_roi"])
        self.assertEqual(result["history_days"], 28)
        invalid = [{"history_days": 0}, {"history_days": 366}, {"history_days": 1.5},
                   {"volatility_multiplier": 11}, {"volatility_horizon_days": 0},
                   {"market_share": 1.01}, {"hold_own_best": 1}, {"buy_offset": True},
                   {"target_roi": float("inf")}, {"manual_sell": 0}, {"spread": -1},
                   {"buy_offset": None}, [], None]
        for change in invalid:
            with self.subTest(change=change):
                with self.assertRaises(ValueError):
                    validate_quote_settings({}, change)
        with self.assertRaises(ValueError):
            validate_quote_settings([], {})


if __name__ == "__main__":
    unittest.main()
