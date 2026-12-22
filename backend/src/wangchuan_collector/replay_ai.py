"""Local single-match review. Only the confirmed, catalog-filtered preview can leave the app."""
from __future__ import annotations

from html import escape
import json
import re
import secrets
from threading import Lock
from time import monotonic
from urllib.parse import urlsplit

from wangchuan_research.providers import CompatibleModelProvider

from wangchuan_replay.human_results import StaleOutcome
from wangchuan_replay.records import digest
from wangchuan_research.coach import character_ids

_PHASES = {'pick': '选人', 'bench': '下阵'}
_RESULT = {'loss': '我方负', 'win': '我方胜'}
_SIDES = {'our': '我方', 'opponent': '对方'}
_BINDING = ('session_id', 'record_key', 'revision', 'report_revision', 'evidence_sha256')


def _review(sheet):
    facts, gaps = [], []

    def add(value, names=None):
        facts.append(dict(fact_id=f'F{len(facts) + 1}', value=value, names=names or []))

    if sheet['result'] in _RESULT:
        add('记录赛果为' + _RESULT[sheet['result']])
    else:
        gaps.append('胜负待补')
    known_side = sheet['our_screen_side'] in ('left', 'right')
    if not known_side:
        gaps.append('我方侧待核，暂不区分双方阵容')
    else:
        catalog = character_ids()
        for side, label in _SIDES.items():
            names = [name for name in sheet[side]['lineup'] if name in catalog]
            if names:
                add(label + '终局记录有' + '、'.join(names), names)
            if len(set(names)) < 5:
                gaps.append(label + '终局阵容待补')
        # Ban columns describe screen position, not necessarily the banning player.
        for row in sheet['rows']:
            if row['phase'] not in _PHASES:
                continue
            turn = row['turn_no']
            when = f'第 {turn} 手' if type(turn) is int and turn > 0 else '画面可见，手序待核'
            for side, label in _SIDES.items():
                names = [name for name in row[side] if name in catalog]
                if names:
                    add(f"{label}{_PHASES[row['phase']]}（{when}）" + '、'.join(names), names)
    if not known_side or not any(r['phase'] == 'pick' and r['turn_no'] for r in sheet['rows']):
        gaps.append('手序待核，不能从终局倒推先后')
    gaps.extend(['禁用归属需按原图核对', '版本待核，无同版可比记录，无法判断历史强度'])
    return facts, gaps


_lock = Lock()
_provider = None
_pending = {}


def configure_model(endpoint: str, model: str, api_key: str, *, timeout=30):
    """Native UI only. Replacing the in-memory provider revokes previous consent."""
    global _provider
    provider = None
    if endpoint or model or api_key:
        if api_key and (api_key in endpoint or api_key in model):
            raise ValueError('密钥只能填写在密钥栏')
        provider = CompatibleModelProvider(endpoint, model, api_key, timeout=timeout)
    with _lock:
        _provider = provider
        _pending.clear()


def _context(sheet):
    facts, gaps = _review(sheet)
    context = dict(schema_version=2, purpose='match_review', record_key='current',
                   facts=facts, limitations=gaps, comparisons=[],
                   task='只给本局最多三条条件式 BP 改进假设。每条 inference 的 text 写建议和理由，'
                        '须点名所引事实中的名士，conditions 写适用条件。不得推断手序或引入历史强度、'
                        '未列名士或技能机制。缺证仅给 question。未提供的引用数组一律留空。')
    context['context_sha256'] = digest(context)
    return context


# Prose checks supplement typed citations. Never use model prose as factual evidence.
_UNSUPPORTED = re.compile(
    r'密钥|胜率|历史|往[期常]|以往|过往|历来|统计|样本|同版|版本|强度|更强|更弱|必胜|必败|百分之|[%％]|'
    r'第[零一二三四五六七八九十两]+[轮手]|首[抢选手轮]|[先后再末][选抢拿禁手]|[前后]一[轮手]|'
    r'winrate|historical|firstpick|https?://|[<>]', re.I)


