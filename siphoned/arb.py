"""Siphoned Energy route estimates from partial, timestamped market observations.

Every route is an alternative use of the same cash and inventory allowance.
An observation is never an execution, and a proposed order is never a fill.
Only a locally observed best-price quantity is executable in this model;
public price references and deeper orders never create executable depth.
"""
from __future__ import annotations

import math

from .engine import DEFAULT_SETTINGS
from .quote_planner import make_quote_plan, spendable_cash, trade_totals, unit_economics
from .values import age_text, as_number, as_positive, quote_age

ENERGY_ID = "UNIQUE_GVGTOKEN_GENERIC"
ARB_CITIES = {
    "2004": "Bridgewatch", "4002": "Fort Sterling", "1002": "Lymhurst",
    "3008": "Martlock", "7": "Thetford", "5003": "Brecilien",
}
DEFAULT_ARB_SETTINGS = {
    "server": "west", "route_mode": "maker", "max_energy_units": 500,
    "travel_cost": 0, "min_trip_profit": 0,
}
KINDS = ("instant", "list", "maker")


def _whole(value, default=0):
    number = as_number(value)
    return int(number) if number is not None and number >= 0 and number == int(number) else default


def _safe(value):
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(key): _safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_safe(item) for item in value]
    return value


def validate_arb_settings(current, changes):
    """Validate only the five dedicated settings; shared fees are owned by Store."""
    if not isinstance(changes, dict):
        raise ValueError("Siphoned settings must be a JSON object.")
    result = dict(DEFAULT_ARB_SETTINGS)
    result.update({key: current[key] for key in result if key in (current or {})})
    for key, value in changes.items():
        if key not in DEFAULT_ARB_SETTINGS:
            raise ValueError(f"Unknown Siphoned setting: {key}")
        if key == "server":
            if value not in ("west", "east", "europe"):
                raise ValueError("Server must be west, east, or europe.")
        elif key == "route_mode":
            if value not in KINDS:
                raise ValueError("Route mode must be instant, list, or maker.")
        else:
            value = as_number(value)
            limit = 10**12 if key == "max_energy_units" else 10**15
            if value is None or not 0 <= value <= limit:
                raise ValueError(f"{key} must be a finite number from 0 to {limit}.")
            if key == "max_energy_units":
                if value != int(value):
                    raise ValueError("The Energy limit must be a whole number.")
                value = int(value)
        result[key] = value
    return result


def _config(settings):
    raw = settings if isinstance(settings, dict) else {}
    cfg = {**DEFAULT_SETTINGS, **DEFAULT_ARB_SETTINGS, **raw}
    if "premium" in raw and "tax_rate" not in raw:
        cfg["tax_rate"] = .04 if raw["premium"] else .08
    errors = []
    limits = {
        "bankroll": (0, 1e15), "free_silver": (0, 1e15),
        "setup_fee": (0, .25), "tax_rate": (0, .5),
        "target_roi": (0, 10), "price_buffer_fraction": (0, .9),
        "reserve_fraction": (0, 1), "tick_size": (1, 1e6),
        "max_quote_age_seconds": (1, 86400), "holding_days": (.01, 90),
        "market_share": (0, 1), "max_history_age_hours": (1, 720),
        "max_energy_units": (0, 1e12), "travel_cost": (0, 1e15),
        "min_trip_profit": (0, 1e15),
    }
    for name, (low, high) in limits.items():
        number = as_number(cfg.get(name))
        if number is None or not low <= number <= high or (
                name in ("tick_size", "max_energy_units") and number != int(number)):
            errors.append(f"Set a valid {name.replace('_', ' ')} in Settings")
            number = DEFAULT_ARB_SETTINGS.get(name, DEFAULT_SETTINGS.get(name, 0))
        cfg[name] = number
    if cfg["server"] not in ("west", "east", "europe"):
        errors.append("Select a valid game server")
        cfg["server"] = "west"
    if cfg["route_mode"] not in KINDS:
        errors.append("Select a valid route type")
        cfg["route_mode"] = "maker"
    if cfg["tax_rate"] + cfg["setup_fee"] + cfg["price_buffer_fraction"] >= 1:
        errors.append("Fees and price buffer leave no sale proceeds")
    return cfg, errors


def _key(server, city_id):
    return f"{server}|{city_id}|{ENERGY_ID}|1|0"


def _energy_key(key, server):
    if not isinstance(key, str):
        return False
    parts = key.split("|")
    return len(parts) == 5 and parts[0] == server and parts[2] == ENERGY_ID


