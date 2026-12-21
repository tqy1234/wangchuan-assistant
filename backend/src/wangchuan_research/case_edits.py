"""Local human field edits over immutable imported sources; no network or media I/O."""
from copy import deepcopy
from datetime import datetime, timezone
from uuid import uuid4
import json
import hashlib


def source_binding(raw):
    refs = set()
    def walk(value):
        if isinstance(value, dict):
            fid, sha = value.get('frame_id') or value.get('frameID'), value.get('sha256') or value.get('SHA')
            if fid: refs.add((str(fid), str(sha)))
            for key, item in value.items():
                if key != 'canonical_mapping': walk(item)
        elif isinstance(value, list):
            for item in value: walk(item)
    walk(raw.get('source_frames') or raw.get('fields', {}))
    value = [raw.get('session_id'), raw.get('match_id'), raw.get('observed_interval'), sorted(refs)]
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def field_value(raw, key):
    if key == 'our_screen_side': return raw.get(key)
    value = raw.get('fields', {}).get(key, {}).get('value')
    if key == 'result' and isinstance(value, dict): return value.get('value')
    if key.startswith('lineup_') and isinstance(value, list): return [v.get('name') for v in value]
    return value

ALLOWED = {'our_screen_side', 'mode', 'draft_mode', 'result', 'lineup_left', 'lineup_right',
           'ban_left', 'ban_right', 'pick_left', 'pick_right'}


def install(db):
    db.execute('''CREATE TABLE IF NOT EXISTS research_case_sources (
        case_id TEXT PRIMARY KEY, source_binding TEXT NOT NULL, raw_json TEXT NOT NULL,
        epoch INTEGER NOT NULL, conflicts_json TEXT NOT NULL)''')
    for row in db.execute('''SELECT c.case_id,c.raw_json FROM research_cases c
        WHERE NOT EXISTS (SELECT 1 FROM research_case_sources s WHERE s.case_id=c.case_id)'''):
        db.execute('INSERT OR IGNORE INTO research_case_sources VALUES (?,?,?,?,?)',
                   (row['case_id'], source_binding(json.loads(row['raw_json'])), row['raw_json'], 1, '[]'))
    db.execute('''CREATE TABLE IF NOT EXISTS research_case_edits (
        id TEXT PRIMARY KEY, case_id TEXT NOT NULL, source_epoch INTEGER NOT NULL,
        changes_json TEXT NOT NULL, reviewer TEXT NOT NULL, created_at TEXT NOT NULL)''')
    db.execute('CREATE INDEX IF NOT EXISTS research_case_edits_lookup ON research_case_edits(case_id, source_epoch)')


def compose(db, case_id, base, epoch):
    raw = deepcopy(base)
    edits = db.execute('SELECT * FROM research_case_edits WHERE case_id=? AND source_epoch=? ORDER BY rowid',
                       (case_id, epoch)).fetchall()
    for event in edits:
        changes = json.loads(event['changes_json'])
        if 'our_screen_side' in changes:
            raw['our_screen_side'] = changes['our_screen_side']
        fields = raw.setdefault('fields', {})
        for name, value in changes.items():
            if name == 'our_screen_side':
                continue
            if name == 'result':
                value = {'value': value, 'source': None, 'origin': 'human_reported', 'manual_input': True}
            fields[name] = {'value': deepcopy(value), 'status': 'confirmed' if value is not None else 'unknown',
                            'origin': 'local_human_review', 'review_id': event['id']}
            if name == 'result' and value['value'] is None:
                fields[name]['status'] = 'unknown'
        raw.setdefault('lineage', {})['local_case_review_ids'] = [e['id'] for e in edits]
    source = db.execute('SELECT conflicts_json FROM research_case_sources WHERE case_id=?', (case_id,)).fetchone()
    conflicts = json.loads(source['conflicts_json']) if source else []
    for key in conflicts:
        if key == 'our_screen_side': raw[key] = None
        elif key in raw.get('fields', {}): raw['fields'][key]['status'] = 'conflict'
    if conflicts: raw.setdefault('lineage', {})['local_source_conflicts'] = conflicts
    return raw


def sync_source(db, case_id, base):
    old = db.execute('SELECT * FROM research_case_sources WHERE case_id=?', (case_id,)).fetchone()
    binding = source_binding(base)
    epoch = old['epoch'] if old else 1
    conflicts = set(json.loads(old['conflicts_json'])) if old else set()
    if old and base.get('source_kind') == 'collector_candidate_report':
        a = json.loads(old['raw_json']).get('inputs', {}).get('collector_id')
        b = base.get('inputs', {}).get('collector_id')
        if a and a != b:
            raise ValueError('collector identity changed for the same session')
    if old and old['source_binding'] != binding:
        epoch += 1
        conflicts.clear()
    elif old:
        previous = json.loads(old['raw_json'])
        effective = compose(db, case_id, previous, epoch)
        keys = set()
        for event in db.execute('SELECT changes_json FROM research_case_edits WHERE case_id=? AND source_epoch=?', (case_id, epoch)):
            keys.update(json.loads(event['changes_json']))
        for key in keys:
            if field_value(previous, key) != field_value(base, key):
                if field_value(effective, key) != field_value(base, key): conflicts.add(key)
                else: conflicts.discard(key)
    db.execute('INSERT OR REPLACE INTO research_case_sources VALUES (?,?,?,?,?)',
        (case_id, binding, json.dumps(base, ensure_ascii=False, sort_keys=True), epoch, json.dumps(sorted(conflicts))))
    return compose(db, case_id, base, epoch)


