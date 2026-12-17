"""Append-only BP trial journal. A manual scenario never becomes a match label."""
from datetime import datetime, timezone
import json
from uuid import uuid4

from .cases import _SQLiteStore, _json


def now():
    return datetime.now(timezone.utc).isoformat()


class EpisodeLog:
    def __init__(self, workspace):
        self.jobs = workspace.jobs
        self.demo = _SQLiteStore(':memory:')

    @staticmethod
    def _schema(db):
        db.execute('CREATE TABLE IF NOT EXISTS bp_episodes (id TEXT PRIMARY KEY, body TEXT NOT NULL)')
        db.execute("""CREATE TABLE IF NOT EXISTS bp_events (
            episode TEXT NOT NULL REFERENCES bp_episodes(id), body TEXT NOT NULL)""")
        db.execute('CREATE INDEX IF NOT EXISTS bp_events_idx ON bp_events(episode)')

    def close(self):
        self.demo.close()

    def record_display(self, preview, result, *, displayed_at=None):
        ctx = preview['context']
        if (not preview['ready'] or ctx['purpose'] != 'bp_advice' or ctx['demo'] != preview['demo']
                or not ctx['context_sha256'] or ctx['context_sha256'] != preview['context_sha256']
                or ctx['context_sha256'] != result['context_sha256']):
            raise ValueError('局面已变化，请重新预览')
        demo = ctx['demo']
        key = ('demo-' if demo else '') + uuid4().hex
        fields = ('name', 'reason', 'risk', 'conditions', 'fact_ids', 'comparison_ids')
        candidates = [{k: item[k] for k in fields} for item in result['candidates']]
        names = [c['name'] for c in candidates]
        if (len(names) > 3 or len(set(names)) != len(names) or not set(names) <= set(ctx['legal'])
                or (names and not result['model_used'])):
            raise ValueError('候选与局面不符')
        row = {k: ctx.get(k) for k in ('context_sha256', 'prompt_version', 'battle_version_id',
                                       'as_of', 'legal', 'comparison_sha256', 'timeline')}
        row.update({k: result.get(k) for k in ('generated_at', 'arrived_at', 'model', 'model_used',
                                               'cached', 'request_id', 'run_id')})
        row.update(episode_id=key, kind='hypothesis', candidates=candidates,
                   displayed_at=displayed_at or now())
        with (self.demo if demo else self.jobs)._transaction() as db:
            self._schema(db)
            db.execute('INSERT INTO bp_episodes VALUES (?,?)', (key, _json(row)))
        return key

    def append(self, key, *, choice=None, adopted=None, reason='', result=None, evaluation=''):
        event = dict(at=now(), source='manual')
        for field, value in dict(choice=choice, adopted=adopted, reason=reason.strip(),
                                 result=result, evaluation=evaluation.strip()).items():
            if value is not None and value != '':
                event[field] = value
        if (len(event) == 2 or result not in (None, 'win', 'loss')
                or (adopted is not None and type(adopted) is not bool)
                or max(len(reason), len(evaluation)) > 500):
            raise ValueError('请核对反馈内容')
        demo = key.startswith('demo-')
        with (self.demo if demo else self.jobs)._transaction() as db:
            self._schema(db)
            found = db.execute('SELECT body FROM bp_episodes WHERE id=?', (key,)).fetchone()
            if not found:
                raise ValueError('未找到该次展示')
            row = json.loads(found['body'])
            if choice is not None and choice not in row['legal']:
                raise ValueError('请从当时的可选池中选择')
            if adopted and choice not in [c['name'] for c in row['candidates']]:
                raise ValueError('请同时选择实际采纳的候选')
            db.execute('INSERT INTO bp_events VALUES (?,?)', (key, _json(event)))

    def recent(self, *, demo=False):
        with (self.demo if demo else self.jobs)._transaction() as db:
            self._schema(db)
            rows = db.execute('SELECT id,body FROM bp_episodes ORDER BY rowid DESC LIMIT 30')
            records = []
            for row in rows:
                events = db.execute('SELECT body FROM bp_events WHERE episode=? ORDER BY rowid', (row['id'],))
                records.append(json.loads(row['body']) | dict(events=[json.loads(e['body']) for e in events]))
            return records
