"""Portable analysis lifecycle regressions; fake providers, no network or personal data."""
from __future__ import annotations
from copy import deepcopy
import itertools
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from wangchuan_replay.analysis import (KnowledgeFact, analysis_context, prepare_analysis,
                                      run_analysis, validate_analysis)
from wangchuan_replay.records import digest
from wangchuan_replay import identities
from wangchuan_collector.analysis_service import AnalysisService
from wangchuan_collector.local_replay import LocalReplay
from wangchuan_collector.replay_store import ReplayStore


class Knowledge:
    def retrieve(self, query, *, knowledge_version, limit):
        return [KnowledgeFact('reviewed', '条件明确的示例机制', 'source/example', knowledge_version, True),
                KnowledgeFact('draft', '未审草稿', 'source/draft', knowledge_version, False),
                KnowledgeFact('old', '旧版本', 'source/old', 'old', True)]


class Model:
    def __init__(self, during=None):
        self.during, self.calls = during, 0

    def analyze(self, context, facts, *, request_id):
        self.calls += 1
        if self.during:
            self.during()
        claim = {'record_key': context['matches'][0]['record_key'], 'text': '仅用于回归的分析观察',
                 'evidence_frame_ids': [context['matches'][0]['evidence'][0]['frame_id']]}
        if facts:
            claim['knowledge_fact_ids'] = [facts[0].fact_id]
        context['matches'].clear()  # Caller-owned snapshots must survive provider mutation.
        return {'context_sha256': request_id, 'claims': [claim], 'model': 'fake'}


class AnalysisLifecycleTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.repository = ReplayStore(self.root / 'replay.sqlite3')
        self.session = {'id': 'test-session', 'state': 'stopped', 'started_at': '2026-12-08T00:00:00Z',
                        'ended_at': '2026-12-08T00:01:00Z'}
        self.frames = [{'frame_id': 'frame-one', 'session_id': self.session['id'], 'sequence': 1,
            'sha256': 'synthetic-sha', 'captured_at': self.session['started_at'], 'elapsed_ms': 0,
            'path': 'images/local.png', 'page_hint': 'bp', 'released': 0}]
        self.repository.update(self.session, self.frames)
        self.service = AnalysisService(self.repository)

    def tearDown(self):
        self.repository.close()
        self.temp.cleanup()

    def advance(self):
        self.frames.append({**self.frames[0], 'frame_id': 'frame-two', 'sequence': 2, 'page_hint': 'result'})
        self.repository.update(self.session, self.frames)

    def test_knowledge_run_persistence_and_version_selection(self):
        before = self.repository.get(self.session['id'])
        context = self.service.prepare(self.session['id'], knowledge=Knowledge(), knowledge_version='v1', roster_snapshot_id='r1')
        self.assertEqual([f['fact_id'] for f in context['knowledge_facts']], ['reviewed'])
        model = Model()
        outcome = self.service.run(context['context_sha256'], model)
        self.assertFalse(outcome['stale'])
        self.assertFalse(outcome['applied_to_records'])
        self.assertEqual(model.calls, 1)
        saved = self.service.current(self.session['id'], knowledge_version='v1', roster_snapshot_id='r1')
        self.assertEqual(saved['context_sha256'], context['context_sha256'])
        self.assertIsNone(self.service.current(self.session['id']))
        self.assertIsNone(self.service.current(self.session['id'], knowledge_version='v2', roster_snapshot_id='r1'))
        self.assertIsNone(self.service.current(self.session['id'], knowledge_version='v1', roster_snapshot_id='r2'))
        self.assertEqual(self.repository.get(self.session['id']), before)
        self.assertEqual(self.repository.analysis_context(context['context_sha256']), context)
        self.repository.close()
        self.repository = ReplayStore(self.root / 'replay.sqlite3')
        self.service = AnalysisService(self.repository)
        self.assertIsNotNone(self.service.current(self.session['id'], knowledge_version='v1', roster_snapshot_id='r1'))

    def test_knowledge_result_file_uses_registered_context(self):
        context = self.service.prepare(self.session['id'], knowledge=Knowledge(), knowledge_version='v1')
        result = run_analysis(context, Model())
        result.pop('session_id')  # Registry resolves trusted session, not the provider's claim.
        path = self.root / 'model-result.json'
        path.write_text(json.dumps(result), encoding='utf-8')
        local = LocalReplay(SimpleNamespace(directory=self.root), self.repository, self.root)
        self.assertEqual(local.import_analysis(path), {'stored': True, 'applied_to_records': False})
        self.assertIsNotNone(local.analysis_results(self.session['id'], knowledge_version='v1'))

    def test_no_call_for_expired_request_and_explicit_stale_import(self):
        context = self.service.prepare(self.session['id'])
        result = run_analysis(context, Model())
        self.advance()
        model = Model()
        with self.assertRaisesRegex(ValueError, 'report changed'):
            self.service.run(context['context_sha256'], model)
        self.assertEqual(model.calls, 0)
        with self.assertRaisesRegex(ValueError, 'stale'):
            self.service.accept(result)
        self.assertTrue(self.service.accept(result, allow_stale=True)['stale'])
        self.assertIsNone(self.service.current(self.session['id']))
        self.assertTrue(self.repository.analysis_history(self.session['id'])[0]['report_stale'])

    def test_provider_does_not_hold_db_lock_and_inflight_result_is_stale(self):
        context = self.service.prepare(self.session['id'])
        workers = []
        def update_from_other_thread():
            thread = threading.Thread(target=self.advance)
            workers.append(thread)
            thread.start()
            thread.join(timeout=2)
            self.assertFalse(thread.is_alive(), 'provider call must not hold the report DB lock')
        try:
            outcome = self.service.run(context['context_sha256'], Model(update_from_other_thread))
            self.assertTrue(outcome['stale'])
            self.assertIsNone(self.service.current(self.session['id']))
        finally:
            for thread in workers:
                thread.join(timeout=2)

    def test_projection_is_deep_and_omits_local_metadata(self):
        report = self.repository.get(self.session['id'])
        report['records'][0]['lineup']['our'] = [{'name': 'Scholar', 'character_id': 'c1',
            'source': {'frame_id': 'frame-one', 'sha256': 'sha', 'path': '/private/local', 'raw_ocr': 'PrivatePlayer'}}]
        report['records'][0]['result']['note'] = 'PrivatePlayer'
        context = analysis_context(report)
        encoded = json.dumps(context)
        self.assertNotIn('/private/local', encoded)
        self.assertNotIn('PrivatePlayer', encoded)
        self.assertIn('Scholar', encoded)
        context['matches'][0]['lineup']['our'].clear()
        self.assertTrue(report['records'][0]['lineup']['our'])

    def test_bad_model_payloads_and_cross_record_citations_rejected(self):
        context = self.service.prepare(self.session['id'])
        good = run_analysis(context, Model())
        bad = [None, [], {'context_sha256': context['context_sha256'], 'claims': [None]},
               {**good, 'session_id': 'wrong'}, {**good, 'source_report_revision': 999}]
        for key, value in [('evidence_frame_ids', 'frame-one'), ('knowledge_fact_ids', ['unknown']),
                           ('evidence_frame_ids', ['unrelated-frame']), ('text', '')]:
            changed = deepcopy(good)
            changed['claims'][0][key] = value
            bad.append(changed)
        for result in bad:
            with self.subTest(result=result), self.assertRaises(ValueError):
                validate_analysis(result, context)
        forged = deepcopy(context)
        forged['source_report_sha256'] = 'not-a-stored-revision'
        forged.pop('context_sha256')
        forged['context_sha256'] = digest(forged)
        with self.assertRaises(ValueError):
            self.repository.register_analysis_context(forged)
        with self.assertRaises(ValueError):
            self.service.accept({'session_id': self.session['id'], 'context_sha256': 'unknown',
                                 'context': context, 'claims': []})

    def test_old_default_attachment_still_readable_after_additive_schema(self):
        context = analysis_context(self.repository.get(self.session['id']))
        result = {**run_analysis(context, Model()), 'session_id': self.session['id']}
        with self.repository.db:
            self.repository.db.execute('INSERT INTO analysis_results VALUES (?,?)',
                                       (context['context_sha256'], json.dumps(result)))
            self.repository.db.execute('DROP TABLE analysis_outputs')
            self.repository.db.execute('DROP TABLE analysis_contexts')
        self.repository.close()
        self.repository = ReplayStore(self.root / 'replay.sqlite3')
        self.service = AnalysisService(self.repository)
        self.assertEqual(self.service.current(self.session['id']), result)
        self.assertTrue(self.service.accept(result)['stored'])

    def test_multiple_attachments_are_idempotent_without_overwriting_history(self):
        context = self.service.prepare(self.session['id'])
        result = run_analysis(context, Model())
        self.service.accept(result)
        second = {**result, 'model': 'second-model'}
        self.service.accept(second)
        self.service.accept(second)
        self.assertEqual(len(self.repository.analysis_history(self.session['id'])), 2)
        self.assertEqual(self.service.current(self.session['id'])['model'], 'second-model')

    def test_reviewed_knowledge_validation_and_bounded_iteration(self):
        report = self.repository.get(self.session['id'])
        class Provider:
            def __init__(self, facts): self.facts = facts
            def retrieve(self, *args, **kwargs): return self.facts
        with self.assertRaises(ValueError):
            prepare_analysis(report, knowledge=Provider([KnowledgeFact('x', 'text', '', 'v1', True)]), knowledge_version='v1')
        fact = KnowledgeFact('x', 'text', 'source', 'v1', True)
        with self.assertRaises(ValueError):
            prepare_analysis(report, knowledge=Provider([fact, fact]), knowledge_version='v1')
        context = prepare_analysis(report, knowledge=Provider(itertools.repeat(
            KnowledgeFact('draft', 'text', 'source', 'v1', False))), knowledge_version='v1')
        self.assertFalse(context['knowledge_facts'])

    def test_identity_domain_and_cli_compatibility(self):
        from wangchuan.match_records import _identity
        import importlib.util
        tool = Path(__file__).resolve().parents[2] / 'tools/offline/build_player_identities.py'
        spec = importlib.util.spec_from_file_location('identity_cli_compat', tool)
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        self.assertIs(cli.identity_key, identities.identity_key)
        self.assertIs(_identity, identities.identity_key)
        store = identities.empty_store()
        review = {'batch_id': 'batch', 'revision': 1,
            'structured_matches': [{'match_id': 'm', 'our_side': 'left'}],
            'assembled_matches': [{'match_id': 'm', 'players': {'left': {
                'name': 'Alpha', 'server': 'North', 'origin': 'manual', 'confirmed_by': 'human_reviewer',
                'confirmed_at': '2026-12-08T00:00:00Z'}}}]}
        identities.ingest(store, review, 'same-source')
        before = deepcopy(store)
        self.assertEqual(identities.ingest(store, review, 'same-source')['created'], 0)
        self.assertEqual(store, before)
        with self.assertRaises(ValueError):
            identities.ingest(store, review, 'edited-same-revision')


if __name__ == '__main__':
    unittest.main()
