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


    def test_diagnose_checks_all_timeframes_when_30m_trend_is_unclear(self):
        # Flat closed candles make the 30m trend unclear, but all lower
        # timeframe diagnostics must still be evaluated on every scan.
        now=10**12
        c30=[candle(i*1800000,100) for i in range(220)]
        c15=[candle(i*900000,100) for i in range(20)]
        c5=[candle(i*300000,100) for i in range(40)]
        c1=[candle(i*60000,100) for i in range(20)]
        result=diagnose(c30,c15,c5,c1,now_ms=now)
        self.assertIn("未满足",result["checks"]["30m趋势"])
        self.assertIn("已更新",result["checks"]["15m结构"])
        self.assertNotEqual(result["checks"]["5m回踩/突破回踩"],"待检查")
        self.assertNotEqual(result["checks"]["1m入场确认"],"待检查")
        self.assertEqual(set(result["candleCloseAt"]),{"30m","15m","5m","1m"})
        self.assertEqual(set(result["candleAgeSeconds"]),{"30m","15m","5m","1m"})

    def test_strategy_version_is_fixed(self):
        self.assertEqual(STRATEGY_VERSION, "BTCUSDC_USER_STRATEGY_V1")

    def test_flat_market_does_not_force_trade(self):
        rows=[candle(i*60000,100) for i in range(80)]
        self.assertIsNone(signal(rows, rows, rows, rows, now_ms=10**12))


if __name__=="__main__":
    unittest.main()
