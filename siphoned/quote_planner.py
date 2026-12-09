"""Shared quote prices, fee arithmetic, and constraints for local maker plans.

These are conditional order plans. Quote priority and sell-side public history
do not identify a player's fill probability or an optimal order size.
"""
from __future__ import annotations

import math

from .values import as_number, as_positive, is_fresh


DEFAULT_QUOTE_SETTINGS = {
    "pricing_mode": "improve", "buy_offset": 1, "sell_offset": 1,
    "midpoint_override": None, "spread": None, "manual_buy": None,
    "manual_sell": None, "min_profit_per_unit": 0, "sizing_mode": "turnover",
    "market_share": None, "target_roi": None, "price_buffer_fraction": None,
    "hold_own_best": True, "anchor_mode": "market", "history_days": 28,
    "volatility_multiplier": 1, "volatility_horizon_days": 1,
}


def validate_quote_settings(current, changes):
    """Return a complete profile, preserving None for inherited settings."""
    if not isinstance(changes, dict) or (current is not None and not isinstance(current, dict)):
        raise ValueError("Quote settings must be a JSON object.")
    unknown = set(changes) - set(DEFAULT_QUOTE_SETTINGS)
    if unknown:
        raise ValueError("Unknown quote setting: " + str(sorted(unknown, key=str)[0]))
    result = {**DEFAULT_QUOTE_SETTINGS,
              **{key: value for key, value in (current or {}).items() if key in DEFAULT_QUOTE_SETTINGS},
              **changes}
    enums = {"pricing_mode": ("improve", "tight", "midpoint", "manual", "volatility"),
             "sizing_mode": ("turnover", "capital"), "anchor_mode": ("market", "history", "manual")}
    nullable = {"midpoint_override", "spread", "manual_buy", "manual_sell",
                "market_share", "target_roi", "price_buffer_fraction"}
    positive = {"midpoint_override", "spread", "manual_buy", "manual_sell", "volatility_horizon_days"}
    limits = {"market_share": 1, "target_roi": 10, "price_buffer_fraction": .9,
              "history_days": 365, "volatility_multiplier": 10, "volatility_horizon_days": 30}
    for key, value in result.items():
        if key in enums:
            if value not in enums[key]:
                raise ValueError(f"Choose a valid {key.replace('_', ' ')}.")
        elif key == "hold_own_best":
            if not isinstance(value, bool):
                raise ValueError("Hold own best must be true or false.")
        elif value is None and key in nullable:
            continue
        else:
            value = as_number(value)
            if value is None or value < 0 or value > limits.get(key, 1e15) or (key in positive and value <= 0):
                raise ValueError(f"Set a valid {key.replace('_', ' ')}.")
            if key == "history_days":
                if value < 1 or value != int(value):
                    raise ValueError("History days must be a whole number from 1 to 365.")
                value = int(value)
            result[key] = value
    return result


def spendable_cash(cfg):
    """Free silver already excludes escrow; do not deduct it a second time."""
    return max(0.0, min(cfg["free_silver"], cfg["bankroll"]) - cfg["bankroll"] * cfg["reserve_fraction"])


def unit_economics(buy, sell, cfg, kind="maker"):
    """The canonical one-unit fee/cash model used by every route and bound."""
    if as_positive(buy) is None or as_positive(sell) is None:
        return None
    buy_setup = buy * cfg["setup_fee"] if kind == "maker" else 0.0
    sell_setup = sell * cfg["setup_fee"] if kind != "instant" else 0.0
    tax = sell * cfg["tax_rate"]
    buffer = sell * cfg["price_buffer_fraction"]
    profit = sell - tax - sell_setup - buy - buy_setup
    result = {"purchase_cost": buy, "buy_setup_fee": buy_setup, "sell_setup_fee": sell_setup,
              "sales_tax": tax, "sale_gross": sell, "sale_net": sell - tax - sell_setup,
              "cash_required": buy + buy_setup + sell_setup,
              "profit": profit, "buffer_amount": buffer, "buffered_profit": profit - buffer}
    return result if all(math.isfinite(value) for value in result.values()) else None


def trade_totals(unit, quantity, travel_cost=0):
    """Scale the shared unit model and apply fixed travel exactly once."""
    result = {key: value * quantity for key, value in unit.items()}
    result["cash_required"] += travel_cost
    result["profit"] -= travel_cost
    result["buffered_profit"] -= travel_cost
    result.update(profit_per_unit=result["profit"] / quantity,
                  buffered_profit_per_unit=result["buffered_profit"] / quantity,
                  roi=result["buffered_profit"] / result["cash_required"])
    return result


def _up(value, tick):
    return round(math.ceil(value / tick - 1e-10) * tick, 10)


def _down(value, tick):
    return round(math.floor(value / tick + 1e-10) * tick, 10)