def _inventory(positions, cfg):
    owned = listed = pending = 0
    errors = []
    for key, position in positions.items():
        if not _energy_key(key, cfg["server"]):
            continue
        if not isinstance(position, dict):
            errors.append("Review the recorded Energy inventory before buying")
            continue
        counts = [_whole(position.get(field, 0), None)
                  for field in ("owned_units", "listed_units", "open_buy_units")]
        if any(count is None for count in counts) or (counts[1] or 0) > (counts[0] or 0):
            errors.append("Review invalid Energy inventory or open-order counts")
        own, sell, buy = [count or 0 for count in counts]
        owned += own
        listed += min(own, sell)
        pending += buy
    exposure = owned + pending
    cap = int(cfg["max_energy_units"])
    return {"owned_units": owned, "listed_units": listed,
            "available_units": owned - listed, "pending_buy_units": pending,
            "exposure_units": exposure, "max_units": cap,
            "remaining_capacity": max(0, cap - exposure)}, list(dict.fromkeys(errors))


def _orders(market):
    return [order for order in market.get("open_orders", [])
            if isinstance(order, dict) and order.get("status", "open") == "open"
            and order.get("side") in ("buy", "sell")
            and _whole(order.get("remaining_quantity")) > 0
            and as_positive(order.get("unit_price")) is not None]


def _matches(order, side, price):
    return (price is not None and order.get("side") == side
            and math.isclose(float(order["unit_price"]), price, rel_tol=0, abs_tol=1e-8))


def _depth(market, side, price, now):
    """Never fall back to *_depth, which sums every observed price level."""
    # A server-side merge may leave an older local order slice in the record.
    # It must never be attached to a selected public reference price.
    if price is None or market.get(side + "_source") != "local":
        return 0
    rows = market.get(side + "_orders")
    if isinstance(rows, list):
        amount, seen_ids = 0, set()
        for order in rows:
            if not isinstance(order, dict):
                continue
            value = as_positive(order.get("price"))
            quantity = _whole(order.get("amount"))
            expiry = order.get("expires")
            if expiry is not None and (as_number(expiry) is None or as_number(expiry) <= now):
                continue
            if value is None or not math.isclose(value, price, rel_tol=0, abs_tol=1e-8):
                continue
            ident = order.get("id")
            if ident is not None:
                ident = str(ident)
                if ident in seen_ids:
                    continue
                seen_ids.add(ident)
            amount += quantity
        return amount
    return _whole(market.get(side + "_best_depth"))


def _turnover(city, cfg, now):
    position = city["position"]
    own = position.get("own_sales_per_day")
    if own not in (None, ""):
        value = as_number(own)
        return (value, "own_estimate") if value is not None and value >= 0 else (None, "invalid_own_estimate")
    logged = as_number(position.get("execution_sales_per_day"))
    days = as_number(position.get("execution_observation_days"), 0)
    count = _whole(position.get("timestamped_sale_executions"))
    if logged is not None and logged >= 0 and days >= 1 and count >= 3:
        return logged, "logged_executions"
    age = quote_age(city.get("history_seen"), now)
    volume = as_number(city.get("daily_volume"))
    if age is not None and age <= cfg["max_history_age_hours"] * 3600 and volume is not None and volume >= 0:
        return volume * cfg["market_share"], "public_history"
    return None, "unavailable"


def _cities(markets, positions, cfg, now):
    available = {}
    for market in markets:
        if not isinstance(market, dict):
            continue
        city_id = str(market.get("city_id", ""))
        key = _key(cfg["server"], city_id)
        if (city_id not in ARB_CITIES or market.get("server") != cfg["server"]
                or market.get("item_id") != ENERGY_ID or market.get("quality") != 1
                or market.get("enchantment", 0) != 0 or market.get("key", key) != key):
            continue
        available[city_id] = market
    result = []
    for city_id, name in ARB_CITIES.items():
        key = _key(cfg["server"], city_id)
        city = dict(available.get(city_id, {}))
        city.update(key=key, city_id=city_id, city=name, server=cfg["server"],
                    item_id=ENERGY_ID, item_name="Siphoned Energy", quality=1, enchantment=0)
        position = positions.get(key, {})
        city["position"] = dict(position) if isinstance(position, dict) else {}
        for field in ("owned_units", "listed_units", "open_buy_units"):
            city["position"].setdefault(field, 0)
        city["open_orders"] = _orders(city)
        for side in ("bid", "ask"):
            price = as_positive(city.get(side))
            city[side] = price
            source = city.get(side + "_source", "local")
            city[side + "_source"] = source if price is not None and source in ("local", "public") else "missing"
            city.setdefault(side + "_seen", None)
            city[side + "_age"] = quote_age(city[side + "_seen"], now)
            depth = _depth(city, side, price, now)
            city[side + "_best_depth"] = depth
            own_side = "buy" if side == "bid" else "sell"
            own_depth = sum(_whole(order["remaining_quantity"]) for order in city["open_orders"]
                            if _matches(order, own_side, price))
            city[side + "_available_depth"] = max(0, depth - own_depth)
        city["modeled_sales_per_day"], city["turnover_source"] = _turnover(city, cfg, now)
        result.append(city)
    return result


