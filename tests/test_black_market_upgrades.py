"""Black Market upgrade routes: buy a lower enchantment, upgrade it at the Artifact Foundry."""
import importlib.util
import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from siphoned.black_market import BM_ID, MATERIAL_IDS, rank_rows, validate_profile
from siphoned.server import Store

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("refresh_metadata", ROOT / "tools" / "refresh_metadata.py")
refresh_metadata = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(refresh_metadata)

NOW = time.time()
BOW = "T8_2H_BOW"
ITEMS = [(BOW, "Elder's Bow", 8, 0)] + [(f"{BOW}@{e}", "Elder's Bow", 8, e) for e in (1, 2, 3, 4)]
UPGRADES = {BOW: 384}
NAMES = {"T8_RUNE": "Elder's Rune", "T8_SOUL": "Elder's Soul", "T8_RELIC": "Elder's Relic"}
# BM order 30,000,000 → max_buy 28,200,000 (tax 4 %, buffer 2 %); fee 1,000 per step.
SETTINGS = validate_profile({}, {"min_bm_price": 0, "cities": ["3005"], "enchant_fee": 1000})


def quote(price, source="public", age=60):
    return [{"price": price, "seen": NOW - age, "source": source, "depth": None}]


def prices(**asks):
    """BM order for the 8.2 Excellent bow plus city listings in Caerleon (quality 4 unless given)."""
    out = {(f"{BOW}@2", 4, BM_ID, "bid"): quote(30_000_000)}
    for key, value in asks.items():
        item, quality = {"src0": (BOW, 4), "src1": (f"{BOW}@1", 4), "src1q3": (f"{BOW}@1", 3),
                         "direct": (f"{BOW}@2", 4), "rune": ("T8_RUNE", 1), "soul": ("T8_SOUL", 1)}[key]
        out[(item, quality, "3005", "ask")] = value if isinstance(value, list) else quote(value)
    return out


def bow_row(settings=SETTINGS, **asks):
    rows, _ = rank_rows(ITEMS, prices(**asks), settings, NOW, upgrades=UPGRADES, names=NAMES)
    return next(r for r in rows if r["item_id"] == f"{BOW}@2" and r["quality"] == 4)


class UpgradeRouteTests(unittest.TestCase):
    def test_lower_item_at_the_route_limit_passes_and_one_silver_more_fails(self):
        # materials .1→.2: 384 × 5,000 = 1,920,000; + fee 1,000 → limit 28,200,000 − 1,921,000.
        route = bow_row(src1=26_279_000, soul=5000, rune=3000)["upgrade"]
        self.assertEqual((route["from_enchant"], route["max_source_price"], route["materials_cost"], route["fee"]),
                         (1, 26_279_000, 1_920_000, 1000))
        self.assertTrue(route["passes"])
        self.assertEqual(route["total_cost"], 28_200_000)
        self.assertEqual(route["materials"], [{"item_id": "T8_SOUL", "name": "Elder's Soul", "count": 384,
                                               "unit_price": 5000, "age_seconds": 60, "source": "public",
                                               "fresh": True}])
        # One silver more: the 8.1 route fails; the 8.0 route (price unknown) is what is left to check.
        route = bow_row(src1=26_279_001, soul=5000, rune=3000)["upgrade"]
        self.assertFalse(route["passes"])
        self.assertEqual((route["from_enchant"], route["possible"], route["max_source_price"]),
                         (0, True, 28_200_000 - 384 * 5000 - 384 * 3000 - 2000))

    def test_two_steps_from_the_plain_item(self):
        route = bow_row(src0=20_000_000, src1=27_000_000, soul=5000, rune=3000)["upgrade"]
        self.assertEqual(route["from_enchant"], 0)
        self.assertEqual([(m["item_id"], m["count"]) for m in route["materials"]], [("T8_RUNE", 384), ("T8_SOUL", 384)])
        self.assertEqual(route["total_cost"], 20_000_000 + 384 * 3000 + 384 * 5000 + 2000)
        self.assertEqual(route["profit"], 30_000_000 * .94 - route["total_cost"])
        self.assertTrue(route["passes"])

    def test_quality_is_kept_and_routes_only_reach_point_one_to_three(self):
        # A cheap 8.1 of another quality is no source for the Excellent 8.2.
        route = bow_row(src1q3=1_000_000, soul=5000)["upgrade"]
        self.assertIsNone(route["source"])
        self.assertFalse(route["passes"])
        rows, _ = rank_rows(ITEMS, {(f"{BOW}@4", 4, BM_ID, "bid"): quote(30_000_000),
                                    (BOW, 4, BM_ID, "bid"): quote(30_000_000),
                                    (f"{BOW}@3", 4, "3005", "ask"): quote(1000)},
                            SETTINGS, NOW, upgrades=UPGRADES, names=NAMES)
        self.assertEqual({r["item_id"]: r["upgrade"] for r in rows}, {f"{BOW}@4": None, BOW: None})

    def test_missing_material_price_gives_no_verdict_and_known_failures_rule_the_route_out(self):
        route = bow_row(src1=1_000_000)["upgrade"]
        self.assertEqual((route["complete"], route["passes"], route["possible"], route["max_source_price"],
                          route["materials_cost"]), (False, False, True, None, None))
        self.assertIsNone(route["materials"][0]["unit_price"])
        # Every lower enchantment known, recent and too expensive: nothing is possible.
        route = bow_row(src0=27_000_000, src1=27_000_000, soul=5000, rune=3000)["upgrade"]
        self.assertFalse(route["possible"])
        # Materials alone use up the limit.
        route = bow_row(soul=80_000, rune=1)["upgrade"]
        self.assertEqual((route["possible"], route["max_source_price"]), (False, None))

    def test_own_fresh_prices_are_not_estimates(self):
        own = lambda price: quote(price, "local")
        asks = dict(src1=own(20_000_000), soul=own(5000))
        rows, _ = rank_rows(ITEMS, {**prices(**asks), (f"{BOW}@2", 4, BM_ID, "bid"): own(30_000_000)},
                            SETTINGS, NOW, upgrades=UPGRADES, names=NAMES)
        self.assertFalse(rows[0]["upgrade"]["estimated"])
        self.assertTrue(bow_row(**asks)["upgrade"]["estimated"])  # public BM order
        self.assertTrue(bow_row(src1=own(20_000_000), soul=5000)["upgrade"]["estimated"])  # public souls

    def test_fee_and_validation(self):
        self.assertEqual(validate_profile({}, {})["enchant_fee"], 0)
        with self.assertRaises(ValueError):
            validate_profile({}, {"enchant_fee": -1})


