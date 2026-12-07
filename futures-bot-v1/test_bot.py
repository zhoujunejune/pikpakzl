import unittest
from bot import ema, atr, quantity_for, pnl

class RiskTests(unittest.TestCase):
    def test_ema_flat(self):
        self.assertAlmostEqual(ema([100]*60, 20), 100)
    def test_quantity_limit(self):
        info={"filters":[
            {"filterType":"MARKET_LOT_SIZE","stepSize":"0.001","minQty":"0.001","maxQty":"100"},
            {"filterType":"MIN_NOTIONAL","notional":"5"},
            {"filterType":"PRICE_FILTER","tickSize":"0.01"}]}
        # 200 USDC, 30x, 25% equity risk; full-wallet margin is available.
        q=quantity_for(200, 100, 1, info)
        self.assertAlmostEqual(q,50)
    def test_full_margin_25_percent_stop_and_sizing(self):
        from bot import stop_price, full_margin_risk_distance
        balance=200.0
        entry=100.0
        leverage=30
        distance=full_margin_risk_distance(entry,leverage,0.25)
        self.assertAlmostEqual(distance,entry*0.25/30)
        long_stop=stop_price("BUY",entry,leverage,0.25)
        short_stop=stop_price("SELL",entry,leverage,0.25)
        self.assertAlmostEqual((entry-long_stop)/entry*leverage,0.25)
        self.assertAlmostEqual((short_stop-entry)/entry*leverage,0.25)
        info={"filters":[
            {"filterType":"MARKET_LOT_SIZE","stepSize":"0.001","minQty":"0.001","maxQty":"1000"},
            {"filterType":"MIN_NOTIONAL","notional":"5"}]}
        qty=quantity_for(balance,entry,distance,info,
                         risk_fraction=0.25,margin_fraction=1.0,
                         leverage=leverage,cost_rate=0.0)
        self.assertAlmostEqual(qty*entry/leverage,balance,places=3)
        self.assertAlmostEqual((entry-long_stop)*qty,balance*0.25,places=3)

    def test_quantity_min_notional(self):
        info={"filters":[{"filterType":"MARKET_LOT_SIZE","stepSize":"1","minQty":"1","maxQty":"100"},
                         {"filterType":"MIN_NOTIONAL","notional":"100"}]}
        self.assertEqual(quantity_for(200, 500, 5, info),10.0)
    def test_pnl_includes_fees(self):
        t={"side":"BUY","entry":100,"qty":1}
        self.assertAlmostEqual(pnl(t,101),1-(100+101)*.0005)
    def test_btcusdc_margin_wallet_and_quantity(self):
        from bot import SYMBOLS, API
        from symbol_config import margin_asset
        self.assertIn("BTCUSDC", SYMBOLS)
        self.assertEqual(margin_asset("BTCUSDC"),"USDC")
        with self.assertRaises(ValueError): margin_asset("BTCUSDT")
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
        self.assertAlmostEqual(quantity_for(api.balance("USDC"),120000,480,rules),0.05)
        self.assertEqual(quantity_for(api.balance("USDT"),120000,480,rules),0.)
    def test_mark_prefers_fresh_websocket_and_falls_back_to_rest(self):
        from bot import API
        class Stream:
            def __init__(self,value): self.value=value
            def latest_mark(self,max_age=None): return self.value
        api=API()
        api.market_stream=Stream(65001.5)
        api.call=lambda *a,**k: (_ for _ in ()).throw(AssertionError("REST should not be called"))
        self.assertEqual(api.mark("BTCUSDC"),65001.5)
        api.market_stream=Stream(None)
        api.call=lambda *a,**k: {"markPrice":"65002.5"}
        self.assertEqual(api.mark("BTCUSDC"),65002.5)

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


if __name__=="__main__":
    unittest.main()
