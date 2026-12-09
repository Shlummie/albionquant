"""Hide-to-leather route estimates with explicit handling of returned inputs.

The normal recipes and constants were checked against ao-data's game-bin dump
on 2026-10-23, commit 1a469e53de028c5f85cdd80505f10cbd0a2515cf
(2026-10-12). Quotes and returns remain observations/expectations, not fills.
The default is one refining pass: buy all inputs, sell returned inputs in the
refining city, and sell the leather in the chosen destination. No geometric
recycling or free-material assumption is hidden in the calculation.
"""
from __future__ import annotations

import copy
import itertools
import math

from .values import as_number, as_positive, is_fresh


REFINING_CITIES = {"2004": "Bridgewatch", "4002": "Fort Sterling",
                  "1002": "Lymhurst", "3008": "Martlock", "7": "Thetford",
                  "5003": "Brecilien", "3005": "Caerleon"}
SOURCE_COMMIT = "1a469e53de028c5f85cdd80505f10cbd0a2515cf"
SOURCE_BASE = "https://github.com/ao-data/ao-bin-dumps/blob/" + SOURCE_COMMIT + "/"
ROYAL_CITIES = ["2004", "4002", "1002", "3008", "7"]
BASE_FOCUS = {2: (18,), 3: (31,), 4: (54, 94, 164, 287, 503),
              5: (94, 164, 287, 503, 880), 6: (164, 287, 503, 880, 1539),
              7: (287, 503, 880, 1539, 2694), 8: (503, 880, 1539, 2694, 4714)}
WEIGHTS = {2: .23, 3: .34, 4: .51, 5: .76, 6: 1.14, 7: 1.71, 8: 2.56}
HIDE_COUNTS = {2: 1, 3: 2, 4: 2, 5: 3, 6: 4, 7: 5, 8: 5}
LEATHER_NAMES = {2: "Stiff Leather", 3: "Thick Leather", 4: "Worked Leather",
                 5: "Cured Leather", 6: "Hardened Leather", 7: "Reinforced Leather",
                 8: "Fortified Leather"}


def resource_id(tier, kind, enchantment=0):
    return f"T{tier}_{kind}" + (f"_LEVEL{enchantment}@{enchantment}" if enchantment else "")


def _recipes():
    rows = []
    for tier, costs in BASE_FOCUS.items():
        for enchantment, base in enumerate(costs):
            lower_enchantment = enchantment if tier >= 5 else 0
            rows.append({"item_id": resource_id(tier, "LEATHER", enchantment),
                         "item_name": f"T{tier}.{enchantment} {LEATHER_NAMES[tier]}",
                         "tier": tier, "enchantment": enchantment,
                         "hide_id": resource_id(tier, "HIDE", enchantment),
                         "hide_quantity": HIDE_COUNTS[tier],
                         "lower_id": resource_id(tier - 1, "LEATHER", lower_enchantment) if tier > 2 else None,
                         "lower_quantity": 1 if tier > 2 else 0,
                         "base_focus": base, "item_value": 2 ** (tier + enchantment),
                         "weight": WEIGHTS[tier], "hide_weight": WEIGHTS[tier],
                         "lower_weight": WEIGHTS[tier - 1] if tier > 2 else 0})
    return tuple(rows)


RECIPES = _recipes()
INPUT_IDS = tuple(sorted({r["hide_id"] for r in RECIPES}
                         | {r["lower_id"] for r in RECIPES if r["lower_id"]}))
OUTPUT_IDS = tuple(r["item_id"] for r in RECIPES)
REQUIRED_ITEMS = tuple(sorted(set(INPUT_IDS) | set(OUTPUT_IDS)))
DEFAULT_REFINING_SETTINGS = {
    "focus_budget": 10000, "cash_budget": 0,
    "skills": {str(t): 0 for t in range(4, 9)},
    "min_tier": 4, "max_tier": 8, "max_enchantment": 3,
    "enabled_cities": list(ROYAL_CITIES), "buy_city": "any", "refine_city": "any", "sell_city": "any",
    "station_fees": {city: None for city in REFINING_CITIES}, "daily_bonus": 0,
    "daily_bonus_mode": "auto", "daily_bonus_expires_at": None,
    "city_bonus_overrides": {city: None for city in REFINING_CITIES},
    "focus_cost_overrides": {r["item_id"]: None for r in RECIPES},
    "return_mode": "sell", "tax_rate": .04, "price_buffer_fraction": .02,
    "history_days": 14, "min_daily_volume": 1000, "max_volume_share": .05,
    "max_volatility": .10, "min_history_coverage": .7,
    "max_quote_age_seconds": 900, "max_estimate_quote_age_hours": 24, "max_history_age_hours": 48,
    "max_output_units": 10000, "transport_cost": 0, "transport_minutes": 0,
    "max_load_kg": None,
}


