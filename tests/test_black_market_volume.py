"""Buying several at once: the Black Market order book against the city's sell listings."""
import itertools
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from siphoned.black_market import BM_ID, max_buy, meets_filters, rank_rows, validate_profile, volume_plan
from siphoned.server import Store

NOW = time.time()
BOOK = [{"price": 31000, "amount": 100}, {"price": 28000, "amount": 90}, {"price": 25000, "amount": 50}]
LISTINGS = [(20000, 30), (24000, 40), (26000, 100)]


def rules(**updates):
    return validate_profile({}, dict({"min_bm_price": 0, "cities": ["3005"]}, **updates))


class VolumePlanTests(unittest.TestCase):
    def test_walks_order_levels_against_listings_until_a_unit_stops_paying(self):
        plan = volume_plan(BOOK, LISTINGS, rules(min_margin=.1))
        # 31,000 × 0.94 = 29,140 per unit: 30 at 20k, 40 at 24k, 30 at 26k fill the top level;
        # the next pair (28,000 order, 26,000 listing) earns 320 = 1.2 % of cost: under the 10 % margin.
        self.assertEqual([(d["bm_price"], d["price"], d["units"]) for d in plan["levels"]],
                         [(31000, 20000, 30), (31000, 24000, 40), (31000, 26000, 30)])
        self.assertEqual((plan["units"], plan["total_cost"], plan["max_price"], plan["avg_price"]),
                         (100, 2_340_000, 26000, 23400))
        self.assertAlmostEqual(plan["total_profit"], 30 * 9140 + 40 * 5140 + 30 * 3140)
        self.assertAlmostEqual(plan["total_value"], 100 * 31000 * .96)
        self.assertTrue(plan["passes"])
        # Without a margin rule the 320-silver units still count, until the listings run out.
        plan = volume_plan(BOOK, LISTINGS, rules())
        self.assertEqual((plan["units"], plan["levels"][-1]), (170, {"bm_price": 28000, "price": 26000, "units": 70,
                                                                      "profit_each": 28000 * .94 - 26000}))
        # A unit that earns nothing stops the walk: 27,000 listings against 28,000 orders lose money.
        plan = volume_plan([{"price": 31000, "amount": 5}, {"price": 28000, "amount": 50}], [(27000, 100)], rules())
        self.assertEqual(plan["units"], 5)

    def test_min_profit_is_per_buy_decision(self):
        # 100 units earning 1,000 each pass a 50,000 minimum that one unit alone would miss.
        plan = volume_plan([{"price": 100000, "amount": 100}], [(93000, 100)], rules(min_profit=50000))
        self.assertEqual((plan["units"], plan["passes"]), (100, True))
        self.assertFalse(volume_plan([{"price": 100000, "amount": 1}], [(93000, 1)], rules(min_profit=50000))["passes"])

    def test_one_unit_gives_exactly_the_old_verdict(self):
        for bid, min_profit, min_margin in itertools.product((100000, 494950, 3_000_000), (0, 5000), (0, .05, .2)):
            settings = rules(min_profit=min_profit, min_margin=min_margin)
            limit = max_buy(bid, settings) or 1
            for ask in (1, limit - 1, limit, limit + 1, bid):
                if ask < 1:
                    continue
                with self.subTest(bid=bid, ask=ask, min_profit=min_profit, min_margin=min_margin):
                    plan = volume_plan([{"price": bid, "amount": 1}], [(ask, 1)], settings)
                    self.assertEqual(plan["passes"], meets_filters(bid, ask, settings))

    def test_rows_carry_the_book_rank_by_order_value_and_pass_the_threshold_on_it(self):
        def own(price, levels=None, source="local"):
            return [{"price": price, "seen": NOW - 60, "source": source, "depth": None, "levels": levels}]
        items = [("T5_BAG", "Expert's Bag", 5, 0), ("T8_MAIN_SWORD", "Elder's Broadsword", 8, 0),
                 ("T8_2H_BOW", "Elder's Bow", 8, 0), ("T4_BAG", "Adept's Bag", 4, 0)]
        prices = {("T5_BAG", 1, BM_ID, "bid"): own(31000, [(31000, 100), (28000, 90), (25000, 50)]),
                  ("T5_BAG", 1, "3005", "ask"): own(20000, [(20000, 30), (24000, 40), (26000, 100)]),
                  ("T8_MAIN_SWORD", 1, BM_ID, "bid"): own(5_500_000, source="public"),
                  ("T8_2H_BOW", 1, BM_ID, "bid"): own(10_000_000, source="public"),
                  ("T4_BAG", 1, BM_ID, "bid"): own(900_000, source="public")}
        rows, _ = rank_rows(items, prices, rules(min_bm_price=5_000_000), NOW)
        # 100 × 31k + 90 × 28k + 50 × 25k = 6,870,000: the bags pass a 5M minimum and rank between
        # the 10M and 5.5M single orders; the 900k single order stays out.
        self.assertEqual([r["item_id"] for r in rows], ["T8_2H_BOW", "T5_BAG", "T8_MAIN_SWORD"])
        bag = rows[1]
        self.assertEqual((bag["bm_bid"], bag["bm_wanted"], bag["bm_order_value"], bag["volume_limit"],
                          bag["volume_top_limit"], bag["volume_top_units"]),
                         (31000, 240, 6_870_000, 23500, 29140, 100))
        self.assertEqual(bag["bm_levels"][0], {"price": 31000, "amount": 100})
        quote = bag["city_quotes"][0]
        self.assertEqual((quote["depth_known"], quote["plan"]["units"]), (True, 170))
        # Public prices: quantity unknown, one unit.
        sword = rows[2]
        self.assertEqual((sword["bm_wanted"], sword["bm_levels"], sword["bm_order_value"]),
                         (None, [{"price": 5_500_000, "amount": 1}], 5_500_000))


class VolumeStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        meta = root / "metadata.json"
        meta.write_text(json.dumps({"items": {"T5_BAG": {"name": "Expert's Bag", "index": "1"}}, "by_index": {}}))
        for target in ("siphoned.black_market.fetch_json", "siphoned.black_market.time.sleep"):
            patcher = patch(target, return_value=[] if target.endswith("fetch_json") else None)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.store = Store(root / "data", meta)
        self.feed = self.store.black_market
        self.feed.set_profile("west", {"min_bm_price": 100000, "cities": ["3005"]})

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def ingest(self, orders, at=NOW):
        with patch.object(self.feed, "trigger"):
            self.store.ingest("west", "marketorders.ingest", {"Orders": [
                dict({"ItemTypeId": "T5_BAG", "QualityLevel": 1, "EnchantmentLevel": 0}, Id=i, **o)
                for i, o in enumerate(orders, int(at))]}, at)

    def bag(self, at):
        return next(r for r in self.feed.state("west", at, auto=False)["rows"] if r["item_id"] == "T5_BAG")

    def test_data_client_books_skip_expired_orders_and_feed_the_plan(self):
        order = lambda price, amount, side="request", city=BM_ID, **extra: dict(
            {"LocationId": city, "UnitPriceSilver": price * 10000, "Amount": amount, "AuctionType": side}, **extra)
        self.ingest([order(31000, 100), order(28000, 90, Expires=NOW + 100), order(25000, 50)])
        self.ingest([order(20000, 30, "offer", "3005"), order(24000, 40, "offer", "3005")])
        bag = self.bag(NOW + 10)
        self.assertEqual((bag["bm_wanted"], bag["bm_order_value"]), (240, 6_870_000))
        plan = bag["city_quotes"][0]["plan"]
        self.assertEqual((plan["units"], bag["city_quotes"][0]["depth_known"]), (70, True))
        # The 90-unit level expired: no longer wanted.
        self.assertEqual(self.bag(NOW + 200)["bm_wanted"], 150)
        # A typed Black Market price is one unit of unknown quantity once it is the newest.
        self.feed.record_manual({"server": "west", "item_id": "T5_BAG", "quality": 1, "city_id": BM_ID,
                                 "side": "bid", "price": 300000}, now=NOW + 300)
        bag = self.bag(NOW + 310)
        self.assertEqual((bag["bm_wanted"], bag["bm_order_value"]), (None, 300000))


if __name__ == "__main__":
    unittest.main()
