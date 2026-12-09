"""Public Siphoned Energy quotes, kept separate from local client captures.

Only documented REST price summaries and daily history are requested. Public
prices do not supply executable quantities. Their original timestamps survive
downloads, restarts, and fallback selection.
"""
from __future__ import annotations

import datetime as dt
import gzip
import io
import json
import math
import threading
import time
import zlib
from email.utils import parsedate_to_datetime
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from .values import as_number


MAX_RESPONSE = 8 * 1024 * 1024
MIN_REFRESH_SECONDS = 60
HISTORY_REFRESH_SECONDS = 1800
UTC = dt.timezone.utc


class PublicAPIError(OSError):
    def __init__(self, message, retry_at=None):
        super().__init__(message)
        self.retry_at = retry_at


def source_timestamp(value):
    """The API's timezone-free ISO dates are UTC; year 0001 means missing."""
    if not isinstance(value, str) or not value or value.startswith("0001-"):
        return None
    try:
        stamp = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=UTC)
        result = stamp.timestamp()
        return result if result > 0 and math.isfinite(result) else None
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _retry_at(headers, now):
    # AODP RateLimit-Reset is an epoch, while Retry-After may be seconds or
    # an HTTP date. Never hammer the service when either header is absent.
    candidates = [now + 300]
    reset = as_number(headers.get("RateLimit-Reset"))
    if reset is not None and reset > now:
        candidates.append(reset)
    retry = headers.get("Retry-After")
    seconds = as_number(retry)
    if seconds is not None and seconds >= 0:
        candidates.append(now + seconds)
    elif retry:
        try:
            candidates.append(parsedate_to_datetime(retry).timestamp())
        except (TypeError, ValueError, OverflowError):
            pass
    return max(candidates)


def fetch_json(url, *, opener=None, now=None):
    """Compressed, bounded download; both wire and decoded bytes are capped."""
    request = Request(url, headers={
        "User-Agent": "AlbionQuantLocal/3.7", "Accept": "application/json",
        "Accept-Encoding": "gzip",
    })
    try:
        with (opener or urlopen)(request, timeout=12) as response:
            raw = response.read(MAX_RESPONSE + 1)
            if len(raw) > MAX_RESPONSE:
                raise PublicAPIError("The public response exceeded the size limit.")
            encoding = (response.headers.get("Content-Encoding") or "").lower().strip()
            if encoding == "gzip":
                with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
                    raw = stream.read(MAX_RESPONSE + 1)
                if len(raw) > MAX_RESPONSE:
                    raise PublicAPIError("The decoded public response exceeded the size limit.")
            elif encoding not in ("", "identity"):
                raise PublicAPIError("The public API returned an unsupported encoding.")
        return json.loads(raw)
    except HTTPError as error:
        if error.code == 429:
            at = _retry_at(error.headers, time.time() if now is None else now)
            raise PublicAPIError("Public API rate limit reached; cached quotes are retained.", at) from None
        raise PublicAPIError(f"Public API returned HTTP {error.code}; cached quotes are retained.") from None
    except (URLError, TimeoutError) as error:
        raise PublicAPIError("Public API is unavailable; cached quotes are retained.") from error
    except (json.JSONDecodeError, UnicodeDecodeError, gzip.BadGzipFile, EOFError, zlib.error) as error:
        raise PublicAPIError("Public API returned an unreadable response; cached quotes are retained.") from error


def normalize_prices(payload, cities, item_id, now):
    """Return valid side records. Missing/zero quotes clear only their own side.

    Malformed, foreign, and future-dated rows do not replace a usable cache.
    REST values are already silver, unlike raw client price observations.
    """
    if not isinstance(payload, list) or len(payload) > 10000:
        raise ValueError("The public prices API returned an unexpected response.")
    names = {name.casefold(): city_id for city_id, name in cities.items()}
    result = {}
    for row in payload:
        if not isinstance(row, dict) or row.get("item_id") != item_id:
            continue
        if as_number(row.get("quality")) != 1:
            continue
        location = str(row.get("city", "")).strip()
        city_id = location if location in cities else names.get(location.casefold())
        if city_id is None:
            continue
        for side, field in (("bid", "buy_price_max"), ("ask", "sell_price_min")):
            value = as_number(row.get(field))
            if value is None or value < 0 or value > 1e15:
                continue
            seen = source_timestamp(row.get(field + "_date"))
            if value > 0 and (seen is None or seen > now):
                continue
            record = {"city_id": city_id, "side": side,
                      "price": value if value > 0 else None,
                      "seen": seen if value > 0 else None}
            old = result.get((city_id, side))
            if old is None or (record["seen"] or 0) >= (old["seen"] or 0):
                result[(city_id, side)] = record
    return list(result.values())


