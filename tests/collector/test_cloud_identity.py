"""P0 U1/U2 local identity and durable cloud-consent regressions."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'backend/src'))
from wangchuan_collector.store import Store
from wangchuan_collector.bp_cloud import CloudSync


class IdentityTests(unittest.TestCase):
    def test_registration_is_stable_and_secret_free_across_restart(self):
        with TemporaryDirectory() as directory:
            path = Path(directory)
            store = Store(path)
            collector_id = store.collector_id
            profile = store.register_identity("小王", "MuMu-主机")
            self.assertEqual(profile["collector_id"], collector_id)
            self.assertEqual(profile["device_id"], collector_id)
            self.assertTrue(profile["registered"])
            self.assertEqual(store.register_identity("小王", "MuMu-主机"), profile)
            with self.assertRaises(ValueError):
                store.register_identity("bad/name", "device")
            store.close()
            reopened = Store(path)
            self.assertEqual(reopened.identity(), profile)
            self.assertEqual(reopened.collector_id, collector_id)
            self.assertNotIn("secret", (path / "identity.json").read_text())
            reopened.close()

    def test_cloud_consent_is_durable_but_credentials_are_not_stored(self):
        with TemporaryDirectory() as directory:
            path = Path(directory)
            store = Store(path)
            store.register_identity("小王", "MuMu")
            self.assertFalse(store.cloud_sync_enabled())
            store.set_cloud_sync(True, region="ap-shanghai", bucket="sample-1234567890",
                                 credential_fingerprint="sha256:deadbeef")
            state = store.cloud_sync_state()
            self.assertTrue(state["enabled"])
            self.assertEqual(state["bucket"], "sample-1234567890")
            self.assertEqual(state["credential_fingerprint"], "sha256:deadbeef")
            store.close()
            reopened = Store(path)
            self.assertTrue(reopened.cloud_sync_enabled())
            self.assertNotIn("SECRET", (path / "identity.json").read_text())
            self.assertNotIn("key", (path / "identity.json").read_text().lower())
            reopened.close()

    def test_cloud_worker_requires_registration_and_consent(self):
        with TemporaryDirectory() as directory:
            store = Store(Path(directory))
            sync = CloudSync(Path(directory) / "bp-clips", store=store)
            sync.start()
            import time
            deadline = time.monotonic() + 2
            while "登记" not in sync.status() and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertIn("登记", sync.status())
            sync.stop()
            sync.join(2)
            store.register_identity("小王", "MuMu")
            sync.start()
            deadline = time.monotonic() + 2
            while "同意" not in sync.status() and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertIn("同意", sync.status())
            sync.stop()
            sync.join(2)
            store.close()

    def test_cloud_worker_restores_after_restart_when_enabled(self):
        with TemporaryDirectory() as directory:
            path = Path(directory)
            store = Store(path)
            store.register_identity("小王", "MuMu")
            store.set_cloud_sync(True, region="ap-shanghai", bucket="sample-1234567890",
                                 credential_fingerprint="sha256:deadbeef")
            sync = CloudSync(path / "bp-clips", store=store)
            with patch("wangchuan_collector.bp_cloud.CosObjects.from_env", side_effect=ValueError):
                sync.start()
                sync.join(2)
            self.assertIn("凭据", sync.status())
            self.assertTrue(store.cloud_sync_enabled())
            sync.stop()
            store.close()


if __name__ == "__main__":
    unittest.main()