def _aligned(price, tick):
    return as_positive(price) is not None and abs(price / tick - round(price / tick)) <= 1e-8


def _meets(buy, sell, cfg, margin):
    unit = unit_economics(buy, sell, cfg)
    return bool(unit and buy < sell and unit["buffered_profit"] > 0
                and unit["buffered_profit"] + 1e-8 >= margin
                and unit["buffered_profit"] + 1e-8 >= cfg["target_roi"] * unit["cash_required"])


def _coefficients(cfg):
    return 1 + cfg["setup_fee"], 1 - cfg["tax_rate"] - cfg["setup_fee"] - cfg["price_buffer_fraction"], cfg["setup_fee"]


def minimum_sell_price(buy, cfg, margin=0):
    if as_positive(buy) is None:
        return None
    a, b, c = _coefficients(cfg)
    roi, tick = cfg["target_roi"], cfg["tick_size"]
    if b <= 0 or b - roi * c <= 0:
        return None
    sell = _up(max((a * buy + margin) / b, a * buy * (1 + roi) / (b - roi * c), buy + tick), tick)
    for _ in range(3):
        if _meets(buy, sell, cfg, margin):
            return sell
        sell += tick
    return None


def maximum_buy_price(sell, cfg, margin=0):
    if as_positive(sell) is None:
        return None
    a, b, c = _coefficients(cfg)
    roi, tick = cfg["target_roi"], cfg["tick_size"]
    buy = _down(min((b * sell - margin) / a, sell * (b - roi * c) / (a * (1 + roi)), sell - tick), tick)
    for _ in range(3):
        if buy > 0 and _meets(buy, sell, cfg, margin):
            return buy
        buy -= tick
    return None


def minimum_symmetric_quotes(center, cfg, margin=0):
    """Smallest tick-compatible symmetric spread satisfying all unit targets."""
    if as_positive(center) is None:
        return None
    a, b, c = _coefficients(cfg)
    roi, tick = cfg["target_roi"], cfg["tick_size"]
    total = round(math.floor(2 * center / tick + .5) * tick, 10)
    denominator = a + b + roi * (a - c)
    if b <= 0 or denominator <= 0 or b - roi * c <= 0:
        return None
    buy = _down(min((b * total - margin) / (a + b),
                    total * (b - roi * c) / denominator, (total - tick) / 2), tick)
    for _ in range(3):
        sell = round(total - buy, 10)
        if buy > 0 and _meets(buy, sell, cfg, margin):
            return buy, sell
        buy -= tick
    return None


def _competitiveness(price, bid, ask, side):
    if price is None or bid is None or ask is None:
        return "unknown"
    if (side == "buy" and price >= ask) or (side == "sell" and price <= bid):
        return "crosses"
    best = bid if side == "buy" else ask
    if math.isclose(price, best, rel_tol=0, abs_tol=1e-8):
        return "joins"
    return "improves" if (price > best if side == "buy" else price < best) else "behind"


def competitive_diagnostics(city, bid, ask, center, minimum, cfg, margin, now):
    """Explain infeasible targets without creating or sizing replacement quotes.

    The widest strictly improving pair maximizes the one-unit return and margin
    within this observed book. It is a reference, independent of wallet, stock,
    fill rates, and the selected anchor. It is never passed to route sizing.
    """
    tick = cfg["tick_size"]

    def pair(buy, sell):
        unit = unit_economics(buy, sell, cfg)
        if not unit or buy >= sell or unit["cash_required"] <= 0:
            return None
        return {"buy_price": buy, "sell_price": sell, "spread": sell - buy,
                "midpoint": (buy + sell) / 2,
                "profit_per_unit": unit["profit"],
                "buffer_per_unit": unit["buffer_amount"],
                "buffered_profit_per_unit": unit["buffered_profit"],
                "cash_per_unit": unit["cash_required"],
                "roi": unit["buffered_profit"] / unit["cash_required"],
                "meets_targets": _meets(buy, sell, cfg, margin)}

    result = {"fresh": bool(bid is not None and ask is not None
                            and city.get("bid_source") in ("local", "public")
                            and city.get("ask_source") in ("local", "public")
                            and is_fresh(city.get("bid_seen"), now, cfg["max_quote_age_seconds"])
                            and is_fresh(city.get("ask_seen"), now, cfg["max_quote_age_seconds"])),
              "tick_size": tick, "target_roi": cfg["target_roi"],
              "min_profit_per_unit": margin, "setup_fee": cfg["setup_fee"],
              "tax_rate": cfg["tax_rate"], "price_buffer_fraction": cfg["price_buffer_fraction"],
              "market": None, "anchor": None,
              "required": pair(*minimum) if minimum else None, "blocked_by": []}
    if _coefficients(cfg)[1] <= 0:
        result["blocked_by"].append("no_profit")
        return result
    if bid is None or ask is None or bid >= ask:
        result["blocked_by"].append("no_space")
        return result
    buy = round(_down(bid, tick) + tick, 10)
    sell = round(_up(ask, tick) - tick, 10)
    if not (bid < buy < sell < ask):
        result["blocked_by"].append("no_space")
        return result
    result["market"] = market = pair(buy, sell)
    if market is None:
        result["blocked_by"].append("no_space")
        return result
    if center is not None:
        total = round(2 * center, 10)
        anchored_buy = _up(max(buy, total - sell), tick)
        anchored_sell = round(total - anchored_buy, 10)
        if bid < anchored_buy < anchored_sell < ask:
            result["anchor"] = pair(anchored_buy, anchored_sell)
    if market["buffered_profit_per_unit"] <= 0:
        result["blocked_by"].append("no_profit")
    if market["buffered_profit_per_unit"] + 1e-8 < cfg["target_roi"] * market["cash_per_unit"]:
        result["blocked_by"].append("target_roi")
    if market["buffered_profit_per_unit"] + 1e-8 < margin:
        result["blocked_by"].append("unit_margin")
    if market["meets_targets"] and not (result["anchor"] and result["anchor"]["meets_targets"]):
        result["blocked_by"].append("anchor")
    return result


