"""Human outcomes bind to one exact candidate source, never to inferred match truth."""
import re
from .records import digest


class StaleOutcome(ValueError):
    """The browser must reload before submitting another human action."""


REQUEST_KEYS = frozenset(('session_id', 'record_key', 'source_fingerprint', 'report_revision',
    'report_sha256', 'record_revision', 'record_sha256', 'outcome', 'action_id'))


def validate_action(action):
    if not isinstance(action, dict) or set(action) != REQUEST_KEYS:
        raise ValueError('invalid outcome request fields')
    for key in REQUEST_KEYS - {'report_revision', 'record_revision'}:
        if not isinstance(action[key], str) or not 1 <= len(action[key]) <= 160:
            raise ValueError('invalid outcome request value')
    for key in ('report_revision', 'record_revision'):
        if type(action[key]) is not int or action[key] < 1:
            raise ValueError('invalid revision')
    if not re.fullmatch(r'[a-f0-9]{32}', action['action_id']):
        raise ValueError('invalid action id')
    if action['outcome'] not in ('win', 'loss', 'unknown'):
        raise ValueError('invalid outcome')


def source_fingerprint(record):
    # Local retention/path changes and session lifecycle are not new source evidence.
    return digest([record['session_id'], record['record_key'], record['rule_version'],
        [{k: e[k] for k in ('frame_id', 'sequence', 'sha256', 'captured_at', 'elapsed_ms', 'page_hint')}
         for e in record['evidence']]])


def apply_history(record, events):
    record['source_fingerprint'] = source_fingerprint(record)
    if not events:
        return
    record['human_result_history'] = events
    last = events[-1]
    valid = last['event_type'] == 'input' and last['source_fingerprint'] == record['source_fingerprint']
    record['human_result_needs_recheck'] = not valid
    if not valid:
        return
    value = None if last['outcome'] == 'unknown' else last['outcome']
    record['result'] = {'value': value, 'status': 'human_reported' if value else 'unknown',
                        'source': None, 'origin': 'human_reported', 'manual_input': True,
                        'action_id': last['action_id']}
    if value:
        record['missing'] = [key for key in record['missing'] if key != 'result']
    # Missing screenshot is distinct from a manually supplied outcome, including active runs.
    if not record['page_coverage']['result'] and 'result_page_missing' not in record['warnings']:
        record['warnings'].append('result_page_missing')
