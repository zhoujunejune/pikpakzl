import unittest
from mtf_strategy import _closed, signal, diagnose, STRATEGY_VERSION


def candle(ts, price):
    return [ts, str(price-0.05), str(price+0.25), str(price-0.25),
            str(price), "10", ts+59999]


class MtfStrategyTests(unittest.TestCase):
    def test_unclosed_candles_are_excluded(self):
        rows=[candle(1000,100), candle(61000,101)]
        self.assertEqual(len(_closed(rows, now_ms=60000)), 0)
        self.assertEqual(len(_closed(rows, now_ms=122000)), 2)

    def test_requires_all_four_timeframes(self):
        self.assertIsNone(signal([], [], [], []))

    def test_strategy_version_is_fixed(self):
        self.assertEqual(STRATEGY_VERSION, "BTCUSDC_USER_STRATEGY_V1")

    def test_flat_market_does_not_force_trade(self):
        rows=[candle(i*60000,100) for i in range(80)]
        self.assertIsNone(signal(rows, rows, rows, rows, now_ms=10**12))


if __name__=="__main__":
    unittest.main()
