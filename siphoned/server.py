#!/usr/bin/env python3
"""Local-only receiver for Albion Data Project observations.

No game connection is created here: the separately installed AODP client sends
the public messages it observes to /ingest/{server}/{topic}. Optional private
sale mails go to /private/{server}/{topic} for explicit inventory review.
Prices are partial observations, never a complete order book or proof of a trade.
"""
from __future__ import annotations

import socket
from contextlib import contextmanager
import datetime as dt
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlencode, urlsplit
from urllib.request import urlopen

from . import __version__, autostart

from .engine import DEFAULT_SETTINGS, recommend
from .trades import TradeLedger
from .portfolio import PortfolioLedger
from .arb import (ENERGY_ID, ARB_CITIES, DEFAULT_ARB_SETTINGS,
                 validate_arb_settings, build_arbitrage)
from .public_data import PublicDataFeed, PublicAPIError, fetch_json, merge_prices
from .quote_planner import DEFAULT_QUOTE_SETTINGS, validate_quote_settings, spendable_cash
from .history_stats import summarize_quote_history
from .refining import REFINING_CITIES, REQUIRED_ITEMS, validate_refining_settings, build_refining
from .refining_feed import RefiningDataFeed
from .black_market import BlackMarketFeed
from .values import as_number, location_id

APP_ROOT = Path(__file__).resolve().parent
WEB_ROOT = APP_ROOT / "web"
DEFAULT_DATA_DIR = APP_ROOT.parent / "data"
SERVICE_NAME = "Siphoned"
STATIC_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                ".css": "text/css; charset=utf-8"}
SERVERS = {
    "west": "https://west.albion-online-data.com",
    "east": "https://east.albion-online-data.com",
    "europe": "https://europe.albion-online-data.com",
}
CITIES = {
    "3003": "Black Market", "2004": "Bridgewatch", "5003": "Brecilien",
    "3005": "Caerleon", "4002": "Fort Sterling", "1002": "Lymhurst",
    "3008": "Martlock", "7": "Thetford",
}
PRICE_SCALE = 10000
TICKS_EPOCH = 621355968000000000
MAX_BODY = 8 * 1024 * 1024
MAX_ORDERS = 20000
LIVE_CAPTURE_SECONDS = 10 * 60  # the header says "Live game data" for this long after any capture
UTC = dt.timezone.utc


def finite_number(value, name="number", minimum=0, maximum=1e15):
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a number.")
    try:
        value = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a number.") from None
    if not math.isfinite(value) or not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum:g} and {maximum:g}.")
    return value


def integer(value, name="integer", minimum=0, maximum=10**12):
    result = finite_number(value, name, minimum, maximum)
    if result != int(result):
        raise ValueError(f"{name} must be a whole number.")
    return int(result)