def validate_refining_settings(current, changes):
    if not isinstance(changes, dict) or (current is not None and not isinstance(current, dict)):
        raise ValueError("Refining settings must be a JSON object.")
    unknown = set(changes) - set(DEFAULT_REFINING_SETTINGS)
    if unknown:
        raise ValueError("Unknown refining setting: " + str(sorted(unknown, key=str)[0]))
    result = copy.deepcopy(DEFAULT_REFINING_SETTINGS)
    for source in (current or {}, changes):
        for key, value in source.items():
            if key not in result:
                continue
            if key in ("skills", "station_fees", "city_bonus_overrides", "focus_cost_overrides"):
                if not isinstance(value, dict):
                    raise ValueError(f"{key.replace('_', ' ').title()} must be an object.")
                if set(value) - set(result[key]):
                    raise ValueError(f"Unknown entry in {key.replace('_', ' ')}.")
                result[key].update(value)
            else:
                result[key] = copy.deepcopy(value)
    bounds = {"focus_budget": (0, 30000), "cash_budget": (0, 1e15),
              "min_tier": (2, 8), "max_tier": (2, 8), "max_enchantment": (0, 4),
              "daily_bonus": (0, 1), "tax_rate": (0, .5), "price_buffer_fraction": (0, .9),
              "history_days": (4, 90), "min_daily_volume": (0, 1e12),
              "max_volume_share": (0, 1), "max_volatility": (0, 10),
              "min_history_coverage": (0, 1), "max_quote_age_seconds": (1, 86400),
              "max_estimate_quote_age_hours": (1, 168), "max_history_age_hours": (1, 720), "max_output_units": (1, 1e9),
              "transport_cost": (0, 1e15), "transport_minutes": (0, 10080),
              "max_load_kg": (.01, 1e9)}
    integers = {"focus_budget", "min_tier", "max_tier", "max_enchantment", "history_days", "max_output_units"}
    for key, (low, high) in bounds.items():
        value = result[key]
        if value is None and key in ("max_load_kg", "max_volatility"):
            continue
        number = as_number(value)
        if number is None or not low <= number <= high or (key in integers and int(number) != number):
            raise ValueError(f"Set a valid {key.replace('_', ' ')}.")
        result[key] = int(number) if key in integers else number
    for key, value in result["skills"].items():
        number = as_number(value)
        if number is None or not 0 <= number <= 100 or number != int(number):
            raise ValueError("Refiner skill levels must be whole numbers from 0 to 100.")
        result["skills"][key] = int(number)
    for key, value in result["station_fees"].items():
        number = as_number(value)
        if value is not None and (number is None or not 0 <= number <= 1e9):
            raise ValueError("Station fees must be nonnegative silver per 100 nutrition, or blank.")
        result["station_fees"][key] = number
    for key, value in result["city_bonus_overrides"].items():
        number = as_number(value)
        if value is not None and (number is None or not 0 <= number <= 10):
            raise ValueError("City production overrides must be from 0 to 1000%, or blank for the default.")
        result["city_bonus_overrides"][key] = number
    for key, value in result["focus_cost_overrides"].items():
        number = as_number(value)
        if value is not None and (number is None or not 0 < number <= 1e9):
            raise ValueError("Focus overrides must be positive focus per output, or blank for the skill formula.")
        result["focus_cost_overrides"][key] = number
    cities = result["enabled_cities"]
    if not isinstance(cities, list) or not cities or any(not isinstance(c, str) or c not in REFINING_CITIES for c in cities):
        raise ValueError("Enable at least one supported city.")
    result["enabled_cities"] = list(dict.fromkeys(cities))
    for key in ("buy_city", "refine_city", "sell_city"):
        if result[key] not in ("any", *REFINING_CITIES):
            raise ValueError("Choose a supported route city.")
        if result[key] != "any" and result[key] not in cities:
            raise ValueError("Enable the selected route city or choose Any enabled city.")
    if result["return_mode"] not in ("sell", "retain"):
        raise ValueError("Choose whether to sell or retain returned materials.")
    if result["daily_bonus_mode"] not in ("auto", "manual"):
        raise ValueError("Choose an automatic or manual daily leather bonus.")
    expires = result["daily_bonus_expires_at"]
    if expires is not None:
        expires = as_number(expires)
        if expires is None or not 0 < expires <= 1e12:
            raise ValueError("Set a valid daily bonus expiry time.")
    if result["daily_bonus_mode"] == "manual" and result["daily_bonus"] > 0 and expires is None:
        raise ValueError("Set an expiry time for a positive manual daily bonus.")
    result["daily_bonus_expires_at"] = expires
    if result["min_tier"] > result["max_tier"]:
        raise ValueError("Minimum tier cannot exceed maximum tier.")
    if result["tax_rate"] + result["price_buffer_fraction"] >= 1:
        raise ValueError("Tax and price buffer must leave positive sale proceeds.")
    return result


