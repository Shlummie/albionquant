"""Conservative, deterministic recommendations for Albion market snapshots.

These are rule-based recommendations, not a claim of optimal execution.  Nothing
in this module infers fills from disappeared orders or spends hypothetical sales
proceeds.  Quantities are whole items; all prices and cash are silver.
"""

from __future__ import annotations

import math
from typing import Any

from .values import as_number, as_positive, quote_age


DEFAULT_SETTINGS = {
    "bankroll": 0,
    "free_silver": 0,
    "premium": True,
    "setup_fee": 0.025,
    "tax_rate": 0.04,
    "target_roi": 0.05,
    "price_buffer_fraction": 0.02,
    "max_item_fraction": 0.05,
    "market_share": 0.02,
    "holding_days": 1,
    "max_quote_age_seconds": 120,
    "max_history_age_hours": 48,
    "downside_fraction": 0.10,
    "max_loss_fraction": 0.005,
    "reserve_fraction": 0.10,
    "tick_size": 1,
    "max_history_deviation": 0.50,
    "inventory_skew_fraction": 0.20,
    "max_inventory_discount_fraction": 0.02,
    "reprice_min_age_minutes": 30,
    "reprice_min_ticks": 3,
    "reprice_extra_fill_fraction": 0.10,
}


def _units(value: Any) -> int:
    return max(0, math.floor(as_number(value, 0)))


def _floor_ratio(numerator: float, denominator: float) -> int:
    if numerator <= 0 or denominator <= 0:
        return 0
    ratio = numerator / denominator
    return max(0, math.floor(ratio + 1e-10)) if math.isfinite(ratio) else 0


def _tick_down(value: float, tick: float) -> float:
    return round(math.floor(value / tick + 1e-10) * tick, 10)


def _tick_up(value: float, tick: float) -> float:
    return round(math.ceil(value / tick - 1e-10) * tick, 10)


def _safe_json(value: Any) -> Any:
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {key: _safe_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_safe_json(item) for item in value]
    return value


def _settings(settings: dict | None) -> dict:
    supplied = settings or {}
    result = {**DEFAULT_SETTINGS, **supplied}
    if "tax_rate" not in supplied:
        result["tax_rate"] = 0.04 if result["premium"] else 0.08
    for key, fallback in DEFAULT_SETTINGS.items():
        if key == "premium":
            continue
        result[key] = max(0.0, as_number(result.get(key), fallback))
    for key in ("max_item_fraction", "market_share", "downside_fraction",
                "max_loss_fraction", "reserve_fraction", "inventory_skew_fraction",
                "reprice_extra_fill_fraction"):
        result[key] = min(1.0, result[key])
    result["max_inventory_discount_fraction"] = min(0.5, result["max_inventory_discount_fraction"])
    result["tick_size"] = result["tick_size"] or 1.0
    result["holding_days"] = max(0.01, result["holding_days"])
    result["reprice_min_ticks"] = max(1.0, result["reprice_min_ticks"])
    return result


def _open_orders(market: dict) -> list[dict]:
    """Only explicit local order records can influence our own-quote handling."""
    orders = market.get("open_orders")
    if not isinstance(orders, list):
        return []
    return [order for order in orders if isinstance(order, dict)
            and order.get("status") == "open" and order.get("side") in ("buy", "sell")
            and order.get("key", market.get("key")) == market.get("key")
            and _units(order.get("remaining_quantity")) > 0
            and as_positive(order.get("unit_price")) is not None]


