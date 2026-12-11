"""Offline safety regression tests: no network access and no real orders."""
import pathlib
import tempfile
import unittest
from unittest.mock import patch,MagicMock

import live_control
import live_engine

class LiveTradeStatisticsTests(unittest.TestCase):
    def test_recent_100_btcusdc_closed_trades_stats(self):
        history=[
            {"symbol":"BTCUSDC","side":"BUY","net":2.0,"at":1},
            {"symbol":"BTCUSDC","side":"SELL","net":-1.0,"at":2},
            {"symbol":"BTCUSDC","side":"BUY","net":0.0,"at":3},
            {"symbol":"ETHUSDT","side":"BUY","net":99.0,"at":4},
            {"symbol":"BTCUSDC","side":"SELL","net":-2.0,"at":5},
        ]
        result=live_engine.summarize_closed_trades(history)
        self.assertEqual(result["sampleSize"],4)
        self.assertEqual(result["wins"],1)
        self.assertEqual(result["losses"],2)
        self.assertEqual(result["breakeven"],1)
        self.assertAlmostEqual(result["winRatePct"],25.0)
        self.assertAlmostEqual(result["netPnlUSDC"],-1.0)
        self.assertAlmostEqual(result["averageWinUSDC"],2.0)
        self.assertAlmostEqual(result["averageLossUSDC"],-1.5)
        self.assertAlmostEqual(result["maxDrawdownUSDC"],3.0)
        self.assertEqual(result["maxConsecutiveLosses"],2)

    def test_statistics_limit_to_latest_100_and_ignore_invalid_records(self):
        history=[{"symbol":"BTCUSDC","net":1.0,"at":i} for i in range(105)]
        history.append({"symbol":"BTCUSDC","net":"bad","at":106})
        result=live_engine.summarize_closed_trades(history,100)
        self.assertEqual(result["sampleSize"],100)
        self.assertEqual(result["firstTradeAt"],5)
        self.assertEqual(result["lastTradeAt"],104)
        self.assertAlmostEqual(result["winRatePct"],100.0)

    def test_mfe_mae_and_holding_time_are_averaged_only_when_recorded(self):
        history=[
            {"symbol":"BTCUSDC","net":1.0,"at":1,"maxFavorableExcursionPct":0.8,
             "maxAdverseExcursionPct":0.2,"holdingSeconds":60},
            {"symbol":"BTCUSDC","net":-0.5,"at":2,"maxFavorableExcursionPct":0.1,
             "maxAdverseExcursionPct":0.9,"holdingSeconds":120},
            {"symbol":"BTCUSDC","net":0.2,"at":3},
        ]
        result=live_engine.summarize_closed_trades(history)
        self.assertEqual(result["mfeSampleSize"],2)
        self.assertAlmostEqual(result["averageMfePct"],0.45)
        self.assertEqual(result["maeSampleSize"],2)
        self.assertAlmostEqual(result["averageMaePct"],0.55)
        self.assertEqual(result["holdingTimeSampleSize"],2)
        self.assertAlmostEqual(result["averageHoldingSeconds"],90.0)

    def test_empty_history_has_null_rate_and_zero_net(self):
        result=live_engine.summarize_closed_trades([])
        self.assertEqual(result["sampleSize"],0)
        self.assertIsNone(result["winRatePct"])
        self.assertEqual(result["netPnlUSDC"],0.0)


class NetProfitTargetTests(unittest.TestCase):
    def test_long_and_short_targets_estimate_at_least_half_usdc_net(self):
        for side,entry,qty in (("BUY",50000,0.01),("SELL",50000,0.01)):
            target=live_engine.minimum_net_profit_target(side,entry,qty)
            net=live_engine.estimated_net_profit(side,entry,target,qty)
            self.assertGreaterEqual(net,0.5-1e-9)

    def test_invalid_quantity_is_rejected(self):
        with self.assertRaises(ValueError):
            live_engine.minimum_net_profit_target("BUY",50000,0)


