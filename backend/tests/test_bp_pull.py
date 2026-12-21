"""Synthetic private bucket to an isolated Mac service and its real database."""
import hashlib
import json
from uuid import uuid4

from wangchuan.bp_pull import pull_once


class Bucket:
    bucket = 'test-123'
    region = 'ap-shanghai'

    def __init__(self):
        self.objects = {}
        self.downloads = []

    def put_if_absent(self, key, data):
        if key in self.objects:
            assert self.objects[key] == data
            return False
        self.objects[key] = data
        return True

    def list_keys(self, prefix):
        return (key for key in self.objects if key.startswith(prefix))

    def get(self, key, limit):
        self.downloads.append(key)
        data = self.objects[key]
        if len(data) > limit:
            raise ValueError('too large')
        return data

    def publish(self, *images):
        identity = dict(collector_id=str(uuid4()), session_id=str(uuid4()), schema_version=1,
                        session_started_at='2026-12-18T10:00:00Z')
        frames = []
        for sequence, image in enumerate(images, 1):
            digest = hashlib.sha256(image).hexdigest()
            self.objects[f'bp-sync/v1/images/{digest}.png'] = image
            frames.append(dict(**identity, kind='wangchuan-capture-frame', frame_id=str(uuid4()),
                               sequence=sequence, page_hint='bp', image_sha256=digest,
                               elapsed_ms=sequence * 1000, captured_at=f'2026-12-18T10:00:{sequence:02d}Z'))
        manifest = dict(**identity, kind='wangchuan-capture-bundle', frames=frames,
                        expected_frames=len(frames), session_ended_at='2026-12-18T10:01:00Z')
        key = 'bp-sync/v1/manifests/{collector_id}/{session_id}.json'.format(**identity)
        self.objects[key] = json.dumps(manifest).encode()
        return key


def test_recorded_clip_round_trips_through_cloud_to_mac(client, tmp_path, png):
    from wangchuan_collector.bp_cloud import upload_once
    from wangchuan_collector.keyframes import KeyframeRecorder
    from wangchuan_collector.store import Store

    class Device:
        calls = 0

        def screenshot(self, device):
            self.calls += 1
            if self.calls == 1:
                recorder.start_clip()
            if self.calls == 4:
                recorder.stop()
            return png

    bucket = Bucket()
    store = Store(tmp_path / 'collector')
    try:
        recorder = KeyframeRecorder(store, Device())
        recorder.start('synthetic')
        recorder.thread.join(5)
        assert not recorder.active
        clips = recorder.clips
        assert upload_once(clips.directory, bucket, collector_id=clips.collector_id) == 1
        assert len(bucket.objects) == 2
    finally:
        store.close()
    result = pull_once(tmp_path / 'cache', bucket, client.app.state.collector_receiver)
    assert result == dict(imported=1, skipped=0, failed=0)
    [session] = client.get('/api/capture/sessions').json()['items']
    assert session['status'] == 'received'
    assert len(client.get('/api/capture/sessions/' + session['id']).json()['frames']) == 2
    assert client.get('/api/health').json()['counts']['evidence'] == 1


def test_pull_registers_imported_clip_in_research_inbox(client, tmp_path, png):
    from wangchuan_research.workspace import ResearchWorkspace

    bucket = Bucket()
    bucket.publish(png, png)
    research = ResearchWorkspace(tmp_path / 'research')
    try:
        result = pull_once(tmp_path / 'cache', bucket, client.app.state.collector_receiver, research)
        assert result == dict(imported=1, skipped=0, failed=0)
        [entry] = research.list_bp_analysis_entries()
        assert entry['session_id']
        assert entry['frame_count'] == 2
        assert entry['status'] == 'needs_review'
        assert entry['manifest_sha256']
    finally:
        research.close()


def test_duplicate_samples_survive_import_and_restart(client, tmp_path, png):
    bucket = Bucket()
    bucket.publish(png, png)
    receiver = client.app.state.collector_receiver
    cache = tmp_path / 'cache'
    assert pull_once(cache, bucket, receiver) == dict(imported=1, skipped=0, failed=0)
    bucket.downloads.clear()
    assert pull_once(cache, bucket, receiver)['skipped'] == 1
    assert not bucket.downloads
    [session] = client.get('/api/capture/sessions').json()['items']
    assert session['status'] == 'received'
    assert len(client.get('/api/capture/sessions/' + session['id']).json()['frames']) == 2
    assert client.get('/api/health').json()['counts']['evidence'] == 1


