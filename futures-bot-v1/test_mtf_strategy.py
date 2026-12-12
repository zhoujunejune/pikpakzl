import unittest
from mtf_strategy import (_atr, _closed_klines, _five_minute_setup, _one_minute_confirm, _price_location, _structural_target_15m, _bollinger, _fifteen_minute_rejection,
                          execution_levels, signal, signals, diagnose, STRATEGY_VERSION)
from live_engine import STRATEGY_VERSION as LIVE_ENGINE_STRATEGY_VERSION


def candle(ts, open_, high, low, close, duration):
    return [ts, str(open_), str(high), str(low), str(close), "100", ts + duration - 1]


def flat(rows, duration, price=90000):
    return [candle(i * duration, price, price + 5, price - 5, price, duration)
            for i in range(rows)]


class MtfStrategyTests(unittest.TestCase):
    def test_current_forming_klines_are_excluded_from_strategy_diagnostics(self):
        rows = [candle(61000, 101, 103, 100, 102.5, 60000)]
        result = diagnose(rows, rows, rows, rows, now_ms=60000)
        self.assertEqual(result["klineCount"], {"30m": 0, "15m": 0, "5m": 0, "1m": 0})
        self.assertEqual(result["formingKlinesExcluded"], {"30m": 1, "15m": 1, "5m": 1, "1m": 1})

    def test_only_candles_strictly_past_close_time_are_eligible(self):
        rows = [
            candle(0, 100, 101, 99, 100, 60000),       # close time 59999
            candle(60000, 100, 102, 99, 101, 60000),   # close time 119999
        ]
        closed, excluded = _closed_klines(rows, 60000)
        self.assertEqual(len(closed), 1)
        self.assertEqual(closed[0], rows[0])
        self.assertEqual(excluded, 1)

    def test_missing_close_timestamp_fails_closed(self):
        rows = [[0, "100", "101", "99", "100", "10"]]
        closed, excluded = _closed_klines(rows, 10**12)
        self.assertEqual(closed, [])
        self.assertEqual(excluded, 1)

    def test_requires_all_four_timeframes(self):
        self.assertIsNone(signal([], [], [], []))

    def test_diagnose_reports_all_four_periods(self):
        now = 10**12
        c30 = flat(220, 1800000)
        c15 = flat(100, 900000)
        c5 = flat(100, 300000)
        c1 = flat(100, 60000)
        result = diagnose(c30, c15, c5, c1, now_ms=now)
        self.assertIn("30m趋势", result["checks"])
        self.assertIn("15m趋势确认", result["checks"])
        self.assertIn("5m入场形态", result["checks"])
        self.assertIn("1m入场确认", result["checks"])
        self.assertEqual(set(result["candleCloseAt"]), {"30m", "15m", "5m", "1m"})

    def test_insufficient_candles_report_per_timeframe_instead_of_blank_checks(self):
        now = 10**12
        result = diagnose(flat(10, 1800000), flat(10, 900000),
                          flat(10, 300000), flat(10, 60000), now_ms=now)
        self.assertIn("数据不足：10/55根", result["checks"]["30m趋势"])
        self.assertIn("数据不足：10/23根", result["checks"]["15m趋势确认"])
        self.assertIn("数据不足：10/22根", result["checks"]["5m入场形态"])
        self.assertIn("数据不足：10/22根", result["checks"]["1m入场确认"])
        self.assertIn("数据不足", result["reason"])

    def test_strategy_version_is_v5(self):
        self.assertEqual(STRATEGY_VERSION, "BTCUSDC_SCALP_V5_7_DIAGNOSTICS_ALIGNED_TP_ONLY")
        self.assertEqual(LIVE_ENGINE_STRATEGY_VERSION, "BTCUSDC_SCALP_V5_7_DIAGNOSTICS_ALIGNED_TP_ONLY")

    def test_v56_strategy_version_and_entry_model(self):
        self.assertEqual(STRATEGY_VERSION, "BTCUSDC_SCALP_V5_7_DIAGNOSTICS_ALIGNED_TP_ONLY")
        rows = flat(100, 60000)
        result = diagnose(rows, rows, rows, rows, now_ms=10**12)
        self.assertEqual(result["entryModel"], "30M_BIAS_15M_CONTEXT_5M_SETUP_1M_TIMING")
        self.assertEqual(result["exitMode"], "TP_ONLY_NO_SL")

    def test_flat_market_does_not_force_trade(self):
        rows = flat(100, 60000)
        self.assertIsNone(signal(rows, rows, rows, rows, now_ms=10**12))

    def test_breakout_retest_requires_a_later_candle(self):
        # A breakout candle alone cannot count as its own retest.
        rows = []
        for i in range(30):
            close = 90000 + i
            rows.append(candle(i * 300000, close - 0.2, close + 0.1,
                               close - 0.5, close, 300000))
        # Latest candle has no touch/retest at the prior breakout level.
        setup, _, _, _ = _five_minute_setup(rows, "BUY")
        self.assertNotEqual(setup, "5M_BREAKOUT_RETEST")

    def test_five_minute_accepts_early_reversal_or_breakout_trigger(self):
        rows = [candle(i * 300000, 1000, 1001, 999, 1000, 300000)
                for i in range(39)]
        rows.append(candle(39 * 300000, 1000, 1004, 999, 1003, 300000))
        setup, _, _, _ = _five_minute_setup(rows, "BUY")
        self.assertIn(setup, {"5M_LOWER_WICK_REVERSAL", "5M_LOCAL_HIGH_BREAK"})

    def test_price_location_classifies_low_and_high_zones(self):
        rows = [candle(i * 900000, 100, 110, 90, 100, 900000)
                for i in range(32)]
        self.assertLessEqual(_price_location(rows, 95)["position"], 0.30)
        self.assertGreaterEqual(_price_location(rows, 105)["position"], 0.70)

    def test_structural_target_uses_nearest_level_from_latest_five_15m_candles(self):
        rows = [
            candle(i * 900000, 100, high, low, 100, 900000)
            for i, (high, low) in enumerate([
                (108, 92), (107, 93), (106, 94), (105, 95),
                (104, 96), (103, 97), (102, 98), (101, 99),
            ])
        ]
        self.assertEqual(_structural_target_15m(rows, "BUY", 100), 101)
        self.assertEqual(_structural_target_15m(rows, "SELL", 100), 99)
        self.assertIsNone(_structural_target_15m(rows, "BUY", 110))
        self.assertIsNone(_structural_target_15m(rows, "SELL", 90))

    def test_bollinger_uses_prior_completed_candles_and_classifies_position(self):
        rows = [candle(i * 900000, 99 + (i % 2) * 2, 101 + (i % 2) * 2,
                       98 + (i % 2) * 2, 99 + (i % 2) * 2, 900000) for i in range(21)]
        bands = _bollinger(rows, price=103)
        self.assertIsNotNone(bands)
        self.assertGreater(bands["upper"], bands["middle"])
        self.assertLess(bands["lower"], bands["middle"])
        self.assertGreater(bands["position"], 0.85)

    def test_15m_upper_and_lower_band_rejections_are_confirmed(self):
        rows = [candle(i * 900000, 99 + (i % 2) * 2, 101 + (i % 2) * 2,
                       98 + (i % 2) * 2, 99 + (i % 2) * 2, 900000) for i in range(20)]
        upper_reject = rows + [candle(20 * 900000, 101.5, 103, 100, 101, 900000)]
        lower_reject = rows + [candle(20 * 900000, 98.5, 100, 97, 99, 900000)]
        self.assertTrue(_fifteen_minute_rejection(upper_reject, "SELL"))
        self.assertTrue(_fifteen_minute_rejection(lower_reject, "BUY"))

    def test_bollinger_uses_prior_completed_candles_and_classifies_position(self):
        rows = [candle(i * 900000, 99 + (i % 2) * 2, 101 + (i % 2) * 2,
                       98 + (i % 2) * 2, 99 + (i % 2) * 2, 900000) for i in range(21)]
        bands = _bollinger(rows, price=103)
        self.assertIsNotNone(bands)
        self.assertGreater(bands["upper"], bands["middle"])
        self.assertLess(bands["lower"], bands["middle"])
        self.assertGreater(bands["position"], 0.85)

    def test_15m_upper_and_lower_band_rejections_are_confirmed(self):
        rows = [candle(i * 900000, 99 + (i % 2) * 2, 101 + (i % 2) * 2,
                       98 + (i % 2) * 2, 99 + (i % 2) * 2, 900000) for i in range(20)]
        upper_reject = rows + [candle(20 * 900000, 101.5, 103, 100, 101, 900000)]
        lower_reject = rows + [candle(20 * 900000, 98.5, 100, 97, 99, 900000)]
        self.assertTrue(_fifteen_minute_rejection(upper_reject, "SELL"))
        self.assertTrue(_fifteen_minute_rejection(lower_reject, "BUY"))

    def test_fixed_stop_matches_confirmed_25_percent_margin_loss_rule(self):
        long_levels = execution_levels("BUY", 48000, 49000)
        short_levels = execution_levels("SELL", 48000, 47000)
        self.assertTrue(long_levels["valid"])
        self.assertTrue(short_levels["valid"])
        self.assertAlmostEqual(long_levels["stop"], 47600)
        self.assertAlmostEqual(short_levels["stop"], 48400)
        self.assertGreaterEqual(long_levels["rewardRisk"], 1.0)

    def test_target_wrong_side_is_rejected_but_low_reward_risk_is_allowed(self):
        self.assertFalse(execution_levels("BUY", 100, 99)["valid"])
        self.assertFalse(execution_levels("SELL", 100, 101)["valid"])
        small_target = execution_levels("BUY", 100, 100.5)
        self.assertTrue(small_target["valid"])
        self.assertAlmostEqual(small_target["rewardRisk"], 0.6)
        self.assertAlmostEqual(small_target["stop"], 99.1666666667)


    def test_entry_signal_has_structural_tp_and_never_has_stop(self):
        now = 10**12
        c30 = []
        c15 = []
        c5 = []
        c1 = []
        for i in range(100):
            v = 90000 + i * 0.4
            c30.append(candle(i * 1800000, v - 0.1, v + 0.5, v - 0.3, v, 1800000))
            c15.append(candle(i * 900000, v - 0.1, v + 200.0, v - 0.3, v, 900000))
            c5.append(candle(i * 300000, v - 0.1, v + 0.3, v - 0.2, v, 300000))
            c1.append(candle(i * 60000, v - 0.1, v + 0.8, v - 0.2, v + 0.5, 60000))
        result = signal(c30, c15, c5, c1, now_ms=now)
        self.assertIsNotNone(result)
        self.assertEqual(result["side"], "BUY")
        self.assertNotIn("stop", result)
        self.assertIn("tp", result)
        self.assertEqual(result["snapshot"]["exitMode"], "TP_ONLY_NO_SL")
        self.assertGreater(result["tp"], result["price"])

    def test_independent_signal_api_returns_candidate_list(self):
        now = 10**12
        c30, c15, c5, c1 = [], [], [], []
        for i in range(100):
            v = 90000 + i * 0.4
            c30.append(candle(i * 1800000, v - 0.1, v + 0.5, v - 0.3, v, 1800000))
            c15.append(candle(i * 900000, v - 0.1, v + 200.0, v - 0.3, v, 900000))
            c5.append(candle(i * 300000, v - 0.1, v + 0.3, v - 0.2, v, 300000))
            c1.append(candle(i * 60000, v - 0.1, v + 0.8, v - 0.2, v + 0.5, 60000))
        found = signals(c30, c15, c5, c1, now_ms=now)
        self.assertIsInstance(found, list)
        self.assertTrue(all(x["side"] in ("BUY", "SELL") for x in found))
        self.assertEqual(len({x["side"] for x in found}), len(found))
        self.assertEqual(signal(c30, c15, c5, c1, now_ms=now)["side"], "BUY")

    def test_one_minute_rejects_flat_non_directional_market(self):
        rows = [candle(i * 60000, 90000, 90001, 89999, 90000, 60000)
                for i in range(40)]
        accepted, _, _, _ = _one_minute_confirm(rows, "BUY")
        self.assertFalse(accepted)

    def test_five_minute_accepts_pullback_continuation(self):
        rows = []
        for i in range(40):
            close = 90000 + i * 0.2
            rows.append(candle(i * 300000, close - 0.05, close + 1,
                               close - 0.1, close, 300000))
        setup, _, _, _ = _five_minute_setup(rows, "BUY")
        self.assertEqual(setup, "5M_PULLBACK_CONTINUATION")

    def test_one_minute_accepts_less_restrictive_directional_confirmation(self):
        rows = []
        for i in range(40):
            close = 90000 + i * 0.2
            rows.append(candle(i * 60000, close - 0.05, close + 2,
                               close - 2, close, 60000))
        accepted, _, _, _ = _one_minute_confirm(rows, "BUY")
        self.assertTrue(accepted)


    def test_diagnostics_and_live_signal_share_exact_entry_eligibility(self):
        now = 10**12
        c30, c15, c5, c1 = [], [], [], []
        for i in range(100):
            v = 90000 + i * 0.4
            c30.append(candle(i * 1800000, v - 0.1, v + 0.5, v - 0.3, v, 1800000))
            c15.append(candle(i * 900000, v - 0.1, v + 200.0, v - 0.3, v, 900000))
            c5.append(candle(i * 300000, v - 0.1, v + 0.3, v - 0.2, v, 300000))
            c1.append(candle(i * 60000, v - 0.1, v + 0.8, v - 0.2, v + 0.5, 60000))
        diag = diagnose(c30, c15, c5, c1, now_ms=now)
        live = signals(c30, c15, c5, c1, now_ms=now)
        self.assertEqual(bool(diag.get("signal")), bool(live))
        self.assertEqual(diag.get("signal"), live[0])
        self.assertTrue(diag["checks"]["5m入场形态"].startswith("通过"))
        self.assertTrue(diag["checks"]["15m结构止盈"].startswith("通过"))

    def test_diagnostics_do_not_report_entry_pass_when_five_minute_setup_fails(self):
        now = 10**12
        c30, c15, c5, c1 = [], [], [], []
        for i in range(100):
            v = 90000 + i * 0.4
            c30.append(candle(i * 1800000, v - 0.1, v + 0.5, v - 0.3, v, 1800000))
            c15.append(candle(i * 900000, v - 0.1, v + 200.0, v - 0.3, v, 900000))
            c5.append(candle(i * 300000, 90000, 90001, 89999, 90000, 300000))
            c1.append(candle(i * 60000, v - 0.1, v + 0.8, v - 0.2, v + 0.5, 60000))
        diag = diagnose(c30, c15, c5, c1, now_ms=now)
        live = signals(c30, c15, c5, c1, now_ms=now)
        self.assertFalse(live)
        self.assertIsNone(diag.get("signal"))
        self.assertTrue(diag["checks"]["5m入场形态"].startswith("未满足"))


if __name__ == "__main__":
    unittest.main()

# Trigger full verification for the completed V5.7 strategy patch.