class ExistingTakeProfitRecoveryTests(unittest.TestCase):
    def test_minus_4130_reuses_matching_open_take_profit_without_cancel(self):
        trade={"symbol":"BTCUSDC","side":"BUY","positionSide":"LONG",
               "entry":50000.0,"qty":0.01,"tp":50100.0,"algo_ids":[]}
        existing={"symbol":"BTCUSDC","side":"SELL","positionSide":"LONG",
                  "orderType":"TAKE_PROFIT_MARKET","closePosition":True,
                  "triggerPrice":"50200.0","algoId":789,"clientAlgoId":"ZLTP_previous",
                  "algoStatus":"NEW"}
        class Fake:
            def __init__(self): self.posts=0; self.cancels=0
            def call(self,method,path,params=None,signed=False):
                if method=="POST" and path=="/fapi/v1/algoOrder":
                    self.posts+=1
                    raise RuntimeError('HTTP 400: {"code":-4130,"msg":"An open stop or take profit order with GT"}')
                if method=="DELETE": self.cancels+=1
                return {}
            def algo_open(self,symbol): return [existing]
        api=Fake()
        info={"filters":[{"filterType":"PRICE_FILTER","tickSize":"0.1"}]}
        aid=live_engine.install_tp_only(api,trade,info,True)
        self.assertEqual(aid,789)
        self.assertEqual(trade["tp"],50200.0)
        self.assertTrue(trade["tp_reused_existing"])
        self.assertEqual(trade["algo_ids"],[789])
        self.assertEqual(api.posts,1)
        self.assertEqual(api.cancels,0)

    def test_unrelated_position_side_algo_is_not_adopted(self):
        trade={"symbol":"BTCUSDC","side":"BUY","positionSide":"LONG"}
        wrong={"symbol":"BTCUSDC","side":"SELL","positionSide":"SHORT",
               "orderType":"TAKE_PROFIT_MARKET","closePosition":True,
               "triggerPrice":"50200","algoId":1,"algoStatus":"NEW"}
        class Fake:
            def algo_open(self,symbol): return [wrong]
        self.assertEqual(live_engine._matching_open_take_profit(Fake(),trade),[])


class StaleTakeProfitLockRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.state={"halt":True,"halt_reason":"TP-only placement failed: RuntimeError",
                    "pending":None,"live_positions":{"BTCUSDC:LONG":{}}}
        self.position={"symbol":"BTCUSDC","positionAmt":"0.01",
                       "positionSide":"LONG","entryPrice":"50000"}

    def test_recovers_only_when_exact_matching_tp_exists_and_keeps_switch_off(self):
        tp={"symbol":"BTCUSDC","side":"SELL","positionSide":"LONG",
            "orderType":"TAKE_PROFIT_MARKET","closePosition":True,
            "triggerPrice":"50100","algoId":99,"algoStatus":"NEW"}
        class Fake:
            def algo_open(self,symbol): return [tp]
        with patch.object(live_engine,"persist") as save, \
             patch.object(live_control,"save_enabled") as switch:
            recovered=live_engine.recover_stale_manual_exit_lock(
                self.state,Fake(),[self.position],True)
        self.assertTrue(recovered)
        self.assertFalse(self.state["halt"])
        self.assertIsNone(self.state["halt_reason"])
        save.assert_called_once()
        switch.assert_called_once_with(False)
        self.assertTrue(self.state["halt_recovery_audit"][-1]["exchangeOrdersUntouched"])

    def test_does_not_clear_lock_when_position_has_no_tp(self):
        class Fake:
            def algo_open(self,symbol): return []
        with patch.object(live_engine,"persist") as save, \
             patch.object(live_control,"save_enabled") as switch:
            recovered=live_engine.recover_stale_manual_exit_lock(
                self.state,Fake(),[self.position],True)
        self.assertFalse(recovered)
        self.assertTrue(self.state["halt"])
        save.assert_not_called()
        switch.assert_not_called()

    def test_does_not_clear_lock_when_tp_is_wrong_direction(self):
        tp={"symbol":"BTCUSDC","side":"SELL","positionSide":"LONG",
            "orderType":"TAKE_PROFIT_MARKET","closePosition":True,
            "triggerPrice":"49900","algoId":99,"algoStatus":"NEW"}
        class Fake:
            def algo_open(self,symbol): return [tp]
        with patch.object(live_engine,"persist") as save:
            recovered=live_engine.recover_stale_manual_exit_lock(
                self.state,Fake(),[self.position],True)
        self.assertFalse(recovered)
        self.assertTrue(self.state["halt"])
        save.assert_not_called()


