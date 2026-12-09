"""Two-sided quote planner through real localhost HTTP, with synthetic data only."""
import unittest
import datetime as dt
import json
from pathlib import Path
import tempfile
import threading
import time
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen

from siphoned.arb import ENERGY_ID
from siphoned.server import Store, make_server, market_key
from test_receiver import order


def run():
    checks = 0
    with tempfile.TemporaryDirectory(prefix="siphoned_quotes_http_") as directory:
        store = Store(Path(directory))
        httpd = make_server(store, 0)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{httpd.server_port}"
        key = market_key("west", "5003", ENERGY_ID, 1, 0)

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

        def planner(state):
            return next(p for p in state["quote_planners"] if p["city_id"] == "5003")

        try:
            req("/api/arb/settings", {"bankroll": 50000, "free_silver": 50000,
                "reserve_fraction": 0, "target_roi": 0, "price_buffer_fraction": .02,
                "tax_rate": .04, "setup_fee": .025, "route_mode": "maker"})
            req("/ingest/west/marketorders.ingest", {"Orders": [
                order("request", 100, 1000, ENERGY_ID, "5003", 101),
                order("offer", 160, 1000, ENERGY_ID, "5003", 102)]})
            req("/api/arb/position", {"key": key, "owned_units": 5, "listed_units": 2,
                                       "open_buy_units": 0, "avg_buy_price": 110})
            now = time.time()
            end = int(now // 86400) * 86400
            history = [{"item_id": ENERGY_ID, "location": "Brecilien", "quality": 1,
                "data": [{"timestamp": dt.datetime.fromtimestamp(end - day * 86400, dt.timezone.utc).isoformat(),
                          "item_count": 1000 + day, "avg_price": 130 + (day % 5 - 2)}
                         for day in range(0, 92)]}]
            store.add_api_history(store._energy_market(key), history, now,
                                  min_start=end - 28 * 86400, max_finish=end)
            store.mode = "demo"
            before = req("/api/arb/state")
            assert len(before["quote_planners"]) == 6
            assert planner(before)["history"]["observed_days"] == 28
            assert planner(before)["history"]["return_count"] == 27
            profile = {"pricing_mode": "tight", "anchor_mode": "history", "history_days": 28,
                       "sizing_mode": "capital", "min_profit_per_unit": 1, "target_roi": 0}
            preview = req("/api/arb/quote-preview", {"server": "west", "city_id": "5003", "settings": profile})["planner"]
            assert preview["route"]["ready"], preview["route"]["reasons"]
            assert 100 < preview["route"]["buy_price"] < preview["route"]["sell_price"] < 160
            assert preview["route"]["buffered_profit_per_unit"] >= 1 - 1e-9
            assert preview["route"]["cash_required"] <= 50000 + 1e-9
            after_preview = req("/api/arb/state")
            assert planner(after_preview)["settings"]["pricing_mode"] == "improve"
            assert store.mode == "demo"
            assert store.db.execute("SELECT COUNT(*) FROM energy_quote_settings").fetchone()[0] == 0
            saved = req("/api/arb/quote-settings", {"server": "west", "city_id": "5003", "settings": profile})
            assert planner(saved)["settings"]["pricing_mode"] == "tight"
            own_route = next(r for r in saved["routes"] if r["source_key"] == key and r["destination_key"] == key and r["kind"] == "maker")
            assert own_route == planner(saved)["route"]
            assert saved["portfolio"]["orders"] == [] and saved["portfolio"]["transfers"] == []
            assert planner(saved)["available_sell_units"] == 3
            assert planner(saved)["sell_now_quantity"] == 3
            assert planner(saved)["paired_buy_quantity"] <= own_route["quantity"]
            assert planner(saved)["paired_sell_quantity"] == 3
            assert planner(saved)["paired_cash_required"] <= 50000 + 1e-9

            urls = []
            def public_fixture(url, **kwargs):
                urls.append(url)
                return history
            with patch("siphoned.server.fetch_json", side_effect=public_fixture):
                fetched = req("/api/arb/quote-history", {"server": "west", "city_id": "5003", "history_days": 60})
            params = parse_qs(urlsplit(urls[0]).query)
            assert params["date"] == [dt.datetime.fromtimestamp(end - 60 * 86400, dt.timezone.utc).strftime("%Y-%m-%d")]
            assert params["end_date"] == [dt.datetime.fromtimestamp(end, dt.timezone.utc).strftime("%Y-%m-%d")]
            assert fetched["count"] == fetched["history"]["observed_days"] == 60
            assert planner(fetched["state"])["settings"]["history_days"] == 28
            assert fetched["state"]["connection"]["order_messages"] == before["connection"]["order_messages"]
            assert store.positions("live")[key]["owned_units"] == 5
            req("/api/arb/quote-settings", {"server": "europe", "city_id": "5003", "settings": profile}, expected=400)
            req("/api/arb/quote-preview", {"server": "west", "city_id": "5003", "settings": {"history_days": 366}}, expected=400)
            exported = req("/api/arb/export")
            assert exported["format_version"] == 4
            assert exported["quote_settings"]["5003"]["pricing_mode"] == "tight"
            assert all(row["city_id"] == "5003" for row in exported["histories"])
            assert store.mode == "demo"
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(5)
            store.close()


class HttpFlowTest(unittest.TestCase):
    def test_flow_over_localhost_http(self):
        run()


if __name__ == "__main__":
    unittest.main()
