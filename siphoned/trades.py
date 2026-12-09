"""Private sale-mail ledger and explicit inventory reconciliation.

The upstream feed is a mail observation, not a live fill stream. Public-price
units and private-notification units differ: these notifications already carry
prices in silver. No purchase, wallet change, quality, or fill time is inferred.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import re
import time

from .values import location_id


SUPPORTED_CITY_IDS = frozenset(("2004", "5003", "3005", "4002", "1002", "3008", "7"))


def text_field(value, name, *, required=True, maximum=200):
    if value is None and not required:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string.")
    value = value.strip()
    if (required and not value) or len(value) > maximum:
        raise ValueError(f"{name} must contain {'1' if required else '0'}–{maximum} characters.")
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError(f"{name} cannot contain control characters.")
    return value


def whole_number(value, name, *, minimum=0, maximum=10**12):
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError(f"{name} must be a whole number.")
    try:
        if isinstance(value, str):
            stripped = value.strip()
            if not re.fullmatch(r"\d+", stripped):
                raise ValueError
            number = int(stripped)
        elif isinstance(value, int):
            number = value
        else:
            if not math.isfinite(value) or not value.is_integer():
                raise ValueError
            number = int(value)
    except (ValueError, OverflowError):
        raise ValueError(f"{name} must be a whole number.") from None
    if not minimum <= number <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}.")
    return number


def money(value, name, *, positive=False):
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError(f"{name} must be a finite number.")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a finite number.") from None
    if not math.isfinite(number) or number < 0 or (positive and number == 0) or number > 10**15:
        raise ValueError(f"{name} must be {'positive' if positive else 'nonnegative'} and finite.")
    return number


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def mail_content(record):
    """Financial contents of a mail; a re-read with equal contents is a duplicate."""
    return {"type": record["type"], "item_id": record["item_id"], "city_id": record["city_id"],
            "quantity": record["quantity"], "unit_price": record["unit_price"],
            "sold": record.get("reported_sold")}


def empty_stats():
    return {"sales_count": 0, "pending_count": 0, "applied_count": 0,
            "recorded_count": 0, "expiry_count": 0, "duplicate_count": 0,
            "conflict_count": 0, "gross_sales": 0, "estimated_net_sales": 0}


class TradeLedger:
    def __init__(self, store):
        self.store = store
        self.db = store.db
        with store.lock:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS private_trades(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    server TEXT NOT NULL, character_id TEXT NOT NULL,
                    mail_id TEXT NOT NULL, notification_type TEXT NOT NULL,
                    fingerprint TEXT NOT NULL, data TEXT NOT NULL,
                    observed_at REAL NOT NULL, last_seen REAL NOT NULL,
                    seen_count INTEGER NOT NULL DEFAULT 1,
                    duplicate_count INTEGER NOT NULL DEFAULT 0,
                    UNIQUE(server,character_id,mail_id,notification_type));
                CREATE TABLE IF NOT EXISTS private_trade_audit(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    trade_id INTEGER NOT NULL, received_at REAL NOT NULL,
                    kind TEXT NOT NULL, fingerprint TEXT NOT NULL,
                    content TEXT NOT NULL,
                    UNIQUE(trade_id,kind,fingerprint));
                CREATE TABLE IF NOT EXISTS private_trade_meta(
                    name TEXT PRIMARY KEY, value REAL NOT NULL);
            """)
            # Mails saved before location normalization keep their contents;
            # only the zero-padded city id and its fingerprint are rewritten.
            for row in self.db.execute("SELECT id,data FROM private_trades").fetchall():
                record = json.loads(row["data"])
                city_id = location_id(record["city_id"])
                if city_id != record["city_id"]:
                    record.update(city_id=city_id, city=self._city_name(city_id))
                    self.db.execute("UPDATE private_trades SET data=?,fingerprint=? WHERE id=?",
                                    (json.dumps(record, allow_nan=False), fingerprint(mail_content(record)), row["id"]))
            self.db.commit()

    def _normalize(self, server, payload, now):
        if not isinstance(payload, dict):
            raise ValueError("A private market notification must be a JSON object.")
        # The client sends a blank character until it observes a character join.
        character_id = text_field(payload.get("CharacterId"), "CharacterId", required=False, maximum=128)
        character_name = text_field(payload.get("CharacterName"), "CharacterName", required=False, maximum=128)
        notification_type = text_field(payload.get("NotificationType"), "NotificationType", maximum=80)
        kind = {"SalesNotification": "sale", "ExpiryNotification": "expiry"}.get(notification_type)
        if kind is None:
            raise ValueError("Unsupported market notification type.")
        note = payload.get("Notification")
        if not isinstance(note, dict):
            raise ValueError("Notification must be a JSON object.")
        mail_id = str(whole_number(note.get("Id"), "Notification.Id", minimum=1, maximum=2**63 - 1))
        item_id = text_field(note.get("ItemTypeId"), "ItemTypeId", maximum=200)
        city_id = location_id(text_field(note.get("LocationId"), "LocationId", maximum=120))
        quantity = whole_number(note.get("Amount"), "Amount", minimum=1 if kind == "sale" else 0)
        unit_price = money(note.get("UnitPriceSilver"), "UnitPriceSilver", positive=kind == "sale")
        sold = None
        if kind == "expiry" and note.get("Sold") is not None:
            sold = whole_number(note["Sold"], "Sold")
        # Expires is mail metadata, not a trade time. Ignore its value rather
        # than inventing a fill timestamp. Upstream TotalAfterTaxes is also
        # ignored because the reviewed client computes it using a stale rate.
        tax_rate = float(self.store.settings("live")["tax_rate"])
        gross = quantity * unit_price if kind == "sale" else None
        net = gross * (1 - tax_rate) if gross is not None else None
        suffix = re.search(r"@(\d+)$", item_id)
        enchantment = int(suffix.group(1)) if suffix else 0
        if kind == "sale":
            warning = "Mail observed, not a timestamped live fill. Quality is missing; confirm the market and holdings before applying."
        else:
            warning = "Informational only: the upstream expiry parser is unreliable. This entry cannot change inventory or count as a sale."
        record = {"server": server, "character_id": character_id, "character_name": character_name,
                  "mail_id": mail_id, "type": kind, "item_id": item_id,
                  "item_name": self.store.item_name(item_id), "city_id": city_id,
                  "city": self._city_name(city_id), "quantity": quantity, "unit_price": unit_price,
                  "gross": gross, "estimated_net": net, "tax_rate": tax_rate if kind == "sale" else None,
                  "observed_at": now, "last_seen": now, "seen_count": 1,
                  "status": "pending" if kind == "sale" else "informational",
                  "conflict": False, "warning": warning, "market_key": None,
                  "inventory_applied_at": None, "application": None,
                  "quality": None, "enchantment": enchantment, "reported_sold": sold}
        return notification_type, mail_content(record), record

    @staticmethod
    def _city_name(city_id):
        return {"2004": "Bridgewatch", "5003": "Brecilien", "3005": "Caerleon",
                "4002": "Fort Sterling", "1002": "Lymhurst", "3008": "Martlock",
                "7": "Thetford", "3003": "Black Market"}.get(city_id, city_id)

    def ingest(self, server, payload, now=None):
        now = time.time() if now is None else now
        with self.store.lock:
            # Validate everything before starting a write transaction. Invalid
            # notifications do not alter counters, positions, or last-ingest.
            notification_type, meaningful, incoming = self._normalize(server, payload, now)
            digest = fingerprint(meaningful)
            identity = (server, incoming["character_id"], incoming["mail_id"], notification_type)
            character = incoming["character_id"]
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                # A blank character matches the same mail from a known
                # character, so a re-read after the client learns it is a
                # duplicate rather than a second sale.
                row = self.db.execute("""SELECT * FROM private_trades WHERE server=? AND mail_id=?
                    AND notification_type=? AND (character_id=? OR character_id='' OR ?='')
                    ORDER BY character_id<>?, id LIMIT 1""",
                    (server, incoming["mail_id"], notification_type, character, character, character)).fetchone()
                duplicate = False
                if row is None:
                    cursor = self.db.execute("""INSERT INTO private_trades(server,character_id,mail_id,
                        notification_type,fingerprint,data,observed_at,last_seen) VALUES (?,?,?,?,?,?,?,?)""",
                        (*identity, digest, json.dumps(incoming, allow_nan=False), now, now))
                    record_id = cursor.lastrowid
                    self._audit(record_id, now, "received", digest, meaningful)
                    conflict = False
                else:
                    record_id = row["id"]
                    record = json.loads(row["data"])
                    if character and not row["character_id"]:
                        record.update(character_id=character, character_name=incoming["character_name"])
                        self.db.execute("UPDATE private_trades SET character_id=? WHERE id=?", (character, row["id"]))
                    if digest == row["fingerprint"]:
                        duplicate = True
                    else:
                        # Preserve the first accepted financial values and its
                        # tax snapshot. Conflicts are audited, never overwritten.
                        record["conflict"] = True
                        record["warning"] = "Conflicting contents were received for this character/mail identity. Original values are preserved; inventory application is blocked."
                        self._audit(record_id, now, "conflict", digest, meaningful)
                    conflict = record["conflict"]
                    self.db.execute("""UPDATE private_trades SET data=?,last_seen=?,seen_count=seen_count+1,
                        duplicate_count=duplicate_count+? WHERE id=?""",
                        (json.dumps(record, allow_nan=False), now, int(duplicate), record_id))
                self.db.execute("""INSERT INTO private_trade_meta VALUES ('last_private_ingest',?)
                    ON CONFLICT(name) DO UPDATE SET value=excluded.value""", (now,))
            return {"ok": True, "id": record_id, "duplicate": duplicate, "conflict": conflict}

    def _audit(self, record_id, now, kind, digest, content):
        self.db.execute("""INSERT OR IGNORE INTO private_trade_audit
            (trade_id,received_at,kind,fingerprint,content) VALUES (?,?,?,?,?)""",
            (record_id, now, kind, digest, json.dumps(content, sort_keys=True, allow_nan=False)))

    def _candidates(self, record, markets, positions):
        candidates = []
        # An older database might contain observations captured before the
        # ordinary-city restriction existed. They are not valid mappings.
        if record["type"] != "sale" or record["city_id"] not in SUPPORTED_CITY_IDS:
            return candidates
        for market in markets:
            if (market["server"] == record["server"] and market["city_id"] == record["city_id"]
                    and market["item_id"] == record["item_id"]):
                position = positions.get(market["key"], {})
                candidates.append({"key": market["key"], "quality": market["quality"],
                    "enchantment": market["enchantment"], "item_name": market["item_name"],
                    "city": market["city"], "owned_units": position.get("owned_units", 0),
                    "listed_units": position.get("listed_units", 0),
                    "ledger_managed": bool(position.get("ledger_managed", False)),
                    "revision": position.get("revision")})
        return sorted(candidates, key=lambda m: (m["quality"], m["enchantment"], m["key"]))

    def _record(self, row, markets=None, positions=None):
        data = json.loads(row["data"])
        data.update(id=row["id"], observed_at=row["observed_at"], last_seen=row["last_seen"],
                    seen_count=row["seen_count"], duplicate_count=row["duplicate_count"])
        if markets is not None:
            data["candidate_markets"] = self._candidates(data, markets, positions or {})
        return data

    def _stats(self, records):
        stats = empty_stats()
        for record in records:
            stats["duplicate_count"] += record["duplicate_count"]
            stats["conflict_count"] += int(record["conflict"])
            if record["type"] == "expiry":
                stats["expiry_count"] += 1
                continue
            stats["sales_count"] += 1
            stats["applied_count"] += int(record["status"] == "applied")
            stats["recorded_count"] += int(record["status"] == "recorded")
            stats["pending_count"] += int(record["status"] == "pending" and not record["conflict"])
            if not record["conflict"]:
                stats["gross_sales"] += record["gross"]
                stats["estimated_net_sales"] += record["estimated_net"]
        return stats

    def page(self, limit=100, offset=0):
        limit = whole_number(limit, "limit", minimum=1, maximum=500)
        offset = whole_number(offset, "offset", maximum=10**9)
        with self.store.lock:
            if self.store.mode == "demo":
                return {"mode": "demo", "trades": [], "total": 0, "stats": empty_stats(),
                        "last_private_ingest": None, "limit": limit, "offset": offset,
                        "note": "Private trade records are available only in live mode."}
            rows = self.db.execute("SELECT * FROM private_trades ORDER BY observed_at DESC,id DESC").fetchall()
            records = [self._record(row) for row in rows]
            selected = records[offset:offset + limit]
            markets, positions = self.store.markets("live"), self.store.positions("live")
            for record in selected:
                record["candidate_markets"] = self._candidates(record, markets, positions)
            last = self.db.execute("SELECT value FROM private_trade_meta WHERE name='last_private_ingest'").fetchone()
            return {"mode": "live", "trades": selected, "total": len(records), "stats": self._stats(records),
                    "last_private_ingest": last["value"] if last else None, "limit": limit, "offset": offset}

    def export(self):
        with self.store.lock:
            result = self.page(limit=500)
            if self.store.mode == "live":
                markets, positions = self.store.markets("live"), self.store.positions("live")
                result["trades"] = [self._record(row, markets, positions) for row in
                    self.db.execute("SELECT * FROM private_trades ORDER BY observed_at DESC,id DESC")]
                result["audit"] = [{"trade_id": row["trade_id"], "received_at": row["received_at"],
                                    "kind": row["kind"], "content": json.loads(row["content"])}
                    for row in self.db.execute("SELECT * FROM private_trade_audit ORDER BY id")]
            else:
                result["audit"] = []
            result.pop("limit", None)
            result.pop("offset", None)
            result.update(format_version=1, exported_at=dt.datetime.now(dt.timezone.utc).isoformat(),
                scope_notes=["Only observed sell-order completion and expiry mails are represented; purchases are not captured.",
                             "Observed-at is first receipt time, not a fill time. Quality is supplied only by explicit review.",
                             "Estimated net sales subtract the first-received configured sales tax, not acquisition or order-setup costs.",
                             "Expiry and conflicting records are excluded from sales value totals. Inventory changes require confirmation."])
            return result

    def review(self, body, now=None):
        now = time.time() if now is None else now
        if not isinstance(body, dict):
            raise ValueError("Trade review must be a JSON object.")
        record_id = whole_number(body.get("id"), "id", minimum=1, maximum=2**63 - 1)
        action = body.get("action")
        if action in ("record_execution", "link_execution"):
            return self.store.portfolio.review_trade(body, now)
        if action not in ("apply_inventory", "record_only"):
            raise ValueError("Action must be apply_inventory, record_only, record_execution or link_execution.")
        with self.store.lock:
            if self.store.mode != "live":
                raise ValueError("Trade reviews are available only in live mode.")
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                row = self.db.execute("SELECT * FROM private_trades WHERE id=?", (record_id,)).fetchone()
                if row is None:
                    raise ValueError("Unknown trade record.")
                record = self._record(row)
                if record["type"] != "sale":
                    raise ValueError("Expiry notifications are informational and cannot change inventory.")
                if record["conflict"]:
                    raise ValueError("Conflicting mail contents must be resolved before inventory review.")
                if action == "record_only":
                    if record["status"] == "recorded":
                        return {"ok": True, "already_recorded": True, "id": record_id}
                    if record["status"] != "pending":
                        raise ValueError("Only pending sales can be marked already accounted for.")
                    record["status"] = "recorded"
                    self._save_record(record_id, record)
                    self._audit(record_id, now, "record_only", "record_only", {"action": action, "reviewed_at": now})
                    return {"ok": True, "id": record_id, "status": "recorded"}
                if record["status"] == "applied":
                    return {"ok": True, "already_applied": True, "id": record_id,
                            "application": record["application"]}
                if record["status"] == "recorded":
                    raise ValueError("This sale was marked already accounted for and cannot be applied to inventory.")
                if record["status"] != "pending":
                    raise ValueError("Only pending sales can be applied to inventory.")
                key = text_field(body.get("market_key"), "market_key", maximum=500)
                expected_owned = whole_number(body.get("expected_owned_units"), "expected_owned_units")
                expected_listed = whole_number(body.get("expected_listed_units"), "expected_listed_units")
                removed = whole_number(body.get("remove_listed_units"), "remove_listed_units")
                markets = self.store.markets("live", now)
                positions = self.store.positions("live")
                candidates = self._candidates(record, markets, positions)
                selected = next((candidate for candidate in candidates if candidate["key"] == key), None)
                if selected is None:
                    raise ValueError("Select an observed market with exactly the same server, city, and item. Quality must be explicitly chosen.")
                if hasattr(self.store, "portfolio") and self.store.portfolio.is_managed(key, "live"):
                    raise ValueError("This market uses ledger tracking. Record or link an execution so inventory and cost basis stay together.")
                position = dict(positions.get(key, {}))
                owned = whole_number(position.get("owned_units", 0), "owned units")
                listed = whole_number(position.get("listed_units", 0), "listed units")
                if (owned, listed) != (expected_owned, expected_listed):
                    raise ValueError("Inventory changed since you reviewed it. Refresh the holdings and confirm again.")
                quantity = record["quantity"]
                if quantity > owned:
                    raise ValueError("The sale quantity exceeds your recorded owned units. Nothing was changed.")
                if removed > listed or removed > quantity:
                    raise ValueError("Units removed from listings cannot exceed listed units or the sale quantity.")
                after_owned, after_listed = owned - quantity, listed - removed
                if after_listed > after_owned:
                    raise ValueError("Remaining listed units would exceed remaining owned units. Confirm how many sold units were listed.")
                position["owned_units"], position["listed_units"] = after_owned, after_listed
                self.db.execute("""INSERT INTO positions VALUES ('live',?,?)
                    ON CONFLICT(mode,market_key) DO UPDATE SET data=excluded.data""",
                    (key, json.dumps(position, allow_nan=False)))
                application = {"owned_before": owned, "listed_before": listed,
                               "owned_after": after_owned, "listed_after": after_listed,
                               "quantity": quantity, "removed_from_listed": removed, "applied_at": now}
                record.update(status="applied", market_key=key, inventory_applied_at=now,
                              application=application, quality=selected["quality"])
                self._save_record(record_id, record)
                self._audit(record_id, now, "apply_inventory", "apply_inventory",
                            {"market_key": key, "confirmation": "Sold units are still included in recorded holdings.", **application})
                return {"ok": True, "id": record_id, "status": "applied", "application": application}

    def _save_record(self, record_id, record):
        # Runtime page metadata is kept in its dedicated columns rather than
        # duplicated in the durable immutable financial payload.
        record = dict(record)
        for field in ("id", "candidate_markets", "duplicate_count"):
            record.pop(field, None)
        self.db.execute("UPDATE private_trades SET data=? WHERE id=?",
                        (json.dumps(record, allow_nan=False), record_id))