def test_bad_image_never_reaches_receiver_and_retry_reuses_verified_image(client, tmp_path, png):
    bucket = Bucket()
    other = png + b'other'
    bucket.publish(png, other)
    first, second, _ = list(bucket.objects)
    bucket.objects[second] = b'truncated'
    cache = tmp_path / 'cache'
    receiver = client.app.state.collector_receiver
    assert pull_once(cache, bucket, receiver)['failed'] == 1
    assert not client.get('/api/capture/sessions').json()['items']
    bucket.objects[second] = other
    assert pull_once(cache, bucket, receiver)['imported'] == 1
    assert bucket.downloads.count(first) == 1
    assert bucket.downloads.count(second) == 2
    bucket.bucket = 'another-456'
    (cache / 'images' / first.split('/')[-1]).write_bytes(b'corrupt cache')
    assert pull_once(cache, bucket, receiver)['imported'] == 1
    assert bucket.downloads.count(first) == 2
    assert bucket.downloads.count(second) == 2
    assert len(client.get('/api/capture/sessions').json()['items']) == 1


def test_invalid_keys_identity_or_page_do_not_block_valid_clip(client, tmp_path, png):
    bucket = Bucket()
    key = bucket.publish(png)
    bucket.objects[key.replace('manifests/', 'manifests/../')] = bucket.objects.pop(key)
    key = bucket.publish(png)
    bucket.objects[key.rsplit('/', 1)[0] + f'/{uuid4()}.json'] = bucket.objects.pop(key)
    key = bucket.publish(png)
    bucket.objects[key] = bucket.objects[key].replace(b'"bp"', b'"result"')
    bucket.publish()
    bucket.publish(png)
    result = pull_once(tmp_path, bucket, client.app.state.collector_receiver)
    assert result == dict(imported=1, skipped=0, failed=4)
    assert not any('..' in key for key in bucket.downloads)
    assert len(client.get('/api/capture/sessions').json()['items']) == 1


def test_partial_ack_is_retried_idempotently(client, tmp_path, png):
    receiver = client.app.state.collector_receiver

    class IncompleteReply:
        def import_bundle(self, path):
            return {**receiver.import_bundle(path), 'imported_frames': 1}

    bucket = Bucket()
    bucket.publish(png, png)
    assert pull_once(tmp_path, bucket, IncompleteReply())['failed'] == 1
    assert pull_once(tmp_path, bucket, receiver)['imported'] == 1
    assert len(client.get('/api/capture/sessions').json()['items']) == 1


def test_local_transport_streams_authenticated_zip_to_running_service(client, tmp_path, png, monkeypatch):
    from wangchuan import bp_pull

    class InProcessHTTP:
        def __init__(self, host, port, timeout):
            assert (host, port) == ('127.0.0.1', 8765)

        def request(self, method, url, body=None, headers=None):
            if body is not None:
                assert not isinstance(body, bytes)
                body = b''.join(body)
                assert int(headers['Content-Length']) == len(body)
            self.response = client.request(method, url, content=body, headers=headers or {})

        def getresponse(self):
            self.status = self.response.status_code
            return self

        def read(self, limit):
            return self.response.content[:limit]

        def close(self):
            pass

    monkeypatch.setattr(bp_pull, 'HTTPConnection', InProcessHTTP)
    bucket = Bucket()
    bucket.publish(png)
    assert pull_once(tmp_path, bucket, bp_pull.LocalReceiver())['imported'] == 1
    assert client.get('/api/health').json()['counts']['evidence'] == 1


def test_cli_retries_without_logging_cloud_secrets(monkeypatch, tmp_path, capsys):
    import sys
    import time
    from types import SimpleNamespace

    from wangchuan import bp_pull

    class OfflineBucket(Bucket):
        @classmethod
        def from_env(cls):
            return cls()

        def list_keys(self, prefix):
            raise OSError('private credential')

    monkeypatch.setenv('WANGCHUAN_DATA_DIR', str(tmp_path))
    monkeypatch.setitem(sys.modules, 'wangchuan_collector.bp_cloud', SimpleNamespace(CosObjects=OfflineBucket))
    assert bp_pull.main(['--once']) == 1
    delays = []

    def interrupt(delay):
        delays.append(delay)
        if len(delays) == 2:
            raise KeyboardInterrupt

    monkeypatch.setattr(time, 'sleep', interrupt)
    assert bp_pull.main(['--watch']) == 0
    assert 0 < delays[0] < delays[1]
    assert 'private credential' not in str(capsys.readouterr())


