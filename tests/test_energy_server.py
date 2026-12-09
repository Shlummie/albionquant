"""Live-only Energy endpoints, concurrent legacy reads, and complete exports.

All fixtures use disposable SQLite stores. The thread tests coordinate at lock
acquisition, rather than relying on a sleep or a particular scheduler speed.
"""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from siphoned.arb import ENERGY_ID
from siphoned.server import Store, TICKS_EPOCH, market_key
from test_receiver import NOW, order
from test_trades import notification


class _ObservedLock:
    """Signal when one reader reaches the real, currently held store lock."""

    def __init__(self, lock):
        self.lock = lock
        self.reader = None
        self.attempted = threading.Event()

    def __enter__(self):
        if threading.current_thread() is self.reader:
            self.attempted.set()
        self.lock.acquire()
        return self

    def __exit__(self, *exc):
        self.lock.release()


class EnergyServerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.metadata = Path(self.temp.name) / "metadata.json"
        self.metadata.write_text(json.dumps({
            "items": {
                ENERGY_ID: {"name": "Siphoned Energy", "index": "101"},
                "T4_BAG": {"name": "Adept's Bag", "index": "102"},
            },
            "by_index": {"101": ENERGY_ID, "102": "T4_BAG"},
        }))
        self.store = Store(Path(self.temp.name) / "db", self.metadata)
        self.key = market_key("west", "2004", ENERGY_ID, 1, 0)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def snapshot(self):
        return "\n".join(self.store.db.iterdump())

    def observe(self, rows=None, server="west"):
        if rows is None:
            rows = [order("offer", 150, 4, item=ENERGY_ID, city="2004")]
        return self.store.ingest(server, "marketorders.ingest", {"Orders": rows}, NOW)

    def history(self, *, server="europe", city="2004", item=ENERGY_ID,
                finish=NOW - 21600, amount=12, price=140):
        return self.store.ingest(server, "markethistories.ingest", {
            "AlbionId": 101 if item == ENERGY_ID else 102,
            "LocationId": city, "QualityLevel": 1, "Timescale": 1,
            "MarketHistories": [{
                "Timestamp": int(finish * 10000000) + TICKS_EPOCH,
                "ItemAmount": amount, "SilverAmount": amount * price * 10000,
            }],
        }, NOW)

    def read_while_energy_holds_live_mode(self, operation):
        """Force a legacy reader to wait until the original demo mode returns.

        Before the fix, each reader selected live mode before waiting for this
        lock. After the fix, it waits first, then correctly selects demo mode.
        """
        self.assertEqual(self.store.mode, "demo")
        original_lock = self.store.lock
        observed = _ObservedLock(original_lock)
        results, errors = [], []

        def read():
            try:
                results.append(operation())
            except BaseException as error:
                errors.append(error)

        reader = threading.Thread(target=read, name="legacy-reader", daemon=True)
        observed.reader = reader
        self.store.lock = observed
        try:
            with self.store._energy_live():
                self.assertEqual(self.store.mode, "live")
                reader.start()
                reached_lock = observed.attempted.wait(5)
            reader.join(5)
            self.assertTrue(reached_lock, "The legacy reader never reached the held store lock")
            self.assertFalse(reader.is_alive(), "The legacy reader did not finish after the lock released")
            self.assertEqual(self.store.mode, "demo")
            if errors:
                raise errors[0]
            self.assertEqual(len(results), 1)
            return results[0]
        finally:
            self.store.lock = original_lock

    def test_default_settings_read_waits_for_legacy_mode_restoration(self):
        self.store.set_settings({"bankroll": 123})
        self.store.mode = "demo"
        self.store.set_settings({"bankroll": 987654})
        result = self.read_while_energy_holds_live_mode(self.store.settings)
        self.assertEqual(result["bankroll"], 987654)
        self.assertEqual(self.store.settings("live")["bankroll"], 123)

    def test_default_markets_read_waits_for_legacy_mode_restoration(self):
        self.observe()
        self.store.mode = "demo"
        expected = self.store.markets("demo", NOW)
        result = self.read_while_energy_holds_live_mode(lambda: self.store.markets(now=NOW))
        self.assertEqual(result, expected)
        self.assertFalse(any(row["item_id"] == ENERGY_ID for row in result))
        self.assertEqual([row["key"] for row in self.store.markets("live", NOW)], [self.key])

    def test_legacy_demo_history_never_fetches_during_concurrent_energy_read(self):
        self.observe()
        self.store.mode = "demo"
        before = self.snapshot()
        with patch("siphoned.server.urlopen", side_effect=AssertionError("Demo history must not use the network")) as network:
            result = self.read_while_energy_holds_live_mode(lambda: self.store.fetch_history(self.key))
        self.assertTrue(result["ok"])
        self.assertEqual(result["count"], 0)
        self.assertIn("synthetic", result["message"])
        network.assert_not_called()
        self.assertEqual(self.snapshot(), before)

    def test_rejected_energy_mutation_restores_mode_and_leaves_both_ledgers_unchanged(self):
        self.store.arb_position({"key": self.key, "owned_units": 5, "avg_buy_price": 100})
        self.store.arb_action({
            "action": "adopt", "key": self.key, "request_id": "adopt-restoration",
            "expected_owned_units": 5, "expected_listed_units": 0,
            "expected_open_buy_units": 0, "expected_avg_buy_price": 100,
        })
        self.store.mode = "demo"
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, "changed since"):
            self.store.arb_action({
                "action": "buy", "key": self.key, "request_id": "stale-energy-write",
                "quantity": 2, "unit_price": 110, "expected_revision": 99,
            })
        self.assertEqual(self.store.mode, "demo")
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.store.positions("live")[self.key]["owned_units"], 5)
        self.assertEqual(self.store.positions("demo"), {})

    def test_unexpected_nested_export_failure_restores_legacy_mode(self):
        self.store.mode = "demo"
        before = self.snapshot()
        with patch("siphoned.server.build_arbitrage", side_effect=RuntimeError("injected route failure")):
            with self.assertRaisesRegex(RuntimeError, "injected route failure"):
                self.store.arb_export()
        self.assertEqual(self.store.mode, "demo")
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.store.settings()["bankroll"], self.store.settings("demo")["bankroll"])
        # Successful subsequent calls must still use live Energy data and
        # restore the same legacy mode after the exception has been handled.
        result = self.store.arb_state(NOW)
        self.assertEqual(result["mode"], "live")
        self.assertEqual(result["settings"]["bankroll"], self.store.settings("live")["bankroll"])
        self.assertEqual(self.store.mode, "demo")

    def test_export_retains_raw_expired_and_off_route_observations_and_histories(self):
        self.store.set_arb_settings({"server": "europe"})
        current_key = market_key("europe", "2004", ENERGY_ID, 1, 0)
        off_route_key = market_key("europe", "3005", ENERGY_ID, 1, 0)
        expired = order("offer", 160, 9, item=ENERGY_ID, city="2004", ident="expired")
        expired["Expires"] = NOW + 10
        self.observe([
            order("request", 100, 5, item=ENERGY_ID, city="2004", ident="bid"),
            order("offer", 150, 4, item=ENERGY_ID, city="2004", ident="live"),
            expired,
            order("offer", 200, 11, item=ENERGY_ID, city="3005", ident="off-route"),
            order("offer", 50000, 7, item="T4_BAG", city="1002", ident="unrelated"),
        ], server="europe")
        self.observe(server="west")
        self.history()
        self.history(city="3005", amount=7, price=200)
        self.history(finish=NOW - 20 * 86400, amount=3, price=90)
        self.history(item="T4_BAG", amount=99, price=50000)
        self.history(server="west", amount=88, price=170)
        self.store.arb_position({"key": current_key, "owned_units": 6, "avg_buy_price": 120})
        # Preserve manual opening holdings from other cities/items and a demo
        # position with the same key; export must neither merge nor erase them.
        with self.store.db:
            for mode, key, owned in (
                ("live", off_route_key, 8),
                ("live", self.key, 77),
                ("live", market_key("europe", "1002", "T4_BAG", 1, 0), 55),
                ("demo", current_key, 999),
            ):
                self.store.db.execute("INSERT INTO positions VALUES (?,?,?)",
                                      (mode, key, json.dumps({"owned_units": owned})))
        self.store.mode = "demo"
        before = self.snapshot()
        with patch("siphoned.server.time.time", return_value=NOW + 100):
            result = self.store.arb_export()
        self.assertEqual(self.store.mode, "demo")
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(result["settings"]["server"], "europe")
        self.assertEqual(result["portfolio"]["mode"], "live")
        self.assertEqual(set(result["positions"]), {current_key, off_route_key})
        self.assertEqual(result["positions"][current_key]["owned_units"], 6)
        self.assertEqual(result["positions"][off_route_key]["owned_units"], 8)

        observations = result["observations"]
        self.assertEqual({(row["market_key"], row["side"]) for row in observations},
                         {(current_key, "bid"), (current_key, "ask"), (off_route_key, "ask")})
        for row in observations:
            self.assertIsInstance(row["info"], dict)
            self.assertIsInstance(row["orders"], list)
            self.assertEqual(row["info"]["server"], "europe")
            self.assertEqual(row["info"]["item_id"], ENERGY_ID)
            self.assertEqual(row["seen"], NOW)
        raw_ask = next(row for row in observations
                       if row["market_key"] == current_key and row["side"] == "ask")
        self.assertEqual({row["id"] for row in raw_ask["orders"]}, {"live", "expired"})
        retained = next(row for row in raw_ask["orders"] if row["id"] == "expired")
        self.assertEqual((retained["price"], retained["amount"], retained["expires"]), (160, 9, NOW + 10))
        derived = next(row for row in result["markets"] if row["key"] == current_key)
        self.assertEqual([row["id"] for row in derived["ask_orders"]], ["live"])
        self.assertNotIn(off_route_key, {row["key"] for row in result["markets"]})

        histories = result["histories"]
        self.assertEqual(len(histories), 3)
        self.assertEqual({row["city_id"] for row in histories}, {"2004", "3005"})
        self.assertTrue(all(row["server"] == "europe" and row["item_id"] == ENERGY_ID
                            for row in histories))
        old = next(row for row in histories if row["finish"] == NOW - 20 * 86400)
        self.assertEqual((old["amount"], old["silver"], old["duration"], old["source"]),
                         (3, 270, 21600, "local capture"))
        # Exercise the same strict JSON serialization used by the HTTP response.
        self.assertEqual(json.loads(json.dumps(result, allow_nan=False))["observations"], observations)

    def test_export_preserves_matching_mail_conflict_and_review_audits_only(self):
        self.store.set_arb_settings({"server": "europe"})
        first = self.store.ingest_private("europe", "marketnotifications",
            notification(mail_id=11, item=ENERGY_ID, city="2004", amount=3, price=100), NOW)["id"]
        conflict = self.store.ingest_private("europe", "marketnotifications",
            notification(mail_id=11, item=ENERGY_ID, city="2004", amount=4, price=101), NOW + 1)
        self.assertTrue(conflict["conflict"])
        reviewed = self.store.ingest_private("europe", "marketnotifications",
            notification(mail_id=12, item=ENERGY_ID, city="3005", amount=2, price=150), NOW)["id"]
        self.store.arb_mail_review({"id": reviewed, "action": "record_only"})
        unrelated = self.store.ingest_private("europe", "marketnotifications",
            notification(mail_id=21, item="T4_BAG"), NOW)["id"]
        self.store.trades.review({"id": unrelated, "action": "record_only"}, NOW + 2)
        other_server = self.store.ingest_private("west", "marketnotifications",
            notification(mail_id=31, item=ENERGY_ID), NOW)["id"]
        self.store.mode = "demo"
        before = self.snapshot()
        result = self.store.arb_export()
        self.assertEqual(self.store.mode, "demo")
        self.assertEqual(self.snapshot(), before)
        mails = result["mails"]
        self.assertEqual(mails["total"], 2)
        self.assertEqual({row["id"] for row in mails["rows"]}, {first, reviewed})
        self.assertTrue(all(row["server"] == "europe" and row["item_id"] == ENERGY_ID
                            for row in mails["rows"]))
        original = next(row for row in mails["rows"] if row["id"] == first)
        self.assertTrue(original["conflict"])
        self.assertEqual((original["quantity"], original["unit_price"]), (3, 100))
        self.assertEqual(next(row for row in mails["rows"] if row["id"] == reviewed)["status"], "recorded")
        audit = mails["audit"]
        self.assertEqual(len(audit), 4)
        self.assertEqual({row["trade_id"] for row in audit}, {first, reviewed})
        self.assertEqual({row["kind"] for row in audit}, {"received", "conflict", "record_only"})
        conflicting = next(row for row in audit if row["kind"] == "conflict")
        self.assertEqual((conflicting["content"]["quantity"], conflicting["content"]["unit_price"]), (4, 101))
        self.assertEqual(next(row for row in audit if row["kind"] == "record_only")["trade_id"], reviewed)
        stored_ids = {row[0] for row in self.store.db.execute("SELECT id FROM private_trades")}
        self.assertEqual(stored_ids, {first, reviewed, unrelated, other_server})
        self.assertEqual(json.loads(json.dumps(result, allow_nan=False))["mails"]["audit"], audit)


if __name__ == "__main__":
    unittest.main()
