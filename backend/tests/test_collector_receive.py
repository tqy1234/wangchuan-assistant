import hashlib
import io
import json
import re
import stat
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import delete, select

from wangchuan.annotation_types import WorkflowProblem
from wangchuan.capture_models import CaptureFrame, CaptureGroup, CaptureSession
from wangchuan.collector_api import create_collector_router, create_receiver_app
from wangchuan.collector_models import CollectorDevice, CollectorFrame, CollectorPairing
from wangchuan.collector_receive import MAX_PENDING_PAIRINGS, PAIRING_MAX_FAILURES, PAIRING_BLOCK_SECONDS, CollectorReceiver
from wangchuan.database import Database
from wangchuan.models import Evidence

START = '2026-11-28T10:00:00+00:00'
END = '2026-11-28T11:00:00+00:00'


def png(seed=1):
    output = io.BytesIO()
    Image.new('RGB', (32, 18), (seed, 50, 70)).save(output, format='PNG')
    return output.getvalue()


@pytest.fixture
def receiver(settings):
    settings.prepare_directories()
    db = Database(settings.database_path)
    db.migrate()  # settings is always under pytest's temporary directory.
    service = CollectorReceiver(db, settings)
    try:
        yield service
    finally:
        db.close()


def paired(receiver):
    cid = str(uuid4())
    pairing = receiver.create_pairing()
    result = receiver.pair(pairing['code'], cid, 'Windows MuMu')
    return cid, result['token']


def metadata(cid, sid=None, sequence=1, raw=None, **updates):
    raw = png() if raw is None else raw
    result = dict(kind='wangchuan-capture-frame', schema_version=1, collector_id=cid,
                  session_id=sid or str(uuid4()), frame_id=str(uuid4()), sequence=sequence,
                  session_started_at=START, captured_at=f'2026-11-28T10:00:{sequence:02d}+00:00',
                  elapsed_ms=sequence * 1000, image_sha256=hashlib.sha256(raw).hexdigest(), page_hint='unknown')
    result.update(updates)
    return result


def finish_body(meta, count=1, **updates):
    return dict(collector_id=meta['collector_id'], session_id=meta['session_id'],
                expected_frames=count, ended_at=END, **updates)


def problem(status, call):
    with pytest.raises(WorkflowProblem) as error:
        call()
    assert error.value.status == status
    return str(error.value)


def rows(receiver, model):
    with receiver.db.read() as session:
        return session.scalars(select(model)).all()


