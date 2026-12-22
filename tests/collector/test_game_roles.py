"""Role registration, immutable capture ownership and opt-in upload."""
from pathlib import Path
import json
import sys
from tempfile import TemporaryDirectory
import unittest
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'backend/src'))
from wangchuan_collector.store import Store

NOW = '2026-12-21T01:00:00+00:00'


class GameRoles(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'collector'
        self.store = Store(self.path)
        self.addCleanup(lambda: self.store.close())

    def test_same_nickname_selection_locks_and_restart_requires_confirmation(self):
        a = self.store.register_role('云', '东')
        b = self.store.register_role('云', '西', cloud_enabled=True)
        self.assertEqual(UUID(a['role_id']).version, 4)
        self.assertNotEqual(a['role_id'], b['role_id'])
        self.assertFalse(a['cloud_enabled'])
        self.assertTrue(b['cloud_enabled'])
        self.store.select_role(b['role_id'])
        sid = self.store.start_session(NOW)
        with self.assertRaises(RuntimeError):
            self.store.select_role(a['role_id'])
        self.store.end_session(sid, NOW)
        self.store.select_role(a['role_id'])
        self.store.close()
        self.store = Store(self.path)
        self.assertIsNone(self.store.current_role())
        self.assertEqual(self.store.last_role()['role_id'], a['role_id'])
        self.assertEqual(self.store.sessions()[0]['role_id'], b['role_id'])
        self.assertEqual(self.store.replay_snapshots()[0][0]['role_id'], b['role_id'])
        with self.assertRaises(RuntimeError):
            self.store.start_session(NOW)

    def test_local_trial_stays_offline_across_restarts_with_other_roles_authorized(self):
        previous = self.store.register_role('本机试用', cloud_enabled=True)
        self.store.select_role(previous['role_id'])
        trial = self.store.select_local_trial()
        self.assertNotEqual(trial['role_id'], previous['role_id'])
        sid = self.store.start_session(NOW)
        self.store.save_frame(sid, b'local', NOW, 0)
        self.store.end_session(sid, NOW)
        empty = self.store.start_session(NOW)
        self.store.end_session(empty, NOW)
        clips = self.clips()
        cid = clips.start()
        clips.append(cid, b'\x89PNG\r\n\x1a\n', NOW, 0)
        clips.stop()
        self.store.close()
        self.store = Store(self.path)
        self.assertEqual(self.store.select_local_trial()['role_id'], trial['role_id'])
        self.assertEqual(self.store.last_role()['role_id'], previous['role_id'])
        self.assertTrue(self.store.last_role()['cloud_enabled'])
        self.assertEqual(self.store.sessions()[-1]['role_id'], trial['role_id'])
        self.assertEqual(self.clips().sessions()[0]['role_id'], trial['role_id'])
        with self.assertRaises(ValueError):
            self.store.set_role_cloud(trial['role_id'], True)
        self.assertEqual(self.store.pending_count(), 0)
        self.assertIsNone(self.store.pending_frame())
        self.assertIsNone(self.store.pending_finish())
        self.store.select_role(previous['role_id'])
        online = self.store.start_session(NOW)
        self.store.save_frame(online, b'normal', NOW, 0)
        self.assertEqual(self.store.pending_frame()[0]['session_id'], online)

    def test_local_storage_reports_footprint_and_free_space_without_queueing_trial_images(self):
        self.store.select_local_trial()
        sid = self.store.start_session(NOW)
        self.store.save_frame(sid, b'local', NOW, 0)
        (self.path / 'extra.dat').write_bytes(bytes(4096))
        usage = self.store.storage_usage(1024)
        self.assertEqual(usage['pending'], 0)
        self.assertEqual(usage['local'], 5)
        self.assertEqual(usage['staged'], 0)
        self.assertGreaterEqual(usage['total'], usage['database'] + 4101)
        self.assertGreater(usage['free'], 0)

    def clips(self):
        from wangchuan_collector.bp_clips import BPClips
        return BPClips(self.store, lambda: 0, lambda: NOW, 1024**2)

    def test_role_is_sealed_without_profile_and_restored_after_crash(self):
        a = self.store.register_role('云隐', '东风')
        b = self.store.register_role('另一位')
        self.store.select_role(a['role_id'])
        clips = self.clips()
        sid = clips.start()
        with self.assertRaises(RuntimeError):
            self.store.select_role(b['role_id'])
        clips.append(sid, b'\x89PNG\r\n\x1a\n', NOW, 0)
        self.store.close()
        self.store = Store(self.path)
        self.store.select_role(b['role_id'])
        recovered = self.clips()
        self.assertEqual(recovered.sessions()[0]['role_id'], a['role_id'])
        manifest = json.loads((recovered.directory / sid / 'manifest.json').read_bytes())
        self.assertEqual(manifest['role_id'], a['role_id'])
        for private in ('云隐', '东风', '另一位'):
            self.assertNotIn(private, json.dumps(manifest, ensure_ascii=False))

    def test_offline_retries_keep_owner_and_never_expand_consent(self):
        from wangchuan_collector.bp_cloud import CloudSync, upload_once
        from unittest.mock import patch
        from types import SimpleNamespace

        uploaded = {}
        remote = SimpleNamespace(bucket='sample-12345', region='ap-shanghai', _id='example',
                                 _secret='example-key', _token='', put_if_absent=uploaded.setdefault)
        self.store.register_identity('本机', 'MuMu')
        a = self.store.register_role('甲')
        b = self.store.register_role('乙')
        clips = self.clips()

        def record():
            sid = clips.start()
            clips.append(sid, b'\x89PNG\r\n\x1a\n' + sid.encode(), NOW, 0)
            clips.stop()
            return sid

        with patch('wangchuan_collector.bp_cloud.CosObjects.from_env', return_value=remote):
            self.store.select_role(a['role_id'])
            sync = CloudSync(clips.directory, store=self.store)
            sync.enable()
            good = record()
            with patch('wangchuan_collector.bp_cloud.CosObjects.from_env', side_effect=ValueError):
                record()
            old_secret = remote._secret
            remote._secret = 'wrong'
            record()
            remote._secret = old_secret
            self.store.select_role(b['role_id'])
            record()
            self.store.close()
            self.store = Store(self.path)
            self.assertTrue(self.store.cloud_sync_enabled())
            self.assertEqual(upload_once(clips.directory, remote, store=self.store), 1)
            self.assertEqual(len(uploaded), 2)
            [manifest] = [json.loads(data) for key, data in uploaded.items() if key.endswith('.json')]
            self.assertEqual((manifest['session_id'], manifest['role_id']), (good, a['role_id']))
            self.store.select_role(b['role_id'])
            sync = CloudSync(clips.directory, store=self.store)
            sync.enable()
            self.assertEqual(upload_once(clips.directory, remote, store=self.store), 0)
            clips = self.clips()
            record()
            remote._secret = 'rotated'
            self.assertFalse(sync.credentials_match())
            with self.assertRaises(ValueError):
                upload_once(clips.directory, remote, store=self.store)
            sync.enable()
            self.assertFalse(self.store.list_roles()[0]['cloud_enabled'])
            self.assertEqual(upload_once(clips.directory, remote, store=self.store), 0)
            record()
            self.assertEqual(upload_once(clips.directory, remote, store=self.store), 1)
            self.store.set_role_cloud(b['role_id'], False)
            self.assertFalse(self.store.cloud_sync_enabled())

    def test_legacy_claim_is_reversible_and_never_rewrites_source(self):
        sid = self.store.start_session(NOW)
        self.store.end_session(sid, NOW)
        clips = self.clips()
        cid = clips.start()
        clips.append(cid, b'\x89PNG\r\n\x1a\n', NOW, 0)
        clips.stop()
        source = clips.directory / cid / 'manifest.json'
        original = source.read_bytes()
        role = self.store.register_role('青')
        self.store.select_role(role['role_id'])
        self.assertIsNone(self.store.sessions()[0]['role_id'])
        self.assertIsNone(clips.sessions()[0]['role_id'])
        self.store.claim_records([sid, cid], role['role_id'])
        self.assertEqual(self.store.replay_snapshots()[0][0]['role_id'], role['role_id'])
        self.assertTrue(self.store.sessions()[0]['role_claimed'])
        self.assertEqual(clips.sessions()[0]['role_id'], role['role_id'])
        self.store.claim_records([sid, cid], None)
        self.assertIsNone(clips.sessions()[0]['role_id'])
        self.assertIsNone(self.store.sessions()[0]['role_id'])
        self.assertEqual(source.read_bytes(), original)
        new = self.store.start_session(NOW)
        self.store.end_session(new, NOW)
        with self.assertRaises(ValueError):
            self.store.claim_records([sid, new], role['role_id'])
        self.assertIsNone(self.store.sessions()[-1]['role_id'])

    def test_replay_refreshes_when_legacy_role_is_corrected(self):
        from wangchuan_collector.local_replay import LocalReplay
        from wangchuan_collector.replay_store import ReplayStore

        reports = ReplayStore(self.path / 'reports.sqlite3')
        self.addCleanup(reports.close)
        replay = LocalReplay(self.store, reports, self.path)
        sid = self.store.start_session(NOW)
        self.store.save_frame(sid, b'frame', NOW, 0, page_hint='bp')
        self.store.end_session(sid, NOW)
        replay.rebuild()
        old = replay.report(sid)
        role = self.store.register_role('甲')
        self.store.claim_records([sid], role['role_id'])
        replay.rebuild()
        claimed = replay.report(sid)
        self.assertEqual(claimed['role_id'], role['role_id'])
        self.assertEqual(claimed['records'][0]['role_id'], role['role_id'])
        self.assertNotEqual(old['content_sha256'], claimed['content_sha256'])
        self.store.claim_records([sid], None)
        replay.rebuild()
        self.assertIsNone(replay.report(sid).get('role_id'))


if __name__ == '__main__':
    unittest.main()
