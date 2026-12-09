"""Caerleon Black Market scouting, city-shopping checklist and optional manual price checks.

Market data is from crowdsourced AODP snapshots. BM is a BUY-ORDER venue,
not Caerleon's normal city marketplace. Public price summaries contain no depth.
The scanner is deliberately incremental and rate limited, not a scraper.
"""
from __future__ import annotations

import json
import math
import re
import threading
import time
from urllib.parse import quote, urlencode

from .public_data import fetch_json, PublicAPIError, source_timestamp

BM_ID = "3003"
BUY_CITIES = {
    "3005": "Caerleon", "3008": "Martlock", "2004": "Bridgewatch",
    "1002": "Lymhurst", "4002": "Fort Sterling", "7": "Thetford",
    "5003": "Brecilien",
}
QUALITIES = {1: "Normal", 2: "Good", 3: "Outstanding", 4: "Excellent", 5: "Masterpiece"}
# Item type → id prefixes after "T8_" (capes include CAPEITEM faction capes).
ITEM_TYPES = {"weapon": ("MAIN_", "2H_"), "offhand": ("OFF_",), "head": ("HEAD_",), "armor": ("ARMOR_",),
              "shoes": ("SHOES_",), "bag": ("BAG",), "cape": ("CAPE",)}
# Item filters: every saved profile carries the full allowed list unless the player narrows it.
FILTERS = {"tiers": (4, 5, 6, 7, 8), "enchantments": (0, 1, 2, 3, 4),
           "item_types": tuple(ITEM_TYPES), "qualities": tuple(QUALITIES)}
# Profiles that never saved min_bm_price get 1M: below that a manual city search rarely pays off.
DEFAULT_PROFILE = {
    "max_age_hours": 72, "buffer": .02, "transport_per_item": 0,
    "min_bm_price": 1000000, "min_profit": 0, "min_margin": 0,
    "tax_rate": .04, "cities": ["3005", "3008", "2004", "1002", "4002", "7"],
    # Silver the Artifact Foundry charges per upgrade step, if any (no reliable public figure).
    "enchant_fee": 0,
    **{key: list(allowed) for key, allowed in FILTERS.items()},
}
MAX_ROWS = 250
# Artifact Foundry upgrades: reaching .1 takes runes, .2 souls, .3 relics of the item's own tier
# (metadata "upgrades" holds the count per step for each base item). .4 gear is only crafted.
UPGRADE_MATERIALS = {1: "RUNE", 2: "SOUL", 3: "RELIC"}
MATERIAL_IDS = tuple(f"T{tier}_{kind}" for tier in range(4, 9) for kind in UPGRADE_MATERIALS.values())
# Prefer high-tier and enchanted gear for high-silver black-market orders.
EQUIPMENT = re.compile(r"^T([4-8])_(?:MAIN_|2H_|OFF_|HEAD_|ARMOR_|SHOES_|BAG(?:@|$)|CAPE(?:ITEM)?(?:_|@|$))")
SCAN_BATCH = 50  # keeps URLs well below typical proxy length limits
SCAN_INCREMENT = 800
MIN_SCAN_INTERVAL = 45
SCAN_CALL_PAUSE = 1.05  # well below the public API's 100/min limit
# While the Black Market view is open, discovery continues with the next catalog
# slice this often (16 requests per slice), so the whole catalog fills in without clicks.
AUTO_SCAN_INTERVAL = 300
# Items with a known Black Market order at or above min_bm_price are fetched first in every scan
# when their public prices are missing or older than this.
HOT_REFRESH = 1800
# The Find items tab explains Black Market orders your Data Client delivered this recently.
RECENT_WINDOW = 600
# A run item removed by mistake can be put back (dashboard Undo) for this long.
RESTORE_WINDOW = 600
SEARCH_STATUSES = ("copied", "checked", "skipped")
# Your own observations always beat public snapshots. Among them the newest wins; on equal
# times a price checked by hand beats a Data Client capture.
OWN_SOURCES = ("checked manually", "local")
SOURCE_RANK = {"checked manually": 2, "local": 1}


def finite(value, field, minimum, maximum):
    if isinstance(value, bool):
        raise ValueError(f"{field} must be a number.")
    try:
        value = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{field} must be a number.") from None
    if not math.isfinite(value) or not minimum <= value <= maximum:
        raise ValueError(f"{field} must be between {minimum:g} and {maximum:g}.")
    return value


def validate_profile(current, updates):
    if not isinstance(updates, dict):
        raise ValueError("Black Market settings must be an object.")
    result = {**DEFAULT_PROFILE, **current}
    fields = {"max_age_hours": (1, 720), "buffer": (0, .75),
              "transport_per_item": (0, 1e9), "min_bm_price": (0, 1e12),
              "min_profit": (0, 1e12), "min_margin": (0, 10), "tax_rate": (0, .5), "enchant_fee": (0, 1e12)}
    for key, val in updates.items():
        if key in fields:
            result[key] = finite(val, key, *fields[key])
        elif key == "cities":
            if not isinstance(val, list) or not val or len(val) > 7:
                raise ValueError("Choose at least one purchase city.")
            if len(set(val)) != len(val) or not all(isinstance(x, str) and x in BUY_CITIES for x in val):
                raise ValueError("Unknown or repeated purchase city.")
            result[key] = val
        elif key in FILTERS:
            allowed = FILTERS[key]
            if (not isinstance(val, list) or not val
                    or not all(type(x) is type(allowed[0]) and x in allowed for x in val)):
                raise ValueError(f"Choose at least one of {', '.join(map(str, allowed))} for {key}.")
            result[key] = [x for x in allowed if x in val]  # canonical order, duplicates removed
        else:
            raise ValueError(f"Unknown Black Market setting: {key}.")
    return {key: list(val) if key in FILTERS else val for key, val in result.items()}


def item_type(item_id):
    """weapon, offhand, head, armor, shoes, bag or cape, from a catalog id such as T8_2H_BOW@3."""
    rest = item_id.split("_", 1)[1] if "_" in item_id else ""
    return next((name for name, prefixes in ITEM_TYPES.items() if rest.startswith(prefixes)), None)


def filter_items(items, settings):
    """Catalog rows (item_id, name, tier, enchant) allowed by the tier, enchantment and type filters."""
    tiers, enchants, types = set(settings["tiers"]), set(settings["enchantments"]), set(settings["item_types"])
    return [row for row in items if row[2] in tiers and row[3] in enchants and item_type(row[0]) in types]


def gear_catalog(metadata):
    """Return every known T4–T8 tradable equipment ID, without non-gear materials.

    Priority favors T8 > T7 > T6, then enchantments 4 > 3 etc.
    The scan cursor eventually reaches the rest of the catalog.
    """
    rows = []
    for item_id, record in metadata.get("items", {}).items():
        match = EQUIPMENT.match(item_id)
        if not match or not isinstance(record, dict) or "2H_TOOL_" in item_id:
            continue
        # Excludes tracking tool/consumables etc while retaining class weapons.
        tier = int(match.group(1))
        enchant = int(item_id.rsplit('@', 1)[1]) if '@' in item_id and item_id.rsplit('@', 1)[1].isdigit() else 0
        if enchant > 4:
            continue
        rows.append((item_id, str(record.get("name") or item_id), tier, enchant))
    # Interleave tiers/enchantments rather than spending the entire first scan
    # on rare T8.4 variants. This produces both high-value and liquid scouts.
    from collections import defaultdict
    groups = defaultdict(list)
    for row in rows:
        groups[(row[2], row[3])].append(row)
    for group in groups.values():
        group.sort(key=lambda r: (r[1], r[0]))
    keys = sorted(groups, key=lambda key: (-key[0], -key[1]))
    ordered = []
    for i in range(max(map(len, groups.values()), default=0)):
        for key in keys:
            if i < len(groups[key]):
                ordered.append(groups[key][i])
    return ordered


