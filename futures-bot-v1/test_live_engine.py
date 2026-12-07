"""Offline safety regression tests: no network access and no real orders."""
import pathlib
import tempfile
import unittest
from unittest.mock import patch,MagicMock

import live_control
import live_engine

class LiveSwitchTests(unittest.TestCase):
    def setUp(self):
        self.dir=tempfile.TemporaryDirectory()
        self.path=pathlib.Path(self.dir.name)/"live-control.json"
        self.p=patch.object(live_control,"PATH",self.path)
        self.p.start()
    def tearDown(self):
        self.p.stop();self.dir.cleanup()
    def test_off_by_default_and_disarm_on_restart(self):
        self.assertFalse(live_control.read()["enabled"])
        live_control.save_enabled(True)
        self.assertTrue(live_control.read()["enabled"])
        live_control.disarm_at_startup()
        self.assertFalse(live_control.read()["enabled"])
    def test_corrupt_control_fails_closed(self):
        self.path.write_text("{broken")
        with self.assertRaises(Exception):live_control.read()
    def test_hedge_mode_uses_explicit_side(self):
        self.assertEqual(live_engine.position_side("BUY",True),"LONG")
        self.assertEqual(live_engine.position_side("SELL",True),"SHORT")
        self.assertEqual(live_engine.position_side("BUY",False),"BOTH")

    def test_halt_persists_reason_and_disarms_switch(self):
        state=live_engine.blank()
        with patch.object(live_engine,"persist") as save, \
             patch.object(live_engine.live_control,"save_enabled") as disarm:
            live_engine.halt(state,"test reconciliation failure")
        self.assertTrue(state["halt"])
        self.assertEqual(state["halt_reason"],"test reconciliation failure")
        save.assert_called_once_with(state)
        disarm.assert_called_once_with(False)

class LiveExecutionSafetyTests(unittest.TestCase):
    def test_unarmed_live_tick_scans_signals_but_never_submits_orders(self):
        state=live_engine.blank()
        api=MagicMock()
        api.info.return_value={"BTCUSDC":{"status":"TRADING","contractType":"PERPETUAL","marginAsset":"USDC"}}
        api.candles.return_value=[[0,1,1,1,100,1,0,0,0,0,0,0]]*100
        controls={"entry_enabled":True,"emergency_stop":False,
            "leverage":30,"risk_fraction":.25,"max_margin_fraction":1.0}
        with patch.object(live_engine,"read_control",return_value=controls), \
             patch.object(live_engine.live_control,"read",return_value={"enabled":False}), \
             patch.object(live_engine.bot,"KILL_FILE",new=MagicMock(exists=lambda:False)), \
             patch.object(live_engine,"user_strategy",return_value=None), \
             patch.object(live_engine,"strategy_diagnose",return_value={"note":"等待均线条件"}), \
             patch.object(live_engine,"persist",return_value=None):
            live_engine.tick(api,state,True)
        self.assertEqual(api.candles.call_count,4)
        self.assertEqual(state["last_scan"]["status"],"WAIT")
        self.assertIn("等待",state["last_scan"]["reason"])
        api.call.assert_not_called()
        api.positions.assert_not_called()
    def test_hedge_order_includes_long_and_exchange_stop_tp(self):
        state=live_engine.blank()
        s={"symbol":"BTCUSDC","side":"BUY","price":100.0,
            "distance":1.5,"stop":97.5,"tp":103.0,"candle_close":10,"strength":1}
        p={"symbol":"BTCUSDC","positionSide":"LONG","positionAmt":"1",
           "entryPrice":"100"}
        class Fake:
            def __init__(self):
                self.orders=[]
                self.placed=False
                self.n=0
            def positions(self):
                return [p] if self.placed else []
            def call(self,method,path,params=None,signed=False):
                if path=="/fapi/v1/order":
                    self.placed=True
                    self.orders.append(("entry",params))
                    return {"orderId":100,"status":"FILLED"}
                if path=="/fapi/v1/algoOrder":
                    self.n+=1
                    self.orders.append(("algo",params))
                    return {"algoId":self.n}
                return {}
        fake=Fake()
        with patch.object(live_engine,"persist",return_value=None):
            live_engine.enter(fake,state,s,1.0,
                {"filters":[{"filterType":"PRICE_FILTER","tickSize":"0.01"}]},True,10)
        self.assertIsNone(state["pending"])
        self.assertAlmostEqual(state["live_positions"]["BTCUSDC"]["stop"],97.5)
        self.assertEqual(state["live_positions"]["BTCUSDC"]["tp"],103.0)
        self.assertEqual(len(state["live_positions"]["BTCUSDC"]["algo_ids"]),2)
        self.assertEqual(fake.orders[0][1]["positionSide"],"LONG")
        self.assertEqual([x[1]["type"] for x in fake.orders[1:]],
                         ["STOP_MARKET","TAKE_PROFIT_MARKET"])
        self.assertTrue(all(x[1]["positionSide"]=="LONG" and
                            x[1]["closePosition"]=="true" for x in fake.orders[1:]))
    def test_reject_foreign_positions_before_market_order(self):
        state=live_engine.blank()
        s={"symbol":"BTCUSDC","side":"BUY","distance":1.5,"stop":98.5,"tp":102.0}
        class Fake:
            def positions(self):
                return [{"symbol":"ETHUSDT","positionSide":"SHORT",
                         "positionAmt":"-1"}]
            def call(self,method,path,params=None,signed=False):
                if path=="/fapi/v1/order":raise AssertionError("MUST NOT SUBMIT")
                return {}
        with self.assertRaises(RuntimeError):
            live_engine.enter(Fake(),state,s,1,{},True,10)
        self.assertIsNone(state["pending"])