class UpgradeMetadataTests(unittest.TestCase):
    def test_extraction_keeps_only_clean_rune_soul_relic_upgrades(self):
        def item(name, *levels):
            return {"@uniquename": name, "enchantments": {"enchantment": [
                {"@enchantmentlevel": str(level), "upgraderequirements": {"upgraderesource": resource}}
                for level, resource in enumerate(levels, 1)] + [{"@enchantmentlevel": "4"}]}}
        res = lambda material, count: {"@uniquename": material, "@count": str(count)}
        dump = {"items": {
            "weapon": [item("T8_2H_BOW", res("T8_RUNE", 384), res("T8_SOUL", 384), res("T8_RELIC", 384)),
                       item("T8_MAIN_SWORD", res("T7_RUNE", 288), res("T8_SOUL", 288), res("T8_RELIC", 288)),
                       item("T8_MAIN_AXE", res("T8_RUNE", 288), res("T8_SOUL", 288)),
                       item("T8_MAIN_MACE", res("T8_RUNE", 288), res("T8_SOUL", 200), res("T8_RELIC", 288)),
                       item("T8_MAIN_SPEAR", [res("T8_RUNE", 1)], res("T8_SOUL", 1), res("T8_RELIC", 1)),
                       {"@uniquename": "T8_2H_TOOL", "enchantments": None}],
            "equipmentitem": item("T6_HEAD_PLATE_SET1", res("T6_RUNE", 96), res("T6_SOUL", 96), res("T6_RELIC", 96)),
            "transformationweapon": [item("T5_2H_IRONGAUNTLETS_HELL", res("T5_RUNE", 192), res("T5_SOUL", 192),
                                          res("T5_RELIC", 192))],
            "consumableitem": [item("T8_POTION", res("T8_RUNE", 1), res("T8_SOUL", 1), res("T8_RELIC", 1))]}}
        self.assertEqual(refresh_metadata.upgrade_counts(dump), {
            "T8_2H_BOW": 384, "T8_MAIN_SPEAR": 1, "T6_HEAD_PLATE_SET1": 96, "T5_2H_IRONGAUNTLETS_HELL": 192})

    def test_shipped_metadata_has_upgrade_costs(self):
        upgrades = json.loads((ROOT / "siphoned" / "metadata.json").read_text(encoding="utf-8"))["upgrades"]
        self.assertGreater(len(upgrades), 1000)
        self.assertEqual((upgrades["T8_2H_BOW"], upgrades["T8_MAIN_SWORD"], upgrades["T8_ARMOR_LEATHER_SET1"],
                          upgrades["T8_HEAD_PLATE_SET1"]), (384, 288, 192, 96))


class UpgradeStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        items = {item_id: {"name": name, "index": str(i)} for i, (item_id, name, *_) in enumerate(ITEMS, 1)}
        items.update({m: {"name": m, "index": str(100 + i)} for i, m in enumerate(MATERIAL_IDS)})
        self.meta = root / "metadata.json"
        self.meta.write_text(json.dumps({"items": items, "by_index": {}, "upgrades": UPGRADES}))
        # Black Market captures of valuable gear start background scans: keep them offline.
        for target in ("siphoned.black_market.fetch_json", "siphoned.black_market.time.sleep"):
            patcher = patch(target, return_value=[] if target.endswith("fetch_json") else None)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.store = Store(root / "data", self.meta)
        self.feed = self.store.black_market
        self.feed.set_profile("west", {"min_bm_price": 10000, "cities": ["3005"]})

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def seed_bid(self, item_id, price=30_000_000):
        with self.store.lock:
            self.store.db.execute("INSERT INTO bm_quotes VALUES (?,?,?,?,?,?,?,?)",
                                  ("west", item_id, 4, BM_ID, "bid", price, NOW - 60, NOW - 60))
            self.store.db.commit()

    def test_hot_set_adds_materials_and_lower_enchantments(self):
        self.seed_bid(f"{BOW}@2")
        self.seed_bid(f"{BOW}@4", 50_000_000)
        hot = [row[0] for row in self.feed.hot_items("west", NOW, self.feed.profile("west"))]
        self.assertEqual(hot[:15], list(MATERIAL_IDS))
        self.assertEqual(hot[15:], [f"{BOW}@4", f"{BOW}@2", BOW, f"{BOW}@1"])
        # Only what is due: fetched items wait 30 minutes; filters still pick the targets.
        with self.store.lock:
            self.feed._save_batch("west", [BOW, "T8_SOUL"], {}, NOW)
        hot = [row[0] for row in self.feed.hot_items("west", NOW, validate_profile(
            self.feed.profile("west"), {"enchantments": [2]}))]
        self.assertNotIn(BOW, hot)
        self.assertNotIn("T8_SOUL", hot)
        self.assertEqual(hot[-2:], [f"{BOW}@2", f"{BOW}@1"])

    def test_state_rows_carry_routes_and_data_client_material_prices_count(self):
        self.seed_bid(f"{BOW}@2")
        order = lambda ident, item, ench, price, quality=4: {
            "Id": ident, "ItemTypeId": item, "LocationId": "3005", "QualityLevel": quality, "EnchantmentLevel": ench,
            "UnitPriceSilver": price * 10000, "Amount": 5, "AuctionType": "offer"}
        self.store.ingest("west", "marketorders.ingest", {"Orders": [
            order(1, f"{BOW}@2", 2, 40_000_000), order(2, f"{BOW}@1", 1, 20_000_000),
            order(3, "T8_SOUL", 0, 5000, quality=1)]}, NOW)
        row = next(r for r in self.feed.state("west", NOW, auto=False)["rows"] if r["item_id"] == f"{BOW}@2")
        self.assertFalse(row["eligible"])  # direct purchase keeps its meaning: 40M is too expensive
        quote = next(q for q in row["city_quotes"] if q["city_id"] == "3005")
        route = quote["upgrade"]
        self.assertEqual((route["from_enchant"], route["source"]["ask"], route["source"]["source"],
                          route["materials"][0]["source"], route["passes"]), (1, 20_000_000, "local", "local", True))
        self.assertEqual(row["upgrade"]["city_id"], "3005")

    def test_run_entry_bought_by_upgrading(self):
        buy = lambda **extra: self.feed.run_purchase(dict({
            "server": "west", "item_id": f"{BOW}@2", "quality": 4, "city_id": "3005", "price": 22_000_000,
            "quantity": 1, "request_id": "upgrade-0001", "upgraded_from": 1, "materials_cost": 1_921_000}, **extra),
            now=NOW)
        buy()
        entry = self.feed.run("west", NOW)["entries"][0]
        self.assertEqual((entry["upgraded_from"], entry["materials_cost"], entry["buy_price"]), (1, 1_921_000, 22_000_000))
        self.assertEqual(entry["todo"], "Upgrade to .2 at the Artifact Foundry before selling.")
        for bad in [{"upgraded_from": 2}, {"upgraded_from": True}, {"materials_cost": 23_000_000},
                    {"upgraded_from": None}, {"item_id": f"{BOW}@4", "upgraded_from": 3}]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                buy(request_id="upgrade-bad1", **bad)

    def test_older_run_table_gains_upgrade_columns(self):
        self.store.close()
        root = Path(self.temp.name) / "old"
        root.mkdir()
        db = sqlite3.connect(root / "albion_quant.sqlite3")
        db.execute("CREATE TABLE bm_run_items(id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER NOT NULL,"
                   "server TEXT NOT NULL, item_id TEXT NOT NULL, quality INTEGER NOT NULL, city_id TEXT NOT NULL,"
                   "buy_price REAL NOT NULL, quantity INTEGER NOT NULL, bought_at REAL NOT NULL, sold_price REAL,"
                   "sold_at REAL, request_id TEXT NOT NULL UNIQUE, sold_request_id TEXT)")
        db.commit()
        db.close()
        for _ in range(2):  # idempotent
            self.store = Store(root, self.meta)
            columns = {row[1] for row in self.store.db.execute("PRAGMA table_info(bm_run_items)")}
            self.assertTrue({"upgraded_from", "materials_cost"} <= columns)
            self.store.close()
        self.store = Store(Path(self.temp.name) / "data", self.meta)


if __name__ == "__main__":
    unittest.main()
