import unittest
from micro_scalper_v1 import _atr, _ema, _levels, _setup_5m, _entry_1m_3m, signal, VERSION

def candle(ts, o, h, l, c, v=100, duration=60000):
    return [ts, str(o), str(h), str(l), str(c), str(v), ts+duration-1]

def trend(n, duration, start=1000, step=.2):
    return [candle(i*duration, start+i*step-.05, start+i*step+.2,
                    start+i*step-.1, start+i*step, duration=duration) for i in range(n)]

class MicroScalperTests(unittest.TestCase):
    def test_indicators(self):
        rows=trend(40,60000)
        self.assertGreater(_ema([float(r[4]) for r in rows],9),
                           _ema([float(r[4]) for r in rows],21))
        self.assertGreater(_atr(rows),0)

    def test_5m_long_and_short_setups_are_symmetric(self):
        base=[candle(i*300000,100,101,99,100,duration=300000) for i in range(30)]
        long_rows=base+[candle(30*300000,100,101,98,100.8,duration=300000)]
        short_rows=base+[candle(30*300000,100,102,99,99.2,duration=300000)]
        self.assertTrue(_setup_5m(long_rows,"BUY")[0])
        self.assertTrue(_setup_5m(short_rows,"SELL")[0])

    def test_dynamic_stop_and_target_direction(self):
        rows=trend(40,60000)
        rows5=trend(40,300000)
        long=_levels("BUY",float(rows[-1][4]),rows5,rows)
        short=_levels("SELL",float(rows[-1][4]),rows5,rows)
        # A structurally invalid or oversized stop must fail closed.
        if long:
            self.assertLess(long["stop"],float(rows[-1][4]))
            self.assertGreater(long["tp"],float(rows[-1][4]))
        if short:
            self.assertGreater(short["stop"],float(rows[-1][4]))
            self.assertLess(short["tp"],float(rows[-1][4]))

    def test_insufficient_data_never_signals(self):
        self.assertIsNone(signal([],[],[],[]))

    def test_version(self):
        self.assertEqual(VERSION,"BTCUSDC_MICRO_SCALPER_V1")

if __name__=="__main__": unittest.main()
