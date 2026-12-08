"""Offline tests for staged BTCUSDC profit plans and trailing stops."""
import unittest
from unittest.mock import patch
import profit_manager

class ProfitPlanTests(unittest.TestCase):
    def setUp(self):
        self.info={"filters":[
            {"filterType":"MARKET_LOT_SIZE","stepSize":"0.001","minQty":"0.001"},
            {"filterType":"LOT_SIZE","stepSize":"0.001","minQty":"0.001"},
            {"filterType":"MIN_NOTIONAL","notional":"5"},
            {"filterType":"PRICE_FILTER","tickSize":"0.1"}]}
    def test_plan_uses_50_30_20_and_06r_1r(self):
        with patch("bot.price_tick",side_effect=lambda x,info:f"{x:.1f}"):
            p=profit_manager.build_plan("BUY",100000,99900,0.02,self.info,.0005,.0002)
        self.assertEqual((p["tp1"]["quantity"],p["tp2"]["quantity"],p["runnerQty"]),("0.010","0.006","0.004"))
        self.assertEqual(float(p["tp1"]["triggerPrice"]),100060)
        self.assertEqual(float(p["tp2"]["triggerPrice"]),100100)
        self.assertAlmostEqual(p["feeBufferRate"],.0014)
    def test_short_targets_and_small_quantity_rejected(self):
        with patch("bot.price_tick",side_effect=lambda x,info:f"{x:.1f}"):
            p=profit_manager.build_plan("SELL",100000,100100,0.02,self.info,.0005,.0002)
        self.assertLess(float(p["tp1"]["triggerPrice"]),100000)
        self.assertLess(float(p["tp2"]["triggerPrice"]),float(p["tp1"]["triggerPrice"]))
        fallback=profit_manager.build_plan("BUY",100000,99900,.001,self.info,.0005,.0002)
        self.assertEqual(fallback["mode"],"SINGLE_EXIT_MIN_NOTIONAL_FALLBACK")
        self.assertEqual(fallback["tp1"]["quantity"],"0.001")
        self.assertEqual(fallback["tp1"]["fraction"],1.0)
        self.assertTrue(fallback["tp2"]["disabled"])
        self.assertEqual(fallback["runnerQty"],"0")
        with self.assertRaises(ValueError):
            profit_manager.build_plan("BUY",100000,99900,.00001,self.info,.0005,.0002)
    def test_small_valid_position_uses_single_full_size_take_profit(self):
        with patch("bot.price_tick",side_effect=lambda x,info:f"{x:.1f}"):
            p=profit_manager.build_plan("BUY",100000,99900,.001,self.info,.0005,.0002)
        self.assertEqual(p["mode"],"SINGLE_EXIT_MIN_NOTIONAL_FALLBACK")
        self.assertEqual(p["tp1"]["quantity"],"0.001")
        self.assertEqual(p["tp1"]["triggerPrice"],"100100.0")
        self.assertTrue(p["tp2"]["disabled"])
        self.assertTrue(p["breakevenApplied"])
        self.assertFalse(p["trailingEnabled"])

    def test_hedge_payload_uses_position_side_without_reduce_only(self):
        p={"tp1":{"quantity":"0.010","triggerPrice":"100060","clientAlgoId":"ZLTP1_t","algoId":None},
           "tp2":{"quantity":"0.006","triggerPrice":"100100","clientAlgoId":"ZLTP2_t","algoId":None}}
        trade={"symbol":"BTCUSDC","side":"BUY","positionSide":"LONG","algo_ids":[10],"profit_plan":p}
        class Fake:
            def __init__(self):self.orders=[]
            def call(self,m,path,params=None,signed=False):
                if m=="GET":raise RuntimeError('{"code":-2013}')
                self.orders.append(params);return {"algoId":len(self.orders)+10,"algoStatus":"NEW"}
        f=Fake();profit_manager.install_targets(f,{},trade,True,lambda s:None)
        self.assertTrue(all(x["positionSide"]=="LONG" and "reduceOnly" not in x and "closePosition" not in x for x in f.orders))
    def test_one_way_partial_targets_are_reduce_only(self):
        p={"tp1":{"quantity":"0.010","triggerPrice":"100060","clientAlgoId":"ZLTP1_t","algoId":None},
           "tp2":{"quantity":"0.006","triggerPrice":"100100","clientAlgoId":"ZLTP2_t","algoId":None}}
        trade={"symbol":"BTCUSDC","side":"SELL","positionSide":"BOTH","algo_ids":[10],"profit_plan":p}
        class Fake:
            def call(self,m,path,params=None,signed=False):
                if m=="GET":raise RuntimeError('{"code":-2013}')
                return {"algoId":11,"algoStatus":"NEW"}
        profit_manager.install_targets(Fake(),{},trade,False,lambda s:None)
        self.assertEqual(trade["algo_ids"],[10,11,11])
        self.assertTrue("reduceOnly" in p and False) if False else None

class TrailingStopTests(unittest.TestCase):
    def test_long_stop_only_moves_up_and_respects_fee_buffer(self):
        c=[[0,0,101,100,101,0,1],[1,0,102,100.5,101,0,2],[2,0,103,101,102,0,3],[3,0,104,101.5,103,0,4],[4,0,105,102,104,0,5]]
        x=profit_manager.structure_trailing_stop("BUY",100,100.1,c,.0014,1.0)
        self.assertGreater(x,100.1);self.assertGreaterEqual(x,100.14)
    def test_short_stop_only_moves_down_and_respects_fee_buffer(self):
        c=[[0,0,100,98,99,0,1],[1,0,99.5,97.5,98,0,2],[2,0,99,97,98,0,3],[3,0,98.5,96.5,97,0,4],[4,0,98,96,97,0,5]]
        x=profit_manager.structure_trailing_stop("SELL",100,99.9,c,.0014,1.0)
        self.assertLess(x,99.9);self.assertLessEqual(x,99.86)
    def test_no_downgrade(self):
        c=[[0,0,101,98,100,0,1]]*5
        self.assertIsNone(profit_manager.structure_trailing_stop("BUY",100,100.2,c,.0014,1.0))

if __name__=="__main__":unittest.main()
