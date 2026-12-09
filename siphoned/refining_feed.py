"""Batched hide/leather observations for the refining calculator.

REST prices are silver, not the scaled integers received from a local client.
The public order-book endpoint aggregates quantities by price and reports the
newest member timestamp, so its depth is always an unconfirmed reference.
Source: https://github.com/ao-data/albiondata-server-rails/blob/main/app/services/market_orderbook_service.rb
API: https://www.albion-online-data.com/api/ (regional /api/v2/swagger_doc).
"""
from __future__ import annotations

import datetime as dt
import json
import math
import threading
import time
from collections import defaultdict
from urllib.parse import quote, urlencode

from .history_stats import DAY, summarize_quote_history
from .public_data import PublicAPIError, fetch_json, normalize_prices, source_timestamp
from .values import as_number


AUTO_REFRESH_SECONDS = 300
MANUAL_REFRESH_SECONDS = 60
HISTORY_REFRESH_SECONDS = 1800
MAX_HISTORY_DAYS = 90
PRICE_BATCH_ITEMS = 54
BOOK_BATCH_ITEMS = 12
HISTORY_BATCH_ITEMS = 9
HISTORY_SCOPE_VERSION = 2  # v2 fetches history for ingredients AND output leather.
MAX_LEVELS_PER_SIDE = 2000
# These are refining events, not the separate HIDE gathering event or leather
# armor crafting bonuses. Event windows come from the regional API, not a
# hardcoded daily reset time.
# https://raw.githubusercontent.com/ao-data/ao-bin-dumps/1a469e53de028c5f85cdd80505f10cbd0a2515cf/festivities.json
# https://www.albion-online-data.com/developer
HIDE_DAILY_BONUSES = {"COMMON_HIDE": .10, "RARE_HIDE": .20}
CSHARP_EPOCH_TICKS = 621355968000000000
PUBLIC_DEPTH_NOTE = ("Public depth is an aggregate of observed orders. A price level's timestamp "
                     "is its newest member, so its quantity can include older observations. "
                     "Scan this market locally before treating its quantity as current.")


def _days(value):
    number = as_number(value)
    if number is None or number != int(number) or not 1 <= number <= MAX_HISTORY_DAYS:
        raise ValueError(f"Choose a whole refining history window from 1 to {MAX_HISTORY_DAYS} days.")
    return int(number)


def _location(value, cities):
    value = str(value or "").strip()
    if value in cities:
        return value
    return next((key for key, name in cities.items() if name.casefold() == value.casefold()), None)


def normalize_orderbooks(payload, cities, item_ids, now):
    """Parse price-level references; never claim full or uniformly fresh books.

    Duplicate levels are not added together: the endpoint already sums orders.
    Newest valid duplicates win. An explicitly empty side can replace that side's
    cache, while malformed or future-dated levels cannot erase a usable cache.
    """
    if not isinstance(payload, list) or len(payload) > 10000:
        raise ValueError("The public order-book API returned an unexpected response.")
    allowed = set(item_ids)
    result = {}
    for row in payload:
        if not isinstance(row, dict) or row.get("item_id") not in allowed or as_number(row.get("quality")) != 1:
            continue
        city_id = _location(row.get("city"), cities)
        if city_id is None:
            continue
        for side, field in (("bid", "buy"), ("ask", "sell")):
            levels = row.get(field)
            if not isinstance(levels, list) or len(levels) > MAX_LEVELS_PER_SIDE:
                continue
            accepted = {}
            for level in levels:
                if not isinstance(level, dict):
                    continue
                price, amount = as_number(level.get("price")), as_number(level.get("amount"))
                seen = source_timestamp(level.get("updated_at"))
                if (price is None or not 0 < price <= 1e15 or amount is None
                        or not 0 < amount <= 1e12 or not amount.is_integer()
                        or seen is None or not 0 < seen <= now):
                    continue
                previous = accepted.get(price)
                if previous is None or seen > previous["seen"]:
                    accepted[price] = {"price": price, "amount": int(amount), "seen": seen,
                                       "source": "public", "depth_trusted": False}
            if levels and not accepted:
                continue
            parsed = sorted(accepted.values(), key=lambda level: level["price"], reverse=side == "bid")
            key = (city_id, row["item_id"], side)
            record = {"city_id": city_id, "item_id": row["item_id"], "side": side,
                      "levels": parsed, "latest": max((level["seen"] for level in parsed), default=None)}
            previous = result.get(key)
            if previous is None or (record["latest"] or 0) > (previous["latest"] or 0):
                result[key] = record
    return list(result.values())


