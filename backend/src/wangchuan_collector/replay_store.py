"""Local candidate-match/report database, separate from the transport queue.

Additive integration: queue.sqlite3 remains the sole owner of capture/ACK state;
replay.sqlite3 stores rebuildable projections. No migration of an active queue.
"""
from __future__ import annotations
import json
import sqlite3
import threading
from pathlib import Path
from wangchuan_replay.records import VERSION, digest, project_session


class ReplayStore:
    def __init__(self, path: Path):
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''
            PRAGMA journal_mode=WAL;
            PRAGMA synchronous=FULL;
            PRAGMA foreign_keys=ON;
            CREATE TABLE IF NOT EXISTS replay_meta(version INTEGER NOT NULL);
            INSERT INTO replay_meta SELECT 1 WHERE NOT EXISTS (SELECT 1 FROM replay_meta);
            CREATE TABLE IF NOT EXISTS reports(session_id TEXT PRIMARY KEY, revision INTEGER NOT NULL,
                input_sha TEXT NOT NULL, content_sha TEXT NOT NULL, body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS match_records(record_key TEXT PRIMARY KEY, session_id TEXT NOT NULL,
                revision INTEGER NOT NULL, content_sha TEXT NOT NULL, body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS report_revisions(session_id TEXT NOT NULL, revision INTEGER NOT NULL,
                content_sha TEXT NOT NULL, PRIMARY KEY(session_id, revision));
            CREATE TABLE IF NOT EXISTS analysis_results(context_sha TEXT PRIMARY KEY, body TEXT NOT NULL);
        ''')
        if self.db.execute('SELECT version FROM replay_meta').fetchone()[0] != 1:
            self.db.close()
            raise ValueError('unsupported replay database version')

    def close(self):
        with self.lock:
            self.db.close()

    def update(self, session, frames):
        input_sha = digest([VERSION, session, frames])
        with self.lock:
            prior = self.db.execute('SELECT * FROM reports WHERE session_id=?', (session['id'],)).fetchone()
            if prior and prior['input_sha'] == input_sha:
                return json.loads(prior['body']), False
            report = project_session(session, frames)
            revision = prior['revision'] + 1 if prior else 1
            with self.db:
                for record in report['records']:
                    old = self.db.execute('SELECT revision,content_sha FROM match_records WHERE record_key=?',
                                          (record['record_key'],)).fetchone()
                    changed = old is None or old['content_sha'] != record['content_sha256']
                    record['revision'] = (old['revision'] + int(changed)) if old else 1
                    self.db.execute('INSERT OR REPLACE INTO match_records VALUES (?,?,?,?,?)',
                        (record['record_key'], session['id'], record['revision'], record['content_sha256'],
                         json.dumps(record, ensure_ascii=False)))
                report['revision'] = revision
                report['content_sha256'] = digest(report)
                self.db.execute('INSERT OR REPLACE INTO reports VALUES (?,?,?,?,?)',
                    (session['id'], revision, input_sha, report['content_sha256'], json.dumps(report, ensure_ascii=False)))
                self.db.execute('INSERT INTO report_revisions VALUES (?,?,?)',
                                (session['id'], revision, report['content_sha256']))
            return report, True

    def get(self, session_id):
        with self.lock:
            row = self.db.execute('SELECT body FROM reports WHERE session_id=?', (session_id,)).fetchone()
            if not row:
                raise ValueError('session report not ready')
            return json.loads(row['body'])

    def list_reports(self):
        with self.lock:
            reports = [json.loads(r['body']) for r in self.db.execute('SELECT body FROM reports')]
            # Rebuilding an older session must not move it ahead of the current one.
            return sorted(reports, key=lambda r: (r['started_at'], r['session_id']), reverse=True)