class LiveSwitchTests(unittest.TestCase):
    def test_entry_only_mode_never_arms_daily_stop_loss_lock(self):
        self.assertFalse(live_engine.should_latch_daily_loss_lock(False,10))
        self.assertFalse(live_engine.should_latch_daily_loss_lock(True,10))
        self.assertFalse(live_engine.should_latch_daily_loss_lock(True,99))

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

class DynamicExecutionLevelTests(unittest.TestCase):
    def test_structural_stop_is_rebased_to_fill_and_risk_capped(self):
        levels=live_engine.dynamic_execution_levels("BUY",100.1,100.0,99.5,101.0,30,0.25)
        self.assertTrue(levels["valid"])
        self.assertAlmostEqual(levels["stop"],99.6)
        self.assertAlmostEqual(levels["riskDistance"],0.5)
        capped=live_engine.dynamic_execution_levels("BUY",100.0,100.0,98.0,103.0,30,0.25)
        self.assertTrue(capped["valid"])
        self.assertAlmostEqual(capped["riskDistance"],100.0*0.25/30)

    def test_short_structural_stop_is_above_entry(self):
        levels=live_engine.dynamic_execution_levels("SELL",100.0,100.0,100.5,99.0,30,0.25)
        self.assertTrue(levels["valid"])
        self.assertGreater(levels["stop"],100.0)
        self.assertLess(levels["tp"] if "tp" in levels else 99.0,100.0)

    def test_market_fill_crossing_old_target_rebases_target_instead_of_locking(self):
        long_levels=live_engine.dynamic_execution_levels("BUY",101.2,100.0,99.1666667,101.0,30,0.25)
        self.assertTrue(long_levels["valid"])
        self.assertAlmostEqual(long_levels["tp"],102.2,places=5)
        self.assertLess(long_levels["stop"],101.2)
        short_levels=live_engine.dynamic_execution_levels("SELL",98.8,100.0,100.8333333,99.0,30,0.25)
        self.assertTrue(short_levels["valid"])
        self.assertAlmostEqual(short_levels["tp"],97.8,places=5)
        self.assertGreater(short_levels["stop"],98.8)

    def test_fill_rebases_stop_to_25_percent_margin_loss_ceiling(self):
        levels=live_engine.dynamic_execution_levels("SELL",99.0,100.0,100.9,99.5,30,0.25)
        self.assertTrue(levels["valid"])
        self.assertLessEqual(levels["riskDistance"],99.0*0.25/30+1e-9)


class ManualExitReconciliationTests(unittest.TestCase):
    def test_manual_close_does_not_request_income_or_latch_a_stop_loss(self):
        state=live_engine.blank()
        state["live_positions"]["BTCUSDC:BOTH"]={
            "symbol":"BTCUSDC","side":"BUY","positionSide":"BOTH","entry":100.0,
            "qty":1.0,"at":1,"opened_at_ms":1000,"algo_ids":[],"exit_mode":"MANUAL"
        }
        class Fake:
            def positions(self): return []
            def algo_open(self,symbol): return []
            def call(self,method,path,params=None,signed=False):
                if path=="/fapi/v1/income":
                    raise AssertionError("manual exit mode must not require income accounting")
                return []
        with patch.object(live_engine,"persist",return_value=None):
            unknown=live_engine.reconcile(Fake(),state,False)
        self.assertEqual(unknown,[])
        self.assertNotIn("BTCUSDC:BOTH",state["live_positions"])
        self.assertFalse(state["halt"])
        self.assertEqual(state["history"][-1]["reason"],"MANUAL_EXIT")

