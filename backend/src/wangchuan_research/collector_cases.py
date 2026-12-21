"""Adapt candidate report JSON, not PNG transport or confirmed match truth."""
from copy import deepcopy
import re

from wangchuan_replay.records import digest


def _required(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 160:
        raise ValueError('invalid report identifier')
    return value


def report_packet(report):
    """Keep remote IDs and human declarations; never infer a roster or BP order."""
    if (not isinstance(report, dict) or report.get('kind') != 'local-session-report'
            or type(report.get('schema_version')) is not int or report['schema_version'] != 1
            or type(report.get('revision')) is not int or report['revision'] < 1):
        raise ValueError('local-session-report schema 1 required')
    unsigned = dict(report)
    supplied = unsigned.pop('content_sha256', None)
    if supplied != digest(unsigned):
        raise ValueError('report content fingerprint mismatch')
    session = _required(report.get('session_id'))
    if session.startswith('case:'):
        raise ValueError('research projection is not a collector source report')
    records = report.get('records')
    if not isinstance(records, list) or len(records) > 1000:
        raise ValueError('bounded candidate records required')
    collector = report.get('collector_id')
    if collector is not None:
        _required(collector)
    # Collector session IDs are generated UUIDs; keeping this stable also allows
    # newer reports with a collector ID to update older reports without it.
    batch = 'collector_' + digest(session)
    revision = report['revision']
    packet = {'kind': 'match-records', 'schema_version': 1, 'batch_id': batch,
              'revision': revision, 'records': [], 'automatic_confirmation': False,
              'inputs': {'source_kind': 'collector_candidate_report', 'collector_id': collector,
                         'remote_session_id': session, 'report_sha256': supplied}}
    seen, observations = set(), set()
    for row in records:
        if not isinstance(row, dict) or row.get('session_id') != session:
            raise ValueError('candidate ownership mismatch')
        key = _required(row.get('record_key'))
        if key in seen:
            raise ValueError('duplicate candidate')
        seen.add(key)
        refs = row.get('evidence')
        if not isinstance(refs, list) or len(refs) > 256:
            raise ValueError('bounded evidence list required')
        frames = []
        for ref in refs:
            if not isinstance(ref, dict) or ref.get('page_hint') not in ('bp','versus','battle','result'):
                raise ValueError('invalid report frame')
            fid = _required(ref.get('frame_id'))
            sha = ref.get('sha256')
            sequence = ref.get('sequence')
            if (not isinstance(sha, str) or not re.fullmatch('[a-f0-9]{64}', sha)
                    or type(sequence) is not int or sequence < 1 or fid in observations):
                raise ValueError('invalid or duplicate source frame')
            observations.add(fid)
            frames.append({k: deepcopy(ref.get(k)) for k in
                           ('frame_id', 'sha256', 'sequence', 'captured_at', 'elapsed_ms', 'page_hint')})
        fields = {name: {'value': None, 'status': 'unknown'} for name in
                  ('mode', 'lineup_left', 'lineup_right', 'ban_left', 'ban_right', 'pick_left', 'pick_right', 'result')}
        result = row.get('result', {})
        if not isinstance(result, dict):
            raise ValueError('invalid result record')
        if (result.get('manual_input') is True and result.get('origin') == 'human_reported'
                and result.get('value') in ('win', 'loss') and not row.get('human_result_needs_recheck')):
            fields['result'] = {'status': 'confirmed', 'origin': 'imported_human_report',
                'value': {'value': result['value'], 'origin': 'human_reported', 'manual_input': True,
                          'source': None}, 'review_basis': 'source_declaration_not_image_proof'}
        packet['records'].append({'schema_version': 1, 'batch_id': batch, 'match_id': key,
            'record_key': key, 'revision': revision, 'session_id': session,
            'source_kind': 'collector_candidate_report', 'our_screen_side': None,
            # Keep legacy packets byte-compatible with their stored source digest.
            **({'collector_id': collector, 'role_id': report['role_id']} if report.get('role_id') else {}),
            'players': {}, 'fields': fields, 'source_frames': frames, 'missing': [],
            'capture_missing': deepcopy(row.get('missing', [])),
            'capture_warnings': deepcopy(row.get('warnings', [])),
            'completeness': {'association_confirmed': False}, 'result_proposals': [],
            'observed_interval': {'first_sequence': row.get('first_sequence'),
                'last_sequence': row.get('last_sequence'), 'first_captured_at': row.get('observed_start'),
                'last_captured_at': row.get('observed_end')},
            'inputs': {'collector_id': collector, 'source_report_sha256': supplied}})
    return packet
