"""Money, focus, return handling, and liquidity checks for hide refining."""
import copy
import json
import unittest

from siphoned.refining import (DEFAULT_REFINING_SETTINGS, RECIPES, REQUIRED_ITEMS,
                      build_refining, city_details, focus_cost,
                      validate_refining_settings)


NOW = 1_792_800_000


def history(**changes):
    return {"lookback_days": 14, "total_volume": 1400000, "coverage": 1,
            "observed_days": 14, "expected_days": 14, "return_count": 13,
            "volatility_daily": .01, "latest": NOW - 3600,
            "volatility_latest": NOW - 3600, **changes}


def market(city, item, bid, ask, source="local", **changes):
    return {"city_id": city, "item_id": item, "bid": bid, "ask": ask,
            "bid_seen": NOW - 10, "ask_seen": NOW - 10,
            "bid_source": source, "ask_source": source,
            "bid_depth_source": source, "ask_depth_source": source,
            "bid_orders": [{"price": bid, "amount": 10000, "seen": NOW - 10}],
            "ask_orders": [{"price": ask, "amount": 10000, "seen": NOW - 10}],
            "history": history(), **changes}


class RefiningTests(unittest.TestCase):
    def setUp(self):
        self.settings = {"enabled_cities": ["2004", "3008", "1002"],
                         "buy_city": "2004", "refine_city": "3008", "sell_city": "1002",
                         "min_tier": 4, "max_tier": 4, "max_enchantment": 0,
                         "cash_budget": 100000, "max_output_units": 10,
                         "station_fees": {"3008": 1000}}
        self.markets = [market("2004", "T4_HIDE", 90, 100),
                        market("2004", "T3_LEATHER", 70, 80),
                        market("3008", "T4_HIDE", 90, 100),
                        market("3008", "T3_LEATHER", 70, 80),
                        market("1002", "T4_LEATHER", 300, 320)]

    def result(self, **changes):
        return build_refining(self.markets, {**self.settings, **changes}, NOW)

    def plan(self, **changes):
        return self.result(**changes)["plans"][0]

    def test_recipe_chain_and_enchantment_ids_match_dump(self):
        self.assertEqual(len(RECIPES), 27)
        self.assertEqual(len(REQUIRED_ITEMS), 54)
        t4 = next(r for r in RECIPES if r["item_id"] == "T4_LEATHER_LEVEL4@4")
        self.assertEqual((t4["hide_id"], t4["hide_quantity"], t4["lower_id"]),
                         ("T4_HIDE_LEVEL4@4", 2, "T3_LEATHER"))
        t8 = next(r for r in RECIPES if r["item_id"] == "T8_LEATHER_LEVEL4@4")
        self.assertEqual((t8["lower_id"], t8["base_focus"], t8["item_value"]),
                         ("T7_LEATHER_LEVEL4@4", 4714, 4096))
        self.assertEqual(next(r for r in RECIPES if r["tier"] == 2)["lower_id"], None)

    def test_city_bonus_is_production_bonus_not_direct_return(self):
        cfg = validate_refining_settings({}, {})
        martlock = city_details("3008", cfg)
        other = city_details("5003", cfg)
        self.assertAlmostEqual(martlock["return_rate_without_focus"], .58 / 1.58)
        self.assertAlmostEqual(martlock["return_rate"], 1.17 / 2.17)
        self.assertAlmostEqual(other["return_rate"], .77 / 1.77)
        custom = city_details("3008", validate_refining_settings({}, {"city_bonus_overrides": {"3008": 0}, "daily_bonus": .2}))
        self.assertAlmostEqual(custom["return_rate"], .79 / 1.79)
        self.assertAlmostEqual(custom["return_rate_without_focus"], .2 / 1.2)

    def test_focus_cross_tier_and_own_tier_efficiency(self):
        r = next(r for r in RECIPES if r["item_id"] == "T4_LEATHER")
        self.assertEqual(focus_cost(r, {str(t): 0 for t in range(4, 9)}), 54)
        self.assertEqual(focus_cost(r, {str(t): 100 for t in range(4, 9)}), 54 / 16)
        self.assertAlmostEqual(focus_cost(r, {"4": 0, "5": 100, "6": 0, "7": 0, "8": 0}), 54 * 2 ** -.3)
        r2 = next(r for r in RECIPES if r["tier"] == 2)
        self.assertEqual(focus_cost(r2, {str(t): 100 for t in range(4, 9)}), 18)

    def test_default_sell_returns_is_all_cash_without_hidden_recycling(self):
        p = self.plan()
        r = 1.17 / 2.17
        self.assertTrue(p["ready"])
        self.assertEqual(p["quantity"], 10)
        self.assertEqual(p["output"]["quantity"], 10)
        self.assertEqual(p["focus_used"], 540)
        self.assertEqual(p["material_cost"], 2800)
        self.assertEqual([q["quantity"] for q in p["inputs"]], [20, 10])
        self.assertAlmostEqual(p["station_fee"], 180)
        self.assertAlmostEqual(p["sale_revenue"], 2880)
        self.assertAlmostEqual(p["return_sale_revenue"], 10 * r * 250 * .96)
        self.assertEqual(p["retained_material_value"], 0)
        expected = 2880 + 10 * r * 250 * .96 - 2800 - 180
        self.assertAlmostEqual(p["cash_profit"], expected)
        self.assertEqual(p["economic_profit"], p["cash_profit"])
        self.assertAlmostEqual(p["buffer_amount"], (3000 + 10 * r * 250) * .02)
        self.assertAlmostEqual(p["profit_per_focus"], (expected - p["buffer_amount"]) / 540)
        self.assertEqual(p["capital_required"], 2980)

    def test_incremental_focus_value_compares_same_batch_after_tax_and_buffer(self):
        p = self.plan()
        difference = (1.17 / 2.17 - .58 / 1.58) * 250 * .94 * 10
        self.assertAlmostEqual(p["incremental_focus_profit"], difference)
        self.assertAlmostEqual(p["incremental_profit_per_focus"], difference / 540)
        self.assertAlmostEqual(p["without_focus_profit"] + difference, p["profit_after_buffer"])

    def test_focus_value_is_total_profit_when_refining_without_focus_loses(self):
        # Without focus this batch loses silver, so the alternative to spending
        # focus is not refining at all: focus earns the whole profit, not the
        # larger return-rate difference.
        self.markets[-1].update(bid=200, bid_orders=[{"price": 200, "amount": 10000, "seen": NOW - 10}])
        p = self.plan()
        gain = (1.17 / 2.17 - .58 / 1.58) * 250 * .94 * 10
        self.assertTrue(p["ready"], p["reasons"])
        self.assertLess(p["without_focus_profit"], 0)
        self.assertLess(p["profit_after_buffer"], gain)
        self.assertAlmostEqual(p["without_focus_profit"], p["profit_after_buffer"] - gain)
        self.assertAlmostEqual(p["incremental_focus_profit"], p["profit_after_buffer"])
        self.assertAlmostEqual(p["incremental_profit_per_focus"], p["profit_after_buffer"] / 540)
        self.assertAlmostEqual(p["reference_incremental_profit_per_focus"],
                               p["reference_profit_per_unit"] / 54)

    def test_ranking_prefers_real_focus_value_over_return_gain_of_a_loss_making_batch(self):
        self.markets[-1].update(bid=200, bid_orders=[{"price": 200, "amount": 10000, "seen": NOW - 10}])
        self.markets += [market("2004", "T5_HIDE", 50, 55), market("2004", "T4_LEATHER", 150, 160),
                         market("3008", "T5_HIDE", 50, 55), market("3008", "T4_LEATHER", 150, 160),
                         market("1002", "T5_LEATHER", 400, 420)]
        plans = self.result(max_tier=5)["plans"]
        t4, t5 = (next(p for p in plans if p["item_id"] == item) for item in ("T4_LEATHER", "T5_LEATHER"))
        self.assertTrue(t4["ready"] and t5["ready"])
        self.assertGreater(t5["without_focus_profit"], 0)
        self.assertAlmostEqual(t5["incremental_focus_profit"],
                               t5["profit_after_buffer"] - t5["without_focus_profit"])
        # The T4 return-rate gain per focus is larger, but T4 loses silver
        # without focus, so that gain is never earned.
        t4_return_gain = (t4["profit_after_buffer"] - t4["without_focus_profit"]) / t4["focus_used"]
        self.assertGreater(t4_return_gain, t5["incremental_profit_per_focus"])
        self.assertGreater(t5["incremental_profit_per_focus"], t4["incremental_profit_per_focus"])
        self.assertEqual(plans[0]["item_id"], "T5_LEATHER")

    def test_retain_mode_reports_inventory_value_separately(self):
        p = self.plan(return_mode="retain")
        self.assertTrue(p["ready"])
        self.assertEqual(p["return_sale_revenue"], 0)
        self.assertAlmostEqual(p["cash_profit"], -100)
        self.assertAlmostEqual(p["retained_material_value"], 2800 * 1.17 / 2.17)
        self.assertAlmostEqual(p["economic_profit"], p["cash_profit"] + p["retained_material_value"])
        self.assertTrue(any("not cash profit" in n for n in p["notes"]))
        # A return-sale quote is not needed when the returned material is kept.
        self.markets = [m for m in self.markets if m["city_id"] != "3008"]
        self.assertTrue(self.plan(return_mode="retain")["ready"])
        self.assertFalse(self.plan()["ready"])

    def test_focus_batch_ceiling_and_manual_focus_override(self):
        p = self.plan(skills={str(t): 100 for t in range(4, 9)})
        self.assertEqual(p["focus_per_unit"], 3.375)
        self.assertEqual(p["focus_used"], 34)
        p = self.plan(focus_cost_overrides={"T4_LEATHER": 3.6}, focus_budget=35)
        self.assertEqual(p["quantity"], 9)
        self.assertEqual(p["focus_used"], 33)
        self.assertEqual(p["focus_source"], "override")

    def test_cash_limit_uses_full_inputs_and_station_fees_before_return_sales(self):
        p = self.plan(cash_budget=600, transport_cost=5)
        self.assertEqual(p["quantity"], 1)  # 2 * 298 + 5 exceeds 600.
        self.assertEqual(p["capital_required"], 303)
        self.assertLessEqual(p["capital_required"], 600)
        p = self.plan(cash_budget=601, transport_cost=5)
        self.assertEqual(p["quantity"], 2)

    def test_unknown_fee_does_not_assume_zero_or_rank_ready(self):
        p = self.plan(station_fees={"3008": None})
        self.assertFalse(p["ready"])
        self.assertEqual(p["quantity"], 0)
        self.assertIsNone(p["cash_profit"])
        self.assertIsNone(p["reference_profit_per_focus"])
        self.assertIsNone(p["reference_profit_per_unit"])
        self.assertTrue(any("station fee" in r for r in p["reasons"]))
        self.assertTrue(self.plan(station_fees={"3008": 0})["ready"])

    def test_capital_load_focus_and_output_limits_are_whole_units(self):
        p = self.plan(focus_budget=107)
        self.assertEqual(p["quantity"], 1)
        self.assertLessEqual(p["focus_used"], 107)
        p = self.plan(max_load_kg=4.1)
        self.assertEqual(p["quantity"], 3)  # Input weight = 2*.51+.34 = 1.36/unit.
        self.assertAlmostEqual(p["weight_kg"], 4.08)
        self.assertEqual(self.plan(max_output_units=2)["quantity"], 2)

    def test_volume_cap_uses_full_window_and_all_sale_legs(self):
        self.markets[-1]["history"] = history(total_volume=1400)
        p = self.plan(min_daily_volume=50)
        self.assertEqual(p["volume_per_day"], 100)
        self.assertEqual(p["quantity"], 5)
        self.markets[2]["history"] = history(total_volume=700)
        p = self.plan(min_daily_volume=20)
        self.assertEqual(p["quantity"], 2)  # Returned hides consume 2*r demand per output.

    def test_thin_and_volatile_outputs_or_return_sales_are_filtered(self):
        self.markets[-1]["history"] = history(total_volume=100)
        self.assertTrue(any("daily volume" in r for r in self.plan()["reasons"]))
        self.markets[-1]["history"] = history()
        self.markets[2]["history"] = history(volatility_daily=.11)
        self.assertTrue(any("volatility limit" in r for r in self.plan()["reasons"]))
        self.assertTrue(self.plan(max_volatility=None)["ready"])

    def test_missing_history_coverage_window_and_separate_volatility_freshness(self):
        cases = [{"coverage": .6}, {"lookback_days": 7}, {"latest": NOW - 60 * 3600},
                 {"volatility_latest": NOW - 60 * 3600}, {"volatility_daily": None}]
        for change in cases:
            with self.subTest(change=change):
                self.markets[-1]["history"] = history(**change)
                self.assertFalse(self.plan()["ready"])

    def test_stale_future_unknown_prices_do_not_create_ready_plans(self):
        for changes in [{"ask_seen": NOW - 1000}, {"ask_seen": NOW + 50},
                        {"ask_source": "unknown"}, {"ask": 0}]:
            with self.subTest(changes=changes):
                original = copy.deepcopy(self.markets[0])
                self.markets[0].update(changes)
                p = self.plan()
                self.assertFalse(p["ready"])
                self.assertEqual(p["quantity"], 0)
                self.markets[0] = original

    def test_crossed_book_on_any_used_market_blocks_even_if_one_side_needed(self):
        for i in range(len(self.markets)):
            with self.subTest(i=i):
                original = self.markets[i]["bid"]
                self.markets[i]["bid"] = self.markets[i]["ask"]
                p = self.plan()
                self.assertFalse(p["ready"])
                self.assertTrue(any("crossed" in r for r in p["reasons"]))
                self.markets[i]["bid"] = original

    def test_exact_best_price_depth_caps_and_ignores_deeper_levels(self):
        self.markets[-1]["bid_orders"] = [{"price": 300, "amount": 3, "seen": NOW},
                                          {"price": 299, "amount": 100000, "seen": NOW}]
        p = self.plan()
        self.assertEqual(p["quantity"], 3)
        self.assertEqual(p["caps"]["depth"], 3)
        self.assertEqual(p["depth_status"], "local_scan")
        self.markets[0]["ask_orders"] = [{"price": 100, "amount": 3, "seen": NOW}]
        self.assertEqual(self.plan()["quantity"], 1)

    def test_return_sale_depth_and_zero_volume_share_cap_the_batch(self):
        self.markets[2]["bid_orders"] = [{"price": 90, "amount": 4, "seen": NOW}]
        p = self.plan()
        self.assertEqual(p["quantity"], 3)
        self.assertLessEqual(p["returns"][0]["quantity"], 4)
        p = self.plan(max_volume_share=0)
        self.assertFalse(p["ready"])
        self.assertEqual(p["quantity"], 0)
        self.assertIsNone(p["cash_profit"])

    def test_public_depth_is_estimated_and_missing_depth_does_not_invent_it(self):
        self.markets[-1]["bid_depth_source"] = "public"
        self.assertEqual(self.plan()["depth_status"], "public_estimate")
        self.markets[-1]["bid_orders"] = []
        p = self.plan()
        self.assertEqual(p["depth_status"], "scan_needed")
        self.assertIsNone(p["output"]["depth"])
        self.assertTrue(any("scan" in note for note in p["notes"]))

    def test_expired_and_stale_levels_do_not_become_known_depth(self):
        self.markets[-1]["bid_orders"] = [{"price": 300, "amount": 50, "seen": NOW - 1000},
                                          {"price": 300, "amount": 60, "seen": NOW, "expires": NOW - 1}]
        self.assertIsNone(self.plan()["output"]["depth"])
        self.assertEqual(self.plan()["depth_status"], "scan_needed")

    def test_same_city_has_no_transport_charge_and_city_comparisons_are_alternatives(self):
        self.markets += [market("3008", "T4_LEATHER", 300, 320)]
        p = self.plan(buy_city="3008", sell_city="3008", transport_cost=12345, transport_minutes=90)
        self.assertEqual(p["transport_cost"], 0)
        self.assertEqual(p["estimated_minutes"], 0)
        self.assertTrue(p["ready"])
        r = self.result(buy_city="any", sell_city="any")
        self.assertEqual(r["summary"]["candidates"], 9)
        self.assertEqual(len(r["plans"]), 1)
        self.assertTrue(any("alternative" in n for n in r["summary"]["notes"]))

    def test_t2_refining_has_no_station_nutrition_charge(self):
        self.markets = [market("2004", "T2_HIDE", 1, 2), market("3008", "T2_HIDE", 1, 2),
                        market("1002", "T2_LEATHER", 5, 6)]
        p = self.plan(min_tier=2, max_tier=2)
        self.assertTrue(p["ready"])
        self.assertEqual(p["station_fee"], 0)
        self.assertEqual(p["focus_used"], 180)
        self.assertEqual(len(p["inputs"]), 1)
        self.assertTrue(self.plan(min_tier=2, max_tier=2, station_fees={"3008": None})["ready"])

    def test_validation_nested_partial_updates_and_defaults_do_not_mutate(self):
        before = copy.deepcopy(DEFAULT_REFINING_SETTINGS)
        original = {"skills": {"4": 50}, "station_fees": {"3008": 100}}
        result = validate_refining_settings(original, {"skills": {"5": 20}})
        self.assertEqual(result["skills"]["4"], 50)
        self.assertEqual(result["skills"]["5"], 20)
        self.assertEqual(original["skills"], {"4": 50})
        self.assertEqual(DEFAULT_REFINING_SETTINGS, before)
        bad = [{"cash_budget": True}, {"focus_budget": float("nan")}, {"skills": {"4": 100.5}},
               {"station_fees": {"3008": -1}}, {"city_bonus_overrides": {"3008": -1}},
               {"enabled_cities": [{}]}, {"enabled_cities": []}, {"buy_city": "5003"},
               {"history_days": 1}, {"min_tier": 8, "max_tier": 4},
               {"daily_bonus_mode": "old"}, {"daily_bonus_expires_at": True},
               {"daily_bonus_expires_at": float("inf")},
               {"daily_bonus_mode": "manual", "daily_bonus": .1},
               {"unknown": 0}, {"focus_cost_overrides": {"T4_LEATHER": 0}}]
        for change in bad:
            with self.subTest(change=change), self.assertRaises(ValueError):
                validate_refining_settings({}, change)

    def test_empty_state_is_serializable_and_requires_real_budget_and_fees(self):
        r = build_refining([], {}, NOW)
        self.assertIsNone(r["summary"]["best"])
        self.assertEqual(r["summary"]["eligible"], 0)
        self.assertEqual(r["settings"]["cash_budget"], 0)
        self.assertNotIn("3005", r["settings"]["enabled_cities"])
        self.assertNotIn("5003", r["settings"]["enabled_cities"])
        self.assertEqual(len(r["metadata"]["cities"]), 7)
        json.dumps(r, allow_nan=False)