def _quote_math(buy: float | None, sell: float | None, bid: float | None,
                daily_sales: float | None, cfg: dict) -> dict:
    fee, tax = cfg["setup_fee"], cfg["tax_rate"]
    retention = 1 - fee - tax
    buffered_retention = retention - cfg["price_buffer_fraction"]
    result = {"acquisition": None, "before_buffer": None, "profit": None,
              "roi": None, "ceiling": None, "floor": None, "unit_cash": None,
              "capital_cap": 0, "volume_cap": 0, "risk_cap": 0,
              "target": 0, "stress_loss": None}
    if buy is None or sell is None or bid is None or buy <= 0 or sell <= 0 or buffered_retention <= 0:
        return result
    acquisition = buy * (1 + fee)
    profit = sell * buffered_retention - acquisition
    unit_cash = acquisition + sell * fee
    capital_cap = _floor_ratio(cfg["bankroll"] * cfg["max_item_fraction"], acquisition)
    volume_cap = _units((daily_sales or 0) * cfg["holding_days"])
    # Stress liquidation crosses the observed bid and pays tax, rather than
    # assuming the new ask can be filled. Include a previously paid sale fee.
    stress_exit = bid * (1 - cfg["downside_fraction"]) * (1 - tax)
    stress_loss = max(0.0, unit_cash - stress_exit)
    risk_cap = (_floor_ratio(cfg["bankroll"] * cfg["max_loss_fraction"], stress_loss)
                if stress_loss > 0 else None)
    result.update(acquisition=acquisition, before_buffer=sell * retention - acquisition,
                  profit=profit, roi=profit / acquisition,
                  ceiling=_tick_down(sell * buffered_retention /
                                     ((1 + fee) * (1 + cfg["target_roi"])), cfg["tick_size"]),
                  floor=_tick_up(acquisition * (1 + cfg["target_roi"]) /
                                 buffered_retention, cfg["tick_size"]),
                  unit_cash=unit_cash, capital_cap=capital_cap, volume_cap=volume_cap,
                  risk_cap=risk_cap, target=min(capital_cap, volume_cap,
                      risk_cap if risk_cap is not None else capital_cap), stress_loss=stress_loss)
    return result


