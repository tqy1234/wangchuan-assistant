"""Reusable stdlib-only regressions for Windows local human outcome input.

Run with python -I -m unittest discover -s tests/collector -p test_manual_outcomes.py.
Synthetic sessions/media only; no OCR, model, ADB or capture dependency.
"""
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'backend/src'))

from copy import deepcopy
from contextlib import closing
import hashlib
import http.client
import json
import socket
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch
import uuid
import zipfile

from wangchuan_collector.local_replay import LocalReplay
from wangchuan_collector.replay_server import ReplayServer, MAX_OUTCOME_BODY
from wangchuan_collector.replay_store import ReplayStore
from wangchuan_replay.human_results import StaleOutcome
from wangchuan_replay.records import VERSION, digest, project_session
from wangchuan_replay.analysis import analysis_context
from wangchuan_replay.reporting import html_report, markdown


class QueueSnapshot:
    def __init__(self, root):
        self.directory = root
        self.session = {'id': 'synthetic-session', 'state': 'stopped',
                        'started_at': '2026-12-01T00:00:00Z', 'ended_at': '2026-12-01T00:10:00Z'}
        self.frames = []
        (root / 'images').mkdir()
        self.add('bp')
        self.add('versus')
        self.add('battle')
        self.add('bp')
        self.add('battle')

    def add(self, page):
        sequence = len(self.frames) + 1
        data = b'synthetic-local-image-' + str(sequence).encode()
        path = f'images/frame-{sequence}.png'
        (self.directory / path).write_bytes(data)
        self.frames.append({'frame_id': f'frame-{sequence}', 'session_id': self.session['id'],
            'sequence': sequence, 'sha256': hashlib.sha256(data).hexdigest(),
            'captured_at': f'2026-12-01T00:00:{sequence:02d}Z', 'elapsed_ms': sequence * 1000,
            'path': path, 'page_hint': page, 'released': 0})

    def replay_snapshots(self):
        return [(deepcopy(self.session), deepcopy(self.frames))]


class OutcomeFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.queue = QueueSnapshot(self.root)
        self.path = self.root / 'replay.sqlite3'
        self.repository = ReplayStore(self.path)
        self.local = LocalReplay(self.queue, self.repository, self.root)
        self.local.rebuild()

    def tearDown(self):
        self.repository.close()
        self.temp.cleanup()

    def report(self):
        return self.local.report(self.queue.session['id'])

    def action(self, outcome, index=0, report=None):
        report = report or self.report()
        record = report['records'][index]
        return {'session_id': report['session_id'], 'record_key': record['record_key'],
            'source_fingerprint': record['source_fingerprint'], 'report_revision': report['revision'],
            'report_sha256': report['content_sha256'], 'record_revision': record['revision'],
            'record_sha256': record['content_sha256'], 'outcome': outcome, 'action_id': uuid.uuid4().hex}

    def assert_coherent(self, report):
        unsigned = {k: v for k, v in report.items() if k != 'content_sha256'}
        self.assertEqual(digest(unsigned), report['content_sha256'])
        for r in report['records']:
            self.assertEqual(digest({k: v for k, v in r.items() if k not in ('revision', 'content_sha256')}),
                             r['content_sha256'])
            row = self.repository.db.execute('SELECT * FROM match_records WHERE record_key=?',
                                             (r['record_key'],)).fetchone()
            self.assertEqual(json.loads(row['body']), r)
            self.assertEqual(row['content_sha'], r['content_sha256'])
            self.assertEqual(row['revision'], r['revision'])