def normalize_snapshot(payload, expected, now):
    """Keep BM best bids and ordinary-city lowest asks, each original timestamp.

    Nonpositive prices, malformed dates, future observations and unrelated rows
    are skipped. The API reports prices in silver, not 1/10,000 silver.
    """
    if not isinstance(payload, list) or len(payload) > 250000:
        raise ValueError("Unexpected Black Market public data response.")
    expected = set(expected)
    names = {v.casefold(): k for k, v in BUY_CITIES.items()}
    names["black market"] = BM_ID
    out = {}
    for row in payload:
        if not isinstance(row, dict) or row.get("item_id") not in expected:
            continue
        try:
            quality = int(row.get("quality"))
        except (TypeError, ValueError):
            continue
        if quality not in QUALITIES:
            continue
        raw_city = str(row.get("city", "")).strip()
        city_id = raw_city if raw_city in BUY_CITIES or raw_city == BM_ID else names.get(raw_city.casefold())
        if not city_id:
            continue
        side, field = ("bid", "buy_price_max") if city_id == BM_ID else ("ask", "sell_price_min")
        try:
            price = float(row.get(field))
        except (ValueError, TypeError):
            continue
        observed = source_timestamp(row.get(field + "_date"))
        if not math.isfinite(price) or price <= 0 or price > 1e13 or observed is None or observed > now + 60:
            continue
        key = (row["item_id"], quality, city_id, side)
        if key not in out or observed > out[key][1]:
            out[key] = (price, observed)
    return out


def value_quote(prices, item, qual, city_id, side, now):
    """Your newest own observation (manual check or Data Client capture), however old; a public
    snapshot only when you never observed this item, quality and city yourself."""
    values = [q for q in prices.get((item, qual, city_id, side), [])
              if q["seen"] is not None and q["seen"] <= now + 60 and q["price"] > 0]
    own = [q for q in values if q["source"] in OWN_SOURCES]
    return max(own or values, key=lambda q: (q["seen"], SOURCE_RANK.get(q["source"], 0)), default=None)


def unit_profit(bm_bid, ask, settings):
    """Estimated silver per item: BM order after tax and buffer, minus the city price and transport."""
    return bm_bid * (1 - settings["tax_rate"] - settings["buffer"]) - ask - settings["transport_per_item"]


def realized_profit(sold_price, buy_price, quantity, settings):
    """Silver made on a finished sale: sale price after tax, minus purchase and transport, per unit."""
    return (sold_price * (1 - settings["tax_rate"]) - buy_price - settings["transport_per_item"]) * quantity


def meets_filters(bm_bid, ask, settings):
    profit = unit_profit(bm_bid, ask, settings)
    return profit >= settings["min_profit"] and profit / ask >= settings["min_margin"]


def max_buy(bm_bid, settings):
    """Highest whole-silver city price that still passes min_profit and min_margin, or None.

    profit >= min_profit  <=>  ask <= net - min_profit
    profit / ask >= min_margin  <=>  ask <= net / (1 + min_margin)
    where net is the BM order after tax, buffer and transport.
    """
    net = unit_profit(bm_bid, 0, settings)
    price = math.floor(min(net - settings["min_profit"], net / (1 + settings["min_margin"])))
    # Float rounding at an exact boundary: never return a price the filters themselves reject.
    while price > 0 and not meets_filters(bm_bid, price, settings):
        price -= 1
    return price if price > 0 else None


def route_limit(bm_bid, settings, extra):
    """Highest whole-silver price for the lower-enchant item when `extra` (materials and fees)
    comes on top: the total still passes min_profit and min_margin. None when nothing is left."""
    limit = max_buy(bm_bid, settings)
    if limit is None:
        return None
    price = math.floor(limit - extra)
    while price > 0 and not meets_filters(bm_bid, price + extra, settings):
        price -= 1
    return price if price > 0 else None


def material_quote(prices, material, city_id, now):
    """Rune/soul/relic listings carry no real quality: every quality slot counts, own prices first."""
    values = [q for qual in QUALITIES for q in prices.get((material, qual, city_id, "ask"), [])]
    return value_quote({(material, 0, city_id, "ask"): values}, material, 0, city_id, "ask", now)


def upgrade_route(item_id, tier, enchant, quality, city_id, bm, prices, materials, count, settings, now, names):
    """Best way to get this .1–.3 item by upgrading a lower enchantment of the same item and
    quality bought in `city_id`, or None (.0/.4, or no upgrade cost known).

    materials(s→e) = Σ count × material price for each step s+1..e
    cost = lower item + materials + enchant_fee × steps; profit = BM order after fees − cost.
    The route passes on the same limits as a direct purchase (min profit, min margin on cost)."""
    if not count or not 1 <= enchant <= 3:
        return None
    stale = settings["max_age_hours"] * 3600
    base = item_id.split("@")[0]
    own = lambda q: q["source"] in OWN_SOURCES
    routes = []
    for start in range(enchant):
        needed = []
        for level in range(start + 1, enchant + 1):
            material = f"T{tier}_{UPGRADE_MATERIALS[level]}"
            q = materials.get((material, city_id))
            needed.append({"item_id": material, "name": names.get(material, material), "count": count,
                           "unit_price": q["price"] if q else None,
                           "age_seconds": max(0, now - q["seen"]) if q else None,
                           "source": q["source"] if q else None,
                           "fresh": bool(q) and now - q["seen"] <= stale, "own": bool(q) and own(q)})
        known = all(m["unit_price"] is not None for m in needed)
        materials_cost = sum(m["count"] * m["unit_price"] for m in needed) if known else None
        fee = settings["enchant_fee"] * (enchant - start)
        limit = route_limit(bm["price"], settings, materials_cost + fee) if known else None
        source_id = base if start == 0 else f"{base}@{start}"
        q = value_quote(prices, source_id, quality, city_id, "ask", now)
        source = {"item_id": source_id, "ask": q["price"], "age_seconds": max(0, now - q["seen"]),
                  "observed": q["seen"], "source": q["source"], "fresh": now - q["seen"] <= stale} if q else None
        complete = known and source is not None
        total = source["ask"] + materials_cost + fee if complete else None
        fresh = complete and source["fresh"] and all(m["fresh"] for m in needed)
        routes.append({
            "city_id": city_id, "city": BUY_CITIES[city_id], "from_enchant": start, "to_enchant": enchant,
            "source": source, "materials": [{k: v for k, v in m.items() if k != "own"} for m in needed],
            "materials_cost": materials_cost, "fee": fee, "total_cost": total,
            "profit": unit_profit(bm["price"], total, settings) if complete else None,
            "max_source_price": limit, "complete": complete, "fresh": fresh,
            "passes": bool(fresh and meets_filters(bm["price"], total, settings)),
            # Ruled out: materials alone use up the limit, or a recent price of the lower item fails.
            "possible": not (known and limit is None)
                        and not (source and source["fresh"] and known and source["ask"] > limit),
            "estimated": not (fresh and own(bm) and own(q) and all(m["own"] for m in needed)),
        })
    return max(routes, key=route_rank)


def route_rank(route):
    """Best route first: recent and passing (most profit), then still possible (closest enchantment)."""
    profit = route["profit"] if route["profit"] is not None else -math.inf
    return (route["passes"], route["possible"], profit if route["passes"] else 0, route["from_enchant"])