class EntryOnlySizingTests(unittest.TestCase):
    def test_entry_quantity_uses_available_wallet_times_leverage_notional(self):
        market={"filters":[]}
        with patch.object(live_engine.bot,"quantity_for",return_value=0.012) as sizing:
            result=live_engine.entry_quantity(100.0,50000.0,market,30)
        self.assertEqual(result,0.012)
        args,kwargs=sizing.call_args
        self.assertEqual(args[0],100.0)
        self.assertEqual(args[1],50000.0)
        self.assertAlmostEqual(args[2],50000.0/30.0)
        self.assertEqual(kwargs["risk_fraction"],1.0)
        self.assertEqual(kwargs["margin_fraction"],1.0)
        self.assertEqual(kwargs["leverage"],30.0)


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
        self.assertEqual([call.args[1] for call in api.candles.call_args_list],["30m","15m","5m","1m"])
        self.assertEqual(state["last_scan"]["status"],"WAIT")
        self.assertIn("等待",state["last_scan"]["reason"])
        api.call.assert_not_called()
        api.positions.assert_called_once_with()
    def test_tp_only_entry_places_one_take_profit_and_never_a_stop(self):
        state=live_engine.blank()
        s={"symbol":"BTCUSDC","side":"BUY","price":100.0,
            "targetStructure":103.0,"tp":102.9,"candle_close":10,"strength":1}
        p={"symbol":"BTCUSDC","positionSide":"LONG","positionAmt":"1","entryPrice":"100"}
        class Fake:
            def __init__(self):self.orders=[];self.placed=False
            def positions(self):return [p] if self.placed else []
            def call(self,method,path,params=None,signed=False):
                if method=="POST" and path=="/fapi/v1/order":
                    self.placed=True;self.orders.append(("entry",params));return {"orderId":100,"status":"FILLED"}
                if method=="POST" and path=="/fapi/v1/algoOrder":
                    self.orders.append(("algo",params));return {"algoId":501}
                return {}
        fake=Fake()
        with patch.object(live_engine,"persist",return_value=None), patch.object(live_engine.bot,"price_tick",side_effect=lambda x,info:str(x)):
            live_engine.enter(fake,state,s,1.0,{"filters":[]},True,30)
        trade=state["live_positions"]["BTCUSDC:LONG"]
        self.assertIsNone(state["pending"])
        self.assertEqual(trade["exit_mode"],"TP_ONLY")
        self.assertIsNone(trade["stop"])
        self.assertGreater(trade["tp"],trade["entry"])
        self.assertEqual(trade["algo_ids"],[501])
        self.assertEqual([x[0] for x in fake.orders],["entry","algo"])
        tp=fake.orders[1][1]
        self.assertEqual(tp["type"],"TAKE_PROFIT_MARKET")
        self.assertEqual(tp["positionSide"],"LONG")
        self.assertEqual(tp["closePosition"],"true")
        self.assertFalse(any("STOP" in str(x[1].get("type","")) for x in fake.orders if x[0]=="algo"))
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


class HedgePositionSlotTests(unittest.TestCase):
    def test_long_and_short_have_independent_slots(self):
        self.assertEqual(live_engine.position_key("BTCUSDC","LONG"),"BTCUSDC:LONG")
        self.assertEqual(live_engine.position_key("BTCUSDC","SHORT"),"BTCUSDC:SHORT")
        self.assertNotEqual(live_engine.position_key("BTCUSDC","LONG"),
                            live_engine.position_key("BTCUSDC","SHORT"))

    def test_legacy_symbol_slot_migrates_without_losing_position(self):
        state={"halt":False,"pending":None,"live_positions":{
            "BTCUSDC":{"symbol":"BTCUSDC","side":"BUY","positionSide":"LONG","entry":100}
        },"last_signals":{},"last_scan":{},"history":[]}
        with tempfile.TemporaryDirectory() as d:
            p=pathlib.Path(d)/"state.json"
            p.write_text(__import__("json").dumps(state))
            with patch.object(live_engine,"STATE_FILE",p):
                loaded=live_engine.load()
        self.assertIn("BTCUSDC:LONG",loaded["live_positions"])
        self.assertEqual(loaded["live_positions"]["BTCUSDC:LONG"]["entry"],100)

    def test_one_way_mode_has_a_single_both_slot(self):
        self.assertEqual(live_engine.position_key("BTCUSDC",
                         live_engine.position_side("BUY",False)),"BTCUSDC:BOTH")