def _repricing(row: dict, orders: list[dict], cfg: dict, now: float,
               acquisition_basis: float | None) -> list[dict]:
    """Compare the full reprice cost with a stated extra-fill scenario.

    This is a break-even calculation, not an inferred fill probability. Prices
    alone cannot establish queue position or how many extra units will execute.
    Already recorded placement fees are sunk and are not charged here again.
    """
    results = []
    fee, tax, tick = cfg["setup_fee"], cfg["tax_rate"], cfg["tick_size"]
    for order in orders:
        side = order["side"]
        quantity = _units(order.get("remaining_quantity"))
        current = as_positive(order.get("unit_price"))
        proposed = row["buy_price"] if side == "buy" else row["sell_price"]
        age = quote_age(order.get("last_repriced_at") or order.get("placed_at"), now)
        age_minutes = age / 60 if age is not None else None
        extra_fee = quantity * proposed * fee if proposed is not None else None
        daily_sales = row["modeled_daily_sales"]
        baseline_units = (min(quantity, max(0.0, daily_sales) * cfg["holding_days"])
                          if daily_sales is not None else None)
        extra_units = (min(max(0, quantity - math.ceil(baseline_units)),
                           _units(quantity * cfg["reprice_extra_fill_fraction"]))
                       if baseline_units is not None else None)
        price_difference = ((proposed - current) if side == "buy" else (current - proposed)) \
            if proposed is not None else None
        concession_per_unit = (max(0.0, price_difference) * (1 if side == "buy" else 1 - tax)
                               if price_difference is not None else None)
        concession = (baseline_units * concession_per_unit
                      if baseline_units is not None and concession_per_unit is not None else None)
        # For a sale, the order's initial fee was already paid. The reprice fee
        # below is paid on ALL remaining units, not just the assumed extra fills.
        # A buy scenario also assumes the extra items can later be sold at the
        # displayed ask, with a fresh sell listing fee and the price buffer.
        margin = None
        if proposed is not None:
            if side == "sell" and acquisition_basis is not None:
                margin = proposed * (1 - tax - cfg["price_buffer_fraction"]) - acquisition_basis
            elif side == "buy" and row["sell_price"] is not None:
                margin = row["sell_price"] * (1 - tax - fee - cfg["price_buffer_fraction"]) - proposed
        break_even = (max(0, math.ceil((extra_fee + concession) / margin - 1e-12))
                      if margin is not None and margin > 0 and extra_fee is not None
                      and concession is not None else None)
        benefit = (extra_units * margin - extra_fee - concession
                   if extra_units is not None and margin is not None and extra_fee is not None
                   and concession is not None else None)
        extra_escrow = max(0.0, (proposed - current) * quantity) \
            if side == "buy" and proposed is not None else 0.0
        cash_needed = extra_fee + extra_escrow if extra_fee is not None else None
        advice = {"order_id": order.get("id"), "side": side,
                  "current_price": current, "suggested_price": proposed,
                  "remaining_quantity": quantity, "age_minutes": age_minutes,
                  "additional_fee": extra_fee, "price_concession": concession,
                  "price_concession_per_unit": concession_per_unit,
                  "baseline_expected_units": baseline_units,
                  "break_even_extra_units": break_even, "scenario_extra_units": extra_units,
                  "scenario_benefit": benefit, "scenario_unit_margin": margin,
                  "additional_escrow": extra_escrow, "additional_cash_required": cash_needed,
                  "scenario_days": cfg["holding_days"],
                  "scenario_fill_fraction": cfg["reprice_extra_fill_fraction"],
                  "status": "hold", "reason": ""}
        relevant_age = row["bid_age"] if side == "buy" else row["ask_age"]
        if relevant_age is None or relevant_age > cfg["max_quote_age_seconds"] \
                or (side == "buy" and (row["ask_age"] is None or row["ask_age"] > cfg["max_quote_age_seconds"])):
            advice.update(status="stale", reason="Refresh the relevant market quotes before considering a reprice.")
        elif proposed is None or fee + tax + cfg["price_buffer_fraction"] >= 1:
            advice.update(status="blocked", reason="No valid quote or fee configuration for this calculation.")
        elif row.get("_history_outlier"):
            advice.update(status="blocked", reason="The observed quote is a historical-price outlier; verify it first.")
        elif side == "buy" and row["_blockers"]:
            advice.update(status="blocked", reason="The proposed buy does not pass the current margin, data, or capital rules.")
        elif side == "buy" and row["position"]["owned_units"] + row["position"]["open_buy_units"] > row["inventory_target"]:
            advice.update(status="blocked", reason="Owned stock plus open buys already exceeds the target; review quantity before bidding more aggressively.")
        elif price_difference <= 0:
            advice["reason"] = "The recorded order is already as competitive as the proposed quote; do not pay a fee to chase your own price."
        elif price_difference + 1e-9 < cfg["reprice_min_ticks"] * tick:
            advice["reason"] = "The price improvement is smaller than the configured minimum move."
        elif age_minutes is None:
            advice.update(status="blocked", reason="The order age is unknown or invalid; confirm when it was placed or last repriced.")
        elif age_minutes < cfg["reprice_min_age_minutes"]:
            advice["reason"] = "Wait for the configured reprice cooldown before paying another fee."
        elif daily_sales is None or daily_sales <= 0:
            advice.update(status="blocked", reason="A positive turnover estimate is needed for the waiting-time scenario.")
        elif margin is None:
            advice.update(status="blocked", reason="The held stock's acquisition cost is unknown; a profitable reprice cannot be established.")
        elif margin <= 0:
            advice.update(status="blocked", reason="Additional fills would have no positive buffered margin at this price.")
        elif cash_needed is not None and cash_needed > cfg["free_silver"] + 1e-9:
            advice.update(status="blocked", reason="Free silver cannot cover the new setup fee and any extra buy escrow.")
        elif benefit is not None and benefit > 1e-9:
            advice.update(status="review", reason="The hypothetical extra-fill scenario covers the reprice fee and price concession; review before changing the order.")
        else:
            advice["reason"] = "The hypothetical extra fills do not cover the full reprice fee and concession; keep the order under these assumptions."
        advice["assumption"] = (
            f"Assumes up to {cfg['reprice_extra_fill_fraction']:.0%} of remaining units fill additionally within "
            f"{cfg['holding_days']:g} day(s), beyond the stated baseline. This is not a measured fill probability. "
            + ("Extra buy fills are also assumed to resell at the displayed ask; sales turnover does not measure buy fills. " if side == "buy" else "")
            + "Each order is evaluated separately; the same free silver cannot fund every suggestion at once.")
        results.append(advice)
    return results