class OutcomeTest(OutcomeFixture):
    def test_win_loss_clear_roundtrip_only_target_and_audit(self):
        initial = self.report()
        queue = deepcopy(self.queue.frames)
        first = initial['records'][0]
        for count, outcome in enumerate(('win', 'loss', 'unknown'), 1):
            before = self.report()
            report, changed = self.local.set_outcome(self.action(outcome))
            record = report['records'][0]
            self.assertTrue(changed)
            self.assertEqual(record['result']['value'], None if outcome == 'unknown' else outcome)
            self.assertIsNone(record['result']['source'])
            self.assertEqual(record['result']['origin'], 'human_reported')
            self.assertIs(record['result']['manual_input'], True)
            self.assertEqual('result' in record['missing'], outcome == 'unknown')
            self.assertEqual(set(record['missing']) - {'result'}, set(first['missing']) - {'result'})
            self.assertEqual(record['boundary_status'], 'proposed')
            self.assertEqual(record['lineup'], first['lineup'])
            self.assertEqual(record['evidence'], first['evidence'])
            self.assertEqual(record['page_coverage'], first['page_coverage'])
            self.assertIn('result_page_missing', record['warnings'])
            self.assertEqual(report['records'][1], initial['records'][1])
            self.assertEqual(record['revision'], first['revision'] + count)
            self.assertEqual(report['revision'], before['revision'] + 1)
            self.assertNotEqual(report['content_sha256'], before['content_sha256'])
            self.assertEqual(len(record['human_result_history']), count)
            self.assertEqual(record['human_result_history'][-1]['actor'], 'local_browser_user')
            self.assert_coherent(report)
            self.assertFalse(self.local.rebuild())
            self.assertEqual(self.report(), report)
        self.assertEqual(self.queue.frames, queue)
        self.repository.close()
        self.repository = ReplayStore(self.path)
        self.local = LocalReplay(self.queue, self.repository, self.root)
        self.assertEqual(self.report(), report)
        self.assertFalse(self.local.rebuild())

    def test_idempotent_actions_and_noop_receipts_even_after_later_changes(self):
        untouched = self.report()
        self.assertNotIn('manual_input', untouched['records'][0]['result'])
        unknown = self.action('unknown')
        noted, changed = self.local.set_outcome(unknown)
        self.assertTrue(changed, 'explicit unknown is an audited human action')
        self.assertIsNone(noted['records'][0]['result']['value'])
        self.assertEqual(noted['records'][0]['result']['origin'], 'human_reported')
        noop = self.action('unknown')
        self.assertEqual(self.local.set_outcome(noop), (noted, False))
        action = self.action('win')
        saved, changed = self.local.set_outcome(action)
        self.assertTrue(changed)
        self.assertEqual(self.local.set_outcome(action), (saved, False))
        self.assertEqual(self.local.set_outcome(self.action('win')), (saved, False))
        self.assertEqual(len(self.repository.outcome_history(saved['session_id'], action['record_key'])), 2)
        self.assertEqual(self.local.set_outcome(noop), (saved, False), 'old no-op must not clear a later result')
        with self.assertRaises(StaleOutcome):
            self.local.set_outcome({**action, 'outcome': 'loss'})

    def test_stale_binding_checks_are_atomic(self):
        initial = self.report()
        action = self.action('win')
        for key, wrong in [('report_revision', 999), ('report_sha256', 'wrong'),
                           ('record_revision', 999), ('record_sha256', 'wrong'),
                           ('source_fingerprint', 'wrong'), ('record_key', 'wrong')]:
            with self.subTest(key=key), self.assertRaises(StaleOutcome):
                self.local.set_outcome({**action, key: wrong})
        self.assertEqual(self.report(), initial)
        saved, _ = self.local.set_outcome(action)
        with self.assertRaises(StaleOutcome):
            self.local.set_outcome(self.action('loss', report=initial))
        self.assertEqual(self.report(), saved)

    def test_two_database_connections_cannot_both_accept_same_revision(self):
        other = ReplayStore(self.path)
        gate = threading.Barrier(2)
        outcomes = []
        actions = [self.action('win'), self.action('loss')]
        def submit(repository, action):
            gate.wait()
            try:
                repository.set_outcome(action)
                outcomes.append('saved')
            except StaleOutcome:
                outcomes.append('stale')
        threads = [threading.Thread(target=submit, args=(repository, action))
                   for repository, action in zip((self.repository, other), actions)]
        try:
            for thread in threads: thread.start()
            for thread in threads: thread.join(3)
            self.assertFalse(any(t.is_alive() for t in threads))
            self.assertCountEqual(outcomes, ['saved', 'stale'])
            self.assert_coherent(self.report())
        finally:
            other.close()

    def test_preserve_across_next_game_status_and_retention_changes(self):
        saved, _ = self.local.set_outcome(self.action('win'))
        fingerprint = saved['records'][0]['source_fingerprint']
        self.queue.add('bp')
        self.queue.add('battle')
        self.queue.session['state'] = 'recording'
        self.queue.session['ended_at'] = None
        self.queue.frames[0]['released'] = 1
        self.queue.frames[0]['path'] = 'images/relocated.png'
        self.assertTrue(self.local.rebuild())
        current = self.report()['records'][0]
        self.assertEqual(current['source_fingerprint'], fingerprint)
        self.assertEqual(current['result'], saved['records'][0]['result'])
        self.assertFalse(current['human_result_needs_recheck'])
        self.assertEqual(len(current['human_result_history']), 1)
        self.assert_coherent(self.report())

    def test_source_change_invalidates_without_aba_reapplication(self):
        action = self.action('win')
        self.local.set_outcome(action)
        original = deepcopy(self.queue.frames)
        self.queue.frames[1]['sha256'] = 'new-evidence'
        self.local.rebuild()  # Only the existing worker reads/pins queue snapshots.
        with self.assertRaises(StaleOutcome):
            self.local.set_outcome({**action, 'action_id': uuid.uuid4().hex, 'outcome': 'loss'})
        changed = self.report()['records'][0]
        self.assertIsNone(changed['result']['value'])
        self.assertTrue(changed['human_result_needs_recheck'])
        self.assertEqual([e['event_type'] for e in changed['human_result_history']], ['input', 'invalidated'])
        self.assertIn('result', changed['missing'])
        self.assertFalse(self.local.rebuild())
        self.queue.frames = original
        self.local.rebuild()
        self.assertIsNone(self.report()['records'][0]['result']['value'])
        self.assertTrue(self.report()['records'][0]['human_result_needs_recheck'])
        report, changed = self.local.set_outcome(self.action('loss'))
        self.assertTrue(changed)
        self.assertEqual(report['records'][0]['result']['value'], 'loss')
        self.assertFalse(report['records'][0]['human_result_needs_recheck'])
        self.assert_coherent(report)

    def test_disappearing_candidate_retains_history_and_does_not_revive(self):
        saved, _ = self.local.set_outcome(self.action('win', index=1))
        key = saved['records'][1]['record_key']
        original = deepcopy(self.queue.frames)
        self.queue.frames = self.queue.frames[:3]
        self.local.rebuild()
        self.assertEqual(len(self.report()['records']), 1)
        self.assertIsNone(self.repository.db.execute('SELECT 1 FROM match_records WHERE record_key=?', (key,)).fetchone())
        self.assertEqual(self.repository.outcome_history(saved['session_id'], key)[-1]['event_type'], 'invalidated')
        self.queue.frames = original
        self.local.rebuild()
        self.assertTrue(self.report()['records'][1]['human_result_needs_recheck'])
        self.assertIsNone(self.report()['records'][1]['result']['value'])

    def test_regroup_same_candidate_key_invalidates_both_inputs(self):
        self.local.set_outcome(self.action('win'))
        saved, _ = self.local.set_outcome(self.action('loss', index=1))
        second = saved['records'][1]['record_key']
        self.queue.frames[3]['page_hint'] = 'battle'  # Removing the BP boundary merges the candidates.
        self.local.rebuild()
        report = self.report()
        self.assertEqual(len(report['records']), 1)
        first = report['records'][0]
        self.assertEqual(first['record_key'], saved['records'][0]['record_key'])
        self.assertTrue(first['human_result_needs_recheck'])
        self.assertIsNone(first['result']['value'])
        self.assertEqual(self.repository.outcome_history(report['session_id'], second)[-1]['event_type'], 'invalidated')
        self.assert_coherent(report)

    def test_twenty_candidate_eighty_two_frame_shape_isolates_one_click(self):
        self.queue.frames = []
        for index in range(20):
            for page in ['bp'] * (4 if index == 0 else 2) + ['versus', 'battle']:
                self.queue.add(page)
        self.local.rebuild()
        before = self.report()
        self.assertEqual(len(self.queue.frames), 82)
        self.assertEqual(len(before['records']), 20)
        saved, _ = self.local.set_outcome(self.action('win', index=9))
        self.assertEqual([r['result']['value'] for r in saved['records']], [None]*9 + ['win'] + [None]*10)
        for index, record in enumerate(saved['records']):
            self.assertFalse(record['page_coverage']['result'])
            if index != 9:
                self.assertEqual(record, before['records'][index])
        self.assertFalse(saved['history_supplements'])
        self.assert_coherent(saved)

    def test_rebuild_after_projection_loss_retains_human_history(self):
        saved, _ = self.local.set_outcome(self.action('loss'))
        with self.repository.db:
            self.repository.db.execute('DELETE FROM reports')
            self.repository.db.execute('DELETE FROM match_records')
            self.repository.db.execute('DELETE FROM report_revisions')
        self.local.rebuild()
        self.assertEqual(self.report()['records'][0]['result'], saved['records'][0]['result'])
        self.assertEqual(len(self.report()['records'][0]['human_result_history']), 1)

    def test_analysis_stale_and_export_offline_preserves_human_source(self):
        before = self.report()
        context = analysis_context(before)
        self.repository.register_analysis_context(context)
        result = {'context_sha256': context['context_sha256'], 'claims': []}
        self.repository.save_analysis(context, result)
        self.assertIsNotNone(self.repository.current_analysis(before['session_id']))
        saved, _ = self.local.set_outcome(self.action('win'))
        self.assertIsNone(self.repository.current_analysis(before['session_id']))
        self.assertTrue(self.repository.analysis_history(before['session_id'])[0]['report_stale'])
        with self.assertRaisesRegex(ValueError, 'stale'):
            self.repository.save_analysis(context, result)
        target = self.local.export(before['session_id'], self.root / 'snapshot.zip')
        with zipfile.ZipFile(target) as archive:
            html = archive.read('report.html').decode()
            exported = json.loads(archive.read('report.json'))
            exported_context = json.loads(archive.read('analysis-context.json'))
            text = archive.read('report.md').decode()
        self.assertEqual(exported, saved)
        self.assertIsNone(exported['records'][0]['result']['source'])
        self.assertEqual(exported['records'][0]['result']['origin'], 'human_reported')
        self.assertFalse(exported['records'][0]['page_coverage']['result'])
        self.assertIn('胜（人工补录）', html)
        self.assertIn('胜（人工补录）', text)
        self.assertEqual(exported_context['source_report_sha256'], saved['content_sha256'])
        self.assertIsNone(exported_context['matches'][0]['result']['source'])
        self.assertEqual(exported_context['matches'][0]['result']['origin'], 'human_reported')
        self.assertIs(exported_context['matches'][0]['result']['manual_input'], True)
        for forbidden in ('<script', 'data-binding', 'data-endpoint', 'api/manual-outcome', 'http-equiv="refresh"'):
            self.assertNotIn(forbidden, html)
        self.assertEqual(self.report(), saved)

    def test_schema_one_upgrade_retains_reports_and_rejects_future_schema(self):
        legacy = project_session(self.queue.session, self.queue.frames)
        for record in legacy['records']:
            record['revision'] = 1
        legacy['revision'] = 1
        legacy['content_sha256'] = digest(legacy)
        self.repository.close()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('DROP TABLE human_result_events')
            db.execute('DROP TABLE human_result_actions')
            db.execute('UPDATE replay_meta SET version=1')
            db.execute('UPDATE reports SET input_sha=?,content_sha=?,body=?',
                       (digest([VERSION, self.queue.session, self.queue.frames]), legacy['content_sha256'], json.dumps(legacy)))
            db.execute('UPDATE report_revisions SET content_sha=?', (legacy['content_sha256'],))
            for record in legacy['records']:
                db.execute('UPDATE match_records SET content_sha=?,body=? WHERE record_key=?',
                           (record['content_sha256'], json.dumps(record), record['record_key']))
        self.repository = ReplayStore(self.path)
        self.local = LocalReplay(self.queue, self.repository, self.root)
        self.assertEqual(self.report(), legacy, 'additive migration preserves the stored snapshot')
        self.assertEqual(self.repository.db.execute('SELECT version FROM replay_meta').fetchone()[0], 2)
        self.assertTrue(self.local.rebuild())
        self.assertEqual(self.report()['revision'], 2)
        self.assertTrue(self.local.set_outcome(self.action('loss'))[1])
        self.repository.close()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('UPDATE replay_meta SET version=999')
        try:
            with self.assertRaisesRegex(ValueError, 'unsupported'):
                ReplayStore(self.path)
        finally:
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute('UPDATE replay_meta SET version=2')
            self.repository = ReplayStore(self.path)

    def test_render_escapes_untrusted_data_and_no_author_free_text_api(self):
        malicious = '\"><script>alert(1)</script>'
        report = self.report()
        report['records'][0]['record_key'] = malicious
        report['records'][0]['warnings'].append(malicious)
        html = html_report(report, {}, interactive_endpoint='/cap/api/manual-outcome', script_nonce='nonce')
        self.assertNotIn(malicious, html)
        self.assertIn('&lt;script&gt;', html)
        self.assertNotIn('http-equiv="refresh"', html)
        with self.assertRaises(ValueError):
            self.local.set_outcome({**self.action('win'), 'author': 'private author'})
        with self.assertRaises(ValueError):
            self.local.set_outcome({**self.action('win'), 'action_id': malicious})


