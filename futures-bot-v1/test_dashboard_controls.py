"""Verify paper control buttons are driven by the paper entry switch."""
import unittest
from dashboard import PAGE


class PaperControlButtonTests(unittest.TestCase):
    def test_buttons_have_clear_simulation_actions(self):
        self.assertIn('act(\'pause\')">关闭模拟交易</button>', PAGE)
        self.assertIn('act(\'resume\')">开启模拟交易</button>', PAGE)

    def test_enabled_paper_entry_keeps_close_button_clickable(self):
        self.assertIn('el("pause").disabled=working||!controlReady||!c.entry_enabled||c.emergency_stop;', PAGE)
        self.assertIn('el("resume").disabled=working||!controlReady||c.entry_enabled||c.emergency_stop;', PAGE)

    def test_stop_button_tracks_control_state_and_latched_stop(self):
        self.assertIn('el("stop").disabled=working||!controlReady||c.emergency_stop;', PAGE)


if __name__ == "__main__":
    unittest.main()
