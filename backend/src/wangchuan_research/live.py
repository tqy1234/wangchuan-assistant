"""One ten-second JinGe hand. Only the window can acknowledge actual display."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from math import isfinite
from threading import RLock
from time import monotonic
from uuid import uuid4

from wangchuan_replay.records import digest
from .coach import RESULT, _validated
from .providers import CompatibleModelProvider


@dataclass
class _Hand:
    token: str
    fields: dict
    end: float
    record: dict
    preview: dict | None = None
    result: dict | None = None
    explanation: str = ''

    def cutoff(self, now):
        if now < self.end - 6:
            return False
        if self.record['remote'] in ('pending', 'validated'):
            self.record.update(remote='timeout', reason='已到第 4 秒，保留本地结果')
            self.explanation = ''
        return True

    def mark(self, key, now):
        if self.record[key] is None:
            self.record[key] = round((now - self.end + 10) * 1000, 3)


def _record(hand_id):
    return dict(hand_id=hand_id, recognized_ms=None, local_ms=None, response_ms=None,
                validated_ms=None, explanation_ms=None, local='pending', remote='offline',
                reason='', revoked='')


def _short_options(remote):
    """Build checkable alternatives before hashing. The model may select, never edit."""
    first, = remote['legal']
    facts = {f['field']: f for f in remote['facts']}
    options = []

    def add(reason, risk, refs, comparisons=(), condition='局面不变'):
        options.append(dict(name=first, reason=reason, risk=risk, conditions=[condition],
                            fact_ids=refs, comparison_ids=list(comparisons)))

    if remote['comparisons']:
        counts = remote['history'][first]
        add(f"同版终局含此人选，{counts['win']}胜{counts['loss']}负{counts['unknown']}未知",
            '终局记录无法证明这一手带来胜利', ['F1'],
            [r['comparison_id'] for r in remote['comparisons']], '同版且双方已锁名单不变')
    refs = ['F1']
    reason = '已确认可用，且未受我方禁用范围限制'
    if own := facts.get('our'):
        n = len(own['value'])
        effect = '可补齐5人' if n == 4 else f'还剩{4-n}个空位'
        reason = f'我方已锁{n}人，选入后{effect}'
        refs.append(own['fact_id'])
    other = facts.get('opponent')
    if other and len(other['value']) < 5:
        add(reason, f"对方还剩{5-len(other['value'])}个空位，最终阵容未定",
            refs + [other['fact_id']], condition='禁用范围和已锁名单不变')
    add(reason, '未核实手序', refs)
    return {f'S{i}': row for i, row in enumerate(options, 1)}


def _local(preview, share_history, token):
    if not preview['ready']:
        return dict(summary=preview['summary'], legal=[], candidates=[], context={}, status='blocked')
    ctx, counts = preview['context'], preview['groups']
    legal = ctx['legal']
    ranked = sorted((v for v in legal if counts[v]['win'] > counts[v]['loss']),
                    key=lambda v: (counts[v]['loss'] - counts[v]['win'], -counts[v]['win']))[:3]
    lines = [preview['summary'].splitlines()[0], '可选　' + '、'.join(legal)]
    if not ranked:
        lines.append('同版证据不足，暂无净胜场为正的可选项，不排序。')
        return dict(summary='\n'.join(lines), legal=legal, candidates=[], context={}, status='unsupported')
    lines.append('同版终局按净胜场、胜场、池顺序排列，不能推断手序或胜率。')
    for index, name in enumerate(ranked, 1):
        row = counts[name]
        lines.append(f"{index}. {name}　{row['win']} 胜、{row['loss']} 负、{row['unknown']} 未知")
    # Share only the fixed first choice and visible facts. No local IDs, dates or full pool.
    first = ranked[0]
    facts = [dict(fact_id='F1', field='fixed_choice', value=[first])]
    facts.extend({k: f[k] for k in ('field', 'value', 'fact_id')} for f in ctx['facts']
                 if f['field'] in ('our', 'opponent', 'banned_our', 'banned_opponent') and f['value'])
    remote = dict(schema_version=2, purpose='bp_advice', demo=ctx['demo'],
                  battle_version_id=ctx['battle_version_id'], legal=[first], facts=facts,
                  comparisons=[], knowledge_facts=[])
    if share_history:
        remote['history'] = {first: counts[first]}
        remote['comparisons'] = [dict(comparison_id=r['comparison_id'], result=r['result'],
                                      choices=[first]) for r in preview['comparisons'] if first in r['choices']][:3]
        lines.extend(f"{r['comparison_id']}　{first}　{RESULT[r['result']]}" for r in remote['comparisons'])
    remote['short_explanation'] = _short_options(remote)
    remote['context_sha256'] = digest([token, ctx['context_sha256'], remote])
    return dict(summary='\n'.join(lines), legal=legal, candidates=ranked, context=remote, status='ranked')


class LiveEngine:
    def __init__(self, coach, *, clock=monotonic):
        self.coach, self.clock = coach, clock
        self._lock = RLock()
        self._records = {}
        self._last_capture = float('-inf')
        self._hand = None

    def metrics(self):
        with self._lock:
            return [r.copy() for r in self._records.values()]

    def cancel(self, reason='已撤销'):
        with self._lock:
            if self._hand:
                if self._hand.record['remote'] in ('pending', 'validated'):
                    self._hand.record['remote'] = 'cancelled'
                self._hand.record['revoked'] = reason
                self._hand = None

    def miss(self, hand_id, reason='未识别'):
        with self._lock:
            self.cancel(reason)
            self._records.setdefault(hand_id, _record(hand_id) | dict(local='unrecognized', reason=reason))

    def _active(self, token):
        # Caller holds the state lock. Never hold it across I/O.
        hand = self._hand
        if hand and hand.token == token:
            now = self.clock()
            hand.cutoff(now)
            if now < hand.end:
                return hand
            self.cancel('本手已结束')
        return None

    def observe(self, hand_id, remaining, fields, *, observed_at=None):
        now = self.clock()
        captured = now if observed_at is None else observed_at
        with self._lock:
            if type(captured) in (int, float) and captured < self._last_capture:
                return None
            if not isinstance(hand_id, str):
                hand_id = ''
            if hand_id in self._records and (not self._hand or self._hand.record['hand_id'] != hand_id):
                return None
            if (not hand_id.strip() or not isinstance(fields, dict) or
                    any(type(v) not in (int, float) or not isfinite(v) for v in (remaining, captured))
                    or not 0 < remaining <= 10 or captured > now or captured + remaining <= now
                    or fields.get('actor') != 'our' or fields.get('stage') != 'pick'
                    or fields.get('as_of') is not None or '_frozen' in fields):
                self.miss(hand_id, '手次、阶段或剩余时间待核，仅支持手工模拟')
                return None
            self._last_capture = captured
            end = captured + remaining
            if self._hand and self._hand.record['hand_id'] == hand_id:
                hand = self._hand
                if hand.fields != fields:
                    self.cancel('局面已变化')
                    return None
                if end < hand.end:
                    for key, value in hand.record.items():
                        if key.endswith('_ms') and value is not None:
                            hand.record[key] = round(value + (hand.end - end) * 1000, 3)
                    hand.end = end
                return hand.token if self._active(hand.token) and hand.preview else None
            self.cancel('已换手')
            self._records[hand_id] = record = _record(hand_id)
            self._hand = hand = _Hand(uuid4().hex, deepcopy(fields), end, record)
            hand.mark('recognized_ms', now)
        preview = self.coach.draft(**(hand.fields | dict(include_history=True)))
        result = _local(preview, hand.fields.get('include_history') is True, hand.token)
        with self._lock:
            if not self._active(hand.token):
                return None
            hand.preview, hand.result = preview, result
            record['local'] = result['status']
            return hand.token

    def tick(self, token):
        """Read the current countdown without database access on the display thread."""
        with self._lock:
            hand = self._active(token)
            if hand:
                return hand.end - self.clock(), hand.record.copy()

    def check(self, token):
        with self._lock:
            hand = self._active(token)
            if not hand or not hand.preview:
                return False
        try:
            if hand.preview['ready']:
                self.coach.revalidate(hand.preview)
        except Exception:
            with self._lock:
                if self._active(token):
                    self.cancel('版本或证据已变更，或无法复核')
            return False
        with self._lock:
            return bool(self._active(token))

    def view(self, token):
        if not self.check(token):
            return None
        with self._lock:
            hand = self._active(token)
            if hand:
                return deepcopy(hand.result) | dict(remaining=hand.end - self.clock(),
                                                   explanation=hand.explanation, metrics=hand.record.copy())

    def displayed(self, token, explanation=False):
        with self._lock:
            hand = self._active(token)
            if not hand:
                return False
            now = self.clock()
            if explanation:
                if hand.cutoff(now) or not hand.explanation:
                    return False
                hand.mark('explanation_ms', now)
                hand.record['remote'] = 'shown'
            else:
                hand.mark('local_ms', now)
            return True

    def explain(self, token, *, consent=False, endpoint='', model='', api_key=''):
        """Run on a worker, once per hand. Never hold the lock while waiting for HTTP."""
        with self._lock:
            hand = self._active(token)
            if (consent is not True or not hand or hand.record['remote'] != 'offline'
                    or hand.record['local_ms'] is None or not hand.result['context']):
                return False
            record = hand.record
            record['remote'] = 'pending'
            if hand.cutoff(self.clock()):
                return False
        if not self.check(token):
            return False
        with self._lock:
            if not self._active(token) or hand.cutoff(self.clock()):
                return False
            budget = hand.end - 6 - self.clock()
            if budget <= 0:
                hand.cutoff(self.clock())
                return False
            ctx = hand.result['context']
        try:
            provider = CompatibleModelProvider(endpoint, model, api_key, timeout=max(1, budget), max_tokens=360)
            if api_key and api_key in provider.model:
                raise ValueError
            raw = provider.analyze(ctx, [], request_id=token)
        except (ValueError, RuntimeError, OSError, TypeError):
            with self._lock:
                if self._active(token) and not hand.cutoff(self.clock()):
                    record.update(remote='error', reason='请求失败或响应格式有误，未重试')
            return False
        with self._lock:
            hand.mark('response_ms', self.clock())
            if not self._active(token) or hand.cutoff(self.clock()):
                return False
        if not self.check(token):
            return False
        try:
            options = ctx['short_explanation']
            if set(raw) == {'context_sha256', 'claims', 'choice_id'}:
                raw = dict(context_sha256=raw['context_sha256'], claims=raw['claims'],
                           candidates=[options[raw['choice_id']]])
            elif set(raw) != {'context_sha256', 'claims', 'candidates'}:
                raise ValueError
            answer = _validated(ctx, raw)
            candidate, = answer['candidates']
            condition, = candidate['conditions']
            refs = candidate['fact_ids'] + candidate['comparison_ids']
            if (candidate not in options.values()
                    or 'F1' not in candidate['fact_ids'] or len(refs) != len(set(refs)) or raw['claims'] != []
                    or any(len(v) > 40 or not v.isprintable()
                           for v in (condition, candidate['reason'], candidate['risk']))):
                raise ValueError
        except (ValueError, KeyError, TypeError):
            with self._lock:
                if self._active(token) and not hand.cutoff(self.clock()):
                    record.update(remote='refused', reason='未给出可核对的首项短解释')
            return False
        with self._lock:
            if not self._active(token) or hand.cutoff(self.clock()):
                return False
            hand.mark('validated_ms', self.clock())
            hand.explanation = answer['summary']
            record['remote'] = 'validated'
            return True
