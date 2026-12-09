"""Exercise the private sales flow over real localhost HTTP with synthetic data.

No game account, external service, or existing user database is touched.
"""
import unittest
from contextlib import contextmanager
import copy
import json
import math
from pathlib import Path
import tempfile
import threading
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from siphoned.arb import ENERGY_ID
from siphoned.server import Store, make_server, market_key


@contextmanager
def served():
    with tempfile.TemporaryDirectory(prefix="albion_quant_http_") as directory:
        store = Store(Path(directory))
        httpd = make_server(store, 0)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{httpd.server_port}"

        def request(path, body=None, expected=200):
            headers = {"Content-Type": "application/json"} if body is not None else {}
            data = json.dumps(body).encode() if body is not None else None
            try:
                with urlopen(Request(base + path, data=data, headers=headers), timeout=5) as response:
                    status, payload = response.status, json.load(response)
            except HTTPError as error:
                status, payload = error.code, json.load(error)
            assert status == expected, (path, status, payload)
            return payload

        try:
            yield request
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=5)
            store.close()


def run():
    with served() as request:
        def position():
            return request("/api/state")["rows"][0]["position"]

        key = market_key("west", "3008", "T4_BAG", 1, 0)
        orders = {"Orders": [
            {"Id": 101, "ItemTypeId": "T4_BAG", "LocationId": "3008",
             "QualityLevel": 1, "EnchantmentLevel": 0, "AuctionType": "request",
             "UnitPriceSilver": 100 * 10000, "Amount": 50},
            {"Id": 102, "ItemTypeId": "T4_BAG", "LocationId": "3008",
             "QualityLevel": 1, "EnchantmentLevel": 0, "AuctionType": "offer",
             "UnitPriceSilver": 150 * 10000, "Amount": 50},
        ]}
        sale = {
            "CharacterId": "00000000-0000-4000-8000-000000000001",
            "CharacterName": "Synthetic Test Character",
            "NotificationType": "SalesNotification",
            "Notification": {"Id": 7001, "ItemTypeId": "T4_BAG", "LocationId": "3008",
                             "Amount": 3, "UnitPriceSilver": 149,
                             "TotalAfterTaxes": 99999999, "Expires": "2030-01-01T00:00:00Z"},
        }
        request("/api/settings", {"bankroll": 1000000, "free_silver": 1000000, "tax_rate": .04})
        request("/ingest/west/marketorders.ingest", orders)
        request("/api/position", {"key": key, "owned_units": 10, "listed_units": 8,
                                  "open_buy_units": 0, "avg_buy_price": 100, "own_sales_per_day": 20})
        before = request("/api/state")
        assert before["rows"][0]["buy_qty"] == 10

        # The -p destination also gets public copies; it must discard these.
        request("/private/west/marketorders.ingest", orders)
        after_copy = request("/api/state")
        assert after_copy["stats"]["orders_received"] == before["stats"]["orders_received"]
        assert after_copy["rows"][0]["bid_seen"] == before["rows"][0]["bid_seen"]

        request("/private/west/marketnotifications", sale)
        ledger = request("/api/trades?limit=50&offset=0")
        assert ledger["total"] == 1
        trade = ledger["trades"][0]
        assert trade["status"] == "pending"
        assert trade["unit_price"] == 149 and trade["gross"] == 447
        assert math.isclose(trade["estimated_net"], 429.12, abs_tol=.001)
        assert position()["owned_units"] == 10  # Receipt never changes inventory.

        # Re-read, including after a tax setting change: same sale, first tax snapshot.
        request("/api/settings", {"tax_rate": .08})
        request("/private/west/marketnotifications", sale)
        ledger = request("/api/trades")
        assert ledger["total"] == 1 and ledger["stats"]["duplicate_count"] == 1
        assert math.isclose(ledger["trades"][0]["estimated_net"], 429.12, abs_tol=.001)
        request("/api/settings", {"tax_rate": .04})

        review = {"id": trade["id"], "action": "apply_inventory", "market_key": key,
                  "remove_listed_units": 3, "expected_owned_units": 10, "expected_listed_units": 8}
        stale = dict(review, expected_owned_units=9)
        request("/api/trades/review", stale, expected=400)
        assert position()["owned_units"] == 10
        request("/api/trades/review", review)
        request("/api/trades/review", review)  # Retried request must be harmless.
        updated = request("/api/state")
        assert updated["rows"][0]["position"]["owned_units"] == 7
        assert updated["rows"][0]["position"]["listed_units"] == 5
        assert updated["rows"][0]["buy_qty"] == 13
        assert updated["settings"]["free_silver"] == 1000000

        accounted = copy.deepcopy(sale)
        accounted["Notification"]["Id"] = 7002
        request("/private/west/marketnotifications", accounted)
        record = next(t for t in request("/api/trades")["trades"] if str(t["mail_id"]) == "7002")
        request("/api/trades/review", {"id": record["id"], "action": "record_only"})
        assert position()["owned_units"] == 7

        # Captures remain live while the demo UI reveals no personal records.
        request("/api/mode", {"mode": "demo"})
        background = copy.deepcopy(sale)
        background["Notification"]["Id"] = 7003
        request("/private/west/marketnotifications", background)
        demo = request("/api/trades")
        assert demo["mode"] == "demo" and demo["trades"] == [] and demo["total"] == 0
        request("/api/trades/review", {"id": record["id"], "action": "record_only"}, expected=400)
        request("/api/mode", {"mode": "live"})
        final = request("/api/trades")
        assert final["total"] == 3
        exported = request("/api/trades/export")
        assert len(exported["trades"]) == 3
        assert position()["owned_units"] == 7