def focus_cost(recipe, skills):
    efficiency = 30 * sum(skills.values()) + 250 * skills[str(recipe["tier"])] if recipe["tier"] >= 4 else 0
    return recipe["base_focus"] * 2 ** (-efficiency / 10000)


def city_details(city, settings):
    leather_bonus = .4 if city == "3008" else 0
    override = settings["city_bonus_overrides"][city]
    location_bonus = .18 + leather_bonus if override is None else override
    bonus = location_bonus + settings["daily_bonus"]
    return {"id": city, "name": REFINING_CITIES[city], "base_bonus": .18,
            "leather_bonus": leather_bonus, "daily_bonus": settings["daily_bonus"],
            "production_bonus": location_bonus, "production_bonus_override": override,
            "return_rate_without_focus": bonus / (1 + bonus),
            "return_rate": (bonus + .59) / (1 + bonus + .59),
            "station_fee": settings["station_fees"][city],
            "enabled": city in settings["enabled_cities"]}


def _top_depth(market, side, now, max_age):
    price = as_positive(market.get(side))
    if price is None:
        return None, "missing"
    source = market.get(side + "_depth_source", market.get(side + "_source", "missing"))
    if source not in ("local", "public"):
        return None, "missing"
    amounts = []
    for level in market.get(side + "_orders", []) or []:
        if not isinstance(level, dict):
            continue
        amount, level_price = as_positive(level.get("amount")), as_positive(level.get("price"))
        seen = level.get("seen", market.get(side + "_seen"))
        expires = as_number(level.get("expires"))
        if (amount and level_price and math.isclose(level_price, price, rel_tol=0, abs_tol=1e-8)
                and is_fresh(seen, now, max_age) and (expires is None or expires > now)):
            amounts.append(amount)
    if amounts:
        return sum(amounts), source
    # Some local snapshots expose aggregate best-price depth without levels.
    value = as_positive(market.get(side + "_best_depth"))
    if source == "local" and value is not None and is_fresh(market.get(side + "_seen"), now, max_age):
        return value, source
    return None, "missing"


def _quote(market, side, amount, now, cfg):
    depth, depth_source = _top_depth(market, side, now, cfg["max_quote_age_seconds"])
    return {"item_id": market.get("item_id"), "city_id": market.get("city_id"),
            "quantity": amount, "price": as_positive(market.get(side)),
            "source": market.get(side + "_source", "missing"), "seen": market.get(side + "_seen"),
            "depth": depth, "depth_source": depth_source,
            "fresh": is_fresh(market.get(side + "_seen"), now, cfg["max_quote_age_seconds"])}


def _liquidity(market, units, cfg, now, label, *, finished_leather=False):
    h = market.get("history") or {}
    volume = as_number(h.get("avg_daily_volume"))
    days = as_positive(h.get("lookback_days"))
    if volume is None and days:
        total = as_number(h.get("total_volume"))
        volume = total / days if total is not None and total >= 0 else None
    coverage = as_number(h.get("coverage"))
    sigma = as_number(h.get("volatility_daily"))
    errors = []
    if h.get("lookback_days") != cfg["history_days"]:
        errors.append(f"{label}: refresh the selected history window")
    if volume is None or volume <= 0:
        errors.append(f"{label}: daily volume is unavailable")
    elif finished_leather and volume < cfg["min_daily_volume"]:
        # The user's minimum daily sales setting is specifically for output
        # leather. All material legs still receive their own conservative
        # max-volume-share caps, history and volatility checks.
        errors.append(f"{label}: below the minimum daily volume")
    if coverage is None or coverage < cfg["min_history_coverage"]:
        errors.append(f"{label}: insufficient history coverage")
    if not is_fresh(h.get("latest"), now, cfg["max_history_age_hours"] * 3600):
        errors.append(f"{label}: sales history is too old or missing")
    if cfg["max_volatility"] is not None:
        if sigma is None or sigma < 0 or not is_fresh(h.get("volatility_latest"), now, cfg["max_history_age_hours"] * 3600):
            errors.append(f"{label}: recent volatility is unavailable")
        elif sigma > cfg["max_volatility"]:
            errors.append(f"{label}: above the volatility limit")
    cap = math.floor(max(0, volume or 0) * cfg["max_volume_share"] / units + 1e-9) if units > 0 else cfg["max_output_units"]
    return {"volume": volume, "volatility": sigma, "coverage": coverage, "cap": cap, "errors": errors}


