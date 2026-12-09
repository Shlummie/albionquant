"""Behavioral checks for fee math and portfolio/inventory safety boundaries."""

import json
import unittest

from siphoned.engine import recommend


NOW = 1_700_000_000.0


def market(key="one", **changes):
    result = {
        "key": key, "server": "west", "city": "Caerleon", "city_id": "3005",
        "item_id": "T4_BAG", "item_name": "Adept's Bag", "quality": 1,
        "enchantment": 0, "bid": 999, "ask": 1201,
        "bid_seen": NOW - 10, "ask_seen": NOW - 10,
        "bid_depth": 30, "ask_depth": 50,
        "daily_volume": 1000, "history_seen": NOW - 100,
        "history_price": 1100, "history_source": "captured",
    }
    result.update(changes)
    return result


def settings(**changes):
    result = {
        "bankroll": 1_000_000, "free_silver": 1_000_000,
        "target_roi": 0, "price_buffer_fraction": 0,
        "max_item_fraction": 0.10, "max_loss_fraction": 0.10,
        "reserve_fraction": 0, "inventory_skew_fraction": 0,
    }
    result.update(changes)
    return result


class RecommendationTests(unittest.TestCase):
    def test_fee_math_includes_both_setup_fees(self):
        item = market(bid=49_999, ask=60_001, history_price=55_000)
        row = recommend([item], {}, settings(), NOW)[0]
        self.assertEqual(row["buy_price"], 50_000)
        self.assertEqual(row["sell_price"], 60_000)
        self.assertAlmostEqual(row["profit_per_unit"], 4_850)
        self.assertAlmostEqual(row["roi"], 4850 / 51250)
        self.assertEqual(row["buy_ceiling"], 54_731)
        self.assertAlmostEqual(row["buy_cash_per_unit"], 52_750)

    def test_premium_changes_tax_unless_explicit_override(self):
        item = market(bid=49_999, ask=60_001, history_price=55_000)
        row = recommend([item], {}, settings(premium=False), NOW)[0]
        self.assertAlmostEqual(row["profit_per_unit"], 2_450)
        self.assertEqual(row["effective_tax_rate"], 0.08)
        explicit = recommend([item], {}, settings(premium=False, tax_rate=0.04), NOW)[0]
        self.assertAlmostEqual(explicit["profit_per_unit"], 4_850)

    def test_buffer_and_roi_threshold_reject_small_margin(self):
        row = recommend([market(ask=1101)], {}, settings(target_roi=0.05,
                        price_buffer_fraction=0.02), NOW)[0]
        self.assertEqual(row["buy_qty"], 0)
        self.assertEqual(row["status"], "below_target")
        self.assertGreater(row["sell_floor"], row["sell_price"])
        self.assertLess(row["buy_ceiling"], row["buy_price"])

    def test_stale_bid_blocks_buy_but_fresh_ask_can_sell(self):
        row = recommend([market(bid_seen=NOW - 121)],
                        {"one": {"owned_units": 5, "listed_units": 2}}, settings(), NOW)[0]
        self.assertEqual(row["buy_qty"], 0)
        self.assertEqual(row["sell_qty"], 3)
        self.assertIn("stale", row["reason"])

    def test_stale_ask_prevents_sale_recommendation(self):
        row = recommend([market(ask_seen=NOW - 121)],
                        {"one": {"owned_units": 5}}, settings(), NOW)[0]
        self.assertEqual(row["buy_qty"], 0)
        self.assertEqual(row["sell_qty"], 0)

    def test_missing_or_stale_volume_requires_own_turnover(self):
        for item in [market(daily_volume=None), market(history_seen=NOW - 49 * 3600)]:
            with self.subTest(item=item):
                row = recommend([item], {}, settings(), NOW)[0]
                self.assertEqual(row["buy_qty"], 0)
                self.assertIsNone(row["modeled_daily_sales"])
                own = recommend([item], {"one": {"own_sales_per_day": 7}}, settings(), NOW)[0]
                self.assertEqual(own["buy_qty"], 7)
                self.assertEqual(own["confidence"], "own_turnover")

    def test_explicit_zero_own_turnover_does_not_fall_back_to_market(self):
        row = recommend([market()], {"one": {"own_sales_per_day": 0}}, settings(), NOW)[0]
        self.assertEqual(row["buy_qty"], 0)
        self.assertEqual(row["modeled_daily_sales"], 0)

    def test_owned_listed_and_pending_are_not_double_counted_or_ignored(self):
        row = recommend([market()], {"one": {
            "owned_units": 10, "listed_units": 6, "open_buy_units": 6,
        }}, settings(), NOW)[0]
        self.assertEqual(row["inventory_target"], 20)
        self.assertEqual(row["buy_qty"], 4)
        self.assertEqual(row["sell_qty"], 4)

    def test_portfolio_uses_one_shared_budget_and_ranks_equal_turnover_by_margin(self):
        rows = recommend([market("low"), market("high", ask=1501, history_price=1250)],
                         {}, settings(free_silver=1500), NOW)
        self.assertEqual(rows[0]["buy_qty"], 0)
        self.assertEqual(rows[1]["buy_qty"], 1)
        self.assertLessEqual(sum(row["cash_required"] for row in rows), 1500)
        self.assertAlmostEqual(rows[1]["cash_required"], 1062.5)

    def test_existing_stock_sale_fees_reserved_before_any_new_purchase(self):
        rows = recommend([market("new"), market("stock")],
                         {"stock": {"owned_units": 20}}, settings(free_silver=2700), NOW)
        self.assertEqual(rows[1]["sell_qty"], 20)
        self.assertEqual(rows[1]["owned_sell_setup_cash"], 600)
        self.assertEqual(rows[0]["buy_qty"], 1)
        self.assertLessEqual(sum(row["cash_required"] for row in rows), 2700)

    def test_insufficient_listing_cash_limits_sell_quantity(self):
        row = recommend([market()], {"one": {"owned_units": 20}},
                        settings(free_silver=50), NOW)[0]
        self.assertEqual(row["sell_qty"], 1)
        self.assertEqual(row["cash_required"], 30)
        self.assertIn("setup fees", row["reason"])

    def test_cash_reserve_blocks_new_buys_but_allows_existing_sale_fees(self):
        row = recommend([market()], {"one": {"owned_units": 2}},
                        settings(free_silver=1000, reserve_fraction=0.10), NOW)[0]
        self.assertEqual(row["buy_qty"], 0)
        self.assertEqual(row["sell_qty"], 2)
        self.assertEqual(row["cash_required"], 60)

    def test_bankroll_must_be_configured_even_if_free_cash_is_positive(self):
        row = recommend([market()], {}, settings(bankroll=0), NOW)[0]
        self.assertEqual(row["buy_qty"], 0)
        self.assertIn("positive trading bankroll", row["reason"])
        default = recommend([market()], {}, {}, NOW)[0]
        self.assertEqual(default["buy_qty"], 0)

    def test_stress_loss_cap_can_bind_before_volume_or_capital(self):
        row = recommend([market()], {}, settings(max_loss_fraction=0.0002), NOW)[0]
        self.assertEqual(row["risk_cap"], 1)
        self.assertEqual(row["buy_qty"], 1)
        self.assertGreater(row["stress_loss_per_unit"], 190)

    def test_history_outliers_and_crossed_quotes_are_rejected(self):
        for item, expected in [(market(history_price=100), "history_outlier"),
                               (market(bid=1201, ask=1200), "crossed"),
                               (market(bid=1000, ask=1002), "crossed")]:
            with self.subTest(item=item):
                row = recommend([item], {}, settings(), NOW)[0]
                self.assertEqual(row["buy_qty"], 0)
                self.assertEqual(row["status"], expected)

    def test_sell_cost_basis_is_reported_even_when_a_sale_loses_money(self):
        row = recommend([market()], {"one": {"owned_units": 3, "avg_buy_price": 1200}},
                        settings(), NOW)[0]
        self.assertEqual(row["sell_qty"], 3)
        self.assertAlmostEqual(row["sell_profit_per_unit"], -108)
        self.assertIn("below recorded acquisition cost", row["reason"])

    def test_missing_or_invalid_inputs_fail_closed_and_remain_json_safe(self):
        for changes in [{"bid": None}, {"ask": 0}, {"bid": float("nan")},
                        {"bid_seen": NOW + 60}, {"daily_volume": float("inf")}]:
            with self.subTest(changes=changes):
                rows = recommend([market(**changes)], {}, settings(), NOW)
                self.assertEqual(rows[0]["buy_qty"], 0)
                json.dumps(rows, allow_nan=False)


