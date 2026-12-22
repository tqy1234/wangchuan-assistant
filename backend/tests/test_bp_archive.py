"""Read-only archive, with a synthetic COS namespace."""
from hashlib import sha256
import json
from uuid import uuid4

import pytest

from wangchuan.bp_archive import Archive


class Bucket:
    region = 'ap-shanghai'
    bucket = 'test-12345'

    def __init__(self, *pictures):
        start = '2026-12-18T01:00:00Z'
        identity = dict(collector_id=str(uuid4()), session_id=str(uuid4()),
                        session_started_at=start, schema_version=1)
        self.key = f"bp-sync/v1/manifests/{identity['collector_id']}/{identity['session_id']}.json"
        self.data = {}
        self.reads = []
        frames = []
        for i, body in enumerate(pictures, 1):
            digest = sha256(body).hexdigest()
            self.data[f'bp-sync/v1/images/{digest}.png'] = body
            frames.append(dict(**identity, kind='wangchuan-capture-frame', frame_id=str(uuid4()),
                               sequence=i, captured_at=start, elapsed_ms=i, page_hint='bp',
                               image_sha256=digest))
        self.data[self.key] = json.dumps(dict(**identity, kind='wangchuan-capture-bundle',
                                              session_ended_at=start, frames=frames,
                                              expected_frames=len(frames))).encode()

    def list_keys(self, prefix):
        return (k for k in self.data if k.startswith(prefix))

    def get(self, key, limit):
        self.reads.append(key)
        if key not in self.data:
            raise OSError('unavailable')
        assert len(self.data[key]) <= limit
        return self.data[key]


def test_index_survives_restart_without_reading_images(tmp_path, png):
    remote = Bucket(png, png)
    assert Archive(tmp_path, remote).sync() == [remote.key]
    record = Archive(tmp_path, remote).inspect(remote.key)
    assert remote.reads == [remote.key]
    assert len(record['manifest']['frames']) == 2
    [image] = record['images']
    assert image == dict(sha256=sha256(png).hexdigest(), key=next(iter(remote.data)),
                         size=None, status='pending')
    assert record['receipt'] is None


def test_fetch_expires_and_evicts_without_certifying_clip(tmp_path, png):
    other = png + b'another'
    remote = Bucket(png, other)
    now = [100]
    archive = Archive(tmp_path, remote, capacity=len(other), ttl=10, clock=lambda: now[0])
    [key] = archive.sync()
    assert archive.fetch(key, 1) == png
    assert archive.fetch(key, 1) == png
    assert remote.reads == [key, next(iter(remote.data))]
    assert archive.fetch(key, 2) == other
    assert archive.fetch(key, 1) == png
    assert len(remote.reads) == 4
    now[0] += 10
    remote.data.clear()
    with pytest.raises(OSError):
        archive.fetch(key, 1)
    assert archive.inspect(key)['receipt'] is None


def test_recovery_rechecks_remote_and_invalidates_receipt_on_damage(tmp_path, png):
    remote = Bucket(png, png)
    archive = Archive(tmp_path, remote)
    [key] = archive.sync()
    archive.fetch(key, 1)
    receipt = archive.verify(key)
    assert receipt['manifest_sha256'] == sha256(remote.data[key]).hexdigest()
    assert receipt['source'] == f'{remote.region}/{remote.bucket}/{key}'
    assert receipt['restored_at'] is None
    [image] = Archive(tmp_path, remote).inspect(key)['images']
    assert image['status'] == 'verified' and image['size'] == len(png)
    assert archive.restore_check(key)['restored_at']
    assert remote.reads == [key, image['key']] * 3
    remote.data[image['key']] = b'damaged'
    with pytest.raises(ValueError):
        archive.restore_check(key)
    assert archive.inspect(key)['receipt'] is None
    with pytest.raises(ValueError):
        archive.restore_check(key)


def test_readonly_cli_uses_index_and_sanitizes_errors(tmp_path, png, capsys):
    from wangchuan.bp_archive import main

    remote = Bucket(png)
    args = ['--directory', str(tmp_path)]
    assert main([*args, 'sync'], objects=remote) == 0
    [key] = json.loads(capsys.readouterr().out)
    assert main([*args, 'verify', key], objects=remote) == 0
    assert main([*args, 'restore-check', key], objects=remote) == 0
    capsys.readouterr()
    assert main([*args, 'inspect', key], objects=remote) == 0
    assert json.loads(capsys.readouterr().out)['receipt']['restored_at']
    remote.data.clear()
    assert main([*args, 'verify', key], objects=remote) == 1
    err = capsys.readouterr().err
    assert err and 'unavailable' not in err
