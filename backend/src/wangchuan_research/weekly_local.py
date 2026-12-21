"""Read original Windows projections without updating retention, queues or cloud state."""
from contextlib import closing
from hashlib import sha256
import json
import sqlite3

from wangchuan_collector.bp_cos import PREFIX
from wangchuan_collector.bp_manifest import MAX_MANIFEST, parse_manifest, redirected
from .collector_cases import report_packet


def _query(path, statement):
    if redirected(path) or not path.is_file():
        return []
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
        return db.execute(statement).fetchall()


def read_local(store):
    problems, rows, clips = [], {}, {}
    sessions = {s['id']: s for s in store.sessions()}
    reports = _query(store.directory / 'replay.sqlite3', 'SELECT session_id,body FROM reports')
    seen = set()
    for sid, body in reports:
        if sid not in sessions:
            continue
        try:
            report = json.loads(body)
            if report.get('collector_id', store.collector_id) != store.collector_id or report.get('session_id') != sid:
                raise ValueError
            packet = report_packet(report)
            seen.add(sid)
            for raw in packet['records']:
                raw.update(collector_id=store.collector_id, role_id=sessions[sid]['role_id'])
                rows[(store.collector_id, sid, raw['record_key'])] = raw, None
        except (ValueError, KeyError, TypeError):
            problems.append('有关键帧报告未通过校验')
    if sessions.keys() - seen:
        problems.append('部分会话报告未生成或待核')
    root = store.directory / 'bp-clips'
    if redirected(root) or not root.is_dir():
        return rows, clips, problems
    published = set(_query(root / '.bp-sync.sqlite3', 'SELECT key,sha FROM receipts'))
    for folder in root.iterdir():
        path = folder / 'manifest.json'
        if redirected(folder) or redirected(path) or not path.is_file():
            continue
        try:
            if path.stat().st_size > MAX_MANIFEST:
                raise ValueError
            raw = path.read_bytes()
            data = parse_manifest(raw, folder.name)
            if data['collector_id'] != store.collector_id:
                raise ValueError
            fingerprint = sha256(raw).hexdigest()
            key = f'{PREFIX}manifests/{store.collector_id}/{folder.name}.json'
            entry = dict(session_id=folder.name, collector_id=store.collector_id, role_id=data.get('role_id'),
                         frame_count=data['expected_frames'], frames=data['frames'],
                         manifest_sha256=fingerprint, published=(key, fingerprint) in published)
            clips[store.collector_id, folder.name] = store.with_claims([entry])[0]
        except (ValueError, OSError, KeyError):
            problems.append('有连续片段未通过校验')
    return rows, clips, problems
