"""Exercise the trade ledger and live diagnostics through real localhost HTTP.

Uses only synthetic records in a temporary database, never a game account or
the user's saved portfolio. Run: python verify_portfolio_http.py
"""
import unittest
import copy
import json
import math
from pathlib import Path
import tempfile
import threading
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from siphoned.server import Store, make_server, market_key


def run():
    with tempfile.TemporaryDirectory(prefix="albion_quant_portfolio_http_") as directory:
        store = Store(Path(directory))
        httpd = make_server(store, 0)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{httpd.server_port}"
        sequence = 0
        key = market_key("west", "3008", "T4_BAG", 1, 0)

        def request(path, body=None, expected=200):
            headers = {"Content-Type": "application/json"} if body is not None else {}
            data = json.dumps(body).encode() if body is not None else None
            try:
                with urlopen(Request(base + path, data=data, headers=headers), timeout=10) as response:
                    status, payload = response.status, json.load(response)
            except HTTPError as error:
                status, payload = error.code, json.load(error)
            assert status == expected, (path, status, payload)
            return payload

        def page():
            return request("/api/portfolio")

        def market():
            return next(m for m in page()["markets"] if m["key"] == key)

        def action(name, **values):
            nonlocal sequence
            sequence += 1
            payload = {"action": name, "key": key, "mode": "live",
                       "request_id": f"http-action-{sequence}", **values}
            if name != "adopt":
                payload.setdefault("expected_revision", market()["revision"])
            return request("/api/portfolio/action", payload), payload

        def sale_mail(mail_id, quantity, price):
            payload = {
                "CharacterId": "00000000-0000-4000-8000-000000000001",
                "CharacterName": "Synthetic Ledger Test",
                "NotificationType": "SalesNotification",
                "Notification": {"Id": mail_id, "ItemTypeId": "T4_BAG", "LocationId": "3008",
                                 "Amount": quantity, "UnitPriceSilver": price,
                                 "TotalAfterTaxes": 99999999},
            }
            response = request("/private/west/marketnotifications", payload)
            return response["id"], payload

        orders = {"Orders": [
            {"Id": 101, "ItemTypeId": "T4_BAG", "LocationId": "3008",
             "QualityLevel": 1, "EnchantmentLevel": 0, "AuctionType": "request",
             "UnitPriceSilver": 100 * 10000, "Amount": 50},
            {"Id": 102, "ItemTypeId": "T4_BAG", "LocationId": "3008",
             "QualityLevel": 1, "EnchantmentLevel": 0, "AuctionType": "offer",
             "UnitPriceSilver": 150 * 10000, "Amount": 50},
        ]}
        try:
            baseline = request("/api/diagnostics")
            assert baseline["public"]["order_messages"] == 0
            request("/api/settings", {"bankroll": 1000000, "free_silver": 900000, "tax_rate": .04})
            request("/ingest/west/marketorders.ingest", orders)
            request("/api/position", {"key": key, "owned_units": 10, "listed_units": 4,
                                      "open_buy_units": 2, "avg_buy_price": 100, "own_sales_per_day": 20})
            result, adopted = action("adopt", expected_owned_units=10, expected_listed_units=4,
                                     expected_open_buy_units=2, expected_avg_buy_price=100,
                                     buy_order_price=100, sell_order_price=150)
            assert len(result["order_ids"]) == 2
            request("/api/portfolio/action", adopted)  # Idempotent even after the market is managed.
            opening_orders = page()["orders"]
            sell_id = next(o["id"] for o in opening_orders if o["side"] == "sell")
            old_buy_id = next(o["id"] for o in opening_orders if o["side"] == "buy")
            assert market()["reserved_silver"] == 200
            assert market()["inventory_cost"] == 1000
            assert market()["opening_fees_unknown"] is True

            request("/api/position", {"key": key, "owned_units": 99}, expected=400)
            request("/api/position", {"key": key, "own_sales_per_day": 12})
            assert market()["owned_units"] == 10
            assert market()["own_sales_per_day"] == 12

            result, bought = action("buy", quantity=3, unit_price=110, fee=5, filled_at=time.time())
            request("/api/portfolio/action", bought)
            request("/api/portfolio/action", dict(bought, quantity=4), expected=400)
            assert market()["owned_units"] == 13
            assert market()["fees_paid"] == 5
            assert market()["inventory_cost"] == 1330
            new_buy, _ = action("order", side="buy", quantity=5, unit_price=90, fee=10)
            assert market()["open_buy_units"] == 7 and market()["reserved_silver"] == 650
            action("fill", order_id=new_buy["order_id"], quantity=2, filled_at=time.time())
            assert market()["owned_units"] == 15 and market()["open_buy_units"] == 5
            assert market()["inventory_cost"] == 1510

            # Two different fee-incurring order operations, then two partial sales.
            action("fill", order_id=sell_id, quantity=2, tax=12, filled_at=time.time())
            assert market()["owned_units"] == 13 and market()["listed_units"] == 2
            assert market()["realized_margin_known"] == 88
            reprice, reprice_body = action("reprice", order_id=sell_id, unit_price=145, fee=7)
            request("/api/portfolio/action", reprice_body)
            assert market()["fees_paid"] == 22
            trade_id, mail = sale_mail(7101, 2, 145)
            request("/api/settings", {"tax_rate": .08})
            state = market()
            review = {"id": trade_id, "action": "record_execution", "market_key": key,
                      "mode": "live", "order_id": sell_id, "remove_listed_units": 2,
                      "expected_owned_units": 13, "expected_listed_units": 2,
                      "expected_revision": state["revision"], "request_id": "http-mail-book"}
            request("/api/trades/review", dict(review, request_id="http-stale-review",
                                              expected_owned_units=12), expected=400)
            assert market()["owned_units"] == 13
            request("/api/trades/review", review)
            request("/api/trades/review", review)
            request("/private/west/marketnotifications", mail)
            state = market()
            assert state["owned_units"] == 11 and state["listed_units"] == 0
            assert state["inventory_cost"] == 1110
            assert math.isclose(state["realized_pnl"], 144.4, abs_tol=1e-8)
            execution = next(e for e in page()["executions"] if e["mail_trade_id"] == trade_id)
            assert math.isclose(execution["tax"], 11.6, abs_tol=1e-8)  # Original 4%, not current 8%.
            assert execution["filled_at"] is None
            assert state["execution_sales_per_day"] is None

            # A later mail can link an existing sale without adding another sale.
            sold, _ = action("sell", quantity=1, unit_price=160, tax=6.4, fee=2, filled_at=time.time())
            assert math.isclose(market()["realized_pnl"], 196, abs_tol=1e-8)
            linked_id, _ = sale_mail(7102, 1, 160)
            snapshot = copy.deepcopy(market())
            link = {"id": linked_id, "action": "link_execution", "execution_id": sold["execution_id"],
                    "mode": "live", "request_id": "http-mail-link"}
            request("/api/trades/review", link)
            request("/api/trades/review", link)
            assert market()["owned_units"] == snapshot["owned_units"]
            assert market()["realized_pnl"] == snapshot["realized_pnl"]
            request("/api/trades/review", {"id": linked_id, "action": "record_only"}, expected=400)

            # Cancelling releases principal, never refunds paid fees.
            action("cancel", order_id=new_buy["order_id"])
            assert market()["reserved_silver"] == 200
            action("cancel", order_id=old_buy_id)
            assert market()["reserved_silver"] == 0
            assert market()["fees_paid"] == 24
            portfolio = page()
            assert portfolio["summary"]["open_orders"] == 0
            state = request("/api/state")
            assert state["settings"]["free_silver"] == 900000  # No escrow double deduction.
            assert state["portfolio_summary"]["realized_pnl"] == portfolio["summary"]["realized_pnl"]
            assert state["rows"][0]["position"]["ledger_managed"] is True
            assert "estimated_silver_per_day" in state["rows"][0]

            # Capture diagnostics must reflect accepted live traffic, not UI/demo activity.
            diagnostics = request("/api/diagnostics")
            request("/private/west/marketorders.ingest", orders)
            assert request("/api/diagnostics")["public"] == diagnostics["public"]
            request("/api/mode", {"mode": "demo"})
            assert page()["markets"] == [] and page()["orders"] == []
            request("/api/portfolio/action", bought, expected=400)
            request("/ingest/west/marketorders.ingest", orders)
            during_demo = request("/api/diagnostics")
            assert during_demo["mode"] == "demo" and during_demo["capture_mode"] == "live"
            assert during_demo["public"]["order_messages"] == diagnostics["public"]["order_messages"] + 1
            request("/api/mode", {"mode": "live"})
            assert market()["owned_units"] == 10
            exported = request("/api/portfolio/export")
            assert len(exported["executions"]) == 5 and exported["audit"] and exported["lots"]
            assert len(request("/api/trades/export")["trades"]) == 2
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=5)
            store.close()


class HttpFlowTest(unittest.TestCase):
    def test_flow_over_localhost_http(self):
        run()


if __name__ == "__main__":
    unittest.main()
