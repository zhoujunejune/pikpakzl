import unittest
from mtf_strategy import _atr, _five_minute_setup, _one_minute_confirm, signal, diagnose, STRATEGY_VERSION
from live_engine import STRATEGY_VERSION as LIVE_ENGINE_STRATEGY_VERSION


def candle(ts, open_, high, low, close, duration):
    return [ts, str(open_), str(high), str(low), str(close), "100", ts + duration - 1]


def flat(rows, duration, price=90000):
    return [candle(i * duration, price, price + 5, price - 5, price, duration)
            for i in range(rows)]


class MtfStrategyTests(unittest.TestCase):
    def test_current_forming_klines_are_included_in_strategy_diagnostics(self):
        rows = [candle(61000, 101, 103, 100, 102.5, 60000)]
        result = diagnose(rows, rows, rows, rows, now_ms=60000)
        self.assertEqual(result["klineCount"], {"30m": 1, "15m": 1, "5m": 1, "1m": 1})
        self.assertEqual(result["closedCandles"], {"30m": 1, "15m": 1, "5m": 1, "1m": 1})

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
        self.assertIn("数据不足：10/30根", result["checks"]["5m入场形态"])
        self.assertIn("数据不足：10/25根", result["checks"]["1m入场确认"])
        self.assertIn("数据不足", result["reason"])

    def test_strategy_version_is_v2(self):
        self.assertEqual(STRATEGY_VERSION, "BTCUSDC_SCALP_V4")
        self.assertEqual(LIVE_ENGINE_STRATEGY_VERSION, STRATEGY_VERSION)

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

    def test_five_minute_trend_continuation_setup_is_accepted(self):
        rows = []
        for i in range(40):
            close = 90000 + i * 2
            open_ = close - 1.0
            rows.append(candle(i * 300000, open_, close + 0.2,
                               open_ - 0.2, close, 300000))
        setup, _, _, _ = _five_minute_setup(rows, "BUY")
        self.assertEqual(setup, "5M_TREND_CONTINUATION")

    def test_one_minute_rejects_non_directional_candle(self):
        rows = []
        for i in range(40):
            close = 90000 + i
            rows.append(candle(i * 60000, close, close + 1, close - 1,
                               close, 60000))
        accepted, _, _, _ = _one_minute_confirm(rows, "BUY")
        self.assertFalse(accepted)


if __name__ == "__main__":
    unittest.main()
