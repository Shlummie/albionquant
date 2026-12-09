"""Daily price anchors and volatility proxies for the Siphoned quote planner.

This module consumes stored observations only.  It does not fetch data or infer
buy-order fills from the public API's sell-order history.  A daily average is
not a closing price: its log-return volatility is a daily-average price-change
proxy, not tick-level or intraday realized volatility.
"""
from __future__ import annotations

import math
import statistics
from collections import defaultdict


DAY = 86400
MAX_HISTORY_DAYS = 365
MIN_VOLATILITY_RETURNS = 3
_EPSILON = 0.000001


def _number(value):
    if isinstance(value, bool):
        raise ValueError("Boolean values are not history observations.")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("History observations must be finite.")
    return result


def _prepare(row, window_start, window_end):
    """Validate one stored bucket, without guessing prices or splitting trades."""
    try:
        row = dict(row)  # Supports sqlite3.Row as well as ordinary dictionaries.
        start, finish = _number(row["start"]), _number(row["finish"])
        duration = _number(row["duration"])
        amount, silver = _number(row["amount"]), _number(row["silver"])
        received = _number(row.get("received", finish))
        if not (0 < duration <= DAY and start >= window_start and finish <= window_end
                and finish > start and abs(finish - start - duration) <= _EPSILON
                and amount >= 0 and amount.is_integer() and silver >= 0):
            return None
        if (amount == 0 and silver != 0) or (amount > 0 and silver <= 0):
            return None
        day = math.floor(start / DAY) * DAY
        # A cross-midnight local bucket cannot be allocated to days faithfully.
        if finish > day + DAY + _EPSILON:
            return None
        return {"start": start, "finish": finish, "duration": duration,
                "amount": int(amount), "silver": silver,
                "received": received, "source": str(row.get("source") or "history"),
                "day": day}
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


def _daily_bucket(day, rows):
    """Choose one non-overlapping source/resolution for a calendar day.

    Public daily values take precedence.  Otherwise a single source/resolution
    wins by interval coverage, then newest observation and finer resolution.
    That makes a complete 6-hour series beat a partial hourly series without
    ever counting the same trades at both resolutions.
    """
    public = [row for row in rows if row["source"] == "community API"
              and row["duration"] == DAY and abs(row["start"] - day) <= _EPSILON]
    if public:
        selected = [max(public, key=lambda row: row["received"])]
    else:
        groups = defaultdict(dict)
        for row in rows:
            group = groups[(row["source"], row["duration"])]
            key = (row["start"], row["finish"])
            previous = group.get(key)
            if previous is None or row["received"] > previous["received"]:
                group[key] = row
        candidates = []
        for (source, duration), intervals in groups.items():
            chosen, previous_finish = [], float("-inf")
            # Equal-length earliest-finish selection maximizes non-overlapping
            # coverage even when a malformed feed has shifted interval starts.
            for row in sorted(intervals.values(), key=lambda row: (row["finish"], row["start"])):
                if row["start"] >= previous_finish - _EPSILON:
                    chosen.append(row)
                    previous_finish = row["finish"]
            covered = math.fsum(row["duration"] for row in chosen)
            if chosen:
                score = (covered, max(row["received"] for row in chosen), -duration, source)
                candidates.append((score, chosen))
        if not candidates:
            return None
        selected = max(candidates, key=lambda candidate: candidate[0])[1]

    amount = sum(row["amount"] for row in selected)
    silver = math.fsum(row["silver"] for row in selected)
    covered = math.fsum(row["duration"] for row in selected)
    average = silver / amount if amount else None
    return {"timestamp": day, "finish": day + DAY,
            "avg_price": average, "item_count": amount,
            "source": selected[0]["source"],
            "coverage_fraction": min(1.0, covered / DAY),
            "complete": covered >= DAY - _EPSILON,
            "received": max(row["received"] for row in selected),
            "observed_finish": max(row["finish"] for row in selected),
            "_silver": silver}


