"""Behavioral tests for independent history windows and honest sparse data."""
import math
import sqlite3
import statistics
import unittest

from siphoned.history_stats import DAY, summarize_quote_history


END = 20000 * DAY
NOW = END + 12 * 3600


def bucket(day, price=100, amount=10, *, source="community API", duration=DAY,
           offset=0, received=None):
    start = END + day * DAY + offset
    return {"start": start, "finish": start + duration, "duration": duration,
            "amount": amount, "silver": price * amount, "source": source,
            "received": NOW if received is None else received}


class HistoryStatsTests(unittest.TestCase):
    def test_volume_weighted_anchor_and_completed_calendar_window(self):
        rows = [bucket(-4, 999), bucket(-3, 100, 1), bucket(-2, 200, 3),
                bucket(-1, 150, 2), bucket(0, 999)]
        result = summarize_quote_history(rows, NOW, 3)
        self.assertAlmostEqual(result["anchor_price"], 1000 / 6)
        self.assertEqual(result["start"], END - 3 * DAY)
        self.assertEqual(result["end"], END)
        self.assertEqual(result["latest"], END)
        self.assertEqual(result["observed_days"], 3)
        self.assertEqual(result["total_volume"], 6)
        self.assertEqual(result["coverage"], 1)
        self.assertIsNone(result["volatility_daily"])

    def test_sample_log_return_volatility_with_three_adjacent_returns(self):
        prices = [100, 110, 105, 120]
        result = summarize_quote_history([bucket(-4 + i, p) for i, p in enumerate(prices)], NOW, 4)
        expected = statistics.stdev(math.log(b) - math.log(a) for a, b in zip(prices, prices[1:]))
        self.assertEqual(result["return_count"], 3)
        self.assertAlmostEqual(result["volatility_daily"], expected)

    def test_constant_prices_produce_zero_not_missing_volatility(self):
        result = summarize_quote_history([bucket(i, 100) for i in range(-4, 0)], NOW, 4)
        self.assertEqual(result["volatility_daily"], 0)

    def test_missing_day_is_not_a_multi_day_return_or_synthetic_price(self):
        result = summarize_quote_history([bucket(-5, 100), bucket(-4, 110),
                                          bucket(-2, 90), bucket(-1, 100)], NOW, 5)
        self.assertEqual(result["return_count"], 2)
        self.assertIsNone(result["volatility_daily"])
        self.assertEqual(len(result["series"]), 4)
        self.assertEqual(result["coverage"], 0.8)

    def test_zero_volume_breaks_returns_and_does_not_create_price(self):
        result = summarize_quote_history([bucket(-5, 100), bucket(-4, 110),
                                          bucket(-3, 0, 0), bucket(-2, 90),
                                          bucket(-1, 100)], NOW, 5)
        self.assertEqual(result["return_count"], 2)
        self.assertIsNone(result["series"][2]["avg_price"])
        self.assertEqual(result["observed_days"], 4)
        self.assertEqual(result["total_volume"], 40)

    def test_public_daily_bucket_wins_without_double_counting_local(self):
        rows = [bucket(-1, 200, 40)]
        rows += [bucket(-1, 100, 10, source="local capture", duration=21600, offset=i * 21600) for i in range(4)]
        result = summarize_quote_history(rows, NOW, 1)
        self.assertEqual(result["anchor_price"], 200)
        self.assertEqual(result["total_volume"], 40)
        self.assertEqual(result["source"], "community API")

    def test_full_six_hour_local_beats_partial_hourly_series(self):
        rows = [bucket(-1, 100, 10, source="local capture", duration=21600, offset=i * 21600) for i in range(4)]
        rows += [bucket(-1, 999, 100, source="local capture", duration=3600, offset=i * 3600) for i in range(5)]
        result = summarize_quote_history(rows, NOW, 1)
        self.assertEqual(result["anchor_price"], 100)
        self.assertEqual(result["total_volume"], 40)
        self.assertEqual(result["complete_days"], 1)
        self.assertEqual(result["partial_days"], 0)

    def test_partial_local_informs_anchor_but_not_volatility(self):
        rows = [bucket(-4, 100), bucket(-3, 110),
                bucket(-2, 120, source="local capture", duration=3600), bucket(-1, 130)]
        result = summarize_quote_history(rows, NOW, 4)
        self.assertEqual(result["anchor_price"], 115)
        self.assertEqual(result["partial_days"], 1)
        self.assertEqual(result["return_count"], 1)
        self.assertAlmostEqual(result["time_coverage"], (3 + 1 / 24) / 4)
        self.assertEqual(result["source"], "mixed daily history")

    def test_duplicate_same_bucket_uses_latest_received(self):
        rows = [bucket(-1, 100, received=NOW - 10), bucket(-1, 150, received=NOW)]
        result = summarize_quote_history(rows, NOW, 1)
        self.assertEqual(result["anchor_price"], 150)
        self.assertEqual(result["total_volume"], 10)

    def test_overlapping_local_intervals_are_not_summed(self):
        rows = [bucket(-1, 100, 10, source="local capture", duration=21600, offset=offset)
                for offset in (0, 3600, 21600, 43200, 64800)]
        result = summarize_quote_history(rows, NOW, 1)
        self.assertEqual(result["total_volume"], 40)
        self.assertEqual(result["time_coverage"], 1)

    def test_latest_is_observation_end_not_recent_download_time(self):
        result = summarize_quote_history([bucket(-4, received=NOW)], NOW, 28)
        self.assertEqual(result["latest"], END - 3 * DAY)
        self.assertEqual(result["latest_received"], NOW)

    def test_partial_latest_is_actual_interval_end_not_end_of_day(self):
        result = summarize_quote_history([bucket(-1, source="local capture", duration=3600)], NOW, 1)
        self.assertEqual(result["latest"], END - DAY + 3600)

    def test_new_isolated_or_partial_prices_do_not_refresh_old_volatility(self):
        old = [bucket(-25, 100), bucket(-24, 102), bucket(-23, 99), bucket(-22, 101)]
        for recent in (bucket(-1, 103), bucket(-1, 103, source="local capture", duration=3600)):
            with self.subTest(source=recent["source"]):
                result = summarize_quote_history(old + [recent], NOW, 28)
                self.assertEqual(result["return_count"], 3)
                self.assertIsNotNone(result["volatility_daily"])
                self.assertEqual(result["latest"], recent["finish"])
                self.assertEqual(result["volatility_latest"], END - 21 * DAY)
        # A zero-volume public day breaks a return pair; it cannot refresh sigma.
        result = summarize_quote_history(old + [bucket(-2, 0, 0), bucket(-1, 103)], NOW, 28)
        self.assertEqual(result["volatility_latest"], END - 21 * DAY)
        no_returns = summarize_quote_history([bucket(-2, 0, 0), bucket(-1, 103)], NOW, 28)
        self.assertIsNone(no_returns["volatility_latest"])

    def test_volatility_timestamp_is_end_of_latter_return_bucket(self):
        result = summarize_quote_history([bucket(-2, 100), bucket(-1, 110)], NOW, 28)
        self.assertEqual(result["volatility_latest"], END)
        self.assertEqual(result["return_count"], 1)
        self.assertIsNone(result["volatility_daily"])

    def test_invalid_rows_and_cross_midnight_buckets_are_ignored(self):
        invalid = [bucket(-1, float("nan")), bucket(-1, -1),
                   bucket(-1, source="local capture", duration=21600, offset=70000)]
        bad = bucket(-1)
        bad["finish"] -= 1
        invalid.append(bad)
        invalid.append({"start": None})
        result = summarize_quote_history(invalid, NOW, 1)
        self.assertIsNone(result["anchor_price"])
        self.assertIsNone(result["latest"])
        self.assertEqual(result["series"], [])

    def test_supports_sqlite_rows(self):
        connection = sqlite3.connect(":memory:")
        connection.row_factory = sqlite3.Row
        connection.execute("CREATE TABLE history(start,duration,finish,amount,silver,source,received)")
        row = bucket(-1)
        connection.execute("INSERT INTO history VALUES(?,?,?,?,?,?,?)",
                           [row[k] for k in ("start", "duration", "finish", "amount", "silver", "source", "received")])
        result = summarize_quote_history(connection.execute("SELECT * FROM history"), NOW, 1)
        self.assertEqual(result["anchor_price"], 100)
        connection.close()

    def test_lookback_is_validated_and_default_is_four_weeks(self):
        self.assertEqual(summarize_quote_history([], NOW)["lookback_days"], 28)
        self.assertEqual(summarize_quote_history([], NOW, 365)["expected_days"], 365)
        for invalid in (0, -1, 1.5, 366, True, float("inf"), None):
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                summarize_quote_history([], NOW, invalid)


if __name__ == "__main__":
    unittest.main()
