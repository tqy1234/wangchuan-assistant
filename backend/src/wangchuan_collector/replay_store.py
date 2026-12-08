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
            CREATE TABLE IF NOT EXISTS analysis_contexts(context_sha TEXT PRIMARY KEY, session_id TEXT NOT NULL,
                report_sha TEXT NOT NULL, report_revision INTEGER NOT NULL, knowledge_version TEXT NOT NULL,
                roster_snapshot_id TEXT, body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS analysis_outputs(result_sha TEXT PRIMARY KEY, context_sha TEXT NOT NULL,
                body TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS analysis_context_lookup ON analysis_contexts(session_id, report_sha, knowledge_version);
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
