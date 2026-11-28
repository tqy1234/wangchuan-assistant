import hashlib
import io
import json
import sqlite3
import threading

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from sqlalchemy import select

from wangchuan.app import create_app
from wangchuan.capture import CaptureOptions, CaptureService
from wangchuan.capture_adb import AdbProblem
from wangchuan.capture_models import CaptureSession
from wangchuan.capture_pages import PageProfiles
from wangchuan.database import Database
from wangchuan.models import Evidence


class FakeAdb:
    def discover(self):
        return {'available': True, 'executable': 'fake-adb', 'devices': [
            {'id': '127.0.0.1:16384', 'state': 'device', 'label': 'fixture'}], 'message': 'fixture'}

    def screenshot(self, device_id):
        return image_bytes(10)


def image_bytes(seed):
    image = Image.new('RGB', (320, 180), (seed, 40, 60))
    draw = ImageDraw.Draw(image)
    for i in range(0, 320, 13):
        draw.rectangle((i, 0, i+5, 179), fill=((seed+i) % 255, (3*i) % 255, 200))
    out = io.BytesIO(); image.save(out, format='PNG')
    return out.getvalue()


class Hints:
    message = ''
    page = 'unknown'
    def classify(self, image):
        return {'page_type': self.page, 'score': .99, 'version': 'synthetic', 'profile_revision': 'fixture'}


@pytest.fixture
def capture(settings):
    settings.prepare_directories()
    db = Database(settings.database_path); db.migrate()
    hints = Hints()
    service = CaptureService(db, settings, FakeAdb(), background=False, profiles=hints)
    service.discover()
    try:
        yield service, hints, db
    finally:
        service.close(); db.close()


def start(service, **options):
    result = service.start('127.0.0.1:16384', CaptureOptions(**options))
    return result['id'], service._runtime['started']


def test_dedup_heartbeat_and_group_images_are_original(capture, settings):
    service, hints, db = capture
    sid, tick = start(service)
    raw = image_bytes(10)
    first = service.record_frame(sid, raw, tick=tick)
    assert service.record_frame(sid, raw, tick=tick+2) is None
    heartbeat = service.record_frame(sid, raw, tick=tick+30)
    assert heartbeat['reason'] == '保底保存'
    assert first['sha256'] == heartbeat['sha256'] == hashlib.sha256(raw).hexdigest()
    assert service.image_path(sid, first['id']).read_bytes() == raw
    assert (settings.data_dir / first['bundle_relative_path']).read_bytes() == raw
    with db.read() as session:
        assert len(session.scalars(select(Evidence)).all()) == 1
    service.stop(sid)
    path = settings.data_dir / 'capture/sessions' / sid / 'manifest.json'
    manifest = json.loads(path.read_text(encoding='utf-8'))
    assert manifest['session']['observed_frames'] == 3
    assert manifest['session']['saved_frames'] == 2
    assert manifest['match_confirmation'] == 'unreviewed'


def test_next_opening_splits_but_history_is_not_result(capture):
    service, hints, db = capture
    sid, tick = start(service)
    for step, page in enumerate(('bp', 'bp', 'versus', 'battle', 'history', 'bp', 'bp', 'versus', 'result')):
        hints.page = page
        service.record_frame(sid, image_bytes(10+step), tick=tick+step*2)
    detail = service.detail(sid)
    assert len(detail['groups']) == 2
    assert detail['groups'][0]['coverage'] == 'partial'
    assert detail['groups'][1]['coverage'] == 'candidate_set'
    assert all(g['status'] == 'needs_review' for g in detail['groups'])


def test_limits_and_option_validation(capture):
    service, hints, db = capture
    sid, tick = start(service, max_hours=.1)
    service.record_frame(sid, image_bytes(10), tick=tick)
    assert service.record_frame(sid, image_bytes(20), tick=tick+361) is None
    assert service.detail(sid)['session']['status'] == 'limit_reached'
    with pytest.raises(ValueError):
        CaptureOptions(poll_seconds=10, save_interval_seconds=2)
    with pytest.raises(ValueError):
        CaptureOptions(max_hours=float('nan'))


def test_budget_stops_before_writing(capture, settings):
    service, hints, db = capture
    sid, tick = start(service, max_storage_mb=128)
    with db.write() as session:
        row = session.get(CaptureSession, sid)
        data = json.loads(row.data_json); data['stored_bytes'] = 128*1024*1024
        row.data_json = json.dumps(data)
    assert service.record_frame(sid, image_bytes(20), tick=tick) is None
    assert service.detail(sid)['session']['status'] == 'limit_reached'
    assert not list((settings.data_dir/'evidence').rglob('*.png'))


def test_disconnect_records_gap_and_separates_recovery(capture):
    service, hints, db = capture
    sid, tick = start(service)
    service.record_frame(sid, image_bytes(10), tick=tick)
    service._gap(sid, 'disconnected')
    assert service.detail(sid)['session']['status'] == 'reconnecting'
    service.record_frame(sid, image_bytes(10), tick=tick+2)
    detail = service.detail(sid)
    assert len(detail['groups']) == 2
    assert detail['session']['gaps'][0]['recovered'] is True
    assert detail['session']['status'] == 'running'