def summarize_quote_history(rows, now, lookback_days=28):
    """Summarize the last N *completed UTC calendar days*.

    ``rows`` contains a single server/item/city/quality from the histories
    table.  The caller owns that filtering.  Absent days are not interpolated,
    zero-volume days have no price, and neither creates a synthetic return.
    Partial local days may inform the observed trade-weighted anchor, but only
    adjacent complete daily bins qualify for return volatility.

    ``coverage`` measures days with an observed positive price divided by the
    requested days. ``time_coverage`` additionally accounts for partial local
    bins. Neither proves that the crowd-sourced feed captured every trade.
    ``latest`` is the last observed bucket end, never the download timestamp.
    ``volatility_latest`` is the latest end of a bucket contributing a daily
    return; a newer isolated or partial day cannot refresh an old volatility
    sample.
    """
    try:
        days = _number(lookback_days)
        if not days.is_integer() or not 1 <= days <= MAX_HISTORY_DAYS:
            raise ValueError
        now = _number(now)
        if now <= 0:
            raise ValueError
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"History lookback must be an integer from 1 to {MAX_HISTORY_DAYS} days and now must be a valid timestamp.") from exc
    days = int(days)
    end = math.floor(now / DAY) * DAY
    start = end - days * DAY
    by_day = defaultdict(list)
    for row in rows:
        prepared = _prepare(row, start, end)
        if prepared is not None:
            by_day[prepared["day"]].append(prepared)
    series = [_daily_bucket(day, values) for day, values in sorted(by_day.items())]
    series = [row for row in series if row is not None]
    priced = [row for row in series if row["avg_price"] is not None]
    amount = sum(row["item_count"] for row in priced)
    anchor = math.fsum(row["_silver"] for row in priced) / amount if amount else None
    complete = {row["timestamp"]: row for row in priced if row["complete"]}
    returns, return_finishes = [], []
    for day, row in complete.items():
        previous = complete.get(day - DAY)
        if previous is not None:
            # Difference of logs avoids overflow in a ratio of extreme prices.
            returns.append(math.log(row["avg_price"]) - math.log(previous["avg_price"]))
            return_finishes.append(row["observed_finish"])
    volatility = statistics.stdev(returns) if len(returns) >= MIN_VOLATILITY_RETURNS else None
    sources = sorted({row["source"] for row in priced})
    source = sources[0] if len(sources) == 1 else "mixed daily history" if sources else None
    partial_days = sum(not row["complete"] for row in priced)
    observed_days = len(priced)
    notes = ["Historical prices are observed trade-weighted averages, not guaranteed fair value.",
             "Volatility is the sample standard deviation of adjacent daily-average log-price changes; it is not intraday volatility."]
    if any(row["source"] == "community API" for row in series):
        notes.append("Public history is based on sell orders only; it does not measure buy-order fill speed. Daily bucket presence does not prove complete trade capture.")
    if observed_days < days:
        notes.append(f"{observed_days} of {days} requested days have a positive-volume price. Missing days are not filled in.")
    if partial_days:
        notes.append(f"{partial_days} local day(s) have partial interval coverage: they inform the price anchor but are excluded from volatility.")
    if volatility is None:
        notes.append(f"At least {MIN_VOLATILITY_RETURNS} adjacent-day returns are required for volatility; {len(returns)} are available.")
    if not priced:
        notes.append("No usable completed-day price history is available in this window.")
    for row in series:
        del row["_silver"]
    return {"lookback_days": days, "start": start, "end": end,
            "anchor_price": anchor, "volatility_daily": volatility,
            "observed_days": observed_days, "expected_days": days,
            "complete_days": len(complete), "partial_days": partial_days,
            "return_count": len(returns),
            "volatility_latest": max(return_finishes, default=None),
            "latest": max((row["observed_finish"] for row in priced), default=None),
            "latest_received": max((row["received"] for row in priced), default=None),
            "coverage": observed_days / days,
            "time_coverage": math.fsum(row["coverage_fraction"] for row in priced) / days,
            "source": source, "notes": notes, "series": series,
            "total_volume": amount,
            "volatility_method": "sample stdev of adjacent completed daily-average log-price changes"}