class DirectionalMultiPositionEntryTests(unittest.TestCase):
    def test_opposite_direction_can_open_while_one_side_is_owned_and_uses_cross_margin(self):
        state=live_engine.blank()
        state["live_positions"]["BTCUSDC:LONG"]={
            "symbol":"BTCUSDC","side":"BUY","positionSide":"LONG","entry":100.0,
            "qty":0.01,"exit_mode":"MANUAL","algo_ids":[]}
        existing={"symbol":"BTCUSDC","positionSide":"LONG","positionAmt":"0.01","entryPrice":"100"}
        short={"symbol":"BTCUSDC","positionSide":"SHORT","positionAmt":"-0.01","entryPrice":"99"}
        class Fake:
            def __init__(self):
                self.rows=[existing];self.margin_modes=[];self.order_params=None
            def positions(self):return list(self.rows)
            def info(self):return {"BTCUSDC":{"filters":[]}}
            def call(self,method,path,params=None,signed=False):
                if path=="/fapi/v1/marginType":
                    self.margin_modes.append(params["marginType"]);return {}
                if method=="POST" and path=="/fapi/v1/order":
                    self.order_params=params;self.rows.append(short);return {"status":"FILLED"}
                if method=="POST" and path=="/fapi/v1/algoOrder":
                    self.tp_params=params;return {"algoId":778}
                return {}
        api=Fake()
        with patch.object(live_engine,"persist",return_value=None), patch.object(live_engine.bot,"price_tick",side_effect=lambda x,info:str(x)):
            entered=live_engine.enter(api,state,{"symbol":"BTCUSDC","side":"SELL","price":99,"tp":98.5,"targetStructure":98.4},0.01,{},True,30)
        self.assertTrue(entered)
        self.assertIn("BTCUSDC:LONG",state["live_positions"])
        self.assertIn("BTCUSDC:SHORT",state["live_positions"])
        self.assertEqual(api.margin_modes,[])
        self.assertEqual(api.order_params["positionSide"],"SHORT")
        self.assertEqual(state["live_positions"]["BTCUSDC:SHORT"]["exit_mode"],"TP_ONLY")
        self.assertEqual(api.tp_params["type"],"TAKE_PROFIT_MARKET")
        self.assertEqual(api.tp_params["positionSide"],"SHORT")

    def test_same_direction_second_entry_is_rejected(self):
        state=live_engine.blank()
        state["live_positions"]["BTCUSDC:LONG"]={
            "symbol":"BTCUSDC","side":"BUY","positionSide":"LONG","entry":100.0}
        api=MagicMock()
        entered=live_engine.enter(api,state,{"symbol":"BTCUSDC","side":"BUY"},0.01,{},True,30)
        self.assertFalse(entered)
        api.call.assert_not_called()

    def test_mark_price_beyond_atr_chase_limit_blocks_entry_before_any_order(self):
        state=live_engine.blank()
        api=MagicMock()
        api.info.return_value={"BTCUSDC":{"status":"TRADING","contractType":"PERPETUAL","marginAsset":"USDC"}}
        api.candles.return_value=[]
        api.mark.return_value=102.0
        candidate={"symbol":"BTCUSDC","side":"BUY","price":100.0,"tp":103.0,
                   "targetStructure":103.0,"candle_close":60000,"setup":"5M_PULLBACK_CONTINUATION",
                   "snapshot":{"atr5_5m":10.0}}
        controls={"leverage":30}
        with patch.object(live_engine,"read_control",return_value=controls), \
             patch.object(live_engine.live_control,"read",return_value={"enabled":True}), \
             patch.object(live_engine.bot,"KILL_FILE",new=MagicMock(exists=lambda:False)), \
             patch.object(live_engine,"adopt_exchange_positions"), \
             patch.object(live_engine,"reconcile",return_value=[]), \
             patch.object(live_engine,"wallet_assets",return_value=({"USDC":100.0},100.0)), \
             patch.object(live_engine.live_settings,"read",return_value={"margin_usdc":10.0}), \
             patch.object(live_engine,"user_strategy_signals",return_value=[candidate]), \
             patch.object(live_engine,"strategy_diagnose",return_value={"status":"SIGNAL","reason":"test"}), \
             patch.object(live_engine.bot,"margin_asset",return_value="USDC"), \
             patch.object(live_engine,"entry_quantity") as sizing, \
             patch.object(live_engine,"persist",return_value=None):
            live_engine.tick(api,state,True)
        self.assertEqual(state["last_scan"]["status"],"BLOCKED")
        self.assertIn("超过ATR动态追价范围",state["last_scan"]["reason"])
        self.assertEqual(state["last_scan"]["entryQuality"]["maximumDeviation"],0.2)
        sizing.assert_not_called()
        api.mark.assert_called_once_with("BTCUSDC")
        api.call.assert_not_called()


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