def merge_prices(market, quotes, now):
    """Your own scan always wins, however old; a public price only fills a side you never scanned."""
    result = dict(market)
    for side in ("bid", "ask"):
        local_price = as_number(market.get(side))
        local_seen = as_number(market.get(side + "_seen"))
        local_valid = (local_price is not None and local_price > 0
                       and local_seen is not None and 0 < local_seen <= now)
        result[side + "_source"] = "local" if local_valid else "missing"
        result[side + "_fetched_at"] = None
        public = quotes.get((market["city_id"], side))
        if local_valid or not public or public["price"] is None or public["seen"] is None or public["seen"] > now:
            continue
        result.update({side: public["price"], side + "_seen": public["seen"],
                       side + "_source": "public", side + "_fetched_at": public["fetched_at"],
                       side + "_depth": 0, side + "_best_depth": 0,
                       side + "_orders": []})
    return result


class PublicDataFeed:
    """Persistent per-server cache with one nonblocking refresh per server."""
    def __init__(self, store, cities, item_id, hosts):
        self.store, self.cities, self.item_id, self.hosts = store, cities, item_id, hosts
        self._closed = False
        self._workers = {}
        with store.lock:
            store.db.executescript("""
                CREATE TABLE IF NOT EXISTS energy_public_quotes(
                    server TEXT NOT NULL, city_id TEXT NOT NULL, side TEXT NOT NULL,
                    price REAL, seen REAL, fetched_at REAL NOT NULL,
                    PRIMARY KEY(server,city_id,side));
                CREATE TABLE IF NOT EXISTS energy_public_status(
                    server TEXT PRIMARY KEY, last_attempt REAL, last_success REAL,
                    last_history_attempt REAL, last_history_success REAL,
                    error TEXT, history_error TEXT, retry_at REAL NOT NULL DEFAULT 0);
            """)
            store.db.commit()

    def close(self):
        # Called under the store lock before SQLite closes. Downloads may
        # finish later; no worker will touch the closed database.
        self._closed = True

    def _row(self, server):
        row = self.store.db.execute("SELECT * FROM energy_public_status WHERE server=?", (server,)).fetchone()
        return dict(row) if row else {"last_attempt": None, "last_success": None,
            "last_history_attempt": None, "last_history_success": None,
            "error": None, "history_error": None, "retry_at": 0}

    def _update(self, server, **values):
        self.store.db.execute("INSERT OR IGNORE INTO energy_public_status(server) VALUES (?)", (server,))
        # Column names come only from the fixed internal calls below.
        assignments = ",".join(f"{name}=?" for name in values)
        self.store.db.execute(f"UPDATE energy_public_status SET {assignments} WHERE server=?",
                              (*values.values(), server))
        self.store.db.commit()

    def quotes(self, server):
        with self.store.lock:
            return {(r["city_id"], r["side"]): dict(r) for r in self.store.db.execute(
                "SELECT * FROM energy_public_quotes WHERE server=?", (server,))}

    def status(self, server, now=None):
        now = time.time() if now is None else now
        with self.store.lock:
            row = self._row(server)
            quotes = [q for q in self.quotes(server).values()
                      if q["price"] is not None and q["seen"] is not None and q["seen"] <= now]
            available = {q["city_id"] for q in quotes}
            return {"status": "refreshing" if server in self._workers else
                    "error" if row["error"] else "ready" if row["last_success"] else "idle",
                    "last_attempt": row["last_attempt"], "last_success": row["last_success"],
                    "last_history_success": row["last_history_success"],
                    "error": row["error"], "history_error": row["history_error"],
                    "next_refresh_at": max((row["last_attempt"] or 0) + MIN_REFRESH_SECONDS,
                                           row["retry_at"] or 0),
                    "price_count": len(quotes),
                    "available_cities": [city for city_id, city in self.cities.items() if city_id in available]}

    def check_backoff(self, server, now=None):
        now = time.time() if now is None else now
        with self.store.lock:
            if self._closed:
                raise PublicAPIError("The local receiver is shutting down.")
            retry_at = self._row(server)["retry_at"] or 0
            if retry_at > now:
                raise PublicAPIError("Public API is cooling down; try again after the displayed retry time.", retry_at)

    def record_failure(self, server, error, *, history=False, now=None):
        now = time.time() if now is None else now
        with self.store.lock:
            if self._closed:
                return
            retry_at = max(self._row(server)["retry_at"] or 0,
                           getattr(error, "retry_at", None) or now + 300)
            self._update(server, **{"history_error" if history else "error": str(error)[:300],
                                   "retry_at": retry_at})

    def record_history_success(self, server, now=None):
        now = time.time() if now is None else now
        with self.store.lock:
            if not self._closed:
                self._update(server, last_history_success=now, history_error=None)

    def refresh(self, server, now=None):
        if server not in self.hosts:
            raise ValueError("Choose Americas, Europe, or Asia for public prices.")
        now = time.time() if now is None else now
        with self.store.lock:
            if self._closed:
                raise ValueError("The local receiver is shutting down.")
            status = self.status(server, now)
            if server in self._workers or now < status["next_refresh_at"]:
                return {"ok": True, "started": False, "public_data": status}
            self._update(server, last_attempt=now)
            worker = threading.Thread(target=self._refresh_worker, args=(server,),
                                      name="energy-public-" + server, daemon=True)
            self._workers[server] = worker
            worker.start()
            return {"ok": True, "started": True, "public_data": self.status(server, now)}

    def _url(self, server, kind, **extra):
        params = {"locations": ",".join(self.cities), "qualities": 1, **extra}
        return (self.hosts[server] + "/api/v2/stats/" + kind + "/"
                + quote(self.item_id, safe="") + ".json?" + urlencode(params))

    def _refresh_worker(self, server):
        try:
            try:
                self.check_backoff(server)
                payload = fetch_json(self._url(server, "prices"))
                now = time.time()
                quotes = normalize_prices(payload, self.cities, self.item_id, now)
                with self.store.lock:
                    if self._closed:
                        return
                    with self.store.db:
                        for row in quotes:
                            self.store.db.execute("""INSERT INTO energy_public_quotes VALUES (?,?,?,?,?,?)
                                ON CONFLICT(server,city_id,side) DO UPDATE SET price=excluded.price,
                                seen=excluded.seen,fetched_at=excluded.fetched_at
                                WHERE excluded.seen IS NULL OR energy_public_quotes.seen IS NULL
                                OR excluded.seen>=energy_public_quotes.seen""",
                                (server, row["city_id"], row["side"], row["price"], row["seen"], now))
                    # A concurrent manual history request may have just hit
                    # a server cooldown while this download was in flight.
                    retry_at = self._row(server)["retry_at"] or 0
                    self._update(server, last_success=now, error=None,
                                 retry_at=retry_at if retry_at > now else 0)
                    status = self._row(server)
                    history_due = (status["retry_at"] <= now and
                        (status["last_history_attempt"] is None
                         or now - status["last_history_attempt"] >= HISTORY_REFRESH_SECONDS))
                    if history_due:
                        self._update(server, last_history_attempt=now)
            except (OSError, ValueError) as error:
                self.record_failure(server, error)
                return
            if not history_due:
                return
            try:
                end = dt.datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
                days = self.store.arb_history_days(server)
                start = end - dt.timedelta(days=days)
                self.check_backoff(server)
                payload = fetch_json(self._url(server, "history", **{
                    "time-scale": 24, "date": start.strftime("%Y-%m-%d"),
                    "end_date": end.strftime("%Y-%m-%d")}))
                if not isinstance(payload, list):
                    raise ValueError("The public history API returned an unexpected response.")
                now = time.time()
                with self.store.lock:
                    if self._closed:
                        return
                    for city_id, city in self.cities.items():
                        market = {"server": server, "city_id": city_id, "city": city,
                                  "item_id": self.item_id, "quality": 1}
                        self.store.add_api_history(market, payload, now, min_start=start.timestamp(),
                                                   max_finish=end.timestamp())
                    self._update(server, last_history_success=now, history_error=None)
            except (OSError, ValueError, TypeError) as error:
                self.record_failure(server, error, history=True)
        finally:
            with self.store.lock:
                self._workers.pop(server, None)
