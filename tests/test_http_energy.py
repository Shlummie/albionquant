"""End-to-end synthetic Energy workflow on actual localhost HTTP.

Creates only a temporary database. No game account or public API is contacted.
"""
import unittest
import json
from pathlib import Path
import tempfile
import threading
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from siphoned.server import Store, make_server, market_key
from siphoned.arb import ENERGY_ID
from test_receiver import order
from test_trades import notification


def run():
    checks = 0
    with tempfile.TemporaryDirectory(prefix="siphoned_http_") as directory:
        store = Store(Path(directory))
        # Simulate a user upgrading with saved finances and unrelated records.
        store.set_settings({"bankroll": 1000000, "free_silver": 900000, "premium": False})
        httpd = make_server(store, 0)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{httpd.server_port}"
        serial = 0

        def req(path, body=None, expected=200):
            nonlocal checks
            data = None if body is None else json.dumps(body).encode()
            request = Request(base + path, data=data,
                              headers={"Content-Type": "application/json"} if data else {})
            try:
                with urlopen(request, timeout=10) as response:
                    status, payload = response.status, json.load(response)
            except HTTPError as error:
                status, payload = error.code, json.load(error)
            assert status == expected, (path, status, payload)
            checks += 1
            return payload

        def state():
            return req("/api/arb/state")

        def city(key):
            return next(row for row in state()["cities"] if row["key"] == key)

        def act(action, key, **fields):
            nonlocal serial
            serial += 1
            body = {"action": action, "key": key, "request_id": f"energy-test-{serial}", **fields}
            if action != "adopt":
                body.setdefault("expected_revision", city(key)["position"]["revision"])
            return req("/api/arb/action", body), body

        try:
            initial = state()
            assert len(initial["cities"]) == 6 and not initial["best_route"]
            assert {row["city_id"] for row in initial["cities"]} == {"2004", "4002", "1002", "3008", "7", "5003"}
            assert len(initial["routes"]) == len({row["id"] for row in initial["routes"]}) == 108
            assert sum(row["same_city"] for row in initial["routes"]) == 18
            assert initial["settings"]["bankroll"] == 1000000
            assert initial["settings"]["tax_rate"] == .08
            assert initial["connection"]["status"] == "waiting"
            req("/api/arb/settings", {"premium": True, "target_roi": 0,
                "reserve_fraction": 0, "route_mode": "instant", "travel_cost": 10})
            source = market_key("west", "2004", ENERGY_ID, 1, 0)
            destination = market_key("west", "1002", ENERGY_ID, 1, 0)
            unobserved = market_key("west", "5003", ENERGY_ID, 1, 0)
            payload = {"Orders": [
                order("request", 90, 50, ENERGY_ID, "2004", 1),
                order("offer", 100, 30, ENERGY_ID, "2004", 2),
                order("offer", 10000, 9999, ENERGY_ID, "2004", 3),
                order("request", 125, 20, ENERGY_ID, "1002", 4),
                order("request", 60, 9999, ENERGY_ID, "1002", 5),
                order("offer", 140, 80, ENERGY_ID, "1002", 6),
                order("request", 1, 100000, "T4_BAG", "3008", 7),
                order("offer", 1000000, 100000, "T4_BAG", "3008", 8)]}
            req("/ingest/west/marketorders.ingest", payload)
            current = state()
            route = current["best_route"]
            assert (route["source_key"], route["destination_key"], route["quantity"]) == (source, destination, 20), route
            assert route["same_city"] is False and route["travel_cost"] == 10
            assert route["buy_setup_fee"] == route["sell_setup_fee"] == 0
            assert abs(route["profit"] - 390) < 1e-8
            assert abs(route["buffered_profit"] - 340) < 1e-8
            assert all(row["item_id"] == ENERGY_ID for row in current["cities"])
            # One city's maker spread is usable even when the saved allowance
            # makes travel unattractive. Planning cannot create a transfer.
            req("/ingest/west/marketorders.ingest", {"Orders": [
                order("offer", 150, 30, ENERGY_ID, "2004", 9)]})
            req("/api/arb/position", {"key": source, "own_sales_per_day": 20})
            req("/api/arb/settings", {"route_mode": "maker", "travel_cost": 100000})
            local_state = state()
            local = local_state["best_route"]
            assert local["same_city"] is True
            assert (local["source_key"], local["destination_key"], local["quantity"]) == (source, source, 10)
            assert (local["buy_price"], local["sell_price"], local["travel_cost"]) == (91, 149, 0)
            assert abs(local["buy_setup_fee"] - 22.75) < 1e-8
            assert abs(local["sell_setup_fee"] - 37.25) < 1e-8
            assert abs(local["sales_tax"] - 59.6) < 1e-8
            assert abs(local["cash_required"] - 970) < 1e-8
            assert abs(local["profit"] - 460.4) < 1e-8
            assert abs(local["buffered_profit"] - 430.6) < 1e-8
            assert local_state["settings"]["travel_cost"] == 100000
            assert local_state["portfolio"]["transfers"] == []
            req("/api/arb/settings", {"route_mode": "instant", "travel_cost": 10})
            req("/ingest/west/marketorders.ingest", payload)
            current = state()
            assert current["best_route"]["same_city"] is False
            assert current["best_route"]["quantity"] == 20
            assert abs(current["best_route"]["profit"] - 390) < 1e-8
            before = current["connection"]["order_messages"]
            req("/private/west/marketorders.ingest", payload)
            assert state()["connection"]["order_messages"] == before
            # A legacy demo window does not redirect the new app's actions.
            req("/api/mode", {"mode": "demo"})
            req("/api/arb/position", {"key": source, "owned_units": 5,
                "listed_units": 0, "open_buy_units": 0, "avg_buy_price": 100})
            act("adopt", source, expected_owned_units=5, expected_listed_units=0,
                expected_open_buy_units=0, expected_avg_buy_price=100)
            act("adopt", unobserved, expected_owned_units=0, expected_listed_units=0,
                expected_open_buy_units=0, expected_avg_buy_price=None)
            assert store.mode == "demo" and not store.portfolio.is_managed(source, "demo")
            unobserved_city = city(unobserved)
            assert unobserved_city["city"] == "Brecilien"
            assert unobserved_city["ask"] is None and unobserved_city["bid"] is None
            act("buy", source, quantity=20, unit_price=100, fee=0)
            order_result, _ = act("order", source, side="buy", quantity=5, unit_price=90, fee=11.25)
            act("fill", source, order_id=order_result["order_id"], quantity=2)
            exposure = state()["inventory"]["exposure_units"]
            assert exposure == 30
            transfer, replay = act("transfer", source, destination_key=unobserved,
                expected_destination_revision=city(unobserved)["position"]["revision"],
                quantity=7, travel_fee=12)
            assert transfer["destination_key"] == unobserved
            assert state()["inventory"]["exposure_units"] == exposure
            assert city(unobserved)["position"]["avg_buy_price"] == 100
            assert req("/api/arb/action", replay)["duplicate"] is True
            assert len(state()["portfolio"]["transfers"]) == 1
            sale_order, _ = act("order", unobserved, side="sell", quantity=3, unit_price=150, fee=11.25)
            mail_payload = notification(mail_id=9001, amount=3, price=150, item=ENERGY_ID, city="5003")
            mail = req("/private/west/marketnotifications", mail_payload)
            req("/private/west/marketnotifications", mail_payload)
            mails = state()["mails"]
            assert mails["total"] == 1 and mails["rows"][0]["unit_price"] == 150
            position = city(unobserved)["position"]
            review = {"id": mail["id"], "action": "record_execution", "market_key": unobserved,
                "request_id": "energy-mail-review", "expected_revision": position["revision"],
                "expected_owned_units": 7, "expected_listed_units": 3,
                "remove_listed_units": 3, "order_id": sale_order["order_id"]}
            req("/api/arb/mail-review", review)
            assert req("/api/arb/mail-review", review)["duplicate"] is True
            assert city(unobserved)["position"]["owned_units"] == 4
            current = state()
            # 132 margin - 11.25 buy setup - 11.25 sell setup - 12 travel.
            assert abs(current["portfolio"]["summary"]["realized_pnl"] - 97.5) < 1e-8
            assert current["settings"]["free_silver"] == 900000
            exported = req("/api/arb/export")
            assert len(exported["portfolio"]["transfers"]) == 1
            assert exported["portfolio"]["transfers"][0]["destination_city"] == "Brecilien"
            assert all(row["item_id"] == ENERGY_ID for row in exported["markets"])
            req("/api/arb/settings", {"server": "europe"})
            assert req("/api/app")["server"] == "europe"  # the multiboxer reads Black Market data for this server
            assert state()["inventory"]["owned_units"] == 0
            req("/api/arb/action", {**replay, "request_id": "wrong-server"}, expected=400)
            req("/api/arb/settings", {"server": "west"})
            req("/api/arb/position", {"key": market_key("west", "3008", "T4_BAG", 1, 0)}, expected=400)
            req("/api/arb/settings", {"unknown_option": 5}, expected=400)
            # Other-item observations are retained for existing saved records.
            assert any(row["item_id"] == "T4_BAG" for row in store.markets("live"))
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=3)
            store.close()
        reopened = Store(Path(directory))
        try:
            saved = reopened.arb_state()
            assert saved["settings"]["travel_cost"] == 10
            assert saved["settings"]["free_silver"] == 900000
            assert saved["settings"]["server"] == "west"
            assert len(saved["portfolio"]["transfers"]) == 1
            assert saved["inventory"]["owned_units"] == 24
            assert next(row for row in saved["cities"] if row["city_id"] == "5003")["position"]["owned_units"] == 4
        finally:
            reopened.close()


class HttpFlowTest(unittest.TestCase):
    def test_flow_over_localhost_http(self):
        run()


if __name__ == "__main__":
    unittest.main()