class UncertainMarketOrderReconciliationTests(unittest.TestCase):
    class FakeAPI:
        def __init__(self, order=None, history=None, trades=None, positions=None,
                     open_orders=None, algos=None, submit_error=None):
            self.order=order
            self.history=history or []
            self.trades=trades or []
            self.position_rows=positions or []
            self.open_orders=open_orders or []
            self.algos=algos or []
            self.submit_error=submit_error
            self.submits=0
        def call(self,method,path,params=None,signed=False):
            if method=="POST" and path=="/fapi/v1/order":
                self.submits+=1
                if self.submit_error:
                    raise self.submit_error
                return {"status":"FILLED"}
            if path=="/fapi/v1/order":
                if self.order is not None:return self.order
                raise RuntimeError('Exchange error HTTP 400: {"code":-2013,"msg":"Order does not exist."}')
            if path=="/fapi/v1/allOrders":return self.history
            if path=="/fapi/v1/userTrades":return self.trades
            if path=="/fapi/v1/openOrders":return self.open_orders
            return {}
        def positions(self):return self.position_rows
        def algo_open(self,symbol):return self.algos

    def setUp(self):
        self.pending={"symbol":"BTCUSDC","clientId":"ZLF_TEST_ORDER_123",
                      "positionSide":"LONG","at":int(__import__("time").time())}

    def test_order_absent_everywhere_and_account_flat_is_definitively_not_accepted(self):
        api=self.FakeAPI()
        with patch.object(live_engine.time,"sleep",return_value=None):
            result=live_engine.reconcile_uncertain_entry(api,self.pending,attempts=2,retry_delay=0)
        self.assertEqual(result["decision"],"not_accepted")

    def test_filled_client_order_is_reconciled_as_execution_not_retried(self):
        api=self.FakeAPI(order={"status":"FILLED","executedQty":"0.01","clientOrderId":self.pending["clientId"]})
        result=live_engine.reconcile_uncertain_entry(api,self.pending,attempts=1)
        self.assertEqual(result["decision"],"filled")
        self.assertEqual(api.submits,0)

    def test_order_history_is_checked_when_direct_query_returns_minus_2013(self):
        api=self.FakeAPI(history=[{"status":"FILLED","executedQty":"0.01",
                                   "clientOrderId":self.pending["clientId"]}])
        result=live_engine.reconcile_uncertain_entry(api,self.pending,attempts=1)
        self.assertEqual(result["decision"],"filled")

    def test_nonterminal_order_remains_locked(self):
        api=self.FakeAPI(order={"status":"NEW","executedQty":"0"})
        result=live_engine.reconcile_uncertain_entry(api,self.pending,attempts=1)
        self.assertEqual(result["decision"],"uncertain")

    def test_recent_trade_prevents_clearing_pending_intent(self):
        api=self.FakeAPI(trades=[{"time":self.pending["at"]*1000+10,"qty":"0.01"}])
        result=live_engine.reconcile_uncertain_entry(api,self.pending,attempts=1)
        self.assertEqual(result["decision"],"uncertain")

    def test_submit_exception_clears_only_after_full_negative_reconciliation(self):
        api=self.FakeAPI(submit_error=RuntimeError("HTTP 503 transport timeout"))
        state=live_engine.blank()
        strategy={"symbol":"BTCUSDC","side":"BUY","price":100.0,"tp":101.0}
        with patch.object(live_engine,"persist",return_value=None):
            entered=live_engine.enter(api,state,strategy,1.0,{},True,30)
        self.assertFalse(entered)
        self.assertIsNone(state["pending"])
        self.assertFalse(state["halt"])
        self.assertEqual(api.submits,1)

    def test_binance_error_code_parser_recognizes_order_not_found(self):
        exc=RuntimeError('HTTP 400: {"code":-2013,"msg":"Order does not exist."}')
        self.assertEqual(live_engine._binance_error_code(exc),-2013)



