"""Reusable integration checks: no platform network, credentials, or private data."""
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from wangchuan_research.workspace import ResearchWorkspace
from wangchuan_research.providers import CompatibleModelProvider
from wangchuan_replay.records import digest


def fixture():
    fields = {'mode': {'status': 'confirmed', 'value': 'target'},
              'result': {'status': 'confirmed', 'value': {'value': 'win', 'origin': 'human_reported', 'source': None}}}
    for side in ('left', 'right'):
        fields['lineup_' + side] = {'status': 'confirmed', 'value': [{'character_id': 'same', 'name': '共享名士'}]}
    return {'kind': 'match-records', 'schema_version': 1, 'batch_id': 'batch', 'revision': 1,
            'records': [{'batch_id': 'batch', 'match_id': 'm1', 'revision': 1, 'fields': fields,
                         'players': {'left': {'status': 'confirmed', 'value': 'private-player'}},
                         'our_screen_side': 'left', 'missing': ['picks'], 'note': 'private-note'}]}


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.workspace = ResearchWorkspace(self.root / 'research')
        self.source = self.root / 'cases.json'
        self.data = fixture()
        self.source.write_text(json.dumps(self.data), encoding='utf-8')
        self.original = self.source.read_bytes()
        self.workspace.import_cases(self.source)
        self.cid = self.workspace.cases.list_cases()[0]['case_id']

    def tearDown(self):
        self.workspace.close()
        self.temp.cleanup()

    def test_complete_cycle_invalidation_and_portable_export(self):
        w = self.workspace
        self.assertIsNone(w.case_detail(self.cid)['analysis'])
        initial = w.analyze_case(self.cid)
        self.assertFalse(initial['model_used'])
        self.assertIn('人工填报', initial['claims'][0]['text'])
        self.assertEqual(w.analyze_case(self.cid), initial)
        self.assertEqual(len([j for j in w.summary()['jobs'] if j['kind'] == 'analyze']), 1)
        fb = w.add_feedback(self.cid, 'insufficient', '需要补充证据')
        evaluation = w.evaluate(fb['policy_id'])
        self.assertEqual(evaluation['win_rate']['status'], 'unmeasured')
        self.assertIsNone(w.feedback.active)
        w.activate(fb['policy_id'], 'tester')
        self.assertIsNone(w.case_detail(self.cid)['analysis'])
        changed = w.analyze_case(self.cid)
        self.assertNotEqual(changed['context_sha256'], initial['context_sha256'])
        w.rollback('tester')
        self.assertEqual(w.case_detail(self.cid)['analysis'], initial)
        doc = w.import_text(w.source_ids['jiaqi'], 'Example', 'https://example.com/post', '观点仅供参考。')
        w.review(doc['pending_claim_ids'][0], True, 'tester')
        self.assertIsNone(w.case_detail(self.cid)['analysis'])
        w.analyze_case(self.cid)
        output = self.root / 'review.zip'
        w.export_case(self.cid, output)
        with zipfile.ZipFile(output) as archive:
            body = archive.read('review.json').decode()
            payload = json.loads(body)
            self.assertNotIn('private-player', body)
            self.assertNotIn('private-note', body)
            self.assertNotIn('raw_record', body)
            self.assertFalse(payload['analysis']['applied_to_records'])
            manifest = json.loads(archive.read('manifest.json'))
            import hashlib
            for name, sha in manifest['files'].items():
                self.assertEqual(hashlib.sha256(archive.read(name)).hexdigest(), sha)
        self.assertEqual(self.source.read_bytes(), self.original)
        with self.assertRaises(ValueError):
            w.export_case(self.cid, w.directory / 'analysis.sqlite3')

    def test_report_versions_and_unknowns_survive_restart(self):
        w = self.workspace
        first = w.analyze_case(self.cid)
        report = w.case_detail(self.cid)['report']
        self.assertEqual(report['records'][0]['lineup']['our'][0]['character_id'],
                         report['records'][0]['lineup']['opponent'][0]['character_id'])
        self.assertEqual(w.import_cases(self.source)['unchanged'], 1)
        self.assertEqual(w.case_detail(self.cid)['report'], report)
        newer = deepcopy(self.data)
        newer['revision'] = newer['records'][0]['revision'] = 2
        newer['records'][0]['fields']['result']['value']['value'] = 'loss'
        self.source.write_text(json.dumps(newer), encoding='utf-8')
        w.import_cases(self.source)
        self.assertIsNone(w.case_detail(self.cid)['analysis'])
        self.assertEqual(w.case_detail(self.cid)['report']['revision'], 2)
        w.close()
        self.workspace = ResearchWorkspace(self.root / 'research')
        self.assertIsNone(self.workspace.case_detail(self.cid)['analysis'])
        self.assertTrue(self.workspace.reports.analysis_history(report['session_id'])[0]['report_stale'])
        self.assertNotEqual(self.workspace.analyze_case(self.cid)['context_sha256'], first['context_sha256'])

    def test_collector_manual_result_is_preserved_in_offline_analysis(self):
        from wangchuan_research.providers import OfflineProvider
        context = self.workspace._context(self.cid, self.workspace._version())
        context['matches'][0]['result'].update(status='human_reported', value='loss',
                                              origin='human_reported', manual_input=True, source=None)
        result = OfflineProvider().analyze(context, [], request_id='synthetic')
        self.assertIn('结果=loss', result['claims'][0]['text'])
        self.assertIn('人工填报', result['claims'][0]['text'])
        self.assertFalse(result['model_used'])

    def test_missing_tool_and_failed_job_are_not_success(self):
        w = self.workspace
        result = w.sync_source(w.source_ids['jiaqi'])
        self.assertEqual(result['status'], 'tool_unavailable')
        self.assertEqual(w.summary()['jobs'][0]['status'], 'blocked')
        self.assertFalse(w.knowledge.claims())
        with self.assertRaises(ValueError):
            w.add_feedback(self.cid, 'wrong', '尚无分析')
        self.assertEqual(w.summary()['jobs'][0]['status'], 'failed')

    def test_model_response_citations_budget_and_no_persisted_key(self):
        w = self.workspace
        captured, authorizations = [], []
        key = 'unit-test-' + 'header-only'
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                captured.append(body)
                authorizations.append(self.headers.get('Authorization'))
                context = json.loads(body['messages'][1]['content'])
                result = {'context_sha256': context['context_sha256'], 'claims': [{
                    'record_key': context['matches'][0]['record_key'], 'text': '只说明缺项。',
                    'evidence_frame_ids': [], 'knowledge_fact_ids': []}]}
                reply = json.dumps({'choices': [{'message': {'content': json.dumps(result)}}]}).encode()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(reply)
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            endpoint = f'http://127.0.0.1:{server.server_port}/v1'
            result = w.analyze_case(self.cid, endpoint=endpoint, model='mock', api_key=key)
            self.assertTrue(result['model_used'])
            self.assertEqual(captured[0]['max_tokens'], 1800)
            self.assertEqual(authorizations, ['Bearer ' + key])
            for path in w.directory.glob('*.sqlite3*'):
                self.assertNotIn(key.encode(), path.read_bytes())
            encoded = json.dumps(captured)
            self.assertNotIn(key, encoded)
            self.assertNotIn('private-player', encoded)
            self.assertNotIn('private-note', encoded)
            self.assertNotIn(key, json.dumps(w.summary()))
            self.assertEqual(w.analyze_case(self.cid, endpoint=endpoint, model='mock', api_key='other-key'), result)
            self.assertEqual(len(captured), 1)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_response_error_redaction_and_endpoint_validation(self):
        with self.assertRaises(ValueError):
            CompatibleModelProvider('https://key@example.com/v1', 'model', 'secret')
        with self.assertRaises(ValueError):
            CompatibleModelProvider('http://example.com', 'model', 'secret')
        provider = CompatibleModelProvider('http://127.0.0.1:1/v1', 'model', 'secret')
        context = self.workspace._context(self.cid, self.workspace._version())
        with patch('wangchuan_research.providers.build_opener', side_effect=ValueError('secret')):
            with self.assertRaises(RuntimeError) as error:
                provider.analyze(context, [], request_id=context['context_sha256'])
        self.assertNotIn('secret', str(error.exception))


if __name__ == '__main__':
    unittest.main()