def validate_changes(raw, changes):
    if not isinstance(changes, dict) or not changes or not set(changes) <= ALLOWED:
        raise ValueError('unsupported case fields')
    out = deepcopy(changes)
    for name, value in out.items():
        if name == 'our_screen_side' and value not in (None, 'left', 'right'):
            raise ValueError('invalid screen side')
        if name == 'draft_mode' and value not in ('unknown', 'five_of_five', 'five_of_six'):
            raise ValueError('invalid draft mode')
        if name == 'mode' and value not in (None, 'target'):
            raise ValueError('invalid mode')
        if name == 'result' and value not in (None, 'win', 'loss'):
            raise ValueError('invalid outcome')
        if name.startswith('lineup_'):
            if not isinstance(value, list) or len(value) != 5:
                raise ValueError('five physical slots required')
            previous = raw.get('fields', {}).get(name, {}).get('value')
            previous = previous if isinstance(previous, list) else []
            members = []
            for index, text in enumerate(value):
                if text is not None and (not isinstance(text, str) or not text.strip() or len(text) > 50):
                    raise ValueError('invalid character name')
                prior = previous[index] if index < len(previous) and isinstance(previous[index], dict) else {}
                name_value = text.strip() if text else None
                if prior and prior.get('name') == name_value and raw.get('fields', {}).get(name, {}).get('status') == 'confirmed':
                    member = deepcopy(prior)
                    if name_value and member.get('status') == 'proposed':
                        member.update(status='confirmed', origin='human_reported')
                    members.append(member)
                else:
                    members.append({'name': name_value, 'character_id': None,
                        'slot_index': index, 'status': 'confirmed' if text else 'unknown',
                        'origin': 'human_reported', 'source': None})
            out[name] = members
        if name.startswith('ban_'):
            if value is None:
                continue
            if not isinstance(value, list) or len(value) > 8:
                raise ValueError('invalid ban list')
            items = []
            for index, item in enumerate(value):
                if isinstance(item, str):
                    text = item.strip()
                    if not text or len(text) > 50:
                        raise ValueError('invalid ban name')
                    item = {'name': text, 'blocked_for': 'right' if name.endswith('left') else 'left'}
                if not isinstance(item, dict) or not isinstance(item.get('name'), str):
                    raise ValueError('invalid ban entry')
                text = item['name'].strip()
                blocked = item.get('blocked_for') or ('right' if name.endswith('left') else 'left')
                if not text or len(text) > 50 or blocked not in ('our', 'opponent', 'left', 'right'):
                    raise ValueError('invalid ban entry')
                items.append({'name': text, 'blocked_for': blocked, 'status': 'confirmed',
                              'slot_index': index, 'origin': 'human_review'})
            out[name] = items
        if name.startswith('pick_'):
            if not isinstance(value, list) or len(value) > 10:
                raise ValueError('invalid pick list')
            items = []
            for index, item in enumerate(value, 1):
                if isinstance(item, str):
                    item = {'name': item, 'pick_no': index}
                if not isinstance(item, dict) or not isinstance(item.get('name'), str):
                    raise ValueError('invalid pick entry')
                text = item['name'].strip()
                pick_no = item.get('pick_no', index)
                if not text or len(text) > 50 or type(pick_no) is not int or not 1 <= pick_no <= 10:
                    raise ValueError('invalid pick entry')
                items.append({'name': text, 'pick_no': pick_no, 'order_status': 'confirmed',
                              'slot_index': index - 1, 'origin': 'human_review'})
            out[name] = items
    return out


def same_values(raw, changes):
    for name, value in changes.items():
        if name == 'our_screen_side':
            if raw.get(name) != value: return False
        else:
            field = raw.get('fields', {}).get(name, {})
            current = field.get('value')
            if name == 'result' and isinstance(current, dict): current = current.get('value')
            if field.get('status') != ('unknown' if value is None else 'confirmed') or current != value:
                return False
    return True


def append_edit(db, case_id, epoch, changes, reviewer):
    identifier = 'edit_' + uuid4().hex
    db.execute('INSERT INTO research_case_edits VALUES (?,?,?,?,?,?)',
        (identifier, case_id, epoch, json.dumps(changes, ensure_ascii=False, sort_keys=True),
         reviewer, datetime.now(timezone.utc).isoformat()))
    source = db.execute('SELECT conflicts_json FROM research_case_sources WHERE case_id=?', (case_id,)).fetchone()
    conflicts = set(json.loads(source['conflicts_json'])) - set(changes)
    db.execute('UPDATE research_case_sources SET conflicts_json=? WHERE case_id=?',
               (json.dumps(sorted(conflicts)), case_id))
    return identifier