def _check_quote(city, side, cfg, reasons):
    if city.get(side) is None:
        reasons.append(f"Open {city['city']}'s {'buy orders' if side == 'bid' else 'sell listings'}")
    elif city[side + "_source"] not in ("local", "public"):
        reasons.append(f"Refresh {city['city']}'s {'buy orders' if side == 'bid' else 'sell listings'}: unknown price source")
    elif city[side + "_age"] is None:
        reasons.append(f"Refresh {city['city']}'s {'buy orders' if side == 'bid' else 'sell listings'}: invalid timestamp")
    elif city[side + "_age"] > cfg["max_quote_age_seconds"]:
        reasons.append(f"Refresh {city['city']}'s {'buy orders' if side == 'bid' else 'sell listings'}: "
                       f"price is {age_text(city[side + '_age'])} old")


def _route(source, destination, kind, cfg, inventory, common_errors, quote_plan=None):
    if quote_plan is not None:
        cfg = quote_plan["config"]
    reasons = list(common_errors)
    profile = quote_plan["settings"] if quote_plan else {}
    capital_sizing = profile.get("sizing_mode") == "capital"
    minimum_unit_profit = profile.get("min_profit_per_unit", 0)
    same_city = source["key"] == destination["key"]
    travel_cost = 0.0 if same_city else cfg["travel_cost"]
    notes = ["This route is an alternative use of the shared cash and Energy limit.",
             "Observed prices and quantities may change before you trade."]
    if same_city:
        notes.append(f"Both trades are in {source['city']}; no city transfer or travel is required.")
    if quote_plan is not None:
        reasons.extend(quote_plan["errors"])
        notes.extend(quote_plan["notes"])
    if capital_sizing:
        notes.append("Capital sizing uses available cash and the shared stock limit; turnover does not reduce the order size.")
    buy_sides = ("bid", "ask") if kind == "maker" else ("ask",)
    sell_sides = ("bid",) if kind == "instant" else ("ask", "bid")
    quote_sides = [(source, side) for side in buy_sides] + [(destination, side) for side in sell_sides]
    # Older, correctly timestamped quotes may still be useful references.
    # Unknown timestamps or sources cannot support a ranked reference route.
    reference_valid = not reasons and all(
        city.get(side) is not None and city[side + "_age"] is not None
        and city[side + "_source"] in ("local", "public")
        for city, side in quote_sides)
    for side in buy_sides:
        _check_quote(source, side, cfg, reasons)
    for side in sell_sides:
        _check_quote(destination, side, cfg, reasons)
    # Independently captured sides can temporarily contradict one another.
    # A crossed local snapshot is not evidence of instant local arbitrage.
    if same_city and source["bid"] is not None and source["ask"] is not None and source["bid"] >= source["ask"]:
        reasons.append(f"Refresh {source['city']}: buy and sell prices form a crossed market snapshot")
        reference_valid = False
    tick = cfg["tick_size"]
    buy = quote_plan["buy_price"] if quote_plan else source["ask"]
    sell = quote_plan["sell_price"] if quote_plan else destination["bid"]
    if kind == "maker" and quote_plan is None:
        bid = source["bid"]
        own_best = any(_matches(order, "buy", bid) for order in source["open_orders"])
        buy = (bid if own_best else round((math.floor(bid / tick + 1e-10) + 1) * tick, 10)) if bid else None
        if own_best:
            notes.append("Your recorded buy order matches the best bid; its price is kept.")
        if buy is not None and source["ask"] is not None and buy >= source["ask"]:
            reasons.append("No room for a buy order below the source sell price")
            reference_valid = False
    if kind != "instant" and quote_plan is None:
        ask = destination["ask"]
        own_best = any(_matches(order, "sell", ask) for order in destination["open_orders"])
        sell = (ask if own_best else round((math.ceil(ask / tick - 1e-10) - 1) * tick, 10)) if ask else None
        if own_best:
            notes.append("Your recorded sell order matches the cheapest listing; its price is kept.")
        if sell is not None and (sell <= 0 or destination["bid"] is not None and sell <= destination["bid"]):
            reasons.append("No room for a sell listing above the destination buy price")
            reference_valid = False
    if kind != "instant":
        notes.append("Profit requires a future sell-order fill; market volume is not your fill rate.")
    if kind == "maker":
        if same_city and buy is not None and sell is not None and buy >= sell:
            reasons.append("Keep the same-city buy order below its sell order")
            reference_valid = False
        notes.append("Acquisition also waits for a buy-order fill; the source turnover rate is an assumption about purchase speed.")
    if any(city[side + "_source"] == "public" for city, side in quote_sides):
        notes.append("Public prices are community observations with no order quantities; check the market before trading.")

    ages = lambda city, sides: (max(city[side + "_age"] for side in sides)
                               if all(city[side + "_age"] is not None for side in sides) else None)
    route = {"id": f"{cfg['server']}:{kind}:{source['city_id']}:{destination['city_id']}",
             "kind": kind, "same_city": same_city,
             "pricing_mode": profile.get("pricing_mode", "improve"),
             "sizing_mode": profile.get("sizing_mode", "turnover"),
             "source_key": source["key"], "destination_key": destination["key"],
             "source_city_id": source["city_id"], "destination_city_id": destination["city_id"],
             "source_city": source["city"], "destination_city": destination["city"],
             "buy_price": buy, "sell_price": sell, "quantity": 0,
             "source_price_source": source[("bid" if kind == "maker" else "ask") + "_source"],
             "destination_price_source": destination[("bid" if kind == "instant" else "ask") + "_source"],
             "indicative": False, "reference_profit_per_unit": None,
             "reference_buffered_profit_per_unit": None, "reference_roi_before_travel": None,
             "purchase_cost": None, "buy_setup_fee": None, "sell_setup_fee": None,
             "sales_tax": None, "travel_cost": travel_cost, "sale_gross": None,
             "sale_net": None, "cash_required": None, "profit": None, "buffer_amount": None,
             "buffered_profit": None, "profit_per_unit": None, "buffered_profit_per_unit": None,
             "roi": None, "source_age": ages(source, buy_sides),
             "destination_age": ages(destination, sell_sides), "ready": False,
             "reasons": reasons, "notes": notes, "turnover_source": "observed_depth",
             "source_turnover_source": source["turnover_source"],
             "destination_turnover_source": destination["turnover_source"], "estimated_days": None,
             "capital_max_quantity": None, "turnover_quantity": None}
    cap = inventory["remaining_capacity"]
    if cap <= 0:
        reasons.append("The shared Energy limit is already used by holdings and pending buys")
    if cfg["bankroll"] <= 0 or cfg["free_silver"] <= 0:
        reasons.append("Enter your trading bankroll and free silver in Settings")
    if kind != "maker":
        depth = source["ask_available_depth"]
        cap = min(cap, depth)
        if not depth:
            reasons.append(f"Refresh {source['city']}'s sell quantities; no usable best-price depth")
    rate = None
    if kind == "instant":
        depth = destination["bid_available_depth"]
        cap = min(cap, depth)
        if not depth:
            reasons.append(f"Refresh {destination['city']}'s buy quantities; no usable best-price depth")
    else:
        def turnover(city):
            if quote_plan is not None and city["turnover_source"] == "public_history":
                return as_number(city.get("daily_volume"), 0) * cfg["market_share"]
            return city["modeled_sales_per_day"]

        dest_rate = turnover(destination)
        if dest_rate is None or dest_rate <= 0:
            if not capital_sizing:
                reasons.append(f"Set a sales estimate or load fresh history for {destination['city']}")
            rate = 0.0 if dest_rate == 0 else None
        else:
            rate = dest_rate
        route["turnover_source"] = destination["turnover_source"]
        if kind == "maker":
            source_rate = turnover(source)
            if source_rate is None or source_rate <= 0:
                if not capital_sizing:
                    reasons.append(f"Set a turnover estimate or load fresh history for {source['city']}")
                rate = 0.0 if source_rate == 0 and dest_rate is not None else None
            elif rate is not None and rate > 0:
                # A batch must be acquired and then sold. Serial waiting time
                # is q/source_rate + q/dest_rate, not merely the faster leg.
                rate = 1 / (1 / source_rate + 1 / rate)
            route["turnover_source"] = source["turnover_source"] + " / " + destination["turnover_source"]
        if rate is not None:
            target = max(0, math.floor(rate * cfg["holding_days"] + 1e-10) - inventory["exposure_units"])
            route["turnover_quantity"] = min(inventory["remaining_capacity"], target)
            if not capital_sizing:
                cap = min(cap, target)
            if target <= 0 and not capital_sizing:
                reasons.append("Existing Energy and pending buys already cover the modeled holding period")
    route["modeled_cycle_units_per_day"] = rate
    unit = unit_economics(buy, sell, cfg, kind)
    if unit is not None:
        unit_cash = unit["cash_required"]
        if reference_valid and unit_cash > 0:
            route.update(reference_profit_per_unit=unit["profit"],
                reference_buffered_profit_per_unit=unit["buffered_profit"],
                reference_roi_before_travel=unit["buffered_profit"] / unit_cash)
        cash = spendable_cash(cfg)
        cash_after_travel = max(0.0, cash - travel_cost)
        affordable = max(0, math.floor(cash_after_travel / unit_cash + 1e-10)) if unit_cash > 0 else 0
        route["capital_max_quantity"] = min(inventory["remaining_capacity"], affordable)
        cap = int(min(cap, affordable))
        if affordable <= 0:
            reasons.append("Free silver after the reserve cannot cover a unit and fees" if same_city else
                           "Free silver after the reserve cannot cover a unit, fees, and travel")
        if cap > 0 and not reasons:
            totals = trade_totals(unit, cap, travel_cost)
            buffered, roi = totals["buffered_profit"], totals["roi"]
            if buffered <= 0:
                reasons.append("No profit remains after fees and the price buffer" if same_city else
                               "No profit remains after fees, travel, and the price buffer")
            elif buffered + 1e-8 < cfg["min_trip_profit"]:
                reasons.append("Profit is below your minimum per batch" if same_city else
                               "Profit is below your minimum per trip")
            if buffered / cap + 1e-8 < minimum_unit_profit:
                reasons.append("Profit per unit after the buffer is below your selected minimum")
            if roi is not None and roi + 1e-12 < cfg["target_roi"]:
                reasons.append("Return after the price buffer is below your minimum")
            if not reasons:
                route.update(totals, quantity=cap, ready=True,
                    estimated_days=cap / rate if rate else (0.0 if kind == "instant" else None))
    if capital_sizing and not rate:
        notes.append("No positive turnover estimate is available; the fill time is unknown.")
    route["indicative"] = not route["ready"] and route["reference_profit_per_unit"] is not None
    if route["indicative"]:
        notes.append("Per-unit reference economics include the selected fees; no executable quantity is suggested." if same_city else
                     "Per-unit reference economics exclude trip travel; no executable quantity is suggested.")
    route["reasons"] = list(dict.fromkeys(reasons))
    return route


