"""Version-bound context projection. Paths, player displays and free notes stay local."""
from __future__ import annotations
from dataclasses import asdict
from math import isfinite
from itertools import islice
from ..records import digest
from .contracts import KnowledgeFact, KnowledgeProvider, NoKnowledge

FACT_KEYS = frozenset(('value', 'status', 'source', 'our', 'opponent', 'left', 'right',
    'characters', 'final_lineup', 'character_id', 'name', 'pick_no', 'order_status',
    'order_basis', 'missing_reason', 'action_by', 'blocked_for', 'ban_state', 'origin',
    'frame_id', 'sha256', 'bbox_px', 'screen_side', 'role', 'slot_index', 'event_id',
    'evidence_level', 'row_index', 'rule_version', 'result_evidence_fingerprint',
    'crop_sha256', 'previous_frame_id', 'explicit_unknown', 'manual_input'))


def _fact(value):
    if isinstance(value, dict):
        return {k: _fact(v) for k, v in value.items() if k in FACT_KEYS}
    if isinstance(value, list):
        return [_fact(v) for v in value]
    if value is None or type(value) in (str, int, bool):
        return value
    if type(value) is float and isfinite(value):
        return value
    raise ValueError('unsupported analysis fact value')


def analysis_context(report: dict, *, knowledge_version='unconfigured', roster_snapshot_id=None) -> dict:
    if not isinstance(knowledge_version, str) or not knowledge_version:
        raise ValueError('knowledge version required')
    if roster_snapshot_id is not None and not isinstance(roster_snapshot_id, str):
        raise ValueError('roster snapshot must be an opaque ID')
    matches = []
    for r in report['records']:
        entry = {k: _fact(r[k]) for k in ('record_key', 'revision', 'lifecycle', 'boundary_status',
                 'mode', 'lineup', 'bans', 'picks', 'result', 'missing', 'warnings')}
        entry['evidence'] = [{k: e[k] for k in ('frame_id', 'sha256', 'sequence', 'page_hint', 'available')}
                             for e in r['evidence']]
        matches.append(entry)
    context = {'kind': 'replay-analysis-context', 'schema_version': 1,
        'session_id': report['session_id'], 'source_report_revision': report['revision'],
        'source_report_sha256': report['content_sha256'], 'knowledge_version': knowledge_version,
        'roster_snapshot_id': roster_snapshot_id, 'purpose': 'post_match_review',
        'matches': matches, 'knowledge_facts': [],
        'instructions': '引用record_key和frame_id；候选、确认、未知分开；不猜胜负、练度或克制；不从终态倒推逐手。'}
    context['context_sha256'] = digest(context)
    return context


def prepare_analysis(report: dict, *, knowledge: KnowledgeProvider | None = None,
                     knowledge_version='unconfigured', roster_snapshot_id=None) -> dict:
    context = analysis_context(report, knowledge_version=knowledge_version, roster_snapshot_id=roster_snapshot_id)
    facts = (knowledge or NoKnowledge()).retrieve('post_match_review', knowledge_version=knowledge_version, limit=8)
    eligible = []
    for fact in islice(facts, 64):
        if not isinstance(fact, KnowledgeFact):
            raise ValueError('knowledge provider returned an invalid fact')
        if fact.reviewed is not True or fact.version != knowledge_version:
            continue
        if any(not isinstance(v, str) or not v.strip() for v in (fact.fact_id, fact.text, fact.source, fact.version)):
            raise ValueError('reviewed knowledge requires ID, text, source and version')
        eligible.append(fact)
        if len(eligible) == 8:
            break
    if len({f.fact_id for f in eligible}) != len(eligible):
        raise ValueError('duplicate knowledge fact IDs')
    context['knowledge_facts'] = [asdict(f) for f in eligible]
    context.pop('context_sha256')
    context['context_sha256'] = digest(context)
    return context