def volume_plan(bm_levels, listings, settings):
    """Buy several at once: walk the Black Market order levels (highest first) against the city's
    sell listings (cheapest first), taking units while each still earns something:

        profit per unit = BM level × (1 − tax − buffer) − listing − transport  > 0
        and profit / listing ≥ min_margin

    The plan passes when the total profit reaches min_profit (a limit per buy decision). A
    break-even first unit is still taken, so a single unit gives exactly the old verdict."""
    bm = [[level["price"], level["amount"]] for level in bm_levels]
    asks = [[price, amount] for price, amount in listings]
    i = j = units = 0
    cost = value = profit = 0.0
    detail, highest = [], None
    while i < len(bm) and j < len(asks):
        (bid, wanted), (ask, offered) = bm[i], asks[j]
        each = unit_profit(bid, ask, settings)
        if not (each > 0 or (units == 0 and each >= 0)) or each / ask < settings["min_margin"]:
            break
        n = 1 if each <= 0 else min(wanted, offered)
        units += n
        cost += ask * n
        value += bid * (1 - settings["tax_rate"]) * n
        profit += each * n
        highest = ask
        if len(detail) < 10:
            detail.append({"bm_price": bid, "price": ask, "units": n, "profit_each": each})
        bm[i][1] -= n
        asks[j][1] -= n
        if each <= 0:
            break
        i += bm[i][1] == 0
        j += asks[j][1] == 0
    return {"units": units, "total_cost": cost, "total_value": value, "total_profit": profit,
            "avg_price": cost / units if units else None, "max_price": highest, "levels": detail,
            "passes": units > 0 and profit >= settings["min_profit"]}


def rank_rows(items, prices, settings, now, limit=MAX_ROWS, upgrades=None, names=None):
    """Return BM-first shortlist; profit is conditional on quoted prices still existing.

    The tier, enchantment, item type and quality filters apply before the shortlist cut and the
    counts, so a narrow filter shows the best matching rows, not leftovers of a mixed top list.
    Row fields describe buying the item directly; `upgrade` (per city quote and best overall)
    describes buying a lower enchantment and upgrading it at the Artifact Foundry."""
    upgrades, names = upgrades or {}, names or {}
    outcomes = []
    stale_seconds = settings["max_age_hours"] * 3600
    materials = {(m, c): material_quote(prices, m, c, now) for m in MATERIAL_IDS for c in settings["cities"]}
    for item_id, name, tier, enchant in filter_items(items, settings):
        for qual in settings["qualities"]:
            qname = QUALITIES[qual]
            bm = value_quote(prices, item_id, qual, BM_ID, "bid", now)
            if not bm:
                continue
            # The Black Market order book: your Data Client sees every level with its quantity;
            # a public or typed price is one unit of unknown quantity.
            book = [{"price": p, "amount": a} for p, a in bm.get("levels") or [(bm["price"], 1)]]
            order_value = sum(level["price"] * level["amount"] for level in book)
            if max(bm["price"], order_value) < settings["min_bm_price"]:
                continue
            unit_rules = {**settings, "min_profit": 0}  # what one more unit may cost at a given level
            city_quotes = []
            viable = []
            for city_id in settings["cities"]:
                q = value_quote(prices, item_id, qual, city_id, "ask", now)
                if q:
                    profit = unit_profit(bm["price"], q["price"], settings)
                    margin = profit / q["price"] if q["price"] > 0 else None
                    age = max(0, now - q["seen"])
                    fresh = age <= stale_seconds
                    city_quotes.append({"city_id": city_id, "city": BUY_CITIES[city_id], "ask": q["price"],
                                        "age_seconds": age, "source": q["source"], "observed": q["seen"],
                                        "known_depth": q.get("depth"), "net_profit": profit,
                                        "margin": margin, "fresh": fresh, "depth_known": bool(q.get("levels")),
                                        "plan": volume_plan(book, q.get("levels") or [(q["price"], 1)], settings)})
                    if fresh:
                        viable.append(city_quotes[-1])
                else:
                    city_quotes.append({"city_id": city_id, "city": BUY_CITIES[city_id], "ask": None,
                                        "age_seconds": None, "source": "missing", "known_depth": None,
                                        "net_profit": None, "margin": None, "fresh": False,
                                        "depth_known": False, "plan": None})
                city_quotes[-1]["upgrade"] = upgrade_route(
                    item_id, tier, enchant, qual, city_id, bm, prices, materials,
                    upgrades.get(item_id.split("@")[0]), settings, now, names)
            city_quotes.sort(key=lambda q: (q["net_profit"] is None, -q["net_profit"] if q["net_profit"] is not None else 0))
            best = max(viable, key=lambda c: c["net_profit"]) if viable else None
            bm_age = max(0, now - bm["seen"])
            bm_fresh = bm_age <= stale_seconds
            eligible = bool(bm_fresh and best is not None and meets_filters(bm["price"], best["ask"], settings))
            outcomes.append({"item_id": item_id, "name": name, "tier": tier, "enchant": enchant,
                             "item_type": item_type(item_id),
                             "tier_enchant": f"{tier}.{enchant}", "quality": qual, "quality_name": qname,
                             "bm_bid": bm["price"], "bm_age_seconds": bm_age,
                             "bm_observed": bm["seen"], "bm_source": bm["source"],
                             "bm_depth": bm.get("depth"), "bm_fresh": bm_fresh,
                             "max_buy": max_buy(bm["price"], settings),
                             "bm_wanted": sum(level["amount"] for level in book) if bm.get("levels") else None,
                             "bm_levels": book, "bm_order_value": order_value,
                             # Buying several: the most one unit may cost at the lowest and highest order level.
                             "volume_limit": max_buy(book[-1]["price"], unit_rules),
                             "volume_top_limit": max_buy(book[0]["price"], unit_rules),
                             "volume_top_units": book[0]["amount"],
                             "best_city": best, "net_profit": best["net_profit"] if best else None,
                             "margin": best["margin"] if best else None,
                             "eligible": eligible, "city_quotes": city_quotes,
                             "upgrade": max((c["upgrade"] for c in city_quotes if c["upgrade"]), key=route_rank,
                                            default=None),
                             "estimated": bm["source"] != "local" or (best and best["source"] != "local"),
                             "note": "Trade candidate — verify actual BM quantity and city listing." if eligible
                                     else "BM bid is older than your limit." if not bm_fresh else
                                     "No recent shopping-city ask." if not best else
                                     "Below your profit / margin filter."})
    # The size of the prize first: everything the Black Market wants of it (one unit when unknown).
    order = lambda v: (-v["bm_order_value"], -(v["net_profit"] if v["net_profit"] is not None else -1e15),
                       v["item_id"], v["quality"])
    outcomes.sort(key=order)
    # The shortlist is the largest orders, plus the most profitable qualifying rows (bought
    # directly, several at once, or by upgrading) below that cut, so a good candidate is never missed.
    def best_profit(v):
        route = v["upgrade"] if v["upgrade"] and v["upgrade"]["passes"] and v["bm_fresh"] else None
        plans = [c["plan"]["total_profit"] for c in v["city_quotes"]
                 if v["bm_fresh"] and c["fresh"] and c["plan"] and c["plan"]["passes"]]
        return max(v["net_profit"] if v["eligible"] else -math.inf, route["profit"] if route else -math.inf,
                   *plans, -math.inf)
    extra = sorted((v for v in outcomes[limit:] if best_profit(v) > -math.inf), key=lambda v: -best_profit(v))[:limit]
    rows = sorted(outcomes[:limit] + extra, key=order)
    return rows, {"bm_with_bid": len(outcomes), "within_filters": sum(v["eligible"] for v in outcomes),
                  "with_city_ask": sum(bool(v["best_city"]) for v in outcomes)}