def normalize_history(payload, cities, item_ids, now, start, end):
    """Accept completed UTC daily buckets only; retain true zero-volume days."""
    if not isinstance(payload, list) or len(payload) > 10000:
        raise ValueError("The public history API returned an unexpected response.")
    allowed = set(item_ids)
    result = {}
    for section in payload:
        if (not isinstance(section, dict) or section.get("item_id") not in allowed
                or as_number(section.get("quality")) != 1):
            continue
        city_id = _location(section.get("location"), cities)
        records = section.get("data")
        if city_id is None or not isinstance(records, list) or len(records) > MAX_HISTORY_DAYS + 3:
            continue
        for row in records:
            if not isinstance(row, dict):
                continue
            stamp = source_timestamp(row.get("timestamp"))
            amount, price = as_number(row.get("item_count")), as_number(row.get("avg_price"))
            if (stamp is None or stamp < start or stamp + DAY > min(end, now)
                    or abs(stamp / DAY - round(stamp / DAY)) > 1e-8
                    or amount is None or not 0 <= amount <= 1e12 or not amount.is_integer()
                    or price is None or not 0 <= price <= 1e15
                    or (amount > 0 and price <= 0)):
                continue
            result[(city_id, section["item_id"], stamp)] = {
                "city_id": city_id, "item_id": section["item_id"], "start": stamp,
                "amount": int(amount), "silver": amount * price if amount else 0.0}
    return list(result.values())


