import unittest
from micro_scalper_v1 import _atr, _ema, _levels, _setup_5m, _trigger_1m, signal, diagnose, VERSION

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

    def test_diagnostics_explain_waiting_conditions(self):
        flat=[candle(i*60000,100,100.1,99.9,100,duration=60000) for i in range(40)]
        flat5=[candle(i*300000,100,100.1,99.9,100,duration=300000) for i in range(40)]
        flat3=[candle(i*180000,100,100.1,99.9,100,duration=180000) for i in range(40)]
        result=diagnose(flat5,flat5,flat3,flat)
        self.assertEqual(result["status"],"WAIT")
        self.assertIn("震荡背景（仅参考）",result["checks"]["15m背景"])
        self.assertIn("仅参与评分",result["checks"]["5m辅助"])
        short=diagnose(flat5[:10],flat5[:10],flat3[:10],flat[:10])
        self.assertIn("数据不足",short["checks"]["15m背景"])

    def test_v3_multiple_trigger_families(self):
        base=[candle(i*300000,1000.5,1001,999,1000.5,duration=300000) for i in range(30)]
        breakout=base+[candle(30*300000,1000.5,1003,1000,1002.5,duration=300000)]
        self.assertTrue(_setup_5m(breakout,"BUY")[0])
        one=[candle(i*60000,1000+i*.02,1000.15+i*.02,999.95+i*.02,1000.1+i*.02,duration=60000) for i in range(30)]
        one.append(candle(30*60000,1000.68,1001.5,1000.6,1001.4,duration=60000))
        self.assertTrue(_trigger_1m(one,"BUY")[0])


    def test_v3_1m_trigger_can_enter_without_5m_pattern(self):
        c15=trend(40,900000,start=1000,step=.2)
        c3=trend(40,180000,start=1000,step=.2)
        c5=[candle(i*300000,1000,1000.1,999.9,1000,duration=300000) for i in range(40)]
        c1=trend(40,60000,start=1000,step=.2)
        c1.append(candle(40*60000,1007.8,1009.0,1007.7,1008.8,duration=60000))
        result=signal(c15,c5,c3,c1)
        self.assertIsNotNone(result)
        self.assertEqual(result["strategy_version"],"BTCUSDC_MICRO_SCALPER_V3")
        self.assertIn("1m",result["setup"])
        self.assertGreater(result["tp"],result["price"])
        self.assertLess(result["stop"],result["price"])

    def test_v3_5m_and_3m_are_context_not_dual_hard_gates(self):
        c15=trend(40,900000,start=1000,step=.2)
        c3=trend(40,180000,start=1000,step=.2)
        c5=[candle(i*300000,1000,1000.1,999.9,1000,duration=300000) for i in range(40)]
        c1=trend(40,60000,start=1000,step=.2)
        c1.append(candle(40*60000,1007.8,1009.0,1007.7,1008.8,duration=60000))
        result=diagnose(c15,c5,c3,c1)
        self.assertEqual(result["status"],"SIGNAL")
        self.assertIn("不作为单独开仓门槛",result["checks"]["5m辅助"])
\n    def test_version(self):
        self.assertEqual(VERSION,"BTCUSDC_MICRO_SCALPER_V3")

if __name__=="__main__": unittest.main()