def _analysis(context, result):
    facts = {f['fact_id']: f for f in context['facts']}
    evidence, improvements, unknown = {}, [], list(context['limitations'])
    reject = dict(notice='模型答复缺少有效依据或超出本局范围，已保留本地事实。')
    if (result.get('context_sha256') != context['context_sha256'] or result.get('candidates')
            or not 1 <= len(result['claims']) <= 3):
        return reject
    for claim in result['claims']:
        ids, conditions = claim.get('fact_ids'), claim.get('conditions')
        text = claim['text'].strip()
        if (claim.get('record_key') != context['record_key'] or claim.get('kind') not in ('inference', 'question')
                or not text or len(text) > 600
                or not isinstance(ids, list) or not all(isinstance(i, str) and i in facts for i in ids)
                or not isinstance(conditions, list) or len(conditions) > 5
                or not all(isinstance(c, str) and 0 < len(c.strip()) <= 150 for c in conditions)
                or any(claim.get(k) != [] for k in ('knowledge_fact_ids', 'evidence_frame_ids', 'comparison_ids'))):
            return reject
        cited = {name for i in ids for name in facts[i]['names']}
        prose = ''.join((''.join(conditions) + text).split())
        names = {name for name in character_ids() if name in prose}
        if _UNSUPPORTED.search(prose) or not names <= cited:
            return reject
        for turn in re.findall(r'第(\d+)[手轮]', prose):
            if not any(f'第 {turn} 手' in facts[i]['value'] for i in ids):
                return reject
        evidence.update({i: facts[i]['value'] for i in ids})
        if claim['kind'] == 'question':
            unknown.append(text)
        elif not conditions or not any(name in text for name in cited):
            return reject
        else:
            improvements.append('、'.join(ids) + '　' + '、'.join(conditions) + '，' + text)
    return dict(evidence=[k + '　' + v for k, v in evidence.items()], improvements=improvements,
                unknown=unknown)


def ai_request(action: dict, get_sheet) -> dict:
    """Validate both sides of the model call without holding a replay or settings lock."""
    sending = action.get('op') == 'send'
    fields = {*_BINDING, 'op'}
    if sending:
        fields.update(('preview_id', 'consent'))
        if action.get('consent') is not True or not isinstance(action.get('preview_id'), str):
            raise ValueError('confirmation required')
    if set(action) != fields or action['op'] not in ('preview', 'send'):
        raise ValueError('invalid review request')

    def current():
        sheet = get_sheet()
        if any(action[k] != sheet[k] for k in _BINDING):
            raise StaleOutcome()
        return _context(sheet)

    context = current()
    fingerprint = digest([[action[k] for k in _BINDING], context['context_sha256']])
    with _lock:
        provider = _provider
        if not sending:
            notice = '在采集器的「本次 AI 设置」配置文本模型后重新预览。'
            if not any(f['names'] for f in context['facts']):
                notice = '请先核对我方所在侧并补录名录内的名士。'
            elif provider:
                token = secrets.token_urlsafe(24)
                if len(_pending) >= 64:
                    _pending.pop(next(iter(_pending)))
                _pending[token] = (fingerprint, monotonic() + 300)
                return dict(ready=True, context=context, preview_id=token,
                            notice=f'接收方 {urlsplit(provider.endpoint).hostname} · {provider.model}，可能产生费用。')
            return dict(ready=False, notice=notice, context=context)
        expected, expires = _pending.pop(action['preview_id'], (None, 0))
        if not provider or fingerprint != expected or monotonic() > expires:
            raise StaleOutcome()

    try:
        result = provider.analyze(context, [], request_id=context['context_sha256'])
    except (ValueError, RuntimeError, OSError):
        return dict(notice='模型请求失败或超时，已保留本地事实。请检查设置后重新预览。')
    if context != current() or provider is not _provider:
        raise StaleOutcome()
    return _analysis(context, result)


def ai_panel(sheet: dict, nonce: str) -> str:
    facts, gaps = _review(sheet)
    summary = '。'.join(escape(f['value']) for f in facts) or '暂无可核实的记录'
    binding = escape(json.dumps({k: sheet[k] for k in _BINDING}))
    return f'''<section id="ai-review" data-match="{binding}">
<h3>本局事实</h3><p>{summary}。</p>
<p><b>待补与限制</b>　{'。'.join(gaps)}。</p>
<button type="button" id="ai-preview">AI 辅助分析</button>　先在本机预览，确认后才发送。
<div id="ai-content" hidden>
<p role="status" id="ai-notice"></p>
<div id="ai-data" hidden><b>脱敏预览</b>　仅发送下方数据和固定的复盘指令。
<pre style="white-space:pre-wrap;overflow-wrap:anywhere;max-height:18rem;overflow:auto"></pre></div>
<div id="ai-result"></div>
<button type="button" id="ai-send" class="primary" hidden>确认发送</button>
<button type="button" id="ai-close">关闭分析</button>
</div></section><script nonce="{escape(nonce)}">{_SCRIPT}</script>'''