def recommend(markets: list[dict], positions: dict, settings: dict,
              now: float) -> list[dict]:
    """Return one recommendation row per market, in its original input order.

    ``owned_units`` includes inventory already listed for sale.  ``free_silver``
    must exclude cash already escrowed in open buy orders.  ``avg_buy_price`` is
    the raw price paid, before order fees. Managed-ledger fees are already
    expensed; a historical buy fee is modeled only for legacy manual positions.

    profit_per_unit / roi include the configured price buffer.  buy_ceiling and
    sell_floor achieve target ROI after that buffer, absent additional relists.
    cash_required includes existing-stock sell fees, new-buy cash, and a reserve
    for listing newly purchased stock.  The cash buffer (reserve_fraction times
    bankroll) applies to new purchases; fees to sell existing stock get priority.

    estimated_silver_per_day is conditional potential at the inventory target,
    BEFORE allocating shared cash. allocated_silver_per_day also caps that
    scenario by owned, pending, and newly allocated units over holding_days.
    Neither is a forecast of guaranteed executions or realized P&L.

    Explicit tax_rate overrides Premium. Omit tax_rate to derive 4% / 8%.
    """
    cfg = _settings(settings)
    now = as_number(now, 0.0)
    fee, tax = cfg["setup_fee"], cfg["tax_rate"]
    retention = 1.0 - fee - tax
    buffered_retention = retention - cfg["price_buffer_fraction"]
    tick = cfg["tick_size"]
    rows: list[dict] = []

    for market in markets:
        row = dict(market)
        raw_position = (positions or {}).get(market.get("key"), {}) or {}
        owned = _units(raw_position.get("owned_units"))
        listed = min(owned, _units(raw_position.get("listed_units")))
        pending = _units(raw_position.get("open_buy_units"))
        cost_basis = as_number(raw_position.get("avg_buy_price"))
        if cost_basis is not None and cost_basis < 0:
            cost_basis = None
        acquisition_basis = (cost_basis * (1 if raw_position.get("ledger_managed") else 1 + fee)
                             if cost_basis is not None else None)
        own_sales = as_number(raw_position.get("own_sales_per_day"))
        if own_sales is not None and own_sales < 0:
            own_sales = None
        position = {
            **raw_position,
            "owned_units": owned,
            "listed_units": listed,
            "open_buy_units": pending,
            "avg_buy_price": cost_basis,
            "own_sales_per_day": own_sales,
        }
        bid, ask = as_positive(market.get("bid")), as_positive(market.get("ask"))
        bid_age = quote_age(market.get("bid_seen"), now)
        ask_age = quote_age(market.get("ask_seen"), now)
        bid_fresh = bid is not None and bid_age is not None and bid_age <= cfg["max_quote_age_seconds"]
        ask_fresh = ask is not None and ask_age is not None and ask_age <= cfg["max_quote_age_seconds"]
        history_age = quote_age(market.get("history_seen"), now)
        history_fresh = history_age is not None and history_age <= cfg["max_history_age_hours"] * 3600
        volume = as_number(market.get("daily_volume"))
        execution_sales = as_number(raw_position.get("execution_sales_per_day"))
        observation_days = as_number(raw_position.get("execution_observation_days"), 0)
        if execution_sales is not None and (execution_sales < 0 or observation_days < 1):
            execution_sales = None
        modeled_sales = own_sales
        turnover_source = "own_estimate" if own_sales is not None else "unavailable"
        if modeled_sales is None and execution_sales is not None:
            modeled_sales, turnover_source = execution_sales, "logged_executions"
        if modeled_sales is None and history_fresh and volume is not None and volume >= 0:
            modeled_sales = volume * cfg["market_share"]
            turnover_source = "public_history"

        orders = _open_orders(market)
        own_best_bid = bid_fresh and any(order["side"] == "buy" and
            abs(as_positive(order["unit_price"]) - bid) < 1e-8 for order in orders)
        own_best_ask = ask_fresh and any(order["side"] == "sell" and
            abs(as_positive(order["unit_price"]) - ask) < 1e-8 for order in orders)
        buy_price = round(_tick_down(bid, tick) + (0 if own_best_bid else tick), 10) if bid is not None else None
        sell_price = round(_tick_up(ask, tick) - (0 if own_best_ask else tick), 10) if ask is not None else None
        if sell_price is not None and sell_price <= 0:
            sell_price = None
        base_buy_price, base_sell_price = buy_price, sell_price
        blockers: list[str] = []
        notes: list[str] = []
        block_status = "insufficient_data"
        if bid is None or ask is None:
            blockers.append("Missing positive buy or sell quote")
        elif not bid_fresh or not ask_fresh:
            blockers.append("Quote is stale or its timestamp is missing/invalid")
            block_status = "stale"
        elif bid >= ask or sell_price is None or buy_price >= sell_price:
            blockers.append("Crossed quotes or no spread remains after price improvement")
            block_status = "crossed"
        if buffered_retention <= 0 or tax >= 1 or fee >= 1:
            blockers.append("Fee and buffer settings leave no positive sale proceeds")
            block_status = "invalid_settings"

        historic_price = as_positive(market.get("history_price"))
        history_outlier = False
        if history_fresh and historic_price is not None:
            if any(abs(price / historic_price - 1) > cfg["max_history_deviation"]
                   for price in (bid, ask) if price is not None):
                blockers.append("Observed quote deviates too far from recent historical price")
                block_status = "history_outlier"
                history_outlier = True

        baseline = _quote_math(buy_price, sell_price, bid, modeled_sales, cfg)
        exposure = owned + pending
        utilization = (exposure / baseline["target"] if baseline["target"] > 0
                       else (1.0 if exposure > 0 else 0.0))
        severity = min(1.0, utilization)
        if cfg["inventory_skew_fraction"] > 0 and buy_price is not None \
                and sell_price is not None and buffered_retention > 0 and buy_price < sell_price:
            spread = sell_price - buy_price
            shift = _tick_down(spread * cfg["inventory_skew_fraction"] * severity, tick)
            buy_price = max(tick, buy_price - shift)
            # A recorded ask at the observed best can be ours. Matching prices
            # do not prove queue ownership; staying put avoids repeated self cuts.
            ask_shift = (0 if own_best_ask else _tick_down(min(shift,
                base_sell_price * cfg["max_inventory_discount_fraction"]), tick))
            candidate_ask = sell_price - ask_shift
            roi_floor = _tick_up(buy_price * (1 + fee) * (1 + cfg["target_roi"]) / buffered_retention, tick)
            sell_price = (max(candidate_ask, roi_floor) if roi_floor <= base_sell_price
                          else base_sell_price)
        # The stock protection also applies to a valid ask-only observation:
        # selling inventory does not require an available or fresh buy quote.
        if cfg["inventory_skew_fraction"] > 0 and sell_price is not None \
                and owned and acquisition_basis is not None and retention > 0:
            held_floor = _tick_up(acquisition_basis / retention, tick)
            sell_price = max(sell_price, held_floor)
            if sell_price > base_sell_price:
                blockers.append("Held-stock cost floor is above the observed competitive ask; buying paused")
                if block_status == "insufficient_data":
                    block_status = "cost_basis_floor"
                notes.append("Sale quote protects the known cost basis but may wait behind cheaper offers")
        if buy_price is not None and bid is not None and buy_price < bid:
            notes.append("The shaded bid is below the observed best; turnover at this less competitive price is conditional and uncalibrated")
        if own_best_bid or own_best_ask:
            notes.append("A recorded open order matches the observed best; matching is not proof of queue position")
        metrics = _quote_math(buy_price, sell_price, bid, modeled_sales, cfg)
        acquisition, before_buffer, profit = metrics["acquisition"], metrics["before_buffer"], metrics["profit"]
        roi, ceiling, floor, unit_cash = metrics["roi"], metrics["ceiling"], metrics["floor"], metrics["unit_cash"]
        capital_cap, volume_cap, risk_cap = metrics["capital_cap"], metrics["volume_cap"], metrics["risk_cap"]
        target, stress_loss = metrics["target"], metrics["stress_loss"]
        if roi is not None and roi + 1e-12 < cfg["target_roi"]:
            blockers.append("Net return after fees and buffer is below target")
            if block_status == "insufficient_data":
                block_status = "below_target"

        if modeled_sales is None:
            blockers.append("No fresh sales volume or qualifying own-turnover estimate; buying paused")
        elif modeled_sales <= 0:
            blockers.append("Sales estimate is zero; buying paused")
        if cfg["bankroll"] <= 0:
            blockers.append("Set a positive trading bankroll before buying")
            block_status = "no_capital"
        available = owned - listed
        can_sell = ask_fresh and sell_price is not None and 0 <= fee < 1 and 0 <= tax < 1 and buffered_retention > 0
        sale_profit = (sell_price * retention - acquisition_basis
                       if can_sell and acquisition_basis is not None else None)
        if sale_profit is not None and sale_profit < 0:
            notes.append("Competitive sale price is below recorded acquisition cost after fees")
        if available and not can_sell:
            notes.append("Available inventory needs a fresh valid ask before listing")
        if owned and acquisition_basis is None:
            notes.append("Held-stock cost basis is unknown; sale profitability is not established")
        if turnover_source == "logged_executions":
            notes.append("Turnover uses explicitly timestamped logged sales; missing entries can understate it")
        expected_daily_units = (min(modeled_sales, target / cfg["holding_days"])
                                if modeled_sales is not None and not blockers else None)
        silver_per_day = (max(0.0, profit) * expected_daily_units
                          if profit is not None and expected_daily_units is not None else None)
        row.update({
            "buy_price": buy_price, "sell_price": sell_price,
            "buy_ceiling": ceiling, "sell_floor": floor,
            "profit_per_unit": profit, "roi": roi,
            "profit_before_buffer": before_buffer,
            "roi_before_buffer": before_buffer / acquisition if acquisition else None,
            "price_buffer_per_unit": sell_price * cfg["price_buffer_fraction"] if sell_price else None,
            "buy_qty": 0, "sell_qty": 0, "inventory_target": target,
            "cash_required": 0.0, "modeled_daily_sales": modeled_sales,
            "capital_cap": capital_cap, "volume_cap": volume_cap, "risk_cap": risk_cap,
            "stress_loss_per_unit": stress_loss,
            "quote_age": max(bid_age, ask_age) if bid_age is not None and ask_age is not None else None,
            "bid_age": bid_age, "ask_age": ask_age,
            "history_age_hours": history_age / 3600 if history_age is not None else None,
            "status": block_status, "reason": "", "position": position,
            "confidence": "own_turnover" if own_sales is not None else
                ("logged_turnover" if turnover_source == "logged_executions" else "heuristic"),
            "turnover_source": turnover_source,
            "execution_observation_days": observation_days,
            "estimated_silver_per_day": silver_per_day,
            "expected_daily_units": expected_daily_units,
            "allocated_silver_per_day": None, "allocated_expected_daily_units": None,
            "opportunity_rank": None,
            "inventory_utilization": utilization,
            "inventory_target_before_skew": baseline["target"],
            "base_buy_price": base_buy_price, "base_sell_price": base_sell_price,
            "inventory_buy_adjustment": buy_price - base_buy_price if buy_price is not None else None,
            "inventory_sell_adjustment": sell_price - base_sell_price if sell_price is not None else None,
            "allocation_method": "greedy by estimated silver/day at target; then buffered ROI; not an execution optimum",
            "estimate_scope": "Conditional round-trip margin at target size before shared cash allocation; not guaranteed fills or actual P&L",
            "effective_tax_rate": tax, "effective_setup_fee": fee,
            "buy_cash_per_unit": unit_cash,
            "owned_sell_setup_cash": 0.0, "new_buy_cash_required": 0.0,
            "new_sell_setup_reserve": 0.0,
            "sell_profit_per_unit": sale_profit,
            "sell_roi": sale_profit / acquisition_basis if sale_profit is not None and acquisition_basis else None,
            "sell_break_even": _tick_up(acquisition_basis / retention, tick)
                if acquisition_basis is not None and retention > 0 else None,
            "sell_cost_basis_scope": "Raw FIFO inventory cost; prior recorded fees already expensed"
                if raw_position.get("ledger_managed") else "Recorded raw price plus an assumed buy setup fee",
            "_blockers": blockers, "_notes": notes,
            "_history_outlier": history_outlier,
            "_available_sell": available if can_sell else 0,
            "_desired_buy": max(0, target - owned - pending) if not blockers else 0,
        })
        row["reprice_advice"] = _repricing(row, orders, cfg, now, acquisition_basis)
        rows.append(row)

    # Existing-stock listings have priority.  Their costs are actual required
    # cash now, not future proceeds that can finance additional purchases.
    remaining_cash = cfg["free_silver"]
    for row in rows:
        available = row["_available_sell"]
        if not available:
            continue
        per_unit_fee = row["sell_price"] * fee
        sell_qty = min(available, _floor_ratio(remaining_cash, per_unit_fee)) if per_unit_fee > 0 else available
        sell_fee = sell_qty * per_unit_fee
        row["sell_qty"] = sell_qty
        row["owned_sell_setup_cash"] = sell_fee
        row["cash_required"] = sell_fee
        remaining_cash = max(0.0, remaining_cash - sell_fee)
        if sell_qty < available:
            row["_notes"].append("Free silver cannot cover setup fees for all available stock")

    buy_budget = max(0.0, remaining_cash - cfg["bankroll"] * cfg["reserve_fraction"])
    rank_key = lambda row: (-(row["estimated_silver_per_day"] or 0),
                           -(row["roi"] or 0), str(row.get("key", "")))
    for rank, row in enumerate(sorted((row for row in rows
                                      if row["estimated_silver_per_day"] is not None), key=rank_key), 1):
        row["opportunity_rank"] = rank
    eligible = sorted((row for row in rows if row["_desired_buy"] > 0), key=rank_key)
    for rank, row in enumerate(eligible, 1):
        unit_cash = row["buy_cash_per_unit"]
        quantity = min(row["_desired_buy"], _floor_ratio(buy_budget, unit_cash))
        required = quantity * unit_cash
        row["buy_qty"] = quantity
        row["new_buy_cash_required"] = quantity * row["buy_price"] * (1 + fee)
        row["new_sell_setup_reserve"] = quantity * row["sell_price"] * fee
        row["cash_required"] += required
        row["allocation_rank"] = rank
        buy_budget = max(0.0, buy_budget - required)
        if quantity < row["_desired_buy"]:
            row["_notes"].append("Shared free-cash budget or cash reserve limits this purchase")

    for row in rows:
        blockers, notes = row.pop("_blockers"), row.pop("_notes")
        desired = row.pop("_desired_buy")
        row.pop("_available_sell")
        row.pop("_history_outlier")
        if row["expected_daily_units"] is not None:
            exposure = row["position"]["owned_units"] + row["position"]["open_buy_units"] + row["buy_qty"]
            row["allocated_expected_daily_units"] = min(row["expected_daily_units"], exposure / cfg["holding_days"])
            row["allocated_silver_per_day"] = max(0.0, row["profit_per_unit"] or 0) * row["allocated_expected_daily_units"]
        if row["buy_qty"] > 0:
            row["status"] = "ready"
            summary = "Candidate passes rules; quantity allocated by estimated silver/day at target"
        elif row["sell_qty"] > 0:
            row["status"] = "sell_only"
            summary = "List available inventory; no additional buy allocated"
        elif blockers:
            summary = "Buying paused"
        elif desired > 0:
            row["status"] = "no_cash"
            summary = "No new purchase fits the remaining cash budget"
        elif row["inventory_target"] <= 0:
            row["status"] = "size_zero"
            summary = "Capital, turnover or stress-loss cap is below one item"
        else:
            row["status"] = "inventory_full"
            summary = "Owned stock plus pending buys meets the inventory target"
        row["reason"] = "; ".join([summary, *blockers, *notes])
    return _safe_json(rows)