def make_quote_plan(city, cfg, now):
    """Quote diagnostics only; arb._route remains the single route calculator."""
    errors, notes = [], []
    try:
        profile = city.get("quote_settings")
        settings = validate_quote_settings({}, profile if profile is not None else {})
    except (ValueError, TypeError, AttributeError) as error:
        settings = dict(DEFAULT_QUOTE_SETTINGS)
        errors.append(str(error))
    effective = dict(settings)
    for key in ("market_share", "target_roi", "price_buffer_fraction"):
        if effective[key] is None:
            effective[key] = cfg[key]
    config = {**cfg, **{key: effective[key] for key in ("market_share", "target_roi", "price_buffer_fraction")}}
    if config["tax_rate"] + config["setup_fee"] + config["price_buffer_fraction"] >= 1:
        errors.append("Fees and the selected buffer leave no sale proceeds")
    bid, ask = as_positive(city.get("bid")), as_positive(city.get("ask"))
    midpoint = (bid + ask) / 2 if bid is not None and ask is not None else None
    market_spread = ask - bid if midpoint is not None else None
    history = {"lookback_days": settings["history_days"], "start": None, "end": None,
               "anchor_price": None, "volatility_daily": None, "observed_days": 0,
               "expected_days": settings["history_days"], "return_count": 0,
               "latest": None, "volatility_latest": None, "coverage": 0,
               "source": "unavailable", "notes": []}
    if isinstance(city.get("quote_history"), dict):
        history.update(city["quote_history"])
    anchor_mode, pricing_mode = settings["anchor_mode"], settings["pricing_mode"]
    needs_center = pricing_mode in ("tight", "midpoint", "volatility")
    anchor = midpoint if anchor_mode == "market" else (as_positive(history.get("anchor_price"))
             if anchor_mode == "history" else settings["midpoint_override"])
    anchor_source = {"market": "market_midpoint", "history": "history", "manual": "manual"}[anchor_mode]
    if anchor is None:
        if needs_center:
            errors.append("Load a valid historical anchor" if anchor_mode == "history" else
                          "Enter a manual midpoint" if anchor_mode == "manual" else "Observe both market sides for a midpoint")
        anchor_source = "unavailable"
    needs_history = (needs_center and anchor_mode == "history") or pricing_mode == "volatility"
    if needs_history:
        if history.get("lookback_days") != settings["history_days"]:
            errors.append("Load history for the selected lookback window")
        if not is_fresh(history.get("latest"), now, cfg["max_history_age_hours"] * 3600):
            errors.append("Refresh history: its latest completed day is missing or too old")
        notes.append("Community history is based on sell orders; its activity is a proxy, not your buy-order fill rate.")
    center = math.floor(2 * anchor / cfg["tick_size"] + .5) * cfg["tick_size"] / 2 if anchor is not None else None
    minimum = minimum_symmetric_quotes(center, config, settings["min_profit_per_unit"])
    minimum_spread = minimum[1] - minimum[0] if minimum else None
    buy = sell = volatility_width = None
    tick = cfg["tick_size"]
    if pricing_mode == "improve":
        orders = city.get("open_orders", [])
        own = lambda side, price: settings["hold_own_best"] and price is not None and any(
            order.get("side") == side and as_number(order.get("unit_price")) == price for order in orders)
        buy = bid if own("buy", bid) else _up(bid + settings["buy_offset"], tick) if bid is not None else None
        sell = ask if own("sell", ask) else _down(ask - settings["sell_offset"], tick) if ask is not None else None
    elif pricing_mode == "manual":
        buy, sell = settings["manual_buy"], settings["manual_sell"]
    elif pricing_mode == "tight":
        if minimum and bid is not None and ask is not None and minimum[0] > bid and minimum[1] < ask:
            buy, sell = minimum
        else:
            errors.append("The fee and profit targets do not fit quotes that improve both market sides")
    elif center is not None:
        width = settings["spread"]
        if pricing_mode == "volatility":
            # A spread saved for midpoint mode is not a substitute for a valid,
            # fresh volatility estimate when the pricing method changes.
            width = None
            sigma = as_number(history.get("volatility_daily"))
            if sigma is None or sigma < 0 or (as_number(history.get("return_count")) or 0) < 3:
                errors.append("Load enough contiguous daily returns for a volatility estimate")
            if not is_fresh(history.get("volatility_latest"), now, cfg["max_history_age_hours"] * 3600):
                errors.append("Refresh volatility history: its latest daily price change is missing or too old")
            if minimum_spread is None:
                errors.append("The selected fee and profit targets have no feasible positive quote pair")
            if not errors:
                volatility_width = 2 * anchor * settings["volatility_multiplier"] * sigma * math.sqrt(settings["volatility_horizon_days"])
                width = max(volatility_width, minimum_spread)
        elif width is None:
            width = market_spread - 2 * tick if market_spread is not None else None
        if width is not None and math.isfinite(width) and width > 0:
            buy, sell = _down(center - width / 2, tick), _up(center + width / 2, tick)
        elif pricing_mode != "volatility":
            errors.append("Choose a positive quote spread")
    # Method/profile errors invalidate both sides. A separate invalid or absent
    # manual buy must not prevent listing already-owned stock at a valid sell.
    price_method_errors = bool(errors)
    if bid is not None and ask is not None and bid >= ask:
        errors.append("Refresh the crossed market snapshot before quoting")
    for side, price in (("buy", buy), ("sell", sell)):
        if as_positive(price) is None:
            # An automatic method already explained why it could not quote.
            # Asking for manual prices here obscures that actual constraint.
            if pricing_mode == "manual" or not price_method_errors:
                errors.append(f"Set a positive {side} quote")
        elif not _aligned(price, tick):
            errors.append(f"The {side} quote must align to the selected tick")
    if buy is not None and ask is not None and buy >= ask:
        errors.append("The buy quote must rest below the current ask")
    if sell is not None and bid is not None and sell <= bid:
        errors.append("The sell quote must rest above the current bid")
    if buy is not None and sell is not None and buy >= sell:
        errors.append("Keep the buy quote below the sell quote")
    competitive_buy = _competitiveness(buy, bid, ask, "buy")
    competitive_sell = _competitiveness(sell, bid, ask, "sell")
    notes.append("Price priority uses observed quotes; it does not predict fills.")
    if "behind" in (competitive_buy, competitive_sell):
        notes.append("At least one quote sits behind the current best price and may wait longer.")
    sell_valid = (not price_method_errors and _aligned(sell, tick) and bid is not None and ask is not None
                  and bid < ask and sell > bid
                  and city.get("bid_source") in ("local", "public")
                  and city.get("ask_source") in ("local", "public")
                  and is_fresh(city.get("bid_seen"), now, cfg["max_quote_age_seconds"])
                  and is_fresh(city.get("ask_seen"), now, cfg["max_quote_age_seconds"]))
    return {"settings": settings, "effective_settings": effective, "config": config,
            "city_id": city["city_id"], "city": city["city"], "key": city["key"],
            "bid": bid, "ask": ask, "market_midpoint": midpoint, "market_spread": market_spread,
            "anchor_mode": anchor_mode, "anchor_price": anchor, "anchor_source": anchor_source,
            "history": history, "volatility_width": volatility_width,
            "competitive_diagnostics": competitive_diagnostics(
                city, bid, ask, center, minimum, config, settings["min_profit_per_unit"], now),
            "buy_price": buy, "sell_price": sell,
            "quote_midpoint": (buy + sell) / 2 if buy is not None and sell is not None else None,
            "quote_spread": sell - buy if buy is not None and sell is not None else None,
            "minimum_spread": minimum_spread,
            "minimum_sell_price": minimum_sell_price(buy, config, settings["min_profit_per_unit"]),
            "maximum_buy_price": maximum_buy_price(sell, config, settings["min_profit_per_unit"]),
            "buy_competitiveness": competitive_buy, "sell_competitiveness": competitive_sell,
            "sell_valid": bool(sell_valid), "errors": list(dict.fromkeys(errors)), "notes": notes}