def timestamp(value):
    """Parse ordinary ISO timestamps; naive API times are UTC."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return finite_number(value, "timestamp", 0, 1e12)
    if not isinstance(value, str):
        raise ValueError("Invalid timestamp.")
    value = value.strip()
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    result = dt.datetime.fromisoformat(value)
    if result.tzinfo is None:
        result = result.replace(tzinfo=UTC)
    return result.timestamp()


def market_key(server, city_id, item_id, quality, enchantment):
    return "|".join(map(str, (server, city_id, item_id, quality, enchantment)))


def enchantment_from_id(item_id):
    match = re.search(r"@(\d+)$", item_id)
    return int(match.group(1)) if match else 0


def validate_settings(current, changes):
    if not isinstance(changes, dict):
        raise ValueError("Settings must be a JSON object.")
    result = dict(current)
    limits = {
        "bankroll": (0, 1e15), "free_silver": (0, 1e15),
        "setup_fee": (0, .25), "tax_rate": (0, .5),
        "target_roi": (0, 10), "price_buffer_fraction": (0, .9),
        "max_item_fraction": (0, 1), "market_share": (0, 1),
        "holding_days": (.01, 90), "max_quote_age_seconds": (1, 86400),
        "max_history_age_hours": (1, 720), "downside_fraction": (.001, 1),
        "max_loss_fraction": (0, 1), "reserve_fraction": (0, 1),
        "tick_size": (1, 1000000), "max_history_deviation": (0, 10),
        "inventory_skew_fraction": (0, 1),
        "max_inventory_discount_fraction": (0, .5),
        "reprice_min_age_minutes": (0, 10080),
        "reprice_min_ticks": (1, 1000000),
        "reprice_extra_fill_fraction": (0, 1),
    }
    for key, value in changes.items():
        if key == "premium":
            if not isinstance(value, bool):
                raise ValueError("premium must be true or false.")
            result[key] = value
        elif key in limits:
            low, high = limits[key]
            result[key] = finite_number(value, key, low, high)
        else:
            raise ValueError(f"Unknown setting: {key}")
    if "premium" in changes and "tax_rate" not in changes:
        result["tax_rate"] = .04 if result["premium"] else .08
    if (result.get("setup_fee", .025) + result.get("tax_rate", .04)
            + result.get("price_buffer_fraction", .02)) >= 1:
        raise ValueError("Sale setup fee, sales tax, and price buffer must total less than 100%.")
    if result.get("tick_size", 1) != int(result.get("tick_size", 1)):
        raise ValueError("tick_size must be a whole number of silver.")
    if result.get("reprice_min_ticks", 3) != int(result.get("reprice_min_ticks", 3)):
        raise ValueError("reprice_min_ticks must be a whole number.")
    return result


def validate_position(current, changes):
    if not isinstance(changes, dict):
        raise ValueError("Position must be a JSON object.")
    result = dict(current)
    for key in ("owned_units", "listed_units", "open_buy_units"):
        if key in changes:
            result[key] = integer(changes[key], key)
        else:
            result.setdefault(key, 0)
    for key in ("avg_buy_price", "own_sales_per_day"):
        if key in changes:
            result[key] = None if changes[key] in (None, "") else finite_number(changes[key], key)
        else:
            result.setdefault(key, None)
    if result["listed_units"] > result["owned_units"]:
        raise ValueError("Listed units are part of owned units and cannot exceed them.")
    return result


class Store:
    """Small SQLite store. Its lock covers each complete read/write transaction."""
    def __init__(self, data_dir, metadata_path=None):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.data_dir / "albion_quant.sqlite3", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS config(mode TEXT PRIMARY KEY, data TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS energy_config(id INTEGER PRIMARY KEY CHECK(id=1),
                data TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS energy_quote_settings(
                server TEXT NOT NULL, city_id TEXT NOT NULL, data TEXT NOT NULL,
                PRIMARY KEY(server,city_id));
            CREATE TABLE IF NOT EXISTS refining_config(
                server TEXT PRIMARY KEY, data TEXT NOT NULL, updated_at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS refining_station_fee_updates(
                server TEXT NOT NULL, city_id TEXT NOT NULL, updated_at REAL NOT NULL,
                PRIMARY KEY(server,city_id));
            CREATE TABLE IF NOT EXISTS positions(mode TEXT NOT NULL, market_key TEXT NOT NULL,
                data TEXT NOT NULL, PRIMARY KEY(mode, market_key));
            CREATE TABLE IF NOT EXISTS observations(market_key TEXT NOT NULL, side TEXT NOT NULL,
                info TEXT NOT NULL, orders TEXT NOT NULL, seen REAL NOT NULL,
                PRIMARY KEY(market_key,side));
            CREATE TABLE IF NOT EXISTS histories(server TEXT NOT NULL, item_id TEXT NOT NULL,
                city_id TEXT NOT NULL, quality INTEGER NOT NULL, duration INTEGER NOT NULL,
                start REAL NOT NULL, finish REAL NOT NULL, amount REAL NOT NULL,
                silver REAL NOT NULL, source TEXT NOT NULL, received REAL NOT NULL,
                PRIMARY KEY(server,item_id,city_id,quality,duration,start,source));
            CREATE TABLE IF NOT EXISTS pending_history(server TEXT NOT NULL, identifier TEXT NOT NULL,
                payload TEXT NOT NULL, received REAL NOT NULL, PRIMARY KEY(server,identifier));
            CREATE TABLE IF NOT EXISTS counters(name TEXT PRIMARY KEY, value REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT,
                at REAL NOT NULL, server TEXT NOT NULL, topic TEXT NOT NULL,
                count INTEGER NOT NULL, payload TEXT);
        """)
        self.mode = "live"
        self.metadata = {"items": {}, "by_index": {}}
        metadata_path = Path(metadata_path or APP_ROOT / "metadata.json")
        if metadata_path.is_file():
            try:
                self.metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                pass
        for mode in ("live", "demo"):
            settings = dict(DEFAULT_SETTINGS)
            if mode == "demo":
                settings.update(bankroll=10000000, free_silver=8000000)
            self.db.execute("INSERT OR IGNORE INTO config VALUES (?,?)", (mode, json.dumps(settings)))
        self.db.commit()
        self._resolve_pending()
        self.trades = TradeLedger(self)
        self.portfolio = PortfolioLedger(self)
        self.started_at = time.time()
        self.public_data = PublicDataFeed(self, ARB_CITIES, ENERGY_ID, SERVERS)
        self.refining_data = RefiningDataFeed(self, REFINING_CITIES, REQUIRED_ITEMS,
                                             REQUIRED_ITEMS, SERVERS)
        self.black_market = BlackMarketFeed(self, SERVERS)

    def close(self):
        with self.lock:
            self.public_data.close()
            self.refining_data.close()
            self.black_market.close()
            self.db.close()

    def _count(self, name, value=1):
        self.db.execute("INSERT INTO counters VALUES (?,?) ON CONFLICT(name) DO UPDATE SET value=value+excluded.value", (name, value))

    def _event(self, server, topic, count, at):
        """Small activity log for the dashboard; raw captures are not duplicated here."""
        self.db.execute("INSERT INTO events(at,server,topic,count) VALUES (?,?,?,?)", (at, server, topic, count))
        self.db.execute("DELETE FROM events WHERE id <= (SELECT COALESCE(MAX(id),0)-5000 FROM events)")

    def settings(self, mode=None):
        with self.lock:
            mode = mode or self.mode
            value = dict(DEFAULT_SETTINGS)
            row = self.db.execute("SELECT data FROM config WHERE mode=?", (mode,)).fetchone()
            if row:
                value.update(json.loads(row["data"]))
            return value

    def set_settings(self, changes):
        with self.lock:
            if isinstance(changes, dict):
                if changes.get("mode") is not None and changes["mode"] != self.mode:
                    raise ValueError("The active mode changed. Reopen settings before saving.")
                changes = {key: value for key, value in changes.items() if key != "mode"}
            value = validate_settings(self.settings(), changes)
            self.db.execute("UPDATE config SET data=? WHERE mode=?", (json.dumps(value), self.mode))
            self.db.commit()
            return value

    def positions(self, mode=None, now=None):
        with self.lock:
            mode = mode or self.mode
            result = {row["market_key"]: json.loads(row["data"]) for row in
                      self.db.execute("SELECT market_key,data FROM positions WHERE mode=?", (mode,))}
            if hasattr(self, "portfolio"):
                for key, position in self.portfolio.positions(mode, now).items():
                    result[key] = {**result.get(key, {}), **position}
            return result

    def set_position(self, changes):
        key = changes.get("key") if isinstance(changes, dict) else None
        if not isinstance(key, str) or len(key) > 500:
            raise ValueError("A market key is required.")
        with self.lock:
            if changes.get("mode") is not None and changes["mode"] != self.mode:
                raise ValueError("The active mode changed. Reload the position before saving.")
            if key not in {m["key"] for m in self.markets()}:
                raise ValueError("This market is not in the active dataset.")
            current = self.positions().get(key, {})
            value = validate_position(current, changes)
            if self.portfolio.is_managed(key):
                for field in ("owned_units", "listed_units", "open_buy_units", "avg_buy_price"):
                    if field in changes and value.get(field) != current.get(field):
                        raise ValueError("This market uses the trade ledger. Log a purchase, fill, order, or stock reconciliation to change its holdings or cost.")
                # Keep the stored stock snapshot owned by the ledger. Only the
                # explicit turnover override belongs to this legacy editor.
                row = self.db.execute("SELECT data FROM positions WHERE mode=? AND market_key=?",
                                      (self.mode, key)).fetchone()
                value = json.loads(row["data"]) if row else {}
                if "own_sales_per_day" in changes:
                    value["own_sales_per_day"] = validate_position(current, changes)["own_sales_per_day"]
            self.db.execute("INSERT INTO positions VALUES (?,?,?) ON CONFLICT(mode,market_key) DO UPDATE SET data=excluded.data",
                            (self.mode, key, json.dumps(value)))
            self.db.commit()
            return value

    def item_name(self, item_id):
        entry = self.metadata.get("items", {}).get(item_id, {})
        return entry.get("name") or item_id

    def _canonical_item(self, item_id, enchantment):
        """Only append enchantment when the exact identifier exists in metadata."""
        candidate = f"{item_id}@{enchantment}"
        if enchantment and "@" not in item_id and candidate in self.metadata.get("items", {}):
            return candidate
        return item_id

    def capture_server(self, server):
        """The launcher sends captures to /current/; file them under the selected game server."""
        if server == "current":
            return self.arb_settings()["server"]
        if server not in SERVERS:
            raise ValueError("Server must be current, west, east, or europe.")
        return server

    def ingest(self, server, topic, payload, now=None):
        server = self.capture_server(server)
        if not isinstance(payload, dict):
            raise ValueError("The client payload must be a JSON object.")
        now = time.time() if now is None else now
        with self.lock:
            if topic == "marketorders.ingest":
                count, ignored = self._orders(server, payload, now)
                self._count("orders_received", count)
                self._count("ignored_received", ignored)
                self._count("order_messages")
                self.db.execute("INSERT INTO counters VALUES ('last_order_ingest',?) ON CONFLICT(name) DO UPDATE SET value=excluded.value", (now,))
            elif topic == "markethistories.ingest":
                count = self._captured_history(server, payload, now)
                self._count("history_received", count)
                self._count("history_messages")
                self.db.execute("INSERT INTO counters VALUES ('last_history_ingest',?) ON CONFLICT(name) DO UPDATE SET value=excluded.value", (now,))
            else:
                count = 0
                self._count("ignored_received")
            self.db.execute("INSERT INTO counters VALUES ('last_ingest',?) ON CONFLICT(name) DO UPDATE SET value=excluded.value", (now,))
            self._event(server, topic, count, now)
            self.db.commit()
        if topic == "marketorders.ingest" and count and any(
                isinstance(o, dict) and location_id(o.get("LocationId")) == "3003" for o in payload["Orders"]):
            # Black Market orders just arrived: fetch city prices for valuable ones without waiting.
            self.black_market.captured(server, now)
        return count

    def ingest_private(self, server, topic, payload, now=None):
        server = self.capture_server(server)
        # The AODP private destination also receives its public topics. They
        # must not increment public counters or refresh captured market prices
        # a second time. Unknown private data is deliberately not persisted.
        if topic != "marketnotifications":
            return {"ok": True, "ignored": True, "count": 0}
        return self.trades.ingest(server, payload, now)

    def _orders(self, server, payload, now):
        orders = payload.get("Orders")
        if not isinstance(orders, list) or len(orders) > MAX_ORDERS:
            raise ValueError("Orders must be an array containing at most 20,000 observations.")
        groups = {}
        ignored = 0
        for raw in orders:
            try:
                if not isinstance(raw, dict):
                    raise ValueError("Bad order.")
                side = {"offer": "ask", "request": "bid"}.get(str(raw.get("AuctionType", "")).lower())
                if side is None:
                    raise ValueError("Unrecognized order side.")
                city_id = location_id(raw.get("LocationId"))
                item_id = str(raw.get("ItemTypeId", "")).strip()
                if not city_id or not item_id or len(item_id) > 200 or len(city_id) > 120 or "|" in item_id or "|" in city_id:
                    raise ValueError("Invalid market identifiers.")
                if city_id not in CITIES:
                    raise ValueError("Unsupported location: special-market fees are not modeled.")
                if city_id == "3003" and side != "bid":
                    raise ValueError("The Black Market only accepts buy orders.")
                quality = integer(raw.get("QualityLevel", 1), "quality", 1, 5)
                enchantment = integer(raw.get("EnchantmentLevel", enchantment_from_id(item_id)), "enchantment", 0, 10)
                item_id = self._canonical_item(item_id, enchantment)
                price_raw = integer(raw.get("UnitPriceSilver"), "price", 1, 10**17)
                price = price_raw / PRICE_SCALE
                amount = integer(raw.get("Amount"), "amount", 1)
                expires = raw.get("Expires")
                if expires:
                    expires = timestamp(expires)
                    if expires <= now:
                        raise ValueError("Expired observation.")
                key = market_key(server, city_id, item_id, quality, enchantment)
                info = {"key": key, "server": server, "city": CITIES.get(city_id, city_id), "city_id": city_id,
                        "item_id": item_id, "item_name": self.item_name(item_id), "quality": quality,
                        "enchantment": enchantment}
                group = groups.setdefault((key, side), {"info": info, "orders": {}})
                order_id = str(raw.get("Id", ""))
                if not order_id:
                    # No invented global identity: exact duplicates within this one batch only.
                    order_id = hashlib.sha256(json.dumps(raw, sort_keys=True).encode()).hexdigest()
                group["orders"][order_id] = {"id": order_id, "price": price, "amount": amount, "expires": expires}
            except (ValueError, TypeError, OverflowError):
                ignored += 1
        count = 0
        for (key, side), group in groups.items():
            # Replace the observed slice for this side. Older, unseen orders are
            # never promoted to fresh and a missing order is never called a fill.
            observed = list(group["orders"].values())
            count += len(observed)
            self.db.execute("""INSERT INTO observations VALUES (?,?,?,?,?)
                ON CONFLICT(market_key,side) DO UPDATE SET info=excluded.info,
                orders=excluded.orders,seen=excluded.seen""",
                (key, side, json.dumps(group["info"]), json.dumps(observed), now))
        return count, ignored

    def _captured_history(self, server, payload, now, allow_pending=True):
        index = str(integer(payload.get("AlbionId"), "AlbionId", 0, 10**9))
        city_id = location_id(payload.get("LocationId"))
        quality = integer(payload.get("QualityLevel", 1), "quality", 1, 5)
        scale = integer(payload.get("Timescale", 0), "Timescale", 0, 2)
        rows = payload.get("MarketHistories")
        if not city_id or not isinstance(rows, list) or len(rows) > 10000:
            raise ValueError("Invalid market history payload.")
        item_id = self.metadata.get("by_index", {}).get(index)
        if not item_id:
            if allow_pending:
                identifier = "|".join((index, city_id, str(quality), str(scale)))
                self.db.execute("INSERT INTO pending_history VALUES (?,?,?,?) ON CONFLICT(server,identifier) DO UPDATE SET payload=excluded.payload,received=excluded.received",
                                (server, identifier, json.dumps(payload), now))
            return 0
        # Match the AODP ingestion service: scale 0 is hourly; every other
        # captured scale is six-hourly. Public API daily rows are separate.
        duration = 3600 if scale == 0 else 21600
        count = 0
        for row in rows:
            try:
                ticks = int(row["Timestamp"])
                finish = (ticks - TICKS_EPOCH) / 10000000
                if finish > now or finish <= 0:
                    continue
                amount = integer(row["ItemAmount"], "ItemAmount", 0)
                # This endpoint receives RAW client uploads. The AODP deduper
                # divides both raw UnitPriceSilver and raw SilverAmount by
                # 10,000 before its API processors see them.
                silver = finite_number(row["SilverAmount"], "SilverAmount", 0, 1e20) / PRICE_SCALE
                self._save_history(server, item_id, city_id, quality, duration,
                                   finish - duration, finish, amount, silver, "local capture", now)
                count += 1
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
        return count

    def _save_history(self, server, item_id, city_id, quality, duration, start, finish, amount, silver, source, now):
        self.db.execute("""INSERT INTO histories VALUES (?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(server,item_id,city_id,quality,duration,start,source) DO UPDATE SET
            finish=excluded.finish,amount=excluded.amount,silver=excluded.silver,received=excluded.received""",
            (server, item_id, city_id, quality, duration, start, finish, amount, silver, source, now))

    def _resolve_pending(self):
        with self.lock:
            for row in self.db.execute("SELECT * FROM pending_history").fetchall():
                payload = json.loads(row["payload"])
                if str(payload.get("AlbionId")) in self.metadata.get("by_index", {}):
                    self._captured_history(row["server"], payload, row["received"], False)
                    self.db.execute("DELETE FROM pending_history WHERE server=? AND identifier=?", (row["server"], row["identifier"]))
            self.db.commit()

    def add_api_history(self, market, response, now=None, *, min_start=None, max_finish=None):
        now = time.time() if now is None else now
        if not isinstance(response, list):
            raise ValueError("The history API returned an unexpected response.")
        count = 0
        with self.lock:
            for section in response:
                if not isinstance(section, dict):
                    continue
                if section.get("item_id") != market["item_id"]:
                    continue
                location = str(section.get("location", ""))
                if location not in (market["city_id"], market["city"]):
                    continue
                try:
                    if integer(section.get("quality"), "quality", 1, 5) != market["quality"]:
                        continue
                except ValueError:
                    continue
                data = section.get("data", [])
                if not isinstance(data, list):
                    continue
                for row in data:
                    try:
                        start = timestamp(row["timestamp"])
                        finish = start + 86400
                        if (finish > now or start <= 0
                                or (min_start is not None and start < min_start)
                                or (max_finish is not None and finish > max_finish)):
                            continue
                        amount = integer(row["item_count"], "item_count", 0)
                        avg = finite_number(row["avg_price"], "avg_price", 0, 1e15)
                        self._save_history(market["server"], market["item_id"], market["city_id"], market["quality"],
                                           86400, start, finish, amount, amount * avg, "community API", now)
                        count += 1
                    except (KeyError, TypeError, ValueError, OverflowError):
                        continue
            self._event(market["server"], "history.api", count, now)
            self.db.commit()
        return count

    def _history_summary(self, market, now):
        rows = self.db.execute("""SELECT * FROM histories WHERE server=? AND item_id=?
            AND city_id=? AND quality=? AND finish<=? AND finish>? ORDER BY start""",
            (market["server"], market["item_id"], market["city_id"], market["quality"], now, now - 8 * 86400)).fetchall()
        groups = {}
        for row in rows:
            if row["start"] < now - 8 * 86400:
                continue
            groups.setdefault((row["source"], row["duration"]), []).append(row)
        candidates = []
        for (source, duration), bucket in groups.items():
            start, finish = min(r["start"] for r in bucket), max(r["finish"] for r in bucket)
            # Missing time bins inside the covered span contribute zero, never
            # extrapolate one busy hour into an entire day's market.
            span = finish - start
            if span < 86400 - 1:
                continue
            amount = sum(r["amount"] for r in bucket)
            silver = sum(r["silver"] for r in bucket)
            candidates.append({"daily_volume": amount * 86400 / span,
                "history_seen": finish, "history_price": silver / amount if amount else None,
                "history_source": source, "history_span_days": span / 86400,
                "history_bucket_seconds": duration})
        if not candidates:
            return {"daily_volume": None, "history_seen": None, "history_price": None,
                    "history_source": None, "history_span_days": None}
        # Prefer recent evidence. For equally recent evidence, keep the longer
        # history window; do not sum overlapping hourly/daily histories.
        return max(candidates, key=lambda h: (h["history_seen"], h["history_span_days"]))

    def markets(self, mode=None, now=None):
        now = time.time() if now is None else now
        with self.lock:
            mode = mode or self.mode
            if mode == "demo":
                return demo_markets(now)
            groups = {}
            for row in self.db.execute("SELECT * FROM observations"):
                market = groups.setdefault(row["market_key"], json.loads(row["info"]))
                side = row["side"]
                observations = [o for o in json.loads(row["orders"])
                                if not o.get("expires") or o["expires"] > now]
                market[side + "_seen"] = row["seen"]
                market[side + "_depth"] = sum(o["amount"] for o in observations)
                prices = [o["price"] for o in observations]
                market[side] = (max(prices) if side == "bid" else min(prices)) if prices else None
                # Total observed depth can include many price levels. A route
                # must never size all those units at the single best price.
                market[side + "_best_depth"] = sum(o["amount"] for o in observations
                    if o["price"] == market[side])
                market[side + "_orders"] = observations
            for market in groups.values():
                for side in ("bid", "ask"):
                    market.setdefault(side, None)
                    market.setdefault(side + "_seen", None)
                    market.setdefault(side + "_depth", 0)
                    market.setdefault(side + "_best_depth", 0)
                    market.setdefault(side + "_orders", [])
                market.update(self._history_summary(market, now))
            return list(groups.values())

    def state(self, now=None):
        now = time.time() if now is None else now
        with self.lock:
            mode = self.mode
            settings = self.settings(mode)
            markets = self.markets(mode, now)
            positions = self.positions(mode, now)
            portfolio = self.portfolio.page(now)
            orders_by_key = {}
            for order in portfolio["orders"]:
                if order.get("status") == "open":
                    orders_by_key.setdefault(order["key"], []).append(order)
            for market in markets:
                market["open_orders"] = orders_by_key.get(market["key"], [])
            stats = dict(self.db.execute("SELECT name,value FROM counters").fetchall())
            for key in ("orders_received", "history_received", "ignored_received"):
                stats[key] = int(stats.get(key, 0))
            stats.setdefault("last_ingest", None)
            stats["market_count"] = len(markets)
            stats["unmapped_histories"] = self.db.execute("SELECT COUNT(*) FROM pending_history").fetchone()[0]
            events = [{"at": r["at"], "topic": r["topic"], "count": r["count"], "server": r["server"]}
                      for r in self.db.execute("SELECT * FROM events ORDER BY id DESC LIMIT 20")]
        rows = recommend(markets, positions, settings, now)
        return {"mode": mode, "settings": settings, "stats": stats, "rows": rows,
                "recent_events": events, "server_time": now,
                "portfolio_summary": portfolio["summary"]}

    def diagnostics(self, now=None):
        """Report actual accepted live uploads; demo observations never count."""
        now = time.time() if now is None else now
        with self.lock:
            counters = dict(self.db.execute("SELECT name,value FROM counters").fetchall())
            private = self.db.execute("""SELECT COALESCE(SUM(seen_count),0) AS messages,
                COALESCE(SUM(duplicate_count),0) AS duplicates,
                COALESCE(SUM(CASE WHEN notification_type='SalesNotification' THEN 1 ELSE 0 END),0) AS sales,
                COALESCE(SUM(CASE WHEN notification_type='ExpiryNotification' THEN 1 ELSE 0 END),0) AS expiries
                FROM private_trades""").fetchone()
            last_private = self.db.execute("SELECT value FROM private_trade_meta WHERE name='last_private_ingest'").fetchone()
            conflicts = sum(bool(json.loads(row["data"]).get("conflict"))
                            for row in self.db.execute("SELECT data FROM private_trades"))
            public_times = [counters[name] for name in ("last_order_ingest", "last_history_ingest") if counters.get(name)]
            return {"mode": self.mode, "server_time": now, "started_at": self.started_at,
                    "capture_mode": "live",
                    "public": {"last_ingest": max(public_times) if public_times else None,
                               "last_order_ingest": counters.get("last_order_ingest"),
                               "last_history_ingest": counters.get("last_history_ingest"),
                               "order_messages": int(counters.get("order_messages", 0)),
                               "history_messages": int(counters.get("history_messages", 0)),
                               "order_observations": int(counters.get("orders_received", 0)),
                               "history_observations": int(counters.get("history_received", 0)),
                               "ignored_observations": int(counters.get("ignored_received", 0)),
                               "markets": len(self.markets("live", now))},
                    "private": {"last_ingest": last_private[0] if last_private else None,
                                "messages": private["messages"], "sales_count": private["sales"],
                                "expiry_count": private["expiries"], "duplicate_count": private["duplicates"],
                                "conflict_count": conflicts},
                    "notes": ["These counters track live client uploads, including while Demo is selected.",
                              "Start a check, then open both market sides and the history chart in Albion.",
                              "To check private capture, open your mail list and read a completed sell-order mail.",
                              "A message arrival verifies delivery, not a complete order book or exact fill time.",
                              "Purchases and open orders require explicit ledger entries; public observations are never fills."]}

    def export(self):
        with self.lock:
            return {"format_version": 1, "exported_at": dt.datetime.now(UTC).isoformat(),
                    "mode": self.mode, "settings": self.settings(), "positions": self.positions(),
                    "markets": self.markets(), "observation_note": "Observed listing slices, not a complete order book or verified fills."}

    def fetch_history(self, key, *, energy=False, history_days=None):
        with self.lock:
            if self.mode == "demo" and not energy:
                return {"ok": True, "count": 0, "message": "Demo history is synthetic; no network request was made."}
            market = next((m for m in self.markets("live") if m["key"] == key), None)
            if market is None and energy:
                market = self._energy_market(key)
        if market is None:
            raise ValueError("Unknown market key.")
        days = integer(history_days if history_days is not None else (28 if energy else 8),
                       "history_days", 1, 365)
        now = time.time()
        end_at = math.floor(now / 86400) * 86400
        start_at = end_at - days * 86400
        start = dt.datetime.fromtimestamp(start_at, UTC).strftime("%Y-%m-%d")
        end = dt.datetime.fromtimestamp(end_at, UTC).strftime("%Y-%m-%d")
        # The service defaults end_date to start+30 days. Always specify both
        # boundaries, including for lookbacks longer than a month.
        params = urlencode({"locations": market["city_id"], "qualities": market["quality"],
                            "time-scale": 24, "date": start, "end_date": end})
        url = SERVERS[market["server"]] + "/api/v2/stats/history/" + quote(market["item_id"], safe="") + ".json?" + params
        self.public_data.check_backoff(market["server"])
        try:
            result = fetch_json(url, opener=urlopen)
        except PublicAPIError as error:
            self.public_data.record_failure(market["server"], error, history=True)
            raise
        count = self.add_api_history(market, result, min_start=start_at, max_finish=end_at)
        self.public_data.record_history_success(market["server"])
        return {"ok": True, "count": count,
                "message": f"Loaded {count} past daily history buckets; community coverage may be partial." if count else "No matching past daily history was available."}

    @contextmanager
    def _energy_live(self):
        """New app is live-only; legacy demo sessions cannot redirect writes."""
        with self.lock:
            previous = self.mode
            self.mode = "live"
            try:
                yield
            finally:
                self.mode = previous

    def arb_settings(self):
        with self.lock:
            config = dict(DEFAULT_ARB_SETTINGS)
            row = self.db.execute("SELECT data FROM energy_config WHERE id=1").fetchone()
            if row:
                config.update(json.loads(row["data"]))
            return {**self.settings("live"), **config}

    def set_arb_settings(self, changes):
        if not isinstance(changes, dict):
            raise ValueError("Settings must be a JSON object.")
        with self.lock:
            current = self.arb_settings()
            specific = {k: v for k, v in changes.items() if k in DEFAULT_ARB_SETTINGS}
            shared = {k: v for k, v in changes.items() if k not in DEFAULT_ARB_SETTINGS}
            new_shared = validate_settings(self.settings("live"), shared)
            new_specific = validate_arb_settings(current, specific)
            new_specific = {k: new_specific[k] for k in DEFAULT_ARB_SETTINGS}
            with self.db:
                self.db.execute("UPDATE config SET data=? WHERE mode='live'", (json.dumps(new_shared),))
                self.db.execute("INSERT INTO energy_config VALUES (1,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data",
                                (json.dumps(new_specific),))
            return {**new_shared, **new_specific}

    def _energy_market(self, key, *, selected=True):
        if not isinstance(key, str):
            raise ValueError("Choose a city for Siphoned Energy.")
        parts = key.split("|")
        if len(parts) != 5:
            raise ValueError("Invalid Energy market.")
        server, city_id, item, quality, enchantment = parts
        if (server not in SERVERS or city_id not in ARB_CITIES or item != ENERGY_ID
                or quality != "1" or enchantment != "0"):
            raise ValueError("Choose normal Siphoned Energy in one of the supported cities.")
        if selected and server != self.arb_settings()["server"]:
            raise ValueError("The selected game server changed. Refresh before saving this action.")
        return {"key": key, "server": server, "city_id": city_id, "city": ARB_CITIES[city_id],
                "item_id": ENERGY_ID, "item_name": "Siphoned Energy", "quality": 1, "enchantment": 0}

    @staticmethod
    def _energy_key_matches(key, server):
        parts = key.split("|") if isinstance(key, str) else []
        return len(parts) == 5 and parts[0] == server and parts[2] == ENERGY_ID

    def _energy_portfolio(self, server, now):
        page = self.portfolio.page(now)
        result = dict(page)
        for field in ("markets", "orders", "executions", "fees", "transfers"):
            result[field] = [row for row in page.get(field, [])
                             if self._energy_key_matches(row.get("key", row.get("source_key")), server)]
        fields = ("owned_units", "reserved_silver", "inventory_cost_known", "unknown_cost_units",
                  "gross_sales", "tax_paid", "fees_paid", "realized_margin_known",
                  "pnl_after_recorded_fees_known", "unmatched_sale_units", "estimated_fee_count",
                  "estimated_tax_count", "timestamped_sale_units", "unknown_time_sale_units")
        summary = {field: sum(row.get(field, 0) or 0 for row in result["markets"]) for field in fields}
        summary.update(managed_markets=len(result["markets"]),
                       open_orders=sum(row["status"] == "open" for row in result["orders"]),
                       realized_pnl=None if summary["unmatched_sale_units"] else summary["pnl_after_recorded_fees_known"],
                       pnl_is_estimated=bool(summary["estimated_fee_count"] or summary["estimated_tax_count"]))
        result["summary"] = summary
        return result

    def _energy_mails(self, server):
        rows = [self.trades._record(row) for row in self.db.execute(
            "SELECT * FROM private_trades WHERE server=? ORDER BY id DESC", (server,))]
        rows = [row for row in rows if row.get("item_id") == ENERGY_ID]
        return {"rows": rows, "total": len(rows),
                "pending": sum(row.get("status") == "pending" for row in rows)}

    def _refining_server(self, requested=None):
        current = self.arb_settings()["server"]
        if requested is None:
            return current
        if not isinstance(requested, str) or requested not in SERVERS:
            raise ValueError("Choose Americas, Europe, or Asia for refining.")
        if requested != current:
            raise ValueError("The selected game server changed. Refresh before editing the refining plan.")
        return requested

    def refining_settings(self, server):
        """Read the per-server profile; initial cash comes from the known wallet."""
        if server not in SERVERS:
            raise ValueError("Choose a valid game server.")
        with self.lock:
            row = self.db.execute("SELECT data FROM refining_config WHERE server=?", (server,)).fetchone()
            if row:
                return validate_refining_settings({}, json.loads(row["data"]))
            shared = self.arb_settings()
            return validate_refining_settings({}, {"cash_budget": spendable_cash(shared),
                                                   "tax_rate": shared["tax_rate"]})

    def _refining_request(self, body, *, settings_required=False):
        if not isinstance(body, dict) or "server" not in body:
            raise ValueError("Send a refining request with the selected game server.")
        server = self._refining_server(body["server"])
        if settings_required and not isinstance(body.get("settings"), dict):
            raise ValueError("Refining settings must be a JSON object.")
        return server

    def refining_state(self, server=None, now=None, *, settings_override=None, refresh=False):
        now = time.time() if now is None else now
        with self.lock:
            server = self._refining_server(server)
            settings = (self.refining_settings(server) if settings_override is None
                        else validate_refining_settings({}, settings_override))
            local_markets = self.markets("live", now)
            fee_updates = {row["city_id"]: row["updated_at"] for row in self.db.execute(
                "SELECT city_id,updated_at FROM refining_station_fee_updates WHERE server=?", (server,))}
            profile_saved = self.db.execute("SELECT 1 FROM refining_config WHERE server=?", (server,)).fetchone() is not None
        if refresh:
            self.refining_data.trigger(server, settings["history_days"], now=now)
        markets = self.refining_data.markets(server, local_markets, settings["history_days"], now)
        if settings["daily_bonus_mode"] == "auto":
            daily_bonus = self.refining_data.daily_bonus(server, now)
        else:
            expiry = settings["daily_bonus_expires_at"]
            expired = settings["daily_bonus"] > 0 and (expiry is None or expiry <= now)
            daily_bonus = {"value": 0 if expired else settings["daily_bonus"],
                           "start": None, "end": expiry, "status": "expired" if expired else "manual",
                           "source": "manual", "confirmed_at": None, "fetched_at": None,
                           "error": "The manual daily bonus has expired; 0% is used." if expired else None}
        effective_settings = {**settings, "daily_bonus": daily_bonus["value"]}
        result = build_refining(markets, effective_settings, now)
        result.setdefault("metadata", {})["station_fee_updated_at"] = fee_updates
        result["metadata"]["profile_saved"] = profile_saved
        result["metadata"]["daily_bonus"] = daily_bonus
        if daily_bonus["status"] in ("unknown", "expired"):
            result["summary"]["notes"].append(
                "The daily leather bonus is not currently confirmed; calculations use 0%. Check the city bonus panel.")
        result.update(server=server, server_time=now, settings=settings,
                      app_version=__version__, feed=self.refining_data.status(server, now))
        return result

    def refining_preview(self, body, now=None):
        with self.lock:
            server = self._refining_request(body, settings_required=True)
            settings = validate_refining_settings(self.refining_settings(server), body["settings"])
        # Preview uses only cached observations and cannot save or place orders.
        return self.refining_state(server, now, settings_override=settings)

    def set_refining_settings(self, body, now=None):
        now = time.time() if now is None else now
        with self.lock:
            server = self._refining_request(body, settings_required=True)
            current = self.refining_settings(server)
            settings = validate_refining_settings(current, body["settings"])
            with self.db:
                self.db.execute("INSERT INTO refining_config VALUES (?,?,?) ON CONFLICT(server) "
                                "DO UPDATE SET data=excluded.data,updated_at=excluded.updated_at",
                                (server, json.dumps(settings, allow_nan=False), now))
                for city_id, fee in settings["station_fees"].items():
                    if fee != current["station_fees"].get(city_id):
                        if fee is None:
                            self.db.execute("DELETE FROM refining_station_fee_updates WHERE server=? AND city_id=?",
                                            (server, city_id))
                        else:
                            self.db.execute("INSERT INTO refining_station_fee_updates VALUES (?,?,?) "
                                            "ON CONFLICT(server,city_id) DO UPDATE SET updated_at=excluded.updated_at",
                                            (server, city_id, now))
        return self.refining_state(server, now)

    def refining_refresh(self, body, now=None):
        with self.lock:
            server = self._refining_request(body)
            saved = self.refining_settings(server)
            days = validate_refining_settings(saved, {"history_days": body.get("history_days", saved["history_days"])})["history_days"]
        refreshed = self.refining_data.trigger(server, days, force=True, now=now)
        result = self.refining_state(server, now)
        result["refresh_started"] = refreshed["started"]
        result["requested_history_days"] = days
        return result

    def refining_export(self, server=None, now=None):
        now = time.time() if now is None else now
        with self.lock:
            server = self._refining_server(server)
            return {"format_version": 1, "calculator": "hide_to_leather", "server": server,
                    "exported_at": dt.datetime.fromtimestamp(now, UTC).isoformat(),
                    "settings": self.refining_settings(server),
                    "station_fee_updates": [dict(row) for row in self.db.execute(
                        "SELECT city_id,updated_at FROM refining_station_fee_updates WHERE server=?", (server,))],
                    "public_data": self.refining_data.export(server)}

    def arb_quote_settings(self, server, city_id):
        """Read a city profile without creating rows or changing global settings."""
        with self.lock:
            row = self.db.execute("SELECT data FROM energy_quote_settings WHERE server=? AND city_id=?",
                                  (server, city_id)).fetchone()
            return validate_quote_settings({}, json.loads(row["data"]) if row else {})

    def arb_history_days(self, server):
        """The automatic history batch covers every saved city lookback."""
        with self.lock:
            days = DEFAULT_QUOTE_SETTINGS["history_days"]
            for row in self.db.execute("SELECT data FROM energy_quote_settings WHERE server=?", (server,)):
                profile = validate_quote_settings({}, json.loads(row["data"]))
                days = max(days, profile["history_days"])
            return days

    def _quote_history(self, market, now, history_days):
        end = math.floor(now / 86400) * 86400
        start = end - history_days * 86400
        rows = self.db.execute("""SELECT * FROM histories WHERE server=? AND item_id=?
            AND city_id=? AND quality=? AND start>=? AND finish<=? ORDER BY start""",
            (market["server"], market["item_id"], market["city_id"], market["quality"], start, end)).fetchall()
        return summarize_quote_history([dict(row) for row in rows], now, history_days)

    def _quote_request(self, body):
        if not isinstance(body, dict):
            raise ValueError("Choose a city and quote settings.")
        server = body.get("server", self.arb_settings()["server"])
        city_id = body.get("city_id")
        if not isinstance(city_id, str) or city_id not in ARB_CITIES:
            raise ValueError("Choose a supported city for the quote planner.")
        if not isinstance(server, str) or server not in SERVERS:
            raise ValueError("Choose Americas, Europe, or Asia.")
        return self._energy_market(market_key(server, city_id, ENERGY_ID, 1, 0))

    def arb_quote_preview(self, body, now=None):
        with self._energy_live():
            market = self._quote_request(body)
            profile = validate_quote_settings(
                self.arb_quote_settings(market["server"], market["city_id"]), body.get("settings", {}))
            state = self.arb_state(now, quote_overrides={market["city_id"]: profile})
            planner = next(row for row in state["quote_planners"] if row["city_id"] == market["city_id"])
            return {"planner": planner}

    def set_arb_quote_settings(self, body, now=None):
        with self._energy_live():
            market = self._quote_request(body)
            profile = validate_quote_settings(
                self.arb_quote_settings(market["server"], market["city_id"]), body.get("settings", {}))
            with self.db:
                self.db.execute("""INSERT INTO energy_quote_settings VALUES (?,?,?)
                    ON CONFLICT(server,city_id) DO UPDATE SET data=excluded.data""",
                    (market["server"], market["city_id"], json.dumps(profile)))
            return self.arb_state(now)

    def arb_quote_history(self, body):
        with self.lock:
            market = self._quote_request(body)
            days = integer(body.get("history_days", DEFAULT_QUOTE_SETTINGS["history_days"]),
                           "history_days", 1, 365)
        # Downloads run outside the store lock: price captures and reads can
        # continue while the selected city's history is being fetched.
        result = self.fetch_history(market["key"], energy=True, history_days=days)
        with self.lock:
            now = time.time()
            result["history"] = self._quote_history(market, now, days)
            result["state"] = self.arb_state(now)
        return result

    def capture_status(self, now=None):
        """How recently the Data Client delivered anything (market, history or sale mail)."""
        now = time.time() if now is None else now
        with self.lock:
            counters = dict(self.db.execute("SELECT name,value FROM counters").fetchall())
            last_private = self.db.execute("SELECT value FROM private_trade_meta WHERE name='last_private_ingest'").fetchone()
            private_count = self.db.execute("SELECT COALESCE(SUM(seen_count),0) FROM private_trades").fetchone()[0]
        # "Live" means the Data Client delivered anything recently (any market, history or
        # sale mail), not only Energy: a Black Market scan is live game data too.
        captures = [as_number(counters.get("last_order_ingest")), as_number(counters.get("last_history_ingest")),
                    as_number(last_private[0]) if last_private else None]
        last_capture = max((t for t in captures if t is not None), default=None)
        age = now - last_capture if last_capture is not None else None
        status = ("waiting" if age is None else "receiving" if 0 <= age <= LIVE_CAPTURE_SECONDS else "idle")
        return {"status": status, "last_capture": last_capture,
                "last_public": counters.get("last_ingest"),
                "last_private": last_private[0] if last_private else None,
                "order_messages": int(counters.get("order_messages", 0)),
                "private_messages": int(private_count),
                "server_time": now}

    def arb_state(self, now=None, *, quote_overrides=None):
        now = time.time() if now is None else now
        with self._energy_live():
            settings = self.arb_settings()
            server = settings["server"]
            raw = {market["key"]: market for market in self.markets("live", now)
                   if market["server"] == server and market["item_id"] == ENERGY_ID}
            public_quotes = self.public_data.quotes(server)
            positions = self.positions("live", now)
            portfolio = self._energy_portfolio(server, now)
            orders = {}
            for order in portfolio["orders"]:
                if order["status"] == "open":
                    orders.setdefault(order["key"], []).append(order)
            markets = []
            for city_id in ARB_CITIES:
                key = market_key(server, city_id, ENERGY_ID, 1, 0)
                market = {**self._energy_market(key), **raw.get(key, {})}
                for side in ("bid", "ask"):
                    market.setdefault(side, None)
                    market.setdefault(side + "_seen", None)
                    market.setdefault(side + "_best_depth", 0)
                    market.setdefault(side + "_orders", [])
                market = merge_prices(market, public_quotes, now)
                market.update(self._history_summary(market, now))
                profile = (quote_overrides or {}).get(city_id) or self.arb_quote_settings(server, city_id)
                market["quote_settings"] = profile
                market["quote_history"] = self._quote_history(market, now, profile["history_days"])
                market["open_orders"] = orders.get(key, [])
                markets.append(market)
            result = build_arbitrage(markets, positions, settings, now)
            # `raw` holds only Energy markets, so the Energy capture time stays here.
            energy_times = [market.get(side + "_seen") for market in raw.values() for side in ("bid", "ask")
                            if market.get("city_id") in ARB_CITIES and market.get("quality") == 1
                            and market.get("enchantment") == 0
                            if market.get(side + "_seen") is not None]
            last_energy = max(energy_times) if energy_times else None
            result.update(mode="live", app_version=__version__, item_id=ENERGY_ID, server_time=now,
                          settings=settings, portfolio=portfolio, mails=self._energy_mails(server),
                          public_data=self.public_data.status(server, now),
                          connection={**self.capture_status(now), "last_energy": last_energy})
            return result

    def arb_position(self, body):
        if not isinstance(body, dict):
            raise ValueError("Inventory must be a JSON object.")
        with self._energy_live():
            market = self._energy_market(body.get("key"))
            key = market["key"]
            current = self.positions("live").get(key, {})
            value = validate_position(current, body)
            if self.portfolio.is_managed(key, "live"):
                for field in ("owned_units", "listed_units", "open_buy_units", "avg_buy_price"):
                    if field in body and value.get(field) != current.get(field):
                        raise ValueError("Record a purchase, sale, fill or transfer to change tracked Energy.")
                row = self.db.execute("SELECT data FROM positions WHERE mode='live' AND market_key=?", (key,)).fetchone()
                value = json.loads(row[0]) if row else {}
                if "own_sales_per_day" in body:
                    value["own_sales_per_day"] = validate_position(current, body)["own_sales_per_day"]
            self.db.execute("INSERT INTO positions VALUES ('live',?,?) ON CONFLICT(mode,market_key) DO UPDATE SET data=excluded.data",
                            (key, json.dumps(value)))
            self.db.commit()
            return {"ok": True}

    def arb_action(self, body):
        if not isinstance(body, dict):
            raise ValueError("An activity record is required.")
        with self._energy_live():
            self._energy_market(body.get("key"))
            if body.get("action") == "transfer":
                self._energy_market(body.get("destination_key"))
            return self.portfolio.action({**body, "mode": "live"})

    def arb_mail_review(self, body):
        if not isinstance(body, dict):
            raise ValueError("Choose a captured sale to review.")
        with self._energy_live():
            record_id = integer(body.get("id"), "sale mail", 1, 2**63 - 1)
            record = self.db.execute("SELECT * FROM private_trades WHERE id=?", (record_id,)).fetchone()
            if record is None:
                raise ValueError("Unknown sale mail.")
            record = self.trades._record(record)
            if record.get("item_id") != ENERGY_ID or record.get("server") != self.arb_settings()["server"]:
                raise ValueError("Select a Siphoned Energy sale on the current server.")
            if body.get("market_key") is not None:
                self._energy_market(body["market_key"])
            return self.trades.review({**body, "mode": "live"})

    def arb_history(self, body):
        if not isinstance(body, dict):
            raise ValueError("Choose an Energy city.")
        with self.lock:
            market = self._energy_market(body.get("key"))
        return self.fetch_history(market["key"], energy=True)

    def arb_public_refresh(self, body):
        if not isinstance(body, dict):
            raise ValueError("Choose a game server for public prices.")
        with self.lock:
            server = body.get("server", self.arb_settings()["server"])
            if server != self.arb_settings()["server"]:
                raise ValueError("The selected game server changed. Refresh before requesting prices.")
        return self.public_data.refresh(server)

    def arb_export(self):
        with self._energy_live():
            now = time.time()
            state = self.arb_state(now)
            server = state["settings"]["server"]
            portfolio = self.portfolio.export()
            for field in ("markets", "orders", "executions", "fees", "transfers", "audit", "lots"):
                portfolio[field] = [row for row in portfolio.get(field, [])
                    if self._energy_key_matches(row.get("key", row.get("market_key", row.get("source_key"))), server)]
            portfolio["summary"] = state["portfolio"]["summary"]
            mails = dict(state["mails"])
            mail_ids = {row["id"] for row in mails["rows"]}
            mails["audit"] = [row for row in self.trades.export().get("audit", [])
                              if row["trade_id"] in mail_ids]
            observations = []
            for row in self.db.execute("SELECT * FROM observations ORDER BY market_key,side"):
                if self._energy_key_matches(row["market_key"], server):
                    observation = dict(row)
                    observation["info"] = json.loads(observation["info"])
                    observation["orders"] = json.loads(observation["orders"])
                    observations.append(observation)
            histories = [dict(row) for row in self.db.execute(
                "SELECT * FROM histories WHERE server=? AND item_id=? ORDER BY city_id,start",
                (server, ENERGY_ID))]
            return {"format_version": 4, "item_id": ENERGY_ID,
                    "exported_at": dt.datetime.now(UTC).isoformat(), "settings": state["settings"],
                    "positions": {k: v for k, v in self.positions("live", now).items() if self._energy_key_matches(k, server)},
                    "markets": state["cities"], "observations": observations,
                    "histories": histories, "portfolio": portfolio, "mails": mails,
                    "quote_settings": {city_id: self.arb_quote_settings(server, city_id) for city_id in ARB_CITIES},
                    "public_data": state["public_data"],
                    "public_quotes": list(self.public_data.quotes(server).values())}