def bundle(path, frames, raws, **updates):
    first = frames[0]
    manifest = dict(kind='wangchuan-capture-bundle', schema_version=1,
                    collector_id=first['collector_id'], session_id=first['session_id'],
                    session_started_at=START, session_ended_at=END,
                    frames=frames, expected_frames=len(frames))
    manifest.update(updates)
    with zipfile.ZipFile(path, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('manifest.json', json.dumps(manifest))
        for digest, raw in raws.items():
            archive.writestr(f'images/{digest}.png', raw)
    return path


def test_pairing_once_expiry_rotation_and_revocation(receiver):
    pairing = receiver.create_pairing('设备')
    assert re.fullmatch(r'\d{6}', pairing['code'])  # Six digits, not a URL-safe token.
    assert 0 < (datetime.fromisoformat(pairing['expires_at']) - datetime.now(timezone.utc)).total_seconds() <= 5 * 60
    cid = str(uuid4())
    result = receiver.pair(pairing['code'], cid, '设备')
    token = result['token']
    assert result['collector_id'] == cid
    problem(403, lambda: receiver.pair(pairing['code'], str(uuid4()), '设备'))
    with receiver.db.read() as session:
        device = session.get(CollectorDevice, cid)
        assert device.token_hash == hashlib.sha256(token.encode()).hexdigest()
        assert token not in json.dumps(receiver.list_devices())
        assert 'token_hash' not in receiver.list_devices()[0]
    expired = receiver.create_pairing()
    with receiver.db.write() as session:
        row = session.get(CollectorPairing, hashlib.sha256(expired['code'].encode()).hexdigest())
        row.expires_at = '2000-01-01T00:00:00+00:00'
    problem(403, lambda: receiver.pair(expired['code'], cid, '设备'))
    fresh = receiver.create_pairing()
    token2 = receiver.pair(fresh['code'], cid, '设备2')['token']
    problem(401, lambda: receiver.receive(token, metadata(cid), png()))
    receiver.revoke(cid)
    problem(401, lambda: receiver.receive(token2, metadata(cid), png()))
    assert receiver.revoke(cid)['status'] == 'revoked'


def test_pairing_guessing_is_throttled_per_source(receiver, monkeypatch):
    tick = [1000.0]
    monkeypatch.setattr('wangchuan.collector_receive.time', SimpleNamespace(monotonic=lambda: tick[0]))
    cid = str(uuid4())
    for _ in range(PAIRING_MAX_FAILURES):  # Wrong codes from one LAN host: plain failures.
        problem(403, lambda: receiver.pair('000000', cid, '设备', source='192.168.1.50'))
    problem(429, lambda: receiver.pair('000000', cid, '设备', source='192.168.1.50'))  # Locked from here on.
    right = receiver.create_pairing()
    problem(429, lambda: receiver.pair(right['code'], cid, '设备', source='192.168.1.50'))  # Even a valid code.
    receiver.pair(right['code'], str(uuid4()), '别的机器', source='192.168.1.51')  # Other sources unaffected.
    again = receiver.create_pairing()
    tick[0] += PAIRING_BLOCK_SECONDS + 1  # Expiry resets the failures without editing internal state.
    wrong = '000000' if again['code'] != '000000' else '111111'
    problem(403, lambda: receiver.pair(wrong, cid, '设备', source='192.168.1.50'))
    receiver.pair(again['code'], cid, '设备', source='192.168.1.50')
    assert '192.168.1.50' not in receiver._pairing_failures  # Success clears the counter.


def test_pairing_leading_zero_and_collision_retry(receiver, monkeypatch):
    values = iter((42, 42, 314))
    monkeypatch.setattr('wangchuan.collector_receive.secrets.randbelow', lambda limit: next(values))
    first = receiver.create_pairing()
    second = receiver.create_pairing()
    assert first['code'] == '000042' and second['code'] == '000314'
    receiver.pair(first['code'], str(uuid4()), 'first')
    receiver.pair(second['code'], str(uuid4()), 'second')


def test_parallel_wrong_codes_cannot_bypass_attempt_limit(receiver):
    def attempt(_):
        try:
            receiver.pair('000000', str(uuid4()), '设备', source='192.168.1.55')
        except WorkflowProblem as exc:
            return exc.status
        return 200
    with ThreadPoolExecutor(max_workers=8) as pool:
        statuses = list(pool.map(attempt, range(16)))
    assert statuses.count(403) == PAIRING_MAX_FAILURES
    assert statuses.count(429) == 16 - PAIRING_MAX_FAILURES


def test_pending_pairings_are_capped(receiver):
    for _ in range(MAX_PENDING_PAIRINGS):
        assert re.fullmatch(r'\d{6}', receiver.create_pairing()['code'])
    problem(429, receiver.create_pairing)
    with receiver.db.write() as session:
        session.execute(delete(CollectorPairing).where(CollectorPairing.name == '采集器'))
    assert re.fullmatch(r'\d{6}', receiver.create_pairing()['code'])  # Room again once codes are gone.


def test_strict_wire_metadata_and_device_identity(receiver):
    cid, token = paired(receiver)
    good = metadata(cid)
    for patch in ({'sequence': True}, {'sequence': 0}, {'elapsed_ms': -1}, {'sequence': '1'},
                  {'schema_version': True}, {'schema_version': 2}, {'session_id': '../../escape'},
                  {'captured_at': '2026-11-28T10:00:01'}, {'captured_at': 123},
                  {'page_hint': 'confirmed'}, {'character_id': 'untrusted'}, {'elapsed_ms': 2**64}):
        problem(422, lambda patch=patch: receiver.receive(token, {**good, **patch}, png()))
    other = {**good, 'collector_id': str(uuid4())}
    problem(401, lambda: receiver.receive(token, other, png()))
    assert rows(receiver, CaptureSession) == []


def test_png_hash_limits_and_no_false_durable_ack(receiver, monkeypatch):
    cid, token = paired(receiver)
    raw = png()
    meta = metadata(cid)
    problem(422, lambda: receiver.receive(token, {**meta, 'image_sha256': '0' * 64}, raw))
    garbage = b'not a PNG'
    problem(422, lambda: receiver.receive(token, metadata(cid, raw=garbage), garbage))
    broken_png = raw[:29] + bytes([raw[29] ^ 1]) + raw[30:]
    problem(422, lambda: receiver.receive(token, metadata(cid, raw=broken_png), broken_png))
    oversized = b'x' * (20 * 1024 * 1024 + 1)
    problem(413, lambda: receiver.receive(token, metadata(cid, raw=oversized), oversized))
    def fail_write(*_args):
        raise OSError('synthetic disk failure')
    with monkeypatch.context() as patch:
        patch.setattr('wangchuan.collector_receive.os.fsync', fail_write)
        with pytest.raises((OSError, WorkflowProblem)):
            receiver.receive(token, meta, raw)
    assert rows(receiver, CaptureFrame) == []
    assert receiver.receive(token, meta, raw)['stored'] is True
    evidence = rows(receiver, Evidence)[0]
    assert (receiver.settings.data_dir / evidence.relative_path).read_bytes() == raw
    assert (evidence.width, evidence.height) == (32, 18)


def test_dual_idempotency_conflicts_concurrent_retry_and_restart(receiver):
    cid, token = paired(receiver)
    meta = metadata(cid)
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda _: receiver.receive(token, meta, png()), range(3)))
    assert all(result == results[0] for result in results)
    restarted = CollectorReceiver(receiver.db, receiver.settings)
    assert restarted.receive(token, meta, png()) == results[0]
    assert len(rows(receiver, CaptureFrame)) == len(rows(receiver, Evidence)) == 1
    for patch in ({'frame_id': str(uuid4())}, {'sequence': 2}, {'page_hint': 'bp'},
                  {'session_started_at': '2026-11-28T09:00:00Z'}):
        problem(409, lambda patch=patch: receiver.receive(token, {**meta, **patch}, png()))
    changed = png(2)
    problem(409, lambda: receiver.receive(token, {**meta, 'image_sha256': hashlib.sha256(changed).hexdigest()}, changed))
    assert json.loads(rows(receiver, CaptureSession)[0].data_json)['saved_frames'] == 1


