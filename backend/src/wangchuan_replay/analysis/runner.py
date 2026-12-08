"""Explicit provider invocation; never scheduled by capture or report refresh."""
from __future__ import annotations
from copy import deepcopy
from .contracts import InferenceProvider, KnowledgeFact
from .validation import validate_analysis, validate_context


def run_analysis(context: dict, provider: InferenceProvider) -> dict:
    validate_context(context)
    facts = [KnowledgeFact(**f) for f in context.get('knowledge_facts', [])]
    result = provider.analyze(deepcopy(context), facts, request_id=context['context_sha256'])
    validate_analysis(result, context)
    # Bind trusted metadata ourselves; optional provider labels were checked above.
    result = deepcopy(result)
    result['applied_to_records'] = False
    for key in ('session_id', 'source_report_revision', 'source_report_sha256',
                'knowledge_version', 'roster_snapshot_id'):
        result[key] = context[key]
    return result
