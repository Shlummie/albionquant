"""Explain observed competitive prices without bypassing quote or sizing gates."""
import json
import unittest

from siphoned.arb import build_arbitrage
from test_arb import NOW, key, market


class CompetitiveQuoteDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.markets = [market("5003", 9136, 10540)]
        self.positions = {key("5003"): {"own_sales_per_day": 1000}}
        self.settings = {
            "bankroll": 10_000_000, "free_silver": 10_000_000,
            "reserve_fraction": 0, "setup_fee": .025, "tax_rate": .04,
            "target_roi": .05, "price_buffer_fraction": .02,
            "tick_size": 1, "max_energy_units": 500, "route_mode": "maker",
        }

    def planner(self, profile=None, **settings):
        self.markets[0]["quote_settings"] = {
            "pricing_mode": "tight", "sizing_mode": "capital", **(profile or {}),
        }
        result = build_arbitrage(self.markets, self.positions,
                                 {**self.settings, **settings}, NOW)
        json.dumps(result, allow_nan=False)
        return next(row for row in result["quote_planners"] if row["city_id"] == "5003")

    def assert_unsized(self, planner):
        self.assertFalse(planner["route"]["ready"])
        self.assertEqual(planner["route"]["quantity"], 0)
        self.assertEqual(planner["paired_buy_quantity"], 0)

    def test_brecilien_explains_the_roi_shortfall_without_substituting_quotes(self):
        planner = self.planner()
        diagnostics = planner["competitive_diagnostics"]
        competitive = diagnostics["market"]
        required = diagnostics["required"]
        self.assertTrue(diagnostics["fresh"])
        self.assertEqual(diagnostics["target_roi"], .05)
        self.assertEqual(diagnostics["setup_fee"], .025)
        self.assertEqual(diagnostics["tax_rate"], .04)
        self.assertEqual(diagnostics["price_buffer_fraction"], .02)
        self.assertEqual((competitive["buy_price"], competitive["sell_price"]), (9137, 10539))
        self.assertEqual(competitive["spread"], 1402)
        self.assertEqual(competitive["midpoint"], 9838)
        self.assertAlmostEqual(competitive["profit_per_unit"], 488.54)
        self.assertAlmostEqual(competitive["buffer_per_unit"], 210.78)
        self.assertAlmostEqual(competitive["buffered_profit_per_unit"], 277.76)
        self.assertAlmostEqual(competitive["cash_per_unit"], 9628.9)
        self.assertAlmostEqual(competitive["roi"], 277.76 / 9628.9)
        self.assertFalse(competitive["meets_targets"])
        self.assertEqual(diagnostics["anchor"], competitive)
        self.assertEqual((required["buy_price"], required["sell_price"]), (9034, 10642))
        self.assertEqual(required["spread"], 1608)
        self.assertTrue(required["meets_targets"])
        self.assertEqual(diagnostics["blocked_by"], ["target_roi"])
        self.assertIsNone(planner["buy_price"])
        self.assertIsNone(planner["sell_price"])
        self.assertEqual(planner["minimum_spread"], 1608)
        self.assertTrue(any("improve both" in error for error in planner["errors"]))
        self.assertFalse(any("Set a positive" in error for error in planner["errors"]))
        self.assert_unsized(planner)

    def test_city_roi_override_makes_the_minimum_centered_pair_competitive(self):
        planner = self.planner({"target_roi": .02})
        diagnostics = planner["competitive_diagnostics"]
        self.assertEqual(diagnostics["target_roi"], .02)
        self.assertEqual((planner["buy_price"], planner["sell_price"]), (9180, 10496))
        self.assertEqual(diagnostics["required"]["spread"], 1316)
        self.assertTrue(diagnostics["market"]["meets_targets"])
        self.assertTrue(diagnostics["anchor"]["meets_targets"])
        self.assertEqual(diagnostics["blocked_by"], [])
        self.assertTrue(planner["route"]["ready"])
        self.assertGreater(planner["paired_buy_quantity"], 0)
        self.assertAlmostEqual(planner["route"]["buffered_profit_per_unit"], 194.34)
        self.assertGreaterEqual(planner["route"]["roi"], .02)

    def test_profitable_market_can_still_have_an_infeasible_historical_anchor(self):
        self.markets[0]["quote_history"] = {
            "lookback_days": 28, "anchor_price": 10250.58,
            "latest": NOW - 3600, "volatility_latest": NOW - 3600,
            "return_count": 27, "volatility_daily": .0103,
        }
        planner = self.planner({"anchor_mode": "history", "target_roi": 0})
        diagnostics = planner["competitive_diagnostics"]
        self.assertEqual(planner["anchor_price"], 10250.58)
        self.assertTrue(diagnostics["market"]["meets_targets"])
        self.assertEqual((diagnostics["anchor"]["buy_price"],
                          diagnostics["anchor"]["sell_price"]), (9962, 10539))
        self.assertEqual(diagnostics["anchor"]["midpoint"], 10250.5)
        self.assertFalse(diagnostics["anchor"]["meets_targets"])
        self.assertLess(diagnostics["anchor"]["buffered_profit_per_unit"], 0)
        self.assertEqual((diagnostics["required"]["buy_price"],
                          diagnostics["required"]["sell_price"]), (9669, 10832))
        self.assertEqual(diagnostics["blocked_by"], ["anchor"])
        self.assert_unsized(planner)

    def test_improve_prices_remain_visible_when_the_roi_target_blocks_sizing(self):
        planner = self.planner({"pricing_mode": "improve"})
        self.assertEqual((planner["buy_price"], planner["sell_price"]), (9137, 10539))
        self.assertEqual((planner["buy_competitiveness"], planner["sell_competitiveness"]),
                         ("improves", "improves"))
        self.assertEqual(planner["competitive_diagnostics"]["blocked_by"], ["target_roi"])
        self.assertAlmostEqual(planner["route"]["reference_buffered_profit_per_unit"], 277.76)
        self.assertTrue(any("Return" in reason for reason in planner["route"]["reasons"]))
        self.assertEqual(planner["errors"], [])
        self.assert_unsized(planner)

    def test_unit_margin_has_a_separate_explanation_from_roi(self):
        planner = self.planner({"target_roi": 0, "min_profit_per_unit": 300})
        diagnostics = planner["competitive_diagnostics"]
        self.assertEqual(diagnostics["min_profit_per_unit"], 300)
        self.assertEqual(diagnostics["blocked_by"], ["unit_margin"])
        self.assertFalse(diagnostics["market"]["meets_targets"])
        self.assertAlmostEqual(diagnostics["market"]["buffered_profit_per_unit"], 277.76)
        self.assert_unsized(planner)

    def test_missing_and_crossed_books_do_not_create_competitive_pairs(self):
        for bid, ask in ((None, 10540), (9136, None), (None, None),
                         (10540, 9136), (10000, 10000)):
            with self.subTest(bid=bid, ask=ask):
                self.markets[0].update(bid=bid, ask=ask)
                planner = self.planner()
                diagnostics = planner["competitive_diagnostics"]
                self.assertIsNone(diagnostics["market"])
                self.assertIsNone(diagnostics["anchor"])
                self.assertEqual(diagnostics["blocked_by"], ["no_space"])
                if bid is None or ask is None:
                    self.assertFalse(diagnostics["fresh"])
                self.assert_unsized(planner)

    def test_tick_room_must_allow_two_distinct_strictly_improving_prices(self):
        for bid, ask, tick in ((100, 102, 1), (100, 110, 5), (100.2, 105.1, 5)):
            with self.subTest(bid=bid, ask=ask, tick=tick):
                self.markets[0].update(bid=bid, ask=ask)
                planner = self.planner(tick_size=tick, setup_fee=0,
                                       tax_rate=0, target_roi=0, price_buffer_fraction=0)
                diagnostics = planner["competitive_diagnostics"]
                self.assertIsNone(diagnostics["market"])
                self.assertEqual(diagnostics["blocked_by"], ["no_space"])
                self.assert_unsized(planner)

    def test_nonaligned_book_prices_round_inside_the_book_on_both_sides(self):
        self.markets[0].update(bid=100.2, ask=143.7)
        planner = self.planner(tick_size=5, setup_fee=0,
                               tax_rate=0, target_roi=0, price_buffer_fraction=0)
        diagnostics = planner["competitive_diagnostics"]
        competitive = diagnostics["market"]
        self.assertEqual(diagnostics["tick_size"], 5)
        self.assertEqual((competitive["buy_price"], competitive["sell_price"]), (105, 140))
        self.assertEqual(competitive["midpoint"], 122.5)
        self.assertEqual(competitive["spread"], 35)
        self.assertTrue(competitive["meets_targets"])
        self.assertEqual(diagnostics["blocked_by"], [])

    def test_stale_invalid_or_unknown_sources_are_references_without_readiness(self):
        cases = ({"bid_seen": NOW - 121}, {"ask_seen": NOW - 121},
                 {"bid_seen": None}, {"ask_seen": NOW + 30},
                 {"bid_source": "unknown"}, {"ask_source": "unknown"})
        for changes in cases:
            with self.subTest(changes=changes):
                self.markets = [market("5003", 9136, 10540)]
                self.markets[0].update(changes)
                planner = self.planner({"target_roi": .02})
                diagnostics = planner["competitive_diagnostics"]
                self.assertFalse(diagnostics["fresh"])
                self.assertTrue(diagnostics["market"]["meets_targets"])
                self.assertEqual(diagnostics["blocked_by"], [])
                self.assertEqual((diagnostics["market"]["buy_price"],
                                  diagnostics["market"]["sell_price"]), (9137, 10539))
                self.assert_unsized(planner)

    def test_missing_manual_inputs_keep_their_actionable_errors(self):
        planner = self.planner({"pricing_mode": "manual"})
        self.assertIn("Set a positive buy quote", planner["errors"])
        self.assertIn("Set a positive sell quote", planner["errors"])
        self.assertIsNotNone(planner["competitive_diagnostics"]["market"])
        self.assert_unsized(planner)
        sell_only = self.planner({"pricing_mode": "manual", "manual_sell": 10539})
        self.assertIn("Set a positive buy quote", sell_only["errors"])
        self.assertNotIn("Set a positive sell quote", sell_only["errors"])
        self.assertEqual(sell_only["sell_competitiveness"], "improves")

    def test_impossible_sale_proceeds_do_not_claim_a_maximum_competitive_return(self):
        planner = self.planner(setup_fee=.25, tax_rate=.5, price_buffer_fraction=.25)
        diagnostics = planner["competitive_diagnostics"]
        self.assertIsNone(diagnostics["market"])
        self.assertIsNone(diagnostics["anchor"])
        self.assertIsNone(diagnostics["required"])
        self.assertEqual(diagnostics["blocked_by"], ["no_profit"])
        self.assert_unsized(planner)


if __name__ == "__main__":
    unittest.main()
