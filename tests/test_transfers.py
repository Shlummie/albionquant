"""Inventory conservation, FIFO provenance and atomic inter-city accounting."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from siphoned.server import Store, market_key
from test_receiver import NOW, order


ENERGY = "UNIQUE_GVGTOKEN_GENERIC"


class TransferTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temp.name) / "db"
        self.metadata = Path(self.temp.name) / "metadata.json"
        self.metadata.write_text(json.dumps({"items": {ENERGY: {"name": "Siphoned Energy"}}, "by_index": {}}))
        self.store = Store(self.data_dir, self.metadata)
        self.source = market_key("west", "2004", ENERGY, 1, 0)
        self.destination = market_key("west", "1002", ENERGY, 1, 0)
        self.third = market_key("west", "4002", ENERGY, 1, 0)
        self.serial = 0

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def request(self, action, key=None, **fields):
        key = key or self.source
        self.serial += 1
        body = {"action": action, "key": key, "mode": "live", "request_id": f"transfer-test-{self.serial}"}
        positions = self.store.portfolio.positions(now=NOW + 1000)
        if key in positions:
            body["expected_revision"] = positions[key]["revision"]
        if action == "transfer" and fields.get("destination_key") in positions:
            body["expected_destination_revision"] = positions[fields["destination_key"]]["revision"]
        body.update(fields)
        return body

    def act(self, action, key=None, now=NOW + 100, **fields):
        return self.store.portfolio.action(self.request(action, key, **fields), now)

    def adopt(self, key=None, owned=0, listed=0, pending=0, cost=None, now=NOW):
        key = key or self.source
        # This models saved opening holdings from the preceding application.
        # It deliberately needs no order-book observation for a supported city.
        with self.store.db:
            self.store.db.execute("INSERT OR REPLACE INTO positions VALUES ('live',?,?)",
                (key, json.dumps({"owned_units": owned, "listed_units": listed,
                    "open_buy_units": pending, "avg_buy_price": cost, "own_sales_per_day": 2})))
        return self.act("adopt", key, now=now, expected_owned_units=owned,
            expected_listed_units=listed, expected_open_buy_units=pending,
            expected_avg_buy_price=cost, buy_order_price=90, sell_order_price=200)

    def transfer(self, quantity, source=None, destination=None, travel_fee=7, **fields):
        return self.act("transfer", source or self.source,
            destination_key=destination or self.destination, quantity=quantity,
            travel_fee=travel_fee, **fields)

    def holdings(self, key=None):
        return self.store.portfolio.positions(now=NOW + 1000)[key or self.source]

    def snapshot(self):
        return "\n".join(self.store.db.iterdump())

    def test_adoption_without_quotes_preserves_opening_stock_and_orders(self):
        self.adopt(owned=10, listed=3, pending=2, cost=100)
        held = self.holdings()
        self.assertEqual((held["owned_units"], held["listed_units"], held["open_buy_units"]), (10, 3, 2))
        self.assertEqual(held["inventory_cost"], 1000)
        self.assertEqual(held["fees_paid"], 0)
        self.assertEqual(self.store.markets("live", NOW), [])

    def test_brecilien_adoption_before_capture_preserves_stock_and_orders(self):
        for server in ("west", "east", "europe"):
            with self.subTest(server=server):
                key = market_key(server, "5003", ENERGY, 1, 0)
                self.adopt(key, owned=12, listed=4, pending=3, cost=125)
                held = self.holdings(key)
                self.assertEqual((held["server"], held["city_id"], held["city"]),
                                 (server, "5003", "Brecilien"))
                self.assertEqual((held["owned_units"], held["listed_units"], held["open_buy_units"]),
                                 (12, 4, 3))
                self.assertEqual(held["inventory_cost"], 1500)
                self.assertEqual(held["fees_paid"], 0)
                self.assertEqual(held["revision"], 1)
        self.assertEqual(self.store.markets("live", NOW), [])

    def test_unobserved_adoption_allowlist_is_exact(self):
        bad_keys = [market_key("west", "3005", ENERGY, 1, 0),
                    market_key("west", "1002", ENERGY, 2, 0),
                    market_key("west", "1002", ENERGY, 1, 1),
                    market_key("other", "1002", ENERGY, 1, 0),
                    market_key("west", "1002", "T4_BAG", 1, 0),
                    market_key("west", "5000", ENERGY, 1, 0),
                    market_key("west", "5003", ENERGY, 2, 0),
                    market_key("west", "5003", ENERGY, 1, 1),
                    market_key("west", "5003", "T4_BAG", 1, 0),
                    "west|1002|UNIQUE_GVGTOKEN_GENERIC|01|0"]
        for key in bad_keys:
            before = self.snapshot()
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "active dataset"):
                self.act("adopt", key, expected_owned_units=0,
                         expected_listed_units=0, expected_open_buy_units=0)
            self.assertEqual(before, self.snapshot())

    def test_partial_transfer_conserves_lots_cost_and_reservations_without_sale(self):
        self.adopt()
        self.adopt(self.destination, owned=2, cost=200)
        self.act("buy", quantity=3, unit_price=100, now=NOW + 1)
        self.act("buy", quantity=4, unit_price=150, now=NOW + 2)
        buy_id = self.act("order", side="buy", quantity=6, unit_price=80, fee=0)["order_id"]
        sell_id = self.act("order", side="sell", quantity=2, unit_price=200, fee=0)["order_id"]
        old_lots = [dict(lot) for lot in self.store.portfolio._lots("live", self.source)]
        before = self.store.portfolio.page(NOW + 100)
        result = self.transfer(5)
        source, destination = self.holdings(), self.holdings(self.destination)
        after = self.store.portfolio.page(NOW + 101)
        self.assertEqual((source["owned_units"], destination["owned_units"]), (2, 7))
        self.assertEqual((source["listed_units"], source["open_buy_units"]), (2, 6))
        self.assertEqual(source["inventory_cost"], 300)
        self.assertEqual(destination["inventory_cost"], 1000)
        self.assertEqual(after["summary"]["inventory_cost_known"], before["summary"]["inventory_cost_known"])
        self.assertEqual(after["summary"]["owned_units"], before["summary"]["owned_units"])
        self.assertEqual(after["executions"], before["executions"])
        self.assertEqual(after["summary"]["realized_margin_known"], 0)
        self.assertEqual(after["summary"]["realized_pnl"], -7)
        self.assertEqual([o["id"] for o in after["orders"]], [buy_id, sell_id])
        moved = after["transfers"][0]
        self.assertEqual(moved["id"], result["transfer_id"])
        self.assertEqual(moved["cost_basis"], 600)
        self.assertEqual([a["quantity"] for a in moved["lot_allocations"]], [3, 2])
        destination_lots = {lot["id"]: dict(lot) for lot in self.store.portfolio._lots("live", self.destination)}
        for old, allocation in zip(old_lots, moved["lot_allocations"]):
            copied = destination_lots[allocation["destination_lot_id"]]
            self.assertEqual((copied["created_at"], copied["unit_cost"], copied["source"]),
                             (old["created_at"], old["unit_cost"], old["source"]))
            self.assertEqual(copied["origin_lot_id"], old["origin_lot_id"])
            self.assertEqual(copied["parent_lot_id"], old["id"])
            self.assertEqual(copied["transfer_id"], moved["id"])
        self.assertEqual(source["revision"], result["revision"])
        self.assertEqual(destination["revision"], result["destination_revision"])
        audit = self.store.portfolio.export()["audit"]
        self.assertTrue(any(a["key"] == self.source and a["action"] == "transfer" for a in audit))
        self.assertTrue(any(a["key"] == self.destination and a["action"] == "transfer_in" for a in audit))

    def test_destination_sale_uses_original_acquisition_sequence_and_fee_once(self):
        self.adopt()
        self.adopt(self.destination)
        self.act("buy", quantity=3, unit_price=100, now=NOW + 1)
        self.act("buy", self.destination, quantity=2, unit_price=200, now=NOW + 2)
        self.act("buy", quantity=4, unit_price=150, now=NOW + 3)
        self.transfer(5, travel_fee=7)
        result = self.act("sell", self.destination, quantity=4, unit_price=250, tax=40)
        page = self.store.portfolio.page(NOW + 100)
        sale = next(e for e in page["executions"] if e["id"] == result["execution_id"])
        self.assertEqual(sale["cost_basis"], 500)  # 3 old units at 100, then 1 at 200.
        self.assertEqual([a["quantity"] for a in sale["lot_allocations"]], [3, 1])
        self.assertEqual(self.holdings(self.destination)["inventory_cost"], 500)
        self.assertEqual(page["summary"]["inventory_cost_known"], 800)
        self.assertEqual(page["summary"]["realized_pnl"], 453)  # 1000 - 40 - 500 - 7.
        travel = [f for f in page["fees"] if f["kind"] == "travel"]
        self.assertEqual(len(travel), 1)
        self.assertEqual(travel[0]["key"], self.source)
        self.assertEqual(travel[0]["amount"], 7)

    def test_unknown_basis_survives_transfer_and_destination_sale(self):
        self.adopt(owned=2, cost=None)
        self.adopt(self.destination)
        self.act("buy", quantity=3, unit_price=100)
        self.transfer(4, travel_fee=0)
        moved = self.store.portfolio.page()["transfers"][0]
        self.assertIsNone(moved["cost_basis"])
        self.assertEqual(moved["cost_basis_known"], 200)
        self.assertEqual(moved["unknown_cost_units"], 2)
        self.assertIsNone(self.holdings(self.destination)["avg_buy_price"])
        self.act("sell", self.destination, quantity=3, unit_price=150, tax=0)
        held = self.holdings(self.destination)
        self.assertIsNone(held["realized_pnl"])
        self.assertEqual(held["unmatched_sale_units"], 2)
        self.assertEqual(held["realized_margin_known"], 50)
        self.assertEqual(held["inventory_cost"], 100)
        self.assertIsNone(self.store.portfolio.page()["summary"]["realized_pnl"])

    def test_transfer_round_trip_keeps_original_lot_lineage(self):
        self.adopt(owned=10, cost=100)
        self.adopt(self.destination)
        self.adopt(self.third)
        original = dict(self.store.portfolio._lots("live", self.source)[0])
        self.transfer(6, travel_fee=1)
        self.transfer(4, source=self.destination, destination=self.third, travel_fee=2)
        self.transfer(3, source=self.third, destination=self.source, travel_fee=3)
        page = self.store.portfolio.page()
        self.assertEqual(page["summary"]["owned_units"], 10)
        self.assertEqual(page["summary"]["inventory_cost_known"], 1000)
        self.assertEqual(page["summary"]["realized_pnl"], -6)
        self.assertEqual(page["executions"], [])
        for key in (self.source, self.destination, self.third):
            for lot in self.store.portfolio._lots("live", key):
                self.assertEqual(lot["origin_lot_id"], original["id"])
                self.assertEqual(lot["created_at"], original["created_at"])
        self.assertEqual(len(self.store.portfolio.export()["transfers"]), 3)

    def test_listed_stock_and_unfilled_buys_cannot_be_moved(self):
        self.adopt(owned=5, listed=4, pending=50, cost=100)
        self.adopt(self.destination)
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, "unlisted"):
            self.transfer(2)
        self.assertEqual(before, self.snapshot())
        self.transfer(1, travel_fee=0)
        self.assertEqual((self.holdings()["owned_units"], self.holdings()["listed_units"]), (4, 4))
        self.assertEqual(self.holdings()["open_buy_units"], 50)

    def test_source_and_destination_revision_checks_are_atomic(self):
        self.adopt(owned=5, cost=100)
        self.adopt(self.destination)
        for changed_key in (self.source, self.destination):
            body = self.request("transfer", destination_key=self.destination, quantity=2, travel_fee=3)
            self.act("fee", changed_key, amount=1)
            before = self.snapshot()
            with self.subTest(changed_key=changed_key), self.assertRaisesRegex(ValueError, "changed"):
                self.store.portfolio.action(body, NOW + 200)
            self.assertEqual(before, self.snapshot())

    def test_retry_after_restart_preserves_stock_fee_and_transfer_id(self):
        self.adopt(owned=5, cost=100)
        self.adopt(self.destination)
        body = self.request("transfer", destination_key=self.destination, quantity=3, travel_fee=11)
        first = self.store.portfolio.action(body, NOW + 10)
        self.store.close()
        self.store = Store(self.data_dir, self.metadata)
        second = self.store.portfolio.action(body, NOW + 20)
        self.assertTrue(second["duplicate"])
        self.assertEqual(first["transfer_id"], second["transfer_id"])
        self.assertEqual((self.holdings()["owned_units"], self.holdings(self.destination)["owned_units"]), (2, 3))
        page = self.store.portfolio.page()
        self.assertEqual(len(page["transfers"]), 1)
        self.assertEqual(page["summary"]["fees_paid"], 11)
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, "different contents"):
            self.store.portfolio.action(dict(body, travel_fee=12), NOW + 30)
        self.assertEqual(before, self.snapshot())

    def test_unmanaged_destination_does_not_erase_manual_stock(self):
        self.adopt(owned=5, cost=100)
        with self.store.db:
            self.store.db.execute("INSERT INTO positions VALUES ('live',?,?)", (self.destination,
                json.dumps({"owned_units": 8, "listed_units": 3, "open_buy_units": 2, "avg_buy_price": 90})))
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, "Start ledger tracking"):
            self.transfer(2, expected_destination_revision=1)
        self.assertEqual(before, self.snapshot())

    def test_identity_and_mode_mismatches_do_not_move_stock(self):
        self.adopt(owned=5, cost=100)
        cases = [("east", ENERGY, 1, 0), ("west", "T4_BAG", 1, 0),
                 ("west", ENERGY, 2, 0), ("west", ENERGY, 1, 1)]
        for server, item, quality, enchantment in cases:
            raw = order(city="1002", item=item)
            raw.update(QualityLevel=quality, EnchantmentLevel=enchantment)
            self.store.ingest(server, "marketorders.ingest", {"Orders": [raw]}, NOW)
            key = market_key(server, "1002", item, quality, enchantment)
            self.adopt(key)
            before = self.snapshot()
            with self.subTest(case=(server, item, quality, enchantment)), self.assertRaisesRegex(ValueError, "same server"):
                self.transfer(1, destination=key)
            self.assertEqual(before, self.snapshot())
        self.adopt(self.destination)
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, "mode changed"):
            self.transfer(1, mode="demo")
        self.assertEqual(before, self.snapshot())

    def test_validation_and_late_write_failure_roll_back_every_table(self):
        self.adopt(owned=5, cost=100)
        self.adopt(self.destination)
        invalid = [{"quantity": 0}, {"quantity": 1.5}, {"travel_fee": -1},
                   {"travel_fee": None}, {"destination_key": self.source},
                   {"note": "bad\x00note"}]
        for change in invalid:
            body = self.request("transfer", destination_key=self.destination, quantity=2, travel_fee=3)
            body.update(change)
            before = self.snapshot()
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.store.portfolio.action(body, NOW + 100)
            self.assertEqual(before, self.snapshot())
        audit = self.store.portfolio._audit
        def fail_source_audit(mode, key, now, action, content):
            if action == "transfer":
                raise RuntimeError("audit write failed")
            return audit(mode, key, now, action, content)
        before = self.snapshot()
        with patch.object(self.store.portfolio, "_audit", side_effect=fail_source_audit):
            with self.assertRaisesRegex(RuntimeError, "audit write failed"):
                self.transfer(2)
        self.assertEqual(before, self.snapshot())

    def test_additive_migration_preserves_legacy_lot_contents(self):
        old_dir = Path(self.temp.name) / "old"
        old_dir.mkdir()
        db = sqlite3.connect(old_dir / "albion_quant.sqlite3")
        db.execute("""CREATE TABLE portfolio_lots(id INTEGER PRIMARY KEY AUTOINCREMENT,
            mode TEXT NOT NULL, market_key TEXT NOT NULL, remaining INTEGER NOT NULL,
            unit_cost REAL, created_at REAL NOT NULL, source TEXT NOT NULL)""")
        db.execute("INSERT INTO portfolio_lots VALUES (17,'live',?,4,99,?,'opening_inventory')", (self.source, NOW - 50))
        db.commit()
        db.close()
        migrated = Store(old_dir, self.metadata)
        try:
            lot = dict(migrated.db.execute("SELECT * FROM portfolio_lots WHERE id=17").fetchone())
            self.assertEqual((lot["remaining"], lot["unit_cost"], lot["created_at"], lot["source"]),
                             (4, 99, NOW - 50, "opening_inventory"))
            self.assertEqual(lot["origin_lot_id"], 17)
            self.assertIsNone(lot["parent_lot_id"])
            self.assertIsNone(lot["transfer_id"])
        finally:
            migrated.close()


if __name__ == "__main__":
    unittest.main()
