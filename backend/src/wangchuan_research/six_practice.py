"""Offline manual observations. No case store, result feed or model input."""
from __future__ import annotations

from dataclasses import dataclass

from .coach import character_ids


@dataclass(frozen=True)
class Event:
    side: str  # Ban designates the affected side. Drop designates the owner.
    kind: str
    names: tuple[str, ...]
    visible_at: int | None
    frame: str


def _check_names(names):
    for name in names:
        base, sep, variant = name.partition('@')
        if not base.strip() or base in ('未知', '无', '?', '？') or (sep and (not variant.strip() or '@' in variant)):
            raise ValueError(f'请核对名士全名或变体「{name}」')
    if len(set(names)) != len(names):
        raise ValueError('同一名单不能重复选择相同变体')


def replay(events, *, at, mode, evidence, pool):
    """Project observations at a second in the replay, preserving order within a second."""
    _check_names(pool)
    view = {side: dict(picks=[], ban=None, drop=None, final=None) for side in ('our', 'opponent')}
    if mode != 'five_of_six' or not evidence.strip():
        return dict(view, options=[], lineups={}, complete=False, unverified=[], gaps=['需确认六选五并注明规则证据'])
    visible = [e for e in events if e.visible_at is not None and e.visible_at <= at]
    gaps = []
    for event in sorted(visible, key=lambda e: e.visible_at):
        if event.side not in view or event.kind not in ('pick', 'ban', 'drop', 'final'):
            raise ValueError('请核对操作与所属方')
        row = view[event.side]
        if not event.frame.strip():
            gaps.append('缺帧引用')
        _check_names(event.names)
        if event.kind == 'pick':
            if len(event.names) != 1 or row['drop'] or row['final']:
                raise ValueError('每手仅选一位且必须在下阵及终局前')
            row['picks'].extend(event.names)
            _check_names(row['picks'])
            continue
        if row[event.kind] is not None:
            raise ValueError('同侧 Ban 汇总、下阵或终局只能各记录一次')
        if event.kind == 'drop':
            if len(event.names) != 1 or row['final'] or len(row['picks']) != 6 or event.names[0] not in row['picks']:
                raise ValueError('请在六人齐全后、终局前，从己方候选中下阵一位')
        if event.kind == 'final' and len(event.names) != 5:
            raise ValueError('终局需要五位不同名士')
        row[event.kind] = list(event.names)
    for side, label in [('our', '我方'), ('opponent', '对方')]:
        row = view[side]
        picks, banned, drop, final = (row[k] for k in ('picks', 'ban', 'drop', 'final'))
        if len(picks) > 6 or set(picks).intersection(banned or ()):
            raise ValueError(f'{label}选人超出六位或与 Ban 冲突')
        if banned is None:
            gaps.append(label + ' Ban')
        if len(picks) != 6:
            gaps.append(label + '逐手')
        if not drop:
            gaps.append(label + '下阵')
        if not final:
            gaps.append(label + '终局')
        elif drop and set(final) != set(picks) - set(drop):
            raise ValueError(label + '终局与下阵后五人不一致，请核对变体')
    own = view['our']
    if set(own['picks']) - set(pool):
        raise ValueError('我方所选变体不在本次确认名士池中')
    options = []
    if len(own['picks']) == 5 and own['ban'] is not None and not any(r['final'] for r in view.values()):
        options = [n for n in pool if n not in own['picks'] and n not in own['ban']][:3]
    lineups = {}
    if len(own['picks']) == 6:
        lineups = {n: [m for m in own['picks'] if m != n] for n in own['picks']}
    names = set(pool).union(*(e.names for e in visible))
    unverified = sorted(n for n in names if n.partition('@')[0] not in character_ids())
    if unverified:
        gaps.append('名士待核')
    return dict(view, unverified=unverified, options=options, lineups=lineups, complete=not gaps, gaps=gaps)


@dataclass
class PracticeHand:
    """One local simulation. Editing revokes even an expired snapshot."""
    result: dict
    started: float
    cancelled: bool = False

    def cancel(self):
        self.cancelled = True

    def view(self, now):
        if self.cancelled:
            return None
        elapsed = now - self.started
        return dict(remaining=max(0, 10 - elapsed), local_only=elapsed >= 4,
                    expired=elapsed >= 10, result=self.result)