def _planner_view(city, plan, route, common_errors):
    """Expose the canonical route plus independently affordable held-stock sales."""
    view = {key: value for key, value in plan.items() if key not in ("config", "sell_valid")}
    owned = _whole(city["position"].get("owned_units"), None)
    listed = _whole(city["position"].get("listed_units"), None)
    available = max(0, owned - listed) if owned is not None and listed is not None and listed <= owned else 0
    cash = spendable_cash(plan["config"])
    sell_cash_cap = None
    sell_now = 0
    if plan["sell_valid"] and not common_errors:
        unit_listing_fee = plan["sell_price"] * plan["config"]["setup_fee"]
        sell_cash_cap = (max(0, math.floor(cash / unit_listing_fee + 1e-10))
                         if unit_listing_fee > 0 else available)
        sell_now = min(available, sell_cash_cap)
    existing_fee = sell_now * (plan["sell_price"] or 0) * plan["config"]["setup_fee"]
    paired_buy = route["quantity"] if route["ready"] else 0
    unit = unit_economics(plan["buy_price"], plan["sell_price"], plan["config"])
    if unit is not None:
        paired_buy = min(paired_buy, max(0, math.floor(max(0, cash - existing_fee) / unit["cash_required"] + 1e-10)))
    else:
        paired_buy = 0
    paired_below_minimum = bool(paired_buy and unit["buffered_profit"] * paired_buy + 1e-8 < plan["config"]["min_trip_profit"])
    if paired_below_minimum:
        paired_buy = 0
    paired_cash = existing_fee + (paired_buy * unit["cash_required"] if unit else 0)
    notes = list(dict.fromkeys(plan["notes"] + route["notes"]))
    if available:
        notes.append("Existing-stock sell capacity covers listing fees only; no profit on those holdings is inferred.")
        notes.append("Paired quantities reserve existing-stock listing fees first, then fund new purchases and their future listing fees.")
    if paired_below_minimum:
        notes.append("After reserving existing-stock listing fees, the smaller new-buy batch misses your minimum batch profit; its paired buy quantity is zero.")
    view.update(route=route, capital_max_quantity=route["capital_max_quantity"],
        turnover_quantity=route["turnover_quantity"], rate_per_day=route["modeled_cycle_units_per_day"],
        turnover_source=city["turnover_source"], available_sell_units=available,
        sell_setup_cash_max=sell_cash_cap, sell_now_quantity=sell_now,
        paired_sell_quantity=sell_now, paired_buy_quantity=paired_buy,
        paired_cash_required=paired_cash, notes=notes)
    return view


