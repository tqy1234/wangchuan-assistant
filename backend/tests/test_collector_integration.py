"""Real localhost transport between the independent client and the main site."""
import io
import socket
from dataclasses import replace

import pytest
from urllib.error import HTTPError
from fastapi.testclient import TestClient
from PIL import Image

from wangchuan.app import create_app
from wangchuan_collector.store import Store
from wangchuan_collector.transport import HttpTransport, SyncWorker


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def png():
    stream = io.BytesIO()
    Image.new('RGB', (320, 180), 'navy').save(stream, format='PNG')
    return stream.getvalue()


def test_live_pair_upload_ack_finish_and_offline_reimport(settings, tmp_path):
    settings = replace(settings, receiver_host='127.0.0.1', receiver_port=free_port())
    app = create_app(settings)
    store = Store(tmp_path/'windows-queue')
    try:
        sid = store.start_session('2026-11-28T01:00:00+00:00')
        store.save_frame(sid, png(), '2026-11-28T01:00:01+00:00', 1000)
        store.end_session(sid, '2026-11-28T01:00:02+00:00')
        # A connection failure leaves the durable queue untouched.
        failed = SyncWorker(store, HttpTransport(f'http://127.0.0.1:{free_port()}', 'not-a-key'))
        assert failed.once() is False and store.pending_count() == 1
        with TestClient(app, base_url='http://127.0.0.1:8765') as client:
            headers = {'X-Session-Token': client.get('/api/session').json()['token']}
            assert client.get('/api/collectors/status').json()['running']
            code = client.post('/api/collectors/pairings', headers=headers).json()['code']
            transport = HttpTransport(f'http://127.0.0.1:{settings.receiver_port}')
            transport.token = transport.pair(code, store.collector_id)
            worker = SyncWorker(store, transport)
            assert worker.once() and store.pending_count() == 0
            assert store.sessions()[0]['finish_acked'] == 1
            received = client.get('/api/capture/sessions').json()['items']
            assert len(received) == 1 and received[0]['status'] == 'received'
            detail = client.get('/api/capture/sessions/'+received[0]['id']).json()
            assert len(detail['frames']) == 1
            frame_id = detail['frames'][0]['id']
            image_url = f"/api/capture/sessions/{received[0]['id']}/frames/{frame_id}/image"
            assert client.get(image_url).content == png()
            exported = tmp_path/'session.zip'; store.export(sid, exported)
            with exported.open('rb') as file:
                result = client.post('/api/collectors/import', headers=headers,
                                     files={'file': ('session.zip', file, 'application/zip')})
            assert result.status_code == 200, result.text
            assert client.get('/api/health').json()['counts']['evidence'] == 1
            assert client.post('/api/collectors/'+store.collector_id+'/revoke', headers=headers).status_code == 200
            # Receiver's public listener cannot obtain a main-site browser session.
            with pytest.raises(HTTPError) as rejected:
                transport.opener.open(f'http://127.0.0.1:{settings.receiver_port}/api/session', timeout=2)
            assert rejected.value.code == 404
    finally:
        store.close()