def test_finish_gaps_source_order_grouping_and_capture_shape(receiver, monkeypatch):
    cid, token = paired(receiver)
    sid = str(uuid4())
    pages = ['bp', 'bp', 'versus', 'battle', 'result', 'bp', 'bp', 'versus', 'result']
    monkeypatch.setattr(receiver.profiles, 'classify', lambda image: {
        'page_type': pages[image.getpixel((0, 0))[0] - 1], 'score': .99, 'version': 'fixture'})
    metas = [metadata(cid, sid, i, png(i)) for i in range(1, len(pages) + 1)]
    for i in (9, 7, 5, 3, 1, 8, 6, 4):
        receiver.receive(token, metas[i - 1], png(i))
    problem(409, lambda: receiver.finish(token, finish_body(metas[0], len(pages))))
    assert rows(receiver, CaptureSession)[0].status == 'receiving'
    receiver.receive(token, metas[1], png(2))
    done = receiver.finish(token, finish_body(metas[0], len(pages)))
    assert done == {'stored': True, 'session_id': sid}
    assert receiver.finish(token, finish_body(metas[0], len(pages))) == done
    problem(409, lambda: receiver.finish(token, {**finish_body(metas[0], len(pages)), 'ended_at': '2026-11-28T12:00:00Z'}))
    row = rows(receiver, CaptureSession)[0]
    assert row.status == 'received'
    data = json.loads(row.data_json)
    assert all(key in data for key in ('options', 'observed_frames', 'saved_frames', 'stored_bytes',
        'error', 'message', 'last_observed_at', 'last_saved_at', 'collector_id', 'remote_session_id'))
    groups = sorted(rows(receiver, CaptureGroup), key=lambda row: row.position)
    assert len(groups) == 2
    assert all(json.loads(g.data_json)['status'] == 'needs_review' for g in groups)
    frames = sorted(rows(receiver, CaptureFrame), key=lambda row: row.position)
    assert [f.position for f in frames] == list(range(1, 10))
    assert [f.group_id for f in frames] == [groups[0].id] * 6 + [groups[1].id] * 3
    assert all(json.loads(f.data_json)['identity_status'] == 'unreviewed' for f in frames)
    assert receiver.receive(token, metas[0], png())['stored']
    problem(409, lambda: receiver.receive(token, metadata(cid, sid, 10), png()))