def test_role_bundle_requires_matching_receipt_and_preserves_original_owner(client, tmp_path, png):
    bucket = Bucket()
    key = bucket.publish(png)
    manifest = json.loads(bucket.objects[key])
    owner = str(uuid4())
    manifest['role_id'] = owner
    bucket.objects[key] = json.dumps(manifest).encode()
    receiver = client.app.state.collector_receiver

    class WrongRole:
        def import_bundle(self, path):
            return {**receiver.import_bundle(path), 'role_id': str(uuid4())}

    assert pull_once(tmp_path, bucket, WrongRole())['failed'] == 1
    assert pull_once(tmp_path, bucket, receiver)['imported'] == 1
    [session] = client.get('/api/capture/sessions').json()['items']
    assert session['role_id'] == owner
    manifest['role_id'] = str(uuid4())
    bucket.objects[key] = json.dumps(manifest).encode()
    assert pull_once(tmp_path / 'other', bucket, receiver)['failed'] == 1


def test_role_receipt_reaches_research_queue(client, tmp_path, png):
    from wangchuan_research.workspace import ResearchWorkspace

    bucket = Bucket()
    key = bucket.publish(png)
    owner = str(uuid4())
    bucket.objects[key] = json.dumps({**json.loads(bucket.objects[key]), 'role_id': owner}).encode()
    research = ResearchWorkspace(tmp_path / 'research')
    try:
        assert pull_once(tmp_path, bucket, client.app.state.collector_receiver, research)['imported'] == 1
        [clip] = research.list_bp_analysis_entries()
        assert clip['role_id'] == owner
    finally:
        research.close()


def test_keyframe_queue_and_offline_reimport_use_recorded_role(client, tmp_path, png):
    from wangchuan_collector.store import Store

    store = Store(tmp_path / 'queue')
    receiver = client.app.state.collector_receiver
    try:
        first = store.register_role('甲')
        second = store.register_role('乙')
        store.select_role(first['role_id'])
        sid = store.start_session('2026-12-21T01:00:00Z')
        store.save_frame(sid, png, '2026-12-21T01:00:01Z', 1000)
        store.end_session(sid, '2026-12-21T01:00:02Z')
        store.select_role(second['role_id'])
        metadata, path = store.pending_frame()
        assert metadata['role_id'] == first['role_id']
        code = receiver.create_pairing()['code']
        token = receiver.pair(code, store.collector_id, 'synthetic')['token']
        store.ack_frame(metadata, receiver.receive(token, metadata, path.read_bytes()))
        finish = store.pending_finish()
        assert finish['role_id'] == first['role_id']
        store.ack_finish(finish, receiver.finish(token, finish))
        bundle = tmp_path / 'offline.zip'
        store.export(sid, bundle)
        assert receiver.import_bundle(bundle)['role_id'] == first['role_id']
        [session] = client.get('/api/capture/sessions').json()['items']
        assert session['role_id'] == first['role_id']
    finally:
        store.close()


def test_receipt_can_restore_missing_role_queue_after_restart_without_redownload(client, tmp_path, png):
    from wangchuan_research.workspace import ResearchWorkspace

    bucket = Bucket()
    key = bucket.publish(png)
    owner = str(uuid4())
    bucket.objects[key] = json.dumps({**json.loads(bucket.objects[key]), 'role_id': owner}).encode()
    receiver = client.app.state.collector_receiver
    cache = tmp_path / 'cache'
    assert pull_once(cache, bucket, receiver)['imported'] == 1
    bucket.downloads.clear()
    research = ResearchWorkspace(tmp_path / 'research')
    try:
        assert pull_once(cache, bucket, receiver, research)['skipped'] == 1
        assert not bucket.downloads
        [entry] = research.list_bp_analysis_entries()
        assert entry['role_id'] == owner
    finally:
        research.close()


def test_deferred_receipt_keeps_original_bp_times_and_repeated_frame_mapping(client, tmp_path, png):
    from wangchuan_research.workspace import ResearchWorkspace
    bucket = Bucket()
    bucket.publish(png, png)
    receiver = client.app.state.collector_receiver
    assert pull_once(tmp_path, bucket, receiver)['imported'] == 1
    ws = ResearchWorkspace(tmp_path / 'research')
    try:
        bucket.downloads.clear()
        assert pull_once(tmp_path, bucket, receiver, ws)['skipped'] == 1
        assert bucket.downloads == []
        report = ws.weekly_report('2026-12-14', None)
        assert report['counts']['received'] == 1
        assert [r['sequence'] for r in report['clips'][0]['evidence']] == [1, 2]
    finally:
        ws.close()