class OutcomeHTTPTest(OutcomeFixture):
    def setUp(self):
        super().setUp()
        self.server = ReplayServer(self.local, self.root)
        self.port = self.server.start()
        self.route = f'/{self.server.token}/api/manual-outcome'
        self.origin = f'http://127.0.0.1:{self.port}'

    def tearDown(self):
        self.server.stop()
        super().tearDown()

    def request(self, body=None, *, headers=None, route=None, method='POST'):
        connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        try:
            defaults = {'Content-Type': 'application/json', 'Origin': self.origin, 'Sec-Fetch-Site': 'same-origin'}
            if headers:
                defaults.update(headers)
            defaults = {k: v for k, v in defaults.items() if v is not None}
            connection.request(method, route or self.route, body=body, headers=defaults)
            response = connection.getresponse()
            return response.status, response.read(), dict(response.getheaders())
        finally:
            connection.close()

    def test_real_http_valid_retry_clear_and_stale(self):
        old = self.action('loss')
        action = self.action('win')
        status, body, _ = self.request(json.dumps(action))
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)['changed'])
        status, body, _ = self.request(json.dumps(action))
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(body)['changed'])
        self.assertEqual(self.request(json.dumps(old))[0], 409)
        self.assertEqual(self.request(json.dumps(self.action('unknown')))[0], 200)
        self.assertIsNone(self.report()['records'][0]['result']['value'])
        status, body, headers = self.request(method='GET', route=f'/{self.server.token}/')
        html = body.decode()
        self.assertEqual(status, 200)
        self.assertIn('data-outcome="win"', html)
        self.assertIn('data-outcome="loss"', html)
        self.assertIn('仍未知', html)
        self.assertIn(self.route, html)
        self.assertNotIn('http-equiv="refresh"', html)
        self.assertIn("script-src 'nonce-", headers['Content-Security-Policy'])
        self.assertIn('if (!pending && !paused && !retry)', html)
        self.assertIn("response.status === 409", html)

    def test_http_outcome_does_not_read_or_mutate_capture_queue(self):
        before = deepcopy(self.queue.frames)
        action = self.action('win')
        with patch.object(self.queue, 'replay_snapshots', side_effect=AssertionError('POST must not pin/read queue')):
            status, body, _ = self.request(json.dumps(action))
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)['changed'])
        self.assertEqual(self.queue.frames, before)

    def test_real_http_host_origin_capability_json_and_bounds(self):
        before = self.report()
        payload = json.dumps(self.action('win'))
        cases = [({'Host': 'evil.invalid'}, 403), ({'Origin': None}, 403),
            ({'Origin': 'null'}, 403), ({'Origin': 'https://evil.invalid'}, 403),
            ({'Origin': self.origin + '/'}, 403), ({'Sec-Fetch-Site': 'cross-site'}, 403),
            ({'Sec-Fetch-Site': 'same-site'}, 403), ({'Content-Type': 'text/plain'}, 415),
            ({'Content-Type': 'application/json; charset=latin1'}, 415),
            ({'Content-Length': '-1'}, 400), ({'Content-Length': str(MAX_OUTCOME_BODY + 1)}, 413),
            ({'Content-Length': '9' * 100}, 413), ({'Transfer-Encoding': 'chunked'}, 400)]
        for headers, expected in cases:
            with self.subTest(headers=headers):
                self.assertEqual(self.request(payload, headers=headers)[0], expected)
        for route in ('/api/manual-outcome', '/wrong/api/manual-outcome',
                      f'/{self.server.token}/api/control', self.route + '?path=queue.sqlite3'):
            self.assertEqual(self.request(payload, route=route)[0], 404)
        for body in (b'{', b'[]', b'null', b'\xff', json.dumps({**self.action('win'), 'outcome': 'victory'}).encode(),
                     json.dumps({**self.action('win'), 'report_revision': True}).encode()):
            self.assertEqual(self.request(body)[0], 400)
        self.assertEqual(self.request(payload, headers={'Sec-Fetch-Site': None})[0], 200,
                         'older browsers are protected by mandatory exact Origin')
        self.assertEqual(self.report()['revision'], before['revision'] + 1)

    def test_real_http_duplicate_host_missing_length_and_read_timeout(self):
        before = self.report()
        raw_requests = [
            (f'POST {self.route} HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\nHost: evil.invalid\r\n'
             f'Origin: {self.origin}\r\nContent-Type: application/json\r\nContent-Length: 0\r\n\r\n', 403),
            (f'POST {self.route} HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n'
             f'Origin: {self.origin}\r\nContent-Type: application/json\r\n\r\n', 400),
            (f'POST {self.route} HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n'
             f'Origin: {self.origin}\r\nContent-Type: application/json\r\nContent-Length: 50\r\n\r\n{{', 408)]
        with patch('wangchuan_collector.replay_server.REQUEST_TIMEOUT', 0.15):
            for request, expected in raw_requests:
                with socket.create_connection(('127.0.0.1', self.port), timeout=2) as client:
                    client.sendall(request.encode())
                    response = client.recv(4096)
                    self.assertIn(f' {expected} '.encode(), response.split(b'\r\n')[0])
        self.assertEqual(self.report(), before)


if __name__ == '__main__':
    unittest.main()