class BlackMarketFeed:
    def __init__(self, store, hosts):
        self.store, self.hosts = store, hosts
        self.catalog = gear_catalog(store.metadata)
        self.catalog_ids = {item[0]: item for item in self.catalog}
        items = store.metadata.get("items", {})
        self.upgrades = {base: count for base, count in (store.metadata.get("upgrades") or {}).items()
                         if isinstance(count, int) and count > 0}
        self.names = {m: str((items.get(m) or {}).get("name") or m) for m in MATERIAL_IDS}
        # Upgrade materials are fetched like gear (no enchantment; tier from the id).
        self.material_rows = [(m, self.names[m], int(m[1]), 0) for m in MATERIAL_IDS]
        self._workers = {}
        self._closed = False
        # Items removed from a run, kept in memory so the dashboard's Undo can put them back.
        self._removed = {}
        with store.lock:
            store.db.executescript("""
                CREATE TABLE IF NOT EXISTS bm_profile(server TEXT PRIMARY KEY, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS bm_quotes(
                    server TEXT NOT NULL,item_id TEXT NOT NULL,quality INTEGER NOT NULL,
                    city_id TEXT NOT NULL,side TEXT NOT NULL,price REAL NOT NULL,
                    seen REAL NOT NULL,fetched_at REAL NOT NULL,
                    PRIMARY KEY(server,item_id,quality,city_id,side));
                CREATE TABLE IF NOT EXISTS bm_manual(
                    server TEXT NOT NULL,item_id TEXT NOT NULL,quality INTEGER NOT NULL,
                    city_id TEXT NOT NULL,side TEXT NOT NULL,price REAL NOT NULL,
                    seen REAL NOT NULL,quantity INTEGER,
                    PRIMARY KEY(server,item_id,quality,city_id,side));
                CREATE TABLE IF NOT EXISTS bm_progress(
                    server TEXT PRIMARY KEY, cursor INTEGER NOT NULL DEFAULT 0,
                    last_attempt REAL,last_success REAL,retry_at REAL DEFAULT 0,
                    error TEXT, processed INTEGER DEFAULT 0,total INTEGER DEFAULT 0);
                CREATE TABLE IF NOT EXISTS bm_searches(
                    server TEXT NOT NULL,city_id TEXT NOT NULL,item_id TEXT NOT NULL,
                    quality INTEGER,status TEXT NOT NULL,updated_at REAL NOT NULL,
                    PRIMARY KEY(server,city_id,item_id));
                CREATE TABLE IF NOT EXISTS bm_fetched(
                    server TEXT NOT NULL,item_id TEXT NOT NULL,fetched_at REAL NOT NULL,
                    PRIMARY KEY(server,item_id));
                CREATE TABLE IF NOT EXISTS bm_runs(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, server TEXT NOT NULL,
                    started_at REAL NOT NULL, ended_at REAL);
                CREATE UNIQUE INDEX IF NOT EXISTS bm_runs_one_open ON bm_runs(server) WHERE ended_at IS NULL;
                CREATE TABLE IF NOT EXISTS bm_run_items(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER NOT NULL REFERENCES bm_runs(id),
                    server TEXT NOT NULL, item_id TEXT NOT NULL, quality INTEGER NOT NULL,
                    city_id TEXT NOT NULL, buy_price REAL NOT NULL, quantity INTEGER NOT NULL,
                    bought_at REAL NOT NULL, sold_price REAL, sold_at REAL,
                    request_id TEXT NOT NULL UNIQUE, sold_request_id TEXT);
            """)
            # Older databases: new columns arrive with safe defaults (never reset; bought directly).
            if "reset_at" not in {row[1] for row in store.db.execute("PRAGMA table_info(bm_progress)")}:
                store.db.execute("ALTER TABLE bm_progress ADD COLUMN reset_at REAL NOT NULL DEFAULT 0")
            run_columns = {row[1] for row in store.db.execute("PRAGMA table_info(bm_run_items)")}
            for column in ("upgraded_from INTEGER", "materials_cost REAL"):
                if column.split()[0] not in run_columns:
                    store.db.execute(f"ALTER TABLE bm_run_items ADD COLUMN {column}")
            store.db.commit()

    def close(self):
        self._closed = True

    def profile(self, server):
        with self.store.lock:
            row = self.store.db.execute('SELECT data FROM bm_profile WHERE server=?', (server,)).fetchone()
            return validate_profile({}, json.loads(row["data"]) if row else {})

    def set_profile(self, server, settings):
        if server not in self.hosts:
            raise ValueError("Choose a valid game server.")
        with self.store.lock:
            result = validate_profile(self.profile(server), settings)
            self.store.db.execute('INSERT INTO bm_profile VALUES (?,?) ON CONFLICT(server) DO UPDATE SET data=excluded.data',
                                  (server, json.dumps(result)))
            self.store.db.commit()
            return result

    def progress(self, server):
        with self.store.lock:
            row = self.store.db.execute('SELECT * FROM bm_progress WHERE server=?', (server,)).fetchone()
            base = dict(row) if row else {"cursor": 0,"last_attempt": None,"last_success": None,
                                         "retry_at": 0,"error": None,"processed": 0,"total": 0,"reset_at": 0}
            base["busy"] = server in self._workers
            base["catalog_total"] = len(self.catalog)
            base["cached_item_ids"] = self.store.db.execute(
                'SELECT COUNT(DISTINCT item_id) FROM bm_quotes WHERE server=? AND city_id=?',
                (server, BM_ID)).fetchone()[0]
            return base

    def _update(self, server, **updates):
        self.store.db.execute('INSERT OR IGNORE INTO bm_progress(server) VALUES (?)', (server,))
        columns = ','.join(f"{key}=?" for key in updates)
        self.store.db.execute(f'UPDATE bm_progress SET {columns} WHERE server=?', (*updates.values(), server))
        self.store.db.commit()

    def hot_items(self, server, now, settings):
        """What to fetch first: upgrade materials, then catalog rows allowed by the tier, enchantment
        and type filters with a known BM order (any quality) >= min_bm_price, highest order first,
        each followed by its lower enchantments (an upgrade route needs their prices). Only rows
        whose public prices are missing or older than HOT_REFRESH. Bids come from public data,
        manual checks and the Data Client's live captures."""
        db = self.store.db
        bids = {}
        for table in ("bm_quotes", "bm_manual"):
            for item_id, bid in db.execute(f"SELECT item_id, MAX(price) FROM {table} WHERE server=? AND city_id=? "
                                           "AND side='bid' GROUP BY item_id", (server, BM_ID)):
                bids[item_id] = max(bid, bids.get(item_id, 0))
        for info, orders in db.execute("SELECT info, orders FROM observations WHERE side='bid' AND market_key LIKE ?",
                                       (f"{server}|{BM_ID}|%",)):
            item_id = json.loads(info).get("item_id")
            live = [o for o in json.loads(orders) if not o.get("expires") or o["expires"] > now]
            if live:
                # A captured book is worth everything it wants: Σ price × units.
                bids[item_id] = max(sum(o["price"] * o["amount"] for o in live), bids.get(item_id, 0))
        fetched = dict(db.execute("SELECT item_id, fetched_at FROM bm_fetched WHERE server=?", (server,)))
        due = lambda item_id: item_id not in fetched or now - fetched[item_id] > HOT_REFRESH
        allowed = {row[0] for row in filter_items(self.catalog, settings)}
        hot = {row[0]: row for row in self.material_rows if self.upgrades and due(row[0])}
        for _, item_id in sorted((-bid, item_id) for item_id, bid in bids.items()
                                 if item_id in allowed and bid >= settings["min_bm_price"]):
            _, _, _, enchant = self.catalog_ids[item_id]
            base = item_id.split("@")[0]
            siblings = [base if s == 0 else f"{base}@{s}" for s in range(enchant)] \
                if base in self.upgrades and enchant <= 3 else []
            for candidate in [item_id, *siblings]:
                if candidate in self.catalog_ids and candidate not in hot and due(candidate):
                    hot[candidate] = self.catalog_ids[candidate]
        return list(hot.values())

    def captured(self, server, seen):
        """The Data Client just delivered Black Market orders (stored with this `seen` time). If gear
        worth at least min_bm_price is waiting for prices, fetch just those now (rounded up to one
        50-item batch); discovery stays with the view's own 5-minute cadence. trigger() keeps the
        cooldown and public API limits. Never raises: a capture must not fail because of the scanner."""
        try:
            if server not in self.hosts:
                return
            with self.store.lock:
                hot = self.hot_items(server, seen, self.profile(server))
                if hot:
                    self.trigger(server, count=min(SCAN_INCREMENT, max(SCAN_BATCH, len(hot))))
        except Exception:  # noqa: BLE001 - the scan status reports scanner problems; the ingest goes on
            return

    def trigger(self, server, count=SCAN_INCREMENT, mode="next", now=None):
        if server not in self.hosts:
            raise ValueError("Choose a valid game server.")
        if mode not in ("next", "priority"):
            raise ValueError("Scan mode must be next or priority.")
        if isinstance(count, bool) or not isinstance(count, int) or count < 50 or count > 1800:
            raise ValueError("Choose 50–1,800 items per scan.")
        now = time.time() if now is None else now
        with self.store.lock:
            current = self.progress(server)
            if server in self._workers:
                return {"started": False, "reason": "Scan already running.", "progress": current}
            if current["retry_at"] and now < current["retry_at"]:
                return {"started": False, "reason": "Public API cooldown active.", "progress": current}
            if current["last_attempt"] and now-current["last_attempt"] < MIN_SCAN_INTERVAL:
                return {"started": False, "reason": "Scanner is cooling down.", "progress": current}
            offset = current["cursor"] % max(1, len(self.catalog))
            count = min(count, len(self.catalog))
            # Items with a valuable known order come first; the rest of the slice continues discovery.
            hot = self.hot_items(server, now, self.profile(server))[:count]
            taken = {row[0] for row in hot}
            if mode == "priority":
                discovery = [row for row in self.catalog if row[2] >= 7]
            else:
                discovery = self.catalog[offset:] + self.catalog[:offset]
            selected = hot + [row for row in discovery[:count - len(hot)] if row[0] not in taken]
            self._update(server, last_attempt=now, error=None, processed=0, total=len(selected))
            worker = threading.Thread(target=self._scan, args=(server, selected, offset, mode != "priority", len(hot)),
                                      name="bm-"+server, daemon=True)
            self._workers[server] = worker
            worker.start()
            return {"started": True, "progress": self.progress(server)}

    def _prices_url(self, server, ids):
        params = urlencode({"locations": "Black Market," + ','.join(BUY_CITIES.values()), "qualities": "1,2,3,4,5"})
        return (self.hosts[server] + '/api/v2/stats/prices/'
                + ','.join(quote(item_id, safe='@_') for item_id in ids) + '.json?' + params)

    def _save_batch(self, server, ids, normalized, received):
        """Store one fetched batch; every requested item counts as fetched, listed or not. Holds the lock."""
        for (item_id, quality, city_id, side), (price, seen) in normalized.items():
            self.store.db.execute('''INSERT INTO bm_quotes VALUES (?,?,?,?,?,?,?,?)
                ON CONFLICT(server,item_id,quality,city_id,side) DO UPDATE SET
                price=excluded.price,seen=excluded.seen,fetched_at=excluded.fetched_at
                WHERE excluded.seen>=bm_quotes.seen''',
                (server, item_id, quality, city_id, side, price, seen, received))
        self.store.db.executemany('INSERT INTO bm_fetched VALUES (?,?,?) ON CONFLICT(server,item_id) '
                                  'DO UPDATE SET fetched_at=excluded.fetched_at',
                                  [(server, item_id, received) for item_id in ids])
        self.store.db.commit()

    def _scan(self, server, catalog, start_cursor, advance=True, hot=0):
        """Fetch catalog rows in batches. The first `hot` rows are re-checks; only the rows after
        them are discovery and move the cursor."""
        processed = 0
        error_msg = None
        retry_at = 0
        cursor = lambda: ((start_cursor + max(0, processed - hot)) % max(1, len(self.catalog))
                          if advance else start_cursor)
        try:
            for start in range(0, len(catalog), SCAN_BATCH):
                if self._closed: return
                ids = [row[0] for row in catalog[start:start+SCAN_BATCH]]
                try:
                    response = fetch_json(self._prices_url(server, ids))
                    received = time.time()
                    normalized = normalize_snapshot(response, ids, received)
                    with self.store.lock:
                        if self._closed: return
                        self._save_batch(server, ids, normalized, received)
                        processed += len(ids)
                        self._update(server, processed=processed, cursor=cursor(), last_success=received)
                except (PublicAPIError, ValueError, OSError) as err:
                    error_msg = str(err)
                    retry_at = getattr(err, 'retry_at', 0) or time.time()+300
                    break
                time.sleep(SCAN_CALL_PAUSE)
        finally:
            with self.store.lock:
                if not self._closed:
                    self._update(server, error=error_msg, retry_at=retry_at, processed=processed, cursor=cursor())
                self._workers.pop(server, None)

    def refresh_items(self, server, item_ids, pause=SCAN_CALL_PAUSE):
        """Refresh public quotes for selected catalog items, synchronously.

        The headless scanner uses this to re-check items already in the local
        cache. It neither moves the discovery cursor nor starts a worker.
        Network/API errors propagate after earlier batches have been saved.
        """
        if server not in self.hosts:
            raise ValueError("Choose a valid game server.")
        if self._closed:
            raise RuntimeError("The Black Market feed is closed.")
        if isinstance(item_ids, str) or not isinstance(item_ids, (list, tuple, set, frozenset)):
            raise ValueError("Item IDs must be a list.")
        requested = list(dict.fromkeys(item_ids))
        if not all(isinstance(item_id, str) for item_id in requested):
            raise ValueError("Item IDs must be text.")
        ids = [item_id for item_id in requested if item_id in self.catalog_ids]
        summary = {"items": len(ids), "ignored": len(requested) - len(ids),
                   "batches": 0, "quotes": 0, "fetched_at": None}
        retry_at = self.progress(server)["retry_at"] or 0
        if retry_at > time.time():
            raise PublicAPIError("Public API is cooling down; try again after the displayed retry time.", retry_at)
        for start in range(0, len(ids), SCAN_BATCH):
            if self._closed:
                raise RuntimeError("The Black Market feed is closed.")
            batch = ids[start:start + SCAN_BATCH]
            try:
                response = fetch_json(self._prices_url(server, batch))
            except PublicAPIError as error:
                if error.retry_at:
                    # The discovery scanner shares this allowance: record the pause for it too.
                    with self.store.lock:
                        current = self.progress(server)["retry_at"] or 0
                        self._update(server, retry_at=max(current, error.retry_at))
                        self.store.db.commit()
                raise
            received = time.time()
            normalized = normalize_snapshot(response, batch, received)
            with self.store.lock:
                if self._closed:
                    raise RuntimeError("The Black Market feed is closed.")
                self._save_batch(server, batch, normalized, received)
            summary["batches"] += 1
            summary["quotes"] += len(normalized)
            summary["fetched_at"] = received
            if start + SCAN_BATCH < len(ids):
                time.sleep(pause)
        return summary

    def record_manual(self, body, now=None):
        if not isinstance(body, dict):
            raise ValueError('Expected a price-check object.')
        server = body.get('server')
        item_id = body.get('item_id')
        if server not in self.hosts or item_id not in self.catalog_ids:
            raise ValueError('Choose an available equipment item and server.')
        try:
            quality = int(body.get('quality'))
        except (TypeError, ValueError):
            raise ValueError('Choose an item quality.') from None
        if quality not in QUALITIES: raise ValueError('Choose an item quality.')
        side = body.get('side', 'ask')
        city = str(body.get('city_id') or '')
        if side == 'ask' and city not in BUY_CITIES or side == 'bid' and city != BM_ID:
            raise ValueError('Use a normal city for buy price checks or the Black Market for sell checks.')
        now = time.time() if now is None else now
        if body.get('remove') is True:
            with self.store.lock:
                self.store.db.execute('DELETE FROM bm_manual WHERE server=? AND item_id=? AND quality=? AND city_id=? AND side=?',
                                      (server,item_id,quality,city,side))
                self.store.db.commit()
            return {"ok": True}
        price = finite(body.get('price'), 'price', 1, 1e13)
        quantity = body.get('quantity')
        if quantity in ('', None):
            quantity = None
        else:
            if isinstance(quantity, bool):raise ValueError('Quantity must be a whole number.')
            quantity = finite(quantity, 'quantity', 1, 10000000)
            if int(quantity) != quantity:raise ValueError('Quantity must be a whole number.')
            quantity = int(quantity)
        with self.store.lock:
            self.store.db.execute('INSERT INTO bm_manual VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(server,item_id,quality,city_id,side) DO UPDATE SET price=excluded.price,seen=excluded.seen,quantity=excluded.quantity',
                                  (server,item_id,quality,city,side,price,now,quantity))
            self.store.db.commit()
        return {"ok": True}

    def searches(self, server):
        """Search-queue progress: {city_id: {item_id: {quality, status, at}}}."""
        out = {}
        with self.store.lock:
            for row in self.store.db.execute('SELECT city_id,item_id,quality,status,updated_at FROM bm_searches '
                                             'WHERE server=? ORDER BY updated_at', (server,)):
                out.setdefault(row["city_id"], {})[row["item_id"]] = {
                    "quality": row["quality"], "status": row["status"], "at": row["updated_at"]}
        return out

    def record_searches(self, body, now=None):
        """Save queue outcomes for one city; later entries are newer. status None forgets an item."""
        if not isinstance(body, dict):
            raise ValueError('Expected a search-queue update.')
        server, city = body.get('server'), body.get('city_id')
        if server not in self.hosts:
            raise ValueError('Choose a valid game server.')
        if city not in BUY_CITIES:
            raise ValueError('Choose a purchase city.')
        now = time.time() if now is None else now
        if body.get('reset') is True:
            with self.store.lock:
                self.store.db.execute('DELETE FROM bm_searches WHERE server=? AND city_id=?', (server, city))
                self.store.db.commit()
            return {"ok": True, "ignored": 0, "searches": self.searches(server)}
        entries = body.get('entries')
        if not isinstance(entries, list) or not 1 <= len(entries) <= 10000:
            raise ValueError('Send 1–10,000 search entries.')
        parsed, ignored = [], 0
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get('item_id'), str):
                raise ValueError('Each search entry needs an item_id.')
            quality, status, at = entry.get('quality'), entry.get('status'), entry.get('at')
            if quality is not None and (type(quality) is not int or quality not in QUALITIES):
                raise ValueError('Choose an item quality.')
            if status is not None and status not in SEARCH_STATUSES:
                raise ValueError('Search status must be copied, checked or skipped.')
            # Undo sends the original time back so the previously current item is current again.
            if at is not None and (isinstance(at, bool) or not isinstance(at, (int, float))
                                   or not 0 < at <= now + 5):
                raise ValueError('Search times must be past timestamps.')
            # Old browser progress may name items no longer in the catalog; drop them.
            if entry['item_id'] not in self.catalog_ids:
                ignored += 1
                continue
            parsed.append((entry['item_id'], quality, status, at))
        with self.store.lock:
            for i, (item_id, quality, status, at) in enumerate(parsed):
                if status is None:
                    self.store.db.execute('DELETE FROM bm_searches WHERE server=? AND city_id=? AND item_id=?',
                                          (server, city, item_id))
                else:
                    self.store.db.execute(
                        'INSERT INTO bm_searches VALUES (?,?,?,?,?,?) ON CONFLICT(server,city_id,item_id) '
                        'DO UPDATE SET quality=excluded.quality,status=excluded.status,updated_at=excluded.updated_at',
                        (server, city, item_id, quality, status, at if at is not None else now + i * 1e-6))
            self.store.db.commit()
        return {"ok": True, "ignored": ignored, "searches": self.searches(server)}

    def state(self, server, now=None, auto=True):
        if server not in self.hosts: raise ValueError('Choose a valid game server.')
        now = time.time() if now is None else now
        with self.store.lock:
            profile = self.profile(server)
            prog = self.progress(server)
            # While the view is open (it polls this endpoint), discovery walks the catalog in
            # bounded slices; trigger() itself enforces the busy, cooldown and API-backoff guards.
            if auto and self.catalog and (not prog['last_attempt'] or now - prog['last_attempt'] >= AUTO_SCAN_INTERVAL):
                self.trigger(server, now=now)
                prog = self.progress(server)
            rows, counts = rank_rows(self.catalog, self._quotes(server, now, prog["reset_at"]), profile, now, MAX_ROWS,
                                     self.upgrades, self.names)
            unsold = self.store.db.execute(
                "SELECT COALESCE(SUM(i.quantity),0) FROM bm_run_items i JOIN bm_runs r ON r.id=i.run_id "
                "WHERE r.server=? AND r.ended_at IS NULL AND i.sold_at IS NULL", (server,)).fetchone()[0]
            return {"server": server, "now": now, "profile": profile, "progress": prog,
                    "rows": rows, "counts": counts, "searches": self.searches(server),
                    "run_unsold": unsold,
                    "recent_captures": self._recent_captures(server, now, profile, rows, prog["reset_at"]),
                    "auto_scan_interval": AUTO_SCAN_INTERVAL,
                    "market_cities": [{"id": id, "name": name} for id,name in BUY_CITIES.items()],
                    "disclaimer": 'Public prices are community snapshots, not firm orders or known quantities. Trade manually and reconfirm Black Market orders in-game.'}

    def _recent_captures(self, server, now, profile, rows, reset_at, window=RECENT_WINDOW, limit=5):
        """Black Market orders your own Data Client delivered in the last `window` seconds, grouped
        by base item (newest first), each saying whether it is in the list or why not. Reads only the
        Data Client's own Black Market observations (public prices and typed checks are not
        captures). Holds the lock."""
        listed = {(r["item_id"], r["quality"]) for r in rows}
        groups = {}
        for info, orders, seen in self.store.db.execute(
                "SELECT info, orders, seen FROM observations WHERE side='bid' AND market_key LIKE ? AND seen>=?",
                (f"{server}|{BM_ID}|%", max(now - window, reset_at))):
            info = json.loads(info)
            live = [o for o in json.loads(orders) if not o.get("expires") or o["expires"] > now]
            item_id, quality = info.get("item_id"), info.get("quality")
            if not live or not isinstance(item_id, str):
                continue
            base = item_id.split("@")[0]
            g = groups.setdefault(base, {"base": base, "markets": [], "orders": 0, "wanted": 0, "seen": 0})
            g["markets"].append((max(o["price"] for o in live), item_id, quality,
                                 sum(o["price"] * o["amount"] for o in live)))
            g["orders"] += len(live)
            g["wanted"] += sum(o["amount"] for o in live)
            g["seen"] = max(g["seen"], seen)
        out = []
        for g in sorted(groups.values(), key=lambda g: -g["seen"])[:limit]:
            price, item_id, quality, _ = max(g["markets"], key=lambda m: m[0])
            items = [self.catalog_ids.get(m[1]) for m in g["markets"]]
            enchants = [int(m[1].split("@")[1]) if "@" in m[1] and m[1].split("@")[1].isdigit() else 0
                        for m in g["markets"]]
            qualities = [m[2] for m in g["markets"]]
            name = (self.catalog_ids.get(g["base"]) or next((i for i in items if i), None) or (None, None))[1]
            name = name or str((self.store.metadata.get("items", {}).get(g["base"]) or {}).get("name") or g["base"])
            shown = any((m[1], m[2]) in listed for m in g["markets"])
            out.append({"base": g["base"], "name": name, "orders": g["orders"],
                        "enchant_min": min(enchants), "enchant_max": max(enchants),
                        "quality_min": min(qualities), "quality_max": max(qualities),
                        "wanted": g["wanted"],
                        "highest": price, "highest_item_id": item_id, "highest_quality": quality,
                        "minutes_ago": max(0, now - g["seen"]) / 60, "shown": shown,
                        "hidden_reason": None if shown else self._hidden_reason(g["markets"], profile)})
        return out

    def _hidden_reason(self, markets, profile):
        """Why none of a group's captured orders is listed: the first that applies of untracked
        gear, the value threshold, the tier / enchantment / item type / quality filter."""
        tracked = [m for m in markets if m[1] in self.catalog_ids]
        if not tracked:
            return {"kind": "untracked"}
        valuable = [m for m in tracked if max(m[0], m[3]) >= profile["min_bm_price"]]
        if not valuable:
            return {"kind": "threshold", "minimum": profile["min_bm_price"]}
        checks = (("tiers", lambda m: self.catalog_ids[m[1]][2] in profile["tiers"]),
                  ("enchantments", lambda m: self.catalog_ids[m[1]][3] in profile["enchantments"]),
                  ("item_types", lambda m: item_type(m[1]) in profile["item_types"]),
                  ("qualities", lambda m: m[2] in profile["qualities"]))
        for key, allows in checks:
            valuable = [m for m in valuable if allows(m)]
            if not valuable:
                return {"kind": "filter", "filter": key}
        return {"kind": "not_top"}  # passes everything but is below the list's cut

    def _quotes(self, server, now, reset_at):
        """Every price observation: public snapshots, manual checks and Data Client captures. Black
        Market orders observed before the last reset are ignored (from every source) until seen
        again; city prices are kept. Holds the lock."""
        quotes = {}
        def add(item, qual, cid, side, price, seen, source, depth, levels=None):
            if side == 'bid' and cid == BM_ID and seen < reset_at:
                return
            quotes.setdefault((item, qual, cid, side), []).append(
                {"price": price, "seen": seen, "source": source, "depth": depth, "levels": levels})
        for q in self.store.db.execute('SELECT * FROM bm_quotes WHERE server=?', (server,)):
            add(q['item_id'], q['quality'], q['city_id'], q['side'], q['price'], q['seen'], "public", None)
        for q in self.store.db.execute('SELECT * FROM bm_manual WHERE server=?', (server,)):
            add(q['item_id'], q['quality'], q['city_id'], q['side'], q['price'], q['seen'], "checked manually",
                q['quantity'])
        # Reuse local client observation store rather than another packet parser.
        for market in self.store.markets('live', now):
            if market.get('server') != server or (market.get('item_id') not in self.catalog_ids
                                                  and market.get('item_id') not in self.names):
                continue
            cid, qual, item = str(market['city_id']), market['quality'], market['item_id']
            if cid not in BUY_CITIES and cid != BM_ID: continue
            side = 'bid' if cid == BM_ID else 'ask'
            price, seen = market.get(side), market.get(side+'_seen')
            if price and seen:
                # The Data Client sees the whole order book: (price, units) per level, best first.
                book = {}
                for order in market.get(side + '_orders') or []:
                    book[order["price"]] = book.get(order["price"], 0) + order["amount"]
                levels = sorted(book.items(), reverse=(side == 'bid')) or None
                add(item, qual, cid, side, price, seen, "local", market.get(side+'_best_depth'), levels)
        return quotes

    # ---------- Runs: what you bought, what it should sell for, then a fresh start ----------

    def _open_run(self, server):
        row = self.store.db.execute("SELECT id FROM bm_runs WHERE server=? AND ended_at IS NULL", (server,)).fetchone()
        return row[0] if row else None

    @staticmethod
    def _request_id(body):
        rid = body.get("request_id")
        if not isinstance(rid, str) or not 8 <= len(rid) <= 100:
            raise ValueError("Each run action needs a request_id of 8–100 characters.")
        return rid

    def _run_body(self, body):
        if not isinstance(body, dict):
            raise ValueError("Expected a run object.")
        if body.get("server") not in self.hosts:
            raise ValueError("Choose a valid game server.")
        return body["server"]

    def run_purchase(self, body, now=None):
        """Add a bought item to the open run (one is started when needed) and mark it checked in
        that city. Repeating a request_id changes nothing. Bought by upgrading: `upgraded_from` is
        the lower enchantment bought, `price` the full cost per item (lower item + materials + fee)
        and `materials_cost` the materials and fee part."""
        server = self._run_body(body)
        item_id, quality, city = body.get("item_id"), body.get("quality"), body.get("city_id")
        if item_id not in self.catalog_ids:
            raise ValueError("Choose an available equipment item.")
        if type(quality) is not int or quality not in QUALITIES:
            raise ValueError("Choose an item quality.")
        if city not in BUY_CITIES:
            raise ValueError("Choose the city you bought it in.")
        price = finite(body.get("price"), "price", 1, 1e13)
        quantity = body.get("quantity")
        if type(quantity) is not int or not 1 <= quantity <= 100000:
            raise ValueError("Quantity must be a whole number from 1 to 100,000.")
        upgraded_from, materials_cost = body.get("upgraded_from"), body.get("materials_cost")
        if upgraded_from is not None:
            enchant = self.catalog_ids[item_id][3]
            if type(upgraded_from) is not int or not 0 <= upgraded_from < enchant <= 3:
                raise ValueError("An upgrade starts from a lower enchantment of a .1–.3 item.")
            materials_cost = finite(materials_cost, "materials_cost", 0, price)
        elif materials_cost is not None:
            raise ValueError("Materials cost only applies to an upgrade.")
        rid = self._request_id(body)
        now = time.time() if now is None else now
        with self.store.lock:
            known = self.store.db.execute("SELECT id FROM bm_run_items WHERE request_id=?", (rid,)).fetchone()
            if known:
                return {"ok": True, "entry_id": known[0]}
            run_id = self._open_run(server)
            if run_id is None:
                run_id = self.store.db.execute("INSERT INTO bm_runs(server,started_at) VALUES (?,?)",
                                               (server, now)).lastrowid
            entry = self.store.db.execute(
                "INSERT INTO bm_run_items(run_id,server,item_id,quality,city_id,buy_price,quantity,bought_at,request_id,"
                "upgraded_from,materials_cost) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (run_id, server, item_id, quality, city, price, quantity, now, rid, upgraded_from,
                 materials_cost)).lastrowid
            self.store.db.execute(
                'INSERT INTO bm_searches VALUES (?,?,?,?,?,?) ON CONFLICT(server,city_id,item_id) '
                'DO UPDATE SET quality=excluded.quality,status=excluded.status,updated_at=excluded.updated_at',
                (server, city, item_id, quality, "checked", now))
            self.store.db.commit()
        return {"ok": True, "entry_id": entry}

    def _entry(self, server, body):
        entry_id = body.get("entry_id")
        if type(entry_id) is not int:
            raise ValueError("Choose a bought item.")
        row = self.store.db.execute("SELECT * FROM bm_run_items WHERE id=? AND server=?", (entry_id, server)).fetchone()
        if not row:
            raise ValueError("That bought item no longer exists.")
        return row

    def run_sold(self, body, now=None):
        """Record what a bought item sold for. Repeating the request_id changes nothing."""
        server = self._run_body(body)
        price = finite(body.get("price"), "price", 1, 1e13)
        rid = self._request_id(body)
        now = time.time() if now is None else now
        with self.store.lock:
            row = self._entry(server, body)
            if row["sold_at"] is not None:
                if row["sold_request_id"] == rid:
                    return {"ok": True}
                raise ValueError("That item is already marked sold.")
            self.store.db.execute("UPDATE bm_run_items SET sold_price=?,sold_at=?,sold_request_id=? WHERE id=?",
                                  (price, now, rid, row["id"]))
            self.store.db.commit()
        return {"ok": True}

    def run_remove(self, body, now=None):
        """Undo a mistaken "I bought this": only unsold items of the open run. The removed item is
        kept in memory for RESTORE_WINDOW seconds so `run_restore` can put it back unchanged."""
        server = self._run_body(body)
        now = time.time() if now is None else now
        with self.store.lock:
            row = self._entry(server, body)
            if row["sold_at"] is not None or row["run_id"] != self._open_run(server):
                raise ValueError("Only unsold items of the current run can be removed.")
            self.store.db.execute("DELETE FROM bm_run_items WHERE id=?", (row["id"],))
            self.store.db.commit()
            self._removed = {key: kept for key, kept in self._removed.items() if now - kept[0] < RESTORE_WINDOW}
            self._removed[(server, row["id"])] = (now, dict(row))
        return {"ok": True}

    def run_restore(self, body, now=None):
        """Put back an item removed from the open run a moment ago, with its id, price and time."""
        server = self._run_body(body)
        entry_id = body.get("entry_id")
        if type(entry_id) is not int:
            raise ValueError("Choose a bought item.")
        now = time.time() if now is None else now
        with self.store.lock:
            kept = self._removed.pop((server, entry_id), None)
            if kept is None or now - kept[0] >= RESTORE_WINDOW:
                raise ValueError("This item can no longer be put back. Add it again with I bought this.")
            row = kept[1]
            if row["run_id"] != self._open_run(server):
                raise ValueError("That run is finished. Add the item again with I bought this.")
            columns = list(row)
            self.store.db.execute(f"INSERT INTO bm_run_items({','.join(columns)}) VALUES ({','.join('?' * len(columns))})",
                                  [row[c] for c in columns])
            self.store.db.commit()
        return {"ok": True, "entry_id": entry_id}

    def run_finish(self, body, now=None):
        """Close the open run and start fresh: items still unsold move to a new open run, search
        progress in every city is cleared, Black Market orders seen before now are ignored until
        seen again, every item is due for a refetch and discovery restarts. City prices stay."""
        server = self._run_body(body)
        now = time.time() if now is None else now
        with self.store.lock:
            run_id = self._open_run(server)
            sold = run_id is not None and self.store.db.execute(
                "SELECT 1 FROM bm_run_items WHERE run_id=? AND sold_at IS NOT NULL", (run_id,)).fetchone()
            # A run with nothing sold stays open: there is nothing to close yet.
            if sold:
                self.store.db.execute("UPDATE bm_runs SET ended_at=? WHERE id=?", (now, run_id))
                if self.store.db.execute("SELECT 1 FROM bm_run_items WHERE run_id=? AND sold_at IS NULL",
                                         (run_id,)).fetchone():
                    carry = self.store.db.execute("INSERT INTO bm_runs(server,started_at) VALUES (?,?)",
                                                  (server, now)).lastrowid
                    self.store.db.execute("UPDATE bm_run_items SET run_id=? WHERE run_id=? AND sold_at IS NULL",
                                          (carry, run_id))
            self.store.db.execute("DELETE FROM bm_searches WHERE server=?", (server,))
            self.store.db.execute("DELETE FROM bm_fetched WHERE server=?", (server,))
            self._update(server, reset_at=now, cursor=0)
        try:
            scan = self.trigger(server, now=now)
        except ValueError as err:
            scan = {"started": False, "reason": str(err)}
        return {"ok": True, "scan": {"started": scan["started"], "reason": scan.get("reason")}}

    def run(self, server, now=None):
        """The open run with what each item should sell for now, plus the last 10 finished runs.
        Expected values use the current Black Market order and are estimates."""
        if server not in self.hosts:
            raise ValueError('Choose a valid game server.')
        now = time.time() if now is None else now
        with self.store.lock:
            profile = self.profile(server)
            quotes = self._quotes(server, now, self.progress(server)["reset_at"])
            run_id = self._open_run(server)
            items = self.store.db.execute("SELECT * FROM bm_run_items WHERE run_id=? ORDER BY bought_at,id",
                                          (run_id,)).fetchall() if run_id else []
            past = self.store.db.execute(
                "SELECT r.id,r.started_at,r.ended_at,COALESCE(SUM(i.quantity),0) AS quantity,"
                "COALESCE(SUM(i.buy_price*i.quantity),0) AS spent,"
                "COALESCE(SUM(i.sold_price*i.quantity),0) AS sold_gross "
                "FROM bm_runs r LEFT JOIN bm_run_items i ON i.run_id=r.id "
                "WHERE r.server=? AND r.ended_at IS NOT NULL GROUP BY r.id ORDER BY r.ended_at DESC LIMIT 10",
                (server,)).fetchall()
            started = self.store.db.execute("SELECT started_at FROM bm_runs WHERE id=?", (run_id,)).fetchone() if run_id else None
        tax, transport = profile["tax_rate"], profile["transport_per_item"]
        entries, totals = [], {"unsold": 0, "spent": 0.0, "expected_value": 0.0, "expected_profit": 0.0,
                               "realized": 0.0, "unpriced": 0}
        for e in items:
            item = self.catalog_ids.get(e["item_id"], (e["item_id"], e["item_id"], 0, 0))
            q = e["quantity"]
            out = {"entry_id": e["id"], "item_id": e["item_id"], "name": item[1],
                   "tier_enchant": f"{item[2]}.{item[3]}", "quality": e["quality"],
                   "quality_name": QUALITIES[e["quality"]], "city_id": e["city_id"],
                   "city": BUY_CITIES.get(e["city_id"], e["city_id"]), "buy_price": e["buy_price"],
                   "quantity": q, "bought_at": e["bought_at"], "sold_price": e["sold_price"],
                   "sold_at": e["sold_at"], "order": None, "order_age_seconds": None, "order_source": None,
                   "est_profit_per_item": None, "realized_profit": None, "warning": None,
                   "upgraded_from": e["upgraded_from"], "materials_cost": e["materials_cost"],
                   # Bought as a lower enchantment: it has to be upgraded before it can fill the order.
                   "todo": (f"Upgrade to .{item[3]} at the Artifact Foundry before selling."
                            if e["upgraded_from"] is not None and e["sold_at"] is None else None)}
            totals["spent"] += e["buy_price"] * q
            if e["sold_at"] is not None:
                out["realized_profit"] = realized_profit(e["sold_price"], e["buy_price"], q, profile)
                totals["realized"] += out["realized_profit"]
            else:
                totals["unsold"] += q
                bm = value_quote(quotes, e["item_id"], e["quality"], BM_ID, "bid", now)
                if bm:
                    profit = unit_profit(bm["price"], e["buy_price"], profile)
                    out.update(order=bm["price"], order_age_seconds=max(0, now - bm["seen"]),
                               order_source=bm["source"], est_profit_per_item=profit)
                    totals["expected_value"] += bm["price"] * (1 - tax) * q
                    totals["expected_profit"] += profit * q
                    if profit < 0:
                        out["warning"] = (f"Black Market order is now {bm['price']:,.0f}: "
                                          f"selling loses {-profit * q:,.0f}.")
                else:
                    totals["unpriced"] += 1
                    out["warning"] = "No Black Market order seen since the reset: open the Black Market in Caerleon."
            entries.append(out)
        return {"server": server, "now": now, "started_at": started[0] if started else None,
                "tax_rate": tax, "transport_per_item": transport, "entries": entries, "totals": totals,
                "past_runs": [{"id": r["id"], "started_at": r["started_at"], "ended_at": r["ended_at"],
                               "quantity": r["quantity"], "spent": r["spent"],
                               "realized": r["sold_gross"] * (1 - tax) - r["spent"] - transport * r["quantity"]}
                              for r in past]}