def order(order_id=1, side="sell", quantity=100, price=1220, **changes):
    result = {"id": order_id, "key": "one", "side": side,
              "quantity": quantity, "filled_quantity": 0,
              "remaining_quantity": quantity, "unit_price": price,
              "status": "open", "placed_at": NOW - 3600,
              "last_repriced_at": None}
    result.update(changes)
    return result


class TurnoverAndInventoryTests(unittest.TestCase):
    def test_high_turnover_can_rank_a_lower_roi_first(self):
        positions = {"fast": {"own_sales_per_day": 40}, "slow": {"own_sales_per_day": 2}}
        rows = recommend([market("slow", ask=1501, history_price=1250), market("fast")],
                         positions, settings(free_silver=1500), NOW)
        slow, fast = rows
        self.assertGreater(slow["roi"], fast["roi"])
        self.assertGreater(fast["estimated_silver_per_day"], slow["estimated_silver_per_day"])
        self.assertEqual(fast["opportunity_rank"], 1)
        self.assertEqual(fast["buy_qty"], 1)
        self.assertEqual(slow["buy_qty"], 0)
        self.assertAlmostEqual(fast["estimated_silver_per_day"], 97 * 40)
        self.assertAlmostEqual(fast["allocated_silver_per_day"], 97)
        self.assertEqual(slow["allocated_silver_per_day"], 0)
        self.assertLessEqual(sum(row["cash_required"] for row in rows), 1500)

    def test_silver_per_day_respects_capital_and_holding_horizon(self):
        row = recommend([market()], {}, settings(bankroll=25_000, max_item_fraction=.1,
                        holding_days=2), NOW)[0]
        self.assertEqual(row["inventory_target"], 2)
        self.assertEqual(row["expected_daily_units"], 1)
        self.assertEqual(row["estimated_silver_per_day"], 97)

    def test_stale_or_invalid_candidates_do_not_show_a_valid_silver_day_score(self):
        for item in [market(ask_seen=NOW - 121), market(bid=1201, ask=1200), market(daily_volume=None)]:
            row = recommend([item], {}, settings(), NOW)[0]
            self.assertIsNone(row["estimated_silver_per_day"])
            self.assertIsNone(row["opportunity_rank"])

    def test_turnover_precedence_and_minimum_observation_span(self):
        position = {"execution_sales_per_day": 7, "execution_observation_days": 2,
                    "ledger_managed": True, "timestamped_sale_units": 14}
        row = recommend([market()], {"one": position}, settings(), NOW)[0]
        self.assertEqual(row["turnover_source"], "logged_executions")
        self.assertEqual(row["buy_qty"], 7)
        position["own_sales_per_day"] = 0
        row = recommend([market()], {"one": position}, settings(), NOW)[0]
        self.assertEqual(row["turnover_source"], "own_estimate")
        self.assertEqual(row["buy_qty"], 0)
        del position["own_sales_per_day"]
        position["execution_observation_days"] = .1
        row = recommend([market()], {"one": position}, settings(), NOW)[0]
        self.assertEqual(row["turnover_source"], "public_history")
        self.assertEqual(row["modeled_daily_sales"], 20)

    def test_inventory_skew_lowers_bid_and_bounded_ask_without_buying_over_target(self):
        position = {"owned_units": 15, "listed_units": 5, "open_buy_units": 5,
                    "avg_buy_price": 900, "ledger_managed": True}
        row = recommend([market()], {"one": position}, settings(inventory_skew_fraction=.2), NOW)[0]
        self.assertEqual(row["inventory_utilization"], 1)
        self.assertEqual(row["buy_price"], 960)
        self.assertEqual(row["sell_price"], 1176)
        self.assertEqual(row["inventory_buy_adjustment"], -40)
        self.assertEqual(row["inventory_sell_adjustment"], -24)
        self.assertLessEqual(1200 - row["sell_price"], 1200 * .02)
        self.assertEqual(row["buy_qty"], 0)
        self.assertEqual(row["sell_qty"], 10)
        self.assertGreaterEqual(row["sell_price"], row["sell_break_even"])
        self.assertGreater(row["sell_price"], row["buy_price"])

    def test_known_cost_floor_does_not_invent_a_profitable_new_buy(self):
        position = {"owned_units": 3, "avg_buy_price": 1250, "ledger_managed": True}
        row = recommend([market()], {"one": position}, settings(inventory_skew_fraction=.2), NOW)[0]
        self.assertGreater(row["sell_price"], row["base_sell_price"])
        self.assertGreaterEqual(row["sell_profit_per_unit"], 0)
        self.assertEqual(row["buy_qty"], 0)
        self.assertIsNone(row["estimated_silver_per_day"])
        self.assertIn("cost floor", row["reason"])

    def test_managed_cost_basis_does_not_add_a_fictitious_historical_fee(self):
        position = {"owned_units": 3, "avg_buy_price": 1000, "ledger_managed": True}
        row = recommend([market()], {"one": position}, settings(), NOW)[0]
        self.assertAlmostEqual(row["sell_profit_per_unit"], 122)
        self.assertEqual(row["sell_break_even"], 1070)

    def test_known_cost_is_protected_even_without_a_buy_quote(self):
        position = {"owned_units": 3, "avg_buy_price": 1250, "ledger_managed": True}
        row = recommend([market(bid=None, bid_seen=None)], {"one": position},
                        settings(inventory_skew_fraction=.2), NOW)[0]
        self.assertIsNone(row["buy_price"])
        self.assertEqual(row["buy_qty"], 0)
        self.assertEqual(row["sell_qty"], 3)
        self.assertGreaterEqual(row["sell_price"], row["sell_break_even"])
        self.assertGreaterEqual(row["sell_profit_per_unit"], 0)
        self.assertIn("cost floor", row["reason"])

    def test_best_matching_own_orders_do_not_trigger_self_undercuts(self):
        item = market(bid=1000, ask=1200, open_orders=[
            order(side="buy", quantity=4, price=1000), order(2, quantity=5, price=1200)])
        position = {"owned_units": 10, "listed_units": 5, "open_buy_units": 4,
                    "avg_buy_price": 900, "ledger_managed": True}
        row = recommend([item], {"one": position}, settings(inventory_skew_fraction=.2), NOW)[0]
        self.assertEqual(row["base_buy_price"], 1000)
        self.assertEqual(row["base_sell_price"], 1200)
        self.assertEqual(row["sell_price"], 1200)
        self.assertLessEqual(row["buy_price"], 1000)
        self.assertEqual(row["reprice_advice"][1]["status"], "hold")
        self.assertIn("not proof", row["reason"])

    def test_pending_buy_escrow_is_not_subtracted_from_free_cash_twice(self):
        position = {"open_buy_units": 2, "reserved_silver": 100_000,
                    "ledger_managed": True}
        row = recommend([market()], {"one": position}, settings(free_silver=1100), NOW)[0]
        self.assertEqual(row["buy_qty"], 1)
        self.assertLessEqual(row["cash_required"], 1100)