def test_sparse_key_frames_group_on_one_hinted_versus_page(receiver, monkeypatch):
    cid, token = paired(receiver)
    sid = str(uuid4())
    # One key frame per phase: lobby, versus, battle..., then unrecognised frames up to the next versus.
    hints = ['unknown', 'unknown', 'versus', 'versus', 'battle', 'battle', 'unknown',
             'unknown', 'unknown', 'unknown', 'versus', 'battle']
    served = {7: 'history'}  # A server page candidate wins over the collector hint.
    monkeypatch.setattr(receiver.profiles, 'classify', lambda image: {
        'page_type': served.get(image.getpixel((0, 0))[0], 'unknown'), 'score': .5, 'version': 'fixture'})
    metas = [metadata(cid, sid, i, png(i), page_hint=hint) for i, hint in enumerate(hints, 1)]
    for i, meta in enumerate(metas, 1):
        receiver.receive(token, meta, png(i))
    assert receiver.finish(token, finish_body(metas[0], len(hints)))['stored']
    groups = [json.loads(g.data_json) for g in sorted(rows(receiver, CaptureGroup), key=lambda row: row.position)]
    # Frames 8-10 lie between history (7 s) and versus (11 s): 8 and the tie 9 stay, 10 leads the next group.
    assert [(g['frame_count'], g['pages']) for g in groups] == [
        (9, ['unknown', 'versus', 'battle', 'history']), (3, ['unknown', 'versus', 'battle'])]
    frames = sorted(rows(receiver, CaptureFrame), key=lambda row: row.position)
    assert [f.group_id for f in frames] == [groups[0]['id']] * 9 + [groups[1]['id']] * 3
    stored = [json.loads(f.data_json) for f in frames]
    assert [(f['page_type'], f['page_hint']) for f in stored[2:4]] == [('unknown', 'versus')] * 2
    assert all(g['status'] == 'needs_review' and g['coverage'] == 'partial' for g in groups)
    # Hints alone never split without a later phase in between, and unknown frames never split.
    plan = CollectorReceiver._group_plan
    assert len(plan([{'page_type': 'unknown', 'page_hint': h} for h in ('versus', 'unknown', 'versus', 'unknown')])) == 1
    assert len(plan([{'page_type': 'unknown'} for _ in range(5)])) == 1


def test_empty_session_and_finish_time_validation(receiver):
    cid, token = paired(receiver)
    meta = metadata(cid)
    receiver.receive(token, meta, png())
    problem(409, lambda: receiver.finish(token, {**finish_body(meta), 'ended_at': START}))
    empty = metadata(cid)
    assert receiver.finish(token, finish_body(empty, 0))['stored']
    assert receiver.finish(token, finish_body(empty, 0))['stored']
    problem(409, lambda: receiver.finish(token, finish_body(meta, 0)))
    problem(422, lambda: receiver.finish(token, {**finish_body(meta), 'expected_frames': True}))


