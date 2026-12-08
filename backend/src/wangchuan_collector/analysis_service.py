"""Explicit analysis use cases. No capture dependency, default model or background call."""
from __future__ import annotations
from copy import deepcopy
from wangchuan_replay.analysis import analysis_context, prepare_analysis, run_analysis, validate_analysis


class AnalysisService:
    def __init__(self, repository):
        self.repository = repository

    def prepare(self, session_id, *, knowledge=None, knowledge_version='unconfigured', roster_snapshot_id=None):
        report = self.repository.get(session_id)
        # No SQLite lock is held during optional retrieval or inference.
        context = prepare_analysis(report, knowledge=knowledge, knowledge_version=knowledge_version,
                                   roster_snapshot_id=roster_snapshot_id)
        self.repository.register_analysis_context(context)
        return context

    def run(self, context_sha, provider):
        context = self.repository.analysis_context(context_sha)
        if context is None:
            raise ValueError('analysis request has not been prepared')
        if self.repository.get(context['session_id'])['content_sha256'] != context['source_report_sha256']:
            raise ValueError('report changed; prepare a new analysis request')
        result = run_analysis(context, provider)
        # A report can advance while the provider is working. Keep the derived history,
        # but current-result lookup will never return that stale report's attachment.
        receipt = self.accept(result, allow_stale=True)
        return {'result': result, **receipt}

    def accept(self, result, *, allow_stale=False):
        if not isinstance(result, dict) or not isinstance(result.get('context_sha256'), str):
            raise ValueError('analysis result requires a context hash')
        context = self.repository.analysis_context(result['context_sha256'])
        if context is None:
            # Compatibility: old file imports used only the current default context.
            session = result.get('session_id')
            if not isinstance(session, str):
                raise ValueError('unknown analysis request')
            context = analysis_context(self.repository.get(session))
            if context['context_sha256'] != result['context_sha256']:
                raise ValueError('unknown or stale analysis request')
            self.repository.register_analysis_context(context)
        validate_analysis(result, context)
        result = deepcopy(result)
        result['applied_to_records'] = False
        for key in ('session_id', 'source_report_revision', 'source_report_sha256',
                    'knowledge_version', 'roster_snapshot_id'):
            result[key] = context[key]
        stale = self.repository.save_analysis(context, result, allow_stale=allow_stale)
        return {'stored': True, 'applied_to_records': False,
                'context_sha256': context['context_sha256'], 'stale': stale}

    def current(self, session_id, *, knowledge_version='unconfigured', roster_snapshot_id=None):
        return self.repository.current_analysis(session_id, knowledge_version=knowledge_version,
                                                roster_snapshot_id=roster_snapshot_id)
