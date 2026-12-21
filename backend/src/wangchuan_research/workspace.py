"""Research application service, independent of MuMu and the capture queue.

The GUI owns worker threads. Durable jobs record completion/interruption, but
never automatically replay a paid model call after a restart.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import os
import tempfile
import threading
from datetime import datetime, timezone
from uuid import uuid4
import zipfile

from wangchuan_collector.analysis_service import AnalysisService
from wangchuan_collector.replay_store import ReplayStore
from wangchuan_replay.records import digest
from .cases import CaseStore, _SQLiteStore, _json
from .collector_cases import report_packet
from .feedback import FeedbackStore
from .knowledge import KnowledgeStore
from .providers import OfflineProvider, CompatibleModelProvider
from .sources import SourceSyncService, register_defaults


class ResearchWorkspace:
    def __init__(self, directory, *, adapters=None):
        self.active_role = self.active_collector = None
        self._collector = None
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.knowledge = KnowledgeStore(self.directory / 'knowledge.sqlite3')
        self.cases = CaseStore(self.directory / 'cases.sqlite3')
        self.feedback = FeedbackStore(self.directory / 'feedback.sqlite3')
        self.reports = ReplayStore(self.directory / 'analysis.sqlite3')
        self.analysis = AnalysisService(self.reports)
        self.jobs = _SQLiteStore(self.directory / 'jobs.sqlite3')
        self.sources = SourceSyncService(self.knowledge, adapters)
        self.source_ids = register_defaults(self.knowledge)
        self._state_lock = threading.RLock()
        self._vision_job_lock = threading.Lock()
        with self.jobs._transaction() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, job_key TEXT UNIQUE NOT NULL, kind TEXT NOT NULL,
                status TEXT NOT NULL, result TEXT, error TEXT)''')
            db.execute('CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
            db.execute("UPDATE jobs SET status='interrupted',error='程序关闭时未完成；不会自动重试' WHERE status='running'")

    def close(self):
        for store in (self.jobs, self.reports, self.feedback, self.cases, self.knowledge):
            store.close()

    def _setting(self, key, default=None):
        with self.jobs._transaction() as db:
            row = db.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
        return json.loads(row['value']) if row else default

    def _set(self, key, value):
        with self.jobs._transaction() as db:
            db.execute('INSERT OR REPLACE INTO settings VALUES (?,?)', (key, _json(value)))

    def _settings_with_prefix(self, prefix):
        with self.jobs._transaction() as db:
            rows = db.execute('SELECT key,value FROM settings WHERE key LIKE ?', (prefix + '%',)).fetchall()
        return [(row['key'], json.loads(row['value'])) for row in rows]

    def weekly_report(self, start_date, role_id, *, store=None, collector_id=None):
        from .weekly import weekly_report
        return weekly_report(self, start_date, role_id, store=store, collector_id=collector_id)

    def set_active_role(self, role_id, *, collector_id=None):
        self.active_role, self.active_collector = role_id, collector_id

    def role_cases(self):
        rows = []
        for item in self.cases.list_cases():
            raw = self.cases.get(item['case_id'])['raw_record']
            if (raw.get('role_id') == self.active_role and
                    (not self.active_collector or raw.get('collector_id') == self.active_collector)):
                rows.append(item)
        return rows

    def attach_collector(self, store):
        self._collector = store

    def _local_claim(self, session_id, collector_id):
        if self._collector is not None and collector_id == self._collector.collector_id:
            return self._collector.latest_claim(session_id)
        return None

    def refresh_bp_claim(self, session_id):
        """Only the collector can change ownership, and only for verified legacy clips."""
        key = 'bp-analysis:' + session_id
        with self._state_lock:
            entry = self._setting(key)
            if not entry:
                return None
            claim = self._local_claim(session_id, entry.get('collector_id'))
            if claim and claim['revision'] != entry.get('claim_revision'):
                entry = {k: entry[k] for k in ('session_id', 'collector_id', 'manifest_sha256',
                         'frame_count', 'frames', 'received', 'created_at') if k in entry}
                entry.update(role_id=claim['role_id'], claim_revision=claim['revision'],
                             status='needs_review', missing=['case', 'battle_version_id', 'reviewed_fields'])
                self._set(key, entry)
            return entry

    def register_bp_clip(self, session_id, *, frame_count, manifest_sha256=None,
                         collector_id=None, role_id=None, frames=None, received=False):
        """Put a sealed BP clip in the local analysis inbox.

        This stores only the clip identity and integrity metadata. A clip is not an
        analysed case until a reviewer explicitly binds it to an audited case.
        """
        if not isinstance(session_id, str) or not session_id.strip() or len(session_id) > 128:
            raise ValueError('BP 片段编号无效')
        if type(frame_count) is not int or frame_count < 0:
            raise ValueError('BP 帧数无效')
        if manifest_sha256 is not None and (
                not isinstance(manifest_sha256, str) or len(manifest_sha256) != 64
                or any(c not in '0123456789abcdef' for c in manifest_sha256)):
            raise ValueError('BP 清单摘要无效')
        if collector_id is not None and (not isinstance(collector_id, str) or len(collector_id) > 128):
            raise ValueError('采集设备编号无效')
        evidence = [{k: f[k] for k in ('frame_id', 'sequence', 'captured_at', 'elapsed_ms',
                                       'image_sha256', 'sha256') if k in f} for f in frames or []]
        if frames is not None and len(evidence) != frame_count:
            raise ValueError('BP 帧数与证据不一致')
        key = 'bp-analysis:' + session_id
        claim = self._local_claim(session_id, collector_id)
        if claim and claim['role_id'] != role_id:
            raise ValueError('旧片段认领已变化，请重新选择')
        prior = self.refresh_bp_claim(session_id)
        if prior and (prior.get('collector_id'), prior.get('role_id')) != (collector_id, role_id):
            raise ValueError('BP 片段来源设备或角色冲突')
        if prior and prior.get('manifest_sha256') == manifest_sha256 and prior.get('frame_count') == frame_count:
            if evidence and prior.get('frames') and prior['frames'] != evidence:
                raise ValueError('BP 片段证据冲突')
            if (received and not prior.get('received')) or (evidence and not prior.get('frames')):
                prior.update(received=received or prior.get('received', False), frames=evidence or prior.get('frames', []))
                self._set(key, prior)
            return deepcopy(prior)
        entry = dict(session_id=session_id, frame_count=frame_count, frames=evidence, received=received,
                     manifest_sha256=manifest_sha256, collector_id=collector_id, role_id=role_id,
                     status='needs_review', missing=['case', 'battle_version_id', 'reviewed_fields'],
                     created_at=datetime.now(timezone.utc).isoformat())
        if claim:
            entry['claim_revision'] = claim['revision']
        self._set(key, entry)
        return deepcopy(entry)

    def list_bp_analysis_entries(self):
        entries = [value for _, value in self._settings_with_prefix('bp-analysis:')]
        if self._collector is not None:
            entries = [self.refresh_bp_claim(e['session_id']) for e in entries]
        return sorted(entries, key=lambda row: (row.get('created_at', ''), row.get('session_id', '')), reverse=True)

    def _bp_entry(self, session_id):
        entry = self.refresh_bp_claim(str(session_id))
        if not entry:
            raise ValueError('BP 片段尚未登记待分析')
        return entry

    def _check_binding(self, entry, raw):
        if not any((self.active_role, self.active_collector, entry.get('collector_id'),
                    entry.get('role_id'), raw.get('role_id'), raw.get('collector_id'),
                    raw.get('session_id'), entry.get('frames'))):
            return  # Unscoped, offline legacy workbench fixtures.
        if (not entry.get('role_id') or not entry.get('collector_id')
                or entry['role_id'] != raw.get('role_id') or entry['collector_id'] != raw.get('collector_id')
                or self.active_role and self.active_role != entry['role_id']
                or self.active_collector and self.active_collector != entry['collector_id']):
            raise ValueError('请核对片段与案例的来源设备和角色')
        def hashes(frames):
            return {f.get('image_sha256') or f.get('sha256') for f in frames} - {None, ''}
        if not (hashes(entry.get('frames', [])) & hashes(raw.get('source_frames', []))):
            raise ValueError('片段与案例缺少共同画面证据，请先核对')

    def bind_bp_clip(self, session_id, case_id, *, expected_revision, include_history=False):
        """Bind a clip only after Coach has accepted the audited case scope."""
        from .coach import Coach
        entry = self._bp_entry(session_id)
        case = self.cases.get(case_id)
        if case['revision'] != expected_revision:
            raise ValueError('案例修订已变化，请重新核对')
        self._check_binding(entry, case['raw_record'])
        proof = self._setting(f'coach-confirm:{case_id}:{expected_revision}', {})
        preview = Coach(self).preview(case_id, server=proof.get('server', '国服'), include_history=include_history)
        entry.pop('analysis', None)
        entry.update(include_history=include_history, server=proof.get('server', '国服'))
        missing = list(preview.get('missing', []))
        complete = preview['ready'] and not missing
        if not complete and 'reviewed_fields' not in missing:
            missing.append('reviewed_fields')
        entry.update(case_id=case_id, case_revision=expected_revision,
                     missing=[] if complete else missing,
                     battle_version_id=preview.get('version', {}).get('version_id'))
        entry['status'] = 'ready' if complete else 'needs_review'
        entry.setdefault('bindings', {})[case_id] = dict(revision=expected_revision, reviewed=complete)
        if complete:
            entry['context_sha256'] = preview['context_sha256']
        else:
            entry.pop('context_sha256', None)
        self._set('bp-analysis:' + str(session_id), entry)
        return deepcopy(entry)

    def analyze_bp_clip(self, session_id, *, endpoint='', model='', api_key='', include_history=False,
                        expected_preview=None):
        """Run the existing Coach contract for a bound, reviewed clip.

        The returned trace deliberately keeps model timing and input/version
        fingerprints separate from the offline fact summary. No image is sent.
        """
        from .coach import Coach
        entry = self._bp_entry(session_id)
        coach = Coach(self)
        if entry.get('status') != 'ready' or not entry.get('case_id'):
            raise ValueError('请先审核字段、版本和证据，再开始分析')
        if expected_preview is not None and (
                expected_preview['request']['case_id'] != entry['case_id']
                or expected_preview['context']['revision'] != entry['case_revision']
                or expected_preview['context_sha256'] != entry['context_sha256']):
            raise ValueError('当前预览与绑定片段不一致，请重新预览')
        self._check_binding(entry, self.cases.get(entry['case_id'])['raw_record'])
        if entry.get('include_history') is not include_history:
            raise ValueError('发送历史设置已变化，请重新预览')
        preview = coach.preview(entry['case_id'], server=entry['server'], include_history=include_history)
        if not preview['ready'] or preview['context_sha256'] != entry.get('context_sha256'):
            raise ValueError('案例或版本已变化，请重新绑定 BP 片段')
        started_at = datetime.now(timezone.utc).isoformat()
        result = coach.run(preview, endpoint=endpoint, model=model, api_key=api_key)
        if self._bp_entry(session_id) != entry:
            raise ValueError('片段已变化，请重新核对')
        finished_at = datetime.now(timezone.utc).isoformat()
        candidates = list(result.get('candidates') or [])[:3]
        citations = []
        for candidate in candidates:
            citations.append({key: candidate.get(key, []) for key in ('fact_ids', 'comparison_ids')})
        trace = dict(status='complete' if result.get('model_used') else 'offline',
                     model_used=bool(result.get('model_used')), cached=bool(result.get('cached')),
                     request_started_at=started_at, response_arrived_at=result.get('arrived_at'),
                     recorded_at=finished_at, model_id=result.get('model') or 'offline-facts-v1',
                     rules_fingerprint=digest(['coach', preview['context'].get('prompt_version'),
                                               preview['context'].get('rule'), preview['context'].get('purpose')]),
                     validation_status='validated', adoption_status='unreviewed', post_match_result=None,
                     request_version=preview.get('version', {}).get('version_id'),
                     context_sha256=preview['context_sha256'],
                     input_fingerprint=preview['context_sha256'], response_ms=result.get('response_ms'),
                     candidates=candidates, citations=citations, claims=result.get('claims', []),
                     summary=result.get('summary', ''), actual_choice=None, result=None,
                     displayed_at=datetime.now(timezone.utc).isoformat())
        entry.update(status=trace['status'], analysis=trace,
                     battle_version_id=trace['request_version'], context_sha256=trace['input_fingerprint'])
        self._set('bp-analysis:' + str(session_id), entry)
        return deepcopy(trace | {'session_id': session_id})

    def record_bp_clip_feedback(self, session_id, *, adopted=None, actual_choice=None,
                                post_match_result=None, reviewer='local'):
        """Record an explicit human decision or later result without changing the analysis."""
        if adopted not in (None, True, False):
            raise ValueError('采纳状态无效')
        if actual_choice is not None and (not isinstance(actual_choice, str) or not actual_choice.strip()):
            raise ValueError('实际选择无效')
        if post_match_result not in (None, 'win', 'loss', 'unknown'):
            raise ValueError('补录赛果无效')
        entry = self._bp_entry(session_id)
        analysis = entry.get('analysis')
        if not isinstance(analysis, dict):
            raise ValueError('请先完成分析')
        if not isinstance(reviewer, str) or not reviewer.strip() or len(reviewer) > 128:
            raise ValueError('复核人无效')
        analysis.update(adoption_status='adopted' if adopted is True else
                        'rejected' if adopted is False else 'unreviewed',
                        actual_choice=actual_choice.strip() if actual_choice else None,
                        post_match_result=post_match_result,
                        feedback_recorded_at=datetime.now(timezone.utc).isoformat(),
                        feedback_reviewer=reviewer.strip())
        entry['analysis'] = analysis
        self._set('bp-analysis:' + str(session_id), entry)
        return deepcopy(analysis)

    def _task(self, kind, parameters, work, *, cached=False):
        key = digest([kind, parameters]) if cached else uuid4().hex
        jid = 'job_' + key
        with self.jobs._transaction() as db:
            old = db.execute('SELECT * FROM jobs WHERE job_key=?', (key,)).fetchone()
            if old and old['status'] == 'success':
                return json.loads(old['result'])
            if old and old['status'] == 'running':
                raise ValueError('相同任务正在运行')
            if old:
                # Failed/interrupted calls require a new explicit click, never an automatic retry.
                key, jid = uuid4().hex, 'job_' + uuid4().hex
            db.execute('INSERT INTO jobs VALUES (?,?,?,?,NULL,NULL)', (jid, key, kind, 'running'))
        try:
            result = work()
            state = 'blocked' if isinstance(result, dict) and result.get('status') in (
                'tool_unavailable', 'metadata_only', 'restricted', 'error', 'needs_model', 'needs_media') else 'success'
            with self.jobs._transaction() as db:
                db.execute('UPDATE jobs SET status=?,result=? WHERE id=?', (state, _json(result), jid))
            return result
        except Exception as exc:
            with self.jobs._transaction() as db:
                db.execute('UPDATE jobs SET status=?,error=? WHERE id=?',
                           ('failed', f'操作未完成（{type(exc).__name__}）；未保存异常正文或密钥', jid))
            raise

    def _version(self):
        return self.knowledge.snapshot(mode='target', game_version=self._setting('game_version', 'unknown'))

    def _active(self, version):
        active = self.feedback.active
        return active if active and active['knowledge_version'] == version else None

    def import_cases(self, path):
        path = Path(path)
        with path.open('rb') as stream:
            raw = stream.read(32 * 1024 * 1024 + 1)
        if len(raw) > 32 * 1024 * 1024:
            raise ValueError('对局文件超过 32 MiB')
        packet = json.loads(raw)
        collector_report = packet.get('kind') == 'local-session-report'
        if collector_report:
            packet = report_packet(packet)
        def work():
            counts = self.cases.import_records(packet, hashlib.sha256(raw).hexdigest())
            # Local-only hint; never sent to inference or exported.
            root = path.parent.parent
            if path.parent.name == 'match-records' and (root / 'evidence').is_dir():
                self._set('media:' + packet['batch_id'], str(root.resolve()))
            elif collector_report and (path.parent / 'media').is_dir():
                self._set('media:' + packet['batch_id'], str(path.parent.resolve()))
            return counts
        return self._task('import_cases', [], work)

    def import_text(self, source_id, title, url, text, published_at=None):
        if not isinstance(text, str) or len(text.encode('utf-8')) > 1024 * 1024:
            raise ValueError('单篇文字超过 1 MiB')
        def work():
            document = self.knowledge.record_document(source_id, title, url, text, published_at)
            claims = self.knowledge.extract_claims(document)
            return {'document_id': document, 'pending_claim_ids': [c['id'] for c in claims],
                    'status': 'success' if text.strip() else 'metadata_only'}
        return self._task('import_text', [], work)

    def sync_source(self, source_id):
        return self._task('sync_source', [source_id], lambda: self.sources.sync(source_id))

    def review(self, claim_id, approve, reviewer, mode='target', game_version='unknown', conditions=''):
        def work():
            with self._state_lock:
                self.knowledge.review_claim(claim_id, approve, reviewer, mode, game_version, conditions)
                return {'claim_id': claim_id, 'status': 'approved' if approve else 'rejected',
                        'knowledge_version': self._version()}
        return self._task('review', [], work)

    def _report(self, case_id):
        # No file I/O or availability mutation: imported evidence remains unverified.
        # Original media is deliberately outside this portable research MVP.
        report, _ = self.reports.put_case_report(self.cases.report(case_id))
        return report

    def _context(self, case_id, version):
        report = self._report(case_id)
        names = [unit['name'] for record in report['records'] for side in ('our', 'opponent')
                 for unit in record['lineup'][side] if isinstance(unit, dict) and isinstance(unit.get('name'), str)]
        knowledge = self.knowledge.provider(version, query=' '.join(names))
        context = self.analysis.prepare(report['session_id'], knowledge=knowledge, knowledge_version=version)
        active = self._active(version)
        context['workflow_policy_id'] = active['id'] if active else None
        context['workflow_hint'] = active['text'] if active else None
        context.pop('context_sha256')
        context['context_sha256'] = digest(context)
        self.reports.register_analysis_context(context)
        return context

    def analyze_case(self, case_id, *, endpoint='', model='', api_key='', game_version='unknown'):
        provider = CompatibleModelProvider(endpoint, model, api_key) if endpoint.strip() else OfflineProvider()
        with self._state_lock:
            self._set('game_version', game_version)
            version = self._version()
            context = self._context(case_id, version)
        # Model calls hold no SQLite or workspace state lock.
        result = self._task('analyze', [context['context_sha256'], provider.name, endpoint, model],
            lambda: self.analysis.run(context['context_sha256'], provider)['result'], cached=True)
        # Re-select a cached engine's attachment when another engine has since run.
        self.analysis.accept(result, allow_stale=True)
        return result

    def case_detail(self, case_id):
        with self._state_lock:
            case = self.cases.get(case_id)
            version = self._version()
            context = self._context(case_id, version)
            analysis = self.reports.analysis_for_context(context['context_sha256'])
            proposal = self._setting('field-proposal:' + case_id)
            if proposal:
                proposal['stale'] = (proposal['source_case_revision'] != case['revision']
                                     or proposal['source_facts_sha256'] != case['metadata']['facts_sha256'])
            return {'case': case, 'report': self.reports.get(context['session_id']), 'analysis': analysis,
                    'field_proposal':proposal, 'media_configured':bool(self._setting('media:' + case['batch_id']))}

    def set_media_root(self, case_id, path):
        case = self.cases.get(case_id)
        root = Path(path).expanduser().resolve()
        if not root.is_dir():
            raise ValueError('素材目录不存在')
        self._set('media:' + case['batch_id'], str(root))
        return {'case_id': case_id, 'status': 'success'}

    def source_image_path(self, case_id):
        from .vision_media import resolve_image
        case = self.cases.get(case_id)
        root = self._setting('media:' + case['batch_id'])
        refs = self.cases.report(case_id)['records'][0]['evidence']
        frame = next((r for r in refs if r.get('page_hint') == 'versus'), None)
        if not root or not frame:
            raise FileNotFoundError('请设置素材目录，并选择有对决页来源的案例')
        path, _ = resolve_image(root, case['raw_record']['session_id'], frame)
        return path

    def review_case(self, case_id, *, expected_revision, changes, reviewer):
        def work():
            with self._state_lock:
                receipt = self.cases.review_fields(case_id, expected_revision=expected_revision,
                                                   changes=changes, reviewer=reviewer)
                self._report(case_id)  # Reuse the existing revision and analysis invalidation bridge.
                return receipt
        return self._task('review_case', [], work)

    def extract_case(self, case_id, *, endpoint='', model='', api_key='', provider=None):
        if not self._vision_job_lock.acquire(blocking=False):
            raise ValueError('已有一项对决读图任务正在运行')
        try:
            return self._extract_case(case_id, endpoint=endpoint, model=model, api_key=api_key, provider=provider)
        finally:
            self._vision_job_lock.release()

    def _extract_case(self, case_id, *, endpoint, model, api_key, provider):
        from .vision_media import card_sheet
        from .vision_provider import CompatibleVisionProvider, PROMPT_VERSION, validate_slots
        case = self.cases.get(case_id)
        if provider is None and not endpoint.strip():
            return self._task('extract_fields', [], lambda: {'status':'needs_model', 'case_id':case_id})
        root = self._setting('media:' + case['batch_id'])
        refs = self.cases.report(case_id)['records'][0]['evidence']
        frame = next((r for r in refs if r.get('page_hint') == 'versus'), None)
        if not root or not frame:
            return self._task('extract_fields', [], lambda: {'status':'needs_media', 'case_id':case_id})
        try:
            manifest, jpeg, _ = card_sheet(root, case['raw_record']['session_id'], frame)
        except FileNotFoundError:
            return self._task('extract_fields', [], lambda: {'status':'needs_media', 'case_id':case_id})
        request_id = digest(['fact_extraction', PROMPT_VERSION, manifest])
        engine = provider or CompatibleVisionProvider(endpoint, model, api_key)
        def infer():
            result = engine.extract(manifest, jpeg, request_id=request_id)
            validate_slots(result, request_id)
            return result
        result = self._task('extract_fields', [request_id, engine.name, endpoint, model], infer, cached=True)
        slots = validate_slots(result, request_id)
        current = self.cases.get(case_id)
        proposal = {'case_id':case_id,'source_case_revision':case['revision'],
            'source_facts_sha256':case['metadata']['facts_sha256'],'request_id':request_id,
            'manifest':manifest,'slots':slots,'review_status':'proposed',
            'model_used':result.get('model_used') is True,'engine':engine.name,
            'applied_to_records':False,'stale':current['revision']!=case['revision']}
        self._set('field-proposal:' + case_id, proposal)
        return proposal

    def add_feedback(self, case_id, rating, reason):
        def work():
            with self._state_lock:
                detail = self.case_detail(case_id)
                analysis = detail['analysis']
                if analysis is None:
                    raise ValueError('先运行当前版本的分析，再提交评价')
                case = detail['case']
                fid = self.feedback.add_feedback(case_id, case['revision'], analysis['context_sha256'], rating, reason)
                pid = self.feedback.propose(case, fid, analysis['knowledge_version'])
                return {'feedback_id': fid, 'policy_id': pid, 'status': 'proposed'}
        return self._task('feedback', [], work)

    def evaluate(self, policy_id):
        return self._task('evaluate', [], lambda: self.feedback.evaluate(policy_id,
            [self.cases.get(c['case_id']) for c in self.cases.list_cases()], self._version()))

    def activate(self, policy_id, reviewer):
        def work():
            with self._state_lock:
                self.feedback.activate(policy_id, reviewer, self._version())
                return {'policy_id': policy_id, 'status': 'active'}
        return self._task('activate', [], work)

    def rollback(self, reviewer):
        def work():
            with self._state_lock:
                self.feedback.rollback(reviewer)
                return {'active': self._active(self._version())}
        return self._task('rollback', [], work)

    def summary(self):
        with self.jobs._transaction() as db:
            rows = [dict(r) for r in db.execute('SELECT * FROM jobs ORDER BY rowid DESC LIMIT 100')]
        for row in rows:
            row.pop('job_key')
            row['result'] = json.loads(row['result']) if row['result'] else None
        sources = self.knowledge.sources()
        for source in sources:
            latest = next((r['result'] for r in rows if isinstance(r['result'], dict)
                           and r['result'].get('source_id') == source['id']), None)
            source['last_status'] = latest['status'] if latest else 'not_run'
        return {'sources': sources, 'claims': self.knowledge.claims(), 'cases': self.cases.list_cases(),
                'policies': self.feedback.policies(), 'feedback': self.feedback.list_feedback(),
                'active': self._active(self._version()), 'jobs': rows}

    @staticmethod
    def _portable_policy(policy):
        keep = ('id', 'text', 'status', 'policy_version', 'category', 'hypothesis', 'feedback_id',
                'analysis_context_sha', 'case_id', 'case_revision', 'knowledge_version', 'limitations')
        result = {k: policy[k] for k in keep if k in policy}
        evaluation = policy.get('evaluation')
        if evaluation:
            result['evaluation'] = {k: v for k, v in evaluation.items() if k != 'cases'}
            result['evaluation']['cases'] = [{k: c[k] for k in ('case_id', 'case_revision', 'source_revision', 'facts_sha256')}
                                             for c in evaluation['cases']]
        return result

    def export_case(self, case_id, path):
        path = Path(path)
        if path.suffix.lower() != '.zip' or path.resolve().is_relative_to(self.directory.resolve()):
            raise ValueError('研究包请保存为数据目录之外的 ZIP 文件')
        def work():
            with self._state_lock:
                detail = self.case_detail(case_id)
                version = self._version()
                context = self._context(case_id, version)
                case = detail['case']
                policies = [self._portable_policy(p) for p in self.feedback.policies() if p['case_id'] == case_id]
                feedback = [{k: f[k] for k in ('id', 'case_id', 'case_revision', 'analysis_context_sha', 'rating')}
                            for f in self.feedback.list_feedback(case_id)]
                packet = {'kind': 'research-review-bundle', 'schema_version': 1,
                          'case_id': case_id, 'case_revision': case['revision'],
                          'source_revision': case['source_revision'],
                          'source_sha256': case['metadata']['source_sha'],
                          'facts_sha256': case['metadata']['facts_sha256'],
                          'context': context, 'analysis': detail['analysis'],
                          'feedback': feedback, 'policies': policies,
                          'limitations': ['原图未打包且未检查可用性；不含玩家显示字段、原始备注、模型密钥和完整数据库。',
                                          '本包用于复盘阅读，不是 Mac v1 采集包，也不是战术收益证明。']}
            content = json.dumps(packet, ensure_ascii=False, indent=2)
            text = ['忘川研究复盘', f"案例：{case_id}（版本 {case['revision']}）",
                    f'知识快照：{version}', '原图未打包；人工胜负不等同结果图。', '']
            if detail['analysis']:
                text += [c['text'] for c in detail['analysis']['claims']]
            else:
                text += ['当前版本尚无分析附件。']
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, temporary = tempfile.mkstemp(prefix='.research-', suffix='.zip', dir=path.parent)
            os.close(fd)
            try:
                with zipfile.ZipFile(temporary, 'w', zipfile.ZIP_DEFLATED) as archive:
                    archive.writestr('review.json', content)
                    archive.writestr('report.md', '\n\n'.join(text))
                    archive.writestr('manifest.json', json.dumps({'kind': packet['kind'], 'schema_version': 1,
                        'files': {'review.json': hashlib.sha256(content.encode()).hexdigest(),
                                  'report.md': hashlib.sha256('\n\n'.join(text).encode()).hexdigest()}}, indent=2))
                with open(temporary, 'r+b') as stream:
                    os.fsync(stream.fileno())
                os.replace(temporary, path)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
            return {'stored': True, 'case_id': case_id, 'media_included': False}
        return self._task('export', [], work)
