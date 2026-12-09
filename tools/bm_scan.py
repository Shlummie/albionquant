#!/usr/bin/env python3
"""Refresh the Black Market items Siphoned already found, without opening the app.

This reads the same local SQLite database as Siphoned, asks the public AODP
price API again for every item whose Black Market buy order is already in the
public-price cache, saves the answers, and prints the resulting shortlist. The
ranking and profit figures come from Siphoned itself, so they match the app.

Privacy: only item IDs that came from the public API are sent back to it.
Nothing captured from your game client (local scans, price checks, search
progress) is ever sent anywhere. It never sends input to the game; in-game
market search and order checks stay manual.

It can run while Siphoned runs: both use the database's write-ahead log, and a
refresh waits out a public-API cooldown that either of them recorded.

Run from the project root:
    python tools/bm_scan.py
    python tools/bm_scan.py --server west --limit 40
    python tools/bm_scan.py --loop --interval 300

Exit codes: 0 refreshed (or stopped with Ctrl+C), 1 nothing refreshed
(no cached items, API error or cooldown, database busy), 2 no database.
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from siphoned.black_market import BM_ID, MIN_SCAN_INTERVAL  # noqa: E402
from siphoned.public_data import PublicAPIError  # noqa: E402
from siphoned.server import DEFAULT_DATA_DIR, SERVERS, Store  # noqa: E402


def cached_item_ids(store, feed, server):
    """Catalog-ordered IDs that already have a public Black Market buy order in the cache."""
    with store.lock:
        seen = {row[0] for row in store.db.execute(
            "SELECT DISTINCT item_id FROM bm_quotes WHERE server=? AND city_id=? AND side='bid'",
            (server, BM_ID))}
    return [row[0] for row in feed.catalog if row[0] in seen]


def age_text(seconds):
    if seconds is None:
        return "?"
    seconds = max(0.0, float(seconds))
    if seconds < 120:
        return f"{seconds:.0f}s"
    if seconds < 7200:
        return f"{seconds / 60:.0f}m"
    if seconds < 172800:
        return f"{seconds / 3600:.1f}h"
    return f"{seconds / 86400:.1f}d"


def silver(value):
    if value is None:
        return "-"
    if abs(value) >= 1_000_000:
        return f"{value / 1_000_000:.2f}M"
    if abs(value) >= 1000:
        return f"{value / 1000:.1f}k"
    return f"{value:.0f}"


def fit(text, width):
    text = str(text)
    return text if len(text) <= width else text[:width - 1] + "~"


def render(state, summary, show_all, limit):
    rows = [row for row in state.get("rows", []) if row.get("bm_bid")]
    if not show_all:
        rows = [row for row in rows if row.get("eligible")]
    rows.sort(key=lambda row: (row.get("net_profit") is None,
                               -(row.get("net_profit") or 0),
                               -(row.get("bm_bid") or 0)))
    counts = state.get("counts", {})
    if summary:
        skipped = f", {summary['ignored']} unknown skipped" if summary["ignored"] else ""
        print(f"Refreshed {summary['items']} cached items "
              f"({summary['quotes']} public price rows{skipped}).")
    print(f"Cached shortlist: {counts.get('bm_with_bid', 0)} Black Market bids, "
          f"{counts.get('with_city_ask', 0)} with a city ask, "
          f"{counts.get('within_filters', 0)} pass your filters.")
    if not rows:
        print("No items pass the current profit, margin, and freshness filters."
              if not show_all else "No cached Black Market bids to show.")
        if not show_all:
            print("Use --show-all to inspect the cached shortlist, or adjust the "
                  "Black Market filters in the app.")
        print("Public snapshots are not firm orders; verify quantity in Albion.")
        return
    print()
    print(f"{'Item':34} {'T':>4} {'Quality':<11} {'BM bid':>10} {'City':<13} "
          f"{'Ask':>10} {'Max buy':>10} {'Est. profit':>11} {'ROI':>6} {'Age':>7}")
    print("-" * 124)
    for row in rows[:limit]:
        best = row.get("best_city") or {}
        age = age_text(row.get("bm_age_seconds"))
        if not row.get("bm_fresh"):
            age = "!" + age
        margin = row.get("margin")
        print(f"{fit(row.get('name', row['item_id']), 34):34} "
              f"{row.get('tier_enchant', '?'):>4} "
              f"{row.get('quality_name', '?'):<11} "
              f"{silver(row.get('bm_bid')):>10} "
              f"{fit(best.get('city', '-'), 13):<13} "
              f"{silver(best.get('ask')):>10} "
              f"{silver(row.get('max_buy')):>10} "
              f"{silver(row.get('net_profit')):>11} "
              f"{f'{margin * 100:.0f}%' if margin is not None else '-':>6} "
              f"{age:>7}")
    print()
    print("Estimates from public snapshots, not firm orders; verify quantity in Albion. "
          "Max buy is the highest city price that still passes your filters. "
          "Age prefixed with ! is older than your limit.")


def run_once(args, store, server):
    """One refresh. Returns (exit status, time to wait for a public-API cooldown or None)."""
    feed = store.black_market
    ids = cached_item_ids(store, feed, server)
    if not ids:
        print(f"No Black Market items for {server} in the public-price cache yet.")
        print("Open the Black Market tab in Siphoned once so discovery can add candidates, then rerun.")
        return 1, None

    summary = error = retry_at = None
    try:
        summary = feed.refresh_items(server, ids)  # waits out and records public-API cooldowns
    except (PublicAPIError, ValueError, OSError) as exc:
        error, retry_at = exc, getattr(exc, "retry_at", None)

    state = feed.state(server, auto=False)
    if error:
        print(f"Refresh skipped or stopped early: {error}")
        if retry_at:
            print(f"The public API asked for a pause until {time.strftime('%H:%M:%S', time.localtime(retry_at))}.")
        print("Showing the cached shortlist; anything already downloaded was saved.")
    render(state, summary, args.show_all, args.limit)
    return (1 if error else 0), retry_at


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Refresh and rank Black Market items already in Siphoned's public-price cache.")
    parser.add_argument("--server", choices=tuple(SERVERS),
                        help="Game server (default: the server selected in Siphoned).")
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR,
                        help=f"Siphoned data folder (default: {DEFAULT_DATA_DIR}).")
    parser.add_argument("--limit", type=int, default=25,
                        help="Maximum candidates to print (default: 25).")
    parser.add_argument("--show-all", action="store_true",
                        help="Include cached rows that fail the current filters.")
    parser.add_argument("--loop", action="store_true",
                        help="Keep refreshing until interrupted.")
    parser.add_argument("--interval", type=float, default=300,
                        help=f"Seconds between refreshes in --loop mode (default: 300, "
                             f"minimum: {MIN_SCAN_INTERVAL}).")
    args = parser.parse_args(argv)
    if args.limit < 1:
        parser.error("--limit must be at least 1.")
    if args.interval < MIN_SCAN_INTERVAL:
        parser.error(f"--interval must be at least {MIN_SCAN_INTERVAL} seconds (public API limits).")

    database = args.data_dir / "albion_quant.sqlite3"
    if not database.is_file():
        print(f"No Siphoned database at {database}.")
        print("Use --data-dir to point at the folder containing albion_quant.sqlite3.")
        return 2

    store = None
    try:
        store = Store(args.data_dir)
        server = args.server or store.arb_settings()["server"]
        while True:
            try:
                status, retry_at = run_once(args, store, server)
            except sqlite3.OperationalError as error:
                # Siphoned held the database longer than the busy timeout; nothing was half-saved.
                print(f"The Siphoned database is busy ({error}). Try again shortly.")
                status, retry_at = 1, None
            if not args.loop:
                return status
            delay = args.interval
            if retry_at and retry_at > time.time():
                delay = max(delay, retry_at - time.time())
            print()
            print(f"Next refresh in {delay / 60:.1f} minutes. Press Ctrl+C to stop.")
            time.sleep(delay)
    except sqlite3.OperationalError as error:
        print(f"Could not open the Siphoned database ({error}). Try again shortly.")
        return 1
    except KeyboardInterrupt:
        print("\nStopped.")
        return 0
    finally:
        if store:
            store.close()


if __name__ == "__main__":
    sys.exit(main())
