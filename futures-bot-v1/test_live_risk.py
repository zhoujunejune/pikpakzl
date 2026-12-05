import unittest

from live_engine import settled_net_from_fills, apply_closed_trade_result


class LiveRiskGuardTests(unittest.TestCase):
    def test_net_pnl_subtracts_usdc_commissions(self):
        fills = [
            {"realizedPnl": "0", "commission": "0.08", "commissionAsset": "USDC"},
            {"realizedPnl": "1.20", "commission": "0.09", "commissionAsset": "USDC"},
        ]
        self.assertAlmostEqual(settled_net_from_fills(fills), 1.03)

    def test_unknown_fee_asset_fails_closed(self):
        fills = [{"realizedPnl": "1", "commission": "0.01", "commissionAsset": "BNB"}]
        with self.assertRaises(RuntimeError):
            settled_net_from_fills(fills)

    def test_incomplete_fill_history_fails_closed(self):
        with self.assertRaises(RuntimeError):
            settled_net_from_fills([])

    def test_two_consecutive_losses_stop_new_entries(self):
        state = {"history": [], "consecutive_losses": 0}
        trade = {"symbol": "BTCUSDC", "side": "BUY", "entry": 90000}
        apply_closed_trade_result(state, trade, -0.5)
        self.assertEqual(state["consecutive_losses"], 1)
        self.assertIsNone(state.get("daily_stop_reason"))
        apply_closed_trade_result(state, trade, -0.2)
        self.assertEqual(state["consecutive_losses"], 2)
        self.assertEqual(state["daily_stop_reason"], "two_consecutive_losses")

    def test_non_loss_resets_consecutive_loss_streak(self):
        state = {"history": [], "consecutive_losses": 1}
        trade = {"symbol": "BTCUSDC", "side": "SELL", "entry": 90000}
        apply_closed_trade_result(state, trade, 0.01)
        self.assertEqual(state["consecutive_losses"], 0)
        self.assertIsNone(state.get("daily_stop_reason"))


if __name__ == "__main__":
    unittest.main()
