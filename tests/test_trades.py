"""Private mail identity, accounting boundaries, and inventory review tests."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

from siphoned.server import Store, market_key
from siphoned.trades import fingerprint
from test_receiver import NOW, order


def notification(mail_id=123, character="character-a", kind="SalesNotification",
                 amount=3, price=60000, item="T4_BAG", city="3008"):
    return {"CharacterId": character, "CharacterName": "Local Character",
            "NotificationType": kind,
            "Notification": {"Id": mail_id, "ItemTypeId": item, "LocationId": city,
                             "Amount": amount, "UnitPriceSilver": price,
                             "Expires": "2099-01-01T00:00:00Z", "TotalAfterTaxes": -99999}}


class TradeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temp.name) / "db"
        self.metadata = Path(self.temp.name) / "metadata.json"
        self.metadata.write_text(json.dumps({"items": {
            "T4_BAG": {"name": "Adept's Bag", "index": 2888},
            "T4_BAG@1": {"name": "Adept's Bag", "index": 2889}},
            "by_index": {"2888": "T4_BAG", "2889": "T4_BAG@1"}}))
        self.store = Store(self.data_dir, self.metadata)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def capture(self, payload=None, server="west", now=NOW):
        return self.store.ingest_private(server, "marketnotifications",
            payload if payload is not None else notification(), now)

    def observe(self, *, quality=1, server="west", item="T4_BAG", city="3008"):
        raw = order("offer", 60000, item=item, city=city)
        raw["QualityLevel"] = quality
        raw["EnchantmentLevel"] = int(item.rsplit("@", 1)[1]) if "@" in item else 0
        self.store.ingest(server, "marketorders.ingest", {"Orders": [raw]}, NOW)
        return market_key(server, city, item, quality, raw["EnchantmentLevel"])

    def holdings(self, key, owned=10, listed=6):
        self.store.set_position({"key": key, "owned_units": owned, "listed_units": listed,
                                 "open_buy_units": 7, "avg_buy_price": 40000,
                                 "own_sales_per_day": 1.5})

    def apply(self, record_id, key, owned=10, listed=6, remove=3):
        return self.store.trades.review({"id": record_id, "action": "apply_inventory",
            "market_key": key, "expected_owned_units": owned,
            "expected_listed_units": listed, "remove_listed_units": remove}, NOW + 10)

    def first(self):
        return self.store.trades.page()["trades"][0]

    def snapshot(self):
        # A malformed upload must not even increment counters or audit rows.
        return "\n".join(self.store.db.iterdump())

    def test_private_prices_already_silver_and_configured_tax_snapshot(self):
        key = self.observe()
        self.store.set_settings({"tax_rate": .08})
        self.holdings(key)
        original_settings = self.store.settings()
        original_position = self.store.positions()[key]
        self.capture()
        trade = self.first()
        self.assertEqual(trade["unit_price"], 60000)
        self.assertEqual(self.store.markets("live", NOW)[0]["ask"], 60000)
        self.assertEqual(trade["gross"], 180000)
        self.assertAlmostEqual(trade["estimated_net"], 165600)
        self.assertEqual(trade["tax_rate"], .08)
        self.assertEqual(trade["observed_at"], NOW)
        self.assertIsNone(trade["quality"])
        self.assertIsNone(trade["market_key"])
        self.assertEqual(self.store.positions()[key], original_position)
        self.assertEqual(self.store.settings(), original_settings)
        self.assertNotIn("TotalAfterTaxes", json.dumps(self.store.trades.export()))

    def test_duplicate_survives_restart_and_does_not_recalculate_tax(self):
        self.store.set_settings({"tax_rate": .04})
        first = self.capture()
        self.store.set_settings({"tax_rate": .08})
        repeated = notification()
        repeated["CharacterName"] = "Different display name"
        repeated["UploaderId"] = "different-random-uuid"
        repeated["Notification"]["Expires"] = "2000-01-01T00:00:00Z"
        repeated["Notification"]["TotalAfterTaxes"] = 1e30
        second = self.capture(repeated, now=NOW + 20)
        self.assertEqual(first["id"], second["id"])
        self.assertTrue(second["duplicate"])
        self.assertFalse(second["conflict"])
        self.store.close()
        self.store = Store(self.data_dir, self.metadata)
        third = self.capture(repeated, now=NOW + 30)
        self.assertEqual(first["id"], third["id"])
        trade = self.first()
        self.assertEqual(trade["tax_rate"], .04)
        self.assertEqual(trade["estimated_net"], 172800)
        self.assertEqual(trade["observed_at"], NOW)
        self.assertEqual(trade["last_seen"], NOW + 30)
        self.assertEqual(trade["seen_count"], 3)
        self.assertEqual(self.store.trades.page()["stats"]["duplicate_count"], 2)
        self.assertEqual(self.store.trades.page()["total"], 1)

    def test_mail_identity_separates_character_server_and_notification_type(self):
        self.capture()
        self.capture(notification(character="character-b"))
        self.capture(server="europe")
        self.capture(notification(kind="ExpiryNotification"))
        page = self.store.trades.page()
        self.assertEqual(page["total"], 4)
        self.assertEqual(page["stats"]["sales_count"], 3)
        self.assertEqual(page["stats"]["expiry_count"], 1)
        self.assertEqual(page["stats"]["duplicate_count"], 0)

    def test_blank_character_before_client_join_is_accepted_and_deduplicated(self):
        # The client personalizes mail uploads with blanks until it observes a
        # character join, so the same mail can arrive first without a character.
        first = self.capture(notification(character=""))
        self.assertFalse(first["duplicate"])
        named = self.capture(notification(), now=NOW + 5)
        blank_again = self.capture(notification(character=""), now=NOW + 6)
        self.assertEqual({named["id"], blank_again["id"]}, {first["id"]})
        self.assertTrue(named["duplicate"] and blank_again["duplicate"])
        self.assertFalse(named["conflict"] or blank_again["conflict"])
        record = self.first()
        self.assertEqual((record["character_id"], record["character_name"]), ("character-a", "Local Character"))
        self.assertEqual(self.store.trades.page()["total"], 1)
        # A different known character with the same mail number stays separate.
        self.assertNotEqual(self.capture(notification(character="character-b"))["id"], first["id"])
        self.assertEqual(self.store.trades.page()["total"], 2)

    def test_zero_padded_thetford_mail_location_maps_to_thetford_market(self):
        # Mail locations are game cluster ids; Thetford's market is "0007".
        key = self.observe(city="7")
        self.holdings(key)
        record_id = self.capture(notification(city="0007"))["id"]
        record = self.first()
        self.assertEqual((record["city_id"], record["city"]), ("7", "Thetford"))
        self.assertEqual([market["key"] for market in record["candidate_markets"]], [key])
        self.apply(record_id, key)
        self.assertEqual(self.store.positions()[key]["owned_units"], 7)
        self.assertTrue(self.capture(notification(city="7"), now=NOW + 5)["duplicate"])

    def test_saved_zero_padded_mail_location_is_migrated_without_conflict(self):
        record_id = self.capture(notification(city="0007"))["id"]
        # Emulate a record saved before mail locations were normalized.
        row = self.store.db.execute("SELECT data FROM private_trades WHERE id=?", (record_id,)).fetchone()
        data = dict(json.loads(row["data"]), city_id="0007", city="0007")
        old = fingerprint({"type": "sale", "item_id": "T4_BAG", "city_id": "0007",
                           "quantity": 3, "unit_price": 60000.0, "sold": None})
        with self.store.db:
            self.store.db.execute("UPDATE private_trades SET data=?,fingerprint=? WHERE id=?",
                                  (json.dumps(data), old, record_id))
        for _ in range(2):
            self.store.close()
            self.store = Store(self.data_dir, self.metadata)
        self.assertEqual((self.first()["city_id"], self.first()["city"]), ("7", "Thetford"))
        reply = self.capture(notification(city="0007"), now=NOW + 5)
        self.assertEqual((reply["id"], reply["duplicate"], reply["conflict"]), (record_id, True, False))

    def test_current_route_files_private_sale_under_selected_server(self):
        self.store.set_arb_settings({"server": "europe"})
        self.capture(server="current")
        self.store.set_arb_settings({"server": "east"})
        self.capture(server="current", now=NOW + 5)
        self.assertEqual({trade["server"] for trade in self.store.trades.page()["trades"]}, {"europe", "east"})

    def test_conflict_preserves_original_and_audit_and_blocks_apply(self):
        key = self.observe()
        self.holdings(key)
        record_id = self.capture()["id"]
        different = notification(amount=4, price=61000)
        reply = self.capture(different, now=NOW + 5)
        self.assertTrue(reply["conflict"])
        record = self.first()
        self.assertEqual((record["quantity"], record["unit_price"]), (3, 60000))
        self.assertEqual(record["status"], "pending")
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            self.apply(record_id, key)
        self.assertEqual(self.store.positions()[key]["owned_units"], 10)
        exported = self.store.trades.export()
        self.assertEqual({entry["kind"] for entry in exported["audit"]}, {"received", "conflict"})
        conflicting = next(entry for entry in exported["audit"] if entry["kind"] == "conflict")
        self.assertEqual(conflicting["content"]["quantity"], 4)
        self.assertEqual(exported["stats"]["conflict_count"], 1)
        self.assertEqual(exported["stats"]["gross_sales"], 0)
        self.assertEqual(exported["stats"]["estimated_net_sales"], 0)
        self.assertEqual(exported["stats"]["pending_count"], 0)

    def test_missing_quality_requires_explicit_exact_market(self):
        key_one = self.observe(quality=1)
        key_four = self.observe(quality=4)
        wrong_server = self.observe(server="east")
        wrong_city = self.observe(city="2004")
        wrong_item = self.observe(item="T4_BAG@1")
        for key in (key_one, key_four, wrong_server, wrong_city, wrong_item):
            self.holdings(key)
        record_id = self.capture()["id"]
        record = self.first()
        self.assertIsNone(record["quality"])
        self.assertIsNone(record["market_key"])
        self.assertEqual({m["key"] for m in record["candidate_markets"]}, {key_one, key_four})
        with self.assertRaisesRegex(ValueError, "market_key"):
            self.store.trades.review({"id": record_id, "action": "apply_inventory"})
        for key in (wrong_server, wrong_city, wrong_item):
            with self.assertRaisesRegex(ValueError, "exactly the same"):
                self.apply(record_id, key)
        self.apply(record_id, key_four)
        record = self.first()
        self.assertEqual(record["quality"], 4)
        self.assertEqual(record["market_key"], key_four)
        self.assertEqual(self.store.positions()[key_one]["owned_units"], 10)
        self.assertEqual(self.store.positions()[key_four]["owned_units"], 7)

    def test_unobserved_or_unsupported_sales_are_retained_without_market_mapping(self):
        for index, city in enumerate(("3008", "3003", "3008@SMUGGLERS_DEN"), 1):
            self.capture(notification(mail_id=index, city=city))
        self.assertEqual(self.store.markets("live", NOW), [])
        for record in self.store.trades.page()["trades"]:
            self.assertEqual(record["candidate_markets"], [])
            self.assertIsNone(record["market_key"])
        self.assertEqual(self.store.trades.page()["stats"]["sales_count"], 3)

    def test_enchantment_from_item_suffix_without_assuming_quality(self):
        self.capture(notification(item="T4_BAG@1"))
        record = self.first()
        self.assertEqual(record["enchantment"], 1)
        self.assertIsNone(record["quality"])
        self.assertEqual(record["item_id"], "T4_BAG@1")

    def test_legacy_unsupported_observation_cannot_become_an_inventory_mapping(self):
        city = "3008@SMUGGLERS_DEN"
        key = market_key("west", city, "T4_BAG", 1, 0)
        # Emulate a database created before public orders rejected special
        # markets. This old observation must never become an apply candidate.
        info = {"key": key, "server": "west", "city_id": city, "city": city,
                "item_id": "T4_BAG", "item_name": "Adept's Bag",
                "quality": 1, "enchantment": 0}
        self.store.db.execute("INSERT INTO observations VALUES (?,?,?,?,?)",
            (key, "ask", json.dumps(info), json.dumps([{"id": "1", "price": 60000, "amount": 10}]), NOW))
        self.store.db.commit()
        self.holdings(key)
        record_id = self.capture(notification(city=city))["id"]
        self.assertEqual(self.first()["candidate_markets"], [])
        with self.assertRaisesRegex(ValueError, "exactly the same"):
            self.apply(record_id, key)
        self.assertEqual(self.store.positions()[key]["owned_units"], 10)

    def test_review_updates_only_confirmed_inventory_once_and_survives_restart(self):
        key = self.observe()
        self.holdings(key)
        old_position = self.store.positions()[key]
        old_settings = self.store.settings()
        record_id = self.capture()["id"]
        result = self.apply(record_id, key, remove=2)
        self.assertEqual(result["application"]["owned_after"], 7)
        self.assertEqual(result["application"]["listed_after"], 4)
        expected = dict(old_position, owned_units=7, listed_units=4)
        self.assertEqual(self.store.positions()[key], expected)
        self.assertEqual(self.store.settings(), old_settings)
        self.assertEqual(self.first()["inventory_applied_at"], NOW + 10)
        self.assertEqual(self.first()["status"], "applied")
        # A retry has the old expected inventory, yet must be harmless.
        self.assertTrue(self.apply(record_id, key, remove=2)["already_applied"])
        self.store.close()
        self.store = Store(self.data_dir, self.metadata)
        self.assertTrue(self.apply(record_id, key, remove=2)["already_applied"])
        self.assertEqual(self.store.positions()[key], expected)
        self.assertEqual(self.store.trades.page()["stats"]["applied_count"], 1)
        with self.assertRaises(ValueError):
            self.store.trades.review({"id": record_id, "action": "record_only"})

    def test_stale_expected_holdings_and_invalid_listed_reduction_do_not_mutate(self):
        key = self.observe()
        self.holdings(key, owned=10, listed=9)
        record_id = self.capture()["id"]
        original = self.snapshot()
        cases = [(11, 9, 3), (10, 8, 3), (10, 9, 10), (10, 9, 4), (10, 9, 1)]
        for owned, listed, remove in cases:
            with self.subTest(owned=owned, listed=listed, remove=remove):
                with self.assertRaises(ValueError):
                    self.apply(record_id, key, owned, listed, remove)
                self.assertEqual(self.snapshot(), original)
        self.apply(record_id, key, owned=10, listed=9, remove=2)
        self.assertEqual(self.store.positions()[key]["listed_units"], 7)

    def test_sale_cannot_exceed_owned_or_removed_exceed_listed(self):
        key = self.observe()
        self.holdings(key, owned=2, listed=1)
        record_id = self.capture()["id"]
        with self.assertRaisesRegex(ValueError, "exceeds your recorded owned"):
            self.apply(record_id, key, owned=2, listed=1, remove=1)
        self.holdings(key, owned=10, listed=1)
        with self.assertRaisesRegex(ValueError, "cannot exceed listed"):
            self.apply(record_id, key, owned=10, listed=1, remove=2)
        self.assertEqual(self.first()["status"], "pending")

    def test_record_only_is_terminal_and_changes_no_inventory(self):
        key = self.observe()
        self.holdings(key)
        before = self.store.positions()
        record_id = self.capture()["id"]
        reply = self.store.trades.review({"id": record_id, "action": "record_only"}, NOW + 5)
        self.assertEqual(reply["status"], "recorded")
        self.assertTrue(self.store.trades.review({"id": record_id, "action": "record_only"})["already_recorded"])
        with self.assertRaisesRegex(ValueError, "already accounted for"):
            self.apply(record_id, key)
        self.assertEqual(self.store.positions(), before)
        self.assertEqual(self.first()["status"], "recorded")
        self.assertEqual(self.store.trades.page()["stats"]["recorded_count"], 1)

    def test_expiry_is_informational_and_never_changes_inventory_or_sales_totals(self):
        key = self.observe()
        self.holdings(key)
        payload = notification(kind="ExpiryNotification", amount=0, price=0)
        payload["Notification"]["Sold"] = 2
        record_id = self.capture(payload)["id"]
        record = self.first()
        self.assertEqual(record["status"], "informational")
        self.assertIsNone(record["gross"])
        self.assertIsNone(record["estimated_net"])
        self.assertEqual(record["candidate_markets"], [])
        with self.assertRaisesRegex(ValueError, "informational"):
            self.apply(record_id, key)
        with self.assertRaisesRegex(ValueError, "informational"):
            self.store.trades.review({"id": record_id, "action": "record_only"})
        stats = self.store.trades.page()["stats"]
        self.assertEqual((stats["sales_count"], stats["expiry_count"], stats["gross_sales"]), (0, 1, 0))
        self.assertEqual(self.store.positions()[key]["owned_units"], 10)

    def test_private_public_topics_and_unknown_topics_are_acknowledged_without_storage(self):
        self.observe()
        original = self.snapshot()
        for topic, payload in (("marketorders.ingest", {"Orders": [order(price=90000)]}),
                               ("markethistories.ingest", {"AlbionId": 2888}),
                               ("private_future_topic", {"secret": "must-not-persist"})):
            result = self.store.ingest_private("west", topic, payload, NOW + 20)
            self.assertTrue(result["ignored"])
            self.assertEqual(self.snapshot(), original)
        self.assertEqual(self.store.trades.page()["total"], 0)
        self.assertEqual(self.store.markets("live", NOW)[0]["ask_seen"], NOW)
        # A private notification sent to the public route is never a trade.
        self.store.ingest("west", "marketnotifications", notification(), NOW)
        self.assertEqual(self.store.trades.page()["total"], 0)
        self.assertNotIn("Local Character", self.snapshot())

    def test_demo_hides_live_ledger_but_capture_always_uses_live_tax(self):
        self.store.set_settings({"tax_rate": .08})
        self.store.mode = "demo"
        self.store.set_settings({"tax_rate": .01})
        record_id = self.capture()["id"]
        page = self.store.trades.page()
        self.assertEqual(page["mode"], "demo")
        self.assertEqual(page["trades"], [])
        self.assertEqual(page["total"], 0)
        self.assertIsNone(page["last_private_ingest"])
        self.assertTrue(all(value == 0 for value in page["stats"].values()))
        exported = self.store.trades.export()
        self.assertEqual(exported["trades"], [])
        self.assertEqual(exported["audit"], [])
        self.assertNotIn("character-a", json.dumps(exported))
        self.assertNotIn("character-a", json.dumps(self.store.state(NOW)))
        with self.assertRaisesRegex(ValueError, "live mode"):
            self.store.trades.review({"id": record_id, "action": "record_only"})
        self.store.mode = "live"
        self.assertEqual(self.first()["id"], record_id)
        self.assertEqual(self.first()["tax_rate"], .08)
        self.assertEqual(self.store.trades.page()["last_private_ingest"], NOW)

    def test_malformed_private_uploads_leave_database_unchanged(self):
        self.capture()
        original = self.snapshot()
        bad = [[], {}, {"CharacterId": "char", "Notification": []}]
        for field, value in (("CharacterId", []), ("CharacterName", []),
                             ("CharacterId", "a" * 129), ("CharacterName", "\x00name"),
                             ("NotificationType", []), ("NotificationType", "BuyNotification")):
            payload = notification()
            payload[field] = value
            bad.append(payload)
        for field, value in (("Id", 0), ("Id", ""), ("Id", {}), ("Amount", None),
                             ("Amount", 0), ("Amount", 1.5), ("Amount", True),
                             ("UnitPriceSilver", float("nan")), ("UnitPriceSilver", float("inf")),
                             ("UnitPriceSilver", -1), ("UnitPriceSilver", 0),
                             ("ItemTypeId", []), ("LocationId", {})):
            payload = notification()
            payload["Notification"][field] = value
            bad.append(payload)
        for payload in bad:
            with self.subTest(payload=payload):
                with self.assertRaises(ValueError):
                    self.capture(copy.deepcopy(payload), now=NOW + 10)
                self.assertEqual(self.snapshot(), original)
        with self.assertRaises(ValueError):
            self.capture(server="unknown")
        self.assertEqual(self.snapshot(), original)

    def test_pagination_stats_cover_entire_ledger_and_export_contains_all(self):
        for mail_id in range(1, 4):
            self.capture(notification(mail_id=mail_id, amount=mail_id), now=NOW + mail_id)
        page = self.store.trades.page(limit=1, offset=1)
        self.assertEqual(len(page["trades"]), 1)
        self.assertEqual(page["trades"][0]["mail_id"], "2")
        self.assertEqual(page["total"], 3)
        self.assertEqual(page["stats"]["sales_count"], 3)
        self.assertEqual(page["stats"]["gross_sales"], 360000)
        self.assertEqual(len(self.store.trades.export()["trades"]), 3)
        for limit, offset in ((0, 0), (501, 0), (1, -1), ("bad", 0)):
            with self.assertRaises(ValueError):
                self.store.trades.page(limit, offset)


if __name__ == "__main__":
    unittest.main()