def _batch_totals(unit_fields, quantity, travel):
    """Scale per-leather values to a batch and value the focus spent on it.

    Focus adds ``focus_return_gain`` (the higher return rate) to the same
    batch. When that batch would lose silver without focus, the alternative
    to spending focus is not refining at all, so focus earns only the batch
    profit: incremental = profit - max(0, profit without focus).
    """
    totals = {key: value * quantity if value is not None else None for key, value in unit_fields.items()}
    for key in ("cash_profit", "economic_profit", "profit_after_buffer"):
        if totals[key] is not None:
            totals[key] -= travel
    profit, gain = totals["profit_after_buffer"], totals["focus_return_gain"]
    totals["incremental_focus_profit"] = None if profit is None or gain is None else min(profit, gain)
    return totals



def _candidate(recipe, buy_city, refine_city, sell_city, markets, cfg, now):
    location = city_details(refine_city, cfg)
    rf, rn = location["return_rate"], location["return_rate_without_focus"]
    focus_override = cfg["focus_cost_overrides"][recipe["item_id"]]
    focus = focus_cost(recipe, cfg["skills"]) if focus_override is None else focus_override
    fee = cfg["station_fees"][refine_city]
    station = recipe["item_value"] * .1125 * fee / 100 if fee is not None and recipe["tier"] > 2 else 0
    traveling = buy_city != refine_city or refine_city != sell_city
    travel = cfg["transport_cost"] if traveling else 0
    notes = ["Buy both ingredients in the procurement city. Returned quantities are expected, not guaranteed."]
    reasons = []
    if fee is None and recipe["tier"] > 2:
        reasons.append("Enter this city's station fee, including 0 for a free station")
    inputs, returned, all_quotes, liquidity = [], [], [], []
    requirements = [(recipe["hide_id"], recipe["hide_quantity"], recipe["hide_weight"])]
    if recipe["lower_id"]:
        requirements.append((recipe["lower_id"], 1, recipe["lower_weight"]))

    def market(city, item):
        return markets.get((city, item), {"city_id": city, "item_id": item})

    for item, amount, weight in requirements:
        m = market(buy_city, item)
        quote = _quote(m, "ask", amount, now, cfg)
        quote["weight"] = weight
        inputs.append(quote)
        all_quotes.append((quote, f"Buy {item} in {REFINING_CITIES[buy_city]}"))
        liquidity.append(_liquidity(m, amount, cfg, now, f"Input {item}"))
        if cfg["return_mode"] == "sell":
            rm = market(refine_city, item)
            rq = _quote(rm, "bid", amount * rf, now, cfg)
            all_quotes.append((rq, f"Sell returned {item} in {REFINING_CITIES[refine_city]}"))
            liquidity.append(_liquidity(rm, amount * rf, cfg, now, f"Returned {item}"))
        else:
            rq = {**quote, "quantity": amount * rf, "depth": None, "depth_source": "not_sold"}
        rq["recipe_quantity"] = amount
        returned.append(rq)
    out_market = market(sell_city, recipe["item_id"])
    output = _quote(out_market, "bid", 1, now, cfg)
    all_quotes.append((output, f"Sell {recipe['item_id']} in {REFINING_CITIES[sell_city]}"))
    out_liquidity = _liquidity(out_market, 1, cfg, now, "Output leather", finished_leather=True)
    liquidity.append(out_liquidity)
    for quote, label in all_quotes:
        current_market = market(quote["city_id"], quote["item_id"])
        bid, ask = as_positive(current_market.get("bid")), as_positive(current_market.get("ask"))
        if bid is not None and ask is not None and bid >= ask:
            reasons.append(label + ": refresh the crossed market snapshot")
        if quote["price"] is None or quote["source"] not in ("local", "public"):
            reasons.append(label + ": price is unavailable")
        elif not quote["fresh"]:
            reasons.append(label + ": price is too old for a confirmed plan")
    for check in liquidity:
        reasons.extend(check["errors"])
    if cfg["cash_budget"] <= 0:
        reasons.append("Set your refining cash budget")
    if cfg["focus_budget"] <= 0:
        reasons.append("Set a positive available focus budget")
    valid_prices = all(q["price"] is not None for q, _ in all_quotes)
    gross_cost = sum(q["quantity"] * (q["price"] or 0) for q in inputs) if valid_prices else None
    sell_gross = output["price"] if valid_prices else None
    return_value = sum(q["quantity"] * (q["price"] or 0) for q in returned) if valid_prices else None
    return_base = sum(q["recipe_quantity"] * (q["price"] or 0) for q in returned) if valid_prices else None
    tax, buffer = cfg["tax_rate"], cfg["price_buffer_fraction"]
    if valid_prices:
        return_net = return_value * (1 - tax) if cfg["return_mode"] == "sell" else 0
        retained = return_value if cfg["return_mode"] == "retain" else 0
        cash_profit = sell_gross * (1 - tax) + return_net - gross_cost - station
        economic = cash_profit + retained
        buffer_unit = (sell_gross + return_value) * buffer
        profit_unit = economic - buffer_unit
        marginal_unit = (rf - rn) * return_base * ((1 - tax - buffer) if cfg["return_mode"] == "sell" else (1 - buffer))
    else:
        return_net = retained = cash_profit = economic = buffer_unit = profit_unit = marginal_unit = None
    weight_unit = max(sum(q["quantity"] * q["weight"] for q in inputs), recipe["weight"] +
                      (sum(q["quantity"] * q["weight"] for q in inputs) * rf if cfg["return_mode"] == "retain" else 0))
    caps = {"focus": math.floor(cfg["focus_budget"] / focus + 1e-9),
            "cash": math.floor(max(0, cfg["cash_budget"] - travel) / (gross_cost + station) + 1e-9) if gross_cost else 0,
            "volume": min(check["cap"] for check in liquidity),
            "depth": min((math.floor(q["depth"] / q["quantity"] + 1e-9) for q, _ in all_quotes if q["depth"] is not None), default=None),
            "load": math.floor(cfg["max_load_kg"] / weight_unit + 1e-9) if cfg["max_load_kg"] else None,
            "max_output": cfg["max_output_units"]}
    quantity = min(value for value in caps.values() if value is not None)
    if quantity <= 0:
        reasons.append("No whole output unit fits the focus, cash, volume, depth, or load limits")
    if profit_unit is not None and (profit_unit <= 0 or (quantity > 0 and quantity * profit_unit <= travel)):
        reasons.append("No positive profit remains after tax, station fees, buffer, and transport")
    depth_sources = [q["depth_source"] for q, _ in all_quotes]
    depth_status = "scan_needed" if "missing" in depth_sources else "public_estimate" if "public" in depth_sources else "local_scan"
    for quote, label in all_quotes:
        if quote["depth"] is None:
            reasons.append(label + ": current best-price quantity is unknown; scan the order book")
    if depth_status == "scan_needed":
        notes.append("Some trade quantities are unknown. The volume-limited estimate needs an order-book scan before trading.")
    elif depth_status == "public_estimate":
        notes.append("Public price-level quantities may contain older orders; they are an estimate, not confirmed executable depth.")
    else:
        notes.append("Local scans show observed price-level quantities; orders may change during travel.")
    if cfg["return_mode"] == "retain":
        notes.append("Retained materials are valued at input replacement asks. This inventory value is not cash profit.")
    if "3005" in (buy_city, refine_city, sell_city):
        notes.append("This route includes Caerleon; your transport allowance must cover the route you choose.")
    if "5003" in (buy_city, refine_city, sell_city):
        notes.append("This route includes Brecilien; verify your entry and exit route before buying.")
    reasons = list(dict.fromkeys(reasons))
    ready = not reasons
    planned_quantity = max(0, quantity)
    quantity = planned_quantity if ready else 0
    focus_used = math.ceil(quantity * focus - 1e-9) if quantity else 0
    total_fields = {"material_cost": gross_cost, "station_fee": station,
                    "sale_revenue": sell_gross * (1 - tax) if sell_gross is not None else None,
                    "return_sale_revenue": return_net, "retained_material_value": retained,
                    "cash_profit": cash_profit, "economic_profit": economic,
                    "buffer_amount": buffer_unit, "profit_after_buffer": profit_unit,
                    "focus_return_gain": marginal_unit}
    totals = (_batch_totals(total_fields, quantity, travel) if ready
              else {**{key: None for key in total_fields}, "incremental_focus_profit": None})
    for q in inputs:
        q["recipe_quantity"] = q["quantity"]
        q["quantity"] *= quantity
        q["cost"] = q["quantity"] * q["price"] if q["price"] is not None and ready else None
    for q in returned:
        q["quantity"] *= quantity
        q["net_value"] = q["quantity"] * q["price"] * (1 - tax if cfg["return_mode"] == "sell" else 1) if q["price"] is not None and ready else None
    output["quantity"] = quantity
    quote_ages = [max(0, now - float(q["seen"])) for q, _ in all_quotes if as_number(q["seen"]) is not None and float(q["seen"]) <= now + 5]
    reference_known = profit_unit is not None and (fee is not None or recipe["tier"] == 2)
    output_screen_pass = not out_liquidity["errors"] and out_liquidity["cap"] >= 1
    # A scouting candidate is NOT tradable. It merely merits checking live
    # quotes because output demand passes the user's turnover/volatility filter.
    scan_candidate = (not ready and output_screen_pass and reference_known
                      and profit_unit is not None and profit_unit > 0)
    # Public/community quotes often have *prices* but no best-order quantity.
    # Such data cannot verify instant fills, but it can still produce an
    # explicitly NON-EXECUTABLE planning scenario. Never treat absent depth as
    # unlimited executable liquidity, or a recently downloaded old quote as new.
    estimate = None
    estimate_blockers = []
    estimate_warnings = []
    if fee is None and recipe["tier"] > 2:
        estimate_blockers.append("Enter the station fee for " + REFINING_CITIES[refine_city])
    if cfg["cash_budget"] <= 0:
        estimate_blockers.append("Enter your refining silver budget")
    if cfg["focus_budget"] <= 0:
        estimate_blockers.append("Enter your available focus")
    if not valid_prices:
        estimate_blockers.append("An ingredient, return, or finished-leather price is unavailable")
    max_estimate_age = cfg["max_estimate_quote_age_hours"] * 3600
    for quote, label in all_quotes:
        if quote["price"] is not None and not is_fresh(quote["seen"], now, max_estimate_age):
            estimate_blockers.append(label + ": older than your public-price estimate age limit")
        elif quote["price"] is not None and not quote["fresh"]:
            estimate_warnings.append(label + ": based on an older price")
        if quote["depth"] is None:
            estimate_warnings.append(label + ": available quantity not verified")
    if out_liquidity["volume"] is None or out_liquidity["volume"] <= 0:
        estimate_blockers.append("Finished-leather daily sales history is unavailable")
    elif out_liquidity["volume"] < cfg["min_daily_volume"]:
        estimate_blockers.append("Finished leather is below your minimum daily volume")
    if out_liquidity["coverage"] is None or out_liquidity["coverage"] < cfg["min_history_coverage"]:
        estimate_blockers.append("Finished-leather history coverage is too low")
    if out_market.get("history", {}).get("lookback_days") != cfg["history_days"]:
        estimate_blockers.append("Refresh the finished-leather history window")
    if not is_fresh(out_market.get("history", {}).get("latest"), now, cfg["max_history_age_hours"] * 3600):
        estimate_blockers.append("Finished-leather history is too old")
    sigma = out_liquidity["volatility"]
    if cfg["max_volatility"] is not None:
        if sigma is None or not is_fresh(out_market.get("history", {}).get("volatility_latest"), now,
                                         cfg["max_history_age_hours"] * 3600):
            estimate_blockers.append("Finished-leather volatility is unavailable")
        elif sigma > cfg["max_volatility"]:
            estimate_blockers.append("Finished leather exceeds your volatility ceiling")
    volume_caps = [out_liquidity["cap"]]
    for leg_liq in liquidity[:-1]:
        if leg_liq["volume"] is not None and leg_liq["volume"] > 0:
            volume_caps.append(leg_liq["cap"])
            if cfg["max_volatility"] is not None and leg_liq["volatility"] is not None:
                if leg_liq["volatility"] > cfg["max_volatility"]:
                    estimate_blockers.append("An input/return material exceeds your volatility ceiling")
        else:
            # Missing material sale history cannot be presented as proven depth,
            # but should not hide liquid finished-leather planning scenarios.
            estimate_warnings.append("An ingredient/return market has no usable volume history")
    planning_caps = {"focus": caps["focus"], "cash": caps["cash"],
                     "historical_volume": min(volume_caps), "max_output": caps["max_output"],
                     "load": caps["load"]}
    # Known fresh best-price depth still limits the scenario. Unknown depth does
    # NOT prevent a scenario, but is always disclosed and must be rescanned.
    if caps["depth"] is not None:
        planning_caps["observed_depth"] = caps["depth"]
    possible_units = min(n for n in planning_caps.values() if n is not None)
    if possible_units < 1:
        estimate_blockers.append("No whole leather fits your budget, focus or volume limit")
    if profit_unit is None or profit_unit <= 0:
        estimate_blockers.append("Estimated margin after fees and buffer is not positive")
    elif possible_units > 0 and possible_units * profit_unit <= travel:
        estimate_blockers.append("Estimated margin does not cover transport")
    if not estimate_blockers:
        qn = int(possible_units)
        efocus = math.ceil(qn * focus - 1e-9)
        efields = _batch_totals(total_fields, qn, travel)
        estimated_inputs = []
        for original in inputs:
            entry = dict(original)
            entry["quantity"] = original["recipe_quantity"] * qn
            entry["cost"] = entry["quantity"] * entry["price"]
            estimated_inputs.append(entry)
        estimated_returns = []
        for original in returned:
            entry = dict(original)
            entry["quantity"] = original["recipe_quantity"] * rf * qn
            entry["net_value"] = entry["quantity"] * entry["price"] * (
                (1 - tax) if cfg["return_mode"] == "sell" else 1)
            estimated_returns.append(entry)
        estimated_output = dict(output, quantity=qn)
        estimate = {"quantity": qn, "focus_used": efocus, "transport_cost": travel,
                    "capital_required": (gross_cost + station) * qn + travel,
                    "weight_kg": qn * weight_unit,
                    "profit_per_focus": efields["profit_after_buffer"] / efocus,
                    "incremental_profit_per_focus": efields["incremental_focus_profit"] / efocus,
                    "without_focus_profit": efields["profit_after_buffer"] - efields["focus_return_gain"],
                    "inputs": estimated_inputs, "returns": estimated_returns,
                    "output": estimated_output, "caps": planning_caps,
                    **efields}
    estimate_blockers = list(dict.fromkeys(estimate_blockers))
    estimate_warnings = list(dict.fromkeys(estimate_warnings))
    if estimate is not None:
        estimate_warnings.insert(0, "Planning only: confirm current prices and cumulative order-book depth in Albion before trading")
        if cfg["return_mode"] == "sell":
            estimate_warnings.append("Returned-material proceeds assume you can also sell those materials at the quoted bids")
    row = {"id": f"{recipe['item_id']}|{buy_city}|{refine_city}|{sell_city}",
           "item_id": recipe["item_id"], "item_name": recipe["item_name"],
           "tier": recipe["tier"], "enchantment": recipe["enchantment"],
           "buy_city_id": buy_city, "buy_city": REFINING_CITIES[buy_city],
           "refine_city_id": refine_city, "refine_city": REFINING_CITIES[refine_city],
           "sell_city_id": sell_city, "sell_city": REFINING_CITIES[sell_city],
           "return_mode": cfg["return_mode"], "quantity": quantity,
           "focus_per_unit": focus, "focus_used": focus_used,
           "focus_source": "override" if focus_override is not None else "skill_formula",
           "return_rate": rf, "return_rate_without_focus": rn,
           "station_fee_per_unit": station if fee is not None or recipe["tier"] == 2 else None,
           "transport_cost": travel if ready else None,
           "profit_per_focus": totals["profit_after_buffer"] / focus_used if focus_used else None,
           "incremental_profit_per_focus": totals["incremental_focus_profit"] / focus_used if focus_used else None,
           "without_focus_profit": totals["profit_after_buffer"] - totals["focus_return_gain"] if ready else None,
           "reference_profit_per_focus": profit_unit / focus if reference_known else None,
           "reference_incremental_profit_per_focus": min(profit_unit, marginal_unit) / focus if reference_known else None,
           "reference_profit_per_unit": profit_unit if reference_known else None,
           "output_screen_pass": output_screen_pass,
           "scan_candidate": scan_candidate,
           "reference_only": not ready,
           "reference_output_price": output["price"],
           "volume_per_day": out_liquidity["volume"], "volatility_daily": out_liquidity["volatility"],
           "history_coverage": out_liquidity["coverage"], "quote_age_seconds": max(quote_ages, default=None),
           "capital_required": (gross_cost + station) * quantity + travel if ready else None,
           "weight_kg": quantity * weight_unit if ready else None,
           "estimated_minutes": cfg["transport_minutes"] if traveling else 0,
           "caps": caps, "depth_status": depth_status, "ready": ready,
           "estimate": estimate, "estimate_blockers": estimate_blockers,
           "estimate_warnings": estimate_warnings,
           "reasons": reasons, "notes": notes, "inputs": inputs, "returns": returned,
           "output": output, **totals}
    return row


