import unittest

from strategy_v1 import evaluate


def candle(ts, o, h, l, c, v):
    return [ts, str(o), str(h), str(l), str(c), str(v), ts + 59999,
            "0", 1, "0", "0", "0"]


class StrategyV1Tests(unittest.TestCase):
    def test_insufficient_data_returns_none(self):
        self.assertIsNone(evaluate([], [], [], []))

    def test_mismatched_timeframe_trends_return_none(self):
        # Minimal flat candles: no directional EMA stack.
        rows = [candle(i * 60000, 100, 101, 99, 100, 10) for i in range(100)]
        self.assertIsNone(evaluate(rows, rows, rows, rows))

    def test_only_closed_candles_are_used(self):
        # Appending a large unfinished candle must not change the closed-candle
        # analysis. This test checks the invariant at the public API boundary.
        rows = [candle(i * 60000, 100, 101, 99, 100, 10) for i in range(100)]
        spike = candle(100 * 60000, 100, 1000, 1, 900, 100000)
        self.assertEqual(evaluate(rows, rows, rows, rows),
                         evaluate(rows + [spike], rows + [spike],
                                  rows + [spike], rows + [spike]))


if __name__ == "__main__":
    unittest.main()