class RepricingTests(unittest.TestCase):
    def advice(self, item=None, position=None, config=None):
        item = item or market(open_orders=[order()])
        position = position or {"owned_units": 100, "listed_units": 100,
                                "avg_buy_price": 1000, "ledger_managed": True,
                                "own_sales_per_day": 5}
        row = recommend([item], {"one": position}, config or settings(), NOW)[0]
        return row["reprice_advice"][0]

    def test_repricing_charges_fee_on_all_remaining_units_and_counts_concession(self):
        advice = self.advice()
        self.assertEqual(advice["suggested_price"], 1200)
        self.assertEqual(advice["additional_fee"], 3000)
        self.assertAlmostEqual(advice["price_concession"], 5 * 20 * .96)
        self.assertEqual(advice["scenario_extra_units"], 10)
        self.assertEqual(advice["break_even_extra_units"], 21)
        self.assertLess(advice["scenario_benefit"], 0)
        self.assertEqual(advice["status"], "hold")

    def test_positive_scenario_is_review_not_automatic_execution(self):
        advice = self.advice(market(ask=1501, history_price=1250,
            open_orders=[order(price=1600)]),
            {"owned_units": 100, "listed_units": 100, "avg_buy_price": 100,
             "ledger_managed": True, "own_sales_per_day": 5})
        self.assertGreater(advice["scenario_benefit"], 0)
        self.assertEqual(advice["status"], "review")
        self.assertIn("not a measured fill probability", advice["assumption"])

    def test_wait_cooldown_and_minimum_move_prevent_fee_chasing(self):
        recent = self.advice(market(open_orders=[order(placed_at=NOW - 60)]))
        self.assertEqual(recent["status"], "hold")
        self.assertIn("cooldown", recent["reason"])
        tiny = self.advice(market(open_orders=[order(price=1202)]))
        self.assertEqual(tiny["status"], "hold")
        self.assertIn("minimum move", tiny["reason"])

    def test_stale_quotes_and_unknown_cost_block_reprice_claims(self):
        advice = self.advice(market(ask_seen=NOW - 121, open_orders=[order()]))
        self.assertEqual(advice["status"], "stale")
        unknown = self.advice(position={"owned_units": 100, "listed_units": 100,
            "avg_buy_price": None, "own_sales_per_day": 5, "ledger_managed": True})
        self.assertEqual(unknown["status"], "blocked")
        self.assertIsNone(unknown["break_even_extra_units"])

    def test_extra_fills_cannot_exceed_unfilled_headroom(self):
        advice = self.advice(position={"owned_units": 100, "listed_units": 100,
            "avg_buy_price": 100, "own_sales_per_day": 97, "ledger_managed": True})
        self.assertEqual(advice["scenario_extra_units"], 3)
        self.assertLessEqual(advice["baseline_expected_units"] + advice["scenario_extra_units"], 100)

    def test_buy_reprice_accounts_for_additional_escrow_and_uses_resale_assumption(self):
        item = market(open_orders=[order(side="buy", quantity=10, price=900)])
        position = {"open_buy_units": 10, "own_sales_per_day": 20}
        advice = self.advice(item, position, settings(free_silver=1200))
        self.assertEqual(advice["additional_escrow"], 1000)
        self.assertEqual(advice["additional_fee"], 250)
        self.assertEqual(advice["additional_cash_required"], 1250)
        self.assertEqual(advice["status"], "blocked")
        self.assertIn("resell", advice["assumption"])

    def test_partial_fill_reprice_uses_remaining_quantity_not_original_order(self):
        item = market(open_orders=[order(quantity=100, remaining_quantity=20, filled_quantity=80)])
        advice = self.advice(item)
        self.assertEqual(advice["remaining_quantity"], 20)
        self.assertEqual(advice["additional_fee"], 600)
        self.assertEqual(advice["scenario_extra_units"], 2)

    def test_other_markets_and_closed_orders_cannot_override_prices(self):
        item = market(open_orders=[order(key="different", price=1201),
                                   order(status="filled", remaining_quantity=0, price=1201)])
        row = recommend([item], {}, settings(), NOW)[0]
        self.assertEqual(row["sell_price"], 1200)
        self.assertEqual(row["reprice_advice"], [])


if __name__ == "__main__":
    unittest.main()
