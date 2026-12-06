"""Paper dashboard exposes only the BTCUSDC portfolio."""
import unittest
from unittest.mock import patch
import serve

class DashboardSymbolStatsTests(unittest.TestCase):
    def test_only_btcusdc_history_and_position_are_exposed(self):
        sample={
            "balance":199.8,
            "history":[
                {"trade":{"symbol":"BTCUSDC","side":"SELL"},"net":2.3,"at":100},
                {"trade":{"symbol":"BTCUSDC","side":"SELL"},"net":-2.5,"at":200},
            ],
            "paper_positions":{"BTCUSDC":{"symbol":"BTCUSDC","side":"BUY","qty":0.003,
                "entry":80000,"stop":79000,"tp":81800,"at":300,"paper":True}},
            "last_signals":{},"last_exit":0,"halt":False
        }
        control={"entry_enabled":True,"emergency_stop":False,"leverage":30,
                 "risk_fraction":0.25,"max_margin_fraction":1.0}
        with patch.object(serve.bot,"load",return_value=sample), \
             patch.object(serve,"market_snapshot",return_value={"status":"market_data_received"}), \
             patch.object(serve.quotes,"current",return_value={"symbols":{}}), \
             patch.object(serve,"paper_position_view",return_value={"symbol":"BTCUSDC"}), \
             patch.object(serve,"read_control",return_value=control):
            data=serve.public_snapshot()
        self.assertEqual(data["closedTrades"],2)
        self.assertEqual(data["configuredSymbols"],["BTCUSDC"])
        self.assertEqual(data["symbolStats"]["BTCUSDC"]["closed"],2)
        self.assertTrue(data["symbolStats"]["BTCUSDC"]["open"])
        self.assertEqual(data["lastTrades"][0]["symbol"],"BTCUSDC")
        self.assertEqual(data["positions"][0]["symbol"],"BTCUSDC")
        self.assertAlmostEqual(data["paperMarginByAsset"]["USDC"],8.0)
        self.assertEqual(data["paperMarginByAsset"]["USDT"],0.0)
        self.assertEqual(data["paperUSDCRealizedPnL"],-0.2)

if __name__=="__main__":
    unittest.main()
