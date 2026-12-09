"""Refining tab through localhost HTTP; no live market requests or user data."""
import unittest
import datetime as dt
import json
from pathlib import Path
import tempfile
import threading
import time
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, unquote, urlsplit
from urllib.request import Request, urlopen

from siphoned.arb import ENERGY_ID
from siphoned.server import Store, make_server, market_key
from test_receiver import order
from test_refining_server import PROFILE, seed_refining


def run():
    checks, urls = 0, []
    clock = [time.time()]

    def fixture(url, **kwargs):
        urls.append(url)
        parts = urlsplit(url)
        items = unquote(parts.path.rsplit("/", 1)[1]).removesuffix(".json").split(",")
        params = parse_qs(parts.query)
        cities = params.get("locations", ["3008"])[0].split(",")
        seen = dt.datetime.fromtimestamp(clock[0] - 2, dt.timezone.utc).isoformat()
        if "/festivities" in url:
            ticks = lambda seconds: 621355968000000000 + int(seconds * 10000000)
            return {"Server": "west", "ConfirmedAt": seen,
                    "ExpiresAt": dt.datetime.fromtimestamp(clock[0] + 3600, dt.timezone.utc).isoformat(),
                    "Events": [{"Kind": 2, "Category": "GENERAL", "UniqueName": name,
                                "StartTime": ticks(clock[0] - 3600), "EndTime": ticks(clock[0] + 3600)}
                               for name in ("COMMON_CLOTH", "COMMON_METAL") ]}
        if "/prices/" in url:
            return [{"item_id": item, "city": city, "quality": 1,
                     "buy_price_max": 100, "buy_price_max_date": seen,
                     "sell_price_min": 200, "sell_price_min_date": seen}
                    for item in items for city in cities]
        if "/orderbook/" in url:
            return [{"item_id": item, "city": city, "quality": 1,
                     "buy": [{"price": 100, "amount": 10000, "updated_at": seen}],
                     "sell": [{"price": 200, "amount": 10000, "updated_at": seen}]}
                    for item in items for city in cities]
        end = int(clock[0] // 86400) * 86400
        start = dt.datetime.fromisoformat(params.get("date", [dt.datetime.fromtimestamp(
            end - 14 * 86400, dt.timezone.utc).strftime("%Y-%m-%d")])[0]).replace(tzinfo=dt.timezone.utc).timestamp()
        days = int((end - start) // 86400)
        return [{"item_id": item, "location": city, "quality": 1,
                 "data": [{"timestamp": dt.datetime.fromtimestamp(end - d * 86400, dt.timezone.utc).isoformat(),
                           "item_count": 50000, "avg_price": 100 + d % 3}
                          for d in range(1, days + 1)]} for item in items for city in cities]

    with tempfile.TemporaryDirectory(prefix="siphoned_refining_http_") as directory, \
         patch("siphoned.refining_feed.fetch_json", side_effect=fixture), \
         patch("siphoned.public_data.fetch_json", side_effect=fixture), \
         patch("siphoned.server.fetch_json", side_effect=fixture), \
         patch("siphoned.server.time.time", side_effect=lambda: clock[0]):
        store = Store(Path(directory))
        httpd = make_server(store, 0)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{httpd.server_port}"

        def req(path, body=None, expected=200, raw=False):
            nonlocal checks
            data = None if body is None else json.dumps(body).encode()
            request = Request(base + path, data=data,
                              headers={"Content-Type": "application/json"} if data else {})
            try:
                with urlopen(request, timeout=15) as response:
                    status, headers, content = response.status, response.headers, response.read()
            except HTTPError as error:
                status, headers, content = error.code, error.headers, error.read()
            payload = content.decode() if raw else json.loads(content, parse_constant=lambda x: (_ for _ in ()).throw(ValueError(x)))
            assert status == expected, (path, status, payload)
            checks += 1
            return (headers, payload) if raw else payload

        def wait_feed():
            with store.lock:
                workers = tuple(store.refining_data._workers.values())
            for worker in workers:
                worker.join(10)
                assert not worker.is_alive(), "Temporary data refresh did not finish"

        try:
            req("/api/arb/settings", {"bankroll": 100000, "free_silver": 80000,
                "reserve_fraction": .1, "tax_rate": .04})
            key = market_key("west", "5003", ENERGY_ID, 1, 0)
            req("/api/arb/position", {"key": key, "owned_units": 5, "listed_units": 2,
                                      "open_buy_units": 0, "avg_buy_price": 10000})
            req("/ingest/west/marketorders.ingest", {"Orders": [
                order("request", 9000, 1000, ENERGY_ID, "5003", "energy-bid"),
                order("offer", 11000, 1000, ENERGY_ID, "5003", "energy-ask")]})
            seed_refining(store, now=clock[0])
            store.mode = "demo"
            energy_before = store.arb_settings()
            before = "\n".join(store.db.iterdump())
            nfetch = len(urls)
            preview = req("/api/refining/preview", {"server": "west", "settings": PROFILE})
            assert preview["plans"] and preview["plans"][0]["ready"], preview["plans"]
            assert preview["plans"][0]["depth_status"] == "local_scan"
            assert "\n".join(store.db.iterdump()) == before and len(urls) == nfetch
            assert store.mode == "demo" and store.arb_settings() == energy_before
            unsaved = req("/api/refining/export?server=west")
            assert unsaved["settings"]["station_fees"]["3008"] is None
            saved = req("/api/refining/settings", {"server": "west", "settings": PROFILE})
            fee_stamp = saved["metadata"]["station_fee_updated_at"]["3008"]
            assert saved["settings"]["history_days"] == 14 and saved["settings"]["station_fees"]["3008"] == 100
            state = req("/api/refining/state?server=west");wait_feed()
            assert state["server"] == "west"
            assert store.refining_data.daily_bonus("west", clock[0])["status"] == "confirmed_zero"
            clock[0] += 61
            refreshed = req("/api/refining/refresh", {"server": "west", "history_days": 60});wait_feed()
            assert refreshed["refresh_started"] and refreshed["requested_history_days"] == 60
            assert store.refining_settings("west")["history_days"] == 14
            long_preview = req("/api/refining/preview", {"server": "west", "settings": {"history_days": 60}})
            assert long_preview["settings"]["history_days"] == 60
            assert store.refining_data.status("west")["history_days"] == 60
            calls = [parse_qs(urlsplit(url).query) for url in urls if "/history/" in url]
            assert calls and all(call.get("time-scale") == ["24"] and "end_date" in call for call in calls)
            unchanged = req("/api/refining/settings", {"server": "west", "settings": {
                "focus_budget": 9000, "station_fees": {"3008": 100}}})
            assert unchanged["metadata"]["station_fee_updated_at"]["3008"] == fee_stamp
            exported = req("/api/refining/export?server=west")
            assert exported["settings"]["focus_budget"] == 9000
            assert all(row["server"] == "west" for rows in exported["public_data"].values() for row in rows)
            assert store.positions("live")[key]["owned_units"] == 5
            assert store.arb_settings() == energy_before and store.mode == "demo"
            req("/api/refining/state?server=west&server=east", expected=400)
            req("/api/refining/preview", {"server": "west", "settings": {"station_fees": {"3008": -1}}}, expected=400)
            req("/api/refining/settings", {"server": "east", "settings": PROFILE}, expected=400)
            req("/api/arb/settings", {"server": "east"})
            req("/api/refining/preview", {"server": "west", "settings": PROFILE}, expected=400)
            req("/api/refining/export?server=west", expected=400)
            east = req("/api/refining/export?server=east")
            assert east["settings"]["station_fees"]["3008"] is None
            assert not any(east["public_data"].values())
        finally:
            wait_feed()
            httpd.shutdown();httpd.server_close();thread.join(5);store.close()


class HttpFlowTest(unittest.TestCase):
    def test_flow_over_localhost_http(self):
        run()


if __name__ == "__main__":
    unittest.main()