def run_upstream_energy_mail():
    """The exact JSON shape albiondata-client posts for a read sell-order mail."""
    with served() as request:
        request("/api/arb/settings", {"server": "europe"})
        key = market_key("europe", "7", ENERGY_ID, 1, 0)
        request("/api/arb/position", {"key": key, "owned_units": 10, "listed_units": 0,
                                      "open_buy_units": 0, "avg_buy_price": 100})
        adopted = request("/api/arb/action", {
            "action": "adopt", "key": key, "request_id": "adopt-thetford", "expected_owned_units": 10,
            "expected_listed_units": 0, "expected_open_buy_units": 0, "expected_avg_buy_price": 100})
        # lib.MarketNotificationUpload: blank character until the client sees a
        # join, the mail's raw game location, and a price already divided by 10000.
        upstream = {"CharacterId": "", "CharacterName": "", "NotificationType": "SalesNotification",
                    "Notification": {"Id": 4242, "ItemTypeId": ENERGY_ID, "LocationId": "0007",
                                     "Amount": 3, "Expires": "2026-11-25T12:00:00Z",
                                     "UnitPriceSilver": 150, "TotalAfterTaxes": 436.5}}
        request("/private/current/marketnotifications", upstream)
        trades = request("/api/trades")["trades"]
        assert len(trades) == 1
        trade = trades[0]
        assert (trade["server"], trade["city_id"], trade["city"]) == ("europe", "7", "Thetford")
        assert (trade["item_id"], trade["quantity"], trade["unit_price"], trade["status"]) == (ENERGY_ID, 3, 150, "pending")
        review = {"id": trade["id"], "action": "record_execution", "request_id": "review-4242",
                  "market_key": key, "expected_revision": adopted["revision"], "expected_owned_units": 10,
                  "expected_listed_units": 0, "remove_listed_units": 0, "tax": 0}
        first = request("/api/arb/mail-review", review)
        assert request("/api/arb/mail-review", review)["duplicate"]
        request("/api/arb/mail-review", dict(review, request_id="review-again"), expected=400)
        # Re-reading the mail after the client learns the character is the same sale.
        named = copy.deepcopy(upstream)
        named.update(CharacterId="00000000-0000-4000-8000-000000000002", CharacterName="Synthetic")
        assert request("/private/current/marketnotifications", named)["duplicate"]
        assert request("/api/trades")["total"] == 1
        portfolio = request("/api/portfolio")
        market = next(row for row in portfolio["markets"] if row["key"] == key)
        assert (market["owned_units"], market["realized_pnl"]) == (7, 150)
        assert [row["id"] for row in portfolio["executions"]] == [first["execution_id"]]


class HttpFlowTest(unittest.TestCase):
    def test_flow_over_localhost_http(self):
        run()

    def test_upstream_energy_mail_over_current_route(self):
        run_upstream_energy_mail()


if __name__ == "__main__":
    unittest.main()
