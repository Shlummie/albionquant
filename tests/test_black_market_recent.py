"""Black Market orders the Data Client just delivered: are they in the list, and if not, why."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from siphoned.black_market import BM_ID
from siphoned.server import Store

NOW = time.time()
NAMES = {4: "Adept's", 5: "Expert's", 6: "Master's", 7: "Grandmaster's", 8: "Elder's"}
ITEMS = {}
for tier, prefix in NAMES.items():
    for enchant in range(5):
        ITEMS[f"T{tier}_BAG" + (f"@{enchant}" if enchant else "")] = f"{prefix} Bag"
ITEMS["T5_POTION_HEAL"] = "Healing Potion"  # not gear Siphoned tracks


class RecentCaptureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        meta = root / "metadata.json"
        meta.write_text(json.dumps({"items": {k: {"name": v, "index": str(i)} for i, (k, v) in enumerate(ITEMS.items())},
                                    "by_index": {}}))
        for target in ("siphoned.black_market.fetch_json", "siphoned.black_market.time.sleep"):
            patcher = patch(target, return_value=[] if target.endswith("fetch_json") else None)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.store = Store(root / "data", meta)
        self.feed = self.store.black_market

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def capture(self, orders, at=NOW, city=BM_ID):
        with patch.object(self.feed, "trigger"):
            self.store.ingest("west", "marketorders.ingest", {"Orders": [
                {"Id": i, "ItemTypeId": item, "LocationId": city, "QualityLevel": quality,
                 "EnchantmentLevel": int(item.split("@")[1]) if "@" in item else 0,
                 "UnitPriceSilver": price * 10000, "Amount": 1, "AuctionType": "request"}
                for i, (item, quality, price) in enumerate(orders, int(at))]}, at)

    def recent(self, at=NOW + 60, **settings):
        if settings:
            self.feed.set_profile("west", settings)
        return self.feed.state("west", at, auto=False)["recent_captures"]

    def test_bags_under_the_minimum_are_explained_then_listed(self):
        self.capture([("T5_BAG", 1, 500000), ("T5_BAG", 1, 400000), ("T5_BAG@4", 3, 904487), ("T5_BAG@2", 5, 700000)])
        group, = self.recent()
        self.assertEqual({k: group[k] for k in ("base", "name", "orders", "enchant_min", "enchant_max", "quality_min",
                                                "quality_max", "highest", "highest_item_id", "highest_quality",
                                                "shown", "hidden_reason")},
                         {"base": "T5_BAG", "name": "Expert's Bag", "orders": 4, "enchant_min": 0, "enchant_max": 4,
                          "quality_min": 1, "quality_max": 5, "highest": 904487, "highest_item_id": "T5_BAG@4",
                          "highest_quality": 3, "shown": False,
                          "hidden_reason": {"kind": "threshold", "minimum": 1000000}})
        self.assertAlmostEqual(group["minutes_ago"], 1.0)
        group, = self.recent(min_bm_price=100000)
        self.assertEqual((group["shown"], group["hidden_reason"]), (True, None))

    def test_each_filter_is_named(self):
        self.capture([("T5_BAG", 1, 500000), ("T5_BAG@4", 3, 904487)])
        self.feed.set_profile("west", {"min_bm_price": 100000})
        for settings, kind in [({"tiers": [6, 7]}, "tiers"), ({"enchantments": [2]}, "enchantments"),
                               ({"item_types": ["weapon"]}, "item_types"), ({"qualities": [5]}, "qualities"),
                               # Tier passes for both, enchantment only for the .4, quality only for the .0.
                               ({"enchantments": [4], "qualities": [1]}, "qualities")]:
            with self.subTest(settings=settings):
                self.feed.set_profile("west", {"tiers": [4, 5, 6, 7, 8], "enchantments": [0, 1, 2, 3, 4],
                                               "item_types": ["weapon", "offhand", "head", "armor", "shoes", "bag",
                                                              "cape"], "qualities": [1, 2, 3, 4, 5]})
                group, = self.recent(**settings)
                self.assertEqual(group["hidden_reason"], {"kind": "filter", "filter": kind})

    def test_untracked_items_window_and_only_own_captures(self):
        self.capture([("T5_POTION_HEAL", 1, 2000000)])
        group, = self.recent()
        self.assertEqual((group["name"], group["hidden_reason"]), ("Healing Potion", {"kind": "untracked"}))
        self.assertEqual(self.recent(at=NOW + 601), [])
        # Public snapshots and typed prices are not Data Client captures.
        with self.store.lock:
            self.store.db.execute("INSERT INTO bm_quotes VALUES (?,?,?,?,?,?,?,?)",
                                  ("west", "T6_BAG", 1, BM_ID, "bid", 2000000, NOW, NOW))
            self.store.db.commit()
        self.feed.record_manual({"server": "west", "item_id": "T7_BAG", "quality": 1, "city_id": BM_ID,
                                 "side": "bid", "price": 3000000}, now=NOW)
        self.capture([("T8_BAG", 1, 5000000)], city="3008")  # a city buy order, not the Black Market
        self.assertEqual([g["base"] for g in self.recent()], ["T5_POTION_HEAL"])

    def test_newest_groups_first_at_most_five(self):
        for i, item in enumerate(["T4_BAG", "T5_BAG", "T6_BAG", "T7_BAG", "T8_BAG@1", "T8_BAG@2"]):
            self.capture([(item, 1, 2000000)], at=NOW + i)
        groups = self.recent(at=NOW + 30)
        self.assertEqual([g["base"] for g in groups], ["T8_BAG", "T7_BAG", "T6_BAG", "T5_BAG", "T4_BAG"])
        self.assertEqual(groups[0]["orders"], 2)
        self.assertTrue(all(g["shown"] for g in groups))


if __name__ == "__main__":
    unittest.main()