def build_arbitrage(markets, positions, settings, now):
    """Return six city views and 108 independent route scenarios.

    ``profit`` is after actual modeled fees and travel, before the price buffer.
    ``buffered_profit`` and ``roi`` include that additional allowance. Only
    ready routes have positive quantities and totals; missing inputs never
    produce fabricated executable size or a zero-cost purchase. Reference
    economics exclude fixed trip travel and may use visibly stale prices.
    A reference route is never an executable-size recommendation. Same-city
    scenarios use zero travel without changing the saved cross-city allowance.
    """
    cfg, errors = _config(settings)
    now = as_number(now)
    if now is None or now <= 0:
        now = 0.0
        errors.append("A valid current time is required")
    positions = positions if isinstance(positions, dict) else {}
    inventory, inventory_errors = _inventory(positions, cfg)
    cities = _cities(markets if isinstance(markets, list) else [], positions, cfg, now)
    common = errors + inventory_errors
    plans = {city["key"]: make_quote_plan(city, cfg, now) for city in cities}
    routes = [_route(source, dest, kind, cfg, inventory, common,
                     plans[source["key"]] if kind == "maker" and source["key"] == dest["key"] else None)
              for source in cities for dest in cities
              for kind in KINDS]
    local_routes = {route["source_key"]: route for route in routes if route["same_city"] and route["kind"] == "maker"}
    planners = [_planner_view(city, plans[city["key"]], local_routes[city["key"]], common) for city in cities]
    def route_order(route):
        # Ready plans first, then references whose required quotes are all
        # within the freshness limit, then stale references. Equal values
        # prefer the youngest required quote.
        ages = (route["source_age"], route["destination_age"])
        age = max(ages) if None not in ages else math.inf
        if route["ready"]:
            tier, value = 0, route["buffered_profit"]
        elif route["indicative"]:
            tier, value = 1 if age <= cfg["max_quote_age_seconds"] else 2, route["reference_buffered_profit_per_unit"]
        else:
            tier, value = 3, None
        return tier, -value if value is not None else math.inf, age, route["id"]

    routes.sort(key=route_order)
    best = next((route for route in routes if route["ready"] and route["kind"] == cfg["route_mode"]), None)
    reference = next((route for route in routes if route["indicative"]
        and route["kind"] == cfg["route_mode"]
        and route["reference_buffered_profit_per_unit"] > 0), None)
    notices = ["Route quantities are alternatives sharing one cash budget; do not add them together.",
               "Prices are labeled by source and original observation age. Refresh the relevant market sides before acting.",
               "Public prices do not include order quantities; reference routes have per-unit economics and no suggested size.",
               f"Cross-city travel is modeled at {cfg['travel_cost']:g} silver per trip; use the game's quote. Same-city plans use zero travel.",
               "Free silver is entered manually and already excludes money held in existing buy orders."]
    if any(_energy_key(key, cfg["server"]) and key.split("|")[1] not in ARB_CITIES for key in positions):
        notices.append("Energy held in other cities still counts toward the shared inventory limit.")
    return _safe({"cities": cities, "routes": routes, "quote_planners": planners,
                  "best_route": best, "best_reference_route": reference,
                  "inventory": inventory, "notices": notices})