def normalize_festivities(payload, server, now):
    """Keep confirmed current daily events; never cache a future bonus forecast.

    Confirmation must occur within the event interval. A future event included
    in a snapshot cannot become an applied bonus just because our clock passes
    its start: another current confirmed snapshot must be downloaded first.
    """
    if not isinstance(payload, dict) or payload.get("Server") != server:
        raise ValueError("The daily-bonus snapshot does not match this game server.")
    confirmed, expires = source_timestamp(payload.get("ConfirmedAt")), source_timestamp(payload.get("ExpiresAt"))
    events = payload.get("Events")
    if (confirmed is None or expires is None or not 0 < confirmed <= now < expires
            or not isinstance(events, list) or not 1 <= len(events) <= 256):
        raise ValueError("The daily-bonus snapshot is missing, expired, or not currently confirmed.")
    accepted, names = [], set()
    for event in events:
        if not isinstance(event, dict):
            raise ValueError("The daily-bonus API returned a malformed event.")
        if event.get("Kind") != 2 or event.get("Category") != "GENERAL":
            continue
        name = event.get("UniqueName")
        start_ticks, end_ticks = event.get("StartTime"), event.get("EndTime")
        if (not isinstance(name, str) or not 1 <= len(name) <= 128
                or any(c not in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_" for c in name)
                or type(start_ticks) is not int or type(end_ticks) is not int
                or not CSHARP_EPOCH_TICKS < start_ticks < end_ticks <= 3155378975999999999):
            raise ValueError("The daily-bonus API returned an invalid daily event.")
        start = (start_ticks - CSHARP_EPOCH_TICKS) / 10_000_000
        end = (end_ticks - CSHARP_EPOCH_TICKS) / 10_000_000
        if not start <= confirmed <= now < end:
            continue
        if name in names:
            raise ValueError("The daily-bonus API returned duplicate active daily events.")
        names.add(name)
        accepted.append({"name": name, "start": start, "end": end})
    return {"confirmed_at": confirmed, "expires_at": expires, "events": accepted}


class RefiningDataFeed:
    """Persistent read cache, refreshed by at most one worker per game server.

    Construction/read methods never download data. ``trigger`` starts a daemon
    worker and returns immediately. All network work occurs outside the Store
    lock, so game-client uploads and dashboard reads continue during refreshes.
    """
    def __init__(self, store, cities, item_ids, output_ids, hosts):
        self.store, self.cities, self.hosts = store, dict(cities), dict(hosts)
        self.item_ids, self.output_ids = tuple(dict.fromkeys(item_ids)), tuple(dict.fromkeys(output_ids))
        if not set(self.output_ids).issubset(self.item_ids):
            raise ValueError("Refining output items must also be price items.")
        self._closed, self._workers = False, {}
        with store.lock:
            store.db.executescript("""
                CREATE TABLE IF NOT EXISTS refining_public_quotes(
                    server TEXT NOT NULL,city_id TEXT NOT NULL,item_id TEXT NOT NULL,side TEXT NOT NULL,
                    price REAL,seen REAL,fetched_at REAL NOT NULL,
                    PRIMARY KEY(server,city_id,item_id,side));
                CREATE TABLE IF NOT EXISTS refining_public_books(
                    server TEXT NOT NULL,city_id TEXT NOT NULL,item_id TEXT NOT NULL,side TEXT NOT NULL,
                    data TEXT NOT NULL,fetched_at REAL NOT NULL,
                    PRIMARY KEY(server,city_id,item_id,side));
                CREATE TABLE IF NOT EXISTS refining_public_histories(
                    server TEXT NOT NULL,city_id TEXT NOT NULL,item_id TEXT NOT NULL,start REAL NOT NULL,
                    amount REAL NOT NULL,silver REAL NOT NULL,received REAL NOT NULL,
                    PRIMARY KEY(server,city_id,item_id,start));
                CREATE TABLE IF NOT EXISTS refining_public_status(
                    server TEXT PRIMARY KEY,last_attempt REAL,last_success REAL,last_book_success REAL,
                    last_history_attempt REAL,last_history_success REAL,error TEXT,book_error TEXT,
                    history_error TEXT,retry_at REAL NOT NULL DEFAULT 0,
                    history_days INTEGER NOT NULL DEFAULT 0,
                    history_scope_version INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS refining_public_festivities(
                    server TEXT PRIMARY KEY,data TEXT,confirmed_at REAL,fetched_at REAL,
                    last_attempt REAL,error TEXT);
            """)
            # Existing databases still have the old status schema. Upgrade them
            # in place without touching price, orders, mail, or personal data.
            columns = {row[1] for row in store.db.execute("PRAGMA table_info(refining_public_status)")}
            if "history_scope_version" not in columns:
                store.db.execute("ALTER TABLE refining_public_status "
                                 "ADD COLUMN history_scope_version INTEGER NOT NULL DEFAULT 0")
            store.db.commit()

    def close(self):
        with self.store.lock:
            self._closed = True

    def daily_bonus(self, server, now=None):
        """Read a current hide-refining production bonus without network/writes.

        All times are Unix seconds. Unknown or expired observations always use
        zero; this is a conservative assumption, not confirmation of no bonus.
        A confirmed absence requires both distinct active GENERAL daily events
        from the same interval, as specified by the game's quantity=2 schedule.
        """
        self._server(server)
        now = time.time() if now is None else now
        with self.store.lock:
            row = self.store.db.execute("SELECT * FROM refining_public_festivities WHERE server=?", (server,)).fetchone()
            row = dict(row) if row else {}
        result = {"value": 0.0, "start": None, "end": None, "status": "unknown",
                  "source": "missing", "confirmed_at": row.get("confirmed_at"),
                  "fetched_at": row.get("fetched_at"), "error": row.get("error")}
        if not row.get("data"):
            return result
        snapshot = json.loads(row["data"])
        confirmed, expires = snapshot["confirmed_at"], snapshot["expires_at"]
        result.update(source="public", end=expires)
        if confirmed > now or (row.get("fetched_at") or 0) > now:
            result["error"] = result["error"] or "The cached daily-bonus confirmation is in the future."
            return result
        if now >= expires:
            result["status"] = "expired"
            result["error"] = result["error"] or "The confirmed daily-bonus snapshot has expired."
            return result
        active = [event for event in snapshot["events"] if event["start"] <= now < event["end"]]
        hide = [event for event in active if event["name"] in HIDE_DAILY_BONUSES]
        if len(hide) == 1:
            event = hide[0]
            result.update(value=HIDE_DAILY_BONUSES[event["name"]], start=event["start"],
                          end=min(event["end"], expires), status="confirmed_bonus")
        elif (not hide and len(active) == 2
              and active[0]["start"] == active[1]["start"] and active[0]["end"] == active[1]["end"]):
            result.update(start=active[0]["start"], end=min(active[0]["end"], expires), status="confirmed_zero")
        else:
            result["error"] = result["error"] or "A complete current daily-production schedule is unavailable."
        return result

    def _server(self, server):
        if server not in self.hosts:
            raise ValueError("Choose Americas, Europe, or Asia for refining prices.")

    def _row(self, server):
        row = self.store.db.execute("SELECT * FROM refining_public_status WHERE server=?", (server,)).fetchone()
        return dict(row) if row else {"server": server, "last_attempt": None, "last_success": None,
            "last_book_success": None, "last_history_attempt": None, "last_history_success": None,
            "error": None, "book_error": None, "history_error": None, "retry_at": 0,
            "history_days": 0, "history_scope_version": 0}

    def _update(self, server, **values):
        self.store.db.execute("INSERT OR IGNORE INTO refining_public_status(server) VALUES (?)", (server,))
        fields = ",".join(key + "=?" for key in values)  # Internal fixed column names only.
        self.store.db.execute(f"UPDATE refining_public_status SET {fields} WHERE server=?", (*values.values(), server))
        self.store.db.commit()

    def status(self, server, now=None):
        self._server(server)
        now = time.time() if now is None else now
        with self.store.lock:
            row = self._row(server)
            count = self.store.db.execute("SELECT COUNT(*) FROM refining_public_quotes WHERE server=? "
                                          "AND price>0 AND seen>0 AND seen<=?", (server, now)).fetchone()[0]
            return {**row, "status": "refreshing" if server in self._workers else
                    "error" if row["error"] else "ready" if row["last_success"] else "idle",
                    "next_refresh_at": max((row["last_attempt"] or 0) + MANUAL_REFRESH_SECONDS, row["retry_at"] or 0),
                    "next_auto_refresh_at": max((row["last_attempt"] or 0) + AUTO_REFRESH_SECONDS, row["retry_at"] or 0),
                    "price_count": count, "item_count": len(self.item_ids), "city_count": len(self.cities),
                    "depth_note": PUBLIC_DEPTH_NOTE}

    def trigger(self, server, history_days=28, force=False, now=None):
        self._server(server)
        days = _days(history_days)
        if not isinstance(force, bool):
            raise ValueError("Force refresh must be true or false.")
        now = time.time() if now is None else now
        with self.store.lock:
            if self._closed:
                raise ValueError("The local receiver is shutting down.")
            status = self.status(server, now)
            due = status["next_refresh_at"] if force else status["next_auto_refresh_at"]
            if server in self._workers or now < due:
                return {"ok": True, "started": False, "public_data": status}
            self._update(server, last_attempt=now)
            worker = threading.Thread(target=self._refresh_worker, args=(server, days),
                                      name="refining-public-" + server, daemon=True)
            self._workers[server] = worker
            worker.start()
            return {"ok": True, "started": True, "public_data": self.status(server, now)}

    def _check(self, server):
        with self.store.lock:
            if self._closed:
                raise PublicAPIError("The local receiver is shutting down.")
            retry_at = self._row(server)["retry_at"] or 0
            if retry_at > time.time():
                raise PublicAPIError("Public refining data is cooling down; cached observations are retained.", retry_at)

    def _failure(self, server, error, kind="error", cooldown=True):
        with self.store.lock:
            if self._closed:
                return
            now = time.time()
            retry_at = max(self._row(server)["retry_at"] or 0,
                           getattr(error, "retry_at", None) or (now + 300 if cooldown else 0))
            self._update(server, **{kind: str(error)[:300], "retry_at": retry_at})

    def _batches(self, items, size):
        return (items[index:index + size] for index in range(0, len(items), size))

    def _url(self, server, kind, items, **extra):
        params = {"locations": ",".join(self.cities), "qualities": 1, **extra}
        url = (self.hosts[server] + "/api/v2/stats/" + kind + "/"
               + ",".join(quote(item, safe="") for item in items) + ".json?" + urlencode(params))
        if len(url) >= 4096:
            raise ValueError("The refining data request exceeds the public API URL limit.")
        return url

    def _save_quotes(self, server, payload, items, now):
        quotes = []
        for item_id in items:
            quotes.extend({**row, "item_id": item_id}
                          for row in normalize_prices(payload, self.cities, item_id, now))
        with self.store.lock:
            if self._closed:
                return
            with self.store.db:
                for row in quotes:
                    self.store.db.execute("""INSERT INTO refining_public_quotes VALUES (?,?,?,?,?,?,?)
                        ON CONFLICT(server,city_id,item_id,side) DO UPDATE SET price=excluded.price,
                        seen=excluded.seen,fetched_at=excluded.fetched_at
                        WHERE excluded.seen IS NULL OR refining_public_quotes.seen IS NULL
                        OR excluded.seen>=refining_public_quotes.seen""",
                        (server, row["city_id"], row["item_id"], row["side"], row["price"], row["seen"], now))

    def _save_books(self, server, payload, items, now):
        rows = normalize_orderbooks(payload, self.cities, items, now)
        with self.store.lock:
            if self._closed:
                return
            with self.store.db:
                for row in rows:
                    self.store.db.execute("""INSERT INTO refining_public_books VALUES (?,?,?,?,?,?)
                        ON CONFLICT(server,city_id,item_id,side) DO UPDATE SET data=excluded.data,
                        fetched_at=excluded.fetched_at""", (server, row["city_id"], row["item_id"],
                        row["side"], json.dumps(row["levels"], allow_nan=False), now))

    def _save_history(self, server, payload, items, now, start, end):
        rows = normalize_history(payload, self.cities, items, now, start, end)
        with self.store.lock:
            if self._closed:
                return
            with self.store.db:
                for row in rows:
                    self.store.db.execute("""INSERT INTO refining_public_histories VALUES (?,?,?,?,?,?,?)
                        ON CONFLICT(server,city_id,item_id,start) DO UPDATE SET amount=excluded.amount,
                        silver=excluded.silver,received=excluded.received""", (server, row["city_id"],
                        row["item_id"], row["start"], row["amount"], row["silver"], now))

    def _save_festivities(self, server, payload, now):
        snapshot = normalize_festivities(payload, server, now)
        with self.store.lock:
            if self._closed:
                return
            with self.store.db:
                self.store.db.execute("""INSERT INTO refining_public_festivities VALUES (?,?,?,?,?,NULL)
                    ON CONFLICT(server) DO UPDATE SET data=excluded.data,confirmed_at=excluded.confirmed_at,
                    fetched_at=excluded.fetched_at,last_attempt=excluded.last_attempt,error=NULL
                    WHERE refining_public_festivities.confirmed_at IS NULL
                    OR excluded.confirmed_at>=refining_public_festivities.confirmed_at""",
                    (server, json.dumps(snapshot, allow_nan=False), snapshot["confirmed_at"], now, now))

    def _festivities_failure(self, server, error):
        with self.store.lock:
            if self._closed:
                return
            with self.store.db:
                # Keep an earlier valid observation only until its original
                # expiry. A failed download never extends its lifetime.
                self.store.db.execute("""INSERT INTO refining_public_festivities(server,last_attempt,error)
                    VALUES (?,?,?) ON CONFLICT(server) DO UPDATE SET last_attempt=excluded.last_attempt,
                    error=excluded.error""", (server, time.time(), str(error)[:300]))
            retry_at = getattr(error, "retry_at", None)
            if retry_at:
                self._update(server, retry_at=max(self._row(server)["retry_at"] or 0, retry_at))

    def _refresh_worker(self, server, days):
        try:
            try:
                for items in self._batches(self.item_ids, PRICE_BATCH_ITEMS):
                    self._check(server)
                    self._save_quotes(server, fetch_json(self._url(server, "prices", items)), items, time.time())
                with self.store.lock:
                    if self._closed:
                        return
                    self._update(server, last_success=time.time(), error=None)
            except (OSError, ValueError, TypeError) as error:
                self._failure(server, error)
                return
            try:
                for items in self._batches(self.item_ids, BOOK_BATCH_ITEMS):
                    self._check(server)
                    self._save_books(server, fetch_json(self._url(server, "orderbook", items)), items, time.time())
                with self.store.lock:
                    if self._closed:
                        return
                    self._update(server, last_book_success=time.time(), book_error=None)
            except (OSError, ValueError, TypeError) as error:
                # Optional depth must not prevent basic price/history use if
                # this endpoint is unavailable. A 429 still backs off globally
                # within this feed before any additional endpoint is called.
                self._failure(server, error, "book_error", cooldown=False)
            try:
                self._check(server)
                self._save_festivities(server, fetch_json(self.hosts[server] + "/api/v2/stats/festivities"), time.time())
            except (OSError, ValueError, TypeError) as error:
                # A missing regional snapshot (404) is expected around resets.
                # Only a real API cooldown delays the remaining history work.
                self._festivities_failure(server, error)
            with self.store.lock:
                if self._closed:
                    return
                now = time.time()
                row = self._row(server)
                due = (row["history_scope_version"] < HISTORY_SCOPE_VERSION
                       or row["last_history_attempt"] is None
                       or now - row["last_history_attempt"] >= HISTORY_REFRESH_SECONDS
                       or days > row["history_days"])
                if not due or row["retry_at"] > now:
                    return
                self._update(server, last_history_attempt=now)
            try:
                end = math.floor(time.time() / DAY) * DAY
                start = end - days * DAY
                dates = {"date": dt.datetime.fromtimestamp(start, dt.timezone.utc).strftime("%Y-%m-%d"),
                         "end_date": dt.datetime.fromtimestamp(end, dt.timezone.utc).strftime("%Y-%m-%d"),
                         "time-scale": 24}
                # Raw hides and lower-tier leathers also need historical turnover.
                # Previously only output leather was downloaded, but every input
                # and returned-material leg required this history to pass checks.
                for items in self._batches(self.item_ids, HISTORY_BATCH_ITEMS):
                    self._check(server)
                    self._save_history(server, fetch_json(self._url(server, "history", items, **dates)),
                                       items, time.time(), start, end)
                with self.store.lock:
                    if not self._closed:
                        self._update(server, last_history_success=time.time(), history_error=None,
                                     history_days=days, history_scope_version=HISTORY_SCOPE_VERSION)
            except (OSError, ValueError, TypeError) as error:
                self._failure(server, error, "history_error")
        finally:
            with self.store.lock:
                self._workers.pop(server, None)

    def markets(self, server, local_markets, history_days=28, now=None):
        """Return all supported market pairs, with provenance and history.

        Your own scan always wins, however old; a public quote only fills a side
        you never scanned. Public depth is attached separately and is never promoted
        to trusted depth just because a download or price timestamp is recent.
        """
        self._server(server)
        days = _days(history_days)
        now = time.time() if now is None else now
        local = {(str(m.get("city_id")), m.get("item_id")): dict(m) for m in local_markets
                 if m.get("server") == server and m.get("quality", 1) == 1
                 and m.get("item_id") in self.item_ids and str(m.get("city_id")) in self.cities}
        with self.store.lock:
            quotes = {(r["city_id"], r["item_id"], r["side"]): dict(r) for r in self.store.db.execute(
                "SELECT * FROM refining_public_quotes WHERE server=?", (server,))}
            books = {(r["city_id"], r["item_id"], r["side"]): dict(r) for r in self.store.db.execute(
                "SELECT * FROM refining_public_books WHERE server=?", (server,))}
            end = math.floor(now / DAY) * DAY
            start = end - days * DAY
            history_rows = defaultdict(list)
            for row in self.store.db.execute("SELECT * FROM refining_public_histories WHERE server=? AND start>=? AND start<?",
                                             (server, start, end)):
                history_rows[(row["city_id"], row["item_id"])].append({**dict(row),
                    "duration": DAY, "finish": row["start"] + DAY, "source": "community API"})
            for row in self.store.db.execute("SELECT * FROM histories WHERE server=? AND quality=1 AND start>=? AND finish<=?",
                                             (server, start, end)):
                if row["item_id"] in self.item_ids and row["city_id"] in self.cities:
                    history_rows[(row["city_id"], row["item_id"])].append(dict(row))
        result = []
        for city_id, city in self.cities.items():
            for item_id in self.item_ids:
                enchantment = int(item_id.rsplit("@", 1)[1]) if "@" in item_id else 0
                market = {"server": server, "city_id": city_id, "city": city, "item_id": item_id,
                          "quality": 1, "enchantment": enchantment,
                          "key": f"{server}|{city_id}|{item_id}|1|{enchantment}",
                          **local.get((city_id, item_id), {})}
                for side in ("bid", "ask"):
                    price, seen = as_number(market.get(side)), as_number(market.get(side + "_seen"))
                    valid = price is not None and price > 0 and seen is not None and 0 < seen <= now
                    # Your own scan always wins, however old; public prices only fill unscanned sides.
                    public = quotes.get((city_id, item_id, side))
                    use_public = bool(public and not valid and public["price"] is not None
                                      and public["seen"] is not None and public["price"] > 0
                                      and 0 < public["seen"] <= now)
                    market[side + "_fetched_at"] = None
                    if use_public:
                        market[side], market[side + "_seen"] = public["price"], public["seen"]
                        market[side + "_source"] = "public"
                        market[side + "_fetched_at"] = public["fetched_at"]
                        book = books.get((city_id, item_id, side))
                        levels = json.loads(book["data"]) if book else []
                        levels = [r for r in levels if 0 < r["seen"] <= now]
                        market[side + "_orders"] = levels
                        market[side + "_depth"] = sum(r["amount"] for r in levels)
                        market[side + "_best_depth"] = sum(r["amount"] for r in levels if r["price"] == public["price"])
                        market[side + "_depth_source"] = "public" if levels else "missing"
                        market[side + "_depth_trusted"] = False
                        market[side + "_depth_note"] = PUBLIC_DEPTH_NOTE if levels else "Scan locally for order quantities."
                    elif valid:
                        market[side + "_source"] = "local"
                        orders = [{**r, "seen": seen, "source": "local", "depth_trusted": True}
                                  for r in market.get(side + "_orders", [])]
                        market[side + "_orders"] = orders
                        market[side + "_depth"] = sum(r["amount"] for r in orders)
                        market[side + "_best_depth"] = sum(r["amount"] for r in orders if r["price"] == price)
                        market[side + "_depth_source"] = "local" if orders else "missing"
                        market[side + "_depth_trusted"] = bool(orders)
                        market[side + "_depth_note"] = "Observed local order slice; rescan before trading."
                    else:
                        market.update({side: None, side + "_seen": None, side + "_source": "missing",
                                       side + "_orders": [], side + "_depth": 0, side + "_best_depth": 0,
                                       side + "_depth_source": "missing", side + "_depth_trusted": False,
                                       side + "_depth_note": "Scan this market or refresh public prices."})
                # All price legs, including raw hides, require historical volume.
                # Every history returned by the client/public API is scoped to a
                # specific item and city; do not infer a missing input from leather.
                if item_id in self.item_ids:
                    summary = summarize_quote_history(history_rows[(city_id, item_id)], now, days)
                    summary.update(avg_daily_volume=summary["total_volume"] / days,
                                   missing_days=days - len(summary["series"]))
                    market["history"] = summary
                    market["avg_daily_volume"] = summary["avg_daily_volume"]
                    market["daily_volume"] = summary["avg_daily_volume"]
                    market["volatility_daily"] = summary["volatility_daily"]
                    market["history_seen"] = summary["latest"]
                result.append(market)
        return result

    def export(self, server=None):
        if server is not None:
            self._server(server)
        with self.store.lock:
            result = {}
            for table in ("refining_public_quotes", "refining_public_books", "refining_public_histories",
                          "refining_public_status", "refining_public_festivities"):
                sql = "SELECT * FROM " + table + (" WHERE server=?" if server else "")
                result[table] = [dict(row) for row in self.store.db.execute(sql, (server,) if server else ())]
            return result