def test_bundle_unpaired_import_dedup_and_live_session_reuse(receiver, tmp_path):
    cid, sid = str(uuid4()), str(uuid4())
    raw = png()
    metas = [metadata(cid, sid, i) for i in (2, 1)]
    path = bundle(tmp_path / 'capture.zip', metas, {metas[0]['image_sha256']: raw})
    assert receiver.import_bundle(path)['stored']
    assert receiver.import_bundle(path)['imported_frames'] == 2
    assert len(rows(receiver, Evidence)) == 1
    assert len(rows(receiver, CollectorFrame)) == 2
    assert receiver.list_devices() == []
    # A bundle can also complete a partly uploaded live session.
    cid, token = paired(receiver)
    first = metadata(cid)
    second = metadata(cid, first['session_id'], 2)
    receiver.receive(token, second, raw)
    bundle(path, [first, second], {first['image_sha256']: raw})
    assert receiver.import_bundle(path)['stored']
    assert receiver.finish(token, finish_body(first, 2))['stored']


def test_bundle_partial_failure_keeps_progress_and_retry(receiver, tmp_path):
    cid, sid = str(uuid4()), str(uuid4())
    one, two = metadata(cid, sid), metadata(cid, sid, 2, png(2))
    path = bundle(tmp_path / 'partial.zip', [one, two], {
        one['image_sha256']: png(), two['image_sha256']: b'corrupt'})
    message = problem(422, lambda: receiver.import_bundle(path))
    assert '已处理 1 帧' in message
    assert len(rows(receiver, CaptureFrame)) == 1
    assert rows(receiver, CaptureSession)[0].status == 'receiving'
    bundle(path, [one, two], {one['image_sha256']: png(), two['image_sha256']: png(2)})
    assert receiver.import_bundle(path)['stored']
    assert len(rows(receiver, CaptureFrame)) == 2
    assert rows(receiver, CaptureSession)[0].status == 'received'


def test_bundle_rejects_unsafe_zip_and_inconsistent_manifest(receiver, tmp_path, monkeypatch):
    cid = str(uuid4())
    meta = metadata(cid)
    path = tmp_path / 'unsafe.zip'
    for filename in ('../escaped.png', '/absolute.png', 'images/../../evil.py', 'run.exe'):
        with zipfile.ZipFile(path, 'w') as archive:
            archive.writestr(filename, b'x')
        problem(422, lambda: receiver.import_bundle(path))
    link = zipfile.ZipInfo('manifest.json')
    link.create_system = 3
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    with zipfile.ZipFile(path, 'w') as archive:
        archive.writestr(link, b'elsewhere')
    problem(422, lambda: receiver.import_bundle(path))
    with pytest.warns(UserWarning), zipfile.ZipFile(path, 'w') as archive:
        archive.writestr('manifest.json', '{}')
        archive.writestr('manifest.json', '{}')
    problem(413, lambda: receiver.import_bundle(path))
    bundle(path, [meta], {meta['image_sha256']: png()}, expected_frames=2)
    problem(422, lambda: receiver.import_bundle(path))
    bundle(path, [meta], {meta['image_sha256']: png()})
    with monkeypatch.context() as patch:
        patch.setattr('wangchuan.collector_receive.MAX_IMAGE_BYTES', 8)
        problem(413, lambda: receiver.import_bundle(path))
    with monkeypatch.context() as patch:
        patch.setattr('wangchuan.collector_receive.MAX_ZIP_ENTRIES', 1)
        problem(413, lambda: receiver.import_bundle(path))
    assert rows(receiver, CaptureFrame) == []
    assert not (tmp_path / 'escaped.png').exists()