def _sort_key(row):
    # Compare like-for-like first: live-verified, then explicit public estimates,
    # then unsupported reference math. Public references never outrank a verified
    # route, and hypothetical figures never masquerade as executable profit.
    if row["ready"]:
        return (3, row["incremental_profit_per_focus"] or 0,
                row["profit_after_buffer"] or 0, row["volume_per_day"] or 0, 0)
    if row["estimate"] is not None:
        est = row["estimate"]
        return (2, est["incremental_profit_per_focus"], est["profit_after_buffer"],
                row["volume_per_day"] or 0, 0)
    score = row["reference_incremental_profit_per_focus"]
    return (int(bool(row["scan_candidate"])), -len(row["estimate_blockers"]),
            row["volume_per_day"] or 0, score if score is not None else -1e100,
            row["reference_profit_per_unit"] or 0)


def build_refining(markets, settings, now):
    cfg = validate_refining_settings({}, settings)
    indexed = {(str(row.get("city_id")), row.get("item_id")): row for row in markets
               if isinstance(row, dict) and str(row.get("city_id")) in REFINING_CITIES
               and row.get("item_id") in REQUIRED_ITEMS}
    routes = {side: cfg["enabled_cities"] if cfg[side + "_city"] == "any" else [cfg[side + "_city"]]
              for side in ("buy", "refine", "sell")}
    candidates = 0
    plans = []
    # Keep the best procurement/destination combination for each recipe and
    # refinery: all refinery choices remain visible without thousands of near-
    # duplicate rows or implying that alternatives share independent budgets.
    for recipe in RECIPES:
        if not cfg["min_tier"] <= recipe["tier"] <= cfg["max_tier"] or recipe["enchantment"] > cfg["max_enchantment"]:
            continue
        for refinery in routes["refine"]:
            options = []
            for source, destination in itertools.product(routes["buy"], routes["sell"]):
                candidates += 1
                options.append(_candidate(recipe, source, refinery, destination, indexed, cfg, now))
            plans.append(max(options, key=_sort_key))
    plans.sort(key=_sort_key, reverse=True)
    eligible = [p for p in plans if p["ready"]]
    estimates = [p for p in plans if not p["ready"] and p["estimate"] is not None]
    notes = ["Rows are alternative uses of the same cash and focus budget; do not add their quantities together.",
             "Plans are ranked by the after-buffer silver that focus adds per focus point: the gain over refining the same batch without focus, or the whole profit when refining without focus would lose silver.",
             "The minimum daily sales threshold applies to finished leather; material legs are capped by their own historical volume, observed depth and volatility.",
             "Daily volume and volatility describe captured sell-order activity, not instant-buy demand or guaranteed fills.",
             "Station fees are saved manual inputs. Daily leather bonuses expire at their confirmed or manually entered boundary.",
             "Only the normal hide-plus-lower-leather recipe is modeled; faction-token substitutions are excluded.",
             "Public-price plans are conditional estimates, never proof of available order quantities or guaranteed immediate sales.",
             "Live-verified plans require fresh scans and known depth on every sold and purchased leg."]
    notes.append("Focus uses the game-data efficiency formula and rounds the modeled batch total up once. Check the in-game batch preview; a per-output focus override can match it.")
    if cfg["return_mode"] == "sell":
        notes.append("Sell returned ingredients in the refining city, then sell the leather at the destination. All modeled proceeds are cash, conditional on those sales.")
    else:
        notes.append("Retain mode includes replacement-cost inventory value in ranked profit. Cash profit is displayed separately.")
    return {"settings": cfg, "plans": plans,
            "summary": {"candidates": candidates, "eligible": len(eligible),
                        "estimates": len(estimates), "blocked": len(plans) - len(eligible) - len(estimates),
                        "scan_candidates": sum(bool(p["scan_candidate"]) for p in plans),
                        "best": eligible[0] if eligible else None,
                        "best_estimate": estimates[0] if estimates else None,
                        "missing_fee_cities": [REFINING_CITIES[c] for c in routes["refine"] if cfg["station_fees"][c] is None and cfg["max_tier"] > 2],
                        "notes": notes},
            "metadata": {"cities": [city_details(c, cfg) for c in REFINING_CITIES],
                         "recipes": list(RECIPES), "checked_at": "2026-10-23",
                         "source_commit": SOURCE_COMMIT, "source_commit_date": "2026-10-12T11:25:12Z",
                         "sources": [{"name": "Albion game recipes", "url": SOURCE_BASE + "items.json"},
                                     {"name": "Focus and nutrition constants", "url": SOURCE_BASE + "gamedata.json"},
                                     {"name": "Refiner skill bonuses", "url": SOURCE_BASE + "achievements.json"},
                                     {"name": "City production bonuses", "url": SOURCE_BASE + "craftingmodifiers.json"},
                                     {"name": "Daily event definitions", "url": SOURCE_BASE + "festivities.json"}],
                         "focus_formula": "base × 2^(-(30 × sum(levels) + 250 × tier level) / 10000)",
                         "return_formula": "production bonus / (1 + production bonus); focus adds 0.59",
                         "station_fee_formula": "item value × 0.1125 × silver per 100 nutrition / 100; T2 is free",
                         "route_grouping": "Best procurement and destination pair for each item and refining city"}}
