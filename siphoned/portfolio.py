"""Explicit local purchases, orders and FIFO accounting.

The game feed does not supply complete account history. This ledger records
user-confirmed events and never infers a fill, a trade timestamp, or wallet cash.
Costs on inventory are raw acquisition prices. All recorded order/other fees
are expensed when entered, including fees on unfilled and cancelled orders.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import time

from .trades import fingerprint, money, text_field, whole_number


SCOPE_NOTES = [
    "Entries are user-confirmed, not a complete game account feed. Purchases and open orders need manual logging.",
    "FIFO uses the order in which acquisitions were originally recorded, including after a transfer. Enter older missing purchases before later sales; historical entries do not rewrite past cost basis.",
    "Recorded order and other fees are expensed immediately, including fees on unfilled or cancelled orders. Sale tax is recorded per sale.",
    "Opening inventory carries only the supplied raw acquisition price; historical fees are outside this ledger unless added explicitly.",
    "Unknown acquisition cost leaves total realized P&L unknown. The known-cost subtotal is not total profit.",
    "Configured tax/setup estimates are labeled. Actual P&L requires complete acquisition, tax and fee records.",
    "Reserved silver is buy-order principal only. Free silver must already exclude it; ledger actions never edit the wallet snapshot.",
    "Observed mail receipt time is not a fill time. Only explicitly supplied execution times can contribute to a logged turnover estimate.",
    "Transfers preserve purchase lots and do not record a sale. Travel fees are expensed once at the source city; they are not added to stock cost.",
]


def _unobserved_energy_market(key):
    """Allow explicit opening holdings without manufacturing a market quote."""
    cities = {"2004": "Bridgewatch", "4002": "Fort Sterling", "1002": "Lymhurst",
              "3008": "Martlock", "7": "Thetford", "5003": "Brecilien"}
    parts = key.split("|")
    if (len(parts) != 5 or parts[0] not in ("west", "east", "europe")
            or parts[1] not in cities or parts[2:] != ["UNIQUE_GVGTOKEN_GENERIC", "1", "0"]):
        return None
    return {"key": key, "server": parts[0], "city_id": parts[1], "city": cities[parts[1]],
            "item_id": parts[2], "item_name": "Siphoned Energy", "quality": 1, "enchantment": 0}


def _bool(value, name, default=False):
    if value is None:
        return default
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be true or false.")
    return value


def _time(value, name, now, *, default=None):
    if value in (None, ""):
        return default
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a timestamp.")
    try:
        if isinstance(value, str):
            parsed = dt.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=dt.timezone.utc)
            result = parsed.timestamp()
        else:
            result = float(value)
    except (ValueError, TypeError, OverflowError, OSError):
        raise ValueError(f"{name} must be an ISO timestamp or Unix seconds.") from None
    if not math.isfinite(result) or result <= 0 or result > now + 5:
        raise ValueError(f"{name} cannot be invalid, before 1970, or in the future.")
    return result


def _json(data):
    return json.dumps(data, sort_keys=True, allow_nan=False, separators=(",", ":"))


class PortfolioLedger:
    def __init__(self, store):
        self.store, self.db = store, store.db
        with store.lock:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS portfolio_markets(
                    mode TEXT NOT NULL, market_key TEXT NOT NULL, data TEXT NOT NULL,
                    PRIMARY KEY(mode,market_key));
                CREATE TABLE IF NOT EXISTS portfolio_lots(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, mode TEXT NOT NULL,
                    market_key TEXT NOT NULL, remaining INTEGER NOT NULL,
                    unit_cost REAL, created_at REAL NOT NULL, source TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS portfolio_orders(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, mode TEXT NOT NULL,
                    market_key TEXT NOT NULL, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS portfolio_executions(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, mode TEXT NOT NULL,
                    market_key TEXT NOT NULL, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS portfolio_fees(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, mode TEXT NOT NULL,
                    market_key TEXT NOT NULL, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS portfolio_transfers(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, mode TEXT NOT NULL,
                    market_key TEXT NOT NULL, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS portfolio_requests(
                    mode TEXT NOT NULL, request_id TEXT NOT NULL,
                    fingerprint TEXT NOT NULL, response TEXT NOT NULL,
                    created_at REAL NOT NULL, PRIMARY KEY(mode,request_id));
                CREATE TABLE IF NOT EXISTS portfolio_audit(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, mode TEXT NOT NULL,
                    market_key TEXT NOT NULL, recorded_at REAL NOT NULL,
                    action TEXT NOT NULL, content TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS portfolio_lots_market ON portfolio_lots(mode,market_key,id);
                CREATE INDEX IF NOT EXISTS portfolio_orders_market ON portfolio_orders(mode,market_key);
                CREATE INDEX IF NOT EXISTS portfolio_executions_market ON portfolio_executions(mode,market_key);
                CREATE INDEX IF NOT EXISTS portfolio_transfers_market ON portfolio_transfers(mode,market_key);
            """)
            # Additive migration: existing acquisitions keep their original
            # sequence. A moved/split lot points back to that sequence instead
            # of becoming a newly purchased lot at the destination.
            columns = {row["name"] for row in self.db.execute("PRAGMA table_info(portfolio_lots)")}
            for column in ("origin_lot_id", "parent_lot_id", "transfer_id"):
                if column not in columns:
                    self.db.execute(f"ALTER TABLE portfolio_lots ADD COLUMN {column} INTEGER")
            self.db.execute("UPDATE portfolio_lots SET origin_lot_id=id WHERE origin_lot_id IS NULL")
            self.db.commit()

    def _mode(self, mode=None):
        mode = mode or self.store.mode
        if mode not in ("live", "demo"):
            raise ValueError("Unknown portfolio mode.")
        return mode

    def is_managed(self, key, mode=None):
        with self.store.lock:
            return self.db.execute("SELECT 1 FROM portfolio_markets WHERE mode=? AND market_key=?",
                                   (self._mode(mode), key)).fetchone() is not None

    def _base(self, mode, key):
        row = self.db.execute("SELECT data FROM portfolio_markets WHERE mode=? AND market_key=?",
                              (mode, key)).fetchone()
        if row is None:
            raise ValueError("Start ledger tracking for this market before logging activity.")
        return json.loads(row["data"])

    def _write_base(self, mode, key, data):
        self.db.execute("UPDATE portfolio_markets SET data=? WHERE mode=? AND market_key=?",
                        (_json(data), mode, key))

    def _stored_position(self, mode, key):
        row = self.db.execute("SELECT data FROM positions WHERE mode=? AND market_key=?", (mode, key)).fetchone()
        return json.loads(row["data"]) if row else {}

    def _records(self, table, mode, key=None):
        # Table names are constants controlled by this module.
        query = f"SELECT id,market_key,data FROM {table} WHERE mode=?"
        args = [mode]
        if key is not None:
            query += " AND market_key=?"
            args.append(key)
        return [dict(json.loads(row["data"]), id=row["id"], key=row["market_key"])
                for row in self.db.execute(query + " ORDER BY id", args)]

    def _save_record(self, table, record):
        data = dict(record)
        record_id = data.pop("id")
        data.pop("key", None)
        self.db.execute(f"UPDATE {table} SET data=? WHERE id=?", (_json(data), record_id))

    def _insert(self, table, mode, key, record):
        cursor = self.db.execute(f"INSERT INTO {table}(mode,market_key,data) VALUES (?,?,?)",
                                 (mode, key, _json(record)))
        return dict(record, id=cursor.lastrowid, key=key)

    def _audit(self, mode, key, now, action, content):
        self.db.execute("INSERT INTO portfolio_audit(mode,market_key,recorded_at,action,content) VALUES (?,?,?,?,?)",
                        (mode, key, now, action, _json(content)))

    def _request(self, mode, payload, namespace="portfolio"):
        request_id = text_field(payload.get("request_id"), "request_id", maximum=128)
        digest = fingerprint({"namespace": namespace, "payload": payload})
        row = self.db.execute("SELECT * FROM portfolio_requests WHERE mode=? AND request_id=?",
                              (mode, request_id)).fetchone()
        if row:
            if row["fingerprint"] != digest:
                raise ValueError("This request_id was already used with different contents. Refresh before submitting a new action.")
            return request_id, digest, dict(json.loads(row["response"]), duplicate=True)
        return request_id, digest, None

    def _finish_request(self, mode, request_id, digest, response, now):
        self.db.execute("INSERT INTO portfolio_requests VALUES (?,?,?,?,?)",
                        (mode, request_id, digest, _json(response), now))
        return response

    def _revision(self, mode, key, payload):
        base = self._base(mode, key)
        expected = whole_number(payload.get("expected_revision"), "expected_revision", minimum=1)
        if base["revision"] != expected:
            raise ValueError("Portfolio changed since this form was opened. Refresh the market and review again.")
        return base

    def _bump(self, mode, key, now):
        base = self._base(mode, key)
        base["revision"] += 1
        base["updated_at"] = now
        self._write_base(mode, key, base)
        self._sync_position(mode, key, now)
        return base["revision"]

    def _lots(self, mode, key):
        return self.db.execute("SELECT * FROM portfolio_lots WHERE mode=? AND market_key=? AND remaining>0 ORDER BY origin_lot_id,id",
                               (mode, key)).fetchall()

    def _add_lot(self, mode, key, quantity, cost, now, source, *, origin_lot_id=None,
                 parent_lot_id=None, transfer_id=None):
        if quantity:
            cursor = self.db.execute("""INSERT INTO portfolio_lots
                (mode,market_key,remaining,unit_cost,created_at,source,origin_lot_id,parent_lot_id,transfer_id)
                VALUES (?,?,?,?,?,?,?,?,?)""",
                (mode, key, quantity, cost, now, source, origin_lot_id, parent_lot_id, transfer_id))
            lot_id = cursor.lastrowid
            if origin_lot_id is None:
                self.db.execute("UPDATE portfolio_lots SET origin_lot_id=? WHERE id=?", (lot_id, lot_id))
            return lot_id
        return None

    def _consume(self, mode, key, quantity):
        lots = self._lots(mode, key)
        if sum(lot["remaining"] for lot in lots) < quantity:
            raise ValueError("The sale quantity exceeds recorded owned units. Nothing was changed.")
        left, known_cost, unknown = quantity, 0.0, 0
        allocations = []
        for lot in lots:
            if left == 0:
                break
            taken = min(left, lot["remaining"])
            if lot["unit_cost"] is None:
                unknown += taken
            else:
                known_cost += taken * lot["unit_cost"]
            self.db.execute("UPDATE portfolio_lots SET remaining=remaining-? WHERE id=?", (taken, lot["id"]))
            allocations.append({"lot_id": lot["id"], "quantity": taken, "unit_cost": lot["unit_cost"]})
            left -= taken
        return known_cost, unknown, allocations

    def _fee(self, mode, key, amount, estimated, now, kind, *, order_id=None, execution_id=None,
             transfer_id=None, note=""):
        if not amount:
            return None
        record = {
            "amount": amount, "estimated": estimated, "fee_estimated": estimated,
            "recorded_at": now, "kind": kind, "order_id": order_id,
            "execution_id": execution_id, "note": note}
        if transfer_id is not None:
            record["transfer_id"] = transfer_id
        return self._insert("portfolio_fees", mode, key, record)

    def _fee_input(self, body, *, default=0, default_estimated=False, field="fee"):
        supplied = body.get(field) not in (None, "")
        amount = money(body[field], field) if supplied else money(default, field)
        estimated = _bool(body.get("fee_estimated"), "fee_estimated",
                          False if supplied else default_estimated)
        return amount, estimated

    def _order(self, mode, key, order_id, *, active=True):
        order_id = whole_number(order_id, "order_id", minimum=1, maximum=2**63 - 1)
        row = self.db.execute("SELECT id,market_key,data FROM portfolio_orders WHERE id=? AND mode=? AND market_key=?",
                              (order_id, mode, key)).fetchone()
        if row is None:
            raise ValueError("This order does not belong to the selected market and mode.")
        order = dict(json.loads(row["data"]), id=row["id"], key=row["market_key"])
        if active and (order["status"] != "open" or order["remaining_quantity"] <= 0):
            raise ValueError("This order has no open quantity remaining.")
        return order

    def _new_order(self, mode, key, side, quantity, unit_price, now, *, fee=0,
                   fee_estimated=False, placed_at=None, opening=False, note=""):
        record = self._insert("portfolio_orders", mode, key, {
            "side": side, "quantity": quantity, "filled_quantity": 0,
            "remaining_quantity": quantity, "unit_price": unit_price, "status": "open",
            "placed_at": placed_at or now, "last_repriced_at": None,
            "fees_paid": fee, "fee_estimated": fee_estimated, "opening": opening,
            "opening_fees_unknown": opening, "recorded_at": now, "note": note})
        self._fee(mode, key, fee, fee_estimated, now, "order_setup", order_id=record["id"], note=note)
        return record

    def _execution(self, mode, key, side, quantity, unit_price, body, now, *, order=None,
                   source="manual", mail_trade_id=None, default_tax_rate=None, fee=0, fee_estimated=False):
        filled_at = _time(body.get("filled_at"), "filled_at", now)
        if order and filled_at is not None and order.get("last_repriced_at") is not None and filled_at < order["last_repriced_at"]:
            raise ValueError("This fill predates the latest recorded repricing. Record fills before changing an order's price.")
        if order and filled_at is not None and filled_at + 1e-6 < order["placed_at"]:
            # Opening orders were already active at adoption; their real start
            # time is unknown, so do not apply this chronology gate to them.
            if not order.get("opening"):
                raise ValueError("The execution time precedes the recorded order placement.")
        gross = money(quantity * unit_price, "total trade value", positive=True)
        tax, tax_estimated = 0.0, False
        cost, unknown, allocations = None, 0, []
        known_margin, margin = None, None
        if side == "sell":
            if body.get("tax") not in (None, ""):
                tax = money(body["tax"], "tax")
                tax_estimated = _bool(body.get("tax_estimated"), "tax_estimated", False)
            else:
                tax_rate = self.store.settings(mode)["tax_rate"] if default_tax_rate is None else default_tax_rate
                tax, tax_estimated = gross * tax_rate, True
            if tax > gross:
                raise ValueError("Sale tax cannot exceed gross proceeds.")
            known_cost, unknown, allocations = self._consume(mode, key, quantity)
            cost = None if unknown else known_cost
            known_margin = (gross - tax) * (quantity - unknown) / quantity - known_cost
            margin = None if unknown else known_margin
        else:
            self._add_lot(mode, key, quantity, unit_price, now, "purchase")
            cost = gross
        record = self._insert("portfolio_executions", mode, key, {
            "side": side, "quantity": quantity, "unit_price": unit_price, "gross": gross,
            "tax": tax, "tax_estimated": tax_estimated, "fee": fee, "fee_estimated": fee_estimated,
            "cost_basis": cost, "unknown_cost_units": unknown, "realized_margin": margin,
            "realized_margin_known": known_margin, "filled_at": filled_at, "recorded_at": now,
            "order_id": order["id"] if order else None, "source": source,
            "mail_trade_id": mail_trade_id, "lot_allocations": allocations,
            "note": text_field(body.get("note"), "note", required=False, maximum=1000)})
        self._fee(mode, key, fee, fee_estimated, now, "execution_fee", execution_id=record["id"], note=record["note"])
        if order:
            order["filled_quantity"] += quantity
            order["remaining_quantity"] -= quantity
            if order["remaining_quantity"] == 0:
                order["status"] = "filled"
            self._save_record("portfolio_orders", order)
        return record

    def _market(self, mode, key, now):
        base = self._base(mode, key)
        position = self._stored_position(mode, key)
        lots = self._lots(mode, key)
        orders = self._records("portfolio_orders", mode, key)
        open_orders = [order for order in orders if order["status"] == "open"]
        executions = self._records("portfolio_executions", mode, key)
        sales = [execution for execution in executions if execution["side"] == "sell"]
        fees = self._records("portfolio_fees", mode, key)
        owned = sum(lot["remaining"] for lot in lots)
        unknown = sum(lot["remaining"] for lot in lots if lot["unit_cost"] is None)
        known_cost = sum(lot["remaining"] * lot["unit_cost"] for lot in lots if lot["unit_cost"] is not None)
        paid_fees = sum(fee["amount"] for fee in fees)
        known_margin = sum(execution["realized_margin_known"] or 0 for execution in sales)
        unmatched = sum(execution["unknown_cost_units"] for execution in sales)
        # Rolling seven-day logged execution rate. The denominator includes
        # unfilled waiting days, never just successful fills. A minimum full
        # day and three separately logged timed executions are required.
        window_start = max(base["started_at"], now - 7 * 86400)
        days = max(0.0, (now - window_start) / 86400)
        timed = [execution for execution in sales if execution["filled_at"] is not None
                 and window_start <= execution["filled_at"] <= now]
        timed_units = sum(execution["quantity"] for execution in timed)
        unknown_time = sum(execution["quantity"] for execution in sales if execution["filled_at"] is None)
        rate = timed_units / days if days >= 1 and len(timed) >= 3 else None
        estimated_tax_count = sum(bool(execution["tax_estimated"]) for execution in sales)
        estimated_fee_count = sum(bool(fee["estimated"]) for fee in fees)
        avg_cost = known_cost / owned if owned and not unknown else None
        result = dict(base, key=key, ledger_managed=True,
            owned_units=owned,
            listed_units=sum(order["remaining_quantity"] for order in open_orders if order["side"] == "sell"),
            open_buy_units=sum(order["remaining_quantity"] for order in open_orders if order["side"] == "buy"),
            avg_buy_price=avg_cost,
            own_sales_per_day=position.get("own_sales_per_day"),
            inventory_cost=None if unknown else known_cost,
            inventory_cost_known=known_cost, unknown_cost_units=unknown,
            fees_paid=paid_fees, estimated_fee_count=estimated_fee_count,
            estimated_tax_count=estimated_tax_count,
            gross_sales=sum(execution["gross"] for execution in sales),
            tax_paid=sum(execution["tax"] for execution in sales),
            realized_margin_known=known_margin,
            realized_pnl=None if unmatched else known_margin - paid_fees,
            pnl_after_recorded_fees_known=known_margin - paid_fees,
            unmatched_sale_units=unmatched,
            pnl_is_estimated=bool(estimated_tax_count or estimated_fee_count),
            reserved_silver=sum(order["remaining_quantity"] * order["unit_price"] for order in open_orders if order["side"] == "buy"),
            open_orders=len(open_orders), execution_sales_per_day=rate,
            execution_observation_days=days, timestamped_sale_units=timed_units,
            timestamped_sale_executions=len(timed), unknown_time_sale_units=unknown_time,
            execution_rate_note="Logged sales over elapsed tracking days; incomplete manual entry can understate turnover.")
        return result

    def _sync_position(self, mode, key, now):
        value = dict(self._stored_position(mode, key))
        value.update(self._market(mode, key, now))
        self.db.execute("INSERT INTO positions VALUES (?,?,?) ON CONFLICT(mode,market_key) DO UPDATE SET data=excluded.data",
                        (mode, key, _json(value)))

    def positions(self, mode=None, now=None):
        now = time.time() if now is None else now
        with self.store.lock:
            mode = self._mode(mode)
            keys = [row["market_key"] for row in self.db.execute("SELECT market_key FROM portfolio_markets WHERE mode=?", (mode,))]
            return {key: self._market(mode, key, now) for key in keys}

    def page(self, now=None):
        now = time.time() if now is None else now
        with self.store.lock:
            mode = self._mode()
            markets = list(self.positions(mode, now).values())
            orders = self._records("portfolio_orders", mode)
            executions = self._records("portfolio_executions", mode)
            fees = self._records("portfolio_fees", mode)
            transfers = self._records("portfolio_transfers", mode)
            summary = {name: sum(market[name] for market in markets) for name in (
                "owned_units", "reserved_silver", "inventory_cost_known", "unknown_cost_units",
                "gross_sales", "tax_paid", "fees_paid", "realized_margin_known",
                "pnl_after_recorded_fees_known", "unmatched_sale_units", "estimated_fee_count",
                "estimated_tax_count", "timestamped_sale_units", "unknown_time_sale_units")}
            summary.update(managed_markets=len(markets),
                open_orders=sum(order["status"] == "open" for order in orders),
                realized_pnl=None if summary["unmatched_sale_units"] else summary["pnl_after_recorded_fees_known"],
                pnl_is_estimated=bool(summary["estimated_fee_count"] or summary["estimated_tax_count"]))
            return {"mode": mode, "markets": markets, "orders": orders,
                    "executions": executions, "fees": fees, "transfers": transfers, "summary": summary,
                    "scope_notes": list(SCOPE_NOTES), "server_time": now}

    def export(self):
        with self.store.lock:
            result = self.page()
            mode = result["mode"]
            result["audit"] = [{"id": row["id"], "key": row["market_key"], "recorded_at": row["recorded_at"],
                                "action": row["action"], "content": json.loads(row["content"])}
                for row in self.db.execute("SELECT * FROM portfolio_audit WHERE mode=? ORDER BY id", (mode,))]
            result["lots"] = [dict(row) for row in self.db.execute("SELECT * FROM portfolio_lots WHERE mode=? ORDER BY id", (mode,))]
            result.update(format_version=1, exported_at=dt.datetime.now(dt.timezone.utc).isoformat())
            return result

    def action(self, payload, now=None):
        now = time.time() if now is None else now
        if not isinstance(payload, dict):
            raise ValueError("Portfolio action must be a JSON object.")
        key = text_field(payload.get("key"), "key", maximum=500)
        action = payload.get("action")
        if action not in ("adopt", "buy", "sell", "order", "fill", "reprice", "cancel", "fee", "reconcile", "transfer"):
            raise ValueError("Unknown portfolio action.")
        with self.store.lock:
            mode = self._mode()
            if payload.get("mode") is not None and payload["mode"] != mode:
                raise ValueError("The active mode changed. Refresh before logging to this portfolio.")
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                request_id, digest, duplicate = self._request(mode, payload)
                if duplicate:
                    return duplicate
                if action == "adopt":
                    result = self._adopt(mode, key, payload, now)
                else:
                    self._revision(mode, key, payload)
                    result = self._mutate(mode, key, action, payload, now)
                    result["revision"] = self._bump(mode, key, now)
                self._audit(mode, key, now, action, payload)
                result.update(ok=True, key=key, mode=mode)
                return self._finish_request(mode, request_id, digest, result, now)

    def _adopt(self, mode, key, body, now):
        if self.is_managed(key, mode):
            raise ValueError("This market is already ledger-managed.")
        market = next((market for market in self.store.markets(mode, now) if market["key"] == key), None)
        if market is None:
            market = _unobserved_energy_market(key)
        if market is None:
            raise ValueError("Select a market in the active dataset before starting tracking.")
        position = self._stored_position(mode, key)
        owned = whole_number(position.get("owned_units", 0), "owned_units")
        listed = whole_number(position.get("listed_units", 0), "listed_units")
        pending = whole_number(position.get("open_buy_units", 0), "open_buy_units")
        expected = tuple(whole_number(body.get("expected_" + name), "expected_" + name)
                         for name in ("owned_units", "listed_units", "open_buy_units"))
        if expected != (owned, listed, pending):
            raise ValueError("Inventory or open orders changed since this form was opened. Refresh and review again.")
        if listed > owned:
            raise ValueError("Listed inventory cannot exceed owned inventory.")
        buy_price = money(body.get("buy_order_price"), "buy_order_price", positive=True) if pending else None
        sell_price = money(body.get("sell_order_price"), "sell_order_price", positive=True) if listed else None
        raw_cost = position.get("avg_buy_price")
        cost = None if raw_cost in (None, "") else money(raw_cost, "avg_buy_price")
        if "expected_avg_buy_price" in body:
            expected_cost = None if body["expected_avg_buy_price"] in (None, "") else money(body["expected_avg_buy_price"], "expected_avg_buy_price")
            if expected_cost != cost:
                raise ValueError("Acquisition cost changed since this form was opened. Refresh and review again.")
        base = {"key": key, "revision": 1, "started_at": now, "updated_at": now,
                "item_name": market.get("item_name", market.get("item_id", key)),
                "server": market.get("server"), "city": market.get("city"),
                "city_id": market.get("city_id"), "item_id": market.get("item_id"),
                "quality": market.get("quality"), "enchantment": market.get("enchantment"),
                "opening_fees_unknown": bool(owned or listed or pending), "reconciliation_count": 0}
        self.db.execute("INSERT INTO portfolio_markets VALUES (?,?,?)", (mode, key, _json(base)))
        self._add_lot(mode, key, owned, cost, now, "opening_inventory")
        order_ids = []
        for side, quantity, price in (("buy", pending, buy_price), ("sell", listed, sell_price)):
            if quantity:
                order_ids.append(self._new_order(mode, key, side, quantity, price, now, opening=True)["id"])
        self._sync_position(mode, key, now)
        return {"revision": 1, "order_ids": order_ids, "adopted": True}

    def _mutate(self, mode, key, action, body, now):
        state = self._market(mode, key, now)
        note = text_field(body.get("note"), "note", required=False, maximum=1000)
        if action == "transfer":
            return self._transfer(mode, key, body, now, state=state, note=note)
        if action in ("buy", "sell", "order"):
            quantity = whole_number(body.get("quantity"), "quantity", minimum=1)
            price = money(body.get("unit_price"), "unit_price", positive=True)
            if action == "order":
                side = body.get("side")
                if side not in ("buy", "sell"):
                    raise ValueError("Order side must be buy or sell.")
                if side == "sell" and quantity > state["owned_units"] - state["listed_units"]:
                    raise ValueError("A sell order cannot reserve more than your available unlisted inventory.")
                fee, estimated = self._fee_input(body, default=quantity * price * self.store.settings(mode)["setup_fee"], default_estimated=True)
                placed = _time(body.get("placed_at"), "placed_at", now, default=now)
                order = self._new_order(mode, key, side, quantity, price, now, fee=fee,
                                        fee_estimated=estimated, placed_at=placed, note=note)
                return {"order_id": order["id"]}
            if action == "sell" and quantity > state["owned_units"] - state["listed_units"]:
                raise ValueError("An immediate sale can use only unlisted inventory. Log a fill against the sell order for listed stock.")
            fee, estimated = self._fee_input(body)
            execution = self._execution(mode, key, action, quantity, price, body, now, fee=fee, fee_estimated=estimated)
            return {"execution_id": execution["id"]}
        if action in ("fill", "reprice", "cancel"):
            order = self._order(mode, key, body.get("order_id"))
            if action == "fill":
                quantity = whole_number(body.get("quantity"), "quantity", minimum=1)
                if quantity > order["remaining_quantity"]:
                    raise ValueError("Fill quantity exceeds the order's remaining quantity.")
                execution = self._execution(mode, key, order["side"], quantity, order["unit_price"], body, now, order=order)
                return {"execution_id": execution["id"], "order_id": order["id"]}
            if action == "reprice":
                price = money(body.get("unit_price"), "unit_price", positive=True)
                if price == order["unit_price"]:
                    raise ValueError("The new price is unchanged. No repricing fee was recorded.")
                fee, estimated = self._fee_input(body, default=order["remaining_quantity"] * price * self.store.settings(mode)["setup_fee"], default_estimated=True)
                order.update(unit_price=price, last_repriced_at=now,
                             fees_paid=order["fees_paid"] + fee,
                             fee_estimated=order["fee_estimated"] or estimated)
                self._fee(mode, key, fee, estimated, now, "reprice", order_id=order["id"], note=note)
            else:
                order.update(status="cancelled", cancelled_at=now,
                             cancelled_quantity=order["remaining_quantity"], remaining_quantity=0)
            self._save_record("portfolio_orders", order)
            return {"order_id": order["id"]}
        if action == "fee":
            amount = money(body.get("amount"), "amount", positive=True)
            estimated = _bool(body.get("fee_estimated"), "fee_estimated")
            fee = self._fee(mode, key, amount, estimated, now, "manual", note=note)
            return {"fee_id": fee["id"]}
        if action == "reconcile":
            if state["open_orders"]:
                raise ValueError("Resolve all open orders before correcting stock, so reservations cannot be orphaned.")
            quantity = whole_number(body.get("owned_units"), "owned_units")
            cost = None if body.get("avg_buy_price") in (None, "") else money(body["avg_buy_price"], "avg_buy_price")
            reason = text_field(body.get("reason"), "reason", maximum=1000)
            self.db.execute("UPDATE portfolio_lots SET remaining=0 WHERE mode=? AND market_key=?", (mode, key))
            self._add_lot(mode, key, quantity, cost, now, "reconciliation")
            base = self._base(mode, key)
            base["reconciliation_count"] += 1
            base["last_reconciliation_reason"] = reason
            self._write_base(mode, key, base)
            return {"reconciled": True}
        raise ValueError("Unknown portfolio action.")

    def _transfer(self, mode, key, body, now, *, state, note):
        """Move owned unlisted lots atomically; caller owns the transaction."""
        destination_key = text_field(body.get("destination_key"), "destination_key", maximum=500)
        destination = self._base(mode, destination_key)
        if destination_key == key or destination.get("city_id") == state.get("city_id"):
            raise ValueError("Choose a different destination city for this transfer.")
        identity = ("server", "item_id", "quality", "enchantment")
        if tuple(state.get(field) for field in identity) != tuple(destination.get(field) for field in identity):
            raise ValueError("A transfer must keep the same server, item, quality and enchantment.")
        expected = whole_number(body.get("expected_destination_revision"),
                                "expected_destination_revision", minimum=1)
        if destination["revision"] != expected:
            raise ValueError("Destination portfolio changed since this form was opened. Refresh both cities and review again.")
        quantity = whole_number(body.get("quantity"), "quantity", minimum=1)
        if quantity > state["owned_units"] - state["listed_units"]:
            raise ValueError("A transfer can use only owned, unlisted units. Cancel the relevant sell order in Albion and log its cancellation first.")
        if body.get("travel_fee") in (None, ""):
            raise ValueError("Enter travel_fee for the completed trip; enter zero if no travel fee was charged.")
        travel_fee, estimated = self._fee_input(body, field="travel_fee")
        lots = self._lots(mode, key)
        if sum(lot["remaining"] for lot in lots) < quantity:
            raise ValueError("The transfer exceeds recorded stock. Nothing was changed.")

        record = self._insert("portfolio_transfers", mode, key, {
            "source_key": key, "destination_key": destination_key,
            "source_city": state.get("city"), "source_city_id": state.get("city_id"),
            "destination_city": destination.get("city"), "destination_city_id": destination.get("city_id"),
            "server": state.get("server"), "item_id": state.get("item_id"),
            "quality": state.get("quality"), "enchantment": state.get("enchantment"),
            "quantity": quantity, "recorded_at": now, "travel_fee": travel_fee,
            "fee_estimated": estimated, "note": note, "lot_allocations": []})
        left, known_cost, unknown = quantity, 0.0, 0
        allocations = []
        for lot in lots:
            if left == 0:
                break
            taken = min(left, lot["remaining"])
            self.db.execute("UPDATE portfolio_lots SET remaining=remaining-? WHERE id=?", (taken, lot["id"]))
            destination_lot_id = self._add_lot(mode, destination_key, taken, lot["unit_cost"],
                lot["created_at"], lot["source"], origin_lot_id=lot["origin_lot_id"],
                parent_lot_id=lot["id"], transfer_id=record["id"])
            allocations.append({"source_lot_id": lot["id"], "destination_lot_id": destination_lot_id,
                "origin_lot_id": lot["origin_lot_id"], "quantity": taken,
                "unit_cost": lot["unit_cost"], "acquired_at": lot["created_at"]})
            if lot["unit_cost"] is None:
                unknown += taken
            else:
                known_cost += taken * lot["unit_cost"]
            left -= taken
        fee = self._fee(mode, key, travel_fee, estimated, now, "travel",
                        transfer_id=record["id"], note=note)
        record.update(lot_allocations=allocations, cost_basis_known=known_cost,
                      cost_basis=None if unknown else known_cost, unknown_cost_units=unknown,
                      fee_id=fee["id"] if fee else None)
        self._save_record("portfolio_transfers", record)
        destination_revision = self._bump(mode, destination_key, now)
        self._audit(mode, destination_key, now, "transfer_in", {
            "transfer_id": record["id"], "source_key": key, "destination_key": destination_key,
            "quantity": quantity, "lot_allocations": allocations,
            "travel_fee_expensed_at_source": travel_fee})
        return {"transfer_id": record["id"], "destination_key": destination_key,
                "destination_revision": destination_revision, "quantity": quantity,
                "travel_fee": travel_fee}

    def review_trade(self, body, now=None):
        """Atomically create or link a single sale execution to a private mail.

        Called by TradeLedger.review before it opens its legacy transaction.
        A mail and an already recorded manual sale cannot both reduce stock.
        """
        now = time.time() if now is None else now
        record_id = whole_number(body.get("id"), "id", minimum=1, maximum=2**63 - 1)
        action = body.get("action")
        if action not in ("record_execution", "link_execution"):
            raise ValueError("Unknown portfolio trade-review action.")
        with self.store.lock:
            if self.store.mode != "live":
                raise ValueError("Private sale reviews are available only in live mode.")
            if body.get("mode") not in (None, "live"):
                raise ValueError("The active mode changed. Refresh before reviewing this sale.")
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                request_id, digest, duplicate = self._request("live", body, "trade_review")
                if duplicate:
                    return duplicate
                row = self.db.execute("SELECT * FROM private_trades WHERE id=?", (record_id,)).fetchone()
                if row is None:
                    raise ValueError("Unknown trade record.")
                record = self.store.trades._record(row)
                if record["type"] != "sale" or record["conflict"]:
                    raise ValueError("Only unconflicted sale notifications can be linked to an execution.")
                if record["status"] != "pending":
                    raise ValueError("This mail is already accounted for. It cannot create or link another execution.")
                if action == "link_execution":
                    execution_id = whole_number(body.get("execution_id"), "execution_id", minimum=1, maximum=2**63 - 1)
                    found = self.db.execute("SELECT id,market_key,data FROM portfolio_executions WHERE id=? AND mode='live'",
                                            (execution_id,)).fetchone()
                    if found is None:
                        raise ValueError("Unknown live execution.")
                    execution = dict(json.loads(found["data"]), id=found["id"], key=found["market_key"])
                    key = execution["key"]
                    if execution["side"] != "sell" or execution.get("mail_trade_id") is not None:
                        raise ValueError("Select an unlinked sale execution.")
                else:
                    key = text_field(body.get("market_key"), "market_key", maximum=500)
                    execution = None
                base = self._base("live", key)
                if (base["server"], base["city_id"], base["item_id"]) != (record["server"], record["city_id"], record["item_id"]):
                    raise ValueError("The execution market must have exactly the same server, city and item as this mail.")
                if action == "link_execution":
                    if execution["quantity"] != record["quantity"] or not math.isclose(execution["unit_price"], record["unit_price"], rel_tol=0, abs_tol=1e-8):
                        raise ValueError("The execution quantity and price must exactly match this mail. Aggregate or partial matches need separate reconciliation.")
                    # Explicitly choose one existing execution. No position,
                    # cost lot, fee or P&L changes occur in this branch.
                    execution["mail_trade_id"] = record_id
                    self._save_record("portfolio_executions", execution)
                    application = {"execution_id": execution["id"], "linked_existing": True,
                                   "quantity": record["quantity"], "applied_at": now}
                    revision = self._bump("live", key, now)
                else:
                    self._revision("live", key, body)
                    state = self._market("live", key, now)
                    expected_owned = whole_number(body.get("expected_owned_units"), "expected_owned_units")
                    expected_listed = whole_number(body.get("expected_listed_units"), "expected_listed_units")
                    if (expected_owned, expected_listed) != (state["owned_units"], state["listed_units"]):
                        raise ValueError("Inventory changed since you reviewed it. Refresh the holdings and confirm again.")
                    removed = whole_number(body.get("remove_listed_units"), "remove_listed_units")
                    order = self._order("live", key, body["order_id"]) if body.get("order_id") not in (None, "") else None
                    if order:
                        if order["side"] != "sell" or order["unit_price"] != record["unit_price"]:
                            raise ValueError("Select a sell order with this mail's exact unit price.")
                        if record["quantity"] > order["remaining_quantity"] or removed != record["quantity"]:
                            raise ValueError("The order must cover the complete mail quantity and remove that quantity from listed units.")
                    elif removed != 0 or record["quantity"] > state["owned_units"] - state["listed_units"]:
                        raise ValueError("Without a sell order, the mail can use only available unlisted units and remove zero listed units.")
                    execution = self._execution("live", key, "sell", record["quantity"], record["unit_price"], body, now,
                        order=order, source="private_mail", mail_trade_id=record_id, default_tax_rate=record["tax_rate"])
                    revision = self._bump("live", key, now)
                    after = self._market("live", key, now)
                    application = {"owned_before": state["owned_units"], "listed_before": state["listed_units"],
                        "owned_after": after["owned_units"], "listed_after": after["listed_units"],
                        "quantity": record["quantity"], "removed_from_listed": removed,
                        "applied_at": now, "execution_id": execution["id"], "linked_existing": False}
                record.update(status="applied", market_key=key, quality=base["quality"],
                    inventory_applied_at=now if action == "record_execution" else None,
                    application=application, execution_id=execution["id"], accounting_action=action)
                self.store.trades._save_record(record_id, record)
                self.store.trades._audit(record_id, now, action, action, application)
                self._audit("live", key, now, action, {"mail_trade_id": record_id, **application})
                response = {"ok": True, "id": record_id, "status": "applied", "execution_id": execution["id"],
                            "application": application, "revision": revision}
                return self._finish_request("live", request_id, digest, response, now)
