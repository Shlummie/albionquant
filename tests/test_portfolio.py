"""Accounting, inventory conservation, request replay and private-mail linkage."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from siphoned.server import Store, market_key
from test_receiver import NOW, order
from test_trades import notification


class PortfolioTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temp.name) / "db"
        self.metadata = Path(self.temp.name) / "metadata.json"
        self.metadata.write_text(json.dumps({"items": {"T4_BAG": {"name": "Bag"}}, "by_index": {}}))
        self.store = Store(self.data_dir, self.metadata)
        self.store.ingest("west", "marketorders.ingest", {"Orders": [order("request", 100), order("offer", 150, ident=2)]}, NOW)
        self.key = market_key("west", "3008", "T4_BAG", 1, 0)
        self.serial = 0

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def request(self, action, *, key=None, now=NOW + 10, **fields):
        key = key or self.key
        self.serial += 1
        body = {"action": action, "key": key, "request_id": f"request-{self.serial}", "mode": self.store.mode}
        if self.store.portfolio.is_managed(key):
            body["expected_revision"] = self.store.portfolio.positions(now=now)[key]["revision"]
        body.update(fields)
        return body

    def act(self, action, *, key=None, now=NOW + 10, **fields):
        return self.store.portfolio.action(self.request(action, key=key, now=now, **fields), now)

    def adopt(self, owned=0, listed=0, pending=0, cost=None, *, key=None, now=NOW):
        key = key or self.key
        self.store.set_position({"key": key, "owned_units": owned, "listed_units": listed,
                                 "open_buy_units": pending, "avg_buy_price": cost, "own_sales_per_day": None})
        return self.act("adopt", key=key, now=now, expected_owned_units=owned,
                        expected_listed_units=listed, expected_open_buy_units=pending,
                        expected_avg_buy_price=cost, buy_order_price=90, sell_order_price=150)

    def market(self, now=NOW + 100):
        return self.store.portfolio.positions(now=now)[self.key]

    def snapshot(self):
        return "\n".join(self.store.db.iterdump())

    def capture(self, *, amount=3, price=150, mail=123, now=NOW + 10):
        return self.store.ingest_private("west", "marketnotifications", notification(mail_id=mail, amount=amount, price=price), now)["id"]

    def review(self, trade_id, *, order_id=None, now=NOW + 20, **fields):
        position = self.market(now)
        self.serial += 1
        body = {"action": "record_execution", "id": trade_id, "market_key": self.key,
                "request_id": f"review-{self.serial}", "expected_revision": position["revision"],
                "expected_owned_units": position["owned_units"], "expected_listed_units": position["listed_units"],
                "remove_listed_units": 3 if order_id else 0, "order_id": order_id, "mode": "live"}
        body.update(fields)
        return body

    def test_adopt_preserves_stock_pending_and_requires_prices_and_snapshot(self):
        self.store.set_position({"key": self.key, "owned_units": 10, "listed_units": 6,
                                 "open_buy_units": 4, "avg_buy_price": 80, "own_sales_per_day": 1.5})
        request = self.request("adopt", expected_owned_units=10, expected_listed_units=6,
                               expected_open_buy_units=4, expected_avg_buy_price=80)
        original = self.snapshot()
        with self.assertRaisesRegex(ValueError, "buy_order_price"):
            self.store.portfolio.action(request, NOW)
        self.assertEqual(original, self.snapshot())
        for changed in ({"expected_owned_units": 9}, {"expected_avg_buy_price": 81}):
            with self.assertRaisesRegex(ValueError, "changed"):
                self.store.portfolio.action(dict(request, buy_order_price=90, sell_order_price=150, **changed), NOW)
        result = self.store.portfolio.action(dict(request, buy_order_price=90, sell_order_price=150), NOW)
        self.assertEqual(len(result["order_ids"]), 2)
        market = self.market()
        self.assertEqual((market["owned_units"], market["listed_units"], market["open_buy_units"]), (10, 6, 4))
        self.assertEqual(market["avg_buy_price"], 80)
        self.assertEqual(market["own_sales_per_day"], 1.5)
        self.assertEqual(market["reserved_silver"], 360)
        self.assertTrue(market["opening_fees_unknown"])
        self.assertEqual(market["fees_paid"], 0)

    def test_fifo_acquisition_sale_tax_and_immediate_fees(self):
        self.adopt()
        self.act("buy", quantity=3, unit_price=100, fee=6, filled_at=NOW + 1)
        self.act("buy", quantity=2, unit_price=120, fee=0, filled_at=NOW + 2)
        response = self.act("sell", quantity=4, unit_price=150, tax=24, fee=5, filled_at=NOW + 3)
        market = self.market()
        self.assertEqual(market["owned_units"], 1)
        self.assertEqual(market["avg_buy_price"], 120)
        self.assertEqual(market["inventory_cost"], 120)
        self.assertEqual(market["realized_margin_known"], 156)  # 600 - 24 - (300 + 120)
        self.assertEqual(market["realized_pnl"], 145)  # fees 6 + 5, expensed once
        self.assertFalse(market["pnl_is_estimated"])
        execution = next(x for x in self.store.portfolio.page()["executions"] if x["id"] == response["execution_id"])
        self.assertEqual(execution["cost_basis"], 420)
        self.assertEqual([lot["quantity"] for lot in execution["lot_allocations"]], [3, 1])

    def test_partial_buy_fill_reprice_cancel_and_wallet_is_not_double_debited(self):
        self.adopt()
        self.store.set_settings({"free_silver": 5000, "bankroll": 10000})
        before = self.store.settings()
        order_id = self.act("order", side="buy", quantity=10, unit_price=90)["order_id"]
        self.assertEqual(self.market()["reserved_silver"], 900)
        self.act("fill", order_id=order_id, quantity=4, filled_at=NOW + 10)
        self.assertEqual((self.market()["owned_units"], self.market()["open_buy_units"]), (4, 6))
        self.assertEqual(self.market()["reserved_silver"], 540)
        self.act("reprice", order_id=order_id, unit_price=95, now=NOW + 11)
        self.assertEqual(self.market()["reserved_silver"], 570)
        self.act("cancel", order_id=order_id)
        self.assertEqual(self.market()["open_buy_units"], 0)
        self.assertEqual(self.market()["reserved_silver"], 0)
        self.assertAlmostEqual(self.market()["fees_paid"], 22.5 + 14.25)
        self.assertAlmostEqual(self.market()["realized_pnl"], -36.75)
        self.assertEqual(self.store.settings(), before)

    def test_sell_order_partial_fills_and_reprice_expense(self):
        self.adopt(owned=10, cost=100)
        order_id = self.act("order", side="sell", quantity=6, unit_price=150, fee=9)["order_id"]
        self.act("fill", order_id=order_id, quantity=2, tax=12)
        self.act("reprice", order_id=order_id, unit_price=140, fee=7, now=NOW + 11)
        self.act("fill", order_id=order_id, quantity=4, tax=22.4, now=NOW + 12)
        market = self.market()
        self.assertEqual((market["owned_units"], market["listed_units"]), (4, 0))
        self.assertAlmostEqual(market["realized_pnl"], 209.6)
        order = self.store.portfolio.page()["orders"][0]
        self.assertEqual((order["filled_quantity"], order["remaining_quantity"], order["status"]), (6, 0, "filled"))
        self.assertEqual(order["fees_paid"], 16)

    def test_unknown_basis_is_not_zero_and_known_subtotal_is_partial(self):
        self.adopt(owned=3, cost=None)
        self.act("buy", quantity=2, unit_price=100)
        self.assertIsNone(self.market()["avg_buy_price"])
        self.act("sell", quantity=4, unit_price=150, tax=0)
        market = self.market()
        self.assertEqual(market["unmatched_sale_units"], 3)
        self.assertIsNone(market["realized_pnl"])
        self.assertEqual(market["realized_margin_known"], 50)
        self.assertEqual(market["inventory_cost"], 100)
        self.assertEqual(market["unknown_cost_units"], 0)
        self.assertIsNone(self.store.portfolio.page()["summary"]["realized_pnl"])

    def test_request_replay_survives_restart_and_different_payload_rejected(self):
        self.adopt()
        request = self.request("buy", quantity=2, unit_price=100, fee=3)
        first = self.store.portfolio.action(request, NOW + 10)
        self.store.close()
        self.store = Store(self.data_dir, self.metadata)
        second = self.store.portfolio.action(request, NOW + 20)
        self.assertTrue(second["duplicate"])
        self.assertEqual(first["execution_id"], second["execution_id"])
        self.assertEqual(self.market()["owned_units"], 2)
        self.assertEqual(self.market()["fees_paid"], 3)
        with self.assertRaisesRegex(ValueError, "different contents"):
            self.store.portfolio.action(dict(request, quantity=3), NOW + 30)

    def test_concurrent_retries_and_racing_forms_change_stock_once(self):
        self.adopt(owned=10, cost=100)

        def race(bodies):
            barrier, results = threading.Barrier(len(bodies)), []

            def submit(body):
                barrier.wait()
                try:
                    results.append(self.store.portfolio.action(body, NOW + 10))
                except ValueError as error:
                    results.append(error)
            threads = [threading.Thread(target=submit, args=(body,)) for body in bodies]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            return results

        retry = self.request("sell", quantity=2, unit_price=150, tax=0)
        results = race([retry] * 6)
        self.assertEqual(sum(bool(result.get("duplicate")) for result in results), 5)
        self.assertEqual(self.market()["owned_units"], 8)
        # Separate forms opened at the same revision: only the first may apply.
        forms = [self.request("sell", quantity=2, unit_price=150, tax=0) for _ in range(6)]
        results = race(forms)
        self.assertEqual(sum(isinstance(result, dict) for result in results), 1)
        self.assertEqual(self.market()["owned_units"], 6)
        self.assertEqual(len(self.store.portfolio.page()["executions"]), 2)

    def test_stale_revision_and_mode_fail_without_mutation(self):
        self.adopt()
        stale = self.request("buy", quantity=2, unit_price=100)
        self.act("fee", amount=1, note="test")
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, "changed"):
            self.store.portfolio.action(stale, NOW + 20)
        self.assertEqual(self.snapshot(), before)
        wrong_mode = self.request("buy", quantity=2, unit_price=100, mode="demo")
        with self.assertRaisesRegex(ValueError, "mode changed"):
            self.store.portfolio.action(wrong_mode, NOW + 20)
        self.assertEqual(self.snapshot(), before)

    def test_invalid_note_does_not_mutate_accounting(self):
        self.adopt(owned=5, cost=100)
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, "control characters"):
            self.act("sell", quantity=2, unit_price=150, tax=0, note="invalid\x00note")
        self.assertEqual(self.snapshot(), before)

    def test_failed_execution_write_rolls_back_consumed_lots_and_request(self):
        self.adopt(owned=5, cost=100)
        before = self.snapshot()
        with patch.object(self.store.portfolio, "_insert", side_effect=RuntimeError("write failure")):
            with self.assertRaisesRegex(RuntimeError, "write failure"):
                self.act("sell", quantity=2, unit_price=150, tax=0)
        self.assertEqual(self.snapshot(), before)

    def test_oversells_unlisted_and_overfills_cannot_corrupt_reservations(self):
        self.adopt(owned=5, listed=4, cost=100)
        sell_order = self.store.portfolio.page()["orders"][0]["id"]
        for action, fields in (("sell", {"quantity": 2, "unit_price": 150}),
                               ("order", {"side": "sell", "quantity": 2, "unit_price": 150}),
                               ("fill", {"order_id": sell_order, "quantity": 5})):
            before = self.snapshot()
            with self.subTest(action=action), self.assertRaises(ValueError):
                self.act(action, **fields)
            self.assertEqual(self.snapshot(), before)

    def test_reconcile_requires_no_orders_and_does_not_create_profit(self):
        self.adopt(owned=5, listed=2, cost=100)
        with self.assertRaisesRegex(ValueError, "open orders"):
            self.act("reconcile", owned_units=9, avg_buy_price=80, reason="Physical stock count")
        self.act("cancel", order_id=self.store.portfolio.page()["orders"][0]["id"])
        self.act("sell", quantity=1, unit_price=150, tax=0)
        self.act("reconcile", owned_units=9, avg_buy_price=80, reason="Physical stock count")
        self.assertEqual(self.market()["owned_units"], 9)
        self.assertEqual(self.market()["avg_buy_price"], 80)
        self.assertEqual(self.market()["realized_pnl"], 50)
        self.assertEqual(self.market()["reconciliation_count"], 1)

    def test_manual_position_editor_cannot_overwrite_ledger_counts(self):
        self.adopt(owned=5, cost=100)
        with self.assertRaisesRegex(ValueError, "trade ledger"):
            self.store.set_position({"key": self.key, "owned_units": 6})
        self.store.set_position({"key": self.key, "own_sales_per_day": 2.5})
        self.assertEqual(self.market()["own_sales_per_day"], 2.5)
        self.assertEqual(self.market()["owned_units"], 5)

    def test_logged_turnover_uses_elapsed_days_and_never_mail_receipt_time(self):
        self.adopt(owned=20, cost=100)
        for index, stamp in enumerate((NOW + 100, NOW + 300, NOW + 900)):
            self.act("sell", quantity=2, unit_price=150, tax=0, filled_at=stamp, now=stamp)
        self.act("sell", quantity=5, unit_price=150, tax=0, now=NOW + 1000)
        self.assertIsNone(self.market(NOW + 1000)["execution_sales_per_day"])
        after = self.market(NOW + 2 * 86400)
        self.assertEqual(after["execution_sales_per_day"], 3)
        self.assertEqual(after["timestamped_sale_units"], 6)
        self.assertEqual(after["unknown_time_sale_units"], 5)
        self.assertIsNone(self.market(NOW + 10 * 86400)["execution_sales_per_day"])

    def test_future_and_pre_reprice_execution_times_rejected(self):
        self.adopt()
        with self.assertRaisesRegex(ValueError, "future"):
            self.act("buy", quantity=1, unit_price=100, filled_at=NOW + 100)
        order_id = self.act("order", side="buy", quantity=1, unit_price=100, now=NOW + 10)["order_id"]
        self.act("reprice", order_id=order_id, unit_price=101, now=NOW + 20)
        with self.assertRaisesRegex(ValueError, "predates"):
            self.act("fill", order_id=order_id, quantity=1, filled_at=NOW + 15, now=NOW + 30)

    def test_private_sale_records_once_with_snapshot_tax_and_no_inferred_time(self):
        self.adopt(owned=10, listed=6, cost=100)
        trade_id = self.capture()
        self.store.set_settings({"tax_rate": .08})
        order_id = self.store.portfolio.page()["orders"][0]["id"]
        body = self.review(trade_id, order_id=order_id)
        result = self.store.trades.review(body, NOW + 20)
        market = self.market()
        self.assertEqual((market["owned_units"], market["listed_units"]), (7, 3))
        self.assertEqual(market["realized_pnl"], 132)
        execution = self.store.portfolio.page()["executions"][0]
        self.assertEqual(execution["tax"], 18)
        self.assertTrue(execution["tax_estimated"])
        self.assertIsNone(execution["filled_at"])
        self.assertEqual(execution["mail_trade_id"], trade_id)
        self.assertEqual(execution["id"], result["execution_id"])
        self.assertTrue(self.store.trades.review(body, NOW + 30)["duplicate"])
        with self.assertRaisesRegex(ValueError, "already accounted"):
            self.store.trades.review(dict(body, request_id="different"), NOW + 30)
        self.assertEqual(self.market()["owned_units"], 7)
        self.assertEqual(len(self.store.portfolio.page()["executions"]), 1)

    def test_private_actual_tax_overrides_snapshot_and_legacy_apply_blocked(self):
        self.adopt(owned=10, cost=100)
        trade_id = self.capture()
        old = {"id": trade_id, "action": "apply_inventory", "market_key": self.key,
               "expected_owned_units": 10, "expected_listed_units": 0, "remove_listed_units": 0}
        with self.assertRaisesRegex(ValueError, "ledger tracking"):
            self.store.trades.review(old, NOW + 20)
        self.store.trades.review(self.review(trade_id, tax=10), NOW + 20)
        execution = self.store.portfolio.page()["executions"][0]
        self.assertEqual(execution["tax"], 10)
        self.assertFalse(execution["tax_estimated"])
        self.assertEqual(self.market()["realized_pnl"], 140)

    def test_link_existing_execution_does_not_double_count_stock_or_profit(self):
        self.adopt(owned=10, cost=100)
        execution_id = self.act("sell", quantity=3, unit_price=150, tax=18)["execution_id"]
        trade_id = self.capture()
        before = self.market()
        body = {"action": "link_execution", "id": trade_id, "execution_id": execution_id, "request_id": "link-1"}
        result = self.store.trades.review(body, NOW + 20)
        after = self.market()
        self.assertTrue(result["application"]["linked_existing"])
        self.assertEqual((after["owned_units"], after["realized_pnl"]), (before["owned_units"], before["realized_pnl"]))
        self.assertEqual(len(self.store.portfolio.page()["executions"]), 1)
        self.assertTrue(self.store.trades.review(body, NOW + 30)["duplicate"])
        other_mail = self.capture(mail=124)
        with self.assertRaisesRegex(ValueError, "unlinked"):
            self.store.trades.review(dict(body, id=other_mail, request_id="link-2"), NOW + 30)

    def test_link_requires_exact_quantity_price_market_and_terminal_mail_stays_terminal(self):
        self.adopt(owned=10, cost=100)
        execution_id = self.act("sell", quantity=2, unit_price=150, tax=0)["execution_id"]
        trade_id = self.capture()
        with self.assertRaisesRegex(ValueError, "exactly match"):
            self.store.trades.review({"action": "link_execution", "id": trade_id,
                "execution_id": execution_id, "request_id": "bad-match"}, NOW + 20)
        self.store.trades.review({"action": "record_only", "id": trade_id}, NOW + 20)
        with self.assertRaisesRegex(ValueError, "already accounted"):
            self.store.trades.review(self.review(trade_id), NOW + 30)
        self.assertEqual(self.market()["owned_units"], 8)

    def test_demo_mode_and_exports_are_isolated_and_fee_audit_complete(self):
        self.adopt(owned=5, cost=100)
        self.act("fee", amount=10, note="Known setup fee")
        live = self.store.portfolio.export()
        self.store.mode = "demo"
        self.assertEqual(self.store.portfolio.page()["summary"]["managed_markets"], 0)
        demo_key = self.store.markets("demo", NOW)[0]["key"]
        self.adopt(owned=1, cost=5, key=demo_key)
        self.act("sell", key=demo_key, quantity=1, unit_price=10, tax=0)
        demo = self.store.portfolio.export()
        self.assertEqual(len(demo["markets"]), 1)
        self.assertEqual(demo["summary"]["realized_pnl"], 5)
        self.assertFalse(any(fee["note"] == "Known setup fee" for fee in demo["fees"]))
        self.store.mode = "live"
        self.assertEqual(self.store.portfolio.page()["summary"]["realized_pnl"], -10)
        self.assertEqual({row["action"] for row in live["audit"]}, {"adopt", "fee"})
        self.assertTrue(live["scope_notes"])
        self.assertEqual(len(live["lots"]), 1)


if __name__ == "__main__":
    unittest.main()
