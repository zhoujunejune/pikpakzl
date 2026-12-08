"""Single-symbol BTCUSDC paper portfolio regression tests."""
import unittest
from unittest.mock import patch
from types import SimpleNamespace
import bot
from paper_portfolio import migrate_paper_state, positions_for_display

CONTROL={"entry_enabled":True,"emergency_stop":False,"leverage":30,
         "risk_fraction":0.25,"max_margin_fraction":1.0}

class SingleSymbolPaperTests(unittest.TestCase):
    def test_only_btcusdc_is_configured(self):
        self.assertEqual(bot.SYMBOLS,["BTCUSDC"])

    def test_legacy_btcusdc_paper_position_is_preserved(self):
        state={"balance":50.0,"history":[{"trade":{"symbol":"BTCUSDC"},"net":1.2}],
               "trade":{"symbol":"BTCUSDC","side":"BUY","qty":0.001,
                        "entry":100000.,"stop":99000.,"tp":101000.,
                        "at":123456,"paper":True},
               "last_signal":"BTCUSDC-555","halt":False,"pending":None}
        migrate_paper_state(state,lambda s:None)
        self.assertIn("BTCUSDC",positions_for_display(state))
        self.assertEqual(state["balance"],50.0)
        self.assertEqual(len(state["history"]),1)
        self.assertEqual(state["paper_positions"]["BTCUSDC"]["at"],123456)

    def test_ten_consecutive_daily_stop_losses_halt_paper_entries(self):
        state={"balance":50.0,"history":[],"paper_positions":{},
               "last_signals":{},"daily_stop_losses":10,"day":bot.dt.datetime.now(bot.ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d"),"halt":False}
        with patch.object(bot,"read_control",return_value=CONTROL), \
             patch.object(bot,"KILL_FILE",SimpleNamespace(exists=lambda:False)), \
             patch.object(bot,"reconcile") as reconcile, \
             patch.object(bot,"save"):
            bot.tick(SimpleNamespace(),state)
        self.assertTrue(state["halt"])
        self.assertEqual(state["halt_reason"],"daily_ten_consecutive_losses")
        reconcile.assert_called_once()

if __name__=="__main__":
    unittest.main()