class StaleManualExitLockRecoveryTests(unittest.TestCase):
    def test_clears_stale_runtime_lock_while_preserving_existing_position(self):
        state=live_engine.blank()
        state["halt"]=True
        state["halt_reason"]="Live cycle failure: RuntimeError"
        state["live_positions"]["BTCUSDC:LONG"]={
            "symbol":"BTCUSDC","side":"BUY","positionSide":"LONG",
            "qty":0.003,"entry":48979.9,"exit_mode":"MANUAL","algo_ids":[]
        }
        before=dict(state["live_positions"])
        with patch.object(live_engine,"persist") as save, \
             patch.object(live_engine.live_control,"save_enabled") as disarm:
            recovered=live_engine.recover_stale_manual_exit_lock(state)
        self.assertTrue(recovered)
        self.assertFalse(state["halt"])
        self.assertIsNone(state["halt_reason"])
        self.assertEqual(state["live_positions"],before)
        self.assertEqual(state["halt_recovery_audit"][-1]["preservedPositionSlots"],["BTCUSDC:LONG"])
        save.assert_called_once_with(state)
        disarm.assert_called_once_with(False)

    def test_unresolved_pending_order_keeps_runtime_lock(self):
        state=live_engine.blank()
        state["halt"]=True
        state["halt_reason"]="Live cycle failure: RuntimeError: timeout"
        state["pending"]={"symbol":"BTCUSDC","clientId":"ZLF_PENDING","at":1}
        with patch.object(live_engine,"persist") as save, \
             patch.object(live_engine.live_control,"save_enabled") as disarm:
            recovered=live_engine.recover_stale_manual_exit_lock(state)
        self.assertFalse(recovered)
        self.assertTrue(state["halt"])
        self.assertEqual(state["halt_reason"],"Live cycle failure: RuntimeError: timeout")
        save.assert_not_called()
        disarm.assert_not_called()

    def test_unrelated_lock_reason_is_not_cleared(self):
        state=live_engine.blank()
        state["halt"]=True
        state["halt_reason"]="Kill file present"
        with patch.object(live_engine,"persist") as save:
            recovered=live_engine.recover_stale_manual_exit_lock(state)
        self.assertFalse(recovered)
        self.assertTrue(state["halt"])
        save.assert_not_called()


class LiveExcursionTelemetryTests(unittest.TestCase):
    def test_long_position_tracks_current_move_mfe_mae_and_hold_time(self):
        state=live_engine.blank()
        state["live_positions"]["BTCUSDC:LONG"]={
            "symbol":"BTCUSDC","side":"BUY","entry":100.0,"opened_at_ms":100000
        }
        self.assertTrue(live_engine.update_position_excursions(state,"BTCUSDC",101.0,now_ms=160000))
        trade=state["live_positions"]["BTCUSDC:LONG"]
        self.assertAlmostEqual(trade["currentMovePct"],1.0)
        self.assertAlmostEqual(trade["maxFavorableExcursionPct"],1.0)
        self.assertAlmostEqual(trade["maxAdverseExcursionPct"],0.0)
        self.assertEqual(trade["holdingSeconds"],60)
        live_engine.update_position_excursions(state,"BTCUSDC",98.0,now_ms=220000)
        self.assertAlmostEqual(trade["currentMovePct"],-2.0)
        self.assertAlmostEqual(trade["maxFavorableExcursionPct"],1.0)
        self.assertAlmostEqual(trade["maxAdverseExcursionPct"],2.0)
        live_engine.update_position_excursions(state,"BTCUSDC",100.5,now_ms=280000)
        self.assertAlmostEqual(trade["maxFavorableExcursionPct"],1.0)
        self.assertAlmostEqual(trade["maxAdverseExcursionPct"],2.0)

    def test_short_position_tracks_opposite_direction_excursions(self):
        state=live_engine.blank()
        state["live_positions"]["BTCUSDC:SHORT"]={
            "symbol":"BTCUSDC","side":"SELL","entry":100.0,"at":100
        }
        live_engine.update_position_excursions(state,"BTCUSDC",99.0,now_ms=160000)
        trade=state["live_positions"]["BTCUSDC:SHORT"]
        self.assertAlmostEqual(trade["currentMovePct"],1.0)
        self.assertAlmostEqual(trade["maxFavorableExcursionPct"],1.0)
        live_engine.update_position_excursions(state,"BTCUSDC",103.0,now_ms=220000)
        self.assertAlmostEqual(trade["currentMovePct"],-3.0)
        self.assertAlmostEqual(trade["maxAdverseExcursionPct"],3.0)

    def test_invalid_or_other_symbol_price_does_not_mutate_positions(self):
        state=live_engine.blank()
        trade={"symbol":"BTCUSDC","side":"BUY","entry":100.0}
        state["live_positions"]["BTCUSDC:LONG"]=trade
        self.assertFalse(live_engine.update_position_excursions(state,"BTCUSDC",0,now_ms=1))
        self.assertFalse(live_engine.update_position_excursions(state,"ETHUSDT",101,now_ms=1))
        self.assertNotIn("currentMovePct",trade)