def demo_markets(now):
    samples = [
        ("T4_BAG", "Adept's Bag", "3008", 50000, 64000, 1000, 58000),
        ("T5_HEAD_CLOTH_SET1", "Expert's Scholar Cowl", "4002", 18500, 25000, 700, 22000),
        ("T6_2H_BOW", "Master's Bow", "1002", 120000, 124000, 180, 122000),
    ]
    result = []
    for item_id, name, city_id, bid, ask, volume, avg in samples:
        result.append({"key": market_key("west", city_id, item_id, 1, 0), "server": "west",
            "city": CITIES[city_id], "city_id": city_id, "item_id": item_id,
            "item_name": name, "quality": 1, "enchantment": 0,
            "bid": bid, "ask": ask, "bid_seen": now - 5, "ask_seen": now - 3,
            "bid_depth": 70, "ask_depth": 90, "daily_volume": volume,
            "history_seen": now - 3600, "history_price": avg,
            "history_source": "synthetic demo", "history_span_days": 7})
    return result


class Handler(BaseHTTPRequestHandler):
    server_version = f"Siphoned/{__version__}"

    def _local_request(self):
        host = self.headers.get("Host", "")
        allowed = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
        if host not in allowed:
            return False
        origin = self.headers.get("Origin")
        return origin is None or origin in {"http://" + h for h in allowed}

    def _json(self, value, status=200, attachment=None):
        data = json.dumps(value, allow_nan=False, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if attachment:
            self.send_header("Content-Disposition", f'attachment; filename="{attachment}"')
        self.end_headers()
        self.wfile.write(data)

    def _static(self, path):
        """Serve files that exist directly inside web/; nothing else is reachable."""
        name = {"/": "index.html"}.get(path, path[1:])
        if "/" in name or "\\" in name or Path(name).suffix not in STATIC_TYPES:
            return False
        file = WEB_ROOT / name
        if not file.is_file():
            return False
        content = file.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", STATIC_TYPES[file.suffix])
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(content)
        return True

    def _raw_body(self):
        """Read the whole request body first, even for requests that will be refused: a reply
        sent while body bytes are still unread makes Windows reset the connection, and the
        client then sees an error instead of the 403/400. None when the length is not usable."""
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = -1
        if not 0 <= length <= MAX_BODY:
            self.close_connection = True
            return None
        return self.rfile.read(length) if length else b""

    def _body(self, raw):
        if self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
            raise ValueError("Send Content-Type: application/json.")
        if not raw:
            raise ValueError("JSON request body must be between 1 byte and 8 MiB.")
        try:
            return json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            raise ValueError("Invalid JSON request body.") from None

    def do_GET(self):
        if not self._local_request():
            self._json({"error": "Only local dashboard requests are accepted."}, 403)
            return
        path = urlsplit(self.path).path
        try:
            if path in ("/api/bm/state", "/api/bm/run"):
                query = parse_qs(urlsplit(self.path).query, max_num_fields=3)
                if set(query) - {"server"} or any(len(v) != 1 for v in query.values()):
                    raise ValueError("Supply one Black Market game server.")
                server = query.get("server", ["west"])[0]
                feed = self.server.store.black_market
                self._json(feed.state(server) if path == "/api/bm/state" else feed.run(server))
            elif path == "/api/arb/state":
                self._json(self.server.store.arb_state())
            elif path in ("/api/refining/state", "/api/refining/export"):
                query = parse_qs(urlsplit(self.path).query, keep_blank_values=True, max_num_fields=2)
                if set(query) - {"server"} or any(len(values) != 1 for values in query.values()):
                    raise ValueError("Supply the refining game server once.")
                server = query.get("server", [None])[0]
                if path.endswith("/export"):
                    self._json(self.server.store.refining_export(server), attachment="hide_leather_refining.json")
                else:
                    self._json(self.server.store.refining_state(server, refresh=True))
            elif path == "/api/arb/export":
                self._json(self.server.store.arb_export(), attachment="siphoned_energy_export.json")
            elif path == "/api/state":
                self._json(self.server.store.state())
            elif path == "/api/app":
                self._json(self.server.app_status())
            elif path == "/api/health":
                self._json({"ok": True, "service": SERVICE_NAME, "version": __version__,
                            "data_dir": str(self.server.store.data_dir.resolve())})
            elif path == "/api/export":
                self._json(self.server.store.export(), attachment=f"albion_quant_{self.server.store.mode}_export.json")
            elif path == "/api/trades":
                query = parse_qs(urlsplit(self.path).query, keep_blank_values=True, max_num_fields=10)
                if any(len(values) != 1 for values in query.values()):
                    raise ValueError("Each pagination parameter must be supplied once.")
                self._json(self.server.store.trades.page(query.get("limit", [100])[0],
                                                        query.get("offset", [0])[0]))
            elif path == "/api/trades/export":
                result = self.server.store.trades.export()
                self._json(result, attachment=f"albion_quant_{result['mode']}_trades.json")
            elif path == "/api/portfolio":
                self._json(self.server.store.portfolio.page())
            elif path == "/api/portfolio/export":
                result = self.server.store.portfolio.export()
                self._json(result, attachment=f"albion_quant_{result['mode']}_portfolio.json")
            elif path == "/api/diagnostics":
                self._json(self.server.store.diagnostics())
            elif self._static(path):
                pass
            elif path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
            else:
                self._json({"error": "Unknown endpoint."}, 404)
        except (ValueError, OSError) as error:
            self._json({"error": str(error)}, 400)
        except Exception as error:
            print(f"Request failed: {type(error).__name__}: {error}")
            self._json({"error": "Siphoned encountered an error. See data\\siphoned.log or the Siphoned window."}, 500)

    def do_POST(self):
        raw = self._raw_body()
        if not self._local_request():
            self._json({"error": "Only local dashboard requests are accepted."}, 403)
            return
        path = urlsplit(self.path).path
        try:
            body = self._body(raw)
            if path == "/api/app/stop":
                self._json({"ok": True})
                # shutdown() waits for serve_forever to return, so it cannot run on a request thread it serves.
                threading.Thread(target=self.server.shutdown, daemon=True).start()
            elif path == "/api/app/autostart":
                if not isinstance(body, dict) or not isinstance(body.get("enabled"), bool):
                    raise ValueError("Send enabled: true or false.")
                try:
                    result = autostart.set_enabled(body["enabled"], self.server.store.data_dir)
                except OSError as error:
                    raise ValueError(f"Windows did not save the start-up setting: {error}") from error
                self._json(result)
            elif path == "/api/app/client":
                action = body.get("action") if isinstance(body, dict) else None
                if action not in ("start", "stop"):
                    raise ValueError("Send action: start or stop.")
                keeper = self.server.client_keeper
                if keeper is None:
                    raise ValueError("This Siphoned does not manage the Albion Data Client "
                                     "(it is not installed, or Siphoned was started with --no-client).")
                try:
                    keeper.resume() if action == "start" else keeper.pause()
                except OSError as error:
                    raise ValueError(str(error)) from error
                self._json(self.server.app_status())
            elif path == "/api/bm/settings":
                if not isinstance(body, dict):
                    raise ValueError("Invalid Black Market settings.")
                self._json({"profile": self.server.store.black_market.set_profile(body.get("server"), body.get("settings"))})
            elif path == "/api/bm/scan":
                if not isinstance(body, dict):
                    raise ValueError("Invalid Black Market scan.")
                self._json(self.server.store.black_market.trigger(body.get("server"),
                           int(body.get("count", 800)), body.get("mode", "next")))
            elif path == "/api/bm/check":
                self._json(self.server.store.black_market.record_manual(body))
            elif path == "/api/bm/searches":
                self._json(self.server.store.black_market.record_searches(body))
            elif path in ("/api/bm/run/purchase", "/api/bm/run/sold", "/api/bm/run/remove", "/api/bm/run/restore",
                          "/api/bm/run/finish"):
                feed = self.server.store.black_market
                action = {"purchase": feed.run_purchase, "sold": feed.run_sold, "remove": feed.run_remove,
                          "restore": feed.run_restore, "finish": feed.run_finish}[path.rsplit("/", 1)[1]]
                self._json(action(body))
            elif path == "/api/arb/settings":
                self.server.store.set_arb_settings(body)
                self._json({"ok": True})
            elif path == "/api/refining/preview":
                self._json(self.server.store.refining_preview(body))
            elif path == "/api/refining/settings":
                self._json(self.server.store.set_refining_settings(body))
            elif path == "/api/refining/refresh":
                self._json(self.server.store.refining_refresh(body))
            elif path == "/api/arb/position":
                self._json(self.server.store.arb_position(body))
            elif path == "/api/arb/action":
                self._json(self.server.store.arb_action(body))
            elif path == "/api/arb/mail-review":
                self._json(self.server.store.arb_mail_review(body))
            elif path == "/api/arb/history":
                self._json(self.server.store.arb_history(body))
            elif path == "/api/arb/public-refresh":
                self._json(self.server.store.arb_public_refresh(body))
            elif path == "/api/arb/quote-preview":
                self._json(self.server.store.arb_quote_preview(body))
            elif path == "/api/arb/quote-settings":
                self._json(self.server.store.set_arb_quote_settings(body))
            elif path == "/api/arb/quote-history":
                self._json(self.server.store.arb_quote_history(body))
            elif path.startswith("/ingest/"):
                parts = path.split("/")
                if len(parts) != 4:
                    raise ValueError("Use /ingest/{west|east|europe}/{topic}.")
                count = self.server.store.ingest(parts[2], parts[3], body)
                self._json({"ok": True, "count": count})
            elif path.startswith("/private/"):
                parts = path.split("/")
                if len(parts) != 4 or not parts[3]:
                    raise ValueError("Use /private/{west|east|europe}/{topic}.")
                self._json(self.server.store.ingest_private(parts[2], parts[3], body))
            elif path == "/api/trades/review":
                self._json(self.server.store.trades.review(body))
            elif path == "/api/portfolio/action":
                self._json(self.server.store.portfolio.action(body))
            elif path == "/api/settings":
                self.server.store.set_settings(body)
                self._json({"ok": True})
            elif path == "/api/position":
                self.server.store.set_position(body)
                self._json({"ok": True})
            elif path == "/api/mode":
                mode = body.get("mode") if isinstance(body, dict) else None
                if mode not in ("live", "demo"):
                    raise ValueError("Mode must be live or demo.")
                with self.server.store.lock:
                    self.server.store.mode = mode
                self._json({"ok": True})
            elif path == "/api/history":
                if not isinstance(body, dict) or not isinstance(body.get("key"), str):
                    raise ValueError("A market key is required.")
                self._json(self.server.store.fetch_history(body["key"]))
            else:
                self._json({"error": "Unknown endpoint."}, 404)
        except (ValueError, KeyError, TypeError) as error:
            self._json({"error": str(error)}, 400)
        except OSError as error:
            self._json({"error": f"Could not fetch community history: {error}"}, 502)
        except Exception as error:
            print(f"Request failed: {type(error).__name__}: {error}")
            self._json({"error": "Siphoned encountered an error. See data\\siphoned.log or the Siphoned window."}, 500)

    def log_request(self, code="-", size="-"):
        # The launcher window shows problems only; routine traffic stays quiet.
        if isinstance(code, int) and code >= 400 or str(code)[:1] in ("4", "5"):
            super().log_request(code, size)


class LocalServer(ThreadingHTTPServer):
    """Owns its port exclusively.

    Python's HTTP server enables SO_REUSEADDR, which on Windows lets a second
    program bind the same port and silently receive part of the traffic.
    """
    allow_reuse_address = os.name != "nt"
    daemon_threads = True
    background = False  # set by the launcher for a windowless run
    client_status = "Albion Data Client: not managed by this Siphoned."
    client_keeper = None  # the launcher's ClientKeeper when Siphoned manages the Data Client

    def app_status(self):
        return {"background": self.background, "client": self.client_status,
                # "start" | "stop" | null: the one Data Client button the dashboard offers.
                "client_action": self.client_keeper.control() if self.client_keeper else None,
                "server": self.store.arb_settings()["server"],
                "autostart": autostart.status(self.store.data_dir),
                "connection": self.store.capture_status()}

    def handle_error(self, request, client_address):
        # A browser tab or probe that hangs up before the reply is not a Siphoned fault.
        if isinstance(sys.exc_info()[1], (ConnectionAbortedError, ConnectionResetError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def make_server(store, port=8790):
    httpd = LocalServer(("127.0.0.1", port), Handler)
    httpd.store = store
    return httpd
