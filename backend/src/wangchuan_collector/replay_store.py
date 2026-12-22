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
from wangchuan_replay.human_results import (StaleOutcome, apply_history, source_fingerprint,
                                          validate_action)
from datetime import datetime, timezone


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
            CREATE TABLE IF NOT EXISTS analysis_contexts(context_sha TEXT PRIMARY KEY, session_id TEXT NOT NULL,
                report_sha TEXT NOT NULL, report_revision INTEGER NOT NULL, knowledge_version TEXT NOT NULL,
                roster_snapshot_id TEXT, body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS analysis_outputs(result_sha TEXT PRIMARY KEY, context_sha TEXT NOT NULL,
                body TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS analysis_context_lookup ON analysis_contexts(session_id, report_sha, knowledge_version);
        ''')
        if self.db.execute('SELECT version FROM replay_meta').fetchone()[0] not in (1, 2):
            self.db.close()
            raise ValueError('unsupported replay database version')
        # Durable human inputs are independent of rebuildable frame projections.
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS human_result_events(
                event_id INTEGER PRIMARY KEY AUTOINCREMENT, action_id TEXT UNIQUE NOT NULL,
                session_id TEXT NOT NULL, record_key TEXT NOT NULL, source_fingerprint TEXT NOT NULL,
                outcome TEXT NOT NULL, event_type TEXT NOT NULL, actor TEXT NOT NULL,
                created_at TEXT NOT NULL, request_sha TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS human_result_actions(action_id TEXT PRIMARY KEY, request_sha TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS human_result_lookup
                ON human_result_events(session_id, record_key, event_id);
            CREATE TABLE IF NOT EXISTS match_reviews(
                id INTEGER PRIMARY KEY, session TEXT NOT NULL, record_key TEXT NOT NULL,
                fingerprint TEXT NOT NULL, created_at TEXT NOT NULL, fields TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS review_lookup ON match_reviews(session, record_key, id);
            UPDATE replay_meta SET version=2;
        ''')

    def close(self):
        with self.lock:
            self.db.close()

    def _events(self, session_id, record_key):
        rows = self.db.execute('''SELECT event_id,action_id,source_fingerprint,outcome,event_type,
            actor,created_at FROM human_result_events WHERE session_id=? AND record_key=? ORDER BY event_id''',
            (session_id, record_key)).fetchall()
        return [dict(row) for row in rows]

    def _append_event(self, session_id, record_key, fingerprint, outcome, action_id, request_sha,
                      event_type='input'):
        self.db.execute('INSERT INTO human_result_events VALUES (NULL,?,?,?,?,?,?,?,?,?)',
            (action_id, session_id, record_key, fingerprint, outcome, event_type,
             'local_browser_user' if event_type == 'input' else 'source_rebuild',
             datetime.now(timezone.utc).isoformat(), request_sha))

    def _save_report(self, report, input_sha, prior):
        # Hash the unsigned content, so identical rebuilds do not advance record revisions.
        for record in report['records']:
            record.pop('revision', None)
            record.pop('content_sha256', None)
            sha = digest(record)
            old = self.db.execute('SELECT revision,content_sha FROM match_records WHERE record_key=?',
                                  (record['record_key'],)).fetchone()
            record['revision'] = old['revision'] + int(old['content_sha'] != sha) if old else 1
            record['content_sha256'] = sha
            self.db.execute('INSERT OR REPLACE INTO match_records VALUES (?,?,?,?,?)',
                (record['record_key'], report['session_id'], record['revision'], sha,
                 json.dumps(record, ensure_ascii=False)))
        keys = {r['record_key'] for r in report['records']}
        for row in self.db.execute('SELECT record_key FROM match_records WHERE session_id=?',
                                   (report['session_id'],)).fetchall():
            if row['record_key'] not in keys:
                self.db.execute('DELETE FROM match_records WHERE record_key=?', (row['record_key'],))
        report['revision'] = prior['revision'] + 1 if prior else 1
        report.pop('content_sha256', None)
        report['content_sha256'] = digest(report)
        self.db.execute('INSERT OR REPLACE INTO reports VALUES (?,?,?,?,?)',
            (report['session_id'], report['revision'], input_sha, report['content_sha256'],
             json.dumps(report, ensure_ascii=False)))
        self.db.execute('INSERT INTO report_revisions VALUES (?,?,?)',
                        (report['session_id'], report['revision'], report['content_sha256']))

    def update(self, session, frames):
        input_sha = digest([VERSION, 'human-results-v1', session, frames])
        with self.lock, self.db:
            self.db.execute('BEGIN IMMEDIATE')
            prior = self.db.execute('SELECT * FROM reports WHERE session_id=?', (session['id'],)).fetchone()
            if prior and prior['input_sha'] == input_sha:
                return json.loads(prior['body']), False
            report = project_session(session, frames)
            if session.get('collector_id'):
                report['collector_id'] = session['collector_id']
            if session.get('role_id'):
                report['role_id'] = session['role_id']
                for record in report['records']:
                    record['role_id'] = session['role_id']
            sources = {r['record_key']: source_fingerprint(r) for r in report['records']}
            # Invalidate once, including candidates that disappear; an ABA regroup never revives input.
            for row in self.db.execute('SELECT DISTINCT record_key FROM human_result_events WHERE session_id=?',
                                       (session['id'],)).fetchall():
                key = row['record_key']
                last = self._events(session['id'], key)[-1]
                if last['event_type'] == 'input' and sources.get(key) != last['source_fingerprint']:
                    self._append_event(session['id'], key, last['source_fingerprint'], 'unknown',
                        'invalidate:' + str(last['event_id']), '', 'invalidated')
            for record in report['records']:
                apply_history(record, self._events(session['id'], record['record_key']))
            self._apply_reviews(report)
            self._save_report(report, input_sha, prior)
            return report, True

    def _apply_reviews(self, report):
        records = {r['record_key']: r for r in report['records']}
        rows = self.db.execute('SELECT * FROM match_reviews WHERE session=? ORDER BY id',
                               (report['session_id'],)).fetchall()
        histories = {}
        for row in rows:
            histories.setdefault(row['record_key'], []).append(dict(created_at=row['created_at'],
                fingerprint=row['fingerprint'], fields=json.loads(row['fields'])))
        for key, history in histories.items():
            record = records.get(key)
            last = history[-1]
            current = record and last['fingerprint'] == record.get('source_fingerprint')
            if last['fields'] is not None and not current:
                # Tombstone on regrouping so restoring an old frame set cannot revive a review.
                history.append(self._append_review(report['session_id'], key, '', None))
                last = history[-1]
            if record:
                record['review_history'] = history
                record['review_stale'] = not last['fingerprint']
                record['review'] = last['fields']

    def _append_review(self, session, key, fingerprint, fields):
        now = datetime.now(timezone.utc).isoformat()
        self.db.execute('INSERT INTO match_reviews VALUES(NULL,?,?,?,?,?)',
                        (session, key, fingerprint, now, json.dumps(fields, ensure_ascii=False)))
        return dict(created_at=now, fingerprint=fingerprint, fields=fields)

    def set_review(self, action):
        from .match_sheet import validate_fields
        if (not isinstance(action, dict) or set(action) != {'session_id', 'record_key', 'revision',
                'report_revision', 'record_sha256', 'evidence_sha256', 'fields'} or
                type(action['revision']) is not int or type(action['report_revision']) is not int or
                not isinstance(action['session_id'], str)):
            raise ValueError('invalid review')
        with self.lock, self.db:
            self.db.execute('BEGIN IMMEDIATE')
            prior = self.db.execute('SELECT * FROM reports WHERE session_id=?', (action['session_id'],)).fetchone()
            if not prior or action['session_id'].startswith('case:'):
                raise StaleOutcome('report unavailable')
            report = json.loads(prior['body'])
            record = next((r for r in report['records'] if r['record_key'] == action['record_key']), None)
            if (not record or prior['revision'] != action['report_revision'] or
                    record['revision'] != action['revision'] or record['content_sha256'] != action['record_sha256'] or
                    source_fingerprint(record) != action['evidence_sha256']):
                raise StaleOutcome('reload required')
            validate_fields(action['fields'], record)
            self._append_review(action['session_id'], record['record_key'], action['evidence_sha256'], action['fields'])
            self._apply_reviews(report)
            self._save_report(report, prior['input_sha'], prior)
            return record['revision']

    def set_outcome(self, action):
        """Compare-and-set one candidate; retries return the latest report without new events."""
        validate_action(action)
        with self.lock, self.db:
            self.db.execute('BEGIN IMMEDIATE')
            prior = self.db.execute('SELECT * FROM reports WHERE session_id=?',
                                    (action['session_id'],)).fetchone()
            if prior is None or action['session_id'].startswith('case:'):
                raise StaleOutcome('report unavailable; reload')
            report = json.loads(prior['body'])
            retry = self.db.execute('SELECT request_sha FROM human_result_actions WHERE action_id=?',
                                    (action['action_id'],)).fetchone()
            if retry:
                if retry['request_sha'] != digest(action):
                    raise StaleOutcome('action id already used; reload')
                return report, False
            record = next((r for r in report['records'] if r['record_key'] == action['record_key']), None)
            if (record is None or prior['revision'] != action['report_revision']
                    or prior['content_sha'] != action['report_sha256']
                    or record['revision'] != action['record_revision']
                    or record['content_sha256'] != action['record_sha256']
                    or source_fingerprint(record) != action['source_fingerprint']):
                raise StaleOutcome('report or candidate changed; reload')
            self.db.execute('INSERT INTO human_result_actions VALUES (?,?)',
                            (action['action_id'], digest(action)))
            value = None if action['outcome'] == 'unknown' else action['outcome']
            if (record['result'].get('manual_input') and record['result']['value'] == value
                    and not record.get('human_result_needs_recheck')):
                return report, False
            self._append_event(action['session_id'], record['record_key'], action['source_fingerprint'],
                               action['outcome'], action['action_id'], digest(action))
            record['result'] = {'value': None, 'status': 'unknown', 'source': None}
            if 'result' not in record['missing']:
                record['missing'].insert(record['missing'].index('confirmed_boundary'), 'result')
            apply_history(record, self._events(action['session_id'], record['record_key']))
            self._save_report(report, prior['input_sha'], prior)
            return report, True

    def outcome_history(self, session_id, record_key):
        with self.lock:
            return self._events(session_id, record_key)

    def put_case_report(self, incoming):
        """Persist a reviewed-case adapter snapshot without using raw-frame grouping."""
        from copy import deepcopy
        from wangchuan_replay.analysis import analysis_context
        report = deepcopy(incoming)
        if (report.get('kind') != 'local-session-report' or report.get('schema_version') != 1
                or not str(report.get('session_id', '')).startswith('case:')):
            raise ValueError('a namespaced reviewed-case report is required')
        analysis_context(report)  # Validate the portable projection before storage.
        unsigned = {k: v for k, v in report.items() if k not in ('revision', 'content_sha256')}
        input_sha = digest(['reviewed-case-adapter-v1', unsigned])
        with self.lock, self.db:
            old = self.db.execute('SELECT revision,input_sha,body FROM reports WHERE session_id=?',
                                  (report['session_id'],)).fetchone()
            if old and old['input_sha'] == input_sha:
                return json.loads(old['body']), False
            report['revision'] = old['revision'] + 1 if old else 1
            report.pop('content_sha256', None)
            report['content_sha256'] = digest(report)
            self.db.execute('INSERT OR REPLACE INTO reports VALUES (?,?,?,?,?)',
                (report['session_id'], report['revision'], input_sha, report['content_sha256'], json.dumps(report, ensure_ascii=False)))
            self.db.execute('INSERT INTO report_revisions VALUES (?,?,?)',
                (report['session_id'], report['revision'], report['content_sha256']))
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
            return sorted(reports, key=lambda r: (r['started_at'] or '', r['session_id']), reverse=True)

    def register_analysis_context(self, context):
        from wangchuan_replay.analysis import validate_context
        validate_context(context)
        with self.lock, self.db:
            source = self.db.execute('SELECT content_sha FROM report_revisions WHERE session_id=? AND revision=?',
                (context['session_id'], context['source_report_revision'])).fetchone()
            if source is None or source['content_sha'] != context['source_report_sha256']:
                raise ValueError('analysis context does not reference a stored report revision')
            self.db.execute('INSERT OR IGNORE INTO analysis_contexts VALUES (?,?,?,?,?,?,?)',
                (context['context_sha256'], context['session_id'], context['source_report_sha256'],
                 context['source_report_revision'], context['knowledge_version'], context['roster_snapshot_id'],
                 json.dumps(context, ensure_ascii=False)))

    def analysis_context(self, context_sha):
        with self.lock:
            row = self.db.execute('SELECT body FROM analysis_contexts WHERE context_sha=?', (context_sha,)).fetchone()
            return json.loads(row['body']) if row else None

    def save_analysis(self, context, result, *, allow_stale=False):
        from wangchuan_replay.analysis import validate_analysis
        validate_analysis(result, context)
        with self.lock, self.db:
            if not self.db.execute('SELECT 1 FROM analysis_contexts WHERE context_sha=?',
                                   (context['context_sha256'],)).fetchone():
                raise ValueError('analysis context must be registered first')
            stale = self.get(context['session_id'])['content_sha256'] != context['source_report_sha256']
            if stale and not allow_stale:
                raise ValueError('analysis report revision is stale')
            body = json.dumps(result, ensure_ascii=False)
            self.db.execute('INSERT OR IGNORE INTO analysis_outputs VALUES (?,?,?)',
                            (digest(result), context['context_sha256'], body))
            self.db.execute('INSERT OR REPLACE INTO analysis_results VALUES (?,?)', (context['context_sha256'], body))
            return stale

    def current_analysis(self, session_id, *, knowledge_version='unconfigured', roster_snapshot_id=None):
        with self.lock:
            report = self.get(session_id)
            row = self.db.execute('''SELECT r.body FROM analysis_results r JOIN analysis_contexts c
                ON c.context_sha=r.context_sha WHERE c.session_id=? AND c.report_sha=?
                AND c.knowledge_version=? AND c.roster_snapshot_id IS ? ORDER BY c.rowid DESC LIMIT 1''',
                (session_id, report['content_sha256'], knowledge_version, roster_snapshot_id)).fetchone()
            if row:
                return json.loads(row['body'])
            # Compatibility for results saved before explicit request registration existed.
            if knowledge_version == 'unconfigured' and roster_snapshot_id is None:
                from wangchuan_replay.analysis import analysis_context, validate_analysis
                context = analysis_context(report)
                old = self.db.execute('SELECT body FROM analysis_results WHERE context_sha=?',
                                      (context['context_sha256'],)).fetchone()
                if old:
                    result = json.loads(old['body'])
                    validate_analysis(result, context)
                    return result
            return None

    def analysis_for_context(self, context_sha):
        """Exact lookup for callers that also bind workflow/model request context."""
        with self.lock:
            context = self.analysis_context(context_sha)
            if context is None or self.get(context['session_id'])['content_sha256'] != context['source_report_sha256']:
                return None
            row = self.db.execute('SELECT body FROM analysis_results WHERE context_sha=?', (context_sha,)).fetchone()
            return json.loads(row['body']) if row else None

    def analysis_history(self, session_id):
        with self.lock:
            current = self.get(session_id)['content_sha256']
            rows = self.db.execute('''SELECT o.body,c.report_sha FROM analysis_outputs o
                JOIN analysis_contexts c ON c.context_sha=o.context_sha WHERE c.session_id=? ORDER BY o.rowid''',
                (session_id,)).fetchall()
            return [{'result': json.loads(r['body']), 'report_stale': r['report_sha'] != current} for r in rows]
