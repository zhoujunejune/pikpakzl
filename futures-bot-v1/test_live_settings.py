import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import live_settings

class LiveSettingsTests(unittest.TestCase):
    def test_missing_setting_is_unconfigured(self):
        with tempfile.TemporaryDirectory() as d, patch.object(live_settings,"PATH",Path(d)/"sizing.json"):
            self.assertEqual(live_settings.read(),{"margin_usdc":None})

    def test_save_and_read_amount(self):
        with tempfile.TemporaryDirectory() as d, patch.object(live_settings,"PATH",Path(d)/"sizing.json"):
            saved=live_settings.save_margin({"margin_usdc":25.5})
            self.assertEqual(saved,{"margin_usdc":25.5})
            self.assertEqual(live_settings.read(),saved)

    def test_invalid_amount_rejected(self):
        for amount in (0,-1,float("nan"),float("inf"),True,"10"):
            with self.subTest(amount=amount), self.assertRaises(ValueError):
                live_settings.validate({"margin_usdc":amount})

    def test_unknown_parameter_rejected(self):
        with self.assertRaises(ValueError):
            live_settings.save_margin({"margin_usdc":10,"leverage":100})

if __name__=="__main__":
    unittest.main()
