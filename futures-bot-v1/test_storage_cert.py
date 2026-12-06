import pathlib
import tempfile
import unittest

from storage_cert import certify, filesystem_for
from preflight import recovery_self_test

class DurableStorageTests(unittest.TestCase):
    def test_certifies_atomic_write_and_fsync_on_persistent_filesystem(self):
        with tempfile.TemporaryDirectory() as d:
            mount=pathlib.Path(d)/"mountinfo"
            mount.write_text("36 25 0:32 / / rw,relatime - ext4 /dev/sda1 rw\n")
            result=certify(d,str(mount))
            self.assertTrue(result["ok"])
            self.assertEqual(result["filesystem"],"ext4")
            self.assertEqual([p.name for p in pathlib.Path(d).iterdir()],["mountinfo"])

    def test_rejects_tmpfs_for_live_state(self):
        with tempfile.TemporaryDirectory() as d:
            mount=pathlib.Path(d)/"mountinfo"
            mount.write_text(f"36 25 0:32 / {d} rw,relatime - tmpfs tmpfs rw\n")
            with self.assertRaises(RuntimeError):
                certify(d,str(mount))

    def test_hedge_recovery_self_test_passes(self):
        result=recovery_self_test()
        self.assertTrue(result["validHedgeRecovery"])
        self.assertTrue(result["mismatchRejected"])

if __name__=="__main__":
    unittest.main()