if __name__=="__main__":unittest.main()


class HedgeRecoveryTests(unittest.TestCase):
    def test_reconstructs_hedge_long_only_with_matching_stop_and_tp(self):
        from recovery import reconstruct_owned_position
        p={"symbol":"BTCUSDC","positionSide":"LONG","positionAmt":"0.01","entryPrice":"100"}
        algos=[
            {"symbol":"BTCUSDC","side":"SELL","positionSide":"LONG","closePosition":"true",
             "orderType":"STOP_MARKET","triggerPrice":"95","algoId":11,
             "clientAlgoId":"ZLS_test","algoStatus":"NEW"},
            {"symbol":"BTCUSDC","side":"SELL","positionSide":"LONG","closePosition":"true",
             "orderType":"TAKE_PROFIT_MARKET","triggerPrice":"110","algoId":12,
             "clientAlgoId":"ZLT_test","algoStatus":"NEW"}]
        restored=reconstruct_owned_position([p],algos,("BTCUSDC",))
        self.assertEqual(restored["positionSide"],"LONG")
        self.assertEqual(restored["side"],"BUY")
        self.assertEqual(restored["algo_ids"],[11,12])

    def test_rejects_hedge_recovery_when_protection_side_mismatches(self):
        from recovery import reconstruct_owned_position,ManualReviewRequired
        p={"symbol":"BTCUSDC","positionSide":"SHORT","positionAmt":"-0.01","entryPrice":"100"}
        algos=[
            {"symbol":"BTCUSDC","side":"BUY","positionSide":"BOTH","closePosition":"true",
             "orderType":"STOP_MARKET","triggerPrice":"105","algoId":11,
             "clientAlgoId":"ZLS_test","algoStatus":"NEW"},
            {"symbol":"BTCUSDC","side":"BUY","positionSide":"SHORT","closePosition":"true",
             "orderType":"TAKE_PROFIT_MARKET","triggerPrice":"90","algoId":12,
             "clientAlgoId":"ZLT_test","algoStatus":"NEW"}]
        with self.assertRaises(ManualReviewRequired):
            reconstruct_owned_position([p],algos,("BTCUSDC",))