def test_evidence_symlink_escape_is_rejected(receiver, tmp_path):
    cid, token = paired(receiver)
    meta = metadata(cid)
    outside = tmp_path / 'outside'
    outside.mkdir()
    link = receiver.settings.data_dir / 'evidence' / meta['image_sha256'][:2]
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        import _winapi
        _winapi.CreateJunction(str(outside), str(link))
    problem(409, lambda: receiver.receive(token, meta, png()))
    assert list(outside.iterdir()) == []
    assert rows(receiver, CaptureFrame) == []


def test_network_app_only_exposes_protocol_and_checks_auth_and_sizes(receiver, monkeypatch):
    app = create_receiver_app(receiver)
    client = TestClient(app)
    for path in ('/api/session', '/api/collectors', '/docs', '/openapi.json'):
        assert client.get(path).status_code == 404
    pairing = receiver.create_pairing()
    cid = str(uuid4())
    response = client.post('/v1/pair', json={'code': pairing['code'], 'collector_id': cid, 'name': 'MuMu'})
    assert response.status_code == 200
    token = response.json()['token']
    meta = metadata(cid)
    files = {'image': ('untrusted-name.png', png(), 'image/png')}
    assert client.post('/v1/frames', data={'metadata': json.dumps(meta)}, files=files).status_code == 401
    headers = {'Authorization': 'Bearer ' + token}
    response = client.post('/v1/frames', headers=headers, data={'metadata': json.dumps(meta)}, files=files)
    assert response.status_code == 200, response.text
    assert response.json() == {'stored': True, 'frame_id': meta['frame_id'], 'image_sha256': meta['image_sha256']}
    assert client.post('/v1/sessions/finish', headers=headers, json=finish_body(meta)).status_code == 200
    assert client.post('/v1/frames', headers=headers, data={'metadata': '{'}, files=files).status_code == 422
    monkeypatch.setattr('wangchuan.collector_api.MAX_IMAGE_BYTES', 1)
    multipart = (b'--size-test\r\nContent-Disposition: form-data; name="metadata"\r\n\r\n'
                 + b'x' * (128 * 1024 + 2) + b'\r\n--size-test--\r\n')
    response = client.post('/v1/frames',
                           headers={**headers, 'Content-Type': 'multipart/form-data; boundary=size-test'},
                           content=iter([multipart]))
    assert response.status_code == 413
    receiver.revoke(cid)
    assert client.post('/v1/sessions/finish', headers=headers, json=finish_body(meta)).status_code == 401


def test_local_device_routes_require_auth_and_stream_bundle(receiver, tmp_path):
    app = FastAPI()
    app.state.collector_receiver = receiver
    def auth(x_session_token: str | None = Header(default=None)):
        if x_session_token != 'local-session':
            raise HTTPException(403)
    app.include_router(create_collector_router(receiver.settings, [Depends(auth)]))
    @app.exception_handler(WorkflowProblem)
    async def handle(_request, exc):
        return JSONResponse({'detail': str(exc)}, status_code=exc.status)
    client = TestClient(app)
    for path, method in (('/api/collectors', 'get'), ('/api/collectors/pairings', 'post'),
                         (f'/api/collectors/{uuid4()}/revoke', 'post'), ('/api/collectors/import', 'post')):
        assert getattr(client, method)(path).status_code == 403
    headers = {'X-Session-Token': 'local-session'}
    assert client.post('/api/collectors/pairings', headers=headers).json()['code']
    assert client.get('/api/collectors', headers=headers).json() == {'items': []}
    meta = metadata(str(uuid4()))
    path = bundle(tmp_path / 'import.zip', [meta], {meta['image_sha256']: png()})
    with path.open('rb') as source:
        response = client.post('/api/collectors/import', headers=headers, files={'file': ('../../ignored.zip', source, 'application/zip')})
    assert response.status_code == 200, response.text
    assert response.json()['stored'] is True
    assert not list((receiver.settings.data_dir / 'staging').iterdir())