if __name__ == "__main__":
    unittest.main()


class RefiningRegressionFixes(unittest.TestCase):
    """Regressions found in an actual 16/day T7.3 blocked-market screenshot."""

    def test_finished_leather_min_volume_does_not_apply_to_every_input(self):
        fixture = RefiningTests()
        fixture.setUp()
        # Hide only trades 50/day, but leather sells 100k/day. Sizing still
        # respects 5% of the raw material's 50/day liquidity, even though the
        # 1000/day threshold is specifically a finished leather threshold.
        fixture.markets[0]["history"] = history(total_volume=700)
        fixture.markets[2]["history"] = history(total_volume=700)
        result = fixture.plan(min_daily_volume=1000)
        self.assertTrue(result["ready"], result["reasons"])
        self.assertEqual(result["quantity"], 1)  # 50 * .05 / 2 raw hide
        self.assertFalse(any("Input T4_HIDE: below the minimum daily volume" in r for r in result["reasons"]))

    def test_16_per_day_and_five_percent_rejects_all_whole_units(self):
        fixture = RefiningTests()
        fixture.setUp()
        fixture.markets[-1]["history"] = history(total_volume=224)  # 16/day
        result = fixture.plan(min_daily_volume=0)
        self.assertEqual(result["caps"]["volume"], 0)
        self.assertFalse(result["ready"])
        self.assertEqual(result["quantity"], 0)
        self.assertIsNone(result["profit_per_focus"])
        self.assertIsNone(result["incremental_profit_per_focus"])
        self.assertEqual(result["volume_per_day"], 16)
        self.assertFalse(result["scan_candidate"])

    def test_scarce_16_per_day_stale_reference_not_featured_above_liquid_one(self):
        fixture = RefiningTests()
        fixture.setUp()
        markets = copy.deepcopy(fixture.markets)
        markets[0]["ask_seen"] = NOW - 3600  # stale, still liquid and positive
        recipe = next(r for r in RECIPES if r["tier"] == 7 and r["enchantment"] == 3)
        hi = [market("2004", recipe["hide_id"], 1, 2),
              market("2004", recipe["lower_id"], 1, 2),
              market("3008", recipe["hide_id"], 500, 600),
              market("3008", recipe["lower_id"], 500, 600),
              market("1002", recipe["item_id"], 1000000, 1100000,
                     history=history(total_volume=224))]
        settings = {**fixture.settings, "min_tier": 4, "max_tier": 7, "max_enchantment": 3}
        result = build_refining(markets + hi, settings, NOW)
        self.assertEqual(result["summary"]["eligible"], 0)
        self.assertEqual(result["plans"][0]["item_id"], "T4_LEATHER")
        self.assertTrue(result["plans"][0]["scan_candidate"])
        t73 = next(p for p in result["plans"] if p["item_id"] == recipe["item_id"])
        self.assertFalse(t73["output_screen_pass"])
        self.assertFalse(t73["scan_candidate"])

    def test_no_top_price_depth_does_not_claim_instant_batch(self):
        fixture = RefiningTests()
        fixture.setUp()
        fixture.markets[-1]["bid_orders"] = []
        result = fixture.plan()
        self.assertFalse(result["ready"])
        self.assertEqual(result["depth_status"], "scan_needed")
        self.assertTrue(any("current best-price quantity is unknown" in r for r in result["reasons"]))

    def test_focus_value_is_incremental_not_total_profit(self):
        from siphoned.refining import _sort_key
        a = {"ready": True, "incremental_profit_per_focus": 1.0,
             "profit_per_focus": 99.0, "profit_after_buffer": 99000,
             "volume_per_day": 10000}
        b = {"ready": True, "incremental_profit_per_focus": 10.0,
             "profit_per_focus": 20.0, "profit_after_buffer": 20000,
             "volume_per_day": 10000}
        self.assertGreater(_sort_key(b), _sort_key(a))
