import unittest
from symbol_config import ALLOWED_SYMBOLS, DEFAULT_SYMBOLS, margin_asset

class SymbolConfigTests(unittest.TestCase):
    def test_only_btcusdc_is_supported(self):
        self.assertEqual(set(DEFAULT_SYMBOLS.split(",")),set(ALLOWED_SYMBOLS))
        self.assertEqual(margin_asset("BTCUSDC"),"USDC")
        
        with self.assertRaises(ValueError):
            margin_asset("BTCUSD_PERP")

if __name__=="__main__":
    unittest.main()