def test_restart_marks_unfinished_session_interrupted(settings):
    settings.prepare_directories()
    db = Database(settings.database_path); db.migrate()
    service = CaptureService(db, settings, FakeAdb(), background=False)
    service.discover(); sid, _ = start(service)
    # Simulate process loss; no background thread is involved.
    service._release_lease()
    recovered = CaptureService(db, settings, FakeAdb(), background=False)
    assert recovered.detail(sid)['session']['status'] == 'interrupted'
    assert recovered._active is None
    service._active = None
    recovered.close(); service.close(); db.close()


def test_api_auth_roundtrip_and_foreign_frame(settings):
    app = create_app(settings, capture_adb=FakeAdb(), capture_background=False)
    with TestClient(app, base_url='http://127.0.0.1:8765') as client:
        headers = {'X-Session-Token': client.get('/api/session').json()['token']}
        assert client.post('/api/capture/discover').status_code == 403
        assert client.post('/api/capture/discover', headers=headers).json()['available']
        assert client.post('/api/capture/sessions', headers=headers, json={'device_id': 'remote:1'}).status_code == 409
        result = client.post('/api/capture/sessions', headers=headers, json={'device_id': '127.0.0.1:16384'})
        assert result.status_code == 201, result.text
        sid = result.json()['id']
        assert client.post('/api/capture/sessions', headers=headers, json={'device_id': '127.0.0.1:16384'}).status_code == 409
        frame = app.state.capture.record_frame(sid, image_bytes(10))
        path = f'/api/capture/sessions/{sid}'
        assert client.get(path + f"/frames/{frame['id']}/image").content == image_bytes(10)
        assert client.get(f"/api/capture/sessions/other/frames/{frame['id']}/image").status_code == 404
        assert client.get(path+'/manifest').json()['frames'][0]['identity_status'] == 'unreviewed'
        assert client.post(path+'/stop', headers=headers).json()['status'] == 'stopped'
        assert client.post(path+'/stop', headers=headers).json()['status'] == 'stopped'
        assert client.get('/api/health').json()['capabilities']['mumu_capture'] is True


def test_profile_reload_unknown_and_aspect_guard(tmp_path):
    profiles = PageProfiles(tmp_path)
    raw = image_bytes(10)
    profiles.calibrate(raw, 'result')
    flat = io.BytesIO(); Image.new('RGB', (320, 180), 'red').save(flat, format='PNG')
    with pytest.raises(ValueError, match='纹理'):
        profiles.calibrate(flat.getvalue(), 'result')
    assert list((tmp_path/'assets/capture-pages').rglob('*.png'))
    assert list((tmp_path/'assets/capture-profile-configs').rglob('*.json'))
    with Image.open(io.BytesIO(raw)) as image:
        assert PageProfiles(tmp_path).classify(image)['page_type'] == 'result'
        assert profiles.classify(image.resize((320, 320)))['page_type'] == 'unknown'
    (tmp_path/'capture/page-profiles.json').write_text('{broken')
    broken = PageProfiles(tmp_path)
    with Image.open(io.BytesIO(raw)) as image:
        assert broken.classify(image)['page_type'] == 'unknown'
    assert broken.message


def test_background_stop_does_not_save_inflight_frame(settings):
    entered, release = threading.Event(), threading.Event()
    class Blocking(FakeAdb):
        def screenshot(self, device_id):
            entered.set()
            assert release.wait(5)
            return image_bytes(10)
    settings.prepare_directories()
    db = Database(settings.database_path); db.migrate()
    service = CaptureService(db, settings, Blocking())
    try:
        service.discover(); sid, _ = start(service)
        assert entered.wait(5)
        assert service.stop(sid)['status'] == 'stopping'
        release.set(); service._thread.join(5)
        assert not service._thread.is_alive()
        assert service.detail(sid)['session']['saved_frames'] == 0
        assert service.detail(sid)['session']['status'] == 'stopped'
    finally:
        release.set(); service.close(); db.close()


def test_three_hour_timeline_keeps_full_manifest_and_bounds_detail(capture):
    service, hints, db = capture
    sid, tick = start(service)
    raw = image_bytes(10)
    for elapsed in range(0, 3*3600+1, 30):
        service.record_frame(sid, raw, tick=tick+elapsed)
    service.stop(sid)
    assert len(service.detail(sid)['frames']) == 200
    full = service.export_manifest(sid)
    assert len(full['frames']) == 361
    assert full['session']['status'] == 'stopped'
    assert len({f['sha256'] for f in full['frames']}) == 1
    assert len({f['id'] for f in full['frames']}) == 361


def test_single_collector_lease(capture, settings):
    service, hints, db = capture
    with pytest.raises(ValueError, match='占用'):
        CaptureService(db, settings, FakeAdb(), background=False)
