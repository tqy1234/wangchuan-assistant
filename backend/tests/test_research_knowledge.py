"""Offline knowledge/source regressions; stdlib runner, temporary databases only."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import asdict
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from wangchuan_replay.analysis import KnowledgeFact, prepare_analysis
from wangchuan_research.knowledge import KnowledgeStore, MAX_EXTRACTED_CLAIMS
from wangchuan_research.sources import (SourceReadResult, SourceSyncService,
                                       SourceToolUnavailable, register_defaults)


class FakeAdapter:
    def __init__(self, results):
        self.results = results
        self.calls = []

    def read(self, source):
        self.calls.append(source)
        return self.results


class KnowledgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'knowledge.sqlite3'
        self.store = KnowledgeStore(self.path)
        self.source = self.store.register_source('fake', 'author', '离线作者',
                                                  'https://example.test/author', verified=True)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def document(self, text='原文建议：示例阵容需要结合条件判断。', **kwargs):
        return self.store.record_document(self.source, '离线文章',
                                          'https://example.test/article', text, **kwargs)

    def approved(self, text='仅供参考的观点', *, mode='target', game_version='unknown',
                 conditions='', kind='opinion'):
        document = self.document()
        claim = self.store.add_claim(document, text, mode=mode, game_version=game_version,
                                     conditions=conditions, kind=kind)
        self.store.review_claim(claim, True, 'test-reviewer', mode=mode,
                                game_version=game_version)
        return claim

    def facts(self, snapshot):
        return self.store.provider(snapshot).retrieve('post_match_review', knowledge_version=snapshot)

    def test_registration_defaults_are_local_idempotent_and_provenance_explicit(self):
        self.assertEqual(self.source, self.store.register_source('fake', 'author',
                         '离线作者', 'https://example.test/author'))
        ids = register_defaults(self.store)
        self.assertEqual(ids, SourceSyncService(self.store).register_defaults())
        sources = {s['id']: s for s in self.store.sources()}
        self.assertTrue(sources[ids['jiaqi']]['user_verified'])
        self.assertEqual(sources[ids['jiaqi']]['author_id'], '1742446719')
        candidate = sources[ids['butterfly']]
        self.assertEqual((candidate['name'], candidate['author_id']), ('蝴蝶君_', '3734'))
        self.assertEqual(candidate['verification_basis'], 'public_author_link')
        self.assertFalse(candidate['verified'])
        self.assertFalse(candidate['enabled'])
        self.assertEqual(sources[ids['xhs']]['author_id'], 'keyword:忘川金戈,金戈攻略')
        self.assertFalse(sources[ids['xhs']]['verified'])
        self.assertTrue(sources[ids['xhs']]['enabled'])
        self.store.register_source('bilibili', '3734', '蝴蝶君_', candidate['url'], verified=True)
        register_defaults(self.store)
        confirmed = next(s for s in self.store.sources() if s['id'] == candidate['id'])
        self.assertTrue(confirmed['enabled'])
        self.assertTrue(confirmed['user_verified'])
        self.assertEqual(confirmed['verification_basis'], 'user_verified')
        self.assertEqual(self.store.documents(), [])

    def test_document_hash_idempotency_revisions_and_originals_survive(self):
        original = self.document(published_at='2026-12-01')
        self.assertEqual(original, self.document(published_at='2026-12-01'))
        first = self.store.documents()[0]
        claim = self.store.add_claim(original, first['text'])
        self.store.review_claim(claim, True, 'reviewer')
        snapshot = self.store.snapshot()
        old_facts = self.facts(snapshot)
        revision = self.document('新版原文，需重新审核。', published_at='2026-12-02')
        self.assertNotEqual(original, revision)
        documents = self.store.documents()
        self.assertEqual(documents[0], first)
        self.assertEqual(documents[1]['previous_document_id'], original)
        self.assertEqual(documents[1]['source_id'], self.source)
        self.assertNotEqual(documents[0]['content_hash'], documents[1]['content_hash'])
        new_claim = self.store.extract_claims(revision)[0]
        self.assertEqual(new_claim['status'], 'pending')
        self.assertEqual(self.store.claims('approved')[0]['reviews'][0]['reviewer'], 'reviewer')
        self.assertEqual(self.facts(snapshot), old_facts)

    def test_metadata_restrictions_and_blank_text_never_produce_claims(self):
        for status in ('metadata_only', 'restricted', 'tool_unavailable', 'error'):
            document = self.document('此处的错误或受限信息不能生成知识', status=status)
            self.assertEqual(self.store.extract_claims(document), [])
            with self.assertRaises(ValueError):
                self.store.add_claim(document, '伪知识')
        blank = self.document(None)
        self.assertEqual(next(d for d in self.store.documents() if d['id'] == blank)['status'], 'metadata_only')
        self.assertEqual(self.store.extract_claims(blank), [])
        self.assertEqual(self.store.claims(), [])
        self.assertEqual(self.store.snapshots(), [])
        success = self.document('可读原文')
        self.assertNotEqual(success, blank)
        self.assertEqual(len(self.store.extract_claims(success)), 1)
        self.assertTrue(all(not d['text'] for d in self.store.documents()[:-1]))

    def test_extraction_is_bounded_verbatim_pending_and_idempotent(self):
        paragraphs = ['示例原文段落 %d：只作为观点提案。' % i for i in range(20)]
        paragraphs[0] += '补充条件。' * 50
        document = self.document('\n\n'.join(paragraphs))
        claims = self.store.extract_claims(document)
        self.assertEqual(len(claims), MAX_EXTRACTED_CLAIMS)
        for index, claim in enumerate(claims):
            self.assertEqual(claim['text'], paragraphs[index])
            self.assertLessEqual(len(claim['summary']), 160)
            self.assertEqual(claim['kind'], 'opinion')
            self.assertEqual(claim['game_version'], 'unknown')
            self.assertEqual(claim['status'], 'pending')
            self.assertEqual(claim['source_url'], 'https://example.test/article')
            self.assertEqual(claim['source_title'], '离线文章')
        self.assertNotEqual(claims[0]['summary'], claims[0]['text'])
        self.assertEqual([c['id'] for c in claims],
                         [c['id'] for c in self.store.extract_claims(document)])
        self.store.review_claim(claims[0]['id'], True, 'reviewer', game_version='v1')
        remaining = self.store.extract_claims(document)
        self.assertEqual(len(remaining), MAX_EXTRACTED_CLAIMS - 1)
        self.assertEqual(len(self.store.claims()), MAX_EXTRACTED_CLAIMS)
        self.assertEqual(self.store.claims('approved')[0]['game_version'], 'v1')
        # Do not remove the qualifiers of an oversized paragraph by truncation.
        long_document = self.document('长' * 2100 + '\n\n完整的短段落')
        self.assertEqual([c['text'] for c in self.store.extract_claims(long_document)], ['完整的短段落'])

    def test_review_requires_named_reviewer_and_preserves_all_decisions(self):
        document = self.document()
        text = '  原始文本及空白必须保留  '
        claim = self.store.add_claim(document, text, conditions='原条件')
        for reviewer in ('', '  ', None):
            with self.assertRaises(ValueError):
                self.store.review_claim(claim, True, reviewer)
        with self.assertRaises(TypeError):
            self.store.review_claim(claim, True)
        self.assertEqual(self.store.claims()[0]['status'], 'pending')
        self.assertIsNone(self.store.review_claim(claim, True, 'alice', game_version='v1'))
        before = self.store.claims()[0]
        self.assertEqual(before['conditions'], '原条件')
        self.assertEqual(before['text'], text)
        snapshot = self.store.snapshot(game_version='v1')
        old = self.facts(snapshot)
        provider = self.store.provider(snapshot)
        self.store.review_claim(claim, False, 'bob', mode='other', game_version='v2', conditions='新条件')
        after = self.store.claims()[0]
        self.assertEqual(after['text'], text)
        self.assertEqual(after['summary'], before['summary'])
        self.assertEqual(after['status'], 'rejected')
        self.assertEqual([r['reviewer'] for r in after['reviews']], ['alice', 'bob'])
        self.assertEqual(after['reviews'][0], before['reviews'][0])
        self.assertEqual(self.facts(snapshot), old)
        self.assertEqual(provider.retrieve('', knowledge_version=snapshot), old)
        self.assertEqual(self.facts(self.store.snapshot(game_version='v1')), [])

    def test_snapshot_mode_version_and_strict_mechanic_eligibility(self):
        opinion = self.approved('跨版本观点')
        valid = self.approved('有条件的机制', kind='mechanic', game_version='v1', conditions='仅示例条件成立时')
        self.approved('缺条件机制', kind='mechanic', game_version='v1')
        self.approved('未知条件机制', kind='mechanic', game_version='v1', conditions='unknown')
        self.approved('未知版本机制', kind='mechanic', conditions='某条件')
        self.approved('跨模式机制', kind='mechanic', mode='all', game_version='v1', conditions='某条件')
        other_mode = self.approved('其它模式观点', mode='other', game_version='v1')
        other_version = self.approved('其它版本观点', game_version='v2')
        all_modes = self.approved('通用观点', mode='all', game_version='v1')
        self.store.add_claim(self.document(), '未审核提案', game_version='v1')
        snapshot = self.store.snapshot(game_version='v1')
        facts = self.facts(snapshot)
        self.assertEqual({f.fact_id for f in facts}, {opinion, valid, all_modes})
        warning = next(f.text for f in facts if f.fact_id == opinion)
        self.assertIn('版本未知', warning)
        self.assertIn('非机制硬规则', warning)
        self.assertIn('仅示例条件成立时', next(f.text for f in facts if f.fact_id == valid))
        self.assertEqual({f.fact_id for f in self.facts(self.store.snapshot())}, {opinion})
        self.assertEqual({f.fact_id for f in self.facts(self.store.snapshot(game_version='v2'))},
                         {opinion, other_version})
        self.assertEqual({f.fact_id for f in self.facts(self.store.snapshot(mode='other', game_version='v1'))},
                         {other_mode, all_modes})
        row = next(s for s in self.store.snapshots() if s['snapshot_id'] == snapshot)
        self.assertEqual((row['count'], row['mode'], row['game_version']), (3, 'target', 'v1'))
        self.assertTrue(row['created_at'])

    def test_provider_contract_terms_cap_and_analysis_integration(self):
        for i in range(12):
            self.approved(f'观点{i}：' + ('关键词阵容' if i % 2 else '另一建议'))
        snapshot = self.store.snapshot()
        self.assertEqual(self.store.snapshots()[0]['count'], 12)
        provider = self.store.provider(snapshot)
        self.assertEqual(provider.version, snapshot)
        facts = provider.retrieve('post_match_review', knowledge_version=snapshot, limit=100)
        self.assertEqual(len(facts), 8)
        self.assertTrue(all(isinstance(f, KnowledgeFact) and f.reviewed is True and
                            f.version == snapshot and f.source == 'https://example.test/article' for f in facts))
        self.assertEqual(provider.retrieve('', knowledge_version='other'), [])
        self.assertEqual(provider.retrieve('', knowledge_version=snapshot, limit=0), [])
        filtered = self.store.provider(snapshot, terms=['关键词']).retrieve('', knowledge_version=snapshot)
        self.assertEqual(len(filtered), 6)
        self.assertTrue(all('关键词' in f.text for f in filtered))
        self.assertEqual(self.store.provider(snapshot, terms='无匹配').retrieve('', knowledge_version=snapshot), [])
        query = provider.retrieve('关键词', knowledge_version=snapshot, limit=2)
        self.assertTrue(all('关键词' in f.text for f in query))
        with self.assertRaises(ValueError):
            provider.retrieve('', knowledge_version=snapshot, limit=-1)
        with self.assertRaises(KeyError):
            self.store.provider('missing')
        report = {'session_id': 'offline', 'revision': 1, 'content_sha256': 'fixture', 'records': []}
        context = prepare_analysis(report, knowledge=provider, knowledge_version=snapshot)
        self.assertEqual(context['knowledge_facts'], [asdict(f) for f in facts])
        facts.clear()
        self.assertEqual(len(provider.retrieve('', knowledge_version=snapshot)), 8)

    def test_restart_close_and_detached_provider(self):
        claim = self.approved('重启后仍在的观点')
        snapshot = self.store.snapshot()
        before = (self.store.sources(), self.store.documents(), self.store.claims(), self.store.snapshots())
        provider = self.store.provider(snapshot)
        self.store.close()
        self.store.close()
        with self.assertRaises(RuntimeError):
            self.store.claims()
        self.assertEqual(provider.retrieve('', knowledge_version=snapshot)[0].fact_id, claim)
        self.store = KnowledgeStore(self.path)
        self.assertEqual((self.store.sources(), self.store.documents(), self.store.claims(), self.store.snapshots()), before)
        self.assertEqual(self.facts(snapshot), provider.retrieve('', knowledge_version=snapshot))
        self.assertEqual(self.store._db.execute('PRAGMA journal_mode').fetchone()[0], 'wal')
        self.assertGreaterEqual(self.store._db.execute('PRAGMA busy_timeout').fetchone()[0], 5000)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
        with KnowledgeStore(':memory:') as memory:
            self.assertEqual(memory.sources(), [])
        with self.assertRaises(RuntimeError):
            memory.sources()

    def test_threads_and_independent_connections_preserve_idempotency(self):
        second = KnowledgeStore(self.path)
        def insert(index):
            store = self.store if index % 2 else second
            source = store.register_source('fake', 'concurrent', '并发来源', 'https://example.test/c')
            document = store.record_document(source, '并发文章', 'https://example.test/c/1', '并发原文')
            claim = store.add_claim(document, '并发原文')
            return source, document, claim
        try:
            with ThreadPoolExecutor(max_workers=6) as executor:
                outcomes = list(executor.map(insert, range(24)))
            self.assertEqual(len(set(outcomes)), 1)
            self.assertEqual(len(self.store.documents()), 1)
            self.assertEqual(len(self.store.claims()), 1)
        finally:
            second.close()

    def test_unknown_ids_and_bad_inputs_do_not_create_records(self):
        with self.assertRaises(KeyError):
            self.store.record_document('missing', '文章', 'https://example.test/1', '正文')
        with self.assertRaises(KeyError):
            self.store.add_claim('missing', '提案')
        with self.assertRaises(KeyError):
            self.store.extract_claims('missing')
        with self.assertRaises(KeyError):
            self.store.review_claim('missing', True, 'reviewer')
        with self.assertRaises(ValueError):
            self.store.record_document(self.source, '文章', 'url', '正文', status='fake_success')
        document = self.document()
        for kwargs in ({'text': ''}, {'text': '提案', 'kind': 'fake_mechanic'},
                       {'text': '提案', 'conditions': None}):
            with self.assertRaises(ValueError):
                self.store.add_claim(document, **kwargs)
        self.assertEqual(self.store.claims(), [])

    def test_revision_supersede_excludes_old_mechanic_hard_rules(self):
        url = 'https://example.test/counter'
        old = self.store.record_document(self.source, '旧稿', url, 'X克制Y')
        new = self.store.record_document(self.source, '新稿', url, '撤回，X不再克制Y')
        self.assertEqual(self.store.documents()[1]['previous_document_id'], old)
        old_claim = self.store.add_claim(old, 'X克制Y', mode='target', game_version='v1',
                                         conditions='对战时', kind='mechanic')
        new_claim = self.store.add_claim(new, '撤回，X不再克制Y', mode='target', game_version='v1',
                                         conditions='对战时', kind='mechanic')
        self.store.review_claim(old_claim, True, 'reviewer', mode='target', game_version='v1',
                                conditions='对战时')
        self.store.review_claim(new_claim, True, 'reviewer', mode='target', game_version='v1',
                                conditions='对战时')
        for extracted in self.store.extract_claims(old):
            self.store.review_claim(extracted['id'], True, 'reviewer', mode='target',
                                    game_version='v1', conditions='对战时')
        snapshot = self.store.snapshot(mode='target', game_version='v1')
        facts = self.facts(snapshot)
        hard = [f.text for f in facts if f.text.startswith('[已审核机制]')]
        soft = [f.text for f in facts if f.text.startswith('[观点提示')]
        self.assertEqual(len(hard), 1)
        self.assertIn('撤回，X不再克制Y', hard[0])
        self.assertTrue(all('X克制Y' not in text or '不再' in text for text in hard))
        self.assertTrue(all('X克制Y' not in text or '不再' in text for text in soft))
        statuses = {c['id']: c['status'] for c in self.store.claims()}
        self.assertEqual(statuses[old_claim], 'superseded')
        self.assertEqual(statuses[new_claim], 'approved')
        self.assertTrue(all(c['status'] == 'superseded'
                            for c in self.store.claims() if c['document_id'] == old))

    def test_conflicting_mechanics_from_live_sources_are_not_hard_rules(self):
        first = self.store.record_document(self.source, '来源甲', 'https://example.test/a', 'X克制Y')
        second = self.store.record_document(self.source, '来源乙', 'https://example.test/b',
                                           '撤回，X不再克制Y')
        left = self.store.add_claim(first, 'X克制Y', game_version='v1', conditions='对战时',
                                    kind='mechanic')
        right = self.store.add_claim(second, '撤回，X不再克制Y', game_version='v1',
                                     conditions='对战时', kind='mechanic')
        self.store.review_claim(left, True, 'reviewer', game_version='v1', conditions='对战时')
        self.store.review_claim(right, True, 'reviewer', game_version='v1', conditions='对战时')
        snapshot = self.store.snapshot(game_version='v1')
        self.assertEqual(self.facts(snapshot), [])
        statuses = {c['id']: c['status'] for c in self.store.claims()}
        self.assertEqual(statuses[left], 'conflict')
        self.assertEqual(statuses[right], 'conflict')

    def test_identical_opinions_merge_provenance_across_sources(self):
        first = self.store.record_document(self.source, '甲文', 'https://example.test/op-a',
                                           '示例阵容需要结合条件判断。')
        second = self.store.record_document(self.source, '乙文', 'https://example.test/op-b',
                                           '示例阵容需要结合条件判断。')
        text = '同一观点应合并出处'
        left = self.store.add_claim(first, text, game_version='v1')
        right = self.store.add_claim(second, text, game_version='v1')
        self.store.review_claim(left, True, 'reviewer', game_version='v1')
        self.store.review_claim(right, True, 'reviewer', game_version='v1')
        snapshot = self.store.snapshot(game_version='v1')
        facts = self.facts(snapshot)
        self.assertEqual(len(facts), 1)
        self.assertIn('出处：', facts[0].text)
        self.assertIn('https://example.test/op-a', facts[0].text)
        self.assertIn('https://example.test/op-b', facts[0].text)
        self.assertIn('非机制硬规则', facts[0].text)

    def test_review_can_promote_opinion_to_mechanic(self):
        document = self.document('可标为机制的摘录')
        claim = self.store.add_claim(document, '可标为机制的摘录', kind='opinion')
        self.store.review_claim(claim, True, 'reviewer', mode='target', game_version='v1',
                                conditions='仅示例条件成立时', kind='mechanic')
        row = self.store.claims()[0]
        self.assertEqual(row['kind'], 'mechanic')
        self.assertEqual(row['status'], 'approved')
        facts = self.facts(self.store.snapshot(game_version='v1'))
        self.assertEqual(len(facts), 1)
        self.assertTrue(facts[0].text.startswith('[已审核机制]'))



    def test_failed_or_metadata_reads_do_not_supersede_reviewed_mechanics(self):
        url = 'https://example.test/resync'
        document = self.store.record_document(self.source, '稿', url, 'X克制Y')
        claim = self.store.add_claim(document, 'X克制Y', game_version='v1', conditions='对战时',
                                     kind='mechanic')
        self.store.review_claim(claim, True, 'reviewer', game_version='v1', conditions='对战时')
        for status in ('restricted', 'error', 'tool_unavailable', 'metadata_only'):
            self.store.record_document(self.source, '读取失败', url, '错误消息', status=status)
        facts = self.facts(self.store.snapshot(game_version='v1'))
        self.assertEqual(len(facts), 1)
        self.assertTrue(facts[0].text.startswith('[已审核机制]'))
        self.assertEqual(self.store.claims()[0]['status'], 'approved')

    def test_repeated_older_text_keeps_its_claims_and_restores_human_approval(self):
        url = 'https://example.test/repeat'
        first = self.store.record_document(self.source, '标题一', url, 'X克制Y', published_at='1')
        claim = self.store.add_claim(first, 'X克制Y', game_version='v1', conditions='对战时',
                                     kind='mechanic')
        self.store.review_claim(claim, True, 'reviewer', game_version='v1', conditions='对战时')
        # Same text, new title: a new row, but not a new text revision.
        repeat = self.store.record_document(self.source, '标题二', url, 'X克制Y', published_at='1')
        self.assertNotEqual(first, repeat)
        self.assertEqual(len(self.facts(self.store.snapshot(game_version='v1'))), 1)
        # A real text change supersedes, and reverting to the old text restores the approval.
        retraction = self.store.record_document(self.source, '标题三', url, '撤回，X不再克制Y',
                                               published_at='2')
        withdrawn = self.store.add_claim(retraction, '撤回，X不再克制Y', game_version='v1',
                                         conditions='对战时', kind='mechanic')
        self.store.review_claim(withdrawn, True, 'reviewer', game_version='v1', conditions='对战时')
        facts = self.facts(self.store.snapshot(game_version='v1'))
        self.assertEqual([f.text.split('\n')[-1] for f in facts], ['撤回，X不再克制Y'])
        self.store.record_document(self.source, '标题一', url, 'X克制Y', published_at='3')
        facts = self.facts(self.store.snapshot(game_version='v1'))
        self.assertEqual([f.text.split('\n')[-1] for f in facts], ['X克制Y'])
        statuses = {c['id']: c['status'] for c in self.store.claims()}
        self.assertEqual((statuses[claim], statuses[withdrawn]), ('approved', 'superseded'))


class SourceSyncTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = KnowledgeStore(Path(self.temp.name) / 'sources.sqlite3')
        self.source = self.store.register_source('fake', 'author', '假来源',
                                                  'https://example.test/source', verified=True)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_unbounded_adapter_results_are_rejected_without_extracting(self):
        from itertools import repeat
        adapter = FakeAdapter(repeat(SourceReadResult('success', text='不应无限入库')))
        result = SourceSyncService(self.store, {'fake': adapter}).sync(self.source)
        self.assertEqual(result['status'], 'error')
        self.assertEqual(self.store.claims(), [])
        self.assertEqual(self.store.documents()[0]['text'], '')
        with self.assertRaises(ValueError):
            self.store.record_document(self.source, 'large', 'url', 'x' * (1024 * 1024 + 1))

    def test_missing_tools_and_inert_jobs_do_not_read_or_generate_knowledge(self):
        service = SourceSyncService(self.store)
        result = service.sync(self.source)
        self.assertEqual(result['status'], 'tool_unavailable')
        self.assertEqual(self.store.documents()[0]['status'], 'tool_unavailable')
        self.assertEqual(result['pending_claim_ids'], [])
        self.assertEqual(result['document_ids'], service.sync(self.source)['document_ids'])
        fake = FakeAdapter(SourceReadResult('success', text='原文'))
        configured = SourceSyncService(self.store, {'fake': fake})
        self.assertEqual(configured.job_spec(self.source, interval_seconds=60), {
            'source_id': self.source, 'interval_seconds': 60, 'enabled': False, 'operation': 'sync'})
        self.assertEqual(fake.calls, [])
        with self.assertRaises(ValueError):
            configured.job_spec(self.source, interval_seconds=0)
        with self.assertRaises(KeyError):
            service.sync('missing')
        self.assertEqual(self.store.claims(), [])

    def test_fake_text_sync_creates_pending_claims_and_preserves_review(self):
        fake = FakeAdapter([SourceReadResult('success', '假文章', 'https://example.test/read',
                                            '第一段原文\n\n第二段原文', '2026-12-08')])
        service = SourceSyncService(self.store, {'fake': fake})
        first = service.sync(self.source)
        self.assertEqual(first['status'], 'success')
        self.assertEqual(len(first['pending_claim_ids']), 2)
        self.assertEqual(fake.calls[0]['id'], self.source)
        self.assertEqual(first, service.sync(self.source))
        claim = first['pending_claim_ids'][0]
        self.store.review_claim(claim, True, 'human')
        self.assertEqual(len(service.sync(self.source)['pending_claim_ids']), 1)
        self.assertEqual(len(self.store.claims('approved')), 1)
        self.assertEqual(len(self.store.documents()), 1)

    def test_restricted_empty_and_metadata_records_are_not_success(self):
        for result in (SourceReadResult('restricted', text='访问受限'),
                       SourceReadResult('metadata_only', text='只有标题'),
                       SourceReadResult('success'), SourceReadResult('success', text='  ')):
            service = SourceSyncService(self.store, {'fake': FakeAdapter(result)})
            outcome = service.sync(self.source)
            self.assertNotEqual(outcome['status'], 'success')
            self.assertEqual(outcome['pending_claim_ids'], [])
        self.assertEqual(self.store.claims(), [])
        self.assertTrue(all(not d['text'] for d in self.store.documents()))
        empty = SourceSyncService(self.store, {'fake': FakeAdapter([])}).sync(self.source)
        self.assertEqual(empty['status'], 'metadata_only')

    def test_candidate_source_cannot_invoke_adapter(self):
        defaults = register_defaults(self.store)
        fake = FakeAdapter(SourceReadResult('success', text='不应被调用'))
        service = SourceSyncService(self.store, {'bilibili': fake})
        result = service.sync(defaults['butterfly'])
        self.assertEqual(result['status'], 'metadata_only')
        self.assertIn('source_unverified', result['detail'])
        self.assertEqual(fake.calls, [])
        self.assertEqual(service.sync(defaults['jiaqi'])['status'], 'success')
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(service.sync(defaults['xhs'])['status'], 'tool_unavailable')

    def test_tool_errors_and_mixed_outcomes_are_explicit(self):
        class MissingTool:
            def read(self, source):
                raise SourceToolUnavailable('text tool absent')
        service = SourceSyncService(self.store, {'fake': MissingTool()})
        self.assertEqual(service.sync(self.source)['status'], 'tool_unavailable')
        class Broken:
            def read(self, source):
                raise RuntimeError('opaque failure')
        self.assertEqual(SourceSyncService(self.store, {'fake': Broken()}).sync(self.source)['status'], 'error')
        for invalid in ([{'text': 'invalid'}], [SourceReadResult('success', text=b'media')],
                        [SourceReadResult('invalid')], [SourceReadResult('success', detail=None)]):
            bad = SourceSyncService(self.store, {'fake': FakeAdapter(invalid)})
            self.assertEqual(bad.sync(self.source)['status'], 'error')
        fake = FakeAdapter([SourceReadResult('success', '可读', 'https://example.test/1', '原文'),
                            SourceReadResult('restricted', '受限', 'https://example.test/2', '限制消息')])
        result = SourceSyncService(self.store, {'fake': fake}).sync(self.source)
        self.assertEqual(result['status'], 'partial_success')
        self.assertEqual(len(result['document_ids']), 2)
        self.assertEqual(len(result['pending_claim_ids']), 1)

    def test_import_and_prototype_work_without_numpy_http_or_gui(self):
        source_root = str(Path(__file__).resolve().parents[1] / 'src')
        code = '''
import importlib.abc
import sys
sys.path.insert(0, sys.argv[1])
class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in {'numpy', 'requests', 'httpx', 'urllib', 'http',
                                      'tkinter', 'PySide6', 'PyQt6'}:
            raise AssertionError('forbidden import: ' + fullname)
sys.meta_path.insert(0, Block())
from wangchuan_research.knowledge import KnowledgeStore
from wangchuan_research.sources import SourceSyncService, register_defaults
with KnowledgeStore(':memory:') as store:
    defaults = register_defaults(store)
    assert SourceSyncService(store).sync(defaults['jiaqi'])['status'] == 'tool_unavailable'
    sid = store.snapshot()
    assert store.provider(sid).retrieve('', knowledge_version=sid) == []
'''
        result = subprocess.run([sys.executable, '-I', '-B', '-c', code, source_root],
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