_SCRIPT = """
(() => {
  const el = id => document.getElementById('ai-' + id);
  const match = JSON.parse(el('review').dataset.match);
  let serial = 0;
  function clear() {
    serial++;
    el('content').hidden = el('data').hidden = el('send').hidden = true;
    el('result').replaceChildren();
    el('send').onclick = null;
    el('preview').disabled = false;
  }
  function show(title, lines) {
    const heading = document.createElement('h4');
    heading.textContent = title;
    el('result').append(heading);
    for (const text of lines) {
      const p = document.createElement('p');
      p.textContent = text;
      el('result').append(p);
    }
  }
  async function request(action) {
    clear();
    const id = serial;
    el('preview').disabled = true;
    el('content').hidden = false;
    el('notice').textContent = action.op === 'send' ? '正在分析…' : '正在准备预览…';
    try {
      const response = await fetch('api/ai', {method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({...match, ...action})});
      if (response.status === 409) {
        if (id === serial) el('notice').textContent = '记录或设置已变化，或预览已过期。请刷新本局后重新预览。';
        return;
      }
      if (!response.ok) throw Error();
      const data = await response.json();
      if (id !== serial) return;
      el('notice').textContent = data.notice || '以下为待验证的模型假设，请对照本局证据核实。';
      if (data.context) {
        el('data').hidden = false;
        el('data').querySelector('pre').textContent = JSON.stringify(data.context, null, 2);
        if (data.ready) {
          el('send').hidden = false;
          el('send').onclick = () => request({op:'send', preview_id:data.preview_id, consent:true});
        }
      } else if (data.evidence) {
        show('依据', data.evidence.length ? data.evidence : ['暂无可引用的本局依据。']);
        show('可能的改进', data.improvements.length ? data.improvements : ['当前证据不足。']);
        show('无法判断', data.unknown);
      }
    } catch {
      if (id === serial) el('notice').textContent = '未能取得分析结果，仍可查看本局事实。';
    } finally {
      if (id === serial) el('preview').disabled = false;
    }
  }
  el('preview').onclick = () => request({op:'preview'});
  el('close').onclick = clear;
  window.addEventListener('pagehide', clear);
  document.getElementById('edit')?.addEventListener('input', () => {
    clear();
    el('preview').disabled = true;
    el('content').hidden = false;
    el('notice').textContent = '请保存核对后再分析。';
  });
})();
"""


def configure_dialog(parent):
    """Gather credentials in the native process, without exposing them to the HTTP API."""
    import tkinter as tk
    from tkinter import ttk

    window = tk.Toplevel(parent)
    window.title('本次 AI 设置')
    window.transient(parent)
    window.columnconfigure(1, weight=1)
    current = _provider
    entries = []
    for i, label in enumerate(('接口地址', '模型名称', '本次密钥')):
        ttk.Label(window, text=label).grid(row=i, column=0, padx=12, pady=6, sticky='w')
        entry = ttk.Entry(window, width=44, show='*' if i == 2 else '', exportselection=False)
        entry.grid(row=i, column=1, columnspan=2, padx=12, pady=6, sticky='ew')
        entries.append(entry)
    endpoint, model, key = entries
    if current:
        endpoint.insert(0, current.endpoint)
        model.insert(0, current.model)
    status = tk.StringVar(window, value=('当前已启用，更改时请重新输入密钥。' if current else '') +
                          '支持 Chat Completions。远程需 HTTPS 和密钥，本机可用 HTTP。'
                          '退出程序即清除。请到本局报告预览并确认发送。')
    ttk.Label(window, textvariable=status, wraplength=390).grid(
        row=3, column=0, columnspan=3, padx=12, pady=6, sticky='w')

    def apply(clear=False):
        try:
            if clear:
                configure_model('', '', '')
            else:
                if not endpoint.get().strip() or not model.get().strip():
                    raise ValueError()
                configure_model(endpoint.get().strip(), model.get().strip(), key.get().strip())
        except ValueError:
            status.set('请核对接口地址、模型名和密钥。远程接口需要 HTTPS 和密钥，地址不能包含凭据或查询参数。')
            return
        key.delete(0, 'end')
        window.destroy()

    ttk.Button(window, text='清除设置', command=lambda: apply(True)).grid(row=4, column=0, padx=12, pady=12)
    ttk.Button(window, text='取消', command=window.destroy).grid(row=4, column=1, sticky='e')
    ttk.Button(window, text='本次启用', command=apply).grid(row=4, column=2, padx=12)
    window.grab_set()
    endpoint.focus_set()
