"""Validate shape and provenance. Passing validation does not establish game truth."""
from __future__ import annotations
from ..records import digest


def validate_context(context: dict) -> None:
    if not isinstance(context, dict):
        raise ValueError('analysis context must be an object')
    unsigned = dict(context)
    expected = unsigned.pop('context_sha256', None)
    if not isinstance(expected, str) or digest(unsigned) != expected:
        raise ValueError('analysis context changed')
    if (context.get('kind') != 'replay-analysis-context' or context.get('schema_version') != 1
            or context.get('purpose') != 'post_match_review'):
        raise ValueError('unsupported analysis context')
    if not isinstance(context.get('session_id'), str) or not isinstance(context.get('matches'), list):
        raise ValueError('analysis session and matches required')
    ids = []
    for match in context['matches']:
        if not isinstance(match, dict) or not isinstance(match.get('record_key'), str):
            raise ValueError('invalid context match')
        ids.append(match['record_key'])
        if not isinstance(match.get('evidence'), list) or any(
                not isinstance(e, dict) or not isinstance(e.get('frame_id'), str) for e in match['evidence']):
            raise ValueError('invalid context evidence')
    if len(ids) != len(set(ids)):
        raise ValueError('duplicate context match')
    facts = context.get('knowledge_facts', [])
    if not isinstance(facts, list) or len(facts) > 8:
        raise ValueError('invalid context knowledge')
    fact_ids = []
    for fact in facts:
        if (not isinstance(fact, dict) or fact.get('reviewed') is not True
                or fact.get('version') != context.get('knowledge_version')
                or any(not isinstance(fact.get(k), str) or not fact[k].strip()
                       for k in ('fact_id', 'text', 'source', 'version'))):
            raise ValueError('context knowledge is unreviewed or unversioned')
        fact_ids.append(fact['fact_id'])
    if len(set(fact_ids)) != len(fact_ids):
        raise ValueError('duplicate context knowledge')


def _citations(claim, key, known):
    values = claim.get(key, [])
    if not isinstance(values, list) or any(not isinstance(v, str) for v in values):
        raise ValueError('analysis citations must be lists of IDs')
    if not set(values) <= known:
        raise ValueError('analysis cites unknown evidence or knowledge')


def validate_analysis(result: dict, context: dict) -> None:
    validate_context(context)
    if not isinstance(result, dict) or result.get('context_sha256') != context['context_sha256']:
        raise ValueError('analysis is stale or belongs to another snapshot')
    if result.get('session_id', context['session_id']) != context['session_id']:
        raise ValueError('analysis session mismatch')
    for key in ('source_report_revision', 'source_report_sha256', 'knowledge_version', 'roster_snapshot_id'):
        if key in result and result[key] != context.get(key):
            raise ValueError('analysis version binding mismatch')
    if not isinstance(result.get('claims'), list):
        raise ValueError('analysis claims required')
    matches = {m['record_key']: m for m in context['matches']}
    fact_ids = {f['fact_id'] for f in context.get('knowledge_facts', [])}
    for claim in result['claims']:
        if (not isinstance(claim, dict) or not isinstance(claim.get('record_key'), str)
                or claim['record_key'] not in matches or not isinstance(claim.get('text'), str)
                or not claim['text'].strip()):
            raise ValueError('analysis must reference a known record and nonempty text')
        frames = {e['frame_id'] for e in matches[claim['record_key']]['evidence']}
        _citations(claim, 'evidence_frame_ids', frames)
        _citations(claim, 'knowledge_fact_ids', fact_ids)
