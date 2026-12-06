import unittest
from bot import ema, atr, signal, quantity_for, levels, pnl, take_profit_from_15m, timeframe_direction, update_paper_loss_streak, money_stop_price

class RiskTests(unittest.TestCase):
    def test_ema_flat(self):
        self.assertAlmostEqual(ema([100]*60, 20), 100)
    def test_levels(self):
        self.assertAlmostEqual(levels("BUY",100,2)[0],98)
        self.assertAlmostEqual(levels("BUY",100,2)[1],103.6)
        self.assertAlmostEqual(levels("SELL",100,2)[0],102)
        self.assertAlmostEqual(levels("SELL",100,2)[1],96.4)
    def test_quantity_limit(self):
        info={"filters":[
            {"filterType":"MARKET_LOT_SIZE","stepSize":"0.001","minQty":"0.001","maxQty":"100"},
            {"filterType":"MIN_NOTIONAL","notional":"5"},
            {"filterType":"PRICE_FILTER","tickSize":"0.01"}]}
        # 200 USDT, 10x, 15% margin -> max notional 300
        q=quantity_for(200, 100, 1, info, risk_fraction=.25, margin_fraction=.15, leverage=10)
        self.assertAlmostEqual(q,3)
    def test_full_margin_uses_all_available_collateral_not_risk_distance(self):
        info={"filters":[
            {"filterType":"MARKET_LOT_SIZE","stepSize":"0.001","minQty":"0.001","maxQty":"100"},
            {"filterType":"MIN_NOTIONAL","notional":"5"}]}
        q=quantity_for(50,100,10,info,risk_fraction=.25,margin_fraction=1.0,
                       leverage=30,risk_base=50,full_margin=True)
        self.assertAlmostEqual(q,15.0)

    def test_quantity_min_notional(self):
        info={"filters":[{"filterType":"MARKET_LOT_SIZE","stepSize":"1","minQty":"1","maxQty":"100"},
                         {"filterType":"MIN_NOTIONAL","notional":"100"}]}
        self.assertEqual(quantity_for(200, 500, 5, info, risk_fraction=.25, margin_fraction=.15, leverage=10),0)
    def test_pnl_includes_fees(self):
        t={"side":"BUY","entry":100,"qty":1}
        self.assertAlmostEqual(pnl(t,101),1-(100+101)*.0005)
    def test_btcusdc_margin_wallet_and_quantity(self):
        from bot import SYMBOLS, API
        from symbol_config import margin_asset
        self.assertIn("BTCUSDC", SYMBOLS)
        self.assertEqual(margin_asset("BTCUSDC"),"USDC")
        self.assertEqual(margin_asset("BTCUSDT"),"USDT")
        api=API()
        def fake_call(method,path,params=None,signed=False):
            self.assertEqual(path,"/fapi/v3/balance")
            return [{"asset":"USDT","balance":"0"},{"asset":"USDC","balance":"200"}]
        api.call=fake_call
        self.assertEqual(api.balance("USDC"),200)
        self.assertEqual(api.balance("USDT"),0)
        rules={"filters":[
            {"filterType":"MARKET_LOT_SIZE","stepSize":"0.001","minQty":"0.001","maxQty":"50"},
            {"filterType":"MIN_NOTIONAL","notional":"50"}]}
        self.assertAlmostEqual(quantity_for(api.balance("USDC"),120000,480,rules,risk_fraction=.015,margin_fraction=.15,leverage=30),0.005)
        self.assertEqual(quantity_for(api.balance("USDT"),120000,480,rules),0.)
    def test_ban_response_is_not_retried(self):
        from bot import API
        class FakeResp:
            status_code=418
            headers={"Retry-After":"3600"}
            text="IP temporarily banned"
            ok=False
        class FakeSession:
            def __init__(self): self.count=0
            def request(self,*a,**kw):
                self.count+=1
                return FakeResp()
        client=API()
        client.session=FakeSession()
        with self.assertRaisesRegex(RuntimeError, "HTTP 418; Retry-After=3600"):
            client.call("GET","/fapi/v1/time")
        self.assertEqual(client.session.count,1)


    def test_take_profit_uses_exact_last_five_closed_15m_candles(self):
        candles=[]
        for i in range(7):
            candles.append([i,"10000","10050","9950","10010","1",i+1])
        candles[-5][2]="10200"
        candles[-5][3]="9800"
        candles[-1][2]="10100"
        candles[-1][3]="9900"
        self.assertAlmostEqual(take_profit_from_15m("BUY",candles),10080)
        self.assertAlmostEqual(take_profit_from_15m("SELL",candles),9920)

    def test_risk_budget_uses_current_balance_and_compounds_down(self):
        info={"filters":[
            {"filterType":"MARKET_LOT_SIZE","stepSize":"0.001","minQty":"0.001","maxQty":"100"},
            {"filterType":"MIN_NOTIONAL","notional":"5"}]}
        q1=quantity_for(50,100,1,info,risk_fraction=.25,margin_fraction=1.0,
                        leverage=30,risk_base=50)
        self.assertAlmostEqual(q1,11.363)
        self.assertLessEqual(q1*1,12.5)
        q2=quantity_for(37.5,100,1,info,risk_fraction=.25,margin_fraction=1.0,
                        leverage=30,risk_base=37.5)
        self.assertAlmostEqual(q2,8.522)
        self.assertLessEqual(q2*1,9.375)

    def test_two_consecutive_stops_halt_for_day_and_win_resets_streak(self):
        state={"consecutive_stop_losses":0}
        self.assertEqual(update_paper_loss_streak(state,"STOP"),1)
        self.assertEqual(update_paper_loss_streak(state,"STOP"),2)
        self.assertEqual(update_paper_loss_streak(state,"TAKE_PROFIT"),0)
        self.assertEqual(update_paper_loss_streak(state,"STOP"),1)

    def test_money_stop_price_hits_exact_current_balance_loss_budget(self):
        # Net PnL including both taker fees equals the current-account risk cap.
        q1=11.363
        sl1=money_stop_price("BUY",100,q1,12.5)
        from bot import TAKER_FEE
        self.assertAlmostEqual((sl1-100)*q1-(sl1+100)*q1*TAKER_FEE,-12.5,places=6)
        q2=8.522
        sl2=money_stop_price("BUY",100,q2,9.375)
        self.assertAlmostEqual((sl2-100)*q2-(sl2+100)*q2*TAKER_FEE,-9.375,places=6)

    def test_timeframe_direction_requires_aligned_ema_and_rsi(self):
        rising=[]
        for i in range(70):
            close=100+i
            rising.append([i,str(close-0.2),str(close+0.5),str(close-0.5),str(close),"10",i+1])
        self.assertEqual(timeframe_direction(rising),"BUY")

    def test_no_signal_flat_market(self):
        c=[]
        for i in range(160):
            c.append([i, "100", "100.1", "99.9", "100", "1", i+1])
        self.assertIsNone(signal(c,c,c,c))

if __name__=="__main__":
    unittest.main()
